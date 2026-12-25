"""Funções puras e determinísticas de classificação e seleção do compilador."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal

from cockpit.domain.enums import (
    IncludedLevel,
    LifecycleState,
    ReasonCode,
    RouteType,
    SelectionDecision,
    VerificationState,
)
from cockpit.domain.models import (
    CompilationCandidate,
    ContextItem,
    ContextRelation,
    Decision,
    Project,
    Skill,
    Stage,
)
from cockpit.export.renderer import TokenEstimator, format_skill_resource_block
from cockpit.ingestion.skill_resources import MAX_SELECTED_RESOURCES_PER_SKILL
from cockpit.repositories.store import CockpitRepository
from cockpit.services.compiler_estimation import estimate_skill
from cockpit.services.skill_resource_governance import SkillResourceGovernanceService

_VERIFICATION_RANK: dict[VerificationState, int] = {
    VerificationState.VERIFIED: 0,
    VerificationState.SUPPORTED: 1,
    VerificationState.NOT_APPLICABLE: 2,
    VerificationState.UNVERIFIED: 3,
    VerificationState.CONTRADICTED: 4,
}


@dataclass
class _OptionalEntry:
    entity_type: Literal["context_item", "decision", "skill"]
    entity_id: str
    title: str
    tier: int
    verification_rank: int
    tokens_full: int
    tokens_compact: int | None
    updated_at: str
    origin: str
    item: ContextItem | None = None
    decision_obj: Decision | None = None
    skill: Skill | None = None


def append_included(
    entry: _OptionalEntry,
    level: IncludedLevel,
    reason_code: ReasonCode,
    reason_text: str,
    tokens: int,
    included_items: list[ContextItem],
    included_decisions: list[Decision],
    included_skills: list[tuple[Skill, IncludedLevel]],
    candidates: list[CompilationCandidate],
) -> None:
    if entry.item is not None:
        included_items.append(entry.item)
    elif entry.decision_obj is not None:
        included_decisions.append(entry.decision_obj)
    elif entry.skill is not None:
        included_skills.append((entry.skill, level))
    candidates.append(
        CompilationCandidate(
            entity_type=entry.entity_type,
            entity_id=entry.entity_id,
            title=entry.title,
            decision=SelectionDecision.INCLUDED,
            included_level=level,
            reason_code=reason_code,
            reason_text=reason_text,
            estimated_tokens=tokens,
            origin=entry.origin,
        )
    )


def classify_item_tier(
    item: ContextItem,
    stage: Stage,
    stage_scope: set[str],
    relations: list[ContextRelation],
    tier1_ids: set[str],
) -> int:
    if item.stage_id == stage.id:
        return 1
    item_scope = {s.lower() for s in item.scope}
    if stage_scope and (stage_scope & item_scope):
        return 1
    for rel in relations:
        if (rel.from_entity_id in tier1_ids and rel.to_entity_id == item.id) or (
            rel.to_entity_id in tier1_ids and rel.from_entity_id == item.id
        ):
            return 2
    if item.stage_id is None:
        return 2
    return 3


def classify_decision_tier(
    dec: Decision,
    stage: Stage,
    stage_scope: set[str],
    relations: list[ContextRelation],
    tier1_ids: set[str],
) -> int:
    if dec.stage_id == stage.id:
        return 1
    dec_scope = {s.lower() for s in dec.scope}
    if stage_scope and (stage_scope & dec_scope):
        return 2
    for rel in relations:
        if (rel.from_entity_id in tier1_ids and rel.to_entity_id == dec.id) or (
            rel.to_entity_id in tier1_ids and rel.from_entity_id == dec.id
        ):
            return 2
    return 2 if dec.stage_id is None else 3


def ineligible_reason(state: LifecycleState) -> tuple[ReasonCode, str]:
    if state == LifecycleState.REVIEW_REQUIRED:
        return ReasonCode.REVIEW_REQUIRED, "Excluído automaticamente: item marcado como review_required."
    if state in (LifecycleState.SUPERSEDED, LifecycleState.REVOKED):
        return ReasonCode.DUPLICATE_OR_SUPERSEDED, f"Excluído: item em estado '{state.value}'."
    return ReasonCode.NOT_APPROVED, f"Excluído: item ainda não aprovado (estado '{state.value}')."


def select_optional_entries(
    *,
    route: RouteType,
    entries: list[_OptionalEntry],
    available_tokens: int,
    overrides: dict[str, SelectionDecision],
    included_items: list[ContextItem],
    included_decisions: list[Decision],
    included_skills: list[tuple[Skill, IncludedLevel]],
    candidates: list[CompilationCandidate],
    append_included_fn: Callable[..., None] = append_included,
) -> int:
    remaining = available_tokens
    tier1 = [e for e in entries if e.tier == 1]
    tier2 = [e for e in entries if e.tier == 2]
    tier3 = [e for e in entries if e.tier >= 3]

    # Primeiro aplica overrides explícitos humanos em itens opcionais
    handled: set[str] = set()
    for entry in entries:
        override = overrides.get(entry.entity_id)
        if override == SelectionDecision.EXCLUDED:
            handled.add(entry.entity_id)
            candidates.append(
                CompilationCandidate(
                    entity_type=entry.entity_type,
                    entity_id=entry.entity_id,
                    title=entry.title,
                    decision=SelectionDecision.EXCLUDED,
                    reason_code=ReasonCode.HUMAN_EXCLUDED,
                    reason_text="Excluído manualmente por override humano.",
                    estimated_tokens=entry.tokens_full,
                    origin=entry.origin,
                )
            )
        elif override == SelectionDecision.INCLUDED:
            cost = entry.tokens_full
            if cost <= remaining:
                handled.add(entry.entity_id)
                remaining -= cost
                level = IncludedLevel.N2 if entry.entity_type == "skill" else IncludedLevel.FULL
                append_included_fn(
                    entry,
                    level,
                    ReasonCode.HUMAN_INCLUDED,
                    "Incluído manualmente por override humano.",
                    cost,
                    included_items,
                    included_decisions,
                    included_skills,
                    candidates,
                )

    if route == RouteType.FOCUS:
        # Foco: esgota Tier 1 em profundidade máxima antes de considerar Tier 2
        all_tier1_fit = True
        for entry in tier1:
            if entry.entity_id in handled:
                continue
            if entry.tokens_full <= remaining:
                remaining -= entry.tokens_full
                level = IncludedLevel.N2 if entry.entity_type == "skill" else IncludedLevel.FULL
                append_included_fn(
                    entry,
                    level,
                    ReasonCode.DIRECTLY_RELEVANT,
                    "Selecionado na Rota de Foco por ligação direta com a etapa.",
                    entry.tokens_full,
                    included_items,
                    included_decisions,
                    included_skills,
                    candidates,
                )
            elif entry.entity_type == "skill" and entry.tokens_compact is not None and entry.tokens_compact <= remaining:
                remaining -= entry.tokens_compact
                append_included_fn(
                    entry,
                    IncludedLevel.N1,
                    ReasonCode.DOWNGRADED_BUDGET,
                    "Skill rebaixada para N1 (corpo N2 não enviado) para caber no orçamento.",
                    entry.tokens_compact,
                    included_items,
                    included_decisions,
                    included_skills,
                    candidates,
                )
            else:
                all_tier1_fit = False
                candidates.append(
                    CompilationCandidate(
                        entity_type=entry.entity_type,
                        entity_id=entry.entity_id,
                        title=entry.title,
                        decision=SelectionDecision.EXCLUDED,
                        reason_code=ReasonCode.EXCLUDED_BUDGET,
                        reason_text="Excluído na Rota de Foco por falta de orçamento disponível.",
                        estimated_tokens=entry.tokens_full,
                        origin=entry.origin,
                    )
                )

        for entry in tier2:
            if entry.entity_id in handled:
                continue
            if all_tier1_fit and entry.tokens_full <= remaining:
                remaining -= entry.tokens_full
                level = IncludedLevel.N2 if entry.entity_type == "skill" else IncludedLevel.FULL
                append_included_fn(
                    entry,
                    level,
                    ReasonCode.INCLUDED_FOR_COVERAGE,
                    "Item adjacente incluído após atender todo o Tier 1 com saldo disponível.",
                    entry.tokens_full,
                    included_items,
                    included_decisions,
                    included_skills,
                    candidates,
                )
            else:
                candidates.append(
                    CompilationCandidate(
                        entity_type=entry.entity_type,
                        entity_id=entry.entity_id,
                        title=entry.title,
                        decision=SelectionDecision.EXCLUDED,
                        reason_code=ReasonCode.EXCLUDED_LOW_RELEVANCE
                        if not all_tier1_fit
                        else ReasonCode.EXCLUDED_BUDGET,
                        reason_text="Rota de Foco priorizou itens diretos da etapa sobre relações adjacentes.",
                        estimated_tokens=entry.tokens_full,
                        origin=entry.origin,
                    )
                )
    else:
        # Cobertura: reserva até 40% do orçamento disponível para Tier 2 (quando houver Tier 2)
        # e prefere skills opcionais em N1 inicialmente para maximizar amplitude.
        active_tier2 = [e for e in tier2 if e.entity_id not in handled]
        tier2_reserve = int(remaining * 0.4) if active_tier2 else 0
        tier1_budget = remaining - tier2_reserve
        selected_skills_n1: list[tuple[int, _OptionalEntry]] = []

        for entry in tier1:
            if entry.entity_id in handled:
                continue
            if entry.entity_type == "skill" and entry.tokens_compact is not None:
                cost = entry.tokens_compact
                if cost <= tier1_budget:
                    tier1_budget -= cost
                    remaining -= cost
                    idx = len(included_skills)
                    append_included_fn(
                        entry,
                        IncludedLevel.N1,
                        ReasonCode.DOWNGRADED_FOR_COVERAGE,
                        "Skill incluída em N1 na Rota de Cobertura (corpo N2 não enviado) para preservar amplitude.",
                        cost,
                        included_items,
                        included_decisions,
                        included_skills,
                        candidates,
                    )
                    selected_skills_n1.append((idx, entry))
                else:
                    candidates.append(
                        CompilationCandidate(
                            entity_type=entry.entity_type,
                            entity_id=entry.entity_id,
                            title=entry.title,
                            decision=SelectionDecision.EXCLUDED,
                            reason_code=ReasonCode.EXCLUDED_BUDGET,
                            reason_text="Sem orçamento disponível na Rota de Cobertura.",
                            estimated_tokens=cost,
                            origin=entry.origin,
                        )
                    )
            else:
                if entry.tokens_full <= tier1_budget:
                    tier1_budget -= entry.tokens_full
                    remaining -= entry.tokens_full
                    append_included_fn(
                        entry,
                        IncludedLevel.FULL,
                        ReasonCode.DIRECTLY_RELEVANT,
                        "Item direto incluído na Rota de Cobertura.",
                        entry.tokens_full,
                        included_items,
                        included_decisions,
                        included_skills,
                        candidates,
                    )
                else:
                    candidates.append(
                        CompilationCandidate(
                            entity_type=entry.entity_type,
                            entity_id=entry.entity_id,
                            title=entry.title,
                            decision=SelectionDecision.EXCLUDED,
                            reason_code=ReasonCode.EXCLUDED_BUDGET,
                            reason_text="Sem orçamento na faixa primária da Rota de Cobertura.",
                            estimated_tokens=entry.tokens_full,
                            origin=entry.origin,
                        )
                    )

        for entry in active_tier2:
            cost = (
                entry.tokens_compact
                if entry.entity_type == "skill" and entry.tokens_compact is not None
                else entry.tokens_full
            )
            if cost <= remaining:
                remaining -= cost
                if entry.entity_type == "skill" and entry.tokens_compact is not None:
                    append_included_fn(
                        entry,
                        IncludedLevel.N1,
                        ReasonCode.DOWNGRADED_FOR_COVERAGE,
                        "Skill adjacente incluída em N1 na Rota de Cobertura (corpo N2 não enviado).",
                        cost,
                        included_items,
                        included_decisions,
                        included_skills,
                        candidates,
                    )
                else:
                    append_included_fn(
                        entry,
                        IncludedLevel.FULL,
                        ReasonCode.INCLUDED_FOR_COVERAGE,
                        "Item adjacente/decisão antecedente incluído para ampliar cobertura.",
                        cost,
                        included_items,
                        included_decisions,
                        included_skills,
                        candidates,
                    )
            else:
                candidates.append(
                    CompilationCandidate(
                        entity_type=entry.entity_type,
                        entity_id=entry.entity_id,
                        title=entry.title,
                        decision=SelectionDecision.EXCLUDED,
                        reason_code=ReasonCode.EXCLUDED_BUDGET,
                        reason_text="Excluído na Rota de Cobertura por limite de orçamento.",
                        estimated_tokens=cost,
                        origin=entry.origin,
                    )
                )

        # Se sobrou saldo após incluir Tier 1 e Tier 2, promove skills N1 -> N2
        for skill_idx, entry in selected_skills_n1:
            if entry.skill is None or entry.tokens_compact is None:
                continue
            delta = entry.tokens_full - entry.tokens_compact
            if delta <= remaining:
                remaining -= delta
                included_skills[skill_idx] = (entry.skill, IncludedLevel.N2)
                for c in candidates:
                    if c.entity_id == entry.entity_id and c.decision == SelectionDecision.INCLUDED:
                        c.included_level = IncludedLevel.N2
                        c.reason_code = ReasonCode.DIRECTLY_RELEVANT
                        c.reason_text = "Skill promovida para N2 com saldo restante na Rota de Cobertura."
                        c.estimated_tokens = entry.tokens_full
                        break

    for entry in tier3:
        if entry.entity_id in handled:
            continue
        candidates.append(
            CompilationCandidate(
                entity_type=entry.entity_type,
                entity_id=entry.entity_id,
                title=entry.title,
                decision=SelectionDecision.EXCLUDED,
                reason_code=ReasonCode.EXCLUDED_LOW_RELEVANCE,
                reason_text="Item periférico sem ligação direta ou adjacente com a etapa ativa.",
                estimated_tokens=entry.tokens_full,
                origin=entry.origin,
            )
        )

    return remaining


def select_n3_resources(
    *,
    repo: CockpitRepository,
    estimator: TokenEstimator,
    project: Project,
    remaining: int,
    included_skills: list[tuple[Skill, IncludedLevel]],
    candidates: list[CompilationCandidate],
    warnings: list[str],
    resource_selections: dict[str, list[dict[str, Any]]],
    resource_overrides: dict[str, dict[str, SelectionDecision]],
    included_skill_resources: dict[str, list[dict[str, Any]]],
    estimate_skill_fn: Callable[..., int] | None = None,
) -> int:
    """Executa S1 + B-skip + validação O1(a)/V2 + trava de override sobre skills N2."""
    gov = SkillResourceGovernanceService(repo)
    cand_by_id = {c.entity_id: c for c in candidates if c.entity_type == "skill"}

    for idx, (skl, level) in enumerate(list(included_skills)):
        if level != IncludedLevel.N2:
            continue
        requests = resource_selections.get(skl.id) or []
        if not requests:
            if skl.resources:
                inline_verdict = gov.evaluate_inline_resources_for_n3(skl)
                cand = cand_by_id.get(skl.id)
                if cand is not None:
                    cand.metadata.setdefault("resource_dispositions", []).append(
                        {
                            "resource_path": "<inline>",
                            "reason_code": inline_verdict.reason_code.value,
                            "reason_text": inline_verdict.reason_text,
                        }
                    )
            continue

        skl_overrides = resource_overrides.get(skl.id) or {}
        eligible_items: list[tuple[int, int, str, dict[str, Any]]] = []
        dispositions: list[dict[str, Any]] = []

        for req in requests:
            res_path = str(req["resource_path"])
            priority = int(req.get("priority", 0))
            observed_sha = str(req.get("observed_commit_sha") or skl.commit_sha)
            verdict = gov.evaluate_candidate(
                project=project,
                skill=skl,
                resource_path=res_path,
                observed_commit_sha=observed_sha,
            )
            if not verdict.eligible or verdict.validated_resource is None:
                override_decision = skl_overrides.get(res_path)
                if override_decision is not None:
                    gov.validate_resource_override(
                        decision=override_decision,
                        current_reason_code=verdict.reason_code,
                    )
                dispositions.append(
                    {
                        "resource_path": res_path,
                        "reason_code": verdict.reason_code.value,
                        "reason_text": verdict.reason_text,
                    }
                )
                continue

            loaded = verdict.validated_resource
            res_payload: dict[str, Any] = {
                "path": loaded.resource_path,
                "sha256": loaded.content_hash,
                "blob_git_oid": loaded.blob_git_oid,
                "content": loaded.text,
                "decision_id": verdict.decision_id,
                "authorized_skill_commit_sha": verdict.authorized_skill_commit_sha,
                "observed_skill_commit_sha": verdict.observed_skill_commit_sha,
            }
            est_tokens = estimator.count(format_skill_resource_block(skl.name, res_payload))
            eligible_items.append((priority, est_tokens, loaded.resource_path, res_payload))

        # S1: prioridade humana explícita; desempate por menor custo e caminho lexicográfico
        eligible_items.sort(key=lambda item: (item[0], item[1], item[2]))

        selected: list[dict[str, Any]] = []
        skipped_higher_priority = False
        for _prio, est_tokens, res_path, res_payload in eligible_items:
            if len(selected) >= MAX_SELECTED_RESOURCES_PER_SKILL:
                dispositions.append(
                    {
                        "resource_path": res_path,
                        "reason_code": ReasonCode.EXCLUDED_BUDGET.value,
                        "reason_text": f"Excede limite máximo de {MAX_SELECTED_RESOURCES_PER_SKILL} recursos por skill.",
                    }
                )
                continue
            if est_tokens <= remaining:
                remaining -= est_tokens
                selected.append(res_payload)
                dispositions.append(
                    {
                        "resource_path": res_path,
                        "reason_code": ReasonCode.RESOURCE_INCLUDED.value,
                        "reason_text": (
                            "Incluído em N3 (B-skip: item mais prioritário não coube no saldo)."
                            if skipped_higher_priority
                            else "Incluído em N3 por prioridade humana e orçamento."
                        ),
                        "estimated_tokens": est_tokens,
                        "decision_id": res_payload["decision_id"],
                        "authorized_skill_commit_sha": res_payload["authorized_skill_commit_sha"],
                        "observed_skill_commit_sha": res_payload["observed_skill_commit_sha"],
                    }
                )
            else:
                skipped_higher_priority = True
                warnings.append(
                    f"Recurso '{res_path}' da skill '{skl.name}' pulado por B-skip (excede saldo restante)."
                )
                dispositions.append(
                    {
                        "resource_path": res_path,
                        "reason_code": ReasonCode.EXCLUDED_BUDGET.value,
                        "reason_text": "Excluído por orçamento (B-skip); fila continuou para itens seguintes.",
                        "estimated_tokens": est_tokens,
                    }
                )

        cand = cand_by_id.get(skl.id)
        if cand is not None:
            cand.metadata["resource_dispositions"] = dispositions
        if selected:
            included_skills[idx] = (skl, IncludedLevel.N3)
            included_skill_resources[skl.id] = selected
            if cand is not None:
                cand.included_level = IncludedLevel.N3
                cand.estimated_tokens = (
                    estimate_skill_fn(skl, IncludedLevel.N3, selected)
                    if estimate_skill_fn is not None
                    else estimate_skill(estimator, skl, IncludedLevel.N3, selected)
                )
                cand.metadata["selected_resources"] = selected

    return remaining
