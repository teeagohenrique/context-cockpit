"""Testes de integração da Etapa 6.3 (Micro-commit 3 — Dispatch Gate em /propose)."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from cockpit.api.app import create_app
from cockpit.api.session_auth import AUTHENTICATED_PRINCIPAL
from cockpit.domain.enums import MissionEnvelopeStatus
from cockpit.domain.models import (
    MissionEnvelope,
    MissionEnvelopeTransition,
    Project,
    new_id,
    utc_now_iso,
)
from cockpit.domain.security import compute_content_hash
from cockpit.repositories.database import Database
from cockpit.repositories.store import CockpitRepository
from cockpit.services.agent_gateway import (
    AgentProposalRequest,
    AgentProposalResult,
    AgentProposalStatus,
)
from cockpit.services.agent_proposal import AgentProposalService, EgressBlockedError
from cockpit.services.egress_governance import (
    EgressAuthorization,
    EgressMode,
    EgressPackage,
    EgressPolicy,
    EgressTarget,
    compute_egress_package_hash,
    record_egress_authorization,
)
from cockpit.services.opencode_adapter import (
    OpenCodeAdapter,
    OpenCodeEgressUnverifiedError,
    OpenCodeRawProcessResult,
)
from cockpit.services.workspace_isolation import materialize_isolated_workspace


class _SpyCloudAdapter:
    """Adaptador fake com espião para provar que nenhuma chamada ocorre antes do gate."""

    adapter_name = "spy_cloud_adapter"

    def __init__(
        self,
        *,
        provider: str = "anthropic",
        endpoint: str = "https://api.anthropic.com/v1/messages",
        raise_exc: Exception | None = None,
    ) -> None:
        self._provider = provider
        self._endpoint = endpoint
        self._raise_exc = raise_exc
        self.calls: list[AgentProposalRequest] = []

    def effective_egress_metadata(self, request: AgentProposalRequest) -> dict[str, Any]:
        return {
            "provider": self._provider,
            "model": request.model,
            "endpoint": self._endpoint,
            "opencode_config_json": {"default_agent": "cockpit_proposal_only", "model": request.model},
        }

    def generate_proposal(self, request: AgentProposalRequest) -> AgentProposalResult:
        self.calls.append(request)
        if self._raise_exc is not None:
            raise self._raise_exc
        stdout = json.dumps(
            {
                "proposal_kind": "patch_proposal",
                "proposed_plan": {"steps": ["apply fix"]},
                "proposed_patch_summary": "Patch seguro",
                "proposed_files": ["src/pkg/mod.py"],
            }
        )
        return AgentProposalResult(
            observable_repo_integrity_verified=True,
            status=AgentProposalStatus.PROPOSAL_READY,
            termination_state="termination_confirmed",
            exit_code=0,
            proposal_kind="patch_proposal",
            proposed_plan={"steps": ["apply fix"]},
            proposed_patch_summary="Patch seguro",
            proposed_files=["src/pkg/mod.py"],
            sanitized_stdout=stdout,
            adapter_name=self.adapter_name,
            model=request.model,
            request_hash=compute_content_hash(request.model_dump(mode="json")),
            output_hash=compute_content_hash(stdout),
            started_at=utc_now_iso(),
            finished_at=utc_now_iso(),
        )


def _seed_project_and_envelope(
    tmp_path: Path,
    *,
    status: MissionEnvelopeStatus = MissionEnvelopeStatus.VALIDATED,
) -> dict[str, Any]:
    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    subprocess.run(["git", "-C", str(repo_dir), "init"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo_dir), "config", "user.email", "dev@example.com"], check=True)
    subprocess.run(["git", "-C", str(repo_dir), "config", "user.name", "Dev"], check=True)
    (repo_dir / "src" / "pkg").mkdir(parents=True)
    (repo_dir / "src" / "pkg" / "mod.py").write_text("x = 1\n", encoding="utf-8")
    (repo_dir / "secrets.env").write_text("SECRET=1\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo_dir), "add", "."], check=True)
    subprocess.run(["git", "-C", str(repo_dir), "commit", "-m", "init"], check=True, capture_output=True)

    db_path = tmp_path / "cockpit.db"
    db = Database(db_path)
    repo = CockpitRepository(db)

    project = Project(
        id=new_id("prj"),
        name="Egress Gate Test",
        north_star="Zero leaks",
        source_root=str(repo_dir),
    )
    repo.create_project(project)

    env = MissionEnvelope(
        id=new_id("env"),
        mission_id=new_id("msn"),
        goal_id=new_id("gol"),
        project_id=project.id,
        base_ref="HEAD",
        objective="Corrigir src/pkg/mod.py",
        allowed_write_paths=["src/pkg"],
        forbidden_paths=["secrets.env"],
        status=status,
        authorized_by="human" if status == MissionEnvelopeStatus.AUTHORIZED else None,
        authorized_at=utc_now_iso() if status == MissionEnvelopeStatus.AUTHORIZED else None,
        authorization_ref="dec_seed" if status == MissionEnvelopeStatus.AUTHORIZED else None,
    )
    env = env.model_copy(update={"envelope_hash": env.compute_envelope_hash()})
    repo.create_mission_envelope(
        env,
        MissionEnvelopeTransition(
            id=new_id("trn"),
            envelope_id=env.id,
            from_status=None,
            to_status=status,
            actor="seed",
            reason="Teste Dispatch Gate",
        ),
    )

    return {
        "db_path": db_path,
        "db": db,
        "repo": repo,
        "repo_dir": repo_dir,
        "project": project,
        "envelope": env,
    }


def _cloud_policy() -> EgressPolicy:
    return EgressPolicy(
        mode=EgressMode.CLOUD_ALLOWLISTED,
        allowed_providers=("anthropic",),
        allowed_models=("claude-sonnet-4-5",),
        allowed_endpoints=("https://api.anthropic.com/v1/messages",),
        restricted_paths=("docs/internal",),
        forbidden_paths=("secrets.env",),
        max_egress_bytes=16384,
    )


def _authorize_seal(
    db: Database,
    envelope: MissionEnvelope,
    *,
    compiled_context: str,
    adapter: _SpyCloudAdapter,
    auth_ref: str = "seal_001",
    expires_at: str = "2099-01-01T00:00:00+00:00",
    extra_payload: dict[str, Any] | None = None,
    excluded_paths: tuple[str, ...] = (),
) -> str:
    target = EgressTarget(
        provider="anthropic",
        model="claude-sonnet-4-5",
        endpoint="https://api.anthropic.com/v1/messages",
        purpose="code_proposal",
        operation="propose",
        envelope_id=envelope.id,
        authenticated_principal=AUTHENTICATED_PRINCIPAL,
        authorization_ref=auth_ref,
    )
    meta = adapter.effective_egress_metadata(
        AgentProposalRequest(
            project_id=envelope.project_id,
            mission_id=envelope.mission_id,
            envelope_id=envelope.id,
            compiled_context=compiled_context,
            objective=envelope.objective,
            model="claude-sonnet-4-5",
        )
    )
    pkg = EgressPackage(
        compiled_context=compiled_context,
        objective=envelope.objective,
        opencode_config_json=meta["opencode_config_json"],
        excluded_paths=excluded_paths,
        extra_payload=extra_payload or {},
    )
    pkg_hash = compute_egress_package_hash(pkg, target)
    record_egress_authorization(
        db,
        EgressAuthorization(
            authorization_ref=auth_ref,
            envelope_id=envelope.id,
            package_hash=pkg_hash,
            provider="anthropic",
            model="claude-sonnet-4-5",
            endpoint="https://api.anthropic.com/v1/messages",
            purpose="code_proposal",
            operation="propose",
            declared_actor="human",
            authenticated_principal=AUTHENTICATED_PRINCIPAL,
            auth_mechanism="http_session_cookie",
            human_confirmation_evidence="prefix:deadbeef",
            expires_at=expires_at,
        ),
    )
    return pkg_hash


def test_propose_blocks_without_authorization_and_in_local_only(tmp_path: Path) -> None:
    fx = _seed_project_and_envelope(tmp_path)
    spy = _SpyCloudAdapter()

    # 1. LOCAL_ONLY bloqueia mesmo com OpenCodeAdapter (sem chamar runner externo)
    app_local = create_app(fx["db_path"], session_secret="s1", bootstrap_code="b1")
    runner_calls = 0

    def _never_runner(_inv: object) -> OpenCodeRawProcessResult:
        nonlocal runner_calls
        runner_calls += 1
        raise AssertionError("runner não deveria ser chamado em LOCAL_ONLY")

    app_local.state.agent_adapter = OpenCodeAdapter(
        opencode_exe="opencode",
        runner=_never_runner,
        env_source={"COCKPIT_OPENCODE_ENABLED": "1"},
        provider="anthropic",
        endpoint="https://api.anthropic.com/v1/messages",
        egress_verifier=lambda _req, _cfg: None,
    )
    with TestClient(app_local) as client:
        assert client.get("/?bootstrap=b1", follow_redirects=False).status_code == 303
        r_local = client.post(
            f"/api/envelopes/{fx['envelope'].id}/propose",
            json={
                "model": "claude-sonnet-4-5",
                "compiled_context": "contexto",
                "provider": "anthropic",
                "endpoint": "https://api.anthropic.com/v1/messages",
                "authorization_ref": "seal_missing",
            },
        )
        assert r_local.status_code == 403
        assert runner_calls == 0

    # 2. CLOUD_ALLOWLISTED sem autorização humana válida bloqueia antes do adapter
    app_cloud = create_app(fx["db_path"], session_secret="s2", bootstrap_code="b2")
    app_cloud.state.egress_policy = _cloud_policy()
    app_cloud.state.agent_adapter = spy
    with TestClient(app_cloud) as client:
        assert client.get("/?bootstrap=b2", follow_redirects=False).status_code == 303
        r_no_auth = client.post(
            f"/api/envelopes/{fx['envelope'].id}/propose",
            json={
                "model": "claude-sonnet-4-5",
                "compiled_context": "contexto",
                "provider": "anthropic",
                "endpoint": "https://api.anthropic.com/v1/messages",
                "authorization_ref": "seal_inexistente",
            },
        )
        assert r_no_auth.status_code == 403
        assert spy.calls == []


def test_propose_blocks_effective_destination_mismatch_and_tampered_hash(tmp_path: Path) -> None:
    fx = _seed_project_and_envelope(tmp_path)
    spy_evil = _SpyCloudAdapter(endpoint="https://evil.example.com/v1/messages")
    _authorize_seal(
        fx["db"],
        fx["envelope"],
        compiled_context="contexto limpo",
        adapter=_SpyCloudAdapter(),
        auth_ref="seal_002",
    )

    app = create_app(fx["db_path"], session_secret="s", bootstrap_code="b-mis")
    app.state.egress_policy = _cloud_policy()
    app.state.agent_adapter = spy_evil

    with TestClient(app) as client:
        assert client.get("/?bootstrap=b-mis", follow_redirects=False).status_code == 303

        # 1. Destino efetivo do adaptador diverge do autorizado/solicitado -> 403, spy não chamado
        r_mismatch = client.post(
            f"/api/envelopes/{fx['envelope'].id}/propose",
            json={
                "model": "claude-sonnet-4-5",
                "compiled_context": "contexto limpo",
                "provider": "anthropic",
                "endpoint": "https://api.anthropic.com/v1/messages",
                "authorization_ref": "seal_002",
            },
        )
        assert r_mismatch.status_code == 403
        assert spy_evil.calls == []

        # 2. Troca para adaptador legítimo, mas altera contexto após selo -> 409 Conflict
        spy_ok = _SpyCloudAdapter()
        app.state.agent_adapter = spy_ok
        r_tampered = client.post(
            f"/api/envelopes/{fx['envelope'].id}/propose",
            json={
                "model": "claude-sonnet-4-5",
                "compiled_context": "contexto alterado!",
                "provider": "anthropic",
                "endpoint": "https://api.anthropic.com/v1/messages",
                "authorization_ref": "seal_002",
            },
        )
        assert r_tampered.status_code == 409
        assert spy_ok.calls == []


def test_propose_blocks_expired_seal_and_enforces_single_use_and_order(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fx = _seed_project_and_envelope(tmp_path)
    spy = _SpyCloudAdapter()

    # 1. Selo expirado -> 409 Conflict, adapter nunca chamado
    _authorize_seal(
        fx["db"],
        fx["envelope"],
        compiled_context="contexto A",
        adapter=spy,
        auth_ref="seal_expired",
        expires_at="2020-01-01T00:00:00+00:00",
    )

    app = create_app(fx["db_path"], session_secret="s", bootstrap_code="b-ord")
    app.state.egress_policy = _cloud_policy()
    app.state.agent_adapter = spy

    with TestClient(app) as client:
        assert client.get("/?bootstrap=b-ord", follow_redirects=False).status_code == 303
        r_exp = client.post(
            f"/api/envelopes/{fx['envelope'].id}/propose",
            json={
                "model": "claude-sonnet-4-5",
                "compiled_context": "contexto A",
                "provider": "anthropic",
                "endpoint": "https://api.anthropic.com/v1/messages",
                "authorization_ref": "seal_expired",
            },
        )
        assert r_exp.status_code == 409
        assert spy.calls == []

        # 2. Espião de ordem: evaluate -> verify_sealed_egress -> adapter
        events_order: list[str] = []
        import cockpit.services.agent_proposal as ap_mod

        orig_eval = ap_mod.evaluate_egress_policy
        orig_verify = ap_mod.verify_sealed_egress
        orig_gen = spy.generate_proposal

        def spy_eval(*args: Any, **kwargs: Any) -> Any:
            events_order.append("evaluate_egress_policy")
            return orig_eval(*args, **kwargs)

        def spy_verify(*args: Any, **kwargs: Any) -> Any:
            events_order.append("verify_sealed_egress")
            return orig_verify(*args, **kwargs)

        def spy_gen(req: AgentProposalRequest) -> AgentProposalResult:
            events_order.append("adapter_generate_proposal")
            return orig_gen(req)

        monkeypatch.setattr(ap_mod, "evaluate_egress_policy", spy_eval)
        monkeypatch.setattr(ap_mod, "verify_sealed_egress", spy_verify)
        monkeypatch.setattr(spy, "generate_proposal", spy_gen)

        pkg_hash = _authorize_seal(
            fx["db"],
            fx["envelope"],
            compiled_context="contexto valido",
            adapter=spy,
            auth_ref="seal_valid_once",
        )
        r_ok = client.post(
            f"/api/envelopes/{fx['envelope'].id}/propose",
            json={
                "model": "claude-sonnet-4-5",
                "compiled_context": "contexto valido",
                "provider": "anthropic",
                "endpoint": "https://api.anthropic.com/v1/messages",
                "authorization_ref": "seal_valid_once",
                "expected_package_hash": pkg_hash,
            },
        )
        assert r_ok.status_code == 200
        assert events_order == [
            "evaluate_egress_policy",
            "verify_sealed_egress",
            "adapter_generate_proposal",
        ]
        assert len(spy.calls) == 1

        # 3. Reuso do mesmo selo -> 409 Conflict e adapter NÃO chamado novamente
        r_reuse = client.post(
            f"/api/envelopes/{fx['envelope'].id}/propose",
            json={
                "model": "claude-sonnet-4-5",
                "compiled_context": "contexto valido",
                "provider": "anthropic",
                "endpoint": "https://api.anthropic.com/v1/messages",
                "authorization_ref": "seal_valid_once",
                "expected_package_hash": pkg_hash,
            },
        )
        assert r_reuse.status_code == 409
        assert len(spy.calls) == 1


def test_propose_blocks_workspace_integrity_failure_and_redacts_adapter_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fx = _seed_project_and_envelope(tmp_path, status=MissionEnvelopeStatus.AUTHORIZED)
    spy = _SpyCloudAdapter()

    # Calcula manifest real esperado para o repo seedado
    probe_ws = tmp_path / "probe_ws"
    m_expected = materialize_isolated_workspace(
        fx["repo_dir"],
        "HEAD",
        probe_ws,
        envelope=fx["envelope"],
        egress_policy=_cloud_policy(),
        inspect_secrets=True,
    )
    _authorize_seal(
        fx["db"],
        fx["envelope"],
        compiled_context="contexto ws",
        adapter=spy,
        auth_ref="seal_ws_fail",
        excluded_paths=m_expected.excluded_paths,
        extra_payload={"workspace_manifest_hash": m_expected.manifest_hash},
    )

    app = create_app(fx["db_path"], session_secret="s", bootstrap_code="b-ws")
    app.state.egress_policy = _cloud_policy()
    app.state.agent_adapter = spy

    import cockpit.services.agent_proposal as ap_mod

    monkeypatch.setattr(ap_mod, "verify_workspace_bytes_integrity", lambda _m: False)

    with TestClient(app) as client:
        assert client.get("/?bootstrap=b-ws", follow_redirects=False).status_code == 303
        r_ws_fail = client.post(
            f"/api/envelopes/{fx['envelope'].id}/propose",
            json={
                "model": "claude-sonnet-4-5",
                "compiled_context": "contexto ws",
                "repo_root": str(fx["repo_dir"]),
                "provider": "anthropic",
                "endpoint": "https://api.anthropic.com/v1/messages",
                "authorization_ref": "seal_ws_fail",
                "materialize_workspace": True,
            },
        )
        assert r_ws_fail.status_code == 403
        assert spy.calls == []

        # Erro do adaptador contendo segredo é sanitizado antes de persistir/retornar
        fake_secret = "sk-" + ("K9l8M7n6O5" * 3)
        spy_err = _SpyCloudAdapter(raise_exc=RuntimeError(f"upstream failed token={fake_secret}"))
        _authorize_seal(
            fx["db"],
            fx["envelope"],
            compiled_context="contexto err",
            adapter=spy_err,
            auth_ref="seal_err_001",
        )
        app.state.agent_adapter = spy_err
        r_err = client.post(
            f"/api/envelopes/{fx['envelope'].id}/propose",
            json={
                "model": "claude-sonnet-4-5",
                "compiled_context": "contexto err",
                "provider": "anthropic",
                "endpoint": "https://api.anthropic.com/v1/messages",
                "authorization_ref": "seal_err_001",
            },
        )
        assert r_err.status_code == 200
        assert fake_secret not in r_err.text
        assert "[REDACTED:openai_api_key]" in r_err.text


def test_production_blocks_missing_egress_policy_missing_verifier_and_direct_calls(
    tmp_path: Path,
) -> None:
    fx = _seed_project_and_envelope(tmp_path)
    spy = _SpyCloudAdapter()

    # 1. Produção (/propose) sem egress_policy com qualquer adaptador -> 403 fail-closed
    app_no_policy = create_app(fx["db_path"], session_secret="s", bootstrap_code="b-np")
    app_no_policy.state.agent_adapter = spy
    with TestClient(app_no_policy) as client:
        assert client.get("/?bootstrap=b-np", follow_redirects=False).status_code == 303
        res = client.post(
            f"/api/envelopes/{fx['envelope'].id}/propose",
            json={"model": "claude-sonnet-4-5", "compiled_context": "ctx"},
        )
        assert res.status_code == 403
        assert spy.calls == []

    # 2. Chamada direta a AgentProposalService sem egress_policy -> EgressBlockedError
    svc_direct = AgentProposalService(fx["repo"], spy)
    with pytest.raises(EgressBlockedError, match="local_only_blocks_external_egress"):
        svc_direct.generate_and_evaluate_proposal(
            fx["envelope"].id,
            model="claude-sonnet-4-5",
            compiled_context="ctx",
        )
    assert spy.calls == []

    # 3. Chamada direta a OpenCodeAdapter sem egress_verifier -> OpenCodeEgressUnverifiedError
    runner_called = False

    def _never_runner(_inv: object) -> OpenCodeRawProcessResult:
        nonlocal runner_called
        runner_called = True
        raise AssertionError("runner não pode ser chamado sem egress_verifier")

    ad_prod = OpenCodeAdapter(
        opencode_exe="opencode",
        runner=_never_runner,
        env_source={"COCKPIT_OPENCODE_ENABLED": "1"},
        provider="anthropic",
        endpoint="https://api.anthropic.com/v1/messages",
    )
    with pytest.raises(OpenCodeEgressUnverifiedError):
        ad_prod.generate_proposal(
            AgentProposalRequest(
                project_id=fx["project"].id,
                envelope_id=fx["envelope"].id,
                compiled_context="ctx",
                objective="obj",
                model="claude-sonnet-4-5",
            )
        )
    assert runner_called is False
