"""Serviço de integração governada de patches isolados no repositório principal (L3-3 / Contrato 4.4)."""

from __future__ import annotations

import re
import subprocess
import threading
from pathlib import Path

from cockpit.domain.enums import (
    GovernanceVerdict,
    IntegrationDecisionAction,
    IntegrationStatus,
    MissionEnvelopeStatus,
)
from cockpit.domain.models import (
    MissionEnvelope,
    MissionExecutionRecord,
    WorkspaceIntegrationEvent,
    WorkspaceIntegrationRecord,
    utc_now_iso,
)
from cockpit.domain.security import compute_content_hash, detect_secrets, redact_secrets
from cockpit.harness.win_appcontainer import TerminationState
from cockpit.repositories.store import CockpitRepository, ConcurrentModificationError
from cockpit.services.mission_envelope import (
    EnvelopeValidationError,
    MandateDecisionErrorCode,
    MandateDecisionValidationError,
    normalize_workspace_relpath,
    paths_overlap,
    validate_decision_record,
    validate_mandate_decisions,
)
from cockpit.services.repo_root_guard import (
    RepoRootValidationError,
    resolve_trusted_repo_root,
)
from cockpit.services.workspace_isolation import (
    WorkspaceContainmentViolation,
    _assert_not_link_or_reparse,
    is_within_path,
)

DEFAULT_APPLY_TIMEOUT_SECONDS = 30.0
_REPO_LOCKS_GUARD = threading.Lock()
_REPO_LOCKS: dict[str, threading.Lock] = {}
_ALLOWED_FILE_MODES = {"100644", "100755"}
_MODE_LINE_RE = re.compile(r"^(?:new file mode|deleted file mode|old mode|new mode)\s+(\d+)$")
_INDEX_MODE_RE = re.compile(r"^index\s+[0-9a-fA-F]+\.\.[0-9a-fA-F]+(?:\s+(\d+))?$")


def _get_repo_lock(repo_root: Path) -> threading.Lock:
    key = str(repo_root.resolve()).casefold()
    with _REPO_LOCKS_GUARD:
        lock = _REPO_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _REPO_LOCKS[key] = lock
        return lock


class WorkspaceIntegrationError(RuntimeError):
    """Erro base para decisões e aplicação governada de patches."""


class IntegrationNotFoundError(WorkspaceIntegrationError):
    """Execução ou envelope não encontrado."""


class IntegrationValidationError(WorkspaceIntegrationError):
    """Violação de integridade, caminho malicioso, segredo ou payload inválido."""


class IntegrationConflictError(WorkspaceIntegrationError):
    """Conflito de estado ou tentativa de reaplicação/concorrência."""


class IntegrationDriftError(WorkspaceIntegrationError):
    """Deriva de HEAD ou conflito local nos arquivos-alvo (Contrato 4.4)."""


def extract_target_paths_from_diff(diff_text: str) -> list[str]:
    """Extrai e valida caminhos-alvo, modos e formato de um unified diff sem confiar no cliente."""
    paths: list[str] = []
    seen: set[str] = set()
    for line in diff_text.splitlines():
        if line.startswith(("rename from ", "rename to ", "copy from ", "copy to ")):
            raise IntegrationValidationError(
                f"Formato de diff não suportado (rename/copy): {line!r}"
            )
        if line.startswith("GIT binary patch"):
            raise IntegrationValidationError("Patch binário GIT não suportado para integração.")

        mode_match = _MODE_LINE_RE.match(line)
        if mode_match:
            mode = mode_match.group(1)
            if mode not in _ALLOWED_FILE_MODES:
                raise IntegrationValidationError(
                    f"Modo de arquivo não autorizado no diff ({mode!r}): {line!r}"
                )
            continue

        idx_match = _INDEX_MODE_RE.match(line)
        if idx_match and idx_match.group(1) is not None:
            mode = idx_match.group(1)
            if mode not in _ALLOWED_FILE_MODES:
                raise IntegrationValidationError(
                    f"Modo de arquivo não autorizado no índice do diff ({mode!r})."
                )
            continue

        candidate: str | None = None
        if line.startswith("diff --git "):
            parts = line.split(" ", 3)
            if len(parts) == 4 and parts[3].startswith("b/"):
                candidate = parts[3][2:]
        elif line.startswith("+++ "):
            raw = line[4:].strip()
            if raw == "/dev/null":
                continue
            if raw.startswith("b/"):
                raw = raw[2:]
            candidate = raw
        elif line.startswith("--- "):
            raw = line[4:].strip()
            if raw == "/dev/null":
                continue
            if raw.startswith("a/"):
                raw = raw[2:]
            candidate = raw

        if candidate is not None:
            try:
                norm = normalize_workspace_relpath(candidate)
            except EnvelopeValidationError as exc:
                raise IntegrationValidationError(
                    f"Caminho inválido no diff ({candidate!r}): {exc}"
                ) from exc
            if norm == ".git" or norm.startswith(".git/"):
                raise IntegrationValidationError(f"Caminho .git proibido no diff: {norm!r}")
            key = norm.casefold()
            if key not in seen:
                seen.add(key)
                paths.append(norm)
    if not paths:
        raise IntegrationValidationError("Diff não contém nenhum caminho-alvo válido.")
    return paths


