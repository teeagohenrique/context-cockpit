"""Serviço autônomo de propostas governadas (Fluxo 1 — estritamente ``proposal_only``)."""

from __future__ import annotations

import contextlib
import hashlib
import os
import tempfile
import threading
import time
import unicodedata
from enum import StrEnum
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from cockpit.domain.enums import EvidenceSourceType, MissionEnvelopeStatus
from cockpit.domain.models import Evidence, MissionEnvelope, new_id, utc_now_iso
from cockpit.domain.security import (
    canonical_json,
    compute_content_hash,
    detect_secrets,
    redact_secrets,
)
from cockpit.export.renderer import render_package_markdown
from cockpit.repositories.store import CockpitRepository, ConcurrentModificationError
from cockpit.services.agent_gateway import (
    AgentProposalRequest,
    AgentProposalResult,
    AgentProposalStatus,
    ExternalAgentAdapter,
    compute_proposal_request_hash,
)
from cockpit.services.egress_governance import (
    EgressDecision,
    EgressMode,
    EgressPackage,
    EgressPolicy,
    EgressTarget,
    compute_egress_package_hash,
    evaluate_egress_policy,
    normalize_endpoint,
    verify_sealed_egress,
)
from cockpit.services.mission_envelope import (
    EnvelopeIntegrityError,
    EnvelopeNotFoundError,
    EnvelopeStateError,
    EnvelopeValidationError,
    normalize_workspace_relpath,
    paths_overlap,
    validate_bound_package_integrity,
)
from cockpit.services.observability_correlation import (
    AttemptOutcomeStatus,
    DurationSource,
    MetricSource,
    ProposalAttemptRecord,
    record_proposal_attempt,
)
from cockpit.services.workspace_isolation import (
    WorkspaceIsolationError,
    _cleanup_workspace_dir,
    materialize_isolated_workspace,
    verify_workspace_bytes_integrity,
)

_FILE_ATTRIBUTE_REPARSE_POINT = 0x0400
_RETRY_INFLIGHT_LOCK = threading.Lock()
_RETRY_INFLIGHT_KEYS: set[tuple[str, str]] = set()


def _db_identity_key(db: Any) -> str:
    raw_path = getattr(db, "db_path", None)
    if raw_path is not None and str(raw_path) != ":memory:":
        return str(Path(str(raw_path)).resolve())
    return f"mem:{id(db)}"


class EgressBlockedError(RuntimeError):
    """Bloqueio fail-closed do Dispatch Gate antes de qualquer chamada externa."""

    def __init__(self, reason_code: str, message: str, decision: EgressDecision | None = None) -> None:
        super().__init__(message)
        self.reason_code = reason_code
        self.decision = decision


class ResolutionKind(StrEnum):
    CONTINUE_AUTONOMOUSLY = "CONTINUE_AUTONOMOUSLY"
    RETRY_AUTONOMOUSLY = "RETRY_AUTONOMOUSLY"
    BLOCK_EFFECT = "BLOCK_EFFECT"
    REQUEST_HUMAN_DECISION = "REQUEST_HUMAN_DECISION"
    STOP_MISSION = "STOP_MISSION"


class AuthorizedEffectKind(StrEnum):
    NONE = "none"
    PREPARE_HUMAN_REVIEW = "prepare_human_review"
    RETRY_PROPOSAL = "retry_proposal"
    AWAIT_EXECUTION_AUTHORIZATION = "await_execution_authorization"
    READY_FOR_FLOW_2_EXECUTION = "ready_for_flow_2_execution"


class NextAuthorizedEffect(BaseModel):
    model_config = ConfigDict(extra="forbid")

    effect_kind: AuthorizedEffectKind
    requires_execution_authorization: bool = True
    execution_authorized: Literal[False] = False
    description: str


class ProposalEvaluationResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    attempt_id: str
    trace_id: str
    attempt_number: int
    project_id: str
    mission_id: str
    envelope_id: str
    envelope_hash: str
    execution_kind: Literal["proposal_only"] = "proposal_only"
    mission_completed: Literal[False] = False
    patch_integrated: Literal[False] = False
    proposal_valid: bool
    execution_authorized: Literal[False] = False
    resolution_kind: ResolutionKind
    intervention_required: bool
    intervention_reason: str | None = None
    verified_automatically: list[str] = Field(default_factory=list)
    unverified_checks: list[str] = Field(default_factory=list)
    policy_exceptions: list[str] = Field(default_factory=list)
    retryable_technical_error: bool = False
    technical_errors: list[str] = Field(default_factory=list)
    next_authorized_effect: NextAuthorizedEffect
    request_hash: str
    context_hash: str
    output_hash: str
    evidence_id: str | None = None
    adapter_result: AgentProposalResult | None = None
    human_summary: dict[str, Any] = Field(default_factory=dict)


