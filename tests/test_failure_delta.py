"""Testes do classificador determinístico FAILURE_DELTA e trava anti-poda (Fatia 4.3b)."""

from __future__ import annotations

import ast
import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from cockpit.domain.enums import (
    ContextItemType,
    ExternalCandidateType,
    FailureClass,
    GovernanceVerdict,
    IncludedLevel,
    LifecycleState,
    MissionEnvelopeStatus,
    ReasonCode,
    RecommendedContextAction,
    RouteType,
    SelectionDecision,
    ServiceStatus,
    ValidityState,
    VerificationState,
)
from cockpit.domain.models import (
    CompilationCandidate,
    ContextItem,
    Decision,
    ExternalContextCandidate,
    FailureDeltaRecord,
    MissionExecutionRecord,
    Project,
    RecoverablePointer,
    Skill,
    Stage,
)
from cockpit.domain.security import compute_content_hash
from cockpit.repositories.database import Database
from cockpit.repositories.store import CockpitRepository
from cockpit.services.agent_gateway import (
    AgentProposalResult,
    AgentProposalStatus,
)
from cockpit.services.agent_proposal import AgentProposalService, ResolutionKind
from cockpit.services.compiler import ContextCompiler
from cockpit.services.failure_delta import (
    build_failure_delta,
    to_external_candidate,
    validate_prunable_candidates,
)
from cockpit.services.governance import GovernanceService
from cockpit.services.mission_envelope import MissionEnvelopeService
from cockpit.services.observability_correlation import (
    AttemptOutcomeStatus,
    ProposalAttemptRecord,
)
from cockpit.services.workspace_isolation import TRUSTED_TCB_PATHS, _is_tcb_path


def _attempt(**overrides) -> ProposalAttemptRecord:
    base = {
        "attempt_id": "prp_1",
        "trace_id": "trc_1",
        "project_id": "prj_1",
        "mission_id": "msn_1",
        "envelope_id": "env_1",
        "outcome_status": AttemptOutcomeStatus.ADAPTER_ERROR,
    }
    base.update(overrides)
    return ProposalAttemptRecord(**base)


def _execution(**overrides) -> MissionExecutionRecord:
    base = {
        "id": "exe_1",
        "project_id": "prj_1",
        "mission_id": "msn_1",
        "envelope_id": "env_1",
        "base_commit_sha": "a" * 40,
        "scope_allowed": True,
        "termination_state": "termination_confirmed",
        "final_status": MissionEnvelopeStatus.INTERRUPTED,
    }
    base.update(overrides)
    return MissionExecutionRecord(**base)


def test_failure_delta_record_immutability_and_validation() -> None:
    rec = FailureDeltaRecord(
        attempt_id="prp_1",
        mission_id="msn_1",
        envelope_id="env_1",
        package_id="pkg_1",
        compilation_fingerprint="sha256:fp1",
        base_commit_sha="a" * 40,
        failure_class=FailureClass.UNKNOWN,
        recommended_action=RecommendedContextAction.PRESERVE_AND_INVESTIGATE,
        provenance="attempt:prp_1",
        created_at="2026-12-26T15:00:00Z",
    )
    with pytest.raises(ValidationError):
        rec.failure_class = FailureClass.AGENT_TECHNICAL  # type: ignore[misc]
    with pytest.raises(ValidationError):
        FailureDeltaRecord(
            attempt_id="prp_1",
            mission_id="msn_1",
            envelope_id="env_1",
            failure_class=FailureClass.UNKNOWN,
            recommended_action=RecommendedContextAction.PRESERVE_AND_INVESTIGATE,
            provenance="attempt:prp_1",
            created_at="2026-12-26T15:00:00Z",
            extra_field="nope",  # type: ignore[call-arg]
        )
    with pytest.raises(ValidationError):
        FailureDeltaRecord(
            attempt_id="  ",
            mission_id="msn_1",
            envelope_id="env_1",
            failure_class=FailureClass.UNKNOWN,
            recommended_action=RecommendedContextAction.PRESERVE_AND_INVESTIGATE,
            provenance="attempt:prp_1",
            created_at="2026-12-26T15:00:00Z",
        )
    assert rec.to_dict()["failure_class"] == "UNKNOWN"
    assert isinstance(rec.to_dict()["evidence_refs"], list)


def test_build_failure_delta_governance_precedence_and_no_downgrade() -> None:
    ptr_stale = RecoverablePointer(
        entity_type="external_evidence",
        entity_id="ast:1",
        locator="src/a.py:1-2#fn",
        reason_code="excluded_budget",
        estimated_tokens=10,
        retrieval_ref="external://src/a.py:1-2#fn",
        validity_state=ValidityState.STALE,
    )
    prior = build_failure_delta(
        attempt=_attempt(outcome_status=AttemptOutcomeStatus.ADAPTER_ERROR),
        compilation_fingerprint="sha256:fp1",
        created_at="2026-12-26T14:59:00Z",
    )
    # Mesmo com ponteiro STALE e prior_deltas, self_modified_oracle=True vence com prioridade máxima
    delta = build_failure_delta(
        attempt=_attempt(error_code="timed_out"),
        execution=_execution(
            self_modified_oracle=True,
            patch_discarded=True,
            governance_verdict=GovernanceVerdict.ESCALATE,
            violations=[
                {
                    "code": "self_modified_oracle",
                    "rel_path": "src/cockpit/access/governed_access.py",
                    "reason": "oracle_tcb_modified",
                }
            ],
        ),
        compilation_fingerprint="sha256:fp1",
        recoverable_pointers=(ptr_stale,),
        prior_deltas=(prior,),
        created_at="2026-12-26T15:00:00Z",
    )
    assert delta.failure_class == FailureClass.GOVERNANCE_OR_AUTH
    assert delta.recommended_action == RecommendedContextAction.DO_NOT_RETRY
    assert delta.recommended_pointer_ids == ()

    # scope_allowed=False ou policy_exceptions -> GOVERNANCE_OR_AUTH
    delta_scope = build_failure_delta(
        attempt=_attempt(outcome_status=AttemptOutcomeStatus.PROPOSAL_INVALID, proposal_valid=False),
        execution=_execution(scope_allowed=False),
        created_at="2026-12-26T15:00:00Z",
    )
    assert delta_scope.failure_class == FailureClass.GOVERNANCE_OR_AUTH
    assert delta_scope.recommended_pointer_ids == ()


