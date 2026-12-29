"""Serviço de domínio e governança para MissionEnvelope (Entrega 2A / Contrato 2)."""

from __future__ import annotations

import ntpath
import posixpath
import re
from collections.abc import Sequence
from enum import StrEnum
from typing import Any

from cockpit.domain.enums import (
    LifecycleState,
    MissionEnvelopeStatus,
    PackageStatus,
    PlanningVerdict,
    SnapshotHashStatus,
)
from cockpit.domain.models import (
    CommandSpec,
    Decision,
    MissionEnvelope,
    MissionEnvelopeTransition,
    Package,
    new_id,
    utc_now_iso,
)
from cockpit.domain.security import detect_secrets
from cockpit.export.renderer import verify_snapshot_integrity
from cockpit.repositories.store import CockpitRepository

_DRIVE_PREFIX_RE = re.compile(r"^[A-Za-z]:")

ALLOWED_TRANSITIONS: dict[MissionEnvelopeStatus, frozenset[MissionEnvelopeStatus]] = {
    MissionEnvelopeStatus.DRAFT: frozenset(
        {MissionEnvelopeStatus.VALIDATED, MissionEnvelopeStatus.REJECTED}
    ),
    MissionEnvelopeStatus.VALIDATED: frozenset(
        {
            MissionEnvelopeStatus.AUTHORIZED,
            MissionEnvelopeStatus.REJECTED,
            MissionEnvelopeStatus.SUPERSEDED,
        }
    ),
    MissionEnvelopeStatus.AUTHORIZED: frozenset(
        {
            MissionEnvelopeStatus.DISPATCHED,
            MissionEnvelopeStatus.SUPERSEDED,
            MissionEnvelopeStatus.INTERRUPTED,
        }
    ),
    MissionEnvelopeStatus.DISPATCHED: frozenset(
        {
            MissionEnvelopeStatus.COMPLETED,
            MissionEnvelopeStatus.INTERRUPTED,
        }
    ),
    MissionEnvelopeStatus.COMPLETED: frozenset(),
    MissionEnvelopeStatus.INTERRUPTED: frozenset(),
    MissionEnvelopeStatus.SUPERSEDED: frozenset(),
    MissionEnvelopeStatus.REJECTED: frozenset(),
}

REPLAN_SOURCE_STATUSES: frozenset[MissionEnvelopeStatus] = frozenset(
    {MissionEnvelopeStatus.VALIDATED, MissionEnvelopeStatus.AUTHORIZED}
)

POST_EXECUTION_FOLLOWUP_STATUSES: frozenset[MissionEnvelopeStatus] = frozenset(
    {MissionEnvelopeStatus.COMPLETED, MissionEnvelopeStatus.INTERRUPTED}
)


class MissionEnvelopeError(ValueError):
    """Erro base para violações de contrato do MissionEnvelope."""


class EnvelopeValidationError(MissionEnvelopeError):
    """Falha na validação determinística de caminhos, comandos, critérios ou segredos."""


class EnvelopeStateError(MissionEnvelopeError):
    """Transição de estado inválida ou tentativa de mutação em envelope imutável."""


class EnvelopeIntegrityError(MissionEnvelopeError):
    """Divergência entre ``envelope_hash`` persistido e conteúdo contratual."""


class EnvelopeNotFoundError(MissionEnvelopeError):
    """Envelope não encontrado no repositório."""


def validate_bound_package_integrity(
    repo: CockpitRepository,
    envelope: MissionEnvelope,
) -> Package | None:
    """Valida integridade, status APPROVED e vínculo de projeto do pacote ligado ao envelope (fail-closed)."""
    if envelope.package_id is None or envelope.package_id == "":
        return None
    pkg_id = envelope.package_id.strip()
    if not pkg_id:
        raise EnvelopeIntegrityError("envelope.package_id não pode conter apenas espaços.")

    bound_pkg = repo.get_package_for_project(envelope.project_id, pkg_id)
    if bound_pkg is None:
        raise EnvelopeIntegrityError(
            f"Pacote vinculado {pkg_id!r} não encontrado no projeto {envelope.project_id!r}."
        )
    if bound_pkg.status != PackageStatus.APPROVED:
        raise EnvelopeIntegrityError(
            f"Pacote vinculado {pkg_id!r} não está em status APPROVED ({bound_pkg.status.value!r})."
        )
    if (
        not isinstance(bound_pkg.snapshot, dict)
        or verify_snapshot_integrity(bound_pkg.snapshot) != SnapshotHashStatus.VALID
    ):
        raise EnvelopeIntegrityError(
            f"Snapshot do pacote vinculado {pkg_id!r} falhou na verificação de integridade."
        )
    if (
        not isinstance(bound_pkg.content_hash, str)
        or not bound_pkg.content_hash.strip()
        or bound_pkg.content_hash != bound_pkg.snapshot.get("content_hash")
    ):
        raise EnvelopeIntegrityError(
            f"content_hash do pacote vinculado {pkg_id!r} inválido ou divergente do snapshot."
        )
    expected_hash = (envelope.context_hash or "").strip()
    if not expected_hash or bound_pkg.content_hash != expected_hash:
        raise EnvelopeIntegrityError(
            f"content_hash do pacote vinculado {pkg_id!r} ausente ou divergente de envelope.context_hash."
        )
    return bound_pkg


