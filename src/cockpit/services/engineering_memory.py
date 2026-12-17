"""Serviço governado de Memória de Engenharia (Entrega 2B / Roadmap 5.2)."""

from __future__ import annotations

from collections.abc import Sequence

from cockpit.domain.enums import (
    EngineeringMemoryType,
    MemoryReviewState,
    MemoryValidityStatus,
)
from cockpit.domain.models import (
    EngineeringMemoryEntry,
    EngineeringMemoryEvent,
    utc_now_iso,
)
from cockpit.domain.security import detect_secrets
from cockpit.repositories.store import (
    CockpitRepository,
    MissingEvidenceReferenceError,
)
from cockpit.services.mission_envelope import (
    EnvelopeValidationError,
    normalize_workspace_relpath,
    paths_overlap,
)

FACTUAL_MEMORY_TYPES: frozenset[EngineeringMemoryType] = frozenset(
    {
        EngineeringMemoryType.VERIFIED_FACT,
        EngineeringMemoryType.LESSON_LEARNED,
        EngineeringMemoryType.EXECUTION_FAILURE,
        EngineeringMemoryType.REGRESSION,
        EngineeringMemoryType.FIX_PATTERN,
    }
)

_TERMINAL_MEMORY_STATUSES: frozenset[MemoryValidityStatus] = frozenset(
    {MemoryValidityStatus.SUPERSEDED, MemoryValidityStatus.RETIRED}
)


class EngineeringMemoryError(ValueError):
    """Erro base para violações de contrato da Memória de Engenharia."""


class MemoryValidationError(EngineeringMemoryError):
    """Falha na validação de proveniência, escopo, evidências ou segredos."""


class MemoryStateError(EngineeringMemoryError):
    """Transição de validade/revisão inválida."""


class MemoryIntegrityError(EngineeringMemoryError):
    """Divergência entre ``content_hash`` persistido e conteúdo/proveniência."""


class MemoryNotFoundError(EngineeringMemoryError):
    """Registro de memória não encontrado."""


def _normalize_scope_list(scopes: Sequence[str]) -> list[str]:
    normalized: list[str] = []
    seen: set[str] = set()
    for raw in scopes:
        try:
            norm = normalize_workspace_relpath(raw)
        except EnvelopeValidationError as exc:
            raise MemoryValidationError(str(exc)) from exc
        key = norm.lower()
        if key not in seen:
            seen.add(key)
            normalized.append(norm)
    return normalized


