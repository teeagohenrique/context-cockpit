"""Orquestrador da Entrega 3B: Execução governada de MissionEnvelope em Workspace Isolado + Harness."""

from __future__ import annotations

import logging
import os
import subprocess
import sys
import threading
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Protocol

from cockpit.access.credentials import CredentialStore
from cockpit.access.governed_access import TOOL_PURPOSE_MAP
from cockpit.access.models import GrantScope
from cockpit.domain.enums import (
    EvidenceSourceType,
    GovernanceVerdict,
    MissionEnvelopeStatus,
    PackageStatus,
    SnapshotHashStatus,
)
from cockpit.domain.models import (
    CommandSpec,
    Decision,
    Evidence,
    MissionEnvelope,
    MissionEnvelopeTransition,
    MissionExecutionRecord,
    Package,
    RecoverablePointer,
    classify_interrupted_verdict,
    utc_now_iso,
)
from cockpit.domain.security import redact_secrets
from cockpit.export.renderer import verify_snapshot_integrity
from cockpit.harness.win_appcontainer import (
    AppContainerConfig,
    AppContainerResult,
    PhaseStatus,
    TerminationState,
    run_python_in_appcontainer,
)
from cockpit.repositories.store import (
    CockpitRepository,
    ConcurrentModificationError,
    PackageIntegrityError,
)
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
    VerificationSnapshot,
    WorkspaceDiffResult,
    WorkspaceManifest,
    _run_git_cmd,
    _validate_base_ref,
    analyze_oracle_closure,
    enforce_envelope_scope,
    hash_verification_workspace,
    inspect_workspace_changes,
    materialize_isolated_workspace,
    materialize_verification_snapshot,
)

MAX_TIMEOUT_SECONDS = 300.0
MIN_TIMEOUT_SECONDS = 1.0
MAX_JOB_MEMORY_BYTES = 2 * 1024 * 1024 * 1024
MIN_ACTIVE_PROCESS_LIMIT = 4
MAX_ACTIVE_PROCESS_LIMIT = 16
MAX_OUTPUT_BYTES = 1024 * 1024

logger = logging.getLogger(__name__)
# Registro em memória restrito ao processo atual (cobre múltiplas threads e instâncias de
# MissionExecutorService no mesmo processo sobre o mesmo SQLite). Não protege execuções em
# outros processos; deployments multiprocess exigem lease/heartbeat persistido.
_ACTIVE_EXECUTIONS_LOCK = threading.Lock()
_ACTIVE_EXECUTIONS: set[tuple[str, str]] = set()


def _db_identity_key(db: Any) -> str:
    raw = str(getattr(db, "db_path", ""))
    if raw == ":memory:":
        return f"mem:{id(db)}"
    return str(Path(raw).resolve()).casefold()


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
    input_snapshot_hash: str | None = None
    post_check_snapshot_hash: str | None = None
    termination_state: str | None = None
    cleanup_status: str | None = None
    appcontainer_profile: str | None = None
    integrity_error: str | None = None
    timed_out: bool = False


HarnessRunner = Callable[..., AppContainerResult]
CheckRunner = Callable[[Path, CommandSpec, AppContainerConfig], CheckCommandResult]


class McpServerLauncher(Protocol):
    """Contrato tipado para lançamento do servidor MCP stdio pelo executor."""

    def __call__(
        self,
        mcp_env: Mapping[str, str],
        *,
        cwd: Path | None = None,
    ) -> subprocess.Popen[bytes]: ...


EXTERNAL_RETRIEVAL_SCOPE_CAPABILITY = "context.external_retrieval"


def _has_express_external_retrieval_authorization(
    validated_decisions: Sequence[Decision],
    *,
    envelope: MissionEnvelope,
) -> bool:
    """Exige decisão aprovada, referenciada e vinculada a missão, envelope e projeto.

    Usa exclusivamente campos estruturados (``scope``, ``package_id``, ``project_id``),
    nunca texto livre de ``statement`` ou ``rationale``.
    """
    expected_mission = f"mission:{envelope.mission_id}"
    expected_envelope = f"envelope:{envelope.id}"
    expected_pkg = (envelope.package_id or "").strip() or None
    referenced_ids = {
        ref.strip()
        for ref in (envelope.authorization_ref, *envelope.decision_ids)
        if isinstance(ref, str) and ref.strip()
    }

    for decision in validated_decisions:
        if decision.id not in referenced_ids:
            continue
        if decision.project_id != envelope.project_id:
            continue
        if EXTERNAL_RETRIEVAL_SCOPE_CAPABILITY not in decision.scope:
            continue
        mission_scopes = [s for s in decision.scope if s.startswith("mission:")]
        envelope_scopes = [s for s in decision.scope if s.startswith("envelope:")]
        if mission_scopes != [expected_mission] or envelope_scopes != [expected_envelope]:
            continue
        dec_pkg = (decision.package_id or "").strip() or None
        pkg_scopes = [s for s in decision.scope if s.startswith("package:")]
        if expected_pkg is not None:
            if dec_pkg is not None:
                if dec_pkg != expected_pkg:
                    continue
                if pkg_scopes and pkg_scopes != [f"package:{expected_pkg}"]:
                    continue
            elif pkg_scopes != [f"package:{expected_pkg}"]:
                continue
        else:
            if dec_pkg is not None or pkg_scopes:
                continue
        return True
    return False