class MandateDecisionErrorCode(StrEnum):
    """Códigos tipados de falha na validação de decisões do mandato."""

    INVALID_REF = "invalid_ref"
    NOT_FOUND = "not_found"
    PROJECT_MISMATCH = "project_mismatch"
    NOT_APPROVED = "not_approved"
    REVOKED = "revoked"
    SUPERSEDED = "superseded"


class MandateDecisionValidationError(EnvelopeValidationError):
    """Erro tipado ao validar ``authorization_ref``, ``decision_ids`` ou ``decision_ref``."""

    def __init__(
        self,
        code: MandateDecisionErrorCode,
        decision_ref: str,
        message: str,
    ) -> None:
        self.code = code
        self.decision_ref = decision_ref
        super().__init__(message)


def validate_decision_record(
    repo: CockpitRepository,
    *,
    project_id: str,
    decision_ref: str,
    label: str = "Decisão autorizadora",
) -> Decision:
    """Valida existência, vínculo de projeto, estado ``APPROVED`` e ausência de revogação/substituição."""
    cleaned = decision_ref.strip() if isinstance(decision_ref, str) else ""
    if not cleaned:
        raise MandateDecisionValidationError(
            MandateDecisionErrorCode.INVALID_REF,
            decision_ref if isinstance(decision_ref, str) else "",
            f"{label} inválida ou vazia.",
        )

    decision = repo.get_decision(cleaned)
    if decision is None:
        raise MandateDecisionValidationError(
            MandateDecisionErrorCode.NOT_FOUND,
            cleaned,
            f"{label} {cleaned!r} não encontrada.",
        )
    if decision.project_id != project_id:
        raise MandateDecisionValidationError(
            MandateDecisionErrorCode.PROJECT_MISMATCH,
            cleaned,
            f"{label} {cleaned!r} pertence a outro projeto.",
        )
    if decision.supersedes_id is not None and decision.supersedes_id.strip() == decision.id:
        raise MandateDecisionValidationError(
            MandateDecisionErrorCode.INVALID_REF,
            cleaned,
            f"{label} {cleaned!r} possui autorreferência inválida em supersedes_id.",
        )
    if (
        decision.lifecycle_state == LifecycleState.REVOKED
        or decision.revoked_at is not None
        or bool((decision.revocation_rationale or "").strip())
    ):
        raise MandateDecisionValidationError(
            MandateDecisionErrorCode.REVOKED,
            cleaned,
            f"{label} {cleaned!r} foi revogada.",
        )
    if decision.lifecycle_state == LifecycleState.SUPERSEDED or any(
        other.supersedes_id == decision.id
        and other.id != decision.id
        and other.lifecycle_state in {LifecycleState.APPROVED, LifecycleState.SUPERSEDED}
        and other.revoked_at is None
        and not (other.revocation_rationale or "").strip()
        for other in repo.list_decisions(project_id)
    ):
        raise MandateDecisionValidationError(
            MandateDecisionErrorCode.SUPERSEDED,
            cleaned,
            f"{label} {cleaned!r} foi substituída.",
        )
    if decision.lifecycle_state != LifecycleState.APPROVED:
        raise MandateDecisionValidationError(
            MandateDecisionErrorCode.NOT_APPROVED,
            cleaned,
            f"{label} {cleaned!r} não está APPROVED.",
        )
    return decision


