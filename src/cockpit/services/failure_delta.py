"""Classificador determinístico de falhas (FAILURE_DELTA) e trava anti-poda (fora da TCB)."""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Any

from cockpit.domain.enums import (
    ContextItemType,
    ExternalCandidateType,
    FailureClass,
    GovernanceVerdict,
    RecommendedContextAction,
    ValidityState,
)
from cockpit.domain.models import (
    CompilationCandidate,
    ContextItem,
    Decision,
    ExternalContextCandidate,
    FailureDeltaRecord,
    MissionExecutionRecord,
    RecoverablePointer,
    Skill,
)
from cockpit.domain.security import (
    canonical_json,
    compute_content_hash,
    detect_secrets,
    redact_secrets,
)
from cockpit.domain.text_guards import neutralize_reserved_untrusted_tags, neutralize_untrusted_tag
from cockpit.export.renderer import CharDiv4Estimator
from cockpit.services.observability_correlation import ProposalAttemptRecord

HARD_MAX_DELTA_BYTES = 32_768
HARD_MAX_DELTA_TOKENS = 4_800

_TIMEOUT_TOKENS: frozenset[str] = frozenset(
    {"timed_out", "timeout", "interrupted", "cancelled", "canceled"}
)
_TECHNICAL_ERROR_CODES: frozenset[str] = frozenset(
    {"agent_failed", "invalid_output", "adapter_error", "transport_error", "invocation_error"}
)
_GOV_ERROR_CODES_HARD: frozenset[str] = frozenset(
    {
        "secret_blocked",
        "project_mutation_detected",
        "egress_denied",
        "scope_violation",
        "policy_violation",
        "self_modified_oracle",
    }
)
_GOV_ERROR_CODES_HUMAN: frozenset[str] = frozenset({"termination_unconfirmed"})
_PRUNABLE_EXTERNAL_TYPES: frozenset[ExternalCandidateType] = frozenset(
    {
        ExternalCandidateType.CODE_SYMBOL,
        ExternalCandidateType.CODE_EXCERPT,
    }
)