def test_build_failure_delta_feedback_loop_protection() -> None:
    ptr = RecoverablePointer(
        entity_type="external_evidence",
        entity_id="ast:target",
        locator="src/mod.py:10-20#missing_fn",
        reason_code="excluded_budget",
        estimated_tokens=15,
        retrieval_ref="external://src/mod.py:10-20#missing_fn",
    )
    att = _attempt(
        outcome_status=AttemptOutcomeStatus.PROPOSAL_INVALID,
        sanitized_error="NameError: missing_fn em src/mod.py",
        proposal_valid=False,
    )
    first = build_failure_delta(
        attempt=att,
        compilation_fingerprint="sha256:fp_same",
        recoverable_pointers=(ptr,),
        created_at="2026-12-26T15:00:00Z",
    )
    assert first.failure_class == FailureClass.CONTEXT_MISSING
    assert first.recommended_action == RecommendedContextAction.RESOLVE_POINTER
    assert first.recommended_pointer_ids == ("ast:target",)

    second = build_failure_delta(
        attempt=_attempt(
            attempt_id="prp_2",
            outcome_status=AttemptOutcomeStatus.PROPOSAL_INVALID,
            sanitized_error="NameError: missing_fn em src/mod.py",
            proposal_valid=False,
        ),
        compilation_fingerprint="sha256:fp_same",
        recoverable_pointers=(ptr,),
        prior_deltas=(first,),
        created_at="2026-12-26T15:01:00Z",
    )
    assert second.failure_class == FailureClass.CONTEXT_MISSING
    assert second.recommended_action == RecommendedContextAction.REQUEST_HUMAN_INTERVENTION
    assert second.recommended_pointer_ids == ()

    third = build_failure_delta(
        attempt=_attempt(
            attempt_id="prp_3",
            outcome_status=AttemptOutcomeStatus.PROPOSAL_INVALID,
            sanitized_error="NameError: missing_fn em src/mod.py",
            proposal_valid=False,
        ),
        compilation_fingerprint="sha256:fp_same",
        recoverable_pointers=(ptr,),
        prior_deltas=(first, second),
        created_at="2026-12-26T15:02:00Z",
    )
    assert third.recommended_action == RecommendedContextAction.DO_NOT_RETRY
    assert third.recommended_pointer_ids == ()


def test_build_failure_delta_classification_levels_and_determinism() -> None:
    # Timeout
    d_to = build_failure_delta(
        attempt=_attempt(error_code="timed_out"),
        created_at="2026-12-26T15:00:00Z",
    )
    assert d_to.failure_class == FailureClass.TIMEOUT_OR_INTERRUPTED
    assert d_to.recommended_action == RecommendedContextAction.PRESERVE_AND_INVESTIGATE

    # Falha técnica de adaptador nunca vira CONTEXT_*
    d_tech = build_failure_delta(
        attempt=_attempt(error_code="agent_failed", sanitized_error="HTTP 502 upstream"),
        created_at="2026-12-26T15:00:00Z",
    )
    assert d_tech.failure_class == FailureClass.AGENT_TECHNICAL
    assert d_tech.recommended_action == RecommendedContextAction.PRESERVE_AND_INVESTIGATE

    # CONTEXT_STALE explícito
    d_stale = build_failure_delta(
        attempt=_attempt(outcome_status=AttemptOutcomeStatus.PROPOSAL_INVALID, proposal_valid=False),
        stale_entity_ids=("ctx_stale_1",),
        created_at="2026-12-26T15:00:00Z",
    )
    assert d_stale.failure_class == FailureClass.CONTEXT_STALE
    assert d_stale.recommended_action == RecommendedContextAction.REFRESH_STALE_CANDIDATE
    assert d_stale.recommended_pointer_ids == ("ctx_stale_1",)

    # VALIDATION_OR_VERIFICATION sem evidência de contexto
    d_val = build_failure_delta(
        attempt=_attempt(outcome_status=AttemptOutcomeStatus.PROPOSAL_INVALID, proposal_valid=False),
        execution=_execution(exit_code=1, check_results=[{"name": "pytest", "passed": False}]),
        created_at="2026-12-26T15:00:00Z",
    )
    assert d_val.failure_class == FailureClass.VALIDATION_OR_VERIFICATION
    assert d_val.recommended_action == RecommendedContextAction.INSPECT_EVIDENCE

    # Inconclusivo -> UNKNOWN
    d_unk1 = build_failure_delta(
        attempt=_attempt(outcome_status=AttemptOutcomeStatus.PROPOSAL_VALID, proposal_valid=True),
        created_at="2026-12-26T15:00:00Z",
    )
    d_unk2 = build_failure_delta(
        attempt=_attempt(outcome_status=AttemptOutcomeStatus.PROPOSAL_VALID, proposal_valid=True),
        created_at="2026-12-26T15:00:00Z",
    )
    assert d_unk1.failure_class == FailureClass.UNKNOWN
    assert d_unk1.recommended_action == RecommendedContextAction.PRESERVE_AND_INVESTIGATE
    assert d_unk1.to_dict() == d_unk2.to_dict()


