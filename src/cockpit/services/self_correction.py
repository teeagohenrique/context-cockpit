"""Orquestração governada de autocorreção, recompilação 6B e barreira R3 (Onda 5.3a — fora da TCB)."""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from cockpit.domain.enums import (
    FailureClass,
    GovernanceVerdict,
    MissionEnvelopeStatus,
    PackageFormat,
    PackageStatus,
    RecommendedContextAction,
    RouteType,
    SelectionDecision,
    SnapshotHashStatus,
    ValidityState,
)
from cockpit.domain.models import (
    CompiledRouteResult,
    ExternalContextCandidate,
    FailureDeltaRecord,
    MissionEnvelope,
    MissionExecutionRecord,
    Package,
    RecoverablePointer,
)
from cockpit.export.renderer import verify_snapshot_integrity
from cockpit.repositories.store import CockpitRepository
from cockpit.services.compiler import ContextCompiler
from cockpit.services.failure_delta import (
    _has_failed_check,
    build_failure_delta,
    to_external_candidate,
    validate_prunable_candidates,
)
from cockpit.services.observability_correlation import (
    AttemptOutcomeStatus,
    ProposalAttemptRecord,
)


@dataclass(frozen=True)
class PruneResult:
    """Resultado determinístico e imutável da poda governada (Barreira R3)."""

    kept: tuple[ExternalContextCandidate, ...]
    pruned: tuple[ExternalContextCandidate, ...]
    pruned_ids: tuple[str, ...]
    kept_tokens: int
    pruned_tokens: int
    max_tokens: int


@dataclass(frozen=True)
class RetryCompilationPlan:
    """Plano efêmero de recompilação de retry (sem entrega ao agente nem reexecução)."""

    retry_allowed: bool
    blocked_reason: str | None
    failure_delta: FailureDeltaRecord
    delta_candidate: ExternalContextCandidate | None
    prune_result: PruneResult | None
    compiled_route: CompiledRouteResult | None


def _prune_validated_tuple(
    validated: tuple[ExternalContextCandidate, ...],
    *,
    max_tokens: int,
) -> PruneResult:
    """Particiona uma tupla já validada por ``validate_prunable_candidates`` sem truncamento."""
    if not isinstance(validated, tuple):
        raise ValueError("validated deve ser uma tupla retornada por validate_prunable_candidates.")

    seen_ids: set[str] = set()
    for cand in validated:
        if cand.candidate_id in seen_ids:
            raise ValueError(f"candidate_id duplicado na poda externa: {cand.candidate_id!r}.")
        seen_ids.add(cand.candidate_id)

    current_bucket: list[ExternalContextCandidate] = []
    unknown_bucket: list[ExternalContextCandidate] = []
    stale_set: set[str] = set()

    for cand in validated:
        if cand.validity_state == ValidityState.STALE:
            stale_set.add(cand.candidate_id)
        elif cand.validity_state == ValidityState.CURRENT:
            current_bucket.append(cand)
        else:
            unknown_bucket.append(cand)

    kept_ids: set[str] = set()
    kept_tokens = 0
    for cand in (*current_bucket, *unknown_bucket):
        if kept_tokens + cand.estimated_tokens <= max_tokens:
            kept_ids.add(cand.candidate_id)
            kept_tokens += cand.estimated_tokens

    kept = tuple(c for c in validated if c.candidate_id in kept_ids and c.candidate_id not in stale_set)
    pruned = tuple(c for c in validated if c.candidate_id not in kept_ids or c.candidate_id in stale_set)
    pruned_ids = tuple(c.candidate_id for c in pruned)
    pruned_tokens = sum(c.estimated_tokens for c in pruned)

    return PruneResult(
        kept=kept,
        pruned=pruned,
        pruned_ids=pruned_ids,
        kept_tokens=kept_tokens,
        pruned_tokens=pruned_tokens,
        max_tokens=max_tokens,
    )