class EngineeringMemoryService:
    """Gerencia ciclo de vida, revisão humana, integridade e consulta da Memória."""

    def __init__(self, repo: CockpitRepository) -> None:
        self.repo = repo

    def record_memory(
        self,
        *,
        project_id: str,
        memory_type: EngineeringMemoryType,
        title: str,
        summary: str,
        origin_kind: str,
        origin_ref: str,
        author: str,
        mission_id: str | None = None,
        envelope_id: str | None = None,
        context_text: str = "",
        cause_text: str = "",
        fix_text: str = "",
        applicability_scope: Sequence[str] = (),
        tags: Sequence[str] = (),
        evidence_ids: Sequence[str] = (),
        transient_env_failure: bool = False,
    ) -> EngineeringMemoryEntry:
        """Registra nova memória sempre em ``CANDIDATE`` + ``UNREVIEWED``."""
        self._validate_cross_references(
            project_id=project_id,
            mission_id=mission_id,
            envelope_id=envelope_id,
            evidence_ids=evidence_ids,
        )
        norm_scope = _normalize_scope_list(applicability_scope)
        dedup_evidence = list(dict.fromkeys(evidence_ids))

        entry = EngineeringMemoryEntry(
            project_id=project_id,
            memory_type=memory_type,
            title=title,
            summary=summary,
            origin_kind=origin_kind,
            origin_ref=origin_ref,
            author=author,
            mission_id=mission_id,
            envelope_id=envelope_id,
            context_text=context_text,
            cause_text=cause_text,
            fix_text=fix_text,
            applicability_scope=norm_scope,
            tags=list(tags),
            evidence_ids=dedup_evidence,
            transient_env_failure=transient_env_failure,
            validity_status=MemoryValidityStatus.CANDIDATE,
            review_state=MemoryReviewState.UNREVIEWED,
        )
        self._assert_no_secrets(entry)
        entry = entry.model_copy(update={"content_hash": entry.compute_memory_hash()})

        event = EngineeringMemoryEvent(
            memory_id=entry.id,
            event_type="recorded",
            from_validity=None,
            to_validity=MemoryValidityStatus.CANDIDATE,
            from_review=None,
            to_review=MemoryReviewState.UNREVIEWED,
            actor=author,
            rationale=f"Registro inicial de memória ({origin_kind}: {origin_ref}).",
        )
        return self.repo.create_engineering_memory(entry, event)

    def review_memory(
        self,
        memory_id: str,
        *,
        approved: bool,
        reviewed_by: str,
        review_rationale: str,
    ) -> EngineeringMemoryEntry:
        """Aplica revisão humana explícita apenas sobre memórias ``CANDIDATE`` + ``UNREVIEWED``."""
        if not reviewed_by.strip():
            raise MemoryValidationError("reviewed_by é obrigatório para revisão.")
        if not review_rationale.strip():
            raise MemoryValidationError("review_rationale é obrigatório para revisão.")

        current = self._require_verified(memory_id)
        if (
            current.validity_status != MemoryValidityStatus.CANDIDATE
            or current.review_state != MemoryReviewState.UNREVIEWED
        ):
            raise MemoryStateError(
                "review_memory aceito apenas em CANDIDATE + UNREVIEWED; "
                f"estado atual é {current.validity_status.value}/{current.review_state.value}."
            )

        now = utc_now_iso()
        if approved:
            if current.transient_env_failure:
                raise MemoryStateError(
                    "Falha transitória de ambiente (transient_env_failure=True) não pode ser promovida a ACTIVE."
                )
            if current.memory_type in FACTUAL_MEMORY_TYPES and not current.evidence_ids:
                raise MemoryValidationError(
                    f"Tipo factual {current.memory_type.value} exige evidence_ids vinculadas para ativação."
                )
            new_validity = MemoryValidityStatus.ACTIVE
            new_review = MemoryReviewState.APPROVED
            event_type = "reviewed_approved"
        else:
            new_validity = MemoryValidityStatus.RETIRED
            new_review = MemoryReviewState.REJECTED
            event_type = "reviewed_rejected"

        event = EngineeringMemoryEvent(
            memory_id=current.id,
            event_type=event_type,
            from_validity=current.validity_status,
            to_validity=new_validity,
            from_review=current.review_state,
            to_review=new_review,
            actor=reviewed_by,
            rationale=review_rationale,
            recorded_at=now,
        )
        try:
            return self.repo.transition_engineering_memory(
                current.id,
                expected_validity=current.validity_status,
                expected_review=current.review_state,
                new_validity=new_validity,
                new_review=new_review,
                event=event,
                reviewed_by=reviewed_by,
                reviewed_at=now,
                review_rationale=review_rationale,
                updated_at=now,
                require_evidence_project_id=current.project_id if approved else None,
                require_evidence_ids=tuple(current.evidence_ids) if approved else (),
            )
        except MissingEvidenceReferenceError as exc:
            raise MemoryValidationError(str(exc)) from exc

    def mark_stale(
        self,
        memory_id: str,
        *,
        actor: str,
        rationale: str,
    ) -> EngineeringMemoryEntry:
        """Marca uma memória ``ACTIVE`` como obsoleta (``STALE``)."""
        if not actor.strip() or not rationale.strip():
            raise MemoryValidationError("actor e rationale são obrigatórios para mark_stale.")

        current = self._require_verified(memory_id)
        if current.validity_status != MemoryValidityStatus.ACTIVE:
            raise MemoryStateError(
                f"mark_stale permitido apenas em ACTIVE; status atual é {current.validity_status.value}."
            )

        now = utc_now_iso()
        event = EngineeringMemoryEvent(
            memory_id=current.id,
            event_type="marked_stale",
            from_validity=current.validity_status,
            to_validity=MemoryValidityStatus.STALE,
            from_review=current.review_state,
            to_review=current.review_state,
            actor=actor,
            rationale=rationale,
            recorded_at=now,
        )
        return self.repo.transition_engineering_memory(
            current.id,
            expected_validity=current.validity_status,
            expected_review=current.review_state,
            new_validity=MemoryValidityStatus.STALE,
            new_review=current.review_state,
            event=event,
            updated_at=now,
        )

    def retire_memory(
        self,
        memory_id: str,
        *,
        actor: str,
        rationale: str,
    ) -> EngineeringMemoryEntry:
        """Descontinua (``RETIRED``) uma memória não terminal."""
        if not actor.strip() or not rationale.strip():
            raise MemoryValidationError("actor e rationale são obrigatórios para retire_memory.")

        current = self._require_verified(memory_id)
        if current.validity_status in _TERMINAL_MEMORY_STATUSES:
            raise MemoryStateError(
                f"Memória em estado terminal {current.validity_status.value} não pode ser retirada."
            )

        now = utc_now_iso()
        event = EngineeringMemoryEvent(
            memory_id=current.id,
            event_type="retired",
            from_validity=current.validity_status,
            to_validity=MemoryValidityStatus.RETIRED,
            from_review=current.review_state,
            to_review=current.review_state,
            actor=actor,
            rationale=rationale,
            recorded_at=now,
        )
        return self.repo.transition_engineering_memory(
            current.id,
            expected_validity=current.validity_status,
            expected_review=current.review_state,
            new_validity=MemoryValidityStatus.RETIRED,
            new_review=current.review_state,
            event=event,
            updated_at=now,
        )

    def supersede_memory(
        self,
        memory_id: str,
        *,
        project_id: str,
        actor: str,
        rationale: str,
        title: str | None = None,
        summary: str | None = None,
        context_text: str | None = None,
        cause_text: str | None = None,
        fix_text: str | None = None,
        applicability_scope: Sequence[str] | None = None,
        tags: Sequence[str] | None = None,
        evidence_ids: Sequence[str] | None = None,
        transient_env_failure: bool | None = None,
        mission_id: str | None = None,
        envelope_id: str | None = None,
    ) -> EngineeringMemoryEntry:
        """Cria nova versão em ``CANDIDATE`` + ``UNREVIEWED`` e marca a anterior ``SUPERSEDED``."""
        if not actor.strip() or not rationale.strip():
            raise MemoryValidationError("actor e rationale são obrigatórios para supersede_memory.")

        current = self._require_verified(memory_id)
        if current.project_id != project_id:
            raise MemoryValidationError(
                f"Não é permitido supersedir memória de outro projeto ({current.project_id} != {project_id})."
            )
        if current.validity_status in _TERMINAL_MEMORY_STATUSES:
            raise MemoryStateError(
                f"Memória em estado {current.validity_status.value} não pode ser supersedida."
            )

        resolved_mission = mission_id if mission_id is not None else current.mission_id
        resolved_envelope = envelope_id if envelope_id is not None else current.envelope_id
        resolved_evidence = (
            list(dict.fromkeys(evidence_ids))
            if evidence_ids is not None
            else list(current.evidence_ids)
        )
        self._validate_cross_references(
            project_id=project_id,
            mission_id=resolved_mission,
            envelope_id=resolved_envelope,
            evidence_ids=resolved_evidence,
        )
        resolved_scope = (
            _normalize_scope_list(applicability_scope)
            if applicability_scope is not None
            else list(current.applicability_scope)
        )

        now = utc_now_iso()
        new_entry = EngineeringMemoryEntry(
            project_id=current.project_id,
            memory_type=current.memory_type,
            title=title if title is not None else current.title,
            summary=summary if summary is not None else current.summary,
            origin_kind=current.origin_kind,
            origin_ref=current.origin_ref,
            author=actor,
            mission_id=resolved_mission,
            envelope_id=resolved_envelope,
            context_text=context_text if context_text is not None else current.context_text,
            cause_text=cause_text if cause_text is not None else current.cause_text,
            fix_text=fix_text if fix_text is not None else current.fix_text,
            applicability_scope=resolved_scope,
            tags=list(tags) if tags is not None else list(current.tags),
            evidence_ids=resolved_evidence,
            transient_env_failure=(
                transient_env_failure
                if transient_env_failure is not None
                else current.transient_env_failure
            ),
            validity_status=MemoryValidityStatus.CANDIDATE,
            review_state=MemoryReviewState.UNREVIEWED,
            reviewed_by=None,
            reviewed_at=None,
            review_rationale=None,
            supersedes_memory_id=current.id,
            version=current.version + 1,
            created_at=now,
            updated_at=now,
        )
        self._assert_no_secrets(new_entry)
        new_entry = new_entry.model_copy(update={"content_hash": new_entry.compute_memory_hash()})

        supersession_event = EngineeringMemoryEvent(
            memory_id=current.id,
            event_type="superseded",
            from_validity=current.validity_status,
            to_validity=MemoryValidityStatus.SUPERSEDED,
            from_review=current.review_state,
            to_review=current.review_state,
            actor=actor,
            rationale=f"Substituída por v{new_entry.version} ({new_entry.id}): {rationale}",
            recorded_at=now,
        )
        new_initial_event = EngineeringMemoryEvent(
            memory_id=new_entry.id,
            event_type="recorded_supersession",
            from_validity=None,
            to_validity=MemoryValidityStatus.CANDIDATE,
            from_review=None,
            to_review=MemoryReviewState.UNREVIEWED,
            actor=actor,
            rationale=f"Nova versão v{new_entry.version} sucedendo {current.id}: {rationale}",
            recorded_at=now,
        )
        return self.repo.supersede_engineering_memory(
            old_memory_id=current.id,
            expected_validity=current.validity_status,
            supersession_event=supersession_event,
            new_entry=new_entry,
            new_initial_event=new_initial_event,
            updated_at=now,
        )

    def query_memories(
        self,
        project_id: str,
        *,
        memory_type: EngineeringMemoryType | None = None,
        validity_status: MemoryValidityStatus | None = None,
        review_state: MemoryReviewState | None = None,
        tag: str | None = None,
        scope_prefix: str | None = None,
        envelope_id: str | None = None,
        include_historical: bool = False,
    ) -> list[EngineeringMemoryEntry]:
        """Consulta memórias com filtros combinados, excluindo obsoletas/supersedidas por padrão."""
        norm_scope_filter: str | None = None
        if scope_prefix is not None:
            try:
                norm_scope_filter = normalize_workspace_relpath(scope_prefix)
            except EnvelopeValidationError as exc:
                raise MemoryValidationError(str(exc)) from exc
        tag_filter = tag.strip().lower() if tag is not None else None

        entries = self.repo.list_engineering_memories(project_id)
        results: list[EngineeringMemoryEntry] = []
        for entry in entries:
            if validity_status is not None:
                if entry.validity_status != validity_status:
                    continue
            elif not include_historical and entry.validity_status in {
                MemoryValidityStatus.STALE,
                MemoryValidityStatus.SUPERSEDED,
                MemoryValidityStatus.RETIRED,
            }:
                continue

            if memory_type is not None and entry.memory_type != memory_type:
                continue
            if review_state is not None and entry.review_state != review_state:
                continue
            if envelope_id is not None and entry.envelope_id != envelope_id:
                continue
            if tag_filter is not None and not any(t.lower() == tag_filter for t in entry.tags):
                continue
            if norm_scope_filter is not None and not any(
                paths_overlap(s, norm_scope_filter) for s in entry.applicability_scope
            ):
                continue
            results.append(entry)
        return results

    def _validate_cross_references(
        self,
        *,
        project_id: str,
        mission_id: str | None,
        envelope_id: str | None,
        evidence_ids: Sequence[str],
    ) -> None:
        if self.repo.get_project(project_id) is None:
            raise MemoryValidationError(f"Projeto {project_id!r} não encontrado.")

        if envelope_id is not None:
            envelope = self.repo.get_mission_envelope(envelope_id)
            if envelope is None:
                raise MemoryValidationError(f"MissionEnvelope {envelope_id!r} não encontrado.")
            if envelope.project_id != project_id:
                raise MemoryValidationError(
                    f"MissionEnvelope {envelope_id!r} pertence a outro projeto ({envelope.project_id})."
                )
            if mission_id is not None and envelope.mission_id != mission_id:
                raise MemoryValidationError(
                    f"MissionEnvelope {envelope_id!r} pertence à missão {envelope.mission_id!r}, "
                    f"não {mission_id!r}."
                )

        if evidence_ids:
            project_evidence_ids = {ev.id for ev in self.repo.list_evidence(project_id)}
            missing = [eid for eid in evidence_ids if eid not in project_evidence_ids]
            if missing:
                raise MemoryValidationError(
                    f"Evidências inexistentes ou de outro projeto: {missing}"
                )

    @staticmethod
    def _assert_no_secrets(entry: EngineeringMemoryEntry) -> None:
        findings = detect_secrets(entry.content_payload())
        if findings:
            rules = ", ".join(f"{f.rule_name}@{f.field_path}" for f in findings)
            raise MemoryValidationError(f"Possível segredo detectado na memória: {rules}")

    def _require_verified(self, memory_id: str) -> EngineeringMemoryEntry:
        entry = self.repo.get_engineering_memory(memory_id)
        if entry is None:
            raise MemoryNotFoundError(f"EngineeringMemory {memory_id} não encontrada.")
        if not entry.verify_integrity():
            raise MemoryIntegrityError(
                f"Integridade comprometida para EngineeringMemory {entry.id}."
            )
        return entry