def _normalize_trace_id(trace_id: str | None) -> str:
    if trace_id is None:
        return new_id("trc")
    if not isinstance(trace_id, str):
        raise ValueError("trace_id deve ser uma string válida.")
    cleaned = trace_id.strip()
    if (
        not cleaned
        or len(cleaned) > 128
        or any(ch.isspace() or unicodedata.category(ch) == "Cc" for ch in cleaned)
    ):
        raise ValueError(
            "trace_id inválido: deve ter 1..128 caracteres sem NUL, controle ou espaços internos."
        )
    return cleaned


def _classify_attempt_outcome(
    *,
    proposal_valid: bool,
    policy_exceptions: list[str],
    adapter_result: AgentProposalResult | None,
    mission_unrecoverable_reason: str | None,
    human_decision_requested: str | None,
) -> tuple[AttemptOutcomeStatus, bool | None]:
    if proposal_valid:
        return AttemptOutcomeStatus.PROPOSAL_VALID, True
    if (
        policy_exceptions
        or mission_unrecoverable_reason
        or human_decision_requested
        or (
            adapter_result is not None
            and adapter_result.status
            in {
                AgentProposalStatus.SECRET_BLOCKED,
                AgentProposalStatus.PROJECT_MUTATION_DETECTED,
                AgentProposalStatus.CANCELLED,
                AgentProposalStatus.TERMINATION_UNCONFIRMED,
            }
        )
    ):
        return AttemptOutcomeStatus.PROPOSAL_INVALID, False
    if adapter_result is not None and adapter_result.status in {
        AgentProposalStatus.AGENT_FAILED,
        AgentProposalStatus.TIMED_OUT,
    }:
        return AttemptOutcomeStatus.ADAPTER_ERROR, None
    if adapter_result is not None and (
        adapter_result.status == AgentProposalStatus.INVALID_OUTPUT
        or adapter_result.output_truncated
        or (
            adapter_result.status == AgentProposalStatus.PROPOSAL_READY
            and adapter_result.proposed_plan is None
            and not (adapter_result.proposed_patch_summary or "").strip()
        )
    ):
        return AttemptOutcomeStatus.INVALID_OUTPUT, None
    return AttemptOutcomeStatus.ADAPTER_ERROR, None


def _is_symlink_or_reparse(path: Path) -> bool:
    if not path.exists() and not path.is_symlink():
        return False
    if path.is_symlink():
        return True
    st = os.lstat(path)
    attrs = getattr(st, "st_file_attributes", 0)
    return bool(attrs & _FILE_ATTRIBUTE_REPARSE_POINT)


def _check_proposed_paths(
    proposed_files: list[str],
    envelope: MissionEnvelope,
    repo_root: Path | None,
) -> tuple[list[str], list[str]]:
    """Valida caminhos propostos contra allowed_write_paths, forbidden_paths, traversal e symlinks.

    Retorna (policy_exceptions, unverified_checks).
    """
    exceptions: list[str] = []
    unverified: list[str] = []
    seen_casefold: set[str] = set()

    for raw in proposed_files:
        if not isinstance(raw, str) or not raw.strip() or "\x00" in raw:
            exceptions.append(f"Caminho inválido ou vazio: {raw!r}")
            continue
        if Path(raw).is_absolute() or ":" in raw or raw.startswith("/"):
            exceptions.append(f"Caminho absoluto/drive proibido na proposta: {raw!r}")
            continue
        try:
            norm = normalize_workspace_relpath(raw)
        except EnvelopeValidationError as exc:
            exceptions.append(f"Caminho inválido ({exc}): {raw!r}")
            continue

        if norm.lower() in seen_casefold:
            exceptions.append(f"Colisão de capitalização entre caminhos propostos: {norm!r}")
            continue
        seen_casefold.add(norm.lower())

        if any(paths_overlap(norm, f_path) for f_path in envelope.forbidden_paths):
            exceptions.append(f"Violação de forbidden_paths: {norm!r}")
            continue

        if envelope.allowed_write_paths and not any(
            paths_overlap(norm, a_path) for a_path in envelope.allowed_write_paths
        ):
            exceptions.append(f"Escrita fora de allowed_write_paths: {norm!r}")
            continue

        if repo_root is not None:
            resolved_root = repo_root.resolve()
            cur = repo_root
            symlink_found = _is_symlink_or_reparse(cur)
            for part in Path(norm).parts:
                cur = cur / part
                if _is_symlink_or_reparse(cur):
                    symlink_found = True
                    break
            if symlink_found:
                exceptions.append(f"Symlink ou reparse point detectado no caminho: {norm!r}")
                continue
            target = (repo_root / norm).resolve()
            if resolved_root not in target.parents and target != resolved_root:
                exceptions.append(f"Escape do workspace detectado: {norm!r}")
                continue

    if repo_root is None:
        unverified.append("filesystem_symlink_check_not_run_without_repo_root")
    unverified.append("runtime_os_isolation_not_exercised_in_proposal_only")
    unverified.append("runtime_tests_not_executed_in_proposal_only")
    return exceptions, unverified