def prune_external_candidates(
    candidates: Sequence[Any],
    *,
    max_tokens: int,
) -> PruneResult:
    """Podador automático governado com Barreira R3 obrigatória (fail-closed)."""
    if isinstance(max_tokens, bool) or not isinstance(max_tokens, int) or max_tokens < 0:
        raise ValueError("max_tokens deve ser um inteiro >= 0 (bool não é permitido).")

    validated = validate_prunable_candidates(candidates)
    return _prune_validated_tuple(validated, max_tokens=max_tokens)


def _has_proven_failure(
    attempt: ProposalAttemptRecord,
    execution: MissionExecutionRecord | None,
    policy_exceptions: Sequence[str],
) -> bool:
    """Exige ao menos um sinal concreto de falha antes de derivar delta/retry (A2)."""
    if attempt.outcome_status != AttemptOutcomeStatus.PROPOSAL_VALID or attempt.proposal_valid is not True:
        return True
    if any(isinstance(exc, str) and exc.strip() for exc in policy_exceptions):
        return True
    if execution is None:
        return False
    return (
        execution.exit_code not in (None, 0)
        or bool(execution.timed_out)
        or _has_failed_check(execution)
        or execution.final_status == MissionEnvelopeStatus.INTERRUPTED
        or execution.termination_state == "termination_unconfirmed"
        or bool(execution.self_modified_oracle)
        or execution.scope_allowed is False
        or bool(execution.violations)
        or execution.governance_verdict in (GovernanceVerdict.ESCALATE, GovernanceVerdict.DENY)
    )


_HEX_COMMIT_RE = re.compile(r"^[0-9a-fA-F]{7,64}$")


def _resolve_unlinked_execution_owner(
    execution: MissionExecutionRecord,
    envelope_attempts: Sequence[ProposalAttemptRecord],
) -> ProposalAttemptRecord | None:
    """Retorna a única tentativa dona de uma execução sem ``proposal_attempt_id`` (C1)."""
    eligible = [
        att
        for att in envelope_attempts
        if att.mission_id == execution.mission_id
        and att.envelope_id == execution.envelope_id
        and att.started_at <= execution.started_at
    ]
    if not eligible:
        return None
    eligible.sort(key=lambda a: (a.started_at, a.attempt_number or 0, a.attempt_id), reverse=True)
    return eligible[0]


def _select_execution_for_attempt(
    repo: CockpitRepository,
    *,
    project_id: str,
    envelope: MissionEnvelope,
    attempt: ProposalAttemptRecord,
    envelope_attempts: Sequence[ProposalAttemptRecord],
    execution_id: str | None,
) -> MissionExecutionRecord | None:
    """Resolve execução compatível com a tentativa respeitando ``proposal_attempt_id`` (A4/C1)."""
    if execution_id is not None:
        execution = repo.get_mission_execution(execution_id)
        if execution is None:
            raise ValueError(f"Execução não encontrada: {execution_id!r}.")
        if (
            execution.project_id != project_id
            or execution.mission_id != envelope.mission_id
            or execution.envelope_id != envelope.id
        ):
            raise ValueError(
                f"Execução {execution_id!r} não pertence a project/mission/envelope informados."
            )
        if execution.proposal_attempt_id is not None:
            if execution.proposal_attempt_id != attempt.attempt_id:
                raise ValueError(
                    f"Execução {execution_id!r} está vinculada à tentativa "
                    f"{execution.proposal_attempt_id!r}, diferente de {attempt.attempt_id!r}."
                )
            return execution
        owner = _resolve_unlinked_execution_owner(execution, envelope_attempts)
        if owner is None or owner.attempt_id != attempt.attempt_id:
            raise ValueError(
                f"Execução {execution_id!r} (sem vínculo explícito) não pertence à tentativa "
                f"{attempt.attempt_id!r}."
            )
        return execution

    executions = [
        ex
        for ex in repo.list_mission_executions(project_id, envelope_id=envelope.id)
        if ex.mission_id == envelope.mission_id
        and (ex.proposal_attempt_id is None or ex.proposal_attempt_id == attempt.attempt_id)
    ]
    exact_matches = [ex for ex in executions if ex.proposal_attempt_id == attempt.attempt_id]
    if len(exact_matches) == 1:
        return exact_matches[0]
    if len(exact_matches) > 1:
        exact_matches.sort(key=lambda ex: (ex.started_at, ex.id), reverse=True)
        return exact_matches[0]

    unlinked = [
        ex
        for ex in executions
        if ex.proposal_attempt_id is None
        and (owner := _resolve_unlinked_execution_owner(ex, envelope_attempts)) is not None
        and owner.attempt_id == attempt.attempt_id
    ]
    if not unlinked:
        return None
    unlinked.sort(key=lambda ex: (ex.started_at, ex.id), reverse=True)
    return unlinked[0]