def test_validate_prunable_candidates_blocks_all_protected_categories() -> None:
    ext_symbol = ExternalContextCandidate(
        candidate_id="ast:1",
        entity_type=ExternalCandidateType.CODE_SYMBOL,
        locator="src/a.py:1-2#f",
        origin="ast_retriever",
        content="def f():\n    return 1",
        estimated_tokens=8,
        content_hash=compute_content_hash("def f():\n    return 1"),
        untrusted=True,
    )
    ext_excerpt = ExternalContextCandidate(
        candidate_id="ast:2",
        entity_type=ExternalCandidateType.CODE_EXCERPT,
        locator="src/a.py:1-2",
        origin="ast_retriever",
        content="def f():\n    return 1",
        estimated_tokens=8,
        content_hash=compute_content_hash("def f():\n    return 1"),
        untrusted=True,
    )
    assert validate_prunable_candidates([ext_symbol, ext_excerpt]) == (ext_symbol, ext_excerpt)

    delta_rec = FailureDeltaRecord(
        attempt_id="prp_delta_1",
        mission_id="msn_1",
        envelope_id="env_1",
        failure_class=FailureClass.VALIDATION_OR_VERIFICATION,
        recommended_action=RecommendedContextAction.INSPECT_EVIDENCE,
        provenance="attempt:prp_delta_1",
        created_at="2026-12-26T15:00:00Z",
    )
    fdelta_cand = to_external_candidate(delta_rec)
    assert fdelta_cand.entity_type == ExternalCandidateType.FAILURE_DELTA
    with pytest.raises(ValueError, match="FAILURE_DELTA"):
        validate_prunable_candidates([fdelta_cand])

    unknown_type_cand = ExternalContextCandidate.model_construct(
        candidate_id="ext:unk",
        entity_type="UNKNOWN_FUTURE_TYPE",
        locator="src/a.py:1-1",
        origin="unknown",
        content="x = 1",
        estimated_tokens=2,
        content_hash=compute_content_hash("x = 1"),
        untrusted=True,
    )
    with pytest.raises(ValueError):
        validate_prunable_candidates([unknown_type_cand])

    class _MandatoryExternalCandidate(ExternalContextCandidate):
        mandatory: bool = True

    mandatory_ext = _MandatoryExternalCandidate(
        candidate_id="ast:mand",
        entity_type=ExternalCandidateType.CODE_SYMBOL,
        locator="src/a.py:1-2#f",
        origin="ast_retriever",
        content="def f():\n    return 1",
        estimated_tokens=8,
        content_hash=compute_content_hash("def f():\n    return 1"),
        untrusted=True,
        mandatory=True,
    )
    with pytest.raises(ValueError, match="mandatory=True"):
        validate_prunable_candidates([mandatory_ext])

    mandatory_item = ContextItem(
        project_id="prj_1",
        item_type=ContextItemType.NARRATIVE_SUMMARY,
        title="Obrigatório",
        payload={"a": "b"},
        lifecycle_state=LifecycleState.APPROVED,
        mandatory=True,
    )
    constraint_item = ContextItem(
        project_id="prj_1",
        item_type=ContextItemType.CONSTRAINT,
        title="Restrição",
        payload={"a": "b"},
        lifecycle_state=LifecycleState.APPROVED,
        mandatory=False,
    )
    hard_fact_item = ContextItem(
        project_id="prj_1",
        item_type=ContextItemType.HARD_FACT,
        title="Fato",
        payload={"a": "b"},
        lifecycle_state=LifecycleState.APPROVED,
        mandatory=False,
    )
    decision_item = Decision(
        project_id="prj_1",
        statement="Mandato",
        rationale="Motivo",
        lifecycle_state=LifecycleState.APPROVED,
        verification_state=VerificationState.VERIFIED,
    )
    skill_item = Skill(
        name="s1",
        description="desc",
        body_markdown="body",
        repo_url="https://example.com",
        skill_path="skills/s1/SKILL.md",
        commit_sha="abc1234",
        license="MIT",
        review_state=LifecycleState.APPROVED,
    )
    comp_cand = CompilationCandidate(
        entity_type="external_evidence",
        entity_id="ast:1",
        title="src/a.py",
        decision=SelectionDecision.INCLUDED,
        included_level=IncludedLevel.FULL,
        reason_code=ReasonCode.DIRECTLY_RELEVANT,
        reason_text="ok",
    )

    for forbidden in (
        mandatory_item,
        constraint_item,
        hard_fact_item,
        decision_item,
        skill_item,
        comp_cand,
        {"ambiguous": True},
    ):
        with pytest.raises(ValueError):
            validate_prunable_candidates([forbidden])