def _validate_bound_package_integrity(
    repo: CockpitRepository,
    envelope: MissionEnvelope,
) -> Package | None:
    """Valida integridade do pacote vinculado ao envelope (fail-closed)."""
    if envelope.package_id is None or envelope.package_id == "":
        return None
    pkg_id = envelope.package_id.strip()
    if not pkg_id:
        raise ExecutionIntegrityError("envelope.package_id não pode conter apenas espaços.")

    bound_pkg = repo.get_package_for_project(envelope.project_id, pkg_id)
    if bound_pkg is None:
        raise ExecutionIntegrityError(
            f"Pacote vinculado {pkg_id!r} não encontrado no projeto {envelope.project_id!r}."
        )
    if bound_pkg.status != PackageStatus.APPROVED:
        raise ExecutionIntegrityError(
            f"Pacote vinculado {pkg_id!r} não está em status APPROVED ({bound_pkg.status.value!r})."
        )
    if (
        not isinstance(bound_pkg.snapshot, dict)
        or verify_snapshot_integrity(bound_pkg.snapshot) != SnapshotHashStatus.VALID
    ):
        raise ExecutionIntegrityError(
            f"Snapshot do pacote vinculado {pkg_id!r} falhou na verificação de integridade."
        )
    if (
        not isinstance(bound_pkg.content_hash, str)
        or not bound_pkg.content_hash.strip()
        or bound_pkg.content_hash != bound_pkg.snapshot.get("content_hash")
    ):
        raise ExecutionIntegrityError(
            f"content_hash do pacote vinculado {pkg_id!r} inválido ou divergente do snapshot."
        )
    expected_hash = (envelope.context_hash or "").strip()
    if not expected_hash or bound_pkg.content_hash != expected_hash:
        raise ExecutionIntegrityError(
            f"content_hash do pacote vinculado {pkg_id!r} ausente ou divergente de envelope.context_hash."
        )
    return bound_pkg


def _has_verified_v2_recoverable_pointers(
    repo: CockpitRepository,
    envelope: MissionEnvelope,
) -> bool:
    """Comprova que o envelope aponta para um pacote v2 aprovado e íntegro com ponteiros válidos."""
    try:
        bound_pkg = _validate_bound_package_integrity(repo, envelope)
    except ExecutionIntegrityError:
        return False
    if bound_pkg is None:
        return False
    raw_pointers = bound_pkg.snapshot.get("recoverable_pointers")
    if not isinstance(raw_pointers, list) or not raw_pointers:
        return False
    try:
        for item in raw_pointers:
            if not isinstance(item, dict):
                return False
            RecoverablePointer.model_validate(item)
    except Exception:
        return False
    return True


def sanitize_non_mcp_env(base_env: Mapping[str, str] | None = None) -> dict[str, str]:
    """Retorna cópia do ambiente sem credenciais MCP para subprocessos não-MCP."""
    source = os.environ if base_env is None else base_env
    return {
        k: v
        for k, v in source.items()
        if k not in {"COCKPIT_MCP_TOKEN", "COCKPIT_MCP_REQUIRE_EXECUTION_BOUND"}
    }


def _build_safe_mcp_pythonpath(
    src_dir: Path,
    inherited_pp: str,
    *,
    cwd: Path | None = None,
) -> str:
    """Constrói PYTHONPATH seguro com ``src_dir`` absoluto e sem entradas relativas ou do ``cwd``."""
    resolved_src = src_dir.resolve()
    resolved_cwd = cwd.resolve() if cwd is not None else None
    entries: list[str] = [str(resolved_src)]
    seen: set[str] = {str(resolved_src).lower()}
    for raw_entry in inherited_pp.split(os.pathsep):
        cleaned = raw_entry.strip()
        if not cleaned:
            continue
        candidate = Path(cleaned)
        if not candidate.is_absolute():
            continue
        resolved_entry = candidate.resolve()
        if resolved_cwd is not None and (
            resolved_entry == resolved_cwd or resolved_cwd in resolved_entry.parents
        ):
            continue
        key = str(resolved_entry).lower()
        if key not in seen:
            seen.add(key)
            entries.append(str(resolved_entry))
    return os.pathsep.join(entries)