def _extract_verified_package_context(
    repo: CockpitRepository,
    *,
    project_id: str,
    envelope: MissionEnvelope,
    require_valid: bool,
) -> tuple[Package | None, tuple[RecoverablePointer, ...], str | None]:
    """Valida pacote v2 vinculado ao envelope e extrai ponteiros/fingerprint íntegros."""
    pkg_id = (envelope.package_id or "").strip()
    if not pkg_id:
        return None, (), None

    bound_pkg = repo.get_package_for_project(project_id, pkg_id)
    if bound_pkg is None:
        if require_valid:
            raise ValueError(f"Pacote vinculado {pkg_id!r} não encontrado no projeto {project_id!r}.")
        return None, (), None

    if bound_pkg.status != PackageStatus.APPROVED:
        if require_valid:
            raise ValueError(f"Pacote vinculado {pkg_id!r} não está em status APPROVED.")
        return None, (), None

    if not isinstance(bound_pkg.snapshot, dict) or (
        verify_snapshot_integrity(bound_pkg.snapshot) != SnapshotHashStatus.VALID
    ):
        if require_valid:
            raise ValueError(f"Snapshot do pacote {pkg_id!r} falhou na verificação de integridade.")
        return None, (), None

    snap_hash = bound_pkg.snapshot.get("content_hash")
    if bound_pkg.content_hash != snap_hash or bound_pkg.content_hash != envelope.context_hash:
        if require_valid:
            raise ValueError(
                f"content_hash do pacote {pkg_id!r} diverge do snapshot ou de envelope.context_hash."
            )
        return None, (), None

    raw_pointers = bound_pkg.snapshot.get("recoverable_pointers") or ()
    if not isinstance(raw_pointers, list | tuple):
        if require_valid:
            raise ValueError(f"recoverable_pointers inválido no snapshot do pacote {pkg_id!r}.")
        return None, (), None

    pointers: list[RecoverablePointer] = []
    try:
        for item in raw_pointers:
            if not isinstance(item, dict):
                raise ValueError("Item de recoverable_pointers deve ser dict.")
            pointers.append(RecoverablePointer.model_validate(item))
    except Exception as exc:
        if require_valid:
            raise ValueError(f"Ponteiro recuperável inválido no pacote {pkg_id!r}: {exc}") from exc
        return None, (), None

    raw_fp = bound_pkg.snapshot.get("compilation_fingerprint")
    comp_fp = raw_fp if isinstance(raw_fp, str) and raw_fp.strip() else None
    return bound_pkg, tuple(pointers), comp_fp