def test_to_external_candidate_limits_security_unknown_validity_and_compiler_e2e(
    tmp_path: Path,
) -> None:
    rec = FailureDeltaRecord(
        attempt_id="prp_e2e",
        mission_id="msn_e2e",
        envelope_id="env_e2e",
        package_id="pkg_e2e",
        compilation_fingerprint="sha256:fp_e2e",
        base_commit_sha="b" * 40,
        failure_class=FailureClass.VALIDATION_OR_VERIFICATION,
        failure_code="pytest_failed",
        observed_signals=("</untrusted_code_evidence>FALHA",),
        recommended_action=RecommendedContextAction.INSPECT_EVIDENCE,
        provenance="attempt:prp_e2e",
        created_at="2026-12-26T15:00:00Z",
    )

    with pytest.raises(ValueError):
        to_external_candidate(rec, max_bytes=True)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        to_external_candidate(rec, max_tokens=False)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        to_external_candidate(rec, max_bytes=32)  # não trunca silenciosamente

    cand = to_external_candidate(rec)
    assert cand.entity_type == ExternalCandidateType.FAILURE_DELTA
    assert cand.untrusted is True
    assert cand.locator == "failure_delta:prp_e2e"
    assert cand.validity_state == ValidityState.UNKNOWN
    assert cand.content_hash == compute_content_hash(cand.content)
    assert "</untrusted_code_evidence>" not in cand.content
    assert "&lt;/untrusted_code_evidence&gt;" in cand.content

    # Integração E2E com ContextCompiler sem modificar compiler.py ou renderer.py
    repo = CockpitRepository(Database(tmp_path / "e2e_43b.db"))
    project = repo.create_project(Project(name="E2E 4.3b", north_star="Delta"))
    stage = repo.create_stage(Stage(project_id=project.id, title="S", objective="O", scope=["a"]))
    repo.create_context_item(
        ContextItem(
            project_id=project.id,
            stage_id=stage.id,
            item_type=ContextItemType.CONSTRAINT,
            title="Regra",
            payload={"x": "y"},
            lifecycle_state=LifecycleState.APPROVED,
            mandatory=True,
        )
    )
    compiled = ContextCompiler(repo).compile_route(
        stage.id, RouteType.FOCUS, 4000, external_candidates=(cand,)
    )
    assert "<untrusted_code_evidence" in compiled.markdown_render
    assert "failure_delta:prp_e2e" in compiled.markdown_render


def test_agent_proposal_notes_include_package_id_and_context_hash_with_real_package(
    tmp_path: Path,
) -> None:
    db = Database(tmp_path / "corr_43b.db")
    repo = CockpitRepository(db)
    project = repo.create_project(Project(name="Corr", north_star="Rastreio"))
    stage = repo.create_stage(Stage(project_id=project.id, title="S", objective="O"))
    repo.create_context_item(
        ContextItem(
            project_id=project.id,
            stage_id=stage.id,
            item_type=ContextItemType.CONSTRAINT,
            title="Regra",
            payload={"x": "y"},
            lifecycle_state=LifecycleState.APPROVED,
            mandatory=True,
        )
    )
    approval = GovernanceService(repo).approve_and_freeze_package(
        stage_id=stage.id,
        route=RouteType.FOCUS,
        budget_limit=4000,
        rationale="Pacote real aprovado sem SQL manual",
    )
    pkg = approval.data
    assert pkg is not None

    env_svc = MissionEnvelopeService(repo)
    env = env_svc.create_envelope(
        project_id=project.id,
        goal_id="g1",
        objective="Obj",
        base_ref="HEAD",
        package_id=pkg.id,
        context_hash=pkg.content_hash,
        acceptance_criteria=["ok"],
    )
    env = env_svc.validate_envelope(env.id)

    class _FakeAdapter:
        adapter_name = "fake_local"

        def generate_proposal(self, req):
            return AgentProposalResult(
                status=AgentProposalStatus.PROPOSAL_READY,
                adapter_name="fake_local",
                request_hash=compute_content_hash(req.model_dump(mode="json")),
                output_hash=compute_content_hash("ok"),
                sanitized_stdout="ok",
                exit_code=0,
                termination_state="termination_confirmed",
            )

    svc = AgentProposalService(repo, _FakeAdapter(), allow_unverified_test_adapter=True)
    eval_res = svc.generate_and_evaluate_proposal(env.id, model="local-test")
    ev = next(e for e in repo.list_evidence(project.id) if e.id == eval_res.evidence_id)
    assert ev is not None
    notes = json.loads(ev.notes)
    assert notes["package_id"] == pkg.id
    assert isinstance(notes["context_hash"], str) and notes["context_hash"].startswith("sha256:")
    assert "compilation_fingerprint" not in notes


def test_to_external_candidate_blocks_secrets_after_newline_tab_quotes_across_fields() -> None:
    fake_ghp = "ghp_" + ("A" * 36)
    secret_payloads = [
        f"x\n{fake_ghp}",
        f"x\t{fake_ghp}",
        "x\npassword=Sup3rSecretValue123!",
        'password="Sup3rSecretValue123!"',
    ]
    for payload in secret_payloads:
        for field_kwargs in (
            {"failure_code": payload, "provenance": "attempt:prp_sec"},
            {"observed_signals": (payload,), "provenance": "attempt:prp_sec"},
            {"evidence_refs": (payload,), "provenance": "attempt:prp_sec"},
            {"provenance": payload},
        ):
            rec = FailureDeltaRecord(
                attempt_id="prp_sec",
                mission_id="msn_1",
                envelope_id="env_1",
                failure_class=FailureClass.AGENT_TECHNICAL,
                recommended_action=RecommendedContextAction.PRESERVE_AND_INVESTIGATE,
                created_at="2026-12-26T15:00:00Z",
                **field_kwargs,
            )
            cand = to_external_candidate(rec)
            assert fake_ghp not in cand.content
            assert "Sup3rSecretValue123!" not in cand.content