def _require_bounded_int(value: Any, field_name: str, minimum: int, maximum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum or value > maximum:
        raise ValueError(
            f"{field_name} deve ser inteiro entre {minimum} e {maximum} (bool não permitido)."
        )
    return value


def _sanitize_value_for_delta(value: Any, field_path: str) -> Any:
    """Redige, valida ausência de segredos e neutraliza tags antes da serialização JSON."""
    if isinstance(value, str):
        redacted = redact_secrets(value)
        if detect_secrets(redacted, field_path):
            raise ValueError(f"Segredo detectado em {field_path}; conversão bloqueada.")
        return neutralize_untrusted_tag(
            neutralize_reserved_untrusted_tags(redacted) or "",
            "untrusted_code_evidence",
        )
    if isinstance(value, list):
        return [
            _sanitize_value_for_delta(item, f"{field_path}[{idx}]")
            for idx, item in enumerate(value)
        ]
    if isinstance(value, dict):
        return {
            key: _sanitize_value_for_delta(val, f"{field_path}.{key}")
            for key, val in value.items()
        }
    return value


def _is_failed_check_dict(chk: dict[str, Any]) -> bool:
    if chk.get("passed") is False:
        return True
    status = str(chk.get("status", "")).strip().lower()
    return status in {"fail", "failed", "error"}


def _collect_failure_text(
    attempt: ProposalAttemptRecord,
    execution: MissionExecutionRecord | None,
) -> str:
    parts: list[str] = []
    for text in (attempt.sanitized_error, attempt.error_code, attempt.stop_reason):
        if isinstance(text, str) and text.strip():
            parts.append(text)
    if execution is not None:
        for text in (execution.stderr, execution.error_message):
            if isinstance(text, str) and text.strip():
                parts.append(text)
        for chk in execution.check_results:
            if isinstance(chk, dict) and _is_failed_check_dict(chk):
                parts.append(canonical_json(chk))
    return "\n".join(parts)


def _normalize_failure_text(failure_blob: str, repo_root: str | None = None) -> str:
    """Normaliza apenas o texto da falha (sem acessar filesystem) para casamento de ponteiros."""
    normalized = re.sub(r"\\+", "/", failure_blob)
    if isinstance(repo_root, str) and repo_root.strip():
        norm_root = re.sub(r"\\+", "/", repo_root.strip()).rstrip("/")
        if norm_root:
            normalized = re.sub(
                rf"(?<![A-Za-z0-9_./]){re.escape(norm_root)}/",
                "",
                normalized,
            )
    normalized = re.sub(r"(?<![A-Za-z0-9_./])\./", "", normalized)
    return normalized


def _match_path_token(token: str, failure_blob: str) -> bool:
    pattern = rf"(?<![A-Za-z0-9_./\\]){re.escape(token)}(?![A-Za-z0-9_/\\]|\.[A-Za-z0-9_])"
    return re.search(pattern, failure_blob) is not None


def _match_symbol_token(symbol: str, failure_blob: str) -> bool:
    pattern = rf"(?<![A-Za-z0-9_]){re.escape(symbol)}(?![A-Za-z0-9_])"
    return re.search(pattern, failure_blob) is not None


def _pointer_matches_failure(ptr: RecoverablePointer, failure_blob: str) -> bool:
    loc = ptr.locator.strip()
    if not loc or not failure_blob:
        return False
    file_part = loc.split("#", 1)[0].split(":", 1)[0].strip()
    sym = loc.split("#", 1)[1].strip() if "#" in loc else ""

    loc_matched = len(loc) >= 3 and _match_path_token(loc, failure_blob)
    file_matched = len(file_part) >= 3 and _match_path_token(file_part, failure_blob)
    if loc_matched or file_matched:
        return True
    if sym:
        if len(sym) >= 3:
            return _match_symbol_token(sym, failure_blob)
        return False
    return False


def _has_failed_check(execution: MissionExecutionRecord | None) -> bool:
    if execution is None:
        return False
    return any(isinstance(chk, dict) and _is_failed_check_dict(chk) for chk in execution.check_results)


def _has_concrete_validation_failure(
    attempt: ProposalAttemptRecord,
    execution: MissionExecutionRecord | None,
) -> bool:
    return (
        _has_failed_check(execution)
        or (execution is not None and execution.exit_code not in (None, 0))
        or (attempt.exit_code not in (None, 0))
        or attempt.proposal_valid is False
    )


def build_failure_delta(
    *,
    attempt: ProposalAttemptRecord,
    created_at: str,
    execution: MissionExecutionRecord | None = None,
    package_id: str | None = None,
    compilation_fingerprint: str | None = None,
    base_commit_sha: str | None = None,
    recoverable_pointers: Sequence[RecoverablePointer] = (),
    stale_entity_ids: Sequence[str] = (),
    prior_deltas: Sequence[FailureDeltaRecord] = (),
    policy_exceptions: Sequence[str] = (),
    evidence_refs: Sequence[str] = (),
    provenance: str | None = None,
    repo_root: str | None = None,
) -> FailureDeltaRecord:
    """Classifica deterministicamente uma tentativa de proposta/execução em FailureDeltaRecord.

    Nota: `FailureClass.CONTEXT_EXCESSIVE` permanece reservado no enum para telemetria
    futura de saturação de orçamento e não é emitido por esta heurística.
    """
    if not isinstance(created_at, str) or not created_at.strip():
        raise ValueError("created_at obrigatório e não pode ser vazio.")
    if execution is not None and (
        execution.mission_id != attempt.mission_id or execution.envelope_id != attempt.envelope_id
    ):
        raise ValueError(
            "execution incompatível com attempt (mission_id/envelope_id divergentes)."
        )

    eff_base_commit = (
        base_commit_sha
        if base_commit_sha is not None
        else (execution.base_commit_sha if execution is not None else None)
    )
    eff_provenance = provenance or (
        f"attempt:{attempt.attempt_id}"
        + (f";execution:{execution.id}" if execution is not None else "")
    )
    eff_evidence_refs = tuple(
        dict.fromkeys(
            [
                *[r for r in evidence_refs if isinstance(r, str) and r.strip()],
                *(execution.evidence_ids if execution is not None else ()),
            ]
        )
    )

    signals: list[str] = []
    if attempt.error_code:
        signals.append(f"attempt.error_code={attempt.error_code}")
    if attempt.stop_reason:
        signals.append(f"attempt.stop_reason={attempt.stop_reason}")
    if attempt.termination_state:
        signals.append(f"attempt.termination_state={attempt.termination_state}")
    if execution is not None:
        if execution.timed_out:
            signals.append("execution.timed_out=True")
        if execution.self_modified_oracle:
            signals.append("execution.self_modified_oracle=True")
        if execution.governance_verdict is not None:
            signals.append(f"execution.governance_verdict={execution.governance_verdict.value}")
        if execution.exit_code is not None:
            signals.append(f"execution.exit_code={execution.exit_code}")
    primary_cleanup_failed = (
        execution is not None
        and str(execution.primary_cleanup_status or "").strip().lower() == "failed"
    )
    if primary_cleanup_failed:
        signals.append("execution.primary_cleanup_status=failed")

    # 1. Governança e segurança — prioridade máxima
    gov_action = str(attempt.governance_action or "").strip().lower()
    outcome_val = attempt.outcome_status.value.lower()
    err_code_norm = str(attempt.error_code or "").strip().lower()
    attempt_term_norm = str(attempt.termination_state or "").strip().lower()
    exec_term_norm = (
        str(execution.termination_state or "").strip().lower()
        if execution is not None
        else ""
    )
    unconfirmed = (
        attempt_term_norm == "termination_unconfirmed"
        or exec_term_norm == "termination_unconfirmed"
    )

    has_gov_signal = (
        bool(policy_exceptions)
        or unconfirmed
        or primary_cleanup_failed
        or gov_action in {"block_effect", "stop_mission", "request_human_decision"}
        or outcome_val.startswith("blocked_")
        or outcome_val == "egress_denied"
        or err_code_norm in _GOV_ERROR_CODES_HARD
        or err_code_norm in _GOV_ERROR_CODES_HUMAN
        or (
            execution is not None
            and (
                execution.self_modified_oracle
                or execution.scope_allowed is False
                or bool(execution.violations)
                or execution.governance_verdict == GovernanceVerdict.ESCALATE
                or (
                    execution.governance_verdict == GovernanceVerdict.DENY
                    and not _has_failed_check(execution)
                )
            )
        )
    )
    if has_gov_signal:
        hard_deny = (
            bool(policy_exceptions)
            or gov_action in {"block_effect", "stop_mission"}
            or outcome_val.startswith("blocked_")
            or outcome_val == "egress_denied"
            or err_code_norm in _GOV_ERROR_CODES_HARD
            or (
                execution is not None
                and (
                    execution.self_modified_oracle
                    or execution.scope_allowed is False
                    or bool(execution.violations)
                    or (
                        execution.governance_verdict == GovernanceVerdict.DENY
                        and gov_action != "request_human_decision"
                        and err_code_norm not in _GOV_ERROR_CODES_HUMAN
                    )
                )
            )
        )
        return FailureDeltaRecord(
            attempt_id=attempt.attempt_id,
            mission_id=attempt.mission_id,
            envelope_id=attempt.envelope_id,
            package_id=package_id,
            compilation_fingerprint=compilation_fingerprint,
            base_commit_sha=eff_base_commit,
            failure_class=FailureClass.GOVERNANCE_OR_AUTH,
            failure_code=attempt.error_code or "governance_blocked",
            evidence_refs=eff_evidence_refs,
            observed_signals=tuple(dict.fromkeys(signals)),
            recommended_pointer_ids=(),
            recommended_action=(
                RecommendedContextAction.DO_NOT_RETRY
                if hard_deny
                else RecommendedContextAction.REQUEST_HUMAN_INTERVENTION
            ),
            provenance=eff_provenance,
            created_at=created_at,
        )

    # Classificação determinística (passos 3 a 8)
    failure_class: FailureClass
    recommended_action: RecommendedContextAction
    recommended_pointer_ids: tuple[str, ...] = ()

    stop_norm = str(attempt.stop_reason or "").strip().lower()
    term_norm = str(attempt.termination_state or "").strip().lower()

    is_timeout = (
        (execution is not None and execution.timed_out)
        or err_code_norm in _TIMEOUT_TOKENS
        or stop_norm in _TIMEOUT_TOKENS
        or term_norm in _TIMEOUT_TOKENS
    )

    if is_timeout:
        failure_class = FailureClass.TIMEOUT_OR_INTERRUPTED
        recommended_action = RecommendedContextAction.PRESERVE_AND_INVESTIGATE
    elif err_code_norm in _TECHNICAL_ERROR_CODES or outcome_val in {
        "adapter_error",
        "invalid_output",
    }:
        failure_class = FailureClass.AGENT_TECHNICAL
        recommended_action = RecommendedContextAction.PRESERVE_AND_INVESTIGATE
    else:
        failure_blob = _normalize_failure_text(
            _collect_failure_text(attempt, execution), repo_root=repo_root
        )
        concrete_validation = _has_concrete_validation_failure(attempt, execution)
        explicit_stale = [s.strip() for s in stale_entity_ids if isinstance(s, str) and s.strip()]
        stale_from_ptrs = [
            p.entity_id
            for p in recoverable_pointers
            if p.validity_state == ValidityState.STALE
            and (not concrete_validation or _pointer_matches_failure(p, failure_blob))
        ]
        stale_combined = sorted({*stale_from_ptrs, *explicit_stale})
        if stale_combined:
            failure_class = FailureClass.CONTEXT_STALE
            recommended_action = RecommendedContextAction.REFRESH_STALE_CANDIDATE
            recommended_pointer_ids = tuple(stale_combined)
        else:
            matched_ptrs = sorted(
                {
                    p.entity_id
                    for p in recoverable_pointers
                    if _pointer_matches_failure(p, failure_blob)
                }
            )
            if matched_ptrs:
                failure_class = FailureClass.CONTEXT_MISSING
                recommended_action = RecommendedContextAction.RESOLVE_POINTER
                recommended_pointer_ids = tuple(matched_ptrs)
            elif concrete_validation:
                failure_class = FailureClass.VALIDATION_OR_VERIFICATION
                recommended_action = RecommendedContextAction.INSPECT_EVIDENCE
            else:
                failure_class = FailureClass.UNKNOWN
                recommended_action = RecommendedContextAction.PRESERVE_AND_INVESTIGATE

    # 2. Proteção robusta contra feedback loop (nunca rebaixa governança)
    seen_prior_ids: set[str] = set()
    unique_mission_priors: list[FailureDeltaRecord] = []
    for d in prior_deltas:
        if d.mission_id != attempt.mission_id or d.attempt_id == attempt.attempt_id:
            continue
        if d.attempt_id in seen_prior_ids:
            continue
        seen_prior_ids.add(d.attempt_id)
        unique_mission_priors.append(d)

    effective_loop_key = compilation_fingerprint or package_id or attempt.envelope_id
    repeated_same_key_and_class = [
        d
        for d in unique_mission_priors
        if (d.compilation_fingerprint or d.package_id or d.envelope_id) == effective_loop_key
        and d.failure_class == failure_class
    ]
    total_mission_priors = len(unique_mission_priors)

    loop_do_not_retry = len(repeated_same_key_and_class) >= 2 or total_mission_priors >= 4
    loop_human_intervention = len(repeated_same_key_and_class) >= 1 or total_mission_priors >= 3

    if loop_do_not_retry:
        signals.append(
            f"feedback_loop_detected=key:{len(repeated_same_key_and_class)},mission:{total_mission_priors}"
        )
        recommended_pointer_ids = ()
        recommended_action = RecommendedContextAction.DO_NOT_RETRY
    elif loop_human_intervention:
        signals.append(
            f"feedback_loop_detected=key:{len(repeated_same_key_and_class)},mission:{total_mission_priors}"
        )
        recommended_pointer_ids = ()
        recommended_action = RecommendedContextAction.REQUEST_HUMAN_INTERVENTION

    return FailureDeltaRecord(
        attempt_id=attempt.attempt_id,
        mission_id=attempt.mission_id,
        envelope_id=attempt.envelope_id,
        package_id=package_id,
        compilation_fingerprint=compilation_fingerprint,
        base_commit_sha=eff_base_commit,
        failure_class=failure_class,
        failure_code=attempt.error_code,
        evidence_refs=eff_evidence_refs,
        observed_signals=tuple(dict.fromkeys(signals)),
        recommended_pointer_ids=recommended_pointer_ids,
        recommended_action=recommended_action,
        provenance=eff_provenance,
        created_at=created_at,
    )


def validate_prunable_candidates(candidates: Sequence[Any]) -> tuple[ExternalContextCandidate, ...]:
    """Barreira de segurança fail-closed: rejeita qualquer tentativa de podar itens protegidos.

    Contrato fail-closed destinado a ser conectado diretamente na fatia do podador
    automático (Onda 5), bloqueando qualquer candidato fora da allowlist positiva
    ou com marcadores de origem/identidade de `FAILURE_DELTA`.
    """
    if isinstance(candidates, (str, bytes)) or not isinstance(candidates, Sequence):
        raise ValueError("candidates deve ser uma sequência explícita de ExternalContextCandidate.")

    validated: list[ExternalContextCandidate] = []
    for item in candidates:
        if isinstance(item, ContextItem):
            if item.mandatory:
                raise ValueError(f"Proibido podar ContextItem obrigatório ({item.id}).")
            if item.item_type in (ContextItemType.CONSTRAINT, ContextItemType.HARD_FACT):
                raise ValueError(
                    f"Proibido podar ContextItem protegido ({item.item_type.value}: {item.id})."
                )
            raise ValueError(f"ContextItem institucional ({item.id}) não é elegível para poda.")
        if isinstance(item, Decision):
            raise ValueError(f"Proibido podar Decision de mandato ({item.id}).")
        if isinstance(item, Skill):
            raise ValueError(f"Proibido podar Skill institucional ({item.id}).")
        if isinstance(item, CompilationCandidate):
            raise ValueError(
                f"CompilationCandidate ({item.entity_type}:{item.entity_id}) não pode ser podado."
            )
        if not isinstance(item, ExternalContextCandidate):
            raise ValueError(
                f"Objeto ambíguo ou não permitido para poda: {type(item).__name__}."
            )
        if getattr(item, "mandatory", False) is True:
            raise ValueError("Proibido podar candidato marcado como mandatory=True.")
        if item.entity_type not in _PRUNABLE_EXTERNAL_TYPES:
            raise ValueError(
                f"ExternalContextCandidate com entity_type={item.entity_type!r} não é elegível para poda."
            )
        if item.origin.strip().lower() == "failure_delta":
            raise ValueError("Proibido podar candidato com origin='failure_delta'.")
        if item.locator.strip().lower().startswith("failure_delta:"):
            raise ValueError("Proibido podar candidato com locator 'failure_delta:...'.")
        if item.candidate_id.strip().lower().startswith("fdelta:"):
            raise ValueError("Proibido podar candidato com candidate_id 'fdelta:...'.")
        if any(
            sig.strip().lower().startswith(("failure_class:", "recommended_action:"))
            for sig in item.relevance_signals
        ):
            raise ValueError("Proibido podar candidato com sinais de relevance de FAILURE_DELTA.")
        validated.append(item)

    return tuple(validated)


def to_external_candidate(
    record: FailureDeltaRecord,
    *,
    current_commit_sha: str | None = None,
    max_bytes: int = 4096,
    max_tokens: int = 400,
) -> ExternalContextCandidate:
    """Converte FailureDeltaRecord em ExternalContextCandidate sanitizado e untrusted."""
    eff_max_bytes = _require_bounded_int(max_bytes, "max_bytes", 1, HARD_MAX_DELTA_BYTES)
    eff_max_tokens = _require_bounded_int(max_tokens, "max_tokens", 1, HARD_MAX_DELTA_TOKENS)

    eff_current_commit: str | None = None
    if current_commit_sha is not None:
        if (
            not isinstance(current_commit_sha, str)
            or not current_commit_sha.strip()
            or "\r" in current_commit_sha
            or "\n" in current_commit_sha
        ):
            raise ValueError("current_commit_sha deve ser string não vazia sem quebras de linha.")
        eff_current_commit = current_commit_sha.strip()

    sanitized_dict = _sanitize_value_for_delta(
        record.to_dict(),
        f"failure_delta.{record.attempt_id}",
    )
    raw_json = canonical_json(sanitized_dict)
    redacted = redact_secrets(raw_json)
    safe_content = neutralize_untrusted_tag(
        neutralize_reserved_untrusted_tags(redacted) or "",
        "untrusted_code_evidence",
    )

    if detect_secrets(safe_content, f"failure_delta.{record.attempt_id}"):
        raise ValueError("Segredo detectado no FailureDeltaRecord; conversão bloqueada.")

    byte_size = len(safe_content.encode("utf-8"))
    est_tokens = CharDiv4Estimator().count(safe_content)
    if byte_size > eff_max_bytes or est_tokens > eff_max_tokens:
        raise ValueError(
            f"FailureDeltaRecord excede limites ({byte_size} bytes / {est_tokens} tokens)."
        )

    validity_state = (
        ValidityState.STALE
        if (
            record.base_commit_sha is not None
            and eff_current_commit is not None
            and record.base_commit_sha != eff_current_commit
        )
        else ValidityState.UNKNOWN
    )

    content_hash = compute_content_hash(safe_content)
    cand_id = (
        "fdelta:"
        + compute_content_hash(
            {
                "attempt_id": record.attempt_id,
                "mission_id": record.mission_id,
                "content_hash": content_hash,
            }
        )[7:19]
    )

    return ExternalContextCandidate(
        candidate_id=cand_id,
        entity_type=ExternalCandidateType.FAILURE_DELTA,
        locator=f"failure_delta:{record.attempt_id}",
        origin="failure_delta",
        content=safe_content,
        estimated_tokens=est_tokens,
        content_hash=content_hash,
        untrusted=True,
        commit_sha=record.base_commit_sha,
        file_hash=None,
        validity_state=validity_state,
        relevance_signals=(
            f"failure_class:{record.failure_class.value}",
            f"recommended_action:{record.recommended_action.value}",
        ),
    )