class AgentProposalService:
    """Orquestra o Fluxo 1 (proposta autônoma com autoverificação fail-closed)."""

    def __init__(
        self,
        repo: CockpitRepository,
        adapter: ExternalAgentAdapter,
        *,
        egress_policy: EgressPolicy | None = None,
        allow_unverified_test_adapter: bool = False,
    ) -> None:
        self.repo = repo
        self.adapter = adapter
        self.egress_policy = egress_policy
        self.allow_unverified_test_adapter = allow_unverified_test_adapter

    def _build_compiled_context(
        self, envelope: MissionEnvelope, compiled_context: str | None
    ) -> str:
        bound_pkg = validate_bound_package_integrity(self.repo, envelope)
        if bound_pkg is not None:
            if envelope.retry_context_sha256 is not None:
                if compiled_context is None or not compiled_context.strip():
                    raise EnvelopeIntegrityError(
                        f"Envelope de retry {envelope.id} exige compiled_context não vazio correspondente a retry_context_sha256."
                    )
                actual_ctx_sha = hashlib.sha256(compiled_context.encode("utf-8")).hexdigest()
                if actual_ctx_sha != envelope.retry_context_sha256:
                    raise EnvelopeIntegrityError(
                        f"compiled_context SHA-256 ({actual_ctx_sha}) diverge de retry_context_sha256 ({envelope.retry_context_sha256})."
                    )
                return compiled_context
            try:
                canonical_markdown = render_package_markdown(bound_pkg.snapshot)
            except (KeyError, TypeError, ValueError, AttributeError) as exc:
                raise EnvelopeIntegrityError(
                    f"Snapshot do pacote vinculado {bound_pkg.id!r} falhou na renderização canônica."
                ) from exc
            if not canonical_markdown.strip():
                raise EnvelopeIntegrityError(
                    f"Markdown renderizado do pacote vinculado {bound_pkg.id!r} está vazio."
                )
            if (
                compiled_context is not None
                and compiled_context.strip()
                and compiled_context != canonical_markdown
            ):
                raise EnvelopeIntegrityError(
                    f"compiled_context fornecido diverge da renderização canônica do pacote vinculado {bound_pkg.id!r}."
                )
            return canonical_markdown

        if compiled_context is not None and compiled_context.strip():
            return compiled_context
        return (
            f"# Missão {envelope.mission_id}\n"
            f"Objetivo: {envelope.objective}\n"
            f"Decisões: {', '.join(envelope.decision_ids) or 'nenhuma'}\n"
            f"Permitidos: {', '.join(envelope.allowed_write_paths) or 'nenhum'}\n"
            f"Proibidos: {', '.join(envelope.forbidden_paths) or 'nenhum'}\n"
        )

    def generate_and_evaluate_proposal(
        self,
        envelope_id: str,
        *,
        model: str,
        compiled_context: str | None = None,
        repo_root: Path | None = None,
        timeout_seconds: int = 60,
        human_decision_requested: str | None = None,
        mission_unrecoverable_reason: str | None = None,
        egress_policy: EgressPolicy | None = None,
        provider: str = "",
        endpoint: str = "",
        purpose: str = "code_proposal",
        operation: str = "propose",
        authorization_ref: str = "",
        expected_package_hash: str = "",
        authenticated_principal: str = "",
        materialize_workspace: bool = False,
        trace_id: str | None = None,
    ) -> ProposalEvaluationResult:
        """Gera e avalia proposta autônoma (``proposal_only``).

        Quando ``envelope.retry_context_sha256`` estiver definido, exige status
        ``AUTHORIZED``, correspondência exata de ``SHA-256(compiled_context)`` e
        uso único com reserva atômica **intra-processo** (``threading.Lock`` +
        conjunto in-flight) combinada com verificação persistida em
        ``proposal_attempts`` (sem garantia atômica inter-processos na sub-janela
        anterior ao commit de ``ProposalAttemptRecord``, por ausência de migration
        ou novo status na Onda 5).
        """
        envelope = self.repo.get_mission_envelope(envelope_id)
        if envelope is None:
            raise EnvelopeNotFoundError(f"MissionEnvelope não encontrado: {envelope_id}")
        if envelope.status not in {
            MissionEnvelopeStatus.VALIDATED,
            MissionEnvelopeStatus.AUTHORIZED,
        }:
            raise EnvelopeStateError(
                f"MissionEnvelope {envelope.id} em estado {envelope.status.value!r} não é elegível para proposta."
            )
        if not envelope.verify_integrity():
            raise EnvelopeIntegrityError(
                f"Falha de integridade: envelope_hash de {envelope.id} diverge do conteúdo."
            )

        inflight_key: tuple[str, str] | None = None
        if envelope.retry_context_sha256 is not None:
            if envelope.status != MissionEnvelopeStatus.AUTHORIZED:
                raise EnvelopeStateError(
                    f"Envelope de retry {envelope.id} exige status AUTHORIZED; atual é {envelope.status.value!r}."
                )
            if compiled_context is None or not compiled_context.strip():
                raise EnvelopeIntegrityError(
                    f"Envelope de retry {envelope.id} exige compiled_context não vazio correspondente a retry_context_sha256."
                )
            actual_ctx_sha = hashlib.sha256(compiled_context.encode("utf-8")).hexdigest()
            if actual_ctx_sha != envelope.retry_context_sha256:
                raise EnvelopeIntegrityError(
                    f"compiled_context SHA-256 ({actual_ctx_sha}) diverge de retry_context_sha256 ({envelope.retry_context_sha256})."
                )
            candidate_key = (_db_identity_key(self.repo.db), envelope.id)
            with _RETRY_INFLIGHT_LOCK:
                if candidate_key in _RETRY_INFLIGHT_KEYS:
                    raise EnvelopeStateError(
                        f"Envelope de retry {envelope.id} já possui despacho em andamento neste processo."
                    )
                _RETRY_INFLIGHT_KEYS.add(candidate_key)
                inflight_key = candidate_key

        try:
            if envelope.retry_context_sha256 is not None and self.repo.list_proposal_attempts(
                envelope.project_id, envelope_id=envelope.id
            ):
                raise EnvelopeStateError(
                    f"Envelope de retry {envelope.id} já foi consumido por tentativa anterior."
                )
            return self._execute_proposal_attempt(
                envelope=envelope,
                model=model,
                compiled_context=compiled_context,
                repo_root=repo_root,
                timeout_seconds=timeout_seconds,
                human_decision_requested=human_decision_requested,
                mission_unrecoverable_reason=mission_unrecoverable_reason,
                egress_policy=egress_policy,
                provider=provider,
                endpoint=endpoint,
                purpose=purpose,
                operation=operation,
                authorization_ref=authorization_ref,
                expected_package_hash=expected_package_hash,
                authenticated_principal=authenticated_principal,
                materialize_workspace=materialize_workspace,
                trace_id=trace_id,
            )
        finally:
            if inflight_key is not None:
                with _RETRY_INFLIGHT_LOCK:
                    _RETRY_INFLIGHT_KEYS.discard(inflight_key)

    def _execute_proposal_attempt(
        self,
        *,
        envelope: MissionEnvelope,
        model: str,
        compiled_context: str | None,
        repo_root: Path | None,
        timeout_seconds: int,
        human_decision_requested: str | None,
        mission_unrecoverable_reason: str | None,
        egress_policy: EgressPolicy | None,
        provider: str,
        endpoint: str,
        purpose: str,
        operation: str,
        authorization_ref: str,
        expected_package_hash: str,
        authenticated_principal: str,
        materialize_workspace: bool,
        trace_id: str | None,
    ) -> ProposalEvaluationResult:
        envelope_id = envelope.id

        expected_status = envelope.status
        expected_hash = envelope.envelope_hash
        effective_trace_id = _normalize_trace_id(trace_id)
        ctx_text = self._build_compiled_context(envelope, compiled_context)
        context_hash = compute_content_hash(ctx_text)

        active_policy = egress_policy or self.egress_policy
        if active_policy is None and not self.allow_unverified_test_adapter:
            active_policy = EgressPolicy(mode=EgressMode.LOCAL_ONLY)
        eff_egress_mode = active_policy.mode.value if active_policy is not None else None

        req = AgentProposalRequest(
            project_id=envelope.project_id,
            mission_id=envelope.mission_id,
            envelope_id=envelope.id,
            compiled_context=ctx_text,
            objective=envelope.objective,
            allowed_write_paths=list(envelope.allowed_write_paths),
            forbidden_paths=list(envelope.forbidden_paths),
            decision_refs=list(envelope.decision_ids),
            memory_refs=list(envelope.knowledge_refs),
            model=model,
            provider=provider,
            endpoint=endpoint,
            purpose=purpose,
            operation=operation,
            authorization_ref=authorization_ref,
            expected_package_hash=expected_package_hash,
            egress_mode=eff_egress_mode,
            timeout_seconds=timeout_seconds,
            repo_root=repo_root,
        )
        request_hash = compute_proposal_request_hash(req)
        attempt_id = new_id("prp")
        started_at = utc_now_iso()
        started_ns = time.monotonic_ns()

        ws_cleanup_root: Path | None = None
        policy_dec: EgressDecision | None = None
        sealed_dec: EgressDecision | None = None
        eff_provider = provider.strip()
        eff_model = model.strip()
        fallback_adapter_name = (
            getattr(self.adapter, "adapter_name", None) or type(self.adapter).__name__
        )

        try:
            try:
                if active_policy is not None:
                    meta_fn = getattr(self.adapter, "effective_egress_metadata", None)
                    meta = meta_fn(req) if callable(meta_fn) else {}
                    eff_provider = str(meta.get("provider") or provider).strip()
                    eff_model = str(meta.get("model") or model).strip()
                    eff_endpoint = str(meta.get("endpoint") or endpoint).strip()
                    opencode_cfg = meta.get("opencode_config_json", "")

                    if provider.strip() and eff_provider and provider.strip() != eff_provider:
                        raise EgressBlockedError(
                            "effective_target_mismatch",
                            "Provider solicitado diverge do provider efetivo do adaptador.",
                        )
                    if endpoint.strip() and eff_endpoint:
                        try:
                            if normalize_endpoint(endpoint) != normalize_endpoint(eff_endpoint):
                                raise EgressBlockedError(
                                    "effective_target_mismatch",
                                    "Endpoint solicitado diverge do endpoint efetivo do adaptador.",
                                )
                        except ValueError as exc:
                            raise EgressBlockedError(
                                "invalid_egress_target",
                                "Endpoint inválido informado no despacho.",
                            ) from exc

                    target = EgressTarget(
                        provider=eff_provider,
                        model=eff_model,
                        endpoint=eff_endpoint,
                        purpose=purpose,
                        operation=operation,
                        envelope_id=envelope.id,
                        authenticated_principal=authenticated_principal,
                        authorization_ref=authorization_ref,
                    )
                    package = EgressPackage(
                        compiled_context=ctx_text,
                        objective=envelope.objective,
                        opencode_config_json=opencode_cfg,
                    )

                    policy_dec = evaluate_egress_policy(
                        active_policy,
                        target,
                        package,
                        db=self.repo.db,
                        execution_ref=attempt_id,
                    )
                    if not policy_dec.allowed:
                        raise EgressBlockedError(
                            policy_dec.reason_code,
                            f"Egresso bloqueado pela política: {policy_dec.reason_code}",
                            policy_dec,
                        )

                    if materialize_workspace and repo_root is not None:
                        ws_cleanup_root = Path(tempfile.mkdtemp(prefix="cockpit_egress_ws_"))
                        ws_dir = ws_cleanup_root / "workspace"
                        try:
                            manifest = materialize_isolated_workspace(
                                repo_root,
                                envelope.base_ref,
                                ws_dir,
                                envelope=envelope,
                                egress_policy=active_policy,
                                inspect_secrets=True,
                            )
                        except WorkspaceIsolationError as exc:
                            raise EgressBlockedError(
                                "workspace_materialization_failed",
                                f"Falha na materialização/inspeção do workspace: {exc}",
                            ) from exc

                        if not verify_workspace_bytes_integrity(manifest):
                            raise EgressBlockedError(
                                "workspace_integrity_failed",
                                "Falha de integridade dos bytes materializados do workspace.",
                            )

                        package = EgressPackage(
                            compiled_context=ctx_text,
                            objective=envelope.objective,
                            opencode_config_json=opencode_cfg,
                            excluded_paths=manifest.excluded_paths,
                            extra_payload={"workspace_manifest_hash": manifest.manifest_hash},
                        )

                    sealed_dec = verify_sealed_egress(
                        self.repo.db,
                        policy=active_policy,
                        target=target,
                        package=package,
                        expected_package_hash=expected_package_hash or None,
                        execution_ref=attempt_id,
                    )
                    if not sealed_dec.allowed:
                        raise EgressBlockedError(
                            sealed_dec.reason_code,
                            f"Egresso bloqueado pelo Selo Real: {sealed_dec.reason_code}",
                            sealed_dec,
                        )
                    _ = compute_egress_package_hash(package, target)
            except EgressBlockedError as exc:
                gate_outcome = (
                    AttemptOutcomeStatus.EGRESS_DENIED
                    if (
                        (policy_dec is not None and not policy_dec.allowed)
                        or (sealed_dec is not None and not sealed_dec.allowed)
                    )
                    else AttemptOutcomeStatus.BLOCKED_PRE_EGRESS
                )
                duration_ms = max(0, (time.monotonic_ns() - started_ns) // 1_000_000)
                record_proposal_attempt(
                    self.repo.db,
                    ProposalAttemptRecord(
                        attempt_id=attempt_id,
                        trace_id=effective_trace_id,
                        project_id=envelope.project_id,
                        goal_id=envelope.goal_id,
                        mission_id=envelope.mission_id,
                        envelope_id=envelope.id,
                        policy_egress_decision_id=(
                            policy_dec.decision_id if policy_dec is not None else None
                        ),
                        sealed_egress_decision_id=(
                            sealed_dec.decision_id if sealed_dec is not None else None
                        ),
                        authorization_ref=authorization_ref.strip() or None,
                        egress_mode=eff_egress_mode,
                        adapter_name=fallback_adapter_name,
                        provider=eff_provider or None,
                        model=eff_model or None,
                        outcome_status=gate_outcome,
                        proposal_valid=None,
                        error_code=exc.reason_code,
                        sanitized_error=redact_secrets(str(exc)),
                        started_at=started_at,
                        finished_at=utc_now_iso(),
                        duration_ms=duration_ms,
                        duration_source=DurationSource.MEASURED,
                        tokens_source=MetricSource.UNAVAILABLE,
                        cost_source=MetricSource.UNAVAILABLE,
                        ndjson_step_count=0,
                    ),
                )
                raise

            # Chamada ao adapter ocorre fora de qualquer transação SQLite e somente após o Dispatch Gate.
            adapter_result: AgentProposalResult | None = None
            technical_errors: list[str] = []
            retryable = False
            timed_out = False

            try:
                adapter_result = self.adapter.generate_proposal(req)
            except TimeoutError as exc:
                timed_out = True
                retryable = True
                technical_errors.append(f"Timeout ao aguardar agente externo: {redact_secrets(str(exc))}")
            except Exception as exc:  # noqa: BLE001
                retryable = True
                technical_errors.append(
                    f"Erro técnico no adaptador externo: {type(exc).__name__}: {redact_secrets(str(exc))}"
                )
        finally:
            if ws_cleanup_root is not None:
                with contextlib.suppress(OSError):
                    _cleanup_workspace_dir(ws_cleanup_root)

        verified: list[str] = []
        unverified: list[str] = []
        policy_exceptions: list[str] = []
        output_hash = ""
        proposal_valid = False

        if adapter_result is not None:
            output_hash = adapter_result.output_hash or compute_content_hash(
                adapter_result.sanitized_stdout
            )
            if adapter_result.request_hash != request_hash:
                policy_exceptions.append("Divergência de request_hash retornado pelo adaptador.")
            if (
                adapter_result.status == AgentProposalStatus.PROPOSAL_READY
                and not adapter_result.output_hash
            ):
                policy_exceptions.append("Ausência de output_hash em proposta marcada como pronta.")
            if adapter_result.sanitized_stdout and adapter_result.output_hash:
                computed_out = compute_content_hash(adapter_result.sanitized_stdout)
                if adapter_result.output_hash != computed_out:
                    policy_exceptions.append("Divergência de output_hash em relação à saída recebida.")

            if adapter_result.output_truncated:
                retryable = True
                technical_errors.append("Saída do adaptador foi truncada.")

            if adapter_result.status == AgentProposalStatus.TIMED_OUT:
                timed_out = True
                retryable = True
                technical_errors.append("Adaptador reportou timed_out.")
            elif adapter_result.status == AgentProposalStatus.INVALID_OUTPUT:
                retryable = True
                technical_errors.append("Saída JSON/estrutural inválida do adaptador.")
            elif adapter_result.status == AgentProposalStatus.AGENT_FAILED:
                retryable = True
                technical_errors.append("Falha de execução do agente externo.")
            elif adapter_result.status in {
                AgentProposalStatus.SECRET_BLOCKED,
                AgentProposalStatus.PROJECT_MUTATION_DETECTED,
            }:
                policy_exceptions.append(f"Bloqueio de segurança do adaptador: {adapter_result.status.value}")

            if not adapter_result.observable_repo_integrity_verified:
                policy_exceptions.append("Integridade observável do repositório não confirmada.")
            else:
                verified.append("observable_repo_integrity_verified")

            secret_findings = detect_secrets(
                {
                    "stdout": adapter_result.sanitized_stdout,
                    "plan": adapter_result.proposed_plan,
                    "summary": adapter_result.proposed_patch_summary,
                }
            )
            if secret_findings:
                policy_exceptions.append(
                    f"Possível segredo detectado na proposta ({secret_findings[0].rule_name})."
                )
            else:
                verified.append("proposal_secret_scan_clean")

            if adapter_result.status == AgentProposalStatus.PROPOSAL_READY:
                has_payload = (
                    adapter_result.proposed_plan is not None
                    or bool((adapter_result.proposed_patch_summary or "").strip())
                )
                if not has_payload:
                    technical_errors.append("Campos obrigatórios da proposta ausentes.")
                else:
                    verified.append("proposal_structure_present")

            path_exc, path_unverified = _check_proposed_paths(
                adapter_result.proposed_files, envelope, repo_root
            )
            policy_exceptions.extend(path_exc)
            unverified.extend(path_unverified)
            if not path_exc and adapter_result.proposed_files:
                verified.append("proposed_paths_within_envelope_scope")

        else:
            unverified.extend(
                [
                    "runtime_os_isolation_not_exercised_in_proposal_only",
                    "runtime_tests_not_executed_in_proposal_only",
                ]
            )

        # Classificação determinística de resolution_kind e proposal_valid
        if mission_unrecoverable_reason:
            resolution_kind = ResolutionKind.STOP_MISSION
            intervention_required = False
            intervention_reason = None
            next_effect = NextAuthorizedEffect(
                effect_kind=AuthorizedEffectKind.NONE,
                description=f"Missão encerrada sem recuperação segura: {mission_unrecoverable_reason}",
            )
        elif human_decision_requested:
            resolution_kind = ResolutionKind.REQUEST_HUMAN_DECISION
            intervention_required = True
            intervention_reason = human_decision_requested
            next_effect = NextAuthorizedEffect(
                effect_kind=AuthorizedEffectKind.PREPARE_HUMAN_REVIEW,
                description="Aguardar decisão humana explícita sobre escopo/autoridade.",
            )
        elif policy_exceptions:
            resolution_kind = ResolutionKind.BLOCK_EFFECT
            intervention_required = False
            intervention_reason = None
            next_effect = NextAuthorizedEffect(
                effect_kind=AuthorizedEffectKind.NONE,
                description="Efeito bloqueado por violação ou divergência de política.",
            )
        elif technical_errors or timed_out or adapter_result is None:
            resolution_kind = ResolutionKind.RETRY_AUTONOMOUSLY
            intervention_required = False
            intervention_reason = None
            next_effect = NextAuthorizedEffect(
                effect_kind=AuthorizedEffectKind.RETRY_PROPOSAL,
                description="Erro técnico recuperável classificado; elegível para nova tentativa.",
            )
        elif adapter_result.status == AgentProposalStatus.PROPOSAL_READY:
            proposal_valid = True
            verified.extend(["context_hash_verified", "request_hash_verified"])
            resolution_kind = ResolutionKind.CONTINUE_AUTONOMOUSLY
            intervention_required = False
            intervention_reason = None
            if envelope.status == MissionEnvelopeStatus.AUTHORIZED:
                next_effect = NextAuthorizedEffect(
                    effect_kind=AuthorizedEffectKind.READY_FOR_FLOW_2_EXECUTION,
                    requires_execution_authorization=False,
                    description="Proposta conforme; Fluxo 2 pode ser despachado sob autorização vigente do envelope.",
                )
            else:
                next_effect = NextAuthorizedEffect(
                    effect_kind=AuthorizedEffectKind.AWAIT_EXECUTION_AUTHORIZATION,
                    requires_execution_authorization=True,
                    description="Proposta conforme; requer autorização humana de execução antes do Fluxo 2.",
                )
        else:
            resolution_kind = ResolutionKind.STOP_MISSION
            intervention_required = False
            intervention_reason = None
            next_effect = NextAuthorizedEffect(
                effect_kind=AuthorizedEffectKind.NONE,
                description="Proposta não concluída e sem caminho de continuação.",
            )

        human_summary = {
            "verified_automatically": verified,
            "not_automatically_verified": unverified,
            "human_decision_required": {
                "required": intervention_required,
                "reason": intervention_reason,
                "policy_exceptions": policy_exceptions,
            },
            "next_authorized_effect": next_effect.model_dump(mode="json"),
        }

        outcome_status, outcome_valid = _classify_attempt_outcome(
            proposal_valid=proposal_valid,
            policy_exceptions=policy_exceptions,
            adapter_result=adapter_result,
            mission_unrecoverable_reason=mission_unrecoverable_reason,
            human_decision_requested=human_decision_requested,
        )
        finished_at = utc_now_iso()
        duration_ms = max(0, (time.monotonic_ns() - started_ns) // 1_000_000)
        resolved_adapter_name = (
            adapter_result.adapter_name
            if adapter_result is not None and adapter_result.adapter_name
            else fallback_adapter_name
        )
        raw_err = (
            "; ".join(technical_errors)
            if technical_errors
            else ("; ".join(policy_exceptions) if policy_exceptions else None)
        )
        attempt_record = ProposalAttemptRecord(
            attempt_id=attempt_id,
            trace_id=effective_trace_id,
            project_id=envelope.project_id,
            goal_id=envelope.goal_id,
            mission_id=envelope.mission_id,
            envelope_id=envelope.id,
            policy_egress_decision_id=policy_dec.decision_id if policy_dec is not None else None,
            sealed_egress_decision_id=sealed_dec.decision_id if sealed_dec is not None else None,
            authorization_ref=authorization_ref.strip() or None,
            egress_mode=eff_egress_mode,
            adapter_name=resolved_adapter_name,
            provider=eff_provider or None,
            model=eff_model or None,
            outcome_status=outcome_status,
            proposal_valid=outcome_valid,
            governance_action=resolution_kind.value,
            exit_code=adapter_result.exit_code if adapter_result is not None else None,
            termination_state=(
                adapter_result.termination_state if adapter_result is not None else None
            ),
            stop_reason=(adapter_result.stop_reason if adapter_result is not None else None),
            error_code=(
                "timed_out"
                if timed_out
                else (
                    (
                        adapter_result.status.value
                        if adapter_result.status != AgentProposalStatus.PROPOSAL_READY
                        else (
                            "policy_violation"
                            if policy_exceptions or mission_unrecoverable_reason or human_decision_requested
                            else "invalid_output"
                        )
                    )
                    if adapter_result is not None and not proposal_valid
                    else None
                )
            ),
            sanitized_error=redact_secrets(raw_err) if raw_err else None,
            started_at=started_at,
            finished_at=finished_at,
            duration_ms=duration_ms,
            duration_source=DurationSource.MEASURED,
            tokens_in=(adapter_result.tokens_in if adapter_result is not None else None),
            tokens_out=(adapter_result.tokens_out if adapter_result is not None else None),
            tokens_reasoning=(
                adapter_result.tokens_reasoning if adapter_result is not None else None
            ),
            tokens_cache_read=(
                adapter_result.tokens_cache_read if adapter_result is not None else None
            ),
            tokens_cache_write=(
                adapter_result.tokens_cache_write if adapter_result is not None else None
            ),
            tokens_source=(
                MetricSource(adapter_result.tokens_source)
                if adapter_result is not None
                else MetricSource.UNAVAILABLE
            ),
            cost_usd=(adapter_result.cost_usd if adapter_result is not None else None),
            cost_source=(
                MetricSource(adapter_result.cost_source)
                if adapter_result is not None
                else MetricSource.UNAVAILABLE
            ),
            ndjson_step_count=(
                adapter_result.ndjson_step_count if adapter_result is not None else 0
            ),
        )

        # Revalida estado e versão do envelope antes de persistir Evidence (sem transação longa)
        latest = self.repo.get_mission_envelope(envelope_id)
        if (
            latest is None
            or latest.status != expected_status
            or latest.envelope_hash != expected_hash
        ):
            record_proposal_attempt(self.repo.db, attempt_record)
            raise ConcurrentModificationError(
                f"MissionEnvelope {envelope_id} sofreu alteração concorrente durante a chamada ao agente."
            )

        persisted_attempt = record_proposal_attempt(self.repo.db, attempt_record)
        assert persisted_attempt.attempt_number is not None

        evidence_payload: dict[str, Any] = {
            "attempt_id": attempt_id,
            "trace_id": effective_trace_id,
            "attempt_number": persisted_attempt.attempt_number,
            "mission_id": envelope.mission_id,
            "envelope_id": envelope.id,
            "envelope_hash": expected_hash,
            "request_hash": request_hash,
            "context_hash": context_hash,
            "output_hash": output_hash,
            "proposal_valid": proposal_valid,
            "resolution_kind": resolution_kind.value,
            "verified_automatically": verified,
            "unverified_checks": unverified,
            "policy_exceptions": policy_exceptions,
            "technical_errors": technical_errors,
            "next_authorized_effect": next_effect.model_dump(mode="json"),
        }
        if envelope.package_id:
            evidence_payload["package_id"] = envelope.package_id
        evidence_notes = canonical_json(evidence_payload)
        ev = self.repo.create_evidence(
            Evidence(
                project_id=envelope.project_id,
                source_type=EvidenceSourceType.DOCUMENT,
                locator=f"proposal://{envelope.mission_id}/{envelope.id}/{attempt_id}",
                commit_sha=envelope.base_ref if len(envelope.base_ref) >= 7 else None,
                content_hash=output_hash or request_hash,
                observed_at=utc_now_iso(),
                verification_method="autonomous_proposal_verification",
                notes=evidence_notes,
            )
        )

        return ProposalEvaluationResult(
            attempt_id=attempt_id,
            trace_id=effective_trace_id,
            attempt_number=persisted_attempt.attempt_number,
            project_id=envelope.project_id,
            mission_id=envelope.mission_id,
            envelope_id=envelope.id,
            envelope_hash=expected_hash,
            proposal_valid=proposal_valid,
            resolution_kind=resolution_kind,
            intervention_required=intervention_required,
            intervention_reason=intervention_reason,
            verified_automatically=verified,
            unverified_checks=unverified,
            policy_exceptions=policy_exceptions,
            retryable_technical_error=retryable,
            technical_errors=technical_errors,
            next_authorized_effect=next_effect,
            request_hash=request_hash,
            context_hash=context_hash,
            output_hash=output_hash,
            evidence_id=ev.id,
            adapter_result=adapter_result,
            human_summary=human_summary,
        )