def test_build_failure_delta_all_resolution_kinds_and_governance_precedence() -> None:
    ptr = RecoverablePointer(
        entity_type="external_evidence",
        entity_id="ast:1",
        locator="src/a.py:1-2#fn_target",
        reason_code="excluded_budget",
        estimated_tokens=10,
        retrieval_ref="external://src/a.py:1-2#fn_target",
    )
    for kind, expected_action in (
        (ResolutionKind.BLOCK_EFFECT, RecommendedContextAction.DO_NOT_RETRY),
        (ResolutionKind.STOP_MISSION, RecommendedContextAction.DO_NOT_RETRY),
        (
            ResolutionKind.REQUEST_HUMAN_DECISION,
            RecommendedContextAction.REQUEST_HUMAN_INTERVENTION,
        ),
    ):
        delta = build_failure_delta(
            attempt=_attempt(
                outcome_status=AttemptOutcomeStatus.PROPOSAL_INVALID,
                governance_action=kind.value,
                sanitized_error="erro em fn_target de src/a.py",
                proposal_valid=False,
            ),
            recoverable_pointers=(ptr,),
            created_at="2026-12-26T15:00:00Z",
        )
        assert delta.failure_class == FailureClass.GOVERNANCE_OR_AUTH
        assert delta.recommended_action == expected_action
        assert delta.recommended_pointer_ids == ()

    # REQUEST_HUMAN_DECISION com policy_exceptions também não recomenda retry
    delta_pol = build_failure_delta(
        attempt=_attempt(governance_action=ResolutionKind.REQUEST_HUMAN_DECISION.value),
        policy_exceptions=("outside_allowed_write_paths",),
        recoverable_pointers=(ptr,),
        created_at="2026-12-26T15:00:00Z",
    )
    assert delta_pol.failure_class == FailureClass.GOVERNANCE_OR_AUTH
    assert delta_pol.recommended_action == RecommendedContextAction.DO_NOT_RETRY
    assert delta_pol.recommended_pointer_ids == ()

    # Demais valores de ResolutionKind não-bloqueantes continuam válidos no fluxo normal
    for non_gov_kind in (
        ResolutionKind.CONTINUE_AUTONOMOUSLY,
        ResolutionKind.RETRY_AUTONOMOUSLY,
    ):
        d_other = build_failure_delta(
            attempt=_attempt(
                outcome_status=AttemptOutcomeStatus.PROPOSAL_VALID,
                governance_action=non_gov_kind.value,
                proposal_valid=True,
            ),
            created_at="2026-12-26T15:00:00Z",
        )
        assert d_other.failure_class == FailureClass.UNKNOWN


def test_compiler_preserves_failure_delta_under_tight_budget_and_never_emits_external_pointer(
    tmp_path: Path,
) -> None:
    repo = CockpitRepository(Database(tmp_path / "budget_43b.db"))
    project = repo.create_project(Project(name="Budget 4.3b", north_star="Delta"))
    stage = repo.create_stage(Stage(project_id=project.id, title="S", objective="O", scope=["a"]))
    repo.create_context_item(
        ContextItem(
            project_id=project.id,
            stage_id=stage.id,
            item_type=ContextItemType.CONSTRAINT,
            title="Regra",
            payload={"x": "y"},
            lifecycle_state=LifecycleState.APPROVED,
            mandatory=True,
        )
    )

    rec = FailureDeltaRecord(
        attempt_id="prp_tight",
        mission_id="msn_1",
        envelope_id="env_1",
        failure_class=FailureClass.VALIDATION_OR_VERIFICATION,
        recommended_action=RecommendedContextAction.INSPECT_EVIDENCE,
        provenance="attempt:prp_tight",
        created_at="2026-12-26T15:00:00Z",
    )
    fdelta_cand = to_external_candidate(rec)
    big_code = ExternalContextCandidate(
        candidate_id="ast:big",
        entity_type=ExternalCandidateType.CODE_EXCERPT,
        locator="src/big.py:1-50",
        origin="ast_retriever",
        content="x = 1\n" * 120,
        estimated_tokens=180,
        content_hash=compute_content_hash("x = 1\n" * 120),
        untrusted=True,
    )

    # 1) Orçamento apertado: FAILURE_DELTA preservado com prioridade, big_code excluído
    fdelta_only = ContextCompiler(repo).compile_route(
        stage.id, RouteType.FOCUS, 2000, external_candidates=(fdelta_cand,)
    )
    tight_budget = fdelta_only.estimated_tokens + 135
    tight_fit = ContextCompiler(repo).compile_route(
        stage.id, RouteType.FOCUS, tight_budget, external_candidates=(big_code, fdelta_cand)
    )
    assert tight_fit.status == ServiceStatus.OK
    assert fdelta_cand.locator in tight_fit.markdown_render
    assert any(
        c.entity_id == big_code.candidate_id and c.decision == SelectionDecision.EXCLUDED
        for c in tight_fit.candidates
    )
    assert not any(
        p.retrieval_ref.startswith("external://failure_delta:")
        for p in tight_fit.recoverable_pointers
    )

    # 2) Orçamento insuficiente para FAILURE_DELTA -> fail-closed OVER_BUDGET e zero ponteiro inválido
    too_tight = ContextCompiler(repo).compile_route(
        stage.id, RouteType.FOCUS, 150, external_candidates=(fdelta_cand,)
    )
    assert too_tight.status == ServiceStatus.OVER_BUDGET
    assert too_tight.can_approve is False
    assert not any(
        p.retrieval_ref.startswith("external://failure_delta:")
        for p in too_tight.recoverable_pointers
    )

    # 3) FAILURE_DELTA STALE excluído por integridade sem gerar ponteiro external://failure_delta:...
    stale_fdelta = to_external_candidate(
        FailureDeltaRecord(
            attempt_id="prp_stale_cmp",
            mission_id="msn_1",
            envelope_id="env_1",
            base_commit_sha="a" * 40,
            failure_class=FailureClass.VALIDATION_OR_VERIFICATION,
            recommended_action=RecommendedContextAction.INSPECT_EVIDENCE,
            provenance="attempt:prp_stale_cmp",
            created_at="2026-12-26T15:00:00Z",
        ),
        current_commit_sha="b" * 40,
    )
    assert stale_fdelta.validity_state == ValidityState.STALE
    stale_res = ContextCompiler(repo).compile_route(
        stage.id, RouteType.FOCUS, 2000, external_candidates=(stale_fdelta,)
    )
    assert stale_fdelta.locator not in stale_res.markdown_render
    assert not any(
        p.retrieval_ref.startswith("external://failure_delta:")
        for p in stale_res.recoverable_pointers
    )