def validate_mandate_decisions(
    repo: CockpitRepository,
    *,
    project_id: str,
    authorization_ref: str,
    decision_ids: Sequence[str] = (),
) -> list[Decision]:
    """Valida ``authorization_ref`` e todas as ``decision_ids`` vinculadas ao mandato."""
    validated: list[Decision] = [
        validate_decision_record(
            repo,
            project_id=project_id,
            decision_ref=authorization_ref,
            label="Decisão autorizadora",
        )
    ]
    for did in decision_ids:
        validated.append(
            validate_decision_record(
                repo,
                project_id=project_id,
                decision_ref=did,
                label="Decisão do mandato",
            )
        )
    return validated


def normalize_workspace_relpath(raw_path: str) -> str:
    """Normaliza um caminho relativo ao workspace, rejeitando escapes e absolutos/UNC."""
    if not isinstance(raw_path, str):
        raise EnvelopeValidationError("Caminho deve ser string.")
    if "\x00" in raw_path:
        raise EnvelopeValidationError("Caminho não pode conter byte NUL (\\x00).")

    cleaned = raw_path.strip()
    if not cleaned:
        raise EnvelopeValidationError("Caminho não pode ser vazio.")
    if any(ch in cleaned for ch in ("*", "?", "[")):
        raise EnvelopeValidationError(
            f"Caminho literal não pode conter caracteres de glob ('*', '?', '['): {raw_path!r}"
        )
    if cleaned.startswith(("/", "\\")) or ":" in cleaned or ntpath.isabs(cleaned) or _DRIVE_PREFIX_RE.match(cleaned):
        raise EnvelopeValidationError(f"Caminho deve ser relativo ao workspace (sem drive/ADS): {raw_path!r}")

    posix_like = cleaned.replace("\\", "/")
    parts = [p for p in posix_like.split("/") if p not in ("", ".")]
    if any(p == ".." for p in parts):
        raise EnvelopeValidationError(f"Caminho não pode conter travessia '..': {raw_path!r}")

    normalized = posixpath.normpath("/".join(parts)) if parts else "."
    if normalized.startswith(".."):
        raise EnvelopeValidationError(f"Caminho escapa do workspace: {raw_path!r}")
    return normalized


def paths_overlap(path_a: str, path_b: str) -> bool:
    """Verifica sobreposição hierárquica case-insensitive entre dois caminhos normalizados."""
    norm_a = normalize_workspace_relpath(path_a).lower()
    norm_b = normalize_workspace_relpath(path_b).lower()
    if norm_a == "." or norm_b == ".":
        return True
    return (
        norm_a == norm_b
        or norm_a.startswith(norm_b + "/")
        or norm_b.startswith(norm_a + "/")
    )


def _normalize_path_list(paths: Sequence[str], *, forbid_git_write: bool = False) -> list[str]:
    result: list[str] = []
    seen: set[str] = set()
    for raw in paths:
        norm = normalize_workspace_relpath(raw)
        if forbid_git_write:
            lowered = norm.lower()
            if lowered == "." or lowered == ".git" or lowered.startswith(".git/"):
                raise EnvelopeValidationError(
                    f"Caminho '{raw}' em allowed_write_paths não pode abranger '.git' ou raiz '.'."
                )
        key = norm.lower()
        if key not in seen:
            seen.add(key)
            result.append(norm)
    return result