def launch_execution_mcp_server(
    mcp_env: Mapping[str, str],
    *,
    cwd: Path | None = None,
) -> subprocess.Popen[bytes]:
    """Inicia o servidor MCP stdio de produção com ambiente dedicado sem mutar ``os.environ``."""
    child_env = sanitize_non_mcp_env()
    child_env.update({str(k): str(v) for k, v in mcp_env.items()})
    src_dir = Path(__file__).resolve().parents[2]
    child_env["PYTHONPATH"] = _build_safe_mcp_pythonpath(
        src_dir,
        child_env.get("PYTHONPATH", ""),
        cwd=cwd,
    )
    return subprocess.Popen(
        [sys.executable, "-P", "-m", "cockpit.mcp.server"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=child_env,
        cwd=str(cwd) if cwd is not None else None,
    )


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
    *,
    expected_state_hash: str | None = None,
) -> CheckCommandResult:
    """Executa check Python em 2º AppContainer sobre cópia física pré-hasheada do workspace."""
    if not isinstance(expected_state_hash, str) or not expected_state_hash.strip():
        return CheckCommandResult(
            executable=cmd.executable,
            argv=list(cmd.argv),
            exit_code=None,
            stdout="",
            stderr="expected_state_hash obrigatório para verificação isolada.",
            passed=False,
            integrity_error="expected_state_hash obrigatório para verificação isolada.",
        )
    if not MissionExecutorService._executable_matches_runtime(cmd.executable, config.python_exe):
        err = f"Executável não suportado no isolamento atual: {cmd.executable!r}"
        return CheckCommandResult(
            executable=cmd.executable,
            argv=list(cmd.argv),
            exit_code=None,
            stdout="",
            stderr=err,
            passed=False,
            integrity_error=err,
        )
    try:
        norm_cwd = normalize_workspace_relpath(cmd.cwd_rel)
    except Exception as exc:  # noqa: BLE001
        err = f"cwd_rel inválido para verificação isolada: {exc}"
        return CheckCommandResult(
            executable=cmd.executable,
            argv=list(cmd.argv),
            exit_code=None,
            stdout="",
            stderr=err,
            passed=False,
            integrity_error=err,
        )
    if norm_cwd != ".":
        err = f"cwd_rel={cmd.cwd_rel!r} não é suportado no isolamento atual; apenas '.' é permitido."
        return CheckCommandResult(
            executable=cmd.executable,
            argv=list(cmd.argv),
            exit_code=None,
            stdout="",
            stderr=err,
            passed=False,
            integrity_error=err,
        )
    if cmd.env_profile != "python_appcontainer_v1":
        err = f"env_profile={cmd.env_profile!r} não é suportado no isolamento atual."
        return CheckCommandResult(
            executable=cmd.executable,
            argv=list(cmd.argv),
            exit_code=None,
            stdout="",
            stderr=err,
            passed=False,
            integrity_error=err,
        )

    input_snap_holder: list[VerificationSnapshot] = []
    post_hash_holder: list[str] = []
    hook_errors: list[str] = []

    def _pre_hook(process_cwd: Path) -> None:
        if os.path.lexists(process_cwd) and not process_cwd.is_dir():
            raise RuntimeError(f"Destino process_cwd não é diretório: {process_cwd}")
        snap = materialize_verification_snapshot(
            workspace_dir,
            process_cwd,
            expected_state_hash=expected_state_hash,
        )
        input_snap_holder.append(snap)

    def _post_hook(process_cwd: Path, _ac_res: AppContainerResult) -> None:
        try:
            post_hash_holder.append(hash_verification_workspace(process_cwd))
        except Exception as exc:  # noqa: BLE001
            hook_errors.append(f"Falha ao recalcular hash pós-check: {exc}")

    check_cfg = replace(
        config,
        profile_name=None,
        timeout_seconds=min(config.timeout_seconds, cmd.timeout_seconds),
    )
    check_argv = list(cmd.argv) if cmd.argv and cmd.argv[0] == "-B" else ["-B", *cmd.argv]

    try:
        res = run_python_in_appcontainer(
            check_cfg,
            check_argv,
            working_subdir="repo",
            pre_execution_hook=_pre_hook,
            post_execution_hook=_post_hook,
        )
    except Exception as exc:  # noqa: BLE001
        in_hash = input_snap_holder[0].dest_hash if input_snap_holder else None
        safe_err = redact_secrets(str(exc))
        return CheckCommandResult(
            executable=cmd.executable,
            argv=list(cmd.argv),
            exit_code=None,
            stdout="",
            stderr=safe_err,
            passed=False,
            input_snapshot_hash=in_hash,
            integrity_error=safe_err,
        )

    input_hash = input_snap_holder[0].dest_hash if input_snap_holder else None
    post_hash = post_hash_holder[0] if post_hash_holder else None
    integrity_error: str | None = hook_errors[0] if hook_errors else None
    if integrity_error is None:
        if input_hash is None or input_hash != expected_state_hash:
            integrity_error = "Hash do snapshot de entrada ausente ou divergente."
        elif post_hash is None or post_hash != input_hash:
            integrity_error = "Snapshot de verificação foi modificado durante a execução do check."

    passed = (
        integrity_error is None
        and input_hash is not None
        and input_hash == expected_state_hash
        and post_hash == input_hash
        and not res.timed_out
        and res.termination_state == TerminationState.TERMINATION_CONFIRMED
        and res.evidence.cleanup == PhaseStatus.VERIFIED
        and res.exit_code == 0
    )
    return CheckCommandResult(
        executable=cmd.executable,
        argv=list(cmd.argv),
        exit_code=res.exit_code,
        stdout=redact_secrets(res.stdout),
        stderr=redact_secrets(res.stderr),
        passed=passed,
        input_snapshot_hash=input_hash,
        post_check_snapshot_hash=post_hash,
        termination_state=res.termination_state.value,
        cleanup_status=res.evidence.cleanup.value,
        appcontainer_profile=res.profile_name,
        integrity_error=integrity_error,
        timed_out=res.timed_out,
    )


