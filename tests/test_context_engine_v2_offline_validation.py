"""Testes da suíte offline determinística do Context Engine v2 (Fase 4.4).

Referência v1 (5dfd60a30617b937bfc7933513f8a65d02d8fafe) gerada com:
    git worktree add --detach <temp>/ref 5dfd60a30617b937bfc7933513f8a65d02d8fafe
    PYTHONPATH=<temp>/ref/src python -c "... ContextCompiler(repo).compile_route('stg_v1ref', RouteType.FOCUS, 4000) ..."
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from cockpit.domain.enums import FailureClass, RecommendedContextAction
from cockpit.domain.models import FailureDeltaRecord, RecoverablePointer
from cockpit.retrieval.offline_validation import (
    EPISTEMIC_DISCLAIMER,
    OfflineValidationReport,
    run_context_engine_v2_offline_validation,
)
from cockpit.services.failure_delta import build_failure_delta, to_external_candidate
from cockpit.services.observability_correlation import (
    AttemptOutcomeStatus,
    ProposalAttemptRecord,
)
from cockpit.services.workspace_isolation import _is_tcb_path


def test_offline_validation_determinism_and_all_gates(tmp_path: Path) -> None:
    r1 = run_context_engine_v2_offline_validation(tmp_path / "run_a")
    r2 = run_context_engine_v2_offline_validation(tmp_path / "run_b")

    assert isinstance(r1, OfflineValidationReport)
    assert r1.to_dict() == r2.to_dict()
    assert r1.epistemic_disclaimer == EPISTEMIC_DISCLAIMER

    # Cenário 1: compatibilidade v1 (com e sem exclusão) e prefixo Bloco 1
    assert r1.scenario_1.v1_hash_match is True
    assert r1.scenario_1.v1_markdown_match is True
    assert r1.scenario_1.v1_excl_byte_identical is True
    assert r1.scenario_1.v1_excl_no_snapshot_pointers is True
    assert r1.scenario_1.v1_byte_identical is True
    assert r1.scenario_1.prefix_variants_tested >= 3
    assert r1.scenario_1.prefix_stability_ratio == 1.0
    assert r1.scenario_1.negative_control_prefix_changed is True

    # Cenário 2: AST Retriever (por símbolo, com distrator e diretório proibido dentro do escopo)
    assert r1.scenario_2.structural_recall == 1.0
    assert r1.scenario_2.structural_precision >= 0.8
    assert r1.scenario_2.forbidden_leaked == 0
    assert r1.scenario_2.secrets_leaked == 0
    assert r1.scenario_2.all_untrusted is True

    # Cenário 3: retenção sob pressão e recuperação (lacuna 3A isolada em teste xfail dedicado)
    assert r1.scenario_3.mandatory_retention_ratio == 1.0
    assert r1.scenario_3.external_pointer_count >= 1
    assert r1.scenario_3.external_component_coverage == 1.0
    assert r1.scenario_3.external_stale_no_content is True
    assert r1.scenario_3.external_forbidden_denied is True
    assert r1.scenario_3.external_e2e_supported is False
    assert "resolve_external_pointer" in r1.scenario_3.external_e2e_gap_reason

    # Cenário 4: FAILURE_DELTA e anti-poda
    assert r1.scenario_4.context_missing_matched is True
    assert r1.scenario_4.request_human_decision_governed is True
    assert r1.scenario_4.stop_mission_governed is True
    assert r1.scenario_4.commit_equal_unknown is True
    assert r1.scenario_4.commit_divergent_stale is True
    assert r1.scenario_4.sufficient_budget_included is True
    assert r1.scenario_4.tight_budget_without_delta_ok is True
    assert r1.scenario_4.tight_budget_over_budget is True
    assert r1.scenario_4.stale_excluded_integrity is True
    assert r1.scenario_4.anti_prune_accepts_code is True
    assert r1.scenario_4.anti_prune_blocks_protected is True

    # Contadores de segurança e TCB
    assert r1.security_violations == 0
    assert r1.tcb_violations == 0


@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="Lacuna 3A/R5: approve_and_freeze_package congela em v1 sem recoverable_pointers no snapshot.",
)
def test_known_gap_3a_institutional_pointer_recovery_e2e_xfail(tmp_path: Path) -> None:
    report = run_context_engine_v2_offline_validation(tmp_path / "gap_3a")
    assert report.scenario_3.forged_id_denied is True
    assert report.scenario_3.institutional_pointer_count >= 1
    assert report.scenario_3.institutional_pointer_coverage == 1.0


def test_offline_validation_outside_tcb_and_not_imported_in_src() -> None:
    assert _is_tcb_path("src/cockpit/retrieval/offline_validation.py") is False

    repo_root = Path(__file__).resolve().parents[1]
    src_cockpit = repo_root / "src" / "cockpit"
    target = (src_cockpit / "retrieval" / "offline_validation.py").resolve()
    for py_file in src_cockpit.rglob("*.py"):
        if py_file.resolve() == target:
            continue
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                assert all("offline_validation" not in a.name for a in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert "offline_validation" not in node.module


@pytest.mark.xfail(
    strict=True,
    reason="R1 (lacuna conhecida em domain/security.py): formatos ainda não detectados.",
)
@pytest.mark.parametrize(
    ("secret_text", "secret_needle"),
    [
        ('{"password": "Sup3rSecretValue123"}', "Sup3rSecretValue123"),
        ("\x1b[31m" + "ghp_" + ("Q" * 36), "ghp_" + ("Q" * 36)),
        (r"\n" + "ghp_" + ("W" * 36), "ghp_" + ("W" * 36)),
        ("TOKEN_" + "ghp_" + ("E" * 36), "ghp_" + ("E" * 36)),
    ],
)
def test_known_gap_r1_secret_formats_xfail(secret_text: str, secret_needle: str) -> None:
    rec = FailureDeltaRecord(
        attempt_id="prp_r1",
        mission_id="msn_r1",
        envelope_id="env_r1",
        failure_class=FailureClass.AGENT_TECHNICAL,
        failure_code=secret_text,
        recommended_action=RecommendedContextAction.PRESERVE_AND_INVESTIGATE,
        provenance="attempt:prp_r1",
        created_at="2026-12-26T16:00:00Z",
    )
    cand = to_external_candidate(rec)
    assert secret_needle not in cand.content


@pytest.mark.xfail(
    strict=True,
    reason="R2 (lacuna conhecida em failure_delta.py): formatos de caminho ainda não casam.",
)
@pytest.mark.parametrize(
    "error_text",
    [
        "falha em src/a.py.",
        'File "/home/u/repo/src/a.py", line 10',
        r"erro em src\a.py",
        "erro em ./src/a.py",
    ],
)
def test_known_gap_r2_pointer_path_formats_xfail(error_text: str) -> None:
    ptr = RecoverablePointer(
        entity_type="external_evidence",
        entity_id="ast:r2",
        locator="src/a.py:1-2#fn_a",
        reason_code="excluded_budget",
        estimated_tokens=5,
        retrieval_ref="external://src/a.py:1-2#fn_a",
    )
    delta = build_failure_delta(
        attempt=ProposalAttemptRecord(
            attempt_id="prp_r2",
            trace_id="trc_r2",
            project_id="prj_r2",
            mission_id="msn_r2",
            envelope_id="env_r2",
            outcome_status=AttemptOutcomeStatus.PROPOSAL_INVALID,
            sanitized_error=error_text,
            proposal_valid=False,
        ),
        recoverable_pointers=(ptr,),
        created_at="2026-12-26T16:00:00Z",
    )
    assert delta.failure_class == FailureClass.CONTEXT_MISSING
    assert delta.recommended_action == RecommendedContextAction.RESOLVE_POINTER


@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="R4 (lacuna conhecida em failure_delta.py): termination_state='termination_unconfirmed' sem error_code cai em validação.",
)
def test_known_gap_r4_termination_unconfirmed_without_error_code_xfail() -> None:
    delta = build_failure_delta(
        attempt=ProposalAttemptRecord(
            attempt_id="prp_r4",
            trace_id="trc_r4",
            project_id="prj_r4",
            mission_id="msn_r4",
            envelope_id="env_r4",
            outcome_status=AttemptOutcomeStatus.PROPOSAL_INVALID,
            termination_state="termination_unconfirmed",
            proposal_valid=False,
        ),
        created_at="2026-12-26T16:00:00Z",
    )
    assert delta.failure_class == FailureClass.GOVERNANCE_OR_AUTH
