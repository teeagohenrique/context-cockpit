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
    Package,
    PackageStatus,
    PrecisionType,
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
from cockpit.services.agent_proposal import AgentProposalService
from cockpit.services.compiler import ContextCompiler
from cockpit.services.failure_delta import (
    build_failure_delta,
    to_external_candidate,
    validate_prunable_candidates,
)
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
        attempt=att,
        compilation_fingerprint="sha256:fp_same",
        recoverable_pointers=(ptr,),
        prior_deltas=(first,),
        created_at="2026-12-26T15:01:00Z",
    )
    assert second.failure_class == FailureClass.CONTEXT_MISSING
    assert second.recommended_action == RecommendedContextAction.REQUEST_HUMAN_INTERVENTION
    assert second.recommended_pointer_ids == ()

    third = build_failure_delta(
        attempt=att,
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


def test_agent_proposal_notes_include_package_id_and_compilation_fingerprint(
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
    res = ContextCompiler(repo).compile_route(stage.id, RouteType.FOCUS, 4000)
    pkg_snapshot = {**res.snapshot, "compilation_fingerprint": res.compilation_fingerprint}
    pkg = Package(
        stage_id=stage.id,
        version=1,
        route=RouteType.FOCUS,
        schema_version=res.snapshot["schema_version"],
        compiler_version=res.snapshot["compiler_version"],
        budget_limit=4000,
        fixed_tokens=res.fixed_tokens,
        required_tokens=res.required_tokens,
        estimated_tokens=res.estimated_tokens,
        estimator=res.estimator,
        precision=PrecisionType.ESTIMATED,
        status=PackageStatus.APPROVED,
        snapshot=pkg_snapshot,
        markdown_render=res.markdown_render,
        content_hash=res.content_hash,
        approved_by="human",
        approved_at="2026-12-26T15:00:00Z",
    )
    with db.transaction() as conn:
        conn.execute(
            """
            INSERT INTO packages (
                id, stage_id, version, route, schema_version, compiler_version,
                budget_limit, fixed_tokens, required_tokens, estimated_tokens,
                estimator, precision, status, snapshot_json, markdown_render,
                content_hash, approved_by, approved_at, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                pkg.id,
                pkg.stage_id,
                pkg.version,
                pkg.route.value,
                pkg.schema_version,
                pkg.compiler_version,
                pkg.budget_limit,
                pkg.fixed_tokens,
                pkg.required_tokens,
                pkg.estimated_tokens,
                pkg.estimator,
                pkg.precision.value,
                pkg.status.value,
                json.dumps(pkg.snapshot, sort_keys=True, ensure_ascii=False),
                pkg.markdown_render,
                pkg.content_hash,
                pkg.approved_by,
                pkg.approved_at,
                pkg.created_at,
            ),
        )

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
    assert notes["compilation_fingerprint"] == res.compilation_fingerprint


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