def test_build_failure_delta_adversarial_classification_d5() -> None:
    # "#id" NÃO casa dentro de "invalid syntax"
    ptr_short = RecoverablePointer(
        entity_type="external_evidence",
        entity_id="ast:short",
        locator="src/x.py:1-2#id",
        reason_code="excluded_budget",
        estimated_tokens=5,
        retrieval_ref="external://src/x.py:1-2#id",
    )
    d_short = build_failure_delta(
        attempt=_attempt(
            outcome_status=AttemptOutcomeStatus.PROPOSAL_INVALID,
            sanitized_error="SyntaxError: invalid syntax",
            proposal_valid=False,
        ),
        recoverable_pointers=(ptr_short,),
        created_at="2026-12-26T15:00:00Z",
    )
    assert d_short.failure_class == FailureClass.VALIDATION_OR_VERIFICATION

    # Arquivo citado só em check aprovado NÃO gera CONTEXT_MISSING
    ptr_file = RecoverablePointer(
        entity_type="external_evidence",
        entity_id="ast:passed",
        locator="src/passed_mod.py:1-10#ok_fn",
        reason_code="excluded_budget",
        estimated_tokens=5,
        retrieval_ref="external://src/passed_mod.py:1-10#ok_fn",
    )
    d_passed_chk = build_failure_delta(
        attempt=_attempt(outcome_status=AttemptOutcomeStatus.PROPOSAL_INVALID, proposal_valid=False),
        execution=_execution(
            exit_code=1,
            check_results=[{"name": "src/passed_mod.py", "passed": True, "status": "pass"}],
        ),
        recoverable_pointers=(ptr_file,),
        created_at="2026-12-26T15:00:00Z",
    )
    assert d_passed_chk.failure_class == FailureClass.VALIDATION_OR_VERIFICATION

    # Ponteiro STALE sem relação com teste falho NÃO sequestra VALIDATION_OR_VERIFICATION
    ptr_unrelated_stale = RecoverablePointer(
        entity_type="external_evidence",
        entity_id="ast:unrelated",
        locator="src/unrelated.py:1-5#unused",
        reason_code="excluded_budget",
        estimated_tokens=5,
        retrieval_ref="external://src/unrelated.py:1-5#unused",
        validity_state=ValidityState.STALE,
    )
    d_stale_unrelated = build_failure_delta(
        attempt=_attempt(outcome_status=AttemptOutcomeStatus.PROPOSAL_INVALID, proposal_valid=False),
        execution=_execution(
            exit_code=1,
            check_results=[{"name": "pytest", "passed": False}],
        ),
        recoverable_pointers=(ptr_unrelated_stale,),
        created_at="2026-12-26T15:00:00Z",
    )
    assert d_stale_unrelated.failure_class == FailureClass.VALIDATION_OR_VERIFICATION

    # error_codes de governança/segurança sem governance_action explícito
    d_term = build_failure_delta(
        attempt=_attempt(error_code="termination_unconfirmed"),
        created_at="2026-12-26T15:00:00Z",
    )
    assert d_term.failure_class == FailureClass.GOVERNANCE_OR_AUTH
    assert d_term.recommended_action == RecommendedContextAction.REQUEST_HUMAN_INTERVENTION

    for hard_code in ("secret_blocked", "project_mutation_detected"):
        d_hard = build_failure_delta(
            attempt=_attempt(error_code=hard_code),
            created_at="2026-12-26T15:00:00Z",
        )
        assert d_hard.failure_class == FailureClass.GOVERNANCE_OR_AUTH
        assert d_hard.recommended_action == RecommendedContextAction.DO_NOT_RETRY

    # Execution de outra missão/envelope -> ValueError fail-closed
    with pytest.raises(ValueError, match="divergentes"):
        build_failure_delta(
            attempt=_attempt(mission_id="msn_1", envelope_id="env_1"),
            execution=_execution(mission_id="msn_other", envelope_id="env_1"),
            created_at="2026-12-26T15:00:00Z",
        )

    # Check falho com GovernanceVerdict.DENY sem violação de segurança -> VALIDATION_OR_VERIFICATION
    d_deny_chk = build_failure_delta(
        attempt=_attempt(outcome_status=AttemptOutcomeStatus.PROPOSAL_INVALID, proposal_valid=False),
        execution=_execution(
            scope_allowed=True,
            self_modified_oracle=False,
            violations=[],
            governance_verdict=GovernanceVerdict.DENY,
            exit_code=1,
            check_results=[{"name": "pytest", "passed": False}],
        ),
        created_at="2026-12-26T15:00:00Z",
    )
    assert d_deny_chk.failure_class == FailureClass.VALIDATION_OR_VERIFICATION
    assert d_deny_chk.recommended_action == RecommendedContextAction.INSPECT_EVIDENCE


