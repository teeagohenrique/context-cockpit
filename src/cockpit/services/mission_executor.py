"""Orquestrador da Entrega 3B: Execução governada de MissionEnvelope em Workspace Isolado + Harness."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from cockpit.domain.enums import (
    EvidenceSourceType,
    MissionEnvelopeStatus,
)
from cockpit.domain.models import (
    CommandSpec,
    Evidence,
    MissionEnvelope,
    MissionEnvelopeTransition,
    MissionExecutionRecord,
    utc_now_iso,
)
from cockpit.domain.security import redact_secrets
from cockpit.harness.win_appcontainer import (
    AppContainerConfig,
    AppContainerResult,
    TerminationState,
    run_python_in_appcontainer,
)
from cockpit.repositories.store import CockpitRepository, ConcurrentModificationError
from cockpit.services.egress_governance import (
    EgressMode,
    EgressPolicy,
    check_egress_authorization_validity,
)
from cockpit.services.mission_envelope import (
    MandateDecisionValidationError,
    MissionEnvelopeService,
    normalize_workspace_relpath,
    validate_mandate_decisions,
)
from cockpit.services.workspace_isolation import (
    ScopeEnforcementResult,
    WorkspaceDiffResult,
    WorkspaceManifest,
    _run_git_cmd,
    _validate_base_ref,
    enforce_envelope_scope,
    inspect_workspace_changes,
    materialize_isolated_workspace,
)

MAX_TIMEOUT_SECONDS = 300.0
MIN_TIMEOUT_SECONDS = 1.0
MAX_JOB_MEMORY_BYTES = 2 * 1024 * 1024 * 1024
MIN_ACTIVE_PROCESS_LIMIT = 4
MAX_ACTIVE_PROCESS_LIMIT = 16
MAX_OUTPUT_BYTES = 1024 * 1024


class MissionExecutionError(RuntimeError):
    """Erro base para despacho e execução governada de missões."""


class ExecutionPreconditionError(MissionExecutionError):
    """Pré-condição obrigatória de autorização ou referência não atendida."""


class ExecutionIntegrityError(MissionExecutionError):
    """Falha de integridade de envelope ou estado do workspace."""


@dataclass(frozen=True)
class CheckCommandResult:
    """Resultado de um comando de verificação executado sob isolamento."""

    executable: str
    argv: list[str]
    exit_code: int | None
    stdout: str
    stderr: str
    passed: bool


HarnessRunner = Callable[..., AppContainerResult]
CheckRunner = Callable[[Path, CommandSpec, AppContainerConfig], CheckCommandResult]


def build_clamped_appcontainer_config(
    base_config: AppContainerConfig,
    resource_budget: dict[str, Any],
) -> AppContainerConfig:
    """Valida limites mínimos e aplica teto máximo seguro (clamp) sobre ``resource_budget``.

    Nunca amplia um limite explícito abaixo do mínimo técnico (ex.: ``active_process_limit < 4``).
    """
    if "active_process_limit" in resource_budget:
        explicit_procs = int(resource_budget["active_process_limit"])
        if explicit_procs < MIN_ACTIVE_PROCESS_LIMIT:
            raise ExecutionPreconditionError(
                f"active_process_limit={explicit_procs} abaixo do mínimo técnico "
                f"({MIN_ACTIVE_PROCESS_LIMIT}) para AppContainer."
            )
        proc_limit = min(explicit_procs, MAX_ACTIVE_PROCESS_LIMIT)
    else:
        proc_limit = max(
            MIN_ACTIVE_PROCESS_LIMIT,
            min(base_config.active_process_limit or 8, MAX_ACTIVE_PROCESS_LIMIT),
        )

    if "timeout_seconds" in resource_budget:
        explicit_timeout = float(resource_budget["timeout_seconds"])
        if explicit_timeout <= 0:
            raise ExecutionPreconditionError("timeout_seconds deve ser > 0.")
        timeout = min(explicit_timeout, MAX_TIMEOUT_SECONDS)
    else:
        timeout = max(MIN_TIMEOUT_SECONDS, min(base_config.timeout_seconds, MAX_TIMEOUT_SECONDS))

    if "job_memory_limit_bytes" in resource_budget:
        explicit_mem = int(resource_budget["job_memory_limit_bytes"])
        if explicit_mem <= 0:
            raise ExecutionPreconditionError("job_memory_limit_bytes deve ser > 0.")
        mem_limit = min(explicit_mem, MAX_JOB_MEMORY_BYTES)
    else:
        mem_limit = max(
            64 * 1024 * 1024,
            min(base_config.job_memory_limit_bytes or (512 * 1024 * 1024), MAX_JOB_MEMORY_BYTES),
        )

    if "max_output_bytes" in resource_budget:
        explicit_out = int(resource_budget["max_output_bytes"])
        if explicit_out <= 0:
            raise ExecutionPreconditionError("max_output_bytes deve ser > 0.")
        out_limit = min(explicit_out, MAX_OUTPUT_BYTES)
    else:
        out_limit = max(1024, min(base_config.max_output_bytes, MAX_OUTPUT_BYTES))

    return replace(
        base_config,
        timeout_seconds=timeout,
        job_memory_limit_bytes=mem_limit,
        active_process_limit=proc_limit,
        max_output_bytes=out_limit,
    )


def _default_isolated_check_runner(
    workspace_dir: Path,
    cmd: CommandSpec,
    config: AppContainerConfig,
) -> CheckCommandResult:
    """Executa check Python exclusivamente via AppContainer; falha fechado para outros executáveis."""
    if not MissionExecutorService._executable_matches_runtime(cmd.executable, config.python_exe):
        return CheckCommandResult(
            executable=cmd.executable,
            argv=list(cmd.argv),
            exit_code=None,
            stdout="",
            stderr=f"Executável não suportado no isolamento atual: {cmd.executable!r}",
            passed=False,
        )
    res = run_python_in_appcontainer(
        replace(config, timeout_seconds=min(config.timeout_seconds, cmd.timeout_seconds)),
        list(cmd.argv),
        working_subdir="repo",
    )
    passed = (
        res.termination_state == TerminationState.TERMINATION_CONFIRMED
        and not res.timed_out
        and res.exit_code == 0
    )
    return CheckCommandResult(
        executable=cmd.executable,
        argv=list(cmd.argv),
        exit_code=res.exit_code,
        stdout=redact_secrets(res.stdout),
        stderr=redact_secrets(res.stderr),
        passed=passed,
    )


class MissionExecutorService:
    """Orquestra despacho atômico, isolamento AppContainer, inspeção 3A e evidências."""

    def __init__(
        self,
        repo: CockpitRepository,
        *,
        harness_runner: HarnessRunner = run_python_in_appcontainer,
        check_runner: CheckRunner = _default_isolated_check_runner,
    ) -> None:
        self.repo = repo
        self.envelope_svc = MissionEnvelopeService(repo)
        self.harness_runner = harness_runner
        self.check_runner = check_runner

    def execute_envelope(
        self,
        envelope_id: str,
        *,
        repo_root: Path,
        appcontainer_config: AppContainerConfig,
        python_args: Sequence[str],
        actor: str = "executor",
        check_commands: Sequence[CommandSpec] = (),
        egress_policy: EgressPolicy | None = None,
        auth_audit: dict[str, str | None] | None = None,
        proposal_attempt_id: str | None = None,
        trace_id: str | None = None,
    ) -> MissionExecutionRecord:
        """Executa missão autorizada em workspace isolado + AppContainer, falhando fechado."""
        if not actor.strip():
            raise ExecutionPreconditionError("actor não pode ser vazio.")

        envelope, base_commit_sha = self._validate_preconditions(envelope_id, repo_root)

        clean_attempt_id = (
            proposal_attempt_id.strip() if isinstance(proposal_attempt_id, str) else None
        )
        if proposal_attempt_id is not None and not clean_attempt_id:
            raise ExecutionPreconditionError("proposal_attempt_id não pode ser vazio.")
        clean_trace_id = trace_id.strip() if isinstance(trace_id, str) and trace_id.strip() else None
        if trace_id is not None and not clean_trace_id:
            raise ExecutionPreconditionError("trace_id informado não pode ser vazio.")

        effective_trace_id = clean_trace_id
        if clean_attempt_id is not None:
            with self.repo.db.connect() as conn:
                att_row = conn.execute(
                    """
                    SELECT attempt_id, envelope_id, trace_id, proposal_valid
                    FROM proposal_attempts
                    WHERE attempt_id = ?;
                    """,
                    (clean_attempt_id,),
                ).fetchone()
            if att_row is None:
                raise ExecutionPreconditionError(
                    f"proposal_attempt_id inexistente: {clean_attempt_id!r}"
                )
            if att_row["envelope_id"] != envelope.id:
                raise ExecutionPreconditionError(
                    f"proposal_attempt_id {clean_attempt_id!r} pertence a outro envelope."
                )
            if att_row["proposal_valid"] != 1:
                raise ExecutionPreconditionError(
                    f"proposal_attempt_id {clean_attempt_id!r} não possui proposal_valid=1."
                )
            if clean_trace_id is not None and clean_trace_id != att_row["trace_id"]:
                raise ExecutionPreconditionError(
                    f"trace_id {clean_trace_id!r} diverge do trace_id da tentativa."
                )
            effective_trace_id = att_row["trace_id"]
        effective_egress_policy = self._resolve_and_validate_egress_policy(
            envelope,
            egress_policy,
            proposal_attempt_id=clean_attempt_id,
        )

        matched_primary = self._match_allowed_command(
            envelope,
            executable=appcontainer_config.python_exe.name,
            argv=python_args,
            cwd_rel=".",
            env_profile="python_appcontainer_v1",
            runtime_python_exe=appcontainer_config.python_exe,
        )

        clamped_cfg = build_clamped_appcontainer_config(
            appcontainer_config, envelope.resource_budget
        )
        clamped_cfg = replace(
            clamped_cfg,
            timeout_seconds=min(clamped_cfg.timeout_seconds, matched_primary.timeout_seconds),
        )
        for cmd in check_commands:
            self._validate_check_command(cmd, appcontainer_config.python_exe)
            self._match_allowed_command(
                envelope,
                executable=cmd.executable,
                argv=cmd.argv,
                cwd_rel=cmd.cwd_rel,
                env_profile=cmd.env_profile,
                timeout_seconds=cmd.timeout_seconds,
                runtime_python_exe=appcontainer_config.python_exe,
            )

        now = utc_now_iso()
        audit = auth_audit or {}
        claim_transition = MissionEnvelopeTransition(
            envelope_id=envelope.id,
            from_status=MissionEnvelopeStatus.AUTHORIZED,
            to_status=MissionEnvelopeStatus.DISPATCHED,
            actor=actor,
            decision_ref=envelope.authorization_ref,
            reason="Despacho atômico para execução isolada (Entrega 3B).",
            recorded_at=now,
            declared_actor=audit.get("declared_actor", actor),
            authenticated_principal=audit.get("authenticated_principal"),
            auth_mechanism=audit.get("auth_mechanism"),
            human_confirmation_evidence=audit.get("human_confirmation_evidence"),
        )
        initial_record = MissionExecutionRecord(
            project_id=envelope.project_id,
            mission_id=envelope.mission_id,
            envelope_id=envelope.id,
            base_commit_sha=base_commit_sha,
            final_status=MissionEnvelopeStatus.DISPATCHED,
            started_at=now,
            declared_actor=audit.get("declared_actor", actor),
            authenticated_principal=audit.get("authenticated_principal"),
            auth_mechanism=audit.get("auth_mechanism"),
            human_confirmation_evidence=audit.get("human_confirmation_evidence"),
            proposal_attempt_id=clean_attempt_id,
            trace_id=effective_trace_id,
        )

        # Claim atômico AUTHORIZED -> DISPATCHED + criação do registro em uma única transação.
        try:
            dispatched_env, record = self.repo.claim_mission_execution_atomic(
                envelope.id,
                expected_envelope_hash=envelope.envelope_hash,
                transition=claim_transition,
                record=initial_record,
            )
        except ConcurrentModificationError as exc:
            raise ExecutionPreconditionError(
                f"MissionEnvelope {envelope.id} já foi reivindicado concorrentemente."
            ) from exc

        manifest_holder: list[WorkspaceManifest] = []
        inspection_holder: list[WorkspaceDiffResult] = []
        scope_holder: list[ScopeEnforcementResult] = []
        checks_holder: list[CheckCommandResult] = []
        post_check_error: list[str] = []
        primary_result_holder: list[AppContainerResult] = []
        finalized = False

        def _pre_hook(process_cwd: Path) -> None:
            manifest = materialize_isolated_workspace(
                repo_root,
                dispatched_env.base_ref,
                process_cwd,
                envelope=dispatched_env,
                egress_policy=effective_egress_policy,
            )
            manifest_holder.append(manifest)

        def _post_hook(process_cwd: Path, primary_res: AppContainerResult) -> None:
            primary_result_holder.append(primary_res)
            if (
                primary_res.termination_state != TerminationState.TERMINATION_CONFIRMED
                or primary_res.timed_out
                or primary_res.exit_code != 0
            ):
                return

            if not manifest_holder:
                post_check_error.append("Manifesto base do workspace ausente após execução.")
                return

            inspection = inspect_workspace_changes(manifest_holder[0])
            inspection_holder.append(inspection)

            scope_res = enforce_envelope_scope(dispatched_env, inspection)
            scope_holder.append(scope_res)
            if not scope_res.allowed or scope_res.patch_discarded or inspection.diff_truncated:
                return

            for cmd in check_commands:
                chk = self.check_runner(process_cwd, cmd, clamped_cfg)
                checks_holder.append(
                    CheckCommandResult(
                        executable=chk.executable,
                        argv=list(chk.argv),
                        exit_code=chk.exit_code,
                        stdout=redact_secrets(chk.stdout),
                        stderr=redact_secrets(chk.stderr),
                        passed=chk.passed,
                    )
                )
                if not chk.passed:
                    return

            if check_commands:
                post_inspection = inspect_workspace_changes(manifest_holder[0])
                if post_inspection.result_state_hash != inspection.result_state_hash:
                    post_check_error.append(
                        "Workspace foi modificado indevidamente durante a execução de required_checks."
                    )

        try:
            runner_res = self.harness_runner(
                clamped_cfg,
                list(python_args),
                working_subdir="repo",
                pre_execution_hook=_pre_hook,
                post_execution_hook=_post_hook,
            )
            primary_res = primary_result_holder[0] if primary_result_holder else runner_res
            safe_stdout = redact_secrets(primary_res.stdout)
            safe_stderr = redact_secrets(primary_res.stderr)

            inspection = inspection_holder[0] if inspection_holder else None
            scope_res = scope_holder[0] if scope_holder else None
            checks_ok = all(c.passed for c in checks_holder)
            all_checks_ran = len(checks_holder) == len(check_commands)

            succeeded = (
                primary_res.termination_state == TerminationState.TERMINATION_CONFIRMED
                and not primary_res.timed_out
                and primary_res.exit_code == 0
                and inspection is not None
                and scope_res is not None
                and scope_res.allowed
                and not scope_res.patch_discarded
                and not inspection.diff_truncated
                and all_checks_ran
                and checks_ok
                and not post_check_error
            )

            now = utc_now_iso()
            check_dicts = [
                {
                    "executable": c.executable,
                    "argv": c.argv,
                    "exit_code": c.exit_code,
                    "stdout": c.stdout,
                    "stderr": c.stderr,
                    "passed": c.passed,
                    "result_state_hash": inspection.result_state_hash if inspection else "",
                }
                for c in checks_holder
            ]

            if succeeded:
                assert inspection is not None and scope_res is not None
                evidence = Evidence(
                    project_id=dispatched_env.project_id,
                    source_type=EvidenceSourceType.GIT_COMMIT,
                    locator=f"mission:{dispatched_env.mission_id}",
                    commit_sha=base_commit_sha,
                    content_hash=inspection.result_state_hash,
                    verification_method="harness_appcontainer_v1",
                    notes=(
                        f"Envelope {dispatched_env.id} executado em AppContainer; "
                        f"checks={len(checks_holder)}; termination={primary_res.termination_state.value}."
                    ),
                )
                record = record.model_copy(
                    update={
                        "result_state_hash": inspection.result_state_hash,
                        "termination_state": primary_res.termination_state.value,
                        "exit_code": primary_res.exit_code,
                        "stdout": safe_stdout,
                        "stderr": safe_stderr,
                        "output_truncated": primary_res.output_truncated,
                        "timed_out": primary_res.timed_out,
                        "scope_allowed": True,
                        "patch_discarded": False,
                        "diff_text": scope_res.unified_diff,
                        "violations": [],
                        "check_results": check_dicts,
                        "evidence_ids": [evidence.id],
                        "final_status": MissionEnvelopeStatus.COMPLETED,
                        "error_message": "",
                        "finished_at": now,
                    }
                )
                complete_transition = MissionEnvelopeTransition(
                    envelope_id=dispatched_env.id,
                    from_status=MissionEnvelopeStatus.DISPATCHED,
                    to_status=MissionEnvelopeStatus.COMPLETED,
                    actor=actor,
                    decision_ref=dispatched_env.authorization_ref,
                    reason="Execução isolada, escopo e verificações concluídos com sucesso.",
                    recorded_at=now,
                )
                self.repo.finalize_mission_execution_atomic(
                    record,
                    transition=complete_transition,
                    evidence=evidence,
                )
                finalized = True
                return record

            # Falha controlada -> INTERRUPTED com descarte integral do patch.
            violations_dicts = (
                [
                    {"rel_path": v.rel_path, "reason": redact_secrets(v.reason)}
                    for v in scope_res.violations
                ]
                if scope_res is not None
                else []
            )
            failure_reason = redact_secrets(
                self._build_failure_reason(
                    primary_res, scope_res, inspection, checks_holder, post_check_error
                )
            )
            record = record.model_copy(
                update={
                    "result_state_hash": inspection.result_state_hash if inspection else "",
                    "termination_state": primary_res.termination_state.value,
                    "exit_code": primary_res.exit_code,
                    "stdout": safe_stdout,
                    "stderr": safe_stderr,
                    "output_truncated": primary_res.output_truncated,
                    "timed_out": primary_res.timed_out,
                    "scope_allowed": bool(scope_res and scope_res.allowed),
                    "patch_discarded": True,
                    "diff_text": "",
                    "violations": violations_dicts,
                    "check_results": check_dicts,
                    "evidence_ids": [],
                    "final_status": MissionEnvelopeStatus.INTERRUPTED,
                    "error_message": failure_reason,
                    "finished_at": now,
                }
            )
            interrupt_transition = MissionEnvelopeTransition(
                envelope_id=dispatched_env.id,
                from_status=MissionEnvelopeStatus.DISPATCHED,
                to_status=MissionEnvelopeStatus.INTERRUPTED,
                actor=actor,
                decision_ref=dispatched_env.authorization_ref,
                reason=failure_reason,
                recorded_at=now,
            )
            self.repo.finalize_mission_execution_atomic(
                record,
                transition=interrupt_transition,
            )
            finalized = True
            return record
        except Exception as exc:  # noqa: BLE001
            now = utc_now_iso()
            safe_err = redact_secrets(f"Falha inesperada na execução: {exc}")
            record = record.model_copy(
                update={
                    "termination_state": TerminationState.TERMINATION_UNCONFIRMED.value,
                    "scope_allowed": False,
                    "patch_discarded": True,
                    "diff_text": "",
                    "final_status": MissionEnvelopeStatus.INTERRUPTED,
                    "error_message": safe_err,
                    "finished_at": now,
                }
            )
            exc_transition = MissionEnvelopeTransition(
                envelope_id=dispatched_env.id,
                from_status=MissionEnvelopeStatus.DISPATCHED,
                to_status=MissionEnvelopeStatus.INTERRUPTED,
                actor=actor,
                decision_ref=dispatched_env.authorization_ref,
                reason=safe_err,
                recorded_at=now,
            )
            self.repo.finalize_mission_execution_atomic(
                record,
                transition=exc_transition,
            )
            finalized = True
            return record
        finally:
            if not finalized:
                current_env = self.repo.get_mission_envelope(dispatched_env.id)
                if current_env is not None and current_env.status == MissionEnvelopeStatus.DISPATCHED:
                    now = utc_now_iso()
                    fallback_rec = record.model_copy(
                        update={
                            "patch_discarded": True,
                            "diff_text": "",
                            "final_status": MissionEnvelopeStatus.INTERRUPTED,
                            "error_message": "Execução interrompida antes da finalização.",
                            "finished_at": now,
                        }
                    )
                    fallback_tr = MissionEnvelopeTransition(
                        envelope_id=dispatched_env.id,
                        from_status=MissionEnvelopeStatus.DISPATCHED,
                        to_status=MissionEnvelopeStatus.INTERRUPTED,
                        actor=actor,
                        decision_ref=dispatched_env.authorization_ref,
                        reason="Execução interrompida antes da finalização.",
                        recorded_at=now,
                    )
                    self.repo.finalize_mission_execution_atomic(
                        fallback_rec,
                        transition=fallback_tr,
                    )

    def reconcile_abandoned_executions(
        self,
        *,
        project_id: str | None = None,
        actor: str = "reconciler",
    ) -> list[MissionExecutionRecord]:
        """Reconcilia execuções presas em ``DISPATCHED`` após queda abrupta do controlador."""
        abandoned = self.repo.list_abandoned_executions(project_id)
        reconciled: list[MissionExecutionRecord] = []
        now = utc_now_iso()
        for rec in abandoned:
            updated = rec.model_copy(
                update={
                    "termination_state": TerminationState.TERMINATION_UNCONFIRMED.value,
                    "scope_allowed": False,
                    "patch_discarded": True,
                    "diff_text": "",
                    "final_status": MissionEnvelopeStatus.INTERRUPTED,
                    "error_message": "Execução abandonada reconciliada para INTERRUPTED.",
                    "finished_at": now,
                }
            )
            env = self.repo.get_mission_envelope(rec.envelope_id)
            if env is not None and env.status == MissionEnvelopeStatus.DISPATCHED:
                tr = MissionEnvelopeTransition(
                    envelope_id=env.id,
                    from_status=MissionEnvelopeStatus.DISPATCHED,
                    to_status=MissionEnvelopeStatus.INTERRUPTED,
                    actor=actor,
                    decision_ref=env.authorization_ref,
                    reason="Reconciliação de execução abandonada em DISPATCHED.",
                    recorded_at=now,
                )
                self.repo.finalize_mission_execution_atomic(updated, transition=tr)
            else:
                self.repo.update_mission_execution(updated)
            reconciled.append(updated)
        return reconciled

    def _resolve_and_validate_egress_policy(
        self,
        envelope: MissionEnvelope,
        egress_policy: EgressPolicy | None,
        *,
        proposal_attempt_id: str | None = None,
    ) -> EgressPolicy:
        """Determina o modo de egresso a partir da verdade persistida da missão e rejeita divergências."""
        mandated_modes: set[EgressMode] = set()

        if envelope.execution_policy_id is not None:
            raw_pol = envelope.execution_policy_id.strip().lower()
            if not raw_pol:
                raise ExecutionPreconditionError(
                    "execution_policy_id vazio/inválido no MissionEnvelope."
                )
            if raw_pol in {"local_only", "appcontainer_local_only_v1"}:
                mandated_modes.add(EgressMode.LOCAL_ONLY)
            elif raw_pol == EgressMode.CLOUD_ALLOWLISTED.value:
                mandated_modes.add(EgressMode.CLOUD_ALLOWLISTED)
            else:
                raise ExecutionPreconditionError(
                    f"execution_policy_id desconhecido ou não suportado: {envelope.execution_policy_id!r}."
                )

        with self.repo.db.connect() as conn:
            now_iso = utc_now_iso()
            auth_rows = conn.execute(
                """
                SELECT authorization_ref, envelope_id, human_confirmation_evidence, expires_at
                FROM egress_authorizations
                WHERE envelope_id = ?;
                """,
                (envelope.id,),
            ).fetchall()
            if any(
                check_egress_authorization_validity(conn, row, now_iso=now_iso) is None
                for row in auth_rows
            ):
                mandated_modes.add(EgressMode.CLOUD_ALLOWLISTED)

            if proposal_attempt_id is not None:
                att_row = conn.execute(
                    "SELECT egress_mode FROM proposal_attempts WHERE attempt_id = ?;",
                    (proposal_attempt_id,),
                ).fetchone()
                if att_row is not None and att_row["egress_mode"] is not None:
                    att_mode = str(att_row["egress_mode"]).strip()
                    if att_mode == EgressMode.CLOUD_ALLOWLISTED.value:
                        mandated_modes.add(EgressMode.CLOUD_ALLOWLISTED)
                    elif att_mode == EgressMode.LOCAL_ONLY.value:
                        mandated_modes.add(EgressMode.LOCAL_ONLY)
                    elif att_mode:
                        raise ExecutionPreconditionError(
                            f"egress_mode desconhecido na tentativa vinculada: {att_mode!r}."
                        )

                dec_rows = conn.execute(
                    "SELECT DISTINCT mode FROM egress_decisions WHERE envelope_id = ? AND execution_ref = ? AND allowed = 1;",
                    (envelope.id, proposal_attempt_id),
                ).fetchall()
                for row in dec_rows:
                    mode_val = (row["mode"] or "").strip()
                    if mode_val == EgressMode.CLOUD_ALLOWLISTED.value:
                        mandated_modes.add(EgressMode.CLOUD_ALLOWLISTED)
                    elif mode_val == EgressMode.LOCAL_ONLY.value:
                        mandated_modes.add(EgressMode.LOCAL_ONLY)
                    elif mode_val:
                        raise ExecutionPreconditionError(
                            f"Modo de egresso persistido desconhecido para o envelope: {mode_val!r}."
                        )

        if len(mandated_modes) > 1:
            raise ExecutionPreconditionError(
                "Inconsistência entre política do envelope e registros persistidos de egresso."
            )

        persisted_mode = next(iter(mandated_modes), None)
        if persisted_mode is None:
            raise ExecutionPreconditionError(
                "Política de egresso persistida ausente no mandato; execução negada."
            )
        if persisted_mode == EgressMode.CLOUD_ALLOWLISTED:
            raise ExecutionPreconditionError(
                "Missão exige egress_mode='cloud_allowlisted', não suportado no Fluxo 2 sem broker de runtime."
            )

        if egress_policy is not None:
            if egress_policy.mode != persisted_mode:
                raise ExecutionPreconditionError(
                    f"Divergência entre egress_policy informada ({egress_policy.mode.value!r}) "
                    f"e política persistida do mandato ({persisted_mode.value!r})."
                )
            if egress_policy.mode != EgressMode.LOCAL_ONLY:
                raise ExecutionPreconditionError(
                    f"Modo de egresso não suportado no Fluxo 2 sem broker de runtime: {egress_policy.mode.value!r}."
                )
            return egress_policy

        return EgressPolicy(mode=persisted_mode)

    @staticmethod
    def _is_bare_python_name(executable: str) -> bool:
        return (
            "/" not in executable
            and "\\" not in executable
            and ":" not in executable
            and executable.strip().lower() in {"python", "python.exe"}
        )

    @classmethod
    def _executable_matches_runtime(
        cls,
        declared: str,
        runtime_python_exe: Path,
    ) -> bool:
        if not runtime_python_exe.is_absolute():
            return False
        runtime_name = runtime_python_exe.name.lower()
        if runtime_name not in {"python", "python.exe"}:
            return False
        if not cls._is_bare_python_name(declared):
            return False
        return declared.strip().lower() == runtime_name

    @classmethod
    def _validate_check_command(
        cls, cmd: CommandSpec, runtime_python_exe: Path | None = None
    ) -> None:
        if not cls._is_bare_python_name(cmd.executable) or (
            runtime_python_exe is not None
            and not cls._executable_matches_runtime(cmd.executable, runtime_python_exe)
        ):
            raise ExecutionPreconditionError(
                f"Executável de check não suportado no isolamento atual: {cmd.executable!r}"
            )
        norm_cwd = normalize_workspace_relpath(cmd.cwd_rel)
        if norm_cwd != ".":
            raise ExecutionPreconditionError(
                f"cwd_rel={cmd.cwd_rel!r} não é suportado no isolamento atual; apenas '.' é permitido."
            )
        if cmd.env_profile != "python_appcontainer_v1":
            raise ExecutionPreconditionError(
                f"env_profile={cmd.env_profile!r} não é suportado no isolamento atual."
            )

    @classmethod
    def _match_allowed_command(
        cls,
        envelope: MissionEnvelope,
        *,
        executable: str,
        argv: Sequence[str],
        cwd_rel: str,
        env_profile: str,
        runtime_python_exe: Path,
        timeout_seconds: float | None = None,
    ) -> CommandSpec:
        """Exige correspondência exata contra ``envelope.allowed_commands`` (fail-closed)."""
        if not envelope.allowed_commands:
            raise ExecutionPreconditionError(
                "MissionEnvelope não possui allowed_commands declarados; execução negada."
            )
        if not cls._executable_matches_runtime(executable, runtime_python_exe):
            raise ExecutionPreconditionError(
                f"Executável não suportado no isolamento atual: {executable!r}"
            )
        norm_cwd = normalize_workspace_relpath(cwd_rel)
        if norm_cwd != ".":
            raise ExecutionPreconditionError(
                f"cwd_rel={cwd_rel!r} não é suportado no isolamento atual; apenas '.' é permitido."
            )
        if env_profile != "python_appcontainer_v1":
            raise ExecutionPreconditionError(
                f"env_profile={env_profile!r} não é suportado no isolamento atual."
            )

        req_argv = list(argv)
        exceeded_timeout: float | None = None
        for spec in envelope.allowed_commands:
            if not cls._executable_matches_runtime(spec.executable, runtime_python_exe):
                continue
            if list(spec.argv) != req_argv:
                continue
            if normalize_workspace_relpath(spec.cwd_rel) != norm_cwd:
                continue
            if spec.env_profile != env_profile:
                continue
            if timeout_seconds is not None and timeout_seconds > spec.timeout_seconds:
                exceeded_timeout = spec.timeout_seconds
                continue
            return spec

        if exceeded_timeout is not None:
            raise ExecutionPreconditionError(
                f"timeout_seconds={timeout_seconds} excede o limite do CommandSpec ({exceeded_timeout})."
            )
        raise ExecutionPreconditionError(
            f"Comando não autorizado por allowed_commands do MissionEnvelope: {executable!r} {req_argv!r}."
        )

    def _validate_preconditions(
        self, envelope_id: str, repo_root: Path
    ) -> tuple[MissionEnvelope, str]:
        envelope = self.repo.get_mission_envelope(envelope_id)
        if envelope is None:
            raise ExecutionPreconditionError(f"MissionEnvelope {envelope_id!r} não encontrado.")
        if envelope.status != MissionEnvelopeStatus.AUTHORIZED:
            raise ExecutionPreconditionError(
                f"Despacho exige status AUTHORIZED; atual é {envelope.status.value!r}."
            )
        if not envelope.verify_integrity():
            raise ExecutionIntegrityError(
                f"Falha de integridade: envelope_hash de {envelope.id} diverge do conteúdo."
            )
        if envelope.retry_budget != 0:
            raise ExecutionPreconditionError(
                f"retry_budget={envelope.retry_budget} não é suportado no executor atual; apenas 0 é permitido."
            )
        if envelope.stop_conditions:
            raise ExecutionPreconditionError(
                "stop_conditions não são suportadas no executor atual; apenas lista vazia é permitida."
            )

        auth_ref = (envelope.authorization_ref or "").strip()
        try:
            validate_mandate_decisions(
                self.repo,
                project_id=envelope.project_id,
                authorization_ref=auth_ref,
                decision_ids=envelope.decision_ids,
            )
        except MandateDecisionValidationError as exc:
            raise ExecutionPreconditionError(str(exc)) from exc

        safe_ref = _validate_base_ref(envelope.base_ref)
        base_commit_sha = (
            _run_git_cmd(repo_root, ["rev-parse", "--verify", f"{safe_ref}^{{commit}}"])
            .decode("utf-8")
            .strip()
        )
        return envelope, base_commit_sha

    @staticmethod
    def _build_failure_reason(
        primary_res: AppContainerResult,
        scope_res: ScopeEnforcementResult | None,
        inspection: WorkspaceDiffResult | None,
        checks_holder: list[CheckCommandResult],
        post_check_error: list[str],
    ) -> str:
        if primary_res.termination_state != TerminationState.TERMINATION_CONFIRMED:
            return f"Término não confirmado: {primary_res.termination_state.value}."
        if primary_res.timed_out:
            return "Execução excedeu o timeout configurado."
        if primary_res.exit_code != 0:
            return f"Processo retornou exit_code={primary_res.exit_code}."
        if inspection is not None and inspection.diff_truncated:
            return "Diff truncado excedeu o limite permitido; patch descartado."
        if scope_res is not None and (not scope_res.allowed or scope_res.patch_discarded):
            return "Violação de escopo ou segredo detectado no diff; patch descartado."
        if any(not c.passed for c in checks_holder):
            failed = [c.executable for c in checks_holder if not c.passed]
            return f"Falha em required_checks: {', '.join(failed)}."
        if post_check_error:
            return post_check_error[0]
        return "Execução interrompida por falha de verificação."