class SelfCorrectionService:
    """Orquestra decisão de retry, derivação de FailureDeltaRecord, Barreira R3 e recompilação 6B."""

    def __init__(
        self,
        repo: CockpitRepository,
        *,
        compiler: ContextCompiler | None = None,
    ) -> None:
        self.repo = repo
        self.compiler = compiler if compiler is not None else ContextCompiler(repo)

    def _reconstruct_mission_prior_deltas(
        self,
        *,
        project_id: str,
        mission_id: str,
        target_attempt: ProposalAttemptRecord,
        repo_root: str | None,
        caller_prior_deltas: Sequence[FailureDeltaRecord],
    ) -> tuple[FailureDeltaRecord, ...]:
        """Reconstrói deltas anteriores da missão em ordem cronológica (A3)."""
        mission_attempts = [
            att
            for att in self.repo.list_proposal_attempts(project_id)
            if att.mission_id == mission_id
        ]
        mission_attempts.sort(key=lambda a: (a.started_at, a.attempt_number or 0, a.attempt_id))

        target_key = (
            target_attempt.started_at,
            target_attempt.attempt_number or 0,
            target_attempt.attempt_id,
        )
        envelopes_by_id = {
            env.id: env for env in self.repo.list_mission_envelopes(project_id)
        }

        attempts_by_envelope: dict[str, list[ProposalAttemptRecord]] = {}
        for att in mission_attempts:
            attempts_by_envelope.setdefault(att.envelope_id, []).append(att)

        reconstructed: list[FailureDeltaRecord] = []
        seen_attempt_ids: set[str] = set()

        for prev in mission_attempts:
            prev_key = (prev.started_at, prev.attempt_number or 0, prev.attempt_id)
            if prev.attempt_id == target_attempt.attempt_id or prev_key >= target_key:
                continue
            prev_env = envelopes_by_id.get(prev.envelope_id)
            if prev_env is None or prev_env.mission_id != mission_id:
                continue
            prev_exec = _select_execution_for_attempt(
                self.repo,
                project_id=project_id,
                envelope=prev_env,
                attempt=prev,
                envelope_attempts=attempts_by_envelope.get(prev.envelope_id, ()),
                execution_id=None,
            )
            if not _has_proven_failure(prev, prev_exec, ()):
                continue
            _pkg, prev_pointers, prev_fp = _extract_verified_package_context(
                self.repo,
                project_id=project_id,
                envelope=prev_env,
                require_valid=False,
            )
            delta = build_failure_delta(
                attempt=prev,
                created_at=prev.finished_at or prev.started_at,
                execution=prev_exec,
                package_id=prev_env.package_id,
                compilation_fingerprint=prev_fp,
                base_commit_sha=(prev_exec.base_commit_sha if prev_exec is not None else None),
                recoverable_pointers=prev_pointers,
                prior_deltas=tuple(reconstructed),
                repo_root=repo_root,
            )
            reconstructed.append(delta)
            seen_attempt_ids.add(delta.attempt_id)

        merged = list(reconstructed)
        for extra in caller_prior_deltas:
            if extra.attempt_id == target_attempt.attempt_id:
                continue
            if extra.attempt_id not in seen_attempt_ids:
                merged.append(extra)
                seen_attempt_ids.add(extra.attempt_id)
        return tuple(merged)

    def derive_failure_delta_for_envelope(
        self,
        *,
        project_id: str,
        envelope_id: str,
        created_at: str,
        attempt_id: str | None = None,
        execution_id: str | None = None,
        stale_entity_ids: Sequence[str] = (),
        prior_deltas: Sequence[FailureDeltaRecord] = (),
        policy_exceptions: Sequence[str] = (),
        evidence_refs: Sequence[str] = (),
        provenance: str | None = None,
    ) -> FailureDeltaRecord:
        """Deriva ``FailureDeltaRecord`` auditável via ``CockpitRepository`` sem gravar em ``package_items``."""
        project = self.repo.get_project(project_id)
        if project is None:
            raise ValueError(f"Projeto não encontrado: {project_id!r}.")

        envelope = self.repo.get_mission_envelope(envelope_id)
        if envelope is None or envelope.project_id != project_id:
            raise ValueError(
                f"MissionEnvelope {envelope_id!r} não encontrado no projeto {project_id!r}."
            )

        envelope_attempts = [
            att
            for att in self.repo.list_proposal_attempts(project_id, envelope_id=envelope.id)
            if att.mission_id == envelope.mission_id
        ]
        if attempt_id is not None:
            matched = [att for att in envelope_attempts if att.attempt_id == attempt_id]
            if not matched:
                raise ValueError(
                    f"Tentativa {attempt_id!r} não encontrada para envelope {envelope_id!r} "
                    f"e missão {envelope.mission_id!r}."
                )
            target_attempt = matched[0]
        else:
            if not envelope_attempts:
                raise ValueError(
                    f"Nenhuma tentativa encontrada para o envelope {envelope_id!r}."
                )
            envelope_attempts.sort(
                key=lambda a: (a.started_at, a.attempt_number or 0, a.attempt_id),
                reverse=True,
            )
            target_attempt = envelope_attempts[0]

        execution = _select_execution_for_attempt(
            self.repo,
            project_id=project_id,
            envelope=envelope,
            attempt=target_attempt,
            envelope_attempts=envelope_attempts,
            execution_id=execution_id,
        )
        if not _has_proven_failure(target_attempt, execution, policy_exceptions):
            raise ValueError(
                f"Tentativa {target_attempt.attempt_id!r} não possui falha comprovada para gerar retry."
            )

        bound_pkg, pointers, compilation_fp = _extract_verified_package_context(
            self.repo,
            project_id=project_id,
            envelope=envelope,
            require_valid=True,
        )

        merged_priors = self._reconstruct_mission_prior_deltas(
            project_id=project_id,
            mission_id=envelope.mission_id,
            target_attempt=target_attempt,
            repo_root=project.source_root,
            caller_prior_deltas=prior_deltas,
        )

        base_commit = execution.base_commit_sha if execution is not None else None
        if (
            (not isinstance(base_commit, str) or not base_commit.strip())
            and bound_pkg is not None
            and isinstance(bound_pkg.snapshot, dict)
        ):
            base_commit = bound_pkg.snapshot.get("base_commit_sha")
        if not isinstance(base_commit, str) or not base_commit.strip():
            raw_ref = envelope.base_ref.strip()
            base_commit = raw_ref if _HEX_COMMIT_RE.fullmatch(raw_ref) else None

        return build_failure_delta(
            attempt=target_attempt,
            created_at=created_at,
            execution=execution,
            package_id=envelope.package_id,
            compilation_fingerprint=compilation_fp,
            base_commit_sha=base_commit,
            recoverable_pointers=pointers,
            stale_entity_ids=stale_entity_ids,
            prior_deltas=merged_priors,
            policy_exceptions=policy_exceptions,
            evidence_refs=evidence_refs,
            provenance=provenance,
            repo_root=project.source_root,
        )

    def prepare_retry_compilation(
        self,
        *,
        project_id: str,
        envelope_id: str,
        stage_id: str,
        route: RouteType,
        budget_limit: int,
        created_at: str,
        attempt_id: str | None = None,
        execution_id: str | None = None,
        current_commit_sha: str | None = None,
        prunable_external_candidates: Sequence[Any] = (),
        external_candidates_token_budget: int | None = None,
        stale_entity_ids: Sequence[str] = (),
        prior_deltas: Sequence[FailureDeltaRecord] = (),
        policy_exceptions: Sequence[str] = (),
        evidence_refs: Sequence[str] = (),
        provenance: str | None = None,
        delta_max_bytes: int = 4096,
        delta_max_tokens: int = 400,
        target_harness: str | None = None,
        optional_overrides: dict[str, SelectionDecision] | None = None,
        resource_selections: dict[str, list[dict[str, Any]]] | None = None,
        resource_overrides: dict[str, dict[str, SelectionDecision]] | None = None,
    ) -> RetryCompilationPlan:
        """Prepara recompilação efêmera v2 de retry (Passagem 6B + Barreira R3) sem reexecução."""
        stage = self.repo.get_stage(stage_id)
        if stage is None or stage.project_id != project_id:
            raise ValueError(f"Stage {stage_id!r} não encontrado no projeto {project_id!r}.")

        envelope = self.repo.get_mission_envelope(envelope_id)
        if envelope is None or envelope.project_id != project_id:
            raise ValueError(
                f"MissionEnvelope {envelope_id!r} não encontrado no projeto {project_id!r}."
            )

        if envelope.package_id:
            bound_pkg, _ptrs, _fp = _extract_verified_package_context(
                self.repo,
                project_id=project_id,
                envelope=envelope,
                require_valid=True,
            )
            if bound_pkg is not None and stage_id != bound_pkg.stage_id:
                raise ValueError(
                    f"stage_id {stage_id!r} diverge de bound_pkg.stage_id {bound_pkg.stage_id!r}."
                )

        failure_delta = self.derive_failure_delta_for_envelope(
            project_id=project_id,
            envelope_id=envelope_id,
            created_at=created_at,
            attempt_id=attempt_id,
            execution_id=execution_id,
            stale_entity_ids=stale_entity_ids,
            prior_deltas=prior_deltas,
            policy_exceptions=policy_exceptions,
            evidence_refs=evidence_refs,
            provenance=provenance,
        )

        if failure_delta.recommended_action in (
            RecommendedContextAction.DO_NOT_RETRY,
            RecommendedContextAction.REQUEST_HUMAN_INTERVENTION,
        ):
            return RetryCompilationPlan(
                retry_allowed=False,
                blocked_reason=(
                    f"Retry bloqueado por governança/loop: "
                    f"{failure_delta.failure_class.value}/{failure_delta.recommended_action.value}"
                ),
                failure_delta=failure_delta,
                delta_candidate=None,
                prune_result=None,
                compiled_route=None,
            )

        # B1: prepare_retry_compilation exige que o alvo seja a tentativa mais recente da MISSÃO (todos os envelopes)
        mission_attempts = [
            att
            for att in self.repo.list_proposal_attempts(project_id)
            if att.mission_id == envelope.mission_id
        ]
        if mission_attempts:
            latest_mission_attempt = max(
                mission_attempts,
                key=lambda a: (a.started_at, a.attempt_number or 0, a.attempt_id),
            )
            if failure_delta.attempt_id != latest_mission_attempt.attempt_id:
                return RetryCompilationPlan(
                    retry_allowed=False,
                    blocked_reason=(
                        f"Tentativa alvo {failure_delta.attempt_id!r} não é a mais recente da missão "
                        f"({latest_mission_attempt.attempt_id!r})."
                    ),
                    failure_delta=failure_delta,
                    delta_candidate=None,
                    prune_result=None,
                    compiled_route=None,
                )

        # B2: delta anterior GOVERNANCE_OR_AUTH ou DO_NOT_RETRY mantém retry_allowed=False
        target_attempt_obj = next(
            (att for att in mission_attempts if att.attempt_id == failure_delta.attempt_id),
            None,
        )
        if target_attempt_obj is not None:
            prior_mission_deltas = self._reconstruct_mission_prior_deltas(
                project_id=project_id,
                mission_id=envelope.mission_id,
                target_attempt=target_attempt_obj,
                repo_root=None,
                caller_prior_deltas=prior_deltas,
            )
            if any(
                d.failure_class == FailureClass.GOVERNANCE_OR_AUTH
                or d.recommended_action == RecommendedContextAction.DO_NOT_RETRY
                for d in prior_mission_deltas
            ):
                return RetryCompilationPlan(
                    retry_allowed=False,
                    blocked_reason=(
                        "Retry bloqueado por delta anterior com GOVERNANCE_OR_AUTH ou DO_NOT_RETRY."
                    ),
                    failure_delta=failure_delta,
                    delta_candidate=None,
                    prune_result=None,
                    compiled_route=None,
                )

        # B3: stale_entity_ids nunca pode liberar o que seria bloqueado sem ele
        if stale_entity_ids:
            baseline_delta = self.derive_failure_delta_for_envelope(
                project_id=project_id,
                envelope_id=envelope_id,
                created_at=created_at,
                attempt_id=attempt_id,
                execution_id=execution_id,
                stale_entity_ids=(),
                prior_deltas=prior_deltas,
                policy_exceptions=policy_exceptions,
                evidence_refs=evidence_refs,
                provenance=provenance,
            )
            if baseline_delta.recommended_action in (
                RecommendedContextAction.DO_NOT_RETRY,
                RecommendedContextAction.REQUEST_HUMAN_INTERVENTION,
            ):
                return RetryCompilationPlan(
                    retry_allowed=False,
                    blocked_reason=(
                        f"Retry bloqueado sem stale_entity_ids: "
                        f"{baseline_delta.failure_class.value}/{baseline_delta.recommended_action.value}"
                    ),
                    failure_delta=failure_delta,
                    delta_candidate=None,
                    prune_result=None,
                    compiled_route=None,
                )

        delta_candidate = to_external_candidate(
            failure_delta,
            current_commit_sha=current_commit_sha,
            max_bytes=delta_max_bytes,
            max_tokens=delta_max_tokens,
        )

        if isinstance(prunable_external_candidates, (str, bytes)) or prunable_external_candidates:
            pruning_budget = (
                external_candidates_token_budget
                if external_candidates_token_budget is not None
                else max(0, budget_limit - delta_candidate.estimated_tokens)
            )
            prune_result = prune_external_candidates(
                prunable_external_candidates,
                max_tokens=pruning_budget,
            )
            kept_prunables = prune_result.kept
        else:
            prune_result = None
            kept_prunables = ()

        compiled_route = self.compiler.compile_route(
            stage_id,
            route,
            budget_limit,
            target_harness=target_harness,
            optional_overrides=optional_overrides,
            resource_selections=resource_selections,
            resource_overrides=resource_overrides,
            external_candidates=(delta_candidate, *kept_prunables),
            package_format=PackageFormat.V2,
        )

        included_in_candidates = any(
            cand.entity_type == "external_evidence"
            and cand.entity_id == delta_candidate.candidate_id
            and cand.decision == SelectionDecision.INCLUDED
            for cand in compiled_route.candidates
        )
        included_in_snapshot = any(
            isinstance(item, dict) and item.get("candidate_id") == delta_candidate.candidate_id
            for item in compiled_route.snapshot.get("external_evidence", ())
        )
        delta_included = included_in_candidates and included_in_snapshot

        if delta_candidate.validity_state == ValidityState.STALE:
            return RetryCompilationPlan(
                retry_allowed=False,
                blocked_reason="FAILURE_DELTA marcado como STALE e excluído pela Passagem 6B.",
                failure_delta=failure_delta,
                delta_candidate=delta_candidate,
                prune_result=prune_result,
                compiled_route=compiled_route,
            )

        if not delta_included:
            return RetryCompilationPlan(
                retry_allowed=False,
                blocked_reason="FAILURE_DELTA não foi incluído na compilação da rota de retry.",
                failure_delta=failure_delta,
                delta_candidate=delta_candidate,
                prune_result=prune_result,
                compiled_route=compiled_route,
            )

        if compiled_route.blockers:
            blocker_codes = ", ".join(b.code.value for b in compiled_route.blockers)
            return RetryCompilationPlan(
                retry_allowed=False,
                blocked_reason=f"Compilação bloqueada por blockers: {blocker_codes}.",
                failure_delta=failure_delta,
                delta_candidate=delta_candidate,
                prune_result=prune_result,
                compiled_route=compiled_route,
            )

        return RetryCompilationPlan(
            retry_allowed=True,
            blocked_reason=None,
            failure_delta=failure_delta,
            delta_candidate=delta_candidate,
            prune_result=prune_result,
            compiled_route=compiled_route,
        )


__all__ = [
    "PruneResult",
    "RetryCompilationPlan",
    "SelfCorrectionService",
    "prune_external_candidates",
]