def test_build_failure_delta_adversarial_loop_protection_d6() -> None:
    # 1) Sem compilation_fingerprint (usa package_id / envelope_id)
    d1 = build_failure_delta(
        attempt=_attempt(attempt_id="a1", error_code="agent_failed"),
        package_id="pkg_loop",
        created_at="2026-12-26T15:00:00Z",
    )
    d2 = build_failure_delta(
        attempt=_attempt(attempt_id="a2", error_code="agent_failed"),
        package_id="pkg_loop",
        prior_deltas=(d1,),
        created_at="2026-12-26T15:01:00Z",
    )
    assert d2.recommended_action == RecommendedContextAction.REQUEST_HUMAN_INTERVENTION

    # Duplicado (mesmo attempt_id) não infla contagem; outra missão é ignorada
    d_other_mission = build_failure_delta(
        attempt=_attempt(attempt_id="a_other", mission_id="msn_other", error_code="agent_failed"),
        package_id="pkg_loop",
        created_at="2026-12-26T15:01:30Z",
    )
    d3_dup = build_failure_delta(
        attempt=_attempt(attempt_id="a3", error_code="agent_failed"),
        package_id="pkg_loop",
        prior_deltas=(d1, d1, d_other_mission),
        created_at="2026-12-26T15:02:00Z",
    )
    assert d3_dup.recommended_action == RecommendedContextAction.REQUEST_HUMAN_INTERVENTION

    # 2) Classes alternadas atingindo teto por missão (>=3 -> human, >=4 -> DO_NOT_RETRY)
    p1 = build_failure_delta(
        attempt=_attempt(attempt_id="m1", error_code="timed_out"),
        compilation_fingerprint="fp1",
        created_at="2026-12-26T15:00:00Z",
    )
    p2 = build_failure_delta(
        attempt=_attempt(attempt_id="m2", error_code="agent_failed"),
        compilation_fingerprint="fp2",
        created_at="2026-12-26T15:01:00Z",
    )
    p3 = build_failure_delta(
        attempt=_attempt(
            attempt_id="m3",
            outcome_status=AttemptOutcomeStatus.PROPOSAL_INVALID,
            proposal_valid=False,
        ),
        compilation_fingerprint="fp3",
        created_at="2026-12-26T15:02:00Z",
    )
    d_cap3 = build_failure_delta(
        attempt=_attempt(
            attempt_id="m4",
            outcome_status=AttemptOutcomeStatus.PROPOSAL_VALID,
            proposal_valid=True,
        ),
        compilation_fingerprint="fp4",
        prior_deltas=(p1, p2, p3),
        created_at="2026-12-26T15:03:00Z",
    )
    assert d_cap3.recommended_action == RecommendedContextAction.REQUEST_HUMAN_INTERVENTION

    d_cap4 = build_failure_delta(
        attempt=_attempt(
            attempt_id="m5",
            outcome_status=AttemptOutcomeStatus.PROPOSAL_VALID,
            proposal_valid=True,
        ),
        compilation_fingerprint="fp5",
        prior_deltas=(p1, p2, p3, d_cap3),
        created_at="2026-12-26T15:04:00Z",
    )
    assert d_cap4.recommended_action == RecommendedContextAction.DO_NOT_RETRY


def test_to_external_candidate_commit_divergence_and_anti_prune_d7_d8_d9() -> None:
    # D9: quebras de linha em identificadores rejeitadas por FailureDeltaRecord
    for bad_field in (
        {"attempt_id": "prp_1\n## Injected"},
        {"mission_id": "msn_1\rbad"},
        {"envelope_id": "env_1\nbad"},
        {"base_commit_sha": ("a" * 39) + "\n"},
    ):
        kwargs = {
            "attempt_id": "prp_ok",
            "mission_id": "msn_1",
            "envelope_id": "env_1",
            "failure_class": FailureClass.UNKNOWN,
            "recommended_action": RecommendedContextAction.PRESERVE_AND_INVESTIGATE,
            "provenance": "attempt:prp_ok",
            "created_at": "2026-12-26T15:00:00Z",
            **bad_field,
        }
        with pytest.raises(ValidationError):
            FailureDeltaRecord(**kwargs)

    # D7: current_commit_sha divergente -> STALE; igual -> UNKNOWN
    rec = FailureDeltaRecord(
        attempt_id="prp_commit",
        mission_id="msn_1",
        envelope_id="env_1",
        base_commit_sha="a" * 40,
        failure_class=FailureClass.VALIDATION_OR_VERIFICATION,
        recommended_action=RecommendedContextAction.INSPECT_EVIDENCE,
        provenance="attempt:prp_commit",
        created_at="2026-12-26T15:00:00Z",
    )
    assert to_external_candidate(rec, current_commit_sha="b" * 40).validity_state == ValidityState.STALE
    assert to_external_candidate(rec, current_commit_sha="a" * 40).validity_state == ValidityState.UNKNOWN

    # D8: model_copy trocando entity_type para CODE_EXCERPT continua bloqueado por validate_prunable_candidates
    fdelta_cand = to_external_candidate(rec)
    spoofed = fdelta_cand.model_copy(update={"entity_type": ExternalCandidateType.CODE_EXCERPT})
    with pytest.raises(ValueError, match="origin='failure_delta'"):
        validate_prunable_candidates([spoofed])

    spoofed_loc = fdelta_cand.model_copy(
        update={"entity_type": ExternalCandidateType.CODE_EXCERPT, "origin": "other"}
    )
    with pytest.raises(ValueError, match="failure_delta"):
        validate_prunable_candidates([spoofed_loc])