def _run_git(
    repo_root: Path,
    args: list[str],
    *,
    input_bytes: bytes | None = None,
    timeout: float = DEFAULT_APPLY_TIMEOUT_SECONDS,
) -> subprocess.CompletedProcess[bytes]:
    try:
        return subprocess.run(
            ["git", "-C", str(repo_root), *args],
            input=input_bytes,
            capture_output=True,
            shell=False,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise WorkspaceIntegrationError(f"Falha ao executar git {args!r}: {exc}") from exc


def _assert_safe_target_components(repo_root: Path, target_paths: list[str]) -> None:
    """Rejeita symlinks, junctions e reparse points em ``repo_root`` e nos caminhos-alvo."""
    _assert_not_link_or_reparse(repo_root)
    if not repo_root.is_dir():
        raise IntegrationValidationError(f"Repositório principal inexistente: {repo_root}")
    for rel in target_paths:
        current = repo_root
        for part in rel.split("/"):
            current = current / part
            if current.exists() or current.is_symlink():
                _assert_not_link_or_reparse(current)


def _assert_repo_toplevel_and_no_drift(
    repo_root: Path,
    *,
    expected_base_commit_sha: str,
    target_paths: list[str],
) -> str:
    """Valida toplevel exato, HEAD == base_commit_sha e ausência de dirty state nos alvos."""
    top_proc = _run_git(repo_root, ["rev-parse", "--show-toplevel"])
    if top_proc.returncode != 0:
        raise IntegrationValidationError("repo_root não é um repositório Git válido.")
    top_path = Path(top_proc.stdout.decode("utf-8", errors="replace").strip()).resolve()
    if repo_root.resolve() != top_path:
        raise IntegrationValidationError(
            f"repo_root ({repo_root.resolve()}) deve coincidir com a raiz Git ({top_path})."
        )

    head_proc = _run_git(repo_root, ["rev-parse", "--verify", "HEAD"])
    if head_proc.returncode != 0:
        raise IntegrationDriftError("Não foi possível verificar HEAD no repositório principal.")
    observed_head = head_proc.stdout.decode("utf-8", errors="replace").strip()
    if observed_head != expected_base_commit_sha:
        raise IntegrationDriftError(
            f"Deriva detectada: HEAD atual ({observed_head[:12]}) diverge de "
            f"base_commit_sha ({expected_base_commit_sha[:12]})."
        )

    status_proc = _run_git(repo_root, ["status", "--porcelain", "--", *target_paths])
    if status_proc.returncode != 0:
        raise IntegrationDriftError("Falha ao verificar status dos arquivos-alvo no repositório.")
    dirty_targets = status_proc.stdout.decode("utf-8", errors="replace").strip()
    if dirty_targets:
        raise IntegrationDriftError(
            "Arquivos-alvo possuem modificações locais ou colisões no repositório principal."
        )
    return observed_head


class WorkspaceIntegrationService:
    """Governa decisões humanas e aplicação segura de patches isolados no projeto principal."""

    def __init__(self, repo: CockpitRepository) -> None:
        self.repo = repo

    def get_integration_state(
        self, execution_id: str
    ) -> tuple[WorkspaceIntegrationRecord | None, list[WorkspaceIntegrationEvent]]:
        if self.repo.get_mission_execution(execution_id) is None:
            raise IntegrationNotFoundError(f"Execução {execution_id!r} não encontrada.")
        return (
            self.repo.get_workspace_integration_by_execution(execution_id),
            self.repo.list_workspace_integration_events(execution_id),
        )

    def decide_and_integrate(
        self,
        execution_id: str,
        *,
        action: IntegrationDecisionAction,
        decided_by: str,
        rationale: str,
        repo_root: Path | None = None,
        decision_ref: str | None = None,
        auth_audit: dict[str, str | None] | None = None,
    ) -> tuple[WorkspaceIntegrationRecord, list[WorkspaceIntegrationEvent]]:
        """Executa decisão humana explícita (aplicar, rejeitar ou reter) com ledger imutável."""
        if not decided_by.strip() or not rationale.strip():
            raise IntegrationValidationError("decided_by e rationale são obrigatórios.")

        execution, _envelope, target_paths, patch_hash = self._validate_execution_and_patch(
            execution_id,
            decision_ref=decision_ref,
            require_valid_mandate=(action == IntegrationDecisionAction.ACCEPT_AND_APPLY),
        )
        now = utc_now_iso()

        if action in {
            IntegrationDecisionAction.HOLD_FOR_REVIEW,
            IntegrationDecisionAction.REJECT_AND_DISCARD,
        }:
            to_status = (
                IntegrationStatus.HELD
                if action == IntegrationDecisionAction.HOLD_FOR_REVIEW
                else IntegrationStatus.REJECTED
            )
            record = WorkspaceIntegrationRecord(
                execution_id=execution.id,
                project_id=execution.project_id,
                envelope_id=execution.envelope_id,
                status=to_status,
                patch_hash=patch_hash,
                expected_base_commit_sha=execution.base_commit_sha,
                target_paths=target_paths,
                decided_by=decided_by,
                decision_ref=decision_ref,
                rationale=rationale,
                created_at=now,
                updated_at=now,
            )
            audit = auth_audit or {}
            event = WorkspaceIntegrationEvent(
                integration_id=record.id,
                execution_id=execution.id,
                action=action.value,
                from_status=None,
                to_status=to_status,
                actor=decided_by,
                decision_ref=decision_ref,
                rationale=rationale,
                recorded_at=now,
                declared_actor=audit.get("declared_actor", decided_by),
                authenticated_principal=audit.get("authenticated_principal"),
                auth_mechanism=audit.get("auth_mechanism"),
                human_confirmation_evidence=audit.get("human_confirmation_evidence"),
            )
            try:
                saved = self.repo.upsert_workspace_integration_atomic(
                    record,
                    event,
                    allowed_from_statuses={
                        IntegrationStatus.HELD,
                        IntegrationStatus.DRIFT_BLOCKED,
                    },
                )
            except ConcurrentModificationError as exc:
                raise IntegrationConflictError(str(exc)) from exc
            return saved, self.repo.list_workspace_integration_events(execution.id)

        # ACCEPT_AND_APPLY: exige repo_root válido e toplevel exato antes do claim
        if repo_root is None:
            raise IntegrationValidationError(
                "repo_root é obrigatório para aceitar e aplicar o patch."
            )
        try:
            _assert_safe_target_components(repo_root, target_paths)
        except WorkspaceContainmentViolation as exc:
            raise IntegrationValidationError(str(exc)) from exc

        top_proc = _run_git(repo_root, ["rev-parse", "--show-toplevel"])
        if top_proc.returncode != 0:
            raise IntegrationValidationError("repo_root não é um repositório Git válido.")
        top_path = Path(top_proc.stdout.decode("utf-8", errors="replace").strip()).resolve()
        if repo_root.resolve() != top_path:
            raise IntegrationValidationError(
                f"repo_root ({repo_root.resolve()}) deve coincidir com a raiz Git ({top_path})."
            )

        repo_lock = _get_repo_lock(repo_root)
        with repo_lock:
            claim_rec = WorkspaceIntegrationRecord(
                execution_id=execution.id,
                project_id=execution.project_id,
                envelope_id=execution.envelope_id,
                status=IntegrationStatus.APPLYING,
                patch_hash=patch_hash,
                expected_base_commit_sha=execution.base_commit_sha,
                target_paths=target_paths,
                decided_by=decided_by,
                decision_ref=decision_ref,
                rationale=rationale,
                created_at=now,
                updated_at=now,
            )
            audit = auth_audit or {}
            claim_event = WorkspaceIntegrationEvent(
                integration_id=claim_rec.id,
                execution_id=execution.id,
                action=action.value,
                from_status=None,
                to_status=IntegrationStatus.APPLYING,
                actor=decided_by,
                decision_ref=decision_ref,
                rationale=rationale,
                recorded_at=now,
                declared_actor=audit.get("declared_actor", decided_by),
                authenticated_principal=audit.get("authenticated_principal"),
                auth_mechanism=audit.get("auth_mechanism"),
                human_confirmation_evidence=audit.get("human_confirmation_evidence"),
            )
            try:
                claimed = self.repo.upsert_workspace_integration_atomic(
                    claim_rec,
                    claim_event,
                    allowed_from_statuses={
                        IntegrationStatus.HELD,
                        IntegrationStatus.DRIFT_BLOCKED,
                    },
                )
            except ConcurrentModificationError as exc:
                raise IntegrationConflictError(str(exc)) from exc

            observed_head = ""
            try:
                # 1. Anti-deriva pré-check
                observed_head = _assert_repo_toplevel_and_no_drift(
                    repo_root,
                    expected_base_commit_sha=execution.base_commit_sha,
                    target_paths=target_paths,
                )

                # 2. git apply --check antes de aplicar
                diff_bytes = execution.diff_text.encode("utf-8")
                check_proc = _run_git(repo_root, ["apply", "--check", "-"], input_bytes=diff_bytes)
                if check_proc.returncode != 0:
                    err_txt = redact_secrets(
                        check_proc.stderr.decode("utf-8", errors="replace").strip()
                    )
                    raise IntegrationDriftError(
                        f"git apply --check falhou: {err_txt or 'conflito de patch'}"
                    )

                # 3. Revalidação anti-deriva e anti-symlink imediatamente antes de git apply
                observed_head = _assert_repo_toplevel_and_no_drift(
                    repo_root,
                    expected_base_commit_sha=execution.base_commit_sha,
                    target_paths=target_paths,
                )
                try:
                    _assert_safe_target_components(repo_root, target_paths)
                except WorkspaceContainmentViolation as exc:
                    raise IntegrationDriftError(str(exc)) from exc

                # 4. git apply (working tree apenas, sem commit, sem push, sem --unsafe-paths)
                apply_proc = _run_git(repo_root, ["apply", "-"], input_bytes=diff_bytes)
                if apply_proc.returncode != 0:
                    err_txt = redact_secrets(
                        apply_proc.stderr.decode("utf-8", errors="replace").strip()
                    )
                    raise WorkspaceIntegrationError(
                        f"git apply falhou após --check: {err_txt or 'erro desconhecido'}"
                    )

                done_ts = utc_now_iso()
                done_event = WorkspaceIntegrationEvent(
                    integration_id=claimed.id,
                    execution_id=execution.id,
                    action="applied_to_working_tree",
                    from_status=IntegrationStatus.APPLYING,
                    to_status=IntegrationStatus.APPLIED,
                    actor=decided_by,
                    decision_ref=decision_ref,
                    rationale=rationale,
                    observed_head_sha=observed_head,
                    recorded_at=done_ts,
                    declared_actor=audit.get("declared_actor", decided_by),
                    authenticated_principal=audit.get("authenticated_principal"),
                    auth_mechanism=audit.get("auth_mechanism"),
                    human_confirmation_evidence=audit.get("human_confirmation_evidence"),
                )
                saved = self.repo.finalize_workspace_integration_atomic(
                    execution.id,
                    expected_from_status=IntegrationStatus.APPLYING,
                    new_status=IntegrationStatus.APPLIED,
                    observed_head_sha=observed_head,
                    error_message="",
                    event=done_event,
                )
                return saved, self.repo.list_workspace_integration_events(execution.id)

            except IntegrationDriftError as exc:
                err_msg = redact_secrets(str(exc))
                drift_ts = utc_now_iso()
                drift_event = WorkspaceIntegrationEvent(
                    integration_id=claimed.id,
                    execution_id=execution.id,
                    action="drift_blocked",
                    from_status=IntegrationStatus.APPLYING,
                    to_status=IntegrationStatus.DRIFT_BLOCKED,
                    actor=decided_by,
                    decision_ref=decision_ref,
                    rationale=err_msg,
                    observed_head_sha=observed_head,
                    recorded_at=drift_ts,
                )
                self.repo.finalize_workspace_integration_atomic(
                    execution.id,
                    expected_from_status=IntegrationStatus.APPLYING,
                    new_status=IntegrationStatus.DRIFT_BLOCKED,
                    observed_head_sha=observed_head,
                    error_message=err_msg,
                    event=drift_event,
                )
                raise
            except Exception as exc:
                err_msg = redact_secrets(str(exc))
                fail_ts = utc_now_iso()
                fail_event = WorkspaceIntegrationEvent(
                    integration_id=claimed.id,
                    execution_id=execution.id,
                    action="apply_failed",
                    from_status=IntegrationStatus.APPLYING,
                    to_status=IntegrationStatus.APPLY_FAILED,
                    actor=decided_by,
                    decision_ref=decision_ref,
                    rationale=err_msg,
                    observed_head_sha=observed_head,
                    recorded_at=fail_ts,
                )
                self.repo.finalize_workspace_integration_atomic(
                    execution.id,
                    expected_from_status=IntegrationStatus.APPLYING,
                    new_status=IntegrationStatus.APPLY_FAILED,
                    observed_head_sha=observed_head,
                    error_message=err_msg,
                    event=fail_event,
                )
                if isinstance(exc, WorkspaceIntegrationError):
                    raise
                raise WorkspaceIntegrationError(err_msg) from exc

    def reconcile_integration(
        self,
        execution_id: str,
        *,
        actor: str = "reconciler",
        rationale: str = "Reconciliação após falha/interrupção na aplicação.",
        repo_root: Path | None = None,
    ) -> tuple[WorkspaceIntegrationRecord, list[WorkspaceIntegrationEvent]]:
        """Reconcilia integração presa em ``APPLYING`` ou ``APPLY_FAILED``.

        Se não for possível provar inequivocamente que o patch NÃO foi aplicado
        (``HEAD == expected_base_commit_sha``, alvos 100% limpos e ``git apply --check`` ok),
        transiciona para ``OUTCOME_UNKNOWN`` (bloqueado contra reaplicação).
        """
        current = self.repo.get_workspace_integration_by_execution(execution_id)
        if current is None:
            raise IntegrationNotFoundError(
                f"Integração não encontrada para execução {execution_id!r}."
            )

        validated_repo_root: Path | None = None
        if repo_root is not None:
            project = self.repo.get_project(current.project_id)
            trusted_source_root = project.source_root if project is not None else None
            try:
                validated_repo_root = resolve_trusted_repo_root(
                    trusted_source_root,
                    str(repo_root),
                )
            except RepoRootValidationError as exc:
                raise IntegrationValidationError(str(exc)) from exc

        if current.status not in {IntegrationStatus.APPLYING, IntegrationStatus.APPLY_FAILED}:
            return current, self.repo.list_workspace_integration_events(execution_id)

        execution = self.repo.get_mission_execution(execution_id)
        observed_head = current.observed_head_sha
        proved_unapplied = False
        note = rationale

        if validated_repo_root is not None and validated_repo_root.is_dir() and execution is not None:
            try:
                observed_head = _assert_repo_toplevel_and_no_drift(
                    validated_repo_root,
                    expected_base_commit_sha=current.expected_base_commit_sha,
                    target_paths=current.target_paths,
                )
                check_proc = _run_git(
                    validated_repo_root,
                    ["apply", "--check", "-"],
                    input_bytes=execution.diff_text.encode("utf-8"),
                )
                if check_proc.returncode == 0:
                    proved_unapplied = True
                    note = f"{rationale} (comprovado não aplicado; liberado para nova decisão)"
                else:
                    note = f"{rationale} (git apply --check falhou; resultado incerto)"
            except WorkspaceIntegrationError as exc:
                note = f"{rationale} ({exc}; resultado incerto)"
        else:
            note = f"{rationale} (repositório não inspecionado; resultado incerto)"

        target_status = (
            IntegrationStatus.HELD if proved_unapplied else IntegrationStatus.OUTCOME_UNKNOWN
        )
        now = utc_now_iso()
        rec_event = WorkspaceIntegrationEvent(
            integration_id=current.id,
            execution_id=execution_id,
            action="reconciled",
            from_status=current.status,
            to_status=target_status,
            actor=actor,
            decision_ref=current.decision_ref,
            rationale=note,
            observed_head_sha=observed_head,
            recorded_at=now,
        )
        try:
            updated = self.repo.finalize_workspace_integration_atomic(
                execution_id,
                expected_from_status=current.status,
                new_status=target_status,
                observed_head_sha=observed_head,
                error_message=note,
                event=rec_event,
            )
        except ConcurrentModificationError as exc:
            raise IntegrationConflictError(str(exc)) from exc
        return updated, self.repo.list_workspace_integration_events(execution_id)

    def _validate_execution_and_patch(
        self,
        execution_id: str,
        *,
        decision_ref: str | None,
        require_valid_mandate: bool = True,
    ) -> tuple[MissionExecutionRecord, MissionEnvelope, list[str], str]:
        execution = self.repo.get_mission_execution(execution_id)
        if execution is None:
            raise IntegrationNotFoundError(f"Execução {execution_id!r} não encontrada.")
        if execution.final_status != MissionEnvelopeStatus.COMPLETED:
            raise IntegrationConflictError(
                f"Integração exige execução COMPLETED; atual é {execution.final_status.value!r}."
            )
        if execution.self_modified_oracle:
            raise IntegrationConflictError(
                "Execução com oráculo comprometido (self_modified_oracle=True) não pode ser integrada."
            )
        if execution.governance_verdict != GovernanceVerdict.ALLOW:
            verdict_val = (
                execution.governance_verdict.value
                if execution.governance_verdict is not None
                else None
            )
            raise IntegrationConflictError(
                f"Integração exige governance_verdict=ALLOW; atual é {verdict_val!r}."
            )
        if execution.termination_state != TerminationState.TERMINATION_CONFIRMED.value:
            raise IntegrationConflictError(
                f"Integração exige termination_confirmed; atual é {execution.termination_state!r}."
            )
        if not execution.scope_allowed or execution.patch_discarded:
            raise IntegrationConflictError(
                "Patch descartado ou fora de escopo não pode ser integrado."
            )
        if not execution.diff_text.strip():
            raise IntegrationValidationError("Execução não possui diff_text válido para integrar.")
        if detect_secrets(execution.diff_text):
            raise IntegrationValidationError(
                "Possível segredo detectado no diff; integração bloqueada."
            )

        envelope = self.repo.get_mission_envelope(execution.envelope_id)
        if envelope is None:
            raise IntegrationNotFoundError(f"MissionEnvelope {execution.envelope_id!r} não encontrado.")
        if not envelope.verify_integrity():
            raise IntegrationValidationError(
                f"Falha de integridade no envelope {envelope.id}; integração bloqueada."
            )

        try:
            if require_valid_mandate:
                validate_mandate_decisions(
                    self.repo,
                    project_id=execution.project_id,
                    authorization_ref=envelope.authorization_ref or "",
                    decision_ids=envelope.decision_ids,
                )
            if decision_ref is not None:
                validate_decision_record(
                    self.repo,
                    project_id=execution.project_id,
                    decision_ref=decision_ref,
                    label="Decisão",
                )
        except MandateDecisionValidationError as exc:
            if exc.code in {
                MandateDecisionErrorCode.INVALID_REF,
                MandateDecisionErrorCode.NOT_FOUND,
            }:
                raise IntegrationValidationError(str(exc)) from exc
            raise IntegrationConflictError(str(exc)) from exc

        target_paths = extract_target_paths_from_diff(execution.diff_text)
        allowed_norm = [normalize_workspace_relpath(p) for p in envelope.allowed_write_paths]
        forbidden_norm = [normalize_workspace_relpath(p) for p in envelope.forbidden_paths]
        for target in target_paths:
            if not any(is_within_path(target, allowed) for allowed in allowed_norm):
                raise IntegrationValidationError(
                    f"Caminho {target!r} no diff está fora de allowed_write_paths."
                )
            if any(paths_overlap(target, forb) for forb in forbidden_norm):
                raise IntegrationValidationError(
                    f"Caminho {target!r} no diff colide com forbidden_paths."
                )

        patch_hash = compute_content_hash(execution.diff_text)
        return execution, envelope, target_paths, patch_hash