class MissionExecutorService:
    """Orquestra despacho atômico, isolamento AppContainer, inspeção 3A e evidências."""

    def __init__(
        self,
        repo: CockpitRepository,
        *,
        harness_runner: HarnessRunner = run_python_in_appcontainer,
        check_runner: CheckRunner = _default_isolated_check_runner,
        mcp_server_launcher: McpServerLauncher | None = None,
        mcp_wired: bool = False,
    ) -> None:
        self.repo = repo
        self.envelope_svc = MissionEnvelopeService(repo)
        self.harness_runner = harness_runner
        self.check_runner = check_runner
        self.mcp_server_launcher = mcp_server_launcher
        self.mcp_wired = bool(mcp_wired)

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
        enable_mcp: bool = False,
        mcp_session_runner: Callable[[dict[str, str]], Any] | None = None,
    ) -> MissionExecutionRecord:
        """Executa missão autorizada em workspace isolado + AppContainer, falhando fechado."""
        if not actor.strip():
            raise ExecutionPreconditionError("actor não pode ser vazio.")

        envelope, base_commit_sha, mandate_decisions, bound_pkg = self._validate_preconditions(
            envelope_id, repo_root
        )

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

        db_key = _db_identity_key(self.repo.db)
        with _ACTIVE_EXECUTIONS_LOCK:
            _ACTIVE_EXECUTIONS.add((db_key, initial_record.id))

        # Claim atômico AUTHORIZED -> DISPATCHED + criação do registro em uma única transação.
        try:
            dispatched_env, record = self.repo.claim_mission_execution_atomic(
                envelope.id,
                expected_envelope_hash=envelope.envelope_hash,
                transition=claim_transition,
                record=initial_record,
                expected_package_id=bound_pkg.id if bound_pkg is not None else None,
                expected_package_content_hash=(
                    bound_pkg.content_hash if bound_pkg is not None else None
                ),
            )
        except ConcurrentModificationError as exc:
            with _ACTIVE_EXECUTIONS_LOCK:
                _ACTIVE_EXECUTIONS.discard((db_key, initial_record.id))
            raise ExecutionPreconditionError(
                f"MissionEnvelope {envelope.id} já foi reivindicado concorrentemente."
            ) from exc
        except PackageIntegrityError as exc:
            with _ACTIVE_EXECUTIONS_LOCK:
                _ACTIVE_EXECUTIONS.discard((db_key, initial_record.id))
            raise ExecutionIntegrityError(str(exc)) from exc
        except BaseException:
            with _ACTIVE_EXECUTIONS_LOCK:
                _ACTIVE_EXECUTIONS.discard((db_key, initial_record.id))
            raise

        manifest_holder: list[WorkspaceManifest] = []
        inspection_holder: list[WorkspaceDiffResult] = []
        scope_holder: list[ScopeEnforcementResult] = []
        oracle_holder: list[str] = []
        checks_holder: list[CheckCommandResult] = []
        post_check_error: list[str] = []
        finalized = False

        cred_store = CredentialStore(self.repo.db)
        mcp_token_id: str | None = None
        mcp_token_secret: str | None = None
        mcp_process: Any = None
        mcp_cleanup_done = False
        mcp_cleanup_failed = False
        mcp_cleanup_errors: list[str] = []

        def _cleanup_mcp_session() -> tuple[bool, str]:
            nonlocal mcp_cleanup_done, mcp_cleanup_failed
            if mcp_cleanup_done:
                return mcp_cleanup_failed, "; ".join(mcp_cleanup_errors)
            mcp_cleanup_done = True
            extra_sec = (mcp_token_secret,) if mcp_token_secret else ()

            if mcp_process is not None:
                if hasattr(mcp_process, "poll"):
                    early_rc = mcp_process.poll()
                    if early_rc is not None:
                        mcp_cleanup_failed = True
                        mcp_cleanup_errors.append(
                            f"Servidor MCP encerrou prematuramente por conta própria (exit_code={early_rc})."
                        )
                stdin_pipe = getattr(mcp_process, "stdin", None)
                if stdin_pipe is not None and not getattr(stdin_pipe, "closed", False):
                    try:
                        stdin_pipe.close()
                    except Exception as exc:  # noqa: BLE001
                        mcp_cleanup_failed = True
                        mcp_cleanup_errors.append(
                            redact_secrets(
                                f"Falha ao fechar stdin do servidor MCP: {type(exc).__name__}: {exc}",
                                extra_secrets=extra_sec,
                            )
                        )
                try:
                    if hasattr(mcp_process, "poll") and hasattr(mcp_process, "terminate"):
                        if mcp_process.poll() is None:
                            mcp_process.terminate()
                            if hasattr(mcp_process, "wait"):
                                try:
                                    mcp_process.wait(timeout=5)
                                except subprocess.TimeoutExpired:
                                    if hasattr(mcp_process, "kill"):
                                        mcp_process.kill()
                                    mcp_process.wait(timeout=5)
                        elif hasattr(mcp_process, "wait"):
                            mcp_process.wait(timeout=5)
                except Exception as exc:  # noqa: BLE001
                    mcp_cleanup_failed = True
                    mcp_cleanup_errors.append(
                        redact_secrets(
                            f"Falha ao encerrar servidor MCP: {type(exc).__name__}: {exc}",
                            extra_secrets=extra_sec,
                        )
                    )
                finally:
                    for pipe_name in ("stdout", "stderr"):
                        pipe = getattr(mcp_process, pipe_name, None)
                        if pipe is not None and not getattr(pipe, "closed", False):
                            try:
                                pipe.close()
                            except Exception as exc:  # noqa: BLE001
                                mcp_cleanup_failed = True
                                mcp_cleanup_errors.append(
                                    redact_secrets(
                                        f"Falha ao fechar {pipe_name} do servidor MCP: "
                                        f"{type(exc).__name__}: {exc}",
                                        extra_secrets=extra_sec,
                                    )
                                )
                    if hasattr(mcp_process, "poll") and mcp_process.poll() is None:
                        mcp_cleanup_failed = True
                        mcp_cleanup_errors.append(
                            "Servidor MCP permaneceu ativo após tentativa de encerramento."
                        )

            if mcp_token_id is not None:
                try:
                    cred_store.revoke_credential(
                        token_id=mcp_token_id,
                        revoked_by=actor,
                        rationale=f"Encerramento da execução {record.id}.",
                        idempotent=True,
                    )
                except Exception as exc:  # noqa: BLE001
                    mcp_cleanup_failed = True
                    mcp_cleanup_errors.append(
                        redact_secrets(
                            f"Falha ao revogar credencial MCP: {type(exc).__name__}: {exc}",
                            extra_secrets=extra_sec,
                        )
                    )

            return mcp_cleanup_failed, "; ".join(mcp_cleanup_errors)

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
            if (
                primary_res.termination_state != TerminationState.TERMINATION_CONFIRMED
                or primary_res.timed_out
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

            changed_paths = [
                *inspection.created_files,
                *inspection.modified_files,
                *inspection.deleted_files,
            ]
            oracle_analysis = analyze_oracle_closure(
                changed_paths,
                workspace_root=process_cwd,
                allowed_paths=dispatched_env.allowed_write_paths,
            )
            if oracle_analysis.compromised_paths:
                oracle_holder.extend(oracle_analysis.compromised_paths)
                return
            if oracle_analysis.fail_closed_errors:
                post_check_error.extend(oracle_analysis.fail_closed_errors)
                return

            if primary_res.exit_code != 0:
                return

            for cmd in check_commands:
                if self.check_runner is _default_isolated_check_runner:
                    chk = _default_isolated_check_runner(
                        process_cwd,
                        cmd,
                        clamped_cfg,
                        expected_state_hash=inspection.result_state_hash,
                    )
                else:
                    chk = self.check_runner(process_cwd, cmd, clamped_cfg)
                checks_holder.append(
                    CheckCommandResult(
                        executable=chk.executable,
                        argv=list(chk.argv),
                        exit_code=chk.exit_code,
                        stdout=redact_secrets(chk.stdout),
                        stderr=redact_secrets(chk.stderr),
                        passed=chk.passed,
                        input_snapshot_hash=chk.input_snapshot_hash,
                        post_check_snapshot_hash=chk.post_check_snapshot_hash,
                        termination_state=chk.termination_state,
                        cleanup_status=chk.cleanup_status,
                        appcontainer_profile=chk.appcontainer_profile,
                        integrity_error=chk.integrity_error,
                        timed_out=chk.timed_out,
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
            mcp_token_secret = CredentialStore.generate_opaque_token()
            mcp_expires_at = (
                datetime.now(UTC)
                + timedelta(seconds=max(60, int(clamped_cfg.timeout_seconds) + 60))
            ).isoformat()
            has_express_external_auth = _has_express_external_retrieval_authorization(
                mandate_decisions,
                envelope=dispatched_env,
            )
            has_wired_mcp_launcher = (
                bool(self.mcp_wired)
                and self.mcp_server_launcher is not None
                and self.mcp_server_launcher is not launch_execution_mcp_server
            )
            has_applicable_read_context = (
                any(p.strip() for p in dispatched_env.allowed_read_paths)
                or _has_verified_v2_recoverable_pointers(self.repo, dispatched_env)
            )

            allowed_tools = [
                "get_project_brief",
                "get_envelope_state",
                "get_governed_knowledge",
                "get_compiled_context",
            ]
            if (
                has_express_external_auth
                and has_wired_mcp_launcher
                and has_applicable_read_context
            ):
                allowed_tools.append("resolve_context_pointer")

            allowed_purposes = [TOOL_PURPOSE_MAP[t] for t in allowed_tools]

            _, mcp_cred = cred_store.issue_credential(
                raw_token=mcp_token_secret,
                client_id_institutional=f"mcp_exec:{record.id}",
                allowed_purposes=allowed_purposes,
                allowed_projects=[dispatched_env.project_id],
                allowed_tools=allowed_tools,
                expires_at=mcp_expires_at,
                grant_scope=GrantScope.EXECUTION_BOUND,
                mission_id=dispatched_env.mission_id,
                envelope_id=dispatched_env.id,
                execution_id=record.id,
            )
            mcp_token_id = mcp_cred.token_id
            mcp_dedicated_env = {
                "COCKPIT_DB_PATH": str(self.repo.db.db_path),
                "COCKPIT_MCP_TOKEN": mcp_token_secret,
                "COCKPIT_MCP_REQUIRE_EXECUTION_BOUND": "1",
            }
            if mcp_session_runner is not None:
                mcp_process = mcp_session_runner(dict(mcp_dedicated_env))
            elif enable_mcp:
                launcher = (
                    self.mcp_server_launcher
                    if self.mcp_server_launcher is not None
                    else launch_execution_mcp_server
                )
                mcp_process = launcher(dict(mcp_dedicated_env), cwd=repo_root)
                if mcp_process is not None and hasattr(mcp_process, "poll"):
                    early_rc = mcp_process.poll()
                    if early_rc is not None:
                        raise RuntimeError(
                            f"Servidor MCP encerrou prematuramente antes da execução (exit_code={early_rc})."
                        )
            runner_res = self.harness_runner(
                clamped_cfg,
                list(python_args),
                working_subdir="repo",
                pre_execution_hook=_pre_hook,
                post_execution_hook=_post_hook,
            )
            primary_res = runner_res
            extra_secrets = (mcp_token_secret,) if mcp_token_secret else ()
            safe_stdout = redact_secrets(primary_res.stdout, extra_secrets=extra_secrets)
            safe_stderr = redact_secrets(primary_res.stderr, extra_secrets=extra_secrets)

            mcp_failed, mcp_cleanup_reason = _cleanup_mcp_session()

            inspection = inspection_holder[0] if inspection_holder else None
            scope_res = scope_holder[0] if scope_holder else None
            oracle_paths_sorted = sorted(set(oracle_holder))
            self_modified_oracle = bool(oracle_paths_sorted)
            checks_ok = all(c.passed for c in checks_holder)
            all_checks_ran = len(checks_holder) == len(check_commands)

            capabilities_ok = (
                effective_egress_policy.mode != EgressMode.LOCAL_ONLY
                or (
                    primary_res.capability_count == 0
                    and primary_res.token_capability_count == 0
                    and primary_res.token_is_app_container is True
                )
            )
            succeeded = (
                primary_res.termination_state == TerminationState.TERMINATION_CONFIRMED
                and primary_res.evidence.cleanup == PhaseStatus.VERIFIED
                and not primary_res.cleanup_errors
                and not mcp_failed
                and capabilities_ok
                and not primary_res.timed_out
                and primary_res.exit_code == 0
                and inspection is not None
                and scope_res is not None
                and scope_res.allowed
                and not scope_res.patch_discarded
                and not inspection.diff_truncated
                and not self_modified_oracle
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
                    "input_snapshot_hash": c.input_snapshot_hash,
                    "post_check_snapshot_hash": c.post_check_snapshot_hash,
                    "termination_state": c.termination_state,
                    "cleanup_status": c.cleanup_status,
                    "appcontainer_profile": c.appcontainer_profile,
                    "integrity_error": c.integrity_error,
                    "timed_out": c.timed_out,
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
                        "primary_cleanup_status": "verified",
                        "self_modified_oracle": False,
                        "governance_verdict": GovernanceVerdict.ALLOW,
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
            violations_dicts: list[dict[str, Any]] = []
            if scope_res is not None:
                for v in scope_res.violations:
                    violations_dicts.append(
                        {
                            "code": "scope_violation",
                            "rel_path": v.rel_path,
                            "reason": redact_secrets(v.reason),
                        }
                    )
                for sf in scope_res.secret_findings:
                    rel_sf = (
                        sf.field_path[5:]
                        if sf.field_path.startswith("file:")
                        else sf.field_path
                    )
                    violations_dicts.append(
                        {
                            "code": "secret_detected",
                            "rel_path": rel_sf,
                            "reason": f"Segredo detectado ({sf.rule_name})",
                        }
                    )
            if self_modified_oracle:
                for p in oracle_paths_sorted:
                    violations_dicts.append(
                        {
                            "code": "self_modified_oracle",
                            "rel_path": p,
                            "reason": f"Alteração em caminho confiável de verificação: {p}",
                        }
                    )
            for err in post_check_error:
                violations_dicts.append(
                    {
                        "code": "post_check_integrity_error",
                        "rel_path": "",
                        "reason": redact_secrets(err, extra_secrets=extra_secrets),
                    }
                )
            if not capabilities_ok:
                violations_dicts.append(
                    {
                        "code": "capability_isolation_violation",
                        "rel_path": "",
                        "reason": "Isolamento AppContainer violado em modo LOCAL_ONLY (capabilities != 0 ou token não AppContainer).",
                    }
                )
            failure_reason = redact_secrets(
                self._build_failure_reason(
                    primary_res,
                    scope_res,
                    inspection,
                    checks_holder,
                    post_check_error,
                    oracle_paths_sorted,
                    capabilities_ok=capabilities_ok,
                ),
                extra_secrets=extra_secrets,
            )
            if mcp_failed and mcp_cleanup_reason:
                failure_reason = (
                    f"{failure_reason} | Cleanup MCP falhou: {mcp_cleanup_reason}"
                    if failure_reason
                    else f"Cleanup MCP falhou: {mcp_cleanup_reason}"
                )
            result_hash = inspection.result_state_hash if inspection else ""
            primary_cleanup_ok = (
                primary_res.evidence.cleanup == PhaseStatus.VERIFIED
                and not primary_res.cleanup_errors
                and not mcp_failed
            )
            primary_cleanup_status = "verified" if primary_cleanup_ok else "failed"
            scope_verified_ok = bool(
                scope_res is not None
                and scope_res.allowed
                and not scope_res.patch_discarded
                and inspection is not None
                and not inspection.diff_truncated
            )
            if self_modified_oracle:
                verdict = GovernanceVerdict.ESCALATE
            elif not primary_cleanup_ok:
                verdict = GovernanceVerdict.VERIFY
            else:
                verdict = classify_interrupted_verdict(
                    termination_state=primary_res.termination_state.value,
                    timed_out=primary_res.timed_out,
                    scope_allowed=scope_verified_ok,
                    violations=violations_dicts,
                    check_results=check_dicts,
                    result_state_hash=result_hash,
                    error_message=failure_reason,
                    primary_cleanup_status=primary_cleanup_status,
                )
            record = record.model_copy(
                update={
                    "result_state_hash": result_hash,
                    "termination_state": primary_res.termination_state.value,
                    "exit_code": primary_res.exit_code,
                    "stdout": safe_stdout,
                    "stderr": safe_stderr,
                    "output_truncated": primary_res.output_truncated,
                    "timed_out": primary_res.timed_out,
                    "scope_allowed": scope_verified_ok,
                    "patch_discarded": True,
                    "diff_text": "",
                    "violations": violations_dicts,
                    "check_results": check_dicts,
                    "evidence_ids": [],
                    "final_status": MissionEnvelopeStatus.INTERRUPTED,
                    "error_message": failure_reason,
                    "finished_at": now,
                    "primary_cleanup_status": primary_cleanup_status,
                    "self_modified_oracle": self_modified_oracle,
                    "governance_verdict": verdict,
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
            extra_secrets = (mcp_token_secret,) if mcp_token_secret else ()
            mcp_failed, mcp_cleanup_reason = _cleanup_mcp_session()
            safe_err = redact_secrets(
                f"Falha inesperada na execução: {exc}",
                extra_secrets=extra_secrets,
            )
            if mcp_failed and mcp_cleanup_reason:
                safe_err = f"{safe_err} | Cleanup MCP falhou: {mcp_cleanup_reason}"
            record = record.model_copy(
                update={
                    "termination_state": TerminationState.TERMINATION_UNCONFIRMED.value,
                    "scope_allowed": False,
                    "patch_discarded": True,
                    "diff_text": "",
                    "final_status": MissionEnvelopeStatus.INTERRUPTED,
                    "error_message": safe_err,
                    "finished_at": now,
                    "primary_cleanup_status": "failed" if mcp_failed else None,
                    "self_modified_oracle": False,
                    "governance_verdict": GovernanceVerdict.VERIFY,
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
            try:
                cleanup_exc: BaseException | None = None
                mcp_failed = False
                mcp_cleanup_reason = ""
                try:
                    mcp_failed, mcp_cleanup_reason = _cleanup_mcp_session()
                except BaseException as exc:  # noqa: BLE001
                    cleanup_exc = exc
                    mcp_failed = True
                    mcp_cleanup_reason = f"{type(exc).__name__}: {exc}"
                if not finalized:
                    current_env = self.repo.get_mission_envelope(dispatched_env.id)
                    if (
                        current_env is not None
                        and current_env.status == MissionEnvelopeStatus.DISPATCHED
                    ):
                        now = utc_now_iso()
                        fallback_err = "Execução interrompida antes da finalização."
                        if mcp_failed and mcp_cleanup_reason:
                            fallback_err = (
                                f"{fallback_err} | Cleanup MCP falhou: {mcp_cleanup_reason}"
                            )
                        fallback_rec = record.model_copy(
                            update={
                                "patch_discarded": True,
                                "diff_text": "",
                                "final_status": MissionEnvelopeStatus.INTERRUPTED,
                                "error_message": fallback_err,
                                "finished_at": now,
                                "primary_cleanup_status": "failed" if mcp_failed else None,
                                "self_modified_oracle": False,
                                "governance_verdict": GovernanceVerdict.VERIFY,
                            }
                        )
                        fallback_tr = MissionEnvelopeTransition(
                            envelope_id=dispatched_env.id,
                            from_status=MissionEnvelopeStatus.DISPATCHED,
                            to_status=MissionEnvelopeStatus.INTERRUPTED,
                            actor=actor,
                            decision_ref=dispatched_env.authorization_ref,
                            reason=fallback_err,
                            recorded_at=now,
                        )
                        self.repo.finalize_mission_execution_atomic(
                            fallback_rec,
                            transition=fallback_tr,
                        )
                if cleanup_exc is not None:
                    raise cleanup_exc
            finally:
                with _ACTIVE_EXECUTIONS_LOCK:
                    _ACTIVE_EXECUTIONS.discard((db_key, record.id))

    def reconcile_abandoned_executions(
        self,
        *,
        project_id: str | None = None,
        actor: str = "reconciler",
        exclude_execution_ids: Iterable[str] | None = None,
        min_age_seconds: float | None = None,
    ) -> list[MissionExecutionRecord]:
        """Reconcilia execuções presas em ``DISPATCHED`` após queda abrupta do controlador.

        A proteção automática contra interrupção de execuções ativas via registro em memória
        cobre apenas concorrência in-process (múltiplas threads e instâncias de
        ``MissionExecutorService`` no mesmo processo sobre o mesmo SQLite). Execuções em
        outros processos não são visíveis por esse registro; deployments multiprocess sobre
        o mesmo banco exigem mecanismo persistido (como lease/heartbeat).
        """
        abandoned = self.repo.list_abandoned_executions(project_id)
        db_key = _db_identity_key(self.repo.db)
        with _ACTIVE_EXECUTIONS_LOCK:
            active_ids = {eid for dk, eid in _ACTIVE_EXECUTIONS if dk == db_key}
        excluded = set(exclude_execution_ids or ()) | active_ids
        now_dt = datetime.now(UTC)
        now = now_dt.isoformat()
        cred_store = CredentialStore(self.repo.db)
        reconciled: list[MissionExecutionRecord] = []
        for rec in abandoned:
            if rec.id in excluded:
                continue
            if min_age_seconds is not None:
                try:
                    started_dt = datetime.fromisoformat(rec.started_at)
                    if started_dt.tzinfo is None:
                        started_dt = started_dt.replace(tzinfo=UTC)
                    if (now_dt - started_dt).total_seconds() < min_age_seconds:
                        continue
                except ValueError:
                    if min_age_seconds > 0:
                        logger.warning(
                            "Execução %s ignorada na reconciliação: started_at inválido (%r) com min_age_seconds=%s.",
                            rec.id,
                            rec.started_at,
                            min_age_seconds,
                        )
                        continue
            updated = rec.model_copy(
                update={
                    "termination_state": TerminationState.TERMINATION_UNCONFIRMED.value,
                    "scope_allowed": False,
                    "patch_discarded": True,
                    "diff_text": "",
                    "final_status": MissionEnvelopeStatus.INTERRUPTED,
                    "error_message": "Execução abandonada reconciliada para INTERRUPTED.",
                    "finished_at": now,
                    "self_modified_oracle": False,
                    "governance_verdict": GovernanceVerdict.VERIFY,
                }
            )
            env = self.repo.get_mission_envelope(rec.envelope_id)
            try:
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
                    self.repo.mark_mission_execution_interrupted_if_dispatched(updated)
            except ConcurrentModificationError:
                logger.info(
                    "Execução %s já transicionada concorrentemente durante reconciliação; pulando.",
                    rec.id,
                )
                continue
            cred_store.revoke_execution_bound_credentials(
                rec.id,
                revoked_by=actor,
                rationale="Reconciliação de execução abandonada em DISPATCHED.",
            )
            reconciled.append(updated)
        return reconciled

    def _resolve_and_validate_egress_policy(
        self,
        envelope: MissionEnvelope,
        egress_policy: EgressPolicy | None,
    ) -> EgressPolicy:
        """Determina o modo de egresso a partir das fontes que governam o Fluxo 2 e rejeita divergências.

        Nota: ``proposal_attempt_id`` representa proveniência de proposta do Fluxo 1 (que pode ter
        usado ``cloud_allowlisted`` para gerar a proposta) e não governa o egresso local do Fluxo 2.
        """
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
    ) -> tuple[MissionEnvelope, str, list[Decision], Package | None]:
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
        bound_pkg = _validate_bound_package_integrity(self.repo, envelope)
        if type(envelope.retry_budget) is not int or envelope.retry_budget not in (0, 1):
            raise ExecutionPreconditionError(
                f"retry_budget={envelope.retry_budget!r} não é suportado no executor atual; apenas 0 ou 1 são permitidos."
            )
        if envelope.stop_conditions:
            raise ExecutionPreconditionError(
                "stop_conditions não são suportadas no executor atual; apenas lista vazia é permitida."
            )

        auth_ref = (envelope.authorization_ref or "").strip()
        try:
            validated_decisions = validate_mandate_decisions(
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
        return envelope, base_commit_sha, validated_decisions, bound_pkg

    @staticmethod
    def _build_failure_reason(
        primary_res: AppContainerResult,
        scope_res: ScopeEnforcementResult | None,
        inspection: WorkspaceDiffResult | None,
        checks_holder: list[CheckCommandResult],
        post_check_error: list[str],
        oracle_paths: list[str] = (),
        *,
        capabilities_ok: bool = True,
    ) -> str:
        if primary_res.termination_state != TerminationState.TERMINATION_CONFIRMED:
            return f"Término não confirmado: {primary_res.termination_state.value}."
        if primary_res.evidence.cleanup != PhaseStatus.VERIFIED or primary_res.cleanup_errors:
            return f"Limpeza do AppContainer principal não verificada ({primary_res.evidence.cleanup.value})."
        if primary_res.timed_out:
            return "Execução excedeu o timeout configurado."
        if oracle_paths:
            return (
                "Oráculo de verificação potencialmente comprometido (self_modified_oracle): "
                + ", ".join(oracle_paths)
                + "."
            )
        if inspection is not None and inspection.diff_truncated:
            return "Diff truncado excedeu o limite permitido; patch descartado."
        if scope_res is not None and (not scope_res.allowed or scope_res.patch_discarded):
            return "Violação de escopo ou segredo detectado no diff; patch descartado."
        if post_check_error:
            return post_check_error[0]
        if not capabilities_ok:
            return "Isolamento AppContainer violado em modo LOCAL_ONLY; patch descartado."
        if primary_res.exit_code != 0:
            return f"Processo retornou exit_code={primary_res.exit_code}."
        if any(not c.passed for c in checks_holder):
            failed = [c.executable for c in checks_holder if not c.passed]
            return f"Falha em required_checks: {', '.join(failed)}."
        return "Execução interrompida por falha de verificação."
