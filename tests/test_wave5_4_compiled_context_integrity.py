"""Testes discriminativos de integridade e procedência do contexto compilado no Fluxo 1."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from cockpit.api.app import create_app
from cockpit.domain.enums import (
    LifecycleState,
    PackageFormat,
    RouteType,
    StageStatus,
)
from cockpit.domain.models import Decision, Project, Stage
from cockpit.domain.security import canonical_json, compute_content_hash
from cockpit.export.renderer import _hash_snapshot_core, render_package_markdown
from cockpit.repositories.database import Database
from cockpit.repositories.store import CockpitRepository
from cockpit.retrieval.ast_retriever import RetrievalScope, retrieve_python_ast_context
from cockpit.retrieval.task_signals import extract_task_signals
from cockpit.services.agent_gateway import (
    AgentProposalRequest,
    AgentProposalResult,
    AgentProposalStatus,
)
from cockpit.services.agent_proposal import AgentProposalService
from cockpit.services.compiler import ContextCompiler
from cockpit.services.egress_governance import (
    EgressAuthorization,
    EgressMode,
    EgressPackage,
    EgressPolicy,
    EgressTarget,
    compute_egress_package_hash,
    record_egress_authorization,
)
from cockpit.services.governance import GovernanceService
from cockpit.services.mission_envelope import EnvelopeIntegrityError, MissionEnvelopeService


class _SpyProposalAdapter:
    adapter_name = "spy_proposal_adapter"

    def __init__(self) -> None:
        self.calls: list[AgentProposalRequest] = []

    def effective_egress_metadata(self, request: AgentProposalRequest) -> dict[str, str]:
        return {
            "provider": request.provider or "openrouter",
            "model": request.model,
            "endpoint": request.endpoint or "https://openrouter.ai/api/v1",
            "opencode_config_json": json.dumps({"model": request.model}),
        }

    def generate_proposal(self, request: AgentProposalRequest) -> AgentProposalResult:
        self.calls.append(request)
        stdout = json.dumps(
            {
                "proposal_kind": "draft_plan",
                "proposed_plan": {"steps": ["Editar src/app.py"]},
                "proposed_files": ["src/app.py"],
                "proposed_patch_summary": "Ajuste simulado",
            }
        )
        return AgentProposalResult(
            observable_repo_integrity_verified=True,
            status=AgentProposalStatus.PROPOSAL_READY,
            termination_state="termination_confirmed",
            exit_code=0,
            proposal_kind="draft_plan",
            proposed_plan={"steps": ["Editar src/app.py"]},
            proposed_files=["src/app.py"],
            proposed_patch_summary="Ajuste simulado",
            sanitized_stdout=stdout,
            adapter_name=self.adapter_name,
            model=request.model,
            request_hash=compute_content_hash(request.model_dump(mode="json")),
            output_hash=compute_content_hash(stdout),
            started_at="2026-12-28T00:00:00+00:00",
            finished_at="2026-12-28T00:00:01+00:00",
        )


def _seed_bound_package_scenario(
    tmp_path: Path,
    *,
    pkg_format: PackageFormat = PackageFormat.V2,
) -> dict[str, object]:
    db_path = tmp_path / f"integrity_{pkg_format.name}.db"
    db = Database(db_path)
    repo = CockpitRepository(db)
    project = repo.create_project(Project(name="ProjA", north_star="Rigor TCB"))
    stage = repo.create_stage(
        Stage(
            project_id=project.id,
            title="Etapa 1",
            objective="Validar integridade do contexto",
            status=StageStatus.ACTIVE,
        )
    )
    decision = repo.create_decision(
        Decision(
            project_id=project.id,
            stage_id=stage.id,
            statement="Exigir pacote íntegro no Fluxo 1",
            rationale="Evitar envenenamento de prompt",
            author="lead",
            lifecycle_state=LifecycleState.APPROVED,
        )
    )
    gov = GovernanceService(repo, ContextCompiler(repo))
    approved = gov.approve_and_freeze_package(
        stage_id=stage.id,
        route=RouteType.FOCUS,
        budget_limit=4000,
        actor="lead",
        rationale="Pacote aprovado",
        package_format=pkg_format,
    )
    assert approved.data is not None
    pkg = approved.data

    env_svc = MissionEnvelopeService(repo)
    env = env_svc.create_envelope(
        project_id=project.id,
        goal_id="g1",
        base_ref="0" * 40,
        objective="Propor mudança segura",
        package_id=pkg.id,
        context_hash=pkg.content_hash,
        decision_ids=[decision.id],
        allowed_write_paths=["src/app.py"],
        forbidden_paths=[".env"],
        acceptance_criteria=["pytest passa"],
        execution_policy_id="local_only",
    )
    env = env_svc.validate_envelope(env.id, actor="planner")
    return {
        "db_path": db_path,
        "db": db,
        "repo": repo,
        "project": project,
        "stage": stage,
        "decision": decision,
        "pkg": pkg,
        "env": env,
        "env_svc": env_svc,
    }


def _seal_egress(fx: dict[str, object], adapter: _SpyProposalAdapter, compiled_ctx: str) -> tuple[EgressPolicy, str, str]:
    db: Database = fx["db"]  # type: ignore[assignment]
    env = fx["env"]
    model = "openrouter/anthropic/claude-haiku-5.5"
    provider = "openrouter"
    endpoint = "https://openrouter.ai/api/v1"
    auth_ref = "seal_ctx_integrity"
    principal = "lead@cockpit"

    meta = adapter.effective_egress_metadata(
        AgentProposalRequest(
            project_id=fx["project"].id,  # type: ignore[attr-defined]
            mission_id=env.mission_id,  # type: ignore[attr-defined]
            envelope_id=env.id,  # type: ignore[attr-defined]
            compiled_context=compiled_ctx,
            objective=env.objective,  # type: ignore[attr-defined]
            model=model,
            provider=provider,
            endpoint=endpoint,
        )
    )
    target = EgressTarget(
        provider=provider,
        model=model,
        endpoint=endpoint,
        purpose="code_proposal",
        operation="propose",
        envelope_id=env.id,  # type: ignore[attr-defined]
        authenticated_principal=principal,
        authorization_ref=auth_ref,
    )
    pkg_hash = compute_egress_package_hash(
        EgressPackage(
            compiled_context=compiled_ctx,
            objective=env.objective,  # type: ignore[attr-defined]
            opencode_config_json=meta["opencode_config_json"],
        ),
        target,
    )
    policy = EgressPolicy(
        mode=EgressMode.CLOUD_ALLOWLISTED,
        allowed_providers=(provider,),
        allowed_models=(model,),
        allowed_endpoints=(endpoint,),
        max_egress_bytes=65536,
    )
    record_egress_authorization(
        db,
        EgressAuthorization(
            authorization_ref=auth_ref,
            envelope_id=env.id,  # type: ignore[attr-defined]
            package_hash=pkg_hash,
            provider=provider,
            model=model,
            endpoint=endpoint,
            purpose="code_proposal",
            operation="propose",
            declared_actor="lead",
            authenticated_principal=principal,
            auth_mechanism="cli_session",
            human_confirmation_evidence="confirm:ctx_integrity",
            expires_at="2099-01-01T00:00:00+00:00",
        ),
    )
    return policy, pkg_hash, auth_ref


@pytest.mark.parametrize("pkg_format", [PackageFormat.V1, PackageFormat.V2])
def test_poisoned_markdown_render_in_db_is_ignored_and_rerendered_canonically(
    tmp_path: Path,
    pkg_format: PackageFormat,
) -> None:
    fx = _seed_bound_package_scenario(tmp_path, pkg_format=pkg_format)
    db: Database = fx["db"]  # type: ignore[assignment]
    pkg = fx["pkg"]
    env = fx["env"]
    canonical_md = render_package_markdown(pkg.snapshot)  # type: ignore[attr-defined]

    with db.transaction() as conn:
        conn.execute(
            "UPDATE packages SET markdown_render = 'ENVENENADO_NO_SQLITE' WHERE id = ?",
            (pkg.id,),  # type: ignore[attr-defined]
        )

    adapter = _SpyProposalAdapter()
    policy, pkg_hash, auth_ref = _seal_egress(fx, adapter, canonical_md)
    svc = AgentProposalService(fx["repo"], adapter, egress_policy=policy)  # type: ignore[arg-type]

    res = svc.generate_and_evaluate_proposal(
        env.id,  # type: ignore[attr-defined]
        model="openrouter/anthropic/claude-haiku-5.5",
        provider="openrouter",
        endpoint="https://openrouter.ai/api/v1",
        authorization_ref=auth_ref,
        expected_package_hash=pkg_hash,
        authenticated_principal="lead@cockpit",
    )
    assert res.proposal_valid is True
    assert len(adapter.calls) == 1
    assert adapter.calls[0].compiled_context == canonical_md
    assert "ENVENENADO_NO_SQLITE" not in adapter.calls[0].compiled_context


def test_matching_external_compiled_context_is_accepted_with_bound_package(tmp_path: Path) -> None:
    fx = _seed_bound_package_scenario(tmp_path)
    pkg = fx["pkg"]
    env = fx["env"]
    canonical_md = render_package_markdown(pkg.snapshot)  # type: ignore[attr-defined]
    adapter = _SpyProposalAdapter()
    svc = AgentProposalService(fx["repo"], adapter, allow_unverified_test_adapter=True)  # type: ignore[arg-type]

    res = svc.generate_and_evaluate_proposal(
        env.id,  # type: ignore[attr-defined]
        model="openrouter/anthropic/claude-haiku-5.5",
        compiled_context=canonical_md,
    )
    assert res.proposal_valid is True
    assert len(adapter.calls) == 1
    assert adapter.calls[0].compiled_context == canonical_md


def test_divergent_external_compiled_context_rejected_fail_closed_before_egress_and_http_409(
    tmp_path: Path,
) -> None:
    fx = _seed_bound_package_scenario(tmp_path)
    db: Database = fx["db"]  # type: ignore[assignment]
    env = fx["env"]
    adapter = _SpyProposalAdapter()
    canonical_md = render_package_markdown(fx["pkg"].snapshot)  # type: ignore[attr-defined]
    policy, pkg_hash, auth_ref = _seal_egress(fx, adapter, canonical_md)
    svc = AgentProposalService(fx["repo"], adapter, egress_policy=policy)  # type: ignore[arg-type]

    with pytest.raises(EnvelopeIntegrityError, match="diverge da renderização canônica"):
        svc.generate_and_evaluate_proposal(
            env.id,  # type: ignore[attr-defined]
            model="openrouter/anthropic/claude-haiku-5.5",
            compiled_context="# Prompt falso injetado pelo chamador\n",
            provider="openrouter",
            endpoint="https://openrouter.ai/api/v1",
            authorization_ref=auth_ref,
            expected_package_hash=pkg_hash,
            authenticated_principal="lead@cockpit",
        )
    assert adapter.calls == []

    # Selo e proposal_attempts não podem ter sido consumidos/persistidos pelo bloqueio prévio de integridade
    with db.transaction() as conn:
        decisions = conn.execute("SELECT COUNT(*) FROM egress_decisions").fetchone()[0]
        attempts = conn.execute("SELECT COUNT(*) FROM proposal_attempts").fetchone()[0]
    assert decisions == 0
    assert attempts == 0

    # Na API HTTP, EnvelopeIntegrityError deve retornar 409 Conflict sem chamar o adaptador
    app = create_app(fx["db_path"], session_secret="s", bootstrap_code="b-int")  # type: ignore[arg-type]
    app.state.agent_adapter = adapter
    app.state.egress_policy = policy
    with TestClient(app) as client:
        assert client.get("/?bootstrap=b-int", follow_redirects=False).status_code == 303
        resp = client.post(
            f"/api/envelopes/{env.id}/propose",  # type: ignore[attr-defined]
            json={
                "model": "openrouter/anthropic/claude-haiku-5.5",
                "compiled_context": "# Prompt falso HTTP\n",
                "provider": "openrouter",
                "endpoint": "https://openrouter.ai/api/v1",
                "authorization_ref": auth_ref,
                "expected_package_hash": pkg_hash,
            },
        )
        assert resp.status_code == 409
    assert adapter.calls == []


def test_tampered_snapshot_and_hash_mismatches_rejected_before_adapter(tmp_path: Path) -> None:
    # 1. Snapshot adulterado no SQLite
    fx1 = _seed_bound_package_scenario(tmp_path / "c1")
    db1: Database = fx1["db"]  # type: ignore[assignment]
    pkg1 = fx1["pkg"]
    bad_snap = dict(pkg1.snapshot)  # type: ignore[attr-defined]
    bad_snap["project"] = {**bad_snap["project"], "name": "ADULTERADO"}
    with db1.transaction() as conn:
        conn.execute(
            "UPDATE packages SET snapshot_json = ? WHERE id = ?",
            (json.dumps(bad_snap), pkg1.id),  # type: ignore[attr-defined]
        )
    ad1 = _SpyProposalAdapter()
    svc1 = AgentProposalService(fx1["repo"], ad1, allow_unverified_test_adapter=True)  # type: ignore[arg-type]
    with pytest.raises(EnvelopeIntegrityError, match="falhou na verificação de integridade"):
        svc1.generate_and_evaluate_proposal(fx1["env"].id, model="local-model")  # type: ignore[attr-defined]
    assert ad1.calls == []

    # 2. Divergência de packages.content_hash vs snapshot.content_hash
    fx2 = _seed_bound_package_scenario(tmp_path / "c2")
    db2: Database = fx2["db"]  # type: ignore[assignment]
    pkg2 = fx2["pkg"]
    with db2.transaction() as conn:
        conn.execute(
            "UPDATE packages SET content_hash = 'sha256:0000000000000000000000000000000000000000000000000000000000000000' WHERE id = ?",
            (pkg2.id,),  # type: ignore[attr-defined]
        )
    ad2 = _SpyProposalAdapter()
    svc2 = AgentProposalService(fx2["repo"], ad2, allow_unverified_test_adapter=True)  # type: ignore[arg-type]
    with pytest.raises(EnvelopeIntegrityError, match="divergente do snapshot"):
        svc2.generate_and_evaluate_proposal(fx2["env"].id, model="local-model")  # type: ignore[attr-defined]
    assert ad2.calls == []

    # 3. envelope.context_hash vazio ou divergente do pacote
    fx3 = _seed_bound_package_scenario(tmp_path / "c3")
    env3 = fx3["env"]
    env3_bad = fx3["env_svc"].create_envelope(  # type: ignore[attr-defined]
        project_id=fx3["project"].id,  # type: ignore[attr-defined]
        goal_id="g_bad_ctx_hash",
        base_ref="0" * 40,
        objective="Obj",
        package_id=fx3["pkg"].id,  # type: ignore[attr-defined]
        context_hash="sha256:1111111111111111111111111111111111111111111111111111111111111111",
        decision_ids=[fx3["decision"].id],  # type: ignore[attr-defined]
        allowed_write_paths=["src/app.py"],
        acceptance_criteria=["ok"],
    )
    env3_bad = fx3["env_svc"].validate_envelope(env3_bad.id, actor="planner")  # type: ignore[attr-defined]
    ad3 = _SpyProposalAdapter()
    svc3 = AgentProposalService(fx3["repo"], ad3, allow_unverified_test_adapter=True)  # type: ignore[arg-type]
    with pytest.raises(EnvelopeIntegrityError, match="envelope.context_hash"):
        svc3.generate_and_evaluate_proposal(env3_bad.id, model="local-model")
    assert ad3.calls == []
    assert env3.id != env3_bad.id


def test_cross_project_and_unapproved_package_rejected_before_adapter(tmp_path: Path) -> None:
    fx = _seed_bound_package_scenario(tmp_path)
    db: Database = fx["db"]  # type: ignore[assignment]
    repo: CockpitRepository = fx["repo"]  # type: ignore[assignment]

    # Pacote de outro projeto
    other_proj = repo.create_project(Project(name="ProjB", north_star="Outro"))
    other_stage = repo.create_stage(
        Stage(project_id=other_proj.id, title="S_B", objective="Obj B", status=StageStatus.ACTIVE)
    )
    repo.create_decision(
        Decision(
            project_id=other_proj.id,
            stage_id=other_stage.id,
            statement="Dec B",
            rationale="r",
            author="lead",
            lifecycle_state=LifecycleState.APPROVED,
        )
    )
    gov_b = GovernanceService(repo, ContextCompiler(repo))
    pkg_b = gov_b.approve_and_freeze_package(
        stage_id=other_stage.id,
        route=RouteType.FOCUS,
        budget_limit=4000,
        actor="lead",
        rationale="B",
        package_format=PackageFormat.V2,
    ).data
    assert pkg_b is not None

    env_cross = fx["env_svc"].create_envelope(  # type: ignore[attr-defined]
        project_id=fx["project"].id,  # type: ignore[attr-defined]
        goal_id="g_cross",
        base_ref="0" * 40,
        objective="Cross project",
        package_id=pkg_b.id,
        context_hash=pkg_b.content_hash,
        decision_ids=[fx["decision"].id],  # type: ignore[attr-defined]
        allowed_write_paths=["src/app.py"],
        acceptance_criteria=["ok"],
    )
    env_cross = fx["env_svc"].validate_envelope(env_cross.id, actor="planner")  # type: ignore[attr-defined]
    ad = _SpyProposalAdapter()
    svc = AgentProposalService(repo, ad, allow_unverified_test_adapter=True)
    with pytest.raises(EnvelopeIntegrityError, match="não encontrado no projeto"):
        svc.generate_and_evaluate_proposal(env_cross.id, model="local-model")
    assert ad.calls == []

    # Pacote não APPROVED (status alterado para draft no SQLite)
    with db.transaction() as conn:
        conn.execute(
            "UPDATE packages SET status = 'draft' WHERE id = ?",
            (fx["pkg"].id,),  # type: ignore[attr-defined]
        )
    with pytest.raises(EnvelopeIntegrityError, match="não está em status APPROVED"):
        svc.generate_and_evaluate_proposal(fx["env"].id, model="local-model")  # type: ignore[attr-defined]
    assert ad.calls == []


def test_malformed_snapshot_passing_hash_fails_closed_at_canonical_render(tmp_path: Path) -> None:
    fx = _seed_bound_package_scenario(tmp_path)
    db: Database = fx["db"]  # type: ignore[assignment]
    pkg = fx["pkg"]
    env = fx["env"]

    malformed_snap = dict(pkg.snapshot)  # type: ignore[attr-defined]
    malformed_snap.pop("project", None)
    new_hash = _hash_snapshot_core(malformed_snap)
    malformed_snap["content_hash"] = new_hash

    updated_env = env.model_copy(update={"context_hash": new_hash})  # type: ignore[attr-defined]
    updated_env = updated_env.model_copy(update={"envelope_hash": updated_env.compute_envelope_hash()})

    with db.transaction() as conn:
        conn.execute(
            "UPDATE packages SET snapshot_json = ?, content_hash = ? WHERE id = ?",
            (json.dumps(malformed_snap), new_hash, pkg.id),  # type: ignore[attr-defined]
        )
        conn.execute(
            "UPDATE mission_envelopes SET contract_json = ?, envelope_hash = ? WHERE id = ?",
            (canonical_json(updated_env.contract_payload()), updated_env.envelope_hash, env.id),  # type: ignore[attr-defined]
        )

    ad = _SpyProposalAdapter()
    svc = AgentProposalService(fx["repo"], ad, allow_unverified_test_adapter=True)  # type: ignore[arg-type]
    with pytest.raises(EnvelopeIntegrityError, match="falhou na renderização canônica"):
        svc.generate_and_evaluate_proposal(env.id, model="local-model")  # type: ignore[attr-defined]
    assert ad.calls == []
    with db.transaction() as conn:
        attempts = conn.execute("SELECT COUNT(*) FROM proposal_attempts").fetchone()[0]
    assert attempts == 0


def test_v2_real_layout_with_recoverable_pointers_ignores_poisoned_markdown(tmp_path: Path) -> None:
    repo_dir = tmp_path / "repo"
    (repo_dir / "src").mkdir(parents=True)
    small_body = "def greet():\n    return 'ok'\n"
    big_body = "def huge():\n    return '" + ("x" * 2000) + "'\n"
    (repo_dir / "src" / "app.py").write_text(small_body, encoding="utf-8")
    (repo_dir / "src" / "huge.py").write_text(big_body, encoding="utf-8")

    db_path = tmp_path / "v2_layout.db"
    db = Database(db_path)
    repo = CockpitRepository(db)
    project = repo.create_project(
        Project(name="ProjV2", north_star="Layout V2 real", source_root=str(repo_dir))
    )
    stage = repo.create_stage(
        Stage(
            project_id=project.id,
            title="Etapa V2",
            objective="Testar layout V2 com ponteiros recuperáveis",
            status=StageStatus.ACTIVE,
        )
    )
    decision = repo.create_decision(
        Decision(
            project_id=project.id,
            stage_id=stage.id,
            statement="Autorizar pacote V2",
            rationale="Teste V2",
            author="lead",
            lifecycle_state=LifecycleState.APPROVED,
        )
    )
    ast_res = retrieve_python_ast_context(
        repo_root=repo_dir,
        signals=extract_task_signals("`greet` `huge` src/app.py src/huge.py"),
        scope=RetrievalScope(allowed_read_paths=("src",)),
    )
    assert len(ast_res.candidates) >= 2

    gov = GovernanceService(repo, ContextCompiler(repo))
    approved = gov.approve_and_freeze_package(
        stage_id=stage.id,
        route=RouteType.FOCUS,
        budget_limit=270,
        actor="lead",
        rationale="Pacote V2 com evidência externa e ponteiro recuperável",
        external_candidates=ast_res.candidates,
        package_format=PackageFormat.V2,
    )
    assert approved.data is not None
    pkg = approved.data
    assert pkg.snapshot.get("external_evidence") or pkg.snapshot.get("recoverable_pointers")

    env_svc = MissionEnvelopeService(repo)
    env = env_svc.create_envelope(
        project_id=project.id,
        goal_id="g_v2",
        base_ref="0" * 40,
        objective="Propor em layout V2",
        package_id=pkg.id,
        context_hash=pkg.content_hash,
        decision_ids=[decision.id],
        allowed_write_paths=["src/app.py"],
        acceptance_criteria=["ok"],
        execution_policy_id="local_only",
    )
    env = env_svc.validate_envelope(env.id, actor="planner")

    with db.transaction() as conn:
        conn.execute(
            "UPDATE packages SET markdown_render = 'ENVENENADO_V2' WHERE id = ?",
            (pkg.id,),
        )

    canonical_v2 = render_package_markdown(pkg.snapshot)
    assert "## Metadados do Pacote" in canonical_v2
    assert "## Índice de Itens Omitidos Recuperáveis" in canonical_v2

    ad = _SpyProposalAdapter()
    svc = AgentProposalService(repo, ad, allow_unverified_test_adapter=True)
    res = svc.generate_and_evaluate_proposal(env.id, model="local-model")
    assert res.proposal_valid is True
    assert len(ad.calls) == 1
    assert ad.calls[0].compiled_context == canonical_v2
    assert "ENVENENADO_V2" not in ad.calls[0].compiled_context
    assert "## Metadados do Pacote" in ad.calls[0].compiled_context
    assert "## Índice de Itens Omitidos Recuperáveis" in ad.calls[0].compiled_context


def test_build_compiled_context_retry_branch_enforces_sha256_match(tmp_path: Path) -> None:
    fx = _seed_bound_package_scenario(tmp_path)
    env = fx["env"]
    retry_text = "# Contexto de retry com FAILURE_DELTA\n"
    retry_sha = compute_content_hash(retry_text).removeprefix("sha256:")
    retry_env = env.model_copy(update={"retry_context_sha256": retry_sha})  # type: ignore[attr-defined]
    retry_env = retry_env.model_copy(update={"envelope_hash": retry_env.compute_envelope_hash()})

    svc = AgentProposalService(fx["repo"], _SpyProposalAdapter(), allow_unverified_test_adapter=True)  # type: ignore[arg-type]
    assert svc._build_compiled_context(retry_env, retry_text) == retry_text
    with pytest.raises(EnvelopeIntegrityError, match="diverge de retry_context_sha256"):
        svc._build_compiled_context(retry_env, "# Contexto de retry adulterado\n")
    with pytest.raises(EnvelopeIntegrityError, match="exige compiled_context não vazio"):
        svc._build_compiled_context(retry_env, None)


@pytest.mark.parametrize("bad_estimated_tokens", ["100\n## Injected", True, -1])
def test_tampered_budget_estimated_tokens_rejected_fail_closed_before_egress(
    tmp_path: Path,
    bad_estimated_tokens: object,
) -> None:
    import copy

    fx = _seed_bound_package_scenario(tmp_path)
    pkg = fx["pkg"]
    tampered_snap = copy.deepcopy(pkg.snapshot)
    tampered_snap["budget"]["estimated_tokens"] = bad_estimated_tokens

    with fx["db"].transaction() as conn:
        conn.execute(
            "UPDATE packages SET snapshot_json = ? WHERE id = ?;",
            (json.dumps(tampered_snap, ensure_ascii=False), pkg.id),
        )

    ad = _SpyProposalAdapter()
    svc = AgentProposalService(fx["repo"], ad, allow_unverified_test_adapter=True)  # type: ignore[arg-type]
    with pytest.raises(EnvelopeIntegrityError, match="falhou na verificação de integridade"):
        svc.generate_and_evaluate_proposal(fx["env"].id, model="local-model")  # type: ignore[attr-defined]

    assert ad.calls == []
    with fx["db"].connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM egress_decisions;").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM proposal_attempts;").fetchone()[0] == 0