class MissionEnvelopeService:
    """Gerencia ciclo de vida, validação determinística, imutabilidade e replanejamento."""

    def __init__(self, repo: CockpitRepository) -> None:
        self.repo = repo

    def create_envelope(
        self,
        *,
        project_id: str,
        goal_id: str,
        base_ref: str,
        objective: str,
        actor: str = "planner",
        mission_id: str | None = None,
        package_id: str | None = None,
        context_hash: str = "",
        decision_ids: Sequence[str] = (),
        check_rule_refs: Sequence[str] = (),
        assumptions: Sequence[str] = (),
        planning_verdict: PlanningVerdict = PlanningVerdict.VALID,
        knowledge_refs: Sequence[str] = (),
        allowed_read_paths: Sequence[str] = (),
        allowed_write_paths: Sequence[str] = (),
        forbidden_paths: Sequence[str] = (),
        allowed_commands: Sequence[CommandSpec] = (),
        resource_budget: dict[str, Any] | None = None,
        retry_budget: int = 0,
        acceptance_criteria: Sequence[str] = (),
        required_checks: Sequence[str] = (),
        expected_evidence: Sequence[str] = (),
        stop_conditions: Sequence[str] = (),
        execution_policy_id: str | None = None,
    ) -> MissionEnvelope:
        """Cria um novo MissionEnvelope sempre em estado ``DRAFT`` (nunca autorizado)."""
        if not actor.strip():
            raise EnvelopeValidationError("actor não pode ser vazio.")

        norm_cmds = [
            cmd.model_copy(update={"cwd_rel": normalize_workspace_relpath(cmd.cwd_rel)})
            for cmd in allowed_commands
        ]
        envelope = MissionEnvelope(
            mission_id=mission_id or new_id("msn"),
            envelope_version=1,
            supersedes_envelope_id=None,
            goal_id=goal_id,
            project_id=project_id,
            base_ref=base_ref,
            objective=objective,
            package_id=package_id,
            context_hash=context_hash,
            decision_ids=list(decision_ids),
            check_rule_refs=list(check_rule_refs),
            assumptions=list(assumptions),
            planning_verdict=planning_verdict,
            knowledge_refs=list(knowledge_refs),
            allowed_read_paths=_normalize_path_list(allowed_read_paths),
            allowed_write_paths=_normalize_path_list(allowed_write_paths, forbid_git_write=True),
            forbidden_paths=_normalize_path_list(forbidden_paths),
            allowed_commands=norm_cmds,
            resource_budget=dict(resource_budget or {}),
            retry_budget=retry_budget,
            acceptance_criteria=list(acceptance_criteria),
            required_checks=list(required_checks),
            expected_evidence=list(expected_evidence),
            stop_conditions=list(stop_conditions),
            execution_policy_id=execution_policy_id,
            status=MissionEnvelopeStatus.DRAFT,
            authorized_by=None,
            authorized_at=None,
            authorization_ref=None,
        )
        envelope = envelope.model_copy(update={"envelope_hash": envelope.compute_envelope_hash()})
        transition = MissionEnvelopeTransition(
            envelope_id=envelope.id,
            from_status=None,
            to_status=MissionEnvelopeStatus.DRAFT,
            actor=actor,
            reason="Criação inicial do MissionEnvelope em DRAFT.",
        )
        return self.repo.create_mission_envelope(envelope, transition)

    def update_draft(
        self,
        envelope_id: str,
        *,
        objective: str | None = None,
        base_ref: str | None = None,
        allowed_read_paths: Sequence[str] | None = None,
        allowed_write_paths: Sequence[str] | None = None,
        forbidden_paths: Sequence[str] | None = None,
        allowed_commands: Sequence[CommandSpec] | None = None,
        acceptance_criteria: Sequence[str] | None = None,
        required_checks: Sequence[str] | None = None,
        expected_evidence: Sequence[str] | None = None,
        stop_conditions: Sequence[str] | None = None,
        resource_budget: dict[str, Any] | None = None,
        retry_budget: int | None = None,
    ) -> MissionEnvelope:
        """Atualiza campos contratuais somente enquanto o envelope está em ``DRAFT``."""
        current = self._require_envelope(envelope_id)
        if current.status != MissionEnvelopeStatus.DRAFT:
            raise EnvelopeStateError(
                f"Mutação direta permitida apenas em DRAFT; status atual é {current.status.value}. "
                "Use replan_envelope() para emitir nova versão."
            )

        updates: dict[str, Any] = {"updated_at": utc_now_iso()}
        if objective is not None:
            updates["objective"] = objective
        if base_ref is not None:
            updates["base_ref"] = base_ref
        if allowed_read_paths is not None:
            updates["allowed_read_paths"] = _normalize_path_list(allowed_read_paths)
        if allowed_write_paths is not None:
            updates["allowed_write_paths"] = _normalize_path_list(
                allowed_write_paths, forbid_git_write=True
            )
        if forbidden_paths is not None:
            updates["forbidden_paths"] = _normalize_path_list(forbidden_paths)
        if allowed_commands is not None:
            updates["allowed_commands"] = [
                cmd.model_copy(update={"cwd_rel": normalize_workspace_relpath(cmd.cwd_rel)})
                for cmd in allowed_commands
            ]
        if acceptance_criteria is not None:
            updates["acceptance_criteria"] = list(acceptance_criteria)
        if required_checks is not None:
            updates["required_checks"] = list(required_checks)
        if expected_evidence is not None:
            updates["expected_evidence"] = list(expected_evidence)
        if stop_conditions is not None:
            updates["stop_conditions"] = list(stop_conditions)
        if resource_budget is not None:
            updates["resource_budget"] = dict(resource_budget)
        if retry_budget is not None:
            updates["retry_budget"] = retry_budget

        updated = current.model_copy(update=updates)
        updated = updated.model_copy(update={"envelope_hash": updated.compute_envelope_hash()})
        return self.repo.update_draft_mission_envelope(updated)

    def validate_envelope(self, envelope_id: str, *, actor: str = "validator") -> MissionEnvelope:
        """Executa validação determinística (``DRAFT -> VALIDATED``), sem autorizar execução."""
        current = self._require_envelope(envelope_id)
        self._assert_transition_allowed(current.status, MissionEnvelopeStatus.VALIDATED)

        if not current.acceptance_criteria or any(
            not c.strip() for c in current.acceptance_criteria
        ):
            raise EnvelopeValidationError("acceptance_criteria deve conter ao menos um critério válido.")

        norm_write = _normalize_path_list(current.allowed_write_paths, forbid_git_write=True)
        norm_forbidden = _normalize_path_list(current.forbidden_paths)
        for w_path in norm_write:
            for f_path in norm_forbidden:
                if paths_overlap(w_path, f_path):
                    raise EnvelopeValidationError(
                        f"Conflito de escopo: allowed_write_paths ({w_path!r}) "
                        f"sobrepõe forbidden_paths ({f_path!r})."
                    )

        for cmd in current.allowed_commands:
            normalize_workspace_relpath(cmd.cwd_rel)

        findings = detect_secrets(current.contract_payload())
        if findings:
            rules = ", ".join(f"{f.rule_name}@{f.field_path}" for f in findings)
            raise EnvelopeValidationError(f"Possível segredo detectado no contrato: {rules}")

        canonical_hash = current.compute_envelope_hash()
        transition = MissionEnvelopeTransition(
            envelope_id=current.id,
            from_status=MissionEnvelopeStatus.DRAFT,
            to_status=MissionEnvelopeStatus.VALIDATED,
            actor=actor,
            reason="Validação determinística aprovada (caminhos, critérios e segredos).",
        )
        return self.repo.transition_mission_envelope(
            current.id,
            expected_from_status=MissionEnvelopeStatus.DRAFT,
            new_status=MissionEnvelopeStatus.VALIDATED,
            transition=transition,
            envelope_hash=canonical_hash,
        )

    def authorize_envelope(
        self,
        envelope_id: str,
        *,
        authorized_by: str,
        authorization_ref: str,
        reason: str = "Autorização explícita de execução.",
        auth_audit: dict[str, str | None] | None = None,
    ) -> MissionEnvelope:
        """Autoriza um envelope já ``VALIDATED``, congelando-o para imutabilidade."""
        if not authorized_by.strip():
            raise EnvelopeValidationError("authorized_by é obrigatório para autorização.")
        if not authorization_ref.strip():
            raise EnvelopeValidationError("authorization_ref rastreável é obrigatório para autorização.")
        if not reason.strip():
            raise EnvelopeValidationError("reason não pode ser vazio.")

        current = self._require_envelope(envelope_id)
        self._assert_transition_allowed(current.status, MissionEnvelopeStatus.AUTHORIZED)
        if not current.verify_integrity():
            raise EnvelopeIntegrityError(
                f"Falha de integridade: envelope_hash de {current.id} diverge do conteúdo validado."
            )

        validate_mandate_decisions(
            self.repo,
            project_id=current.project_id,
            authorization_ref=authorization_ref,
            decision_ids=current.decision_ids,
        )

        now = utc_now_iso()
        audit = auth_audit or {}
        transition = MissionEnvelopeTransition(
            envelope_id=current.id,
            from_status=MissionEnvelopeStatus.VALIDATED,
            to_status=MissionEnvelopeStatus.AUTHORIZED,
            actor=authorized_by,
            decision_ref=authorization_ref,
            reason=reason,
            recorded_at=now,
            declared_actor=audit.get("declared_actor", authorized_by),
            authenticated_principal=audit.get("authenticated_principal"),
            auth_mechanism=audit.get("auth_mechanism"),
            human_confirmation_evidence=audit.get("human_confirmation_evidence"),
        )
        return self.repo.transition_mission_envelope(
            current.id,
            expected_from_status=MissionEnvelopeStatus.VALIDATED,
            new_status=MissionEnvelopeStatus.AUTHORIZED,
            transition=transition,
            expected_envelope_hash=current.envelope_hash,
            authorized_by=authorized_by,
            authorized_at=now,
            authorization_ref=authorization_ref,
            updated_at=now,
        )

    def transition_status(
        self,
        envelope_id: str,
        to_status: MissionEnvelopeStatus,
        *,
        actor: str,
        reason: str,
        decision_ref: str | None = None,
    ) -> MissionEnvelope:
        """Executa transição governada segundo a matriz explícita ``ALLOWED_TRANSITIONS``."""
        if to_status in {MissionEnvelopeStatus.VALIDATED, MissionEnvelopeStatus.AUTHORIZED}:
            raise EnvelopeStateError(
                f"Use validate_envelope()/authorize_envelope() para transitar para {to_status.value}."
            )
        if not actor.strip() or not reason.strip():
            raise EnvelopeValidationError("actor e reason são obrigatórios para transição.")

        current = self._require_envelope(envelope_id)
        self._assert_transition_allowed(current.status, to_status)
        if current.status != MissionEnvelopeStatus.DRAFT and not current.verify_integrity():
            raise EnvelopeIntegrityError(
                f"Falha de integridade antes de transitar {current.id} para {to_status.value}."
            )

        transition = MissionEnvelopeTransition(
            envelope_id=current.id,
            from_status=current.status,
            to_status=to_status,
            actor=actor,
            decision_ref=decision_ref,
            reason=reason,
        )
        return self.repo.transition_mission_envelope(
            current.id,
            expected_from_status=current.status,
            new_status=to_status,
            transition=transition,
            expected_envelope_hash=(
                current.envelope_hash if current.status != MissionEnvelopeStatus.DRAFT else None
            ),
        )

    def replan_envelope(
        self,
        envelope_id: str,
        *,
        actor: str,
        replan_rationale: str,
        prior_verification_ref: str | None = None,
        objective: str | None = None,
        base_ref: str | None = None,
        allowed_read_paths: Sequence[str] | None = None,
        allowed_write_paths: Sequence[str] | None = None,
        forbidden_paths: Sequence[str] | None = None,
        allowed_commands: Sequence[CommandSpec] | None = None,
        acceptance_criteria: Sequence[str] | None = None,
        required_checks: Sequence[str] | None = None,
        expected_evidence: Sequence[str] | None = None,
        stop_conditions: Sequence[str] | None = None,
        resource_budget: dict[str, Any] | None = None,
        retry_budget: int | None = None,
        retry_context_sha256: str | None = None,
    ) -> MissionEnvelope:
        """Emite nova versão em ``DRAFT`` e marca a anterior como ``SUPERSEDED`` atomicamente."""
        if not actor.strip():
            raise EnvelopeValidationError("actor não pode ser vazio.")
        if not replan_rationale.strip():
            raise EnvelopeValidationError("replan_rationale é obrigatório no replanejamento.")

        current = self._require_envelope(envelope_id)
        if current.status not in REPLAN_SOURCE_STATUSES:
            raise EnvelopeStateError(
                f"Replanejamento permitido apenas a partir de {sorted(s.value for s in REPLAN_SOURCE_STATUSES)}; "
                f"status atual é {current.status.value}."
            )
        if not current.verify_integrity():
            raise EnvelopeIntegrityError(
                f"Falha de integridade no envelope {current.id} antes do replanejamento."
            )

        now = utc_now_iso()
        new_env = MissionEnvelope(
            mission_id=current.mission_id,
            envelope_version=current.envelope_version + 1,
            supersedes_envelope_id=current.id,
            goal_id=current.goal_id,
            project_id=current.project_id,
            base_ref=base_ref if base_ref is not None else current.base_ref,
            objective=objective if objective is not None else current.objective,
            package_id=current.package_id,
            context_hash=current.context_hash,
            decision_ids=list(current.decision_ids),
            check_rule_refs=list(current.check_rule_refs),
            assumptions=list(current.assumptions),
            planning_verdict=current.planning_verdict,
            knowledge_refs=list(current.knowledge_refs),
            allowed_read_paths=(
                _normalize_path_list(allowed_read_paths)
                if allowed_read_paths is not None
                else list(current.allowed_read_paths)
            ),
            allowed_write_paths=(
                _normalize_path_list(allowed_write_paths, forbid_git_write=True)
                if allowed_write_paths is not None
                else list(current.allowed_write_paths)
            ),
            forbidden_paths=(
                _normalize_path_list(forbidden_paths)
                if forbidden_paths is not None
                else list(current.forbidden_paths)
            ),
            allowed_commands=(
                [
                    cmd.model_copy(update={"cwd_rel": normalize_workspace_relpath(cmd.cwd_rel)})
                    for cmd in allowed_commands
                ]
                if allowed_commands is not None
                else list(current.allowed_commands)
            ),
            resource_budget=(
                dict(resource_budget)
                if resource_budget is not None
                else dict(current.resource_budget)
            ),
            retry_budget=retry_budget if retry_budget is not None else current.retry_budget,
            acceptance_criteria=(
                list(acceptance_criteria)
                if acceptance_criteria is not None
                else list(current.acceptance_criteria)
            ),
            required_checks=(
                list(required_checks)
                if required_checks is not None
                else list(current.required_checks)
            ),
            expected_evidence=(
                list(expected_evidence)
                if expected_evidence is not None
                else list(current.expected_evidence)
            ),
            stop_conditions=(
                list(stop_conditions)
                if stop_conditions is not None
                else list(current.stop_conditions)
            ),
            execution_policy_id=current.execution_policy_id,
            replan_rationale=replan_rationale,
            prior_verification_ref=prior_verification_ref,
            retry_context_sha256=retry_context_sha256,
            status=MissionEnvelopeStatus.DRAFT,
            authorized_by=None,
            authorized_at=None,
            authorization_ref=None,
            created_at=now,
            updated_at=now,
        )
        new_env = new_env.model_copy(update={"envelope_hash": new_env.compute_envelope_hash()})

        supersession_transition = MissionEnvelopeTransition(
            envelope_id=current.id,
            from_status=current.status,
            to_status=MissionEnvelopeStatus.SUPERSEDED,
            actor=actor,
            decision_ref=prior_verification_ref,
            reason=f"Substituído por v{new_env.envelope_version} ({new_env.id}): {replan_rationale}",
            recorded_at=now,
        )
        new_initial_transition = MissionEnvelopeTransition(
            envelope_id=new_env.id,
            from_status=None,
            to_status=MissionEnvelopeStatus.DRAFT,
            actor=actor,
            decision_ref=prior_verification_ref,
            reason=f"Replanejamento a partir de v{current.envelope_version} ({current.id}): {replan_rationale}",
            recorded_at=now,
        )
        return self.repo.replan_mission_envelope(
            old_envelope_id=current.id,
            expected_from_status=current.status,
            supersession_transition=supersession_transition,
            new_envelope=new_env,
            new_initial_transition=new_initial_transition,
            updated_at=now,
        )

    def create_followup_envelope(
        self,
        envelope_id: str,
        *,
        actor: str,
        replan_rationale: str,
        prior_verification_ref: str,
        retry_context_sha256: str | None = None,
        objective: str | None = None,
        base_ref: str | None = None,
        allowed_read_paths: Sequence[str] | None = None,
        allowed_write_paths: Sequence[str] | None = None,
        forbidden_paths: Sequence[str] | None = None,
        allowed_commands: Sequence[CommandSpec] | None = None,
        acceptance_criteria: Sequence[str] | None = None,
        required_checks: Sequence[str] | None = None,
        expected_evidence: Sequence[str] | None = None,
        stop_conditions: Sequence[str] | None = None,
        resource_budget: dict[str, Any] | None = None,
        retry_budget: int = 0,
    ) -> MissionEnvelope:
        """Emite novo envelope em ``DRAFT`` pós-execução (``COMPLETED``/``INTERRUPTED``) sem mutar a origem."""
        if not isinstance(actor, str) or not actor.strip():
            raise EnvelopeValidationError("actor não pode ser vazio.")
        if not isinstance(replan_rationale, str) or not replan_rationale.strip():
            raise EnvelopeValidationError("replan_rationale é obrigatório no follow-up.")
        if not isinstance(prior_verification_ref, str) or not prior_verification_ref.strip():
            raise EnvelopeValidationError("prior_verification_ref é obrigatório no follow-up.")
        if type(retry_budget) is not int or retry_budget != 0:
            raise EnvelopeValidationError("retry_budget deve ser exatamente 0 (int, não bool).")

        current = self._require_envelope(envelope_id)
        if current.status not in POST_EXECUTION_FOLLOWUP_STATUSES:
            raise EnvelopeStateError(
                f"Follow-up permitido apenas a partir de {sorted(s.value for s in POST_EXECUTION_FOLLOWUP_STATUSES)}; "
                f"status atual é {current.status.value}."
            )
        if not current.verify_integrity():
            raise EnvelopeIntegrityError(
                f"Falha de integridade no envelope {current.id} antes do follow-up."
            )

        now = utc_now_iso()
        clean_rationale = replan_rationale.strip()
        clean_prior_ref = prior_verification_ref.strip()
        new_env = MissionEnvelope(
            mission_id=current.mission_id,
            envelope_version=current.envelope_version + 1,
            supersedes_envelope_id=current.id,
            goal_id=current.goal_id,
            project_id=current.project_id,
            base_ref=base_ref if base_ref is not None else current.base_ref,
            objective=objective if objective is not None else current.objective,
            package_id=current.package_id,
            context_hash=current.context_hash,
            decision_ids=list(current.decision_ids),
            check_rule_refs=list(current.check_rule_refs),
            assumptions=list(current.assumptions),
            planning_verdict=current.planning_verdict,
            knowledge_refs=list(current.knowledge_refs),
            allowed_read_paths=(
                _normalize_path_list(allowed_read_paths)
                if allowed_read_paths is not None
                else list(current.allowed_read_paths)
            ),
            allowed_write_paths=(
                _normalize_path_list(allowed_write_paths, forbid_git_write=True)
                if allowed_write_paths is not None
                else list(current.allowed_write_paths)
            ),
            forbidden_paths=(
                _normalize_path_list(forbidden_paths)
                if forbidden_paths is not None
                else list(current.forbidden_paths)
            ),
            allowed_commands=(
                [
                    cmd.model_copy(update={"cwd_rel": normalize_workspace_relpath(cmd.cwd_rel)})
                    for cmd in allowed_commands
                ]
                if allowed_commands is not None
                else list(current.allowed_commands)
            ),
            resource_budget=(
                dict(resource_budget)
                if resource_budget is not None
                else dict(current.resource_budget)
            ),
            retry_budget=0,
            acceptance_criteria=(
                list(acceptance_criteria)
                if acceptance_criteria is not None
                else list(current.acceptance_criteria)
            ),
            required_checks=(
                list(required_checks)
                if required_checks is not None
                else list(current.required_checks)
            ),
            expected_evidence=(
                list(expected_evidence)
                if expected_evidence is not None
                else list(current.expected_evidence)
            ),
            stop_conditions=(
                list(stop_conditions)
                if stop_conditions is not None
                else list(current.stop_conditions)
            ),
            execution_policy_id=current.execution_policy_id,
            replan_rationale=clean_rationale,
            prior_verification_ref=clean_prior_ref,
            retry_context_sha256=retry_context_sha256,
            status=MissionEnvelopeStatus.DRAFT,
            authorized_by=None,
            authorized_at=None,
            authorization_ref=None,
            created_at=now,
            updated_at=now,
        )
        new_env = new_env.model_copy(update={"envelope_hash": new_env.compute_envelope_hash()})
        new_initial_transition = MissionEnvelopeTransition(
            envelope_id=new_env.id,
            from_status=None,
            to_status=MissionEnvelopeStatus.DRAFT,
            actor=actor.strip(),
            decision_ref=clean_prior_ref,
            reason=f"Follow-up a partir de v{current.envelope_version} ({current.id}): {clean_rationale}",
            recorded_at=now,
        )
        return self.repo.create_followup_mission_envelope(
            source_envelope_id=current.id,
            expected_source_status=current.status,
            new_envelope=new_env,
            new_initial_transition=new_initial_transition,
        )

    def get_envelope_verified(self, envelope_id: str) -> MissionEnvelope:
        """Recupera um envelope e verifica ``envelope_hash`` contra seu conteúdo."""
        envelope = self._require_envelope(envelope_id)
        if not envelope.verify_integrity():
            raise EnvelopeIntegrityError(
                f"Integridade comprometida para MissionEnvelope {envelope.id}."
            )
        return envelope

    def _require_envelope(self, envelope_id: str) -> MissionEnvelope:
        envelope = self.repo.get_mission_envelope(envelope_id)
        if envelope is None:
            raise EnvelopeNotFoundError(f"MissionEnvelope {envelope_id} não encontrado.")
        return envelope

    @staticmethod
    def _assert_transition_allowed(
        from_status: MissionEnvelopeStatus,
        to_status: MissionEnvelopeStatus,
    ) -> None:
        allowed = ALLOWED_TRANSITIONS.get(from_status, frozenset())
        if to_status not in allowed:
            raise EnvelopeStateError(
                f"Transição inválida de {from_status.value} para {to_status.value}."
            )