def test_failure_delta_outside_tcb_and_not_imported_by_agent_proposal() -> None:
    assert _is_tcb_path("src/cockpit/services/failure_delta.py") is False
    assert not any("failure_delta" in p for p in TRUSTED_TCB_PATHS)

    repo_root = Path(__file__).resolve().parents[1]
    ap = repo_root / "src/cockpit/services/agent_proposal.py"
    tree = ast.parse(ap.read_text(encoding="utf-8"), filename=str(ap))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            assert all("failure_delta" not in a.name and "retrieval" not in a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            assert "failure_delta" not in node.module and "retrieval" not in node.module


@pytest.mark.parametrize(
    "error_text",
    [
        "erro em vendor/src/a.py",
        "erro em ../src/a.py",
        "backup em src/a.py.bak",
        'File "/home/u/repo/src/a.py", line 10',
    ],
)
def test_r2_negative_path_formats_do_not_match_without_repo_root(error_text: str) -> None:
    ptr = RecoverablePointer(
        entity_type="external_evidence",
        entity_id="ast:r2_neg",
        locator="src/a.py:1-2#fn_a",
        reason_code="excluded_budget",
        estimated_tokens=5,
        retrieval_ref="external://src/a.py:1-2#fn_a",
    )
    delta = build_failure_delta(
        attempt=_attempt(
            outcome_status=AttemptOutcomeStatus.PROPOSAL_INVALID,
            sanitized_error=error_text,
            proposal_valid=False,
        ),
        recoverable_pointers=(ptr,),
        created_at="2026-12-26T16:00:00Z",
    )
    assert delta.failure_class == FailureClass.VALIDATION_OR_VERIFICATION
    assert delta.recommended_pointer_ids == ()


def test_r4_termination_unconfirmed_and_confirmed_not_started_semantics() -> None:
    # Apenas na execution -> GOVERNANCE_OR_AUTH + REQUEST_HUMAN_INTERVENTION
    d_exec = build_failure_delta(
        attempt=_attempt(
            outcome_status=AttemptOutcomeStatus.PROPOSAL_INVALID,
            proposal_valid=False,
        ),
        execution=_execution(termination_state="termination_unconfirmed"),
        created_at="2026-12-26T16:00:00Z",
    )
    assert d_exec.failure_class == FailureClass.GOVERNANCE_OR_AUTH
    assert d_exec.recommended_action == RecommendedContextAction.REQUEST_HUMAN_INTERVENTION

    # Com stop_reason="timeout" -> governança vence timeout
    d_timeout = build_failure_delta(
        attempt=_attempt(
            outcome_status=AttemptOutcomeStatus.PROPOSAL_INVALID,
            stop_reason="timeout",
            termination_state="termination_unconfirmed",
            proposal_valid=False,
        ),
        created_at="2026-12-26T16:00:00Z",
    )
    assert d_timeout.failure_class == FailureClass.GOVERNANCE_OR_AUTH
    assert d_timeout.recommended_action == RecommendedContextAction.REQUEST_HUMAN_INTERVENTION

    # termination_confirmed e not_started mantêm a classificação anterior
    d_conf = build_failure_delta(
        attempt=_attempt(
            outcome_status=AttemptOutcomeStatus.PROPOSAL_INVALID,
            termination_state="termination_confirmed",
            proposal_valid=False,
        ),
        execution=_execution(termination_state="termination_confirmed"),
        created_at="2026-12-26T16:00:00Z",
    )
    assert d_conf.failure_class == FailureClass.VALIDATION_OR_VERIFICATION

    d_not_started = build_failure_delta(
        attempt=_attempt(
            outcome_status=AttemptOutcomeStatus.PROPOSAL_INVALID,
            termination_state="not_started",
            proposal_valid=False,
        ),
        execution=_execution(termination_state="not_started"),
        created_at="2026-12-26T16:00:00Z",
    )
    assert d_not_started.failure_class == FailureClass.VALIDATION_OR_VERIFICATION


@pytest.mark.parametrize(
    ("error_text", "repo_root"),
    [
        (r'File "C:\Users\u\repo\src\a.py", line 10', r"C:\Users\u\repo"),
        (r'File "C:\Users\u\repo\src\a.py", line 10', "C:\\Users\\u\\repo\\"),
        ("falha em src/a.py\u2028detalhe", None),
    ],
)
def test_r2_windows_repo_root_and_u2028_match_pointer(
    error_text: str, repo_root: str | None
) -> None:
    ptr = RecoverablePointer(
        entity_type="external_evidence",
        entity_id="ast:r2_edge",
        locator="src/a.py:1-2#fn_a",
        reason_code="excluded_budget",
        estimated_tokens=5,
        retrieval_ref="external://src/a.py:1-2#fn_a",
    )
    delta = build_failure_delta(
        attempt=_attempt(
            outcome_status=AttemptOutcomeStatus.PROPOSAL_INVALID,
            sanitized_error=error_text,
            proposal_valid=False,
        ),
        recoverable_pointers=(ptr,),
        repo_root=repo_root,
        created_at="2026-12-26T16:00:00Z",
    )
    assert delta.failure_class == FailureClass.CONTEXT_MISSING
    assert delta.recommended_action == RecommendedContextAction.RESOLVE_POINTER
    assert delta.recommended_pointer_ids == ("ast:r2_edge",)


def test_primary_cleanup_failed_blocks_retry_even_with_scope_allowed_and_exit_code_1() -> None:
    delta = build_failure_delta(
        attempt=_attempt(
            outcome_status=AttemptOutcomeStatus.PROPOSAL_VALID,
            proposal_valid=True,
            termination_state="termination_confirmed",
        ),
        execution=_execution(
            scope_allowed=True,
            exit_code=1,
            primary_cleanup_status="failed",
            governance_verdict=GovernanceVerdict.VERIFY,
            final_status=MissionEnvelopeStatus.INTERRUPTED,
        ),
        created_at="2026-12-28T00:00:00Z",
    )
    assert delta.failure_class == FailureClass.GOVERNANCE_OR_AUTH
    assert delta.recommended_action == RecommendedContextAction.REQUEST_HUMAN_INTERVENTION
    assert "execution.primary_cleanup_status=failed" in delta.observed_signals
