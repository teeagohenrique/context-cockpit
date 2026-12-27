"""Testes E2E reais e contratuais da fiação R5 (PackageFormat.V2, composition root e ponteiros)."""

from __future__ import annotations

import ast
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import anyio
import pytest
from mcp.client.session import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client
from mcp.server import InitializationOptions
from mcp.shared.memory import create_client_server_memory_streams
from mcp.types import ServerCapabilities

from cockpit.access.credentials import CredentialStore
from cockpit.access.models import AccessPurpose
from cockpit.domain.enums import (
    ContextItemType,
    ExternalCandidateType,
    LifecycleState,
    PackageFormat,
    PointerResolutionStatus,
    RouteType,
    ServiceStatus,
    VerificationState,
)
from cockpit.domain.models import (
    ContextItem,
    Decision,
    ExternalContextCandidate,
    Project,
    RecoverablePointer,
    Stage,
)
from cockpit.domain.security import compute_content_hash
from cockpit.mcp.server import create_mcp_server
from cockpit.mcp_entrypoint import create_wired_mcp_server
from cockpit.repositories.database import Database
from cockpit.repositories.store import CockpitRepository
from cockpit.retrieval.ast_retriever import (
    RetrievalLimits,
    RetrievalScope,
    retrieve_python_ast_context,
)
from cockpit.retrieval.pointer_resolver import resolve_external_pointer_for_access
from cockpit.retrieval.task_signals import TaskSignals
from cockpit.services.compiler import ContextCompiler
from cockpit.services.governance import GovernanceService
from cockpit.services.mission_envelope import MissionEnvelopeService
from cockpit.services.workspace_isolation import TRUSTED_TCB_PATHS


def _init_git_repo(repo_dir: Path) -> str:
    for cmd in (
        ["git", "init"],
        ["git", "config", "core.autocrlf", "false"],
        ["git", "config", "user.email", "r5@cockpit.local"],
        ["git", "config", "user.name", "Cockpit R5"],
        ["git", "add", "."],
        ["git", "commit", "-m", "init"],
    ):
        subprocess.run(cmd, cwd=repo_dir, check=True, capture_output=True)
    return subprocess.check_output(
        ["git", "rev-parse", "HEAD"], cwd=repo_dir, text=True
    ).strip()


def _call_mcp_tool(server: Any, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    options = InitializationOptions(
        server_name="cockpit-ga",
        server_version="1.0.0",
        capabilities=ServerCapabilities(tools={}),
    )

    async def _invoke() -> dict[str, Any]:
        async with (
            create_client_server_memory_streams() as (client_streams, server_streams),
            anyio.create_task_group() as tg,
        ):
            tg.start_soon(
                lambda: server.run(
                    read_stream=server_streams[0],
                    write_stream=server_streams[1],
                    initialization_options=options,
                    raise_exceptions=False,
                )
            )
            async with ClientSession(*client_streams) as session:
                await session.initialize()
                result = await session.call_tool(name, arguments)
            tg.cancel_scope.cancel()
        return json.loads(result.content[0].text)

    return anyio.run(_invoke)


def _call_mcp_stdio(
    db_path: Path, raw_token: str, name: str, arguments: dict[str, Any]
) -> dict[str, Any]:
    src_dir = str(Path(__file__).resolve().parents[1] / "src")
    env = {
        **os.environ,
        "COCKPIT_DB_PATH": str(db_path),
        "COCKPIT_MCP_TOKEN": raw_token,
        "PYTHONPATH": src_dir,
    }
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "cockpit.mcp_entrypoint"],
        env=env,
    )

    async def _invoke() -> dict[str, Any]:
        async with (
            stdio_client(params) as (read_stream, write_stream),
            ClientSession(read_stream, write_stream) as session,
        ):
            await session.initialize()
            result = await session.call_tool(name, arguments)
        return json.loads(result.content[0].text)

    return anyio.run(_invoke)


def _setup_project_and_stage(
    db: Database,
    source_root: Path,
) -> tuple[CockpitRepository, Project, Stage, ContextItem, ContextItem, Decision]:
    repo = CockpitRepository(db)
    project = repo.create_project(
        Project(
            name="R5 E2E",
            north_star="Fiação v2 governada",
            source_root=str(source_root),
        )
    )
    stage = repo.create_stage(
        Stage(project_id=project.id, title="Stage R5", objective="Resolver ponteiros", scope=["src"])
    )
    item_req = repo.create_context_item(
        ContextItem(
            project_id=project.id,
            stage_id=stage.id,
            item_type=ContextItemType.CONSTRAINT,
            title="Regra obrigatória",
            payload={"rule": "mandatory"},
            lifecycle_state=LifecycleState.APPROVED,
            mandatory=True,
        )
    )
    item_opt = repo.create_context_item(
        ContextItem(
            project_id=project.id,
            stage_id=stage.id,
            item_type=ContextItemType.NARRATIVE_SUMMARY,
            title="Resumo opcional omitido",
            payload={"detail": "D " * 180},
            lifecycle_state=LifecycleState.APPROVED,
            verification_state=VerificationState.VERIFIED,
            mandatory=False,
        )
    )
    dec_auth = repo.create_decision(
        Decision(
            project_id=project.id,
            stage_id=stage.id,
            statement="Autorizar leitura controlada em src",
            rationale="Governança R5",
            lifecycle_state=LifecycleState.APPROVED,
            verification_state=VerificationState.VERIFIED,
            author="human",
            approved_at="2026-12-26T00:00:00Z",
        )
    )
    return repo, project, stage, item_req, item_opt, dec_auth


def test_r5_e2e_institutional_and_external_pointer_recovery_via_mcp(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo_dir = tmp_path / "repo"
    (repo_dir / "src" / "restricted").mkdir(parents=True)
    ok_file = repo_dir / "src" / "helper.py"
    ok_file.write_text(
        "def helper_ok(x: int) -> int:\n" + ("    x += 0\n" * 120) + "    return x + 1\n",
        encoding="utf-8",
        newline="\n",
    )
    secret_file = repo_dir / "src" / "secret_mod.py"
    secret_file.write_text(
        "def load_secret() -> str:\n" + ("    _pad = 1\n" * 120) + "    return 'clean'\n",
        encoding="utf-8",
        newline="\n",
    )
    leaked_tok = "ghp_" + ("S" * 36)
    secret_live = repo_dir / "src" / "secret_live.py"
    secret_live.write_text(
        f"def load_live_secret() -> str:\n    return '{leaked_tok}'\n",
        encoding="utf-8",
        newline="\n",
    )
    restricted_file = repo_dir / "src" / "restricted" / "hidden.py"
    restricted_file.write_text(
        "def hidden_fn() -> str:\n" + ("    _x = 1\n" * 120) + "    return 'nope'\n",
        encoding="utf-8",
        newline="\n",
    )
    head_sha = _init_git_repo(repo_dir)

    db_path = tmp_path / "r5_e2e.db"
    db = Database(db_path)
    repo, project, stage, _item_req, item_opt, dec_auth = _setup_project_and_stage(db, repo_dir)

    # 1) Ponteiro institucional excluído por orçamento sem external_candidates (package_format=V2)
    base = ContextCompiler(repo).compile_route(
        stage.id, RouteType.FOCUS, 4000, package_format=PackageFormat.V2
    )
    tight_budget = base.fixed_tokens + base.required_tokens + 120
    gov = GovernanceService(repo)
    inst_approval = gov.approve_and_freeze_package(
        stage_id=stage.id,
        route=RouteType.FOCUS,
        budget_limit=tight_budget,
        rationale="Aprovação v2 institucional",
        package_format=PackageFormat.V2,
        idempotency_key="r5-inst-v2",
    )
    assert inst_approval.status == ServiceStatus.OK
    inst_pkg = inst_approval.data
    assert inst_pkg is not None
    assert any(
        p["entity_id"] == item_opt.id
        for p in inst_pkg.snapshot.get("recoverable_pointers", [])
    )

    creds = CredentialStore(db)
    raw_token = CredentialStore.generate_opaque_token()
    creds.issue_credential(
        raw_token=raw_token,
        client_id_institutional="client_r5_inst",
        allowed_projects=[project.id],
        allowed_purposes=[AccessPurpose.CONTEXT_POINTER_RESOLVE.value],
        allowed_tools=["resolve_context_pointer"],
    )

    # Servidor padrão (sem resolver externo, como no MissionExecutorService): resolve institucional
    monkeypatch.setenv("COCKPIT_DB_PATH", str(db_path))
    monkeypatch.setenv("COCKPIT_MCP_TOKEN", raw_token)
    default_server = create_mcp_server()
    inst_mcp_res = _call_mcp_tool(
        default_server,
        "resolve_context_pointer",
        {
            "project_id": project.id,
            "package_id": inst_pkg.id,
            "entity_id": item_opt.id,
            "request_id": "req_r5_inst",
        },
    )
    assert inst_mcp_res["allowed"] is True
    assert inst_mcp_res["data"]["status"] == PointerResolutionStatus.RESOLVED_CURRENT.value
    assert "D D D" in inst_mcp_res["data"]["content"]

    # 2) Recuperação AST real (inclui helper.py, secret_mod.py e restricted/hidden.py sob escopo amplo)
    ast_rep = retrieve_python_ast_context(
        repo_root=repo_dir,
        signals=TaskSignals(
            explicit_paths=("src/helper.py", "src/secret_mod.py", "src/restricted/hidden.py"),
            symbol_names=("helper_ok", "load_secret", "hidden_fn"),
        ),
        scope=RetrievalScope(allowed_read_paths=("src",)),
        limits=RetrievalLimits(max_files=8, max_symbols=8, max_total_tokens=2000),
    )
    assert len(ast_rep.candidates) == 3

    # Comprovar que ast_retriever já bloqueia secret_live.py na coleta
    ast_sec_rep = retrieve_python_ast_context(
        repo_root=repo_dir,
        signals=TaskSignals(explicit_paths=("src/secret_live.py",), symbol_names=("load_live_secret",)),
        scope=RetrievalScope(allowed_read_paths=("src",)),
    )
    assert ast_sec_rep.candidates == ()
    assert any(s.reason_code == "SKIPPED_SECRET_DETECTED" for s in ast_sec_rep.skipped)

    # Arquivo real em disco com segredo: bloqueado já na aprovação mesmo quando seria excluído por orçamento
    secret_live_text = secret_live.read_text(encoding="utf-8")
    secret_cand = ExternalContextCandidate(
        candidate_id="ast:secret_live",
        entity_type=ExternalCandidateType.CODE_SYMBOL,
        locator="src/secret_live.py:1-2#load_live_secret",
        origin="ast_retriever",
        content=secret_live_text.strip(),
        estimated_tokens=800,
        content_hash=compute_content_hash(secret_live_text.strip()),
        file_hash=compute_content_hash(secret_live_text),
        commit_sha=head_sha,
        untrusted=True,
    )
    with pytest.raises(ValueError, match="segredo"):
        gov.approve_and_freeze_package(
            stage_id=stage.id,
            route=RouteType.FOCUS,
            budget_limit=tight_budget + 260,
            rationale="Deve rejeitar segredo antes do congelamento",
            external_candidates=(*ast_rep.candidates, secret_cand),
            package_format=PackageFormat.V2,
            idempotency_key="r5-ext-secret-blocked",
        )

    ext_approval = gov.approve_and_freeze_package(
        stage_id=stage.id,
        route=RouteType.FOCUS,
        budget_limit=tight_budget + 260,
        rationale="Aprovação v2 com evidências externas",
        external_candidates=ast_rep.candidates,
        package_format=PackageFormat.V2,
        idempotency_key="r5-ext-v2",
    )
    assert ext_approval.status == ServiceStatus.OK
    ext_pkg = ext_approval.data
    assert ext_pkg is not None

    ext_ptrs = {
        p["locator"]: p
        for p in ext_pkg.snapshot.get("recoverable_pointers", [])
        if p["entity_type"] == "external_evidence"
    }
    assert len(ext_ptrs) == 3

    # MissionEnvelope mais restrito que o escopo do estágio (bloqueia src/restricted)
    env_svc = MissionEnvelopeService(repo)
    env = env_svc.create_envelope(
        project_id=project.id,
        goal_id="goal_r5",
        objective="Resolver ponteiros externos",
        base_ref="HEAD",
        package_id=ext_pkg.id,
        context_hash=ext_pkg.content_hash,
        allowed_read_paths=["src"],
        forbidden_paths=["src/restricted"],
        acceptance_criteria=["ok"],
    )
    env = env_svc.validate_envelope(env.id)
    env = env_svc.authorize_envelope(env.id, authorization_ref=dec_auth.id, authorized_by="human")

    helper_ptr = next(p for loc, p in ext_ptrs.items() if loc.startswith("src/helper.py:"))
    forb_ptr = next(p for loc, p in ext_ptrs.items() if loc.startswith("src/restricted/hidden.py:"))

    # Servidor padrão (sem resolver externo) nega external_evidence fail-closed
    monkeypatch.setenv("COCKPIT_DB_PATH", str(db_path))
    monkeypatch.setenv("COCKPIT_MCP_TOKEN", raw_token)
    unwired_server = create_mcp_server()
    unwired_denied = _call_mcp_tool(
        unwired_server,
        "resolve_context_pointer",
        {
            "project_id": project.id,
            "package_id": ext_pkg.id,
            "entity_id": helper_ptr["entity_id"],
            "envelope_id": env.id,
            "request_id": "req_r5_unwired",
        },
    )
    assert unwired_denied["allowed"] is False
    assert unwired_denied["reason_code"] == PointerResolutionStatus.DENIED_OR_NOT_FOUND.value

    # Servidor wired via composition root externo (cockpit.mcp_entrypoint)
    monkeypatch.setenv("COCKPIT_DB_PATH", str(db_path))
    monkeypatch.setenv("COCKPIT_MCP_TOKEN", raw_token)
    wired_server = create_wired_mcp_server()

    # 2a) Ponteiro externo válido -> RESOLVED_CURRENT
    ok_res = _call_mcp_tool(
        wired_server,
        "resolve_context_pointer",
        {
            "project_id": project.id,
            "package_id": ext_pkg.id,
            "entity_id": helper_ptr["entity_id"],
            "envelope_id": env.id,
            "request_id": "req_r5_ext_ok",
        },
    )
    assert ok_res["allowed"] is True
    assert ok_res["data"]["status"] == PointerResolutionStatus.RESOLVED_CURRENT.value
    assert ok_res["data"]["untrusted"] is True
    assert "def helper_ok" in ok_res["data"]["content"]

    # 2b) Ponteiro em forbidden_paths -> negado fail-closed
    forb_res = _call_mcp_tool(
        wired_server,
        "resolve_context_pointer",
        {
            "project_id": project.id,
            "package_id": ext_pkg.id,
            "entity_id": forb_ptr["entity_id"],
            "envelope_id": env.id,
            "request_id": "req_r5_ext_forb",
        },
    )
    assert forb_res["allowed"] is False
    assert forb_res["reason_code"] == PointerResolutionStatus.DENIED_OR_NOT_FOUND.value

    # 2c) ID forjado (ausente do snapshot) -> negado fail-closed
    forged_res = _call_mcp_tool(
        wired_server,
        "resolve_context_pointer",
        {
            "project_id": project.id,
            "package_id": ext_pkg.id,
            "entity_id": "ast:forged_999",
            "envelope_id": env.id,
            "request_id": "req_r5_forged",
        },
    )
    assert forged_res["allowed"] is False
    assert forged_res["reason_code"] == PointerResolutionStatus.DENIED_OR_NOT_FOUND.value

    # 2d) Arquivo externo editado em disco -> RESOLVED_STALE sem conteúdo
    ok_file.write_text(
        "def helper_ok(x: int) -> int:\n    return x + 999\n",
        encoding="utf-8",
        newline="\n",
    )
    stale_res = _call_mcp_tool(
        wired_server,
        "resolve_context_pointer",
        {
            "project_id": project.id,
            "package_id": ext_pkg.id,
            "entity_id": helper_ptr["entity_id"],
            "envelope_id": env.id,
            "request_id": "req_r5_ext_stale",
        },
    )
    assert stale_res["allowed"] is True
    assert stale_res["data"]["status"] == PointerResolutionStatus.RESOLVED_STALE.value
    assert stale_res["data"]["content"] is None
    assert leaked_tok not in json.dumps(stale_res)


def test_r5_stdio_subprocess_mcp_entrypoint_e2e(tmp_path: Path) -> None:
    repo_dir = tmp_path / "repo_stdio"
    (repo_dir / "src").mkdir(parents=True)
    mod_file = repo_dir / "src" / "stdio_mod.py"
    mod_file.write_text(
        "def stdio_fn() -> int:\n" + ("    _y = 1\n" * 120) + "    return 77\n",
        encoding="utf-8",
        newline="\n",
    )
    _init_git_repo(repo_dir)

    db_path = tmp_path / "r5_stdio.db"
    db = Database(db_path)
    repo, project, stage, _item_req, _item_opt, dec_auth = _setup_project_and_stage(db, repo_dir)

    ast_rep = retrieve_python_ast_context(
        repo_root=repo_dir,
        signals=TaskSignals(explicit_paths=("src/stdio_mod.py",), symbol_names=("stdio_fn",)),
        scope=RetrievalScope(allowed_read_paths=("src",)),
    )
    assert len(ast_rep.candidates) == 1

    base = ContextCompiler(repo).compile_route(
        stage.id, RouteType.FOCUS, 4000, package_format=PackageFormat.V2
    )
    tight = base.fixed_tokens + base.required_tokens + 200
    gov = GovernanceService(repo)
    app = gov.approve_and_freeze_package(
        stage_id=stage.id,
        route=RouteType.FOCUS,
        budget_limit=tight,
        rationale="Aprovação stdio",
        external_candidates=ast_rep.candidates,
        package_format=PackageFormat.V2,
        idempotency_key="r5-stdio-v2",
    )
    assert app.status == ServiceStatus.OK
    pkg = app.data
    assert pkg is not None
    ext_ptr = next(
        p for p in pkg.snapshot["recoverable_pointers"] if p["entity_type"] == "external_evidence"
    )

    env_svc = MissionEnvelopeService(repo)
    env = env_svc.create_envelope(
        project_id=project.id,
        goal_id="goal_stdio",
        objective="Stdio E2E",
        base_ref="HEAD",
        package_id=pkg.id,
        context_hash=pkg.content_hash,
        allowed_read_paths=["src"],
        forbidden_paths=[],
        acceptance_criteria=["ok"],
    )
    env = env_svc.validate_envelope(env.id)
    env = env_svc.authorize_envelope(env.id, authorization_ref=dec_auth.id, authorized_by="human")

    creds = CredentialStore(db)
    raw_token = CredentialStore.generate_opaque_token()
    creds.issue_credential(
        raw_token=raw_token,
        client_id_institutional="client_r5_stdio",
        allowed_projects=[project.id],
        allowed_purposes=[AccessPurpose.CONTEXT_POINTER_RESOLVE.value],
        allowed_tools=["resolve_context_pointer"],
    )

    ok_res = _call_mcp_stdio(
        db_path,
        raw_token,
        "resolve_context_pointer",
        {
            "project_id": project.id,
            "package_id": pkg.id,
            "entity_id": ext_ptr["entity_id"],
            "envelope_id": env.id,
            "request_id": "req_stdio_ok",
        },
    )
    assert ok_res["allowed"] is True
    assert ok_res["data"]["status"] == PointerResolutionStatus.RESOLVED_CURRENT.value
    assert "def stdio_fn" in ok_res["data"]["content"]

    forged_res = _call_mcp_stdio(
        db_path,
        raw_token,
        "resolve_context_pointer",
        {
            "project_id": project.id,
            "package_id": pkg.id,
            "entity_id": "ast:forged_stdio",
            "envelope_id": env.id,
            "request_id": "req_stdio_forged",
        },
    )
    assert forged_res["allowed"] is False
    assert forged_res["reason_code"] == PointerResolutionStatus.DENIED_OR_NOT_FOUND.value


def test_r5_approve_rejects_unverified_or_forged_external_candidates(tmp_path: Path) -> None:
    repo_dir = tmp_path / "repo_m1"
    (repo_dir / "src").mkdir(parents=True)
    target_file = repo_dir / "src" / "real.py"
    real_text = "def real_fn():\n    return 1\n"
    target_file.write_text(real_text, encoding="utf-8", newline="\n")
    real_content = "def real_fn():\n    return 1"
    real_file_hash = compute_content_hash(real_text)

    db = Database(tmp_path / "r5_m1.db")
    repo, _project, stage, _item_req, _item_opt, _dec_auth = _setup_project_and_stage(db, repo_dir)
    gov = GovernanceService(repo)

    # 1) Arquivo inexistente em project.source_root
    missing_cand = ExternalContextCandidate(
        candidate_id="ast:missing",
        entity_type=ExternalCandidateType.CODE_SYMBOL,
        locator="src/missing.py:1-2#fn",
        origin="ast_retriever",
        content=real_content,
        estimated_tokens=8,
        content_hash=compute_content_hash(real_content),
        file_hash=real_file_hash,
        untrusted=True,
    )
    with pytest.raises(ValueError, match="source_root"):
        gov.approve_and_freeze_package(
            stage_id=stage.id,
            route=RouteType.FOCUS,
            budget_limit=4000,
            rationale="M1 missing",
            external_candidates=(missing_cand,),
            package_format=PackageFormat.V2,
        )

    # 2) file_hash ausente (None) ou divergente do disco
    no_file_hash_cand = ExternalContextCandidate(
        candidate_id="ast:no_fh",
        entity_type=ExternalCandidateType.CODE_SYMBOL,
        locator="src/real.py:1-2#real_fn",
        origin="ast_retriever",
        content=real_content,
        estimated_tokens=8,
        content_hash=compute_content_hash(real_content),
        file_hash=None,
        untrusted=True,
    )
    with pytest.raises(ValueError, match="file_hash"):
        gov.approve_and_freeze_package(
            stage_id=stage.id,
            route=RouteType.FOCUS,
            budget_limit=4000,
            rationale="M1 no file_hash",
            external_candidates=(no_file_hash_cand,),
            package_format=PackageFormat.V2,
        )

    bad_file_hash_cand = ExternalContextCandidate(
        candidate_id="ast:bad_fh",
        entity_type=ExternalCandidateType.CODE_SYMBOL,
        locator="src/real.py:1-2#real_fn",
        origin="ast_retriever",
        content=real_content,
        estimated_tokens=8,
        content_hash=compute_content_hash(real_content),
        file_hash="sha256:" + ("0" * 64),
        untrusted=True,
    )
    with pytest.raises(ValueError, match="file_hash"):
        gov.approve_and_freeze_package(
            stage_id=stage.id,
            route=RouteType.FOCUS,
            budget_limit=4000,
            rationale="M1 bad file_hash",
            external_candidates=(bad_file_hash_cand,),
            package_format=PackageFormat.V2,
        )

    # 3) content forjado divergente das linhas reais (mesmo com content_hash consistente)
    forged_content = "def forged():\n    return 999"
    forged_cand = ExternalContextCandidate(
        candidate_id="ast:forged_content",
        entity_type=ExternalCandidateType.CODE_SYMBOL,
        locator="src/real.py:1-2#real_fn",
        origin="ast_retriever",
        content=forged_content,
        estimated_tokens=8,
        content_hash=compute_content_hash(forged_content),
        file_hash=real_file_hash,
        untrusted=True,
    )
    with pytest.raises(ValueError, match="diverge"):
        gov.approve_and_freeze_package(
            stage_id=stage.id,
            route=RouteType.FOCUS,
            budget_limit=4000,
            rationale="M1 forged content",
            external_candidates=(forged_cand,),
            package_format=PackageFormat.V2,
        )

    # 4) Path traversal (../) e caminho absoluto
    for bad_locator in ("../outside.py:1-2#fn", "/etc/passwd:1-2#fn"):
        trav_cand = ExternalContextCandidate(
            candidate_id="ast:trav",
            entity_type=ExternalCandidateType.CODE_SYMBOL,
            locator=bad_locator,
            origin="ast_retriever",
            content=real_content,
            estimated_tokens=8,
            content_hash=compute_content_hash(real_content),
            file_hash=real_file_hash,
            untrusted=True,
        )
        with pytest.raises(ValueError):
            gov.approve_and_freeze_package(
                stage_id=stage.id,
                route=RouteType.FOCUS,
                budget_limit=4000,
                rationale="M1 traversal",
                external_candidates=(trav_cand,),
                package_format=PackageFormat.V2,
            )

    # 5) untrusted=False rejeitado fail-closed
    with pytest.raises(ValueError):
        ExternalContextCandidate(
            candidate_id="ast:trusted",
            entity_type=ExternalCandidateType.CODE_SYMBOL,
            locator="src/real.py:1-2#real_fn",
            origin="ast_retriever",
            content=real_content,
            estimated_tokens=8,
            content_hash=compute_content_hash(real_content),
            file_hash=real_file_hash,
            untrusted=False,  # type: ignore[arg-type]
        )


def _make_disk_cand(
    repo_dir: Path,
    rel_path: str,
    text: str,
    *,
    cand_id: str = "ast:sec_test",
    entity_type: ExternalCandidateType = ExternalCandidateType.CODE_SYMBOL,
    origin: str = "ast_retriever",
    locator: str | None = None,
) -> ExternalContextCandidate:
    full = repo_dir / rel_path
    full.parent.mkdir(parents=True, exist_ok=True)
    full.write_text(text, encoding="utf-8", newline="\n")
    content = "\n".join(text.splitlines())
    end_line = max(1, len(text.splitlines()))
    return ExternalContextCandidate(
        candidate_id=cand_id,
        entity_type=entity_type,
        locator=locator or f"{rel_path}:1-{end_line}#item",
        origin=origin,
        content=content,
        estimated_tokens=8,
        content_hash=compute_content_hash(content),
        file_hash=compute_content_hash(text),
        untrusted=True,
    )


def test_r5_approve_blocks_disallowed_types_sensitive_paths_secrets_and_detector_failures(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo_dir = tmp_path / "repo_m6"
    (repo_dir / "src").mkdir(parents=True)
    clean_text = "def ok_fn():\n    return 1\n"
    clean_cand = _make_disk_cand(repo_dir, "src/ok.py", clean_text, cand_id="ast:clean")

    db = Database(tmp_path / "r5_m6.db")
    repo, _project, stage, _item_req, _item_opt, _dec_auth = _setup_project_and_stage(db, repo_dir)
    gov = GovernanceService(repo)

    # 1) FAILURE_DELTA rejeitado na aprovação externa
    fd_cand = _make_disk_cand(
        repo_dir,
        "src/fd.py",
        clean_text,
        cand_id="ast:fd",
        entity_type=ExternalCandidateType.FAILURE_DELTA,
    )
    with pytest.raises(ValueError, match="entity_type"):
        gov.approve_and_freeze_package(
            stage_id=stage.id,
            route=RouteType.FOCUS,
            budget_limit=4000,
            rationale="M6 failure_delta",
            external_candidates=(fd_cand,),
            package_format=PackageFormat.V2,
        )

    # 2) Tipo desconhecido (ValidationError no modelo / ValueError na fronteira)
    with pytest.raises(ValueError):
        ExternalContextCandidate(
            candidate_id="ast:unk",
            entity_type="unknown_type",  # type: ignore[arg-type]
            locator="src/ok.py:1-2#ok_fn",
            origin="ast_retriever",
            content="def ok_fn():\n    return 1",
            estimated_tokens=8,
            content_hash=compute_content_hash("def ok_fn():\n    return 1"),
            file_hash=compute_content_hash(clean_text),
            untrusted=True,
        )

    # 3-8) Caminhos sensíveis (.git, .env, .env.*, chaves, bancos, venv/node_modules/__pycache__, caixa e \)
    sensitive_relpaths = [
        ".git/config",
        ".env",
        ".env.production",
        "certs/server.pem",
        "certs/private.key",
        "certs/bundle.p12",
        "certs/store.pfx",
        "data/app.db",
        "data/app.sqlite",
        "data/app.sqlite3",
        ".venv/lib/site.py",
        "venv/bin/act.py",
        "node_modules/pkg/index.js",
        "src/__pycache__/mod.py",
        ".ENV.LOCAL",
        "SRC/.GIT/HEAD",
    ]
    for idx, relp in enumerate(sensitive_relpaths):
        sc = _make_disk_cand(repo_dir, relp, clean_text, cand_id=f"ast:sens_{idx}")
        with pytest.raises(ValueError, match="sensível"):
            gov.approve_and_freeze_package(
                stage_id=stage.id,
                route=RouteType.FOCUS,
                budget_limit=4000,
                rationale=f"M6 sens {relp}",
                external_candidates=(sc,),
                package_format=PackageFormat.V2,
            )

    # Separador Windows (\) no locator
    win_cand = _make_disk_cand(
        repo_dir,
        "src/ok.py",
        clean_text,
        cand_id="ast:win_sep",
        locator=r"src\ok.py:1-2#ok_fn",
    )
    with pytest.raises(ValueError):
        gov.approve_and_freeze_package(
            stage_id=stage.id,
            route=RouteType.FOCUS,
            budget_limit=4000,
            rationale="M6 backslash",
            external_candidates=(win_cand,),
            package_format=PackageFormat.V2,
        )

    # 9) Symlink apontando para fora de source_root (quando suportado pelo OS)
    outside_file = tmp_path / "outside_secret.py"
    outside_file.write_text(clean_text, encoding="utf-8", newline="\n")
    symlink_path = repo_dir / "src" / "escape.py"
    try:
        symlink_path.symlink_to(outside_file)
        sym_cand = ExternalContextCandidate(
            candidate_id="ast:sym",
            entity_type=ExternalCandidateType.CODE_SYMBOL,
            locator="src/escape.py:1-2#ok_fn",
            origin="ast_retriever",
            content="\n".join(clean_text.splitlines()),
            estimated_tokens=8,
            content_hash=compute_content_hash("\n".join(clean_text.splitlines())),
            file_hash=compute_content_hash(clean_text),
            untrusted=True,
        )
        with pytest.raises(ValueError):
            gov.approve_and_freeze_package(
                stage_id=stage.id,
                route=RouteType.FOCUS,
                budget_limit=4000,
                rationale="M6 symlink",
                external_candidates=(sym_cand,),
                package_format=PackageFormat.V2,
            )
    except OSError:
        pass

    # 10) Segredo em candidato que seria excluído por orçamento (e sem vazar segredo no erro)
    tok = "ghp_" + ("X" * 36)
    sec_text = "def f():\n" + ("    _p = 1\n" * 120) + f"    return '{tok}'\n"
    sec_cand = _make_disk_cand(repo_dir, "src/sec_excl.py", sec_text, cand_id="ast:sec_excl")
    with pytest.raises(ValueError) as exc_sec:
        gov.approve_and_freeze_package(
            stage_id=stage.id,
            route=RouteType.FOCUS,
            budget_limit=120,
            rationale="M6 secret excluded",
            external_candidates=(sec_cand,),
            package_format=PackageFormat.V2,
        )
    assert tok not in str(exc_sec.value)

    # 11) Detector que falha ou retorna resultado inconclusivo -> fail-closed
    monkeypatch.setattr(
        "cockpit.services.governance.detect_secrets",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("boom")),
    )
    with pytest.raises(ValueError, match="aprovação bloqueada"):
        gov.approve_and_freeze_package(
            stage_id=stage.id,
            route=RouteType.FOCUS,
            budget_limit=4000,
            rationale="M6 detector error",
            external_candidates=(clean_cand,),
            package_format=PackageFormat.V2,
        )

    monkeypatch.setattr(
        "cockpit.services.governance.detect_secrets",
        lambda *_args, **_kwargs: None,
    )
    with pytest.raises(ValueError, match="aprovação bloqueada"):
        gov.approve_and_freeze_package(
            stage_id=stage.id,
            route=RouteType.FOCUS,
            budget_limit=4000,
            rationale="M6 detector inconclusive",
            external_candidates=(clean_cand,),
            package_format=PackageFormat.V2,
        )
    monkeypatch.undo()

    # 12) origin="ast_retriever" falsificado não concede bypass para arquivo sensível nem conteúdo forjado
    forged_origin_cand = _make_disk_cand(
        repo_dir, ".env.forged", clean_text, cand_id="ast:forged_origin", origin="ast_retriever"
    )
    with pytest.raises(ValueError):
        gov.approve_and_freeze_package(
            stage_id=stage.id,
            route=RouteType.FOCUS,
            budget_limit=4000,
            rationale="M6 forged origin",
            external_candidates=(forged_origin_cand,),
            package_format=PackageFormat.V2,
        )

    # Nenhuma aprovação parcial deve ter sido persistida após todas as rejeições
    assert repo.list_packages_for_stage(stage.id) == []


def test_r5_blocks_env_directories_and_adulterated_pydantic_models(tmp_path: Path) -> None:
    repo_dir = tmp_path / "repo_1d"
    clean_text = "def x_fn():\n    return 1\n"
    env_paths = [".env/x.py", "src/.env.local/x.py", ".ENV/x.py"]
    for relp in env_paths:
        target = repo_dir / relp
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(clean_text, encoding="utf-8", newline="\n")

    # 1) Recuperação AST com allowed_read_paths=(".env", "src") deve bloquear todos os segmentos .env/.env.*
    ast_rep = retrieve_python_ast_context(
        repo_root=repo_dir,
        signals=TaskSignals(
            explicit_paths=(".env/x.py", "src/.env.local/x.py"),
            symbol_names=("x_fn",),
        ),
        scope=RetrievalScope(allowed_read_paths=(".env", "src")),
    )
    assert ast_rep.candidates == ()
    assert len(ast_rep.skipped) == 2
    assert all(s.reason_code == "SKIPPED_SENSITIVE_FILE" for s in ast_rep.skipped)

    ast_upper = retrieve_python_ast_context(
        repo_root=repo_dir,
        signals=TaskSignals(explicit_paths=(".ENV/x.py",), symbol_names=("x_fn",)),
        scope=RetrievalScope(allowed_read_paths=(".ENV",)),
    )
    assert ast_upper.candidates == ()
    assert len(ast_upper.skipped) == 1
    assert ast_upper.skipped[0].reason_code == "SKIPPED_SENSITIVE_FILE"

    # 2) Aprovação direta para .env/x.py, src/.env.local/x.py e .ENV/x.py -> ValueError e zero pacotes
    db = Database(tmp_path / "r5_1d.db")
    repo, _project, stage, _item_req, _item_opt, _dec_auth = _setup_project_and_stage(db, repo_dir)
    gov = GovernanceService(repo)

    for idx, relp in enumerate(env_paths):
        cand = _make_disk_cand(repo_dir, relp, clean_text, cand_id=f"ast:envdir_{idx}")
        with pytest.raises(ValueError, match="sensível"):
            gov.approve_and_freeze_package(
                stage_id=stage.id,
                route=RouteType.FOCUS,
                budget_limit=4000,
                rationale=f"1D envdir {relp}",
                external_candidates=(cand,),
                package_format=PackageFormat.V2,
            )

    # 3) Objetos Pydantic adulterados (model_construct / model_copy / FAILURE_DELTA)
    ok_cand = _make_disk_cand(repo_dir, "src/valid.py", clean_text, cand_id="ast:valid_ok")
    bad_construct_hash = ExternalContextCandidate.model_construct(
        candidate_id="ast:mc_hash",
        entity_type=ExternalCandidateType.CODE_SYMBOL,
        locator="src/valid.py:1-2#x_fn",
        origin="ast_retriever",
        content="def x_fn():\n    return 1",
        estimated_tokens=8,
        content_hash="sha256:" + ("0" * 64),
        file_hash=ok_cand.file_hash,
        untrusted=True,
    )
    bad_construct_untrusted = ExternalContextCandidate.model_construct(
        candidate_id="ast:mc_untrusted",
        entity_type=ExternalCandidateType.CODE_SYMBOL,
        locator="src/valid.py:1-2#x_fn",
        origin="ast_retriever",
        content="def x_fn():\n    return 1",
        estimated_tokens=8,
        content_hash=ok_cand.content_hash,
        file_hash=ok_cand.file_hash,
        untrusted=False,
    )
    bad_copy_type = ok_cand.model_copy(update={"entity_type": "QUALQUER"})
    bad_fd = ExternalContextCandidate(
        candidate_id="ast:fd_1d",
        entity_type=ExternalCandidateType.FAILURE_DELTA,
        locator="src/valid.py:1-2#x_fn",
        origin="ast_retriever",
        content="def x_fn():\n    return 1",
        estimated_tokens=8,
        content_hash=ok_cand.content_hash,
        file_hash=ok_cand.file_hash,
        untrusted=True,
    )

    for bad_cand in (bad_construct_hash, bad_construct_untrusted, bad_copy_type, bad_fd):
        with pytest.raises(ValueError):
            gov.approve_and_freeze_package(
                stage_id=stage.id,
                route=RouteType.FOCUS,
                budget_limit=4000,
                rationale="1D pydantic adulterated",
                external_candidates=(bad_cand,),
                package_format=PackageFormat.V2,
            )

    assert repo.list_packages_for_stage(stage.id) == []


def test_r5_package_format_fingerprints_and_idempotency_contracts(tmp_path: Path) -> None:
    (tmp_path / "src").mkdir(parents=True)
    file_a_text = "def f1():\n    return 1\n\ndef f2():\n    return 2\n"
    (tmp_path / "src" / "a.py").write_text(file_a_text, encoding="utf-8", newline="\n")
    file_a_hash = compute_content_hash(file_a_text)

    db = Database(tmp_path / "r5_contracts.db")
    repo, _project, stage, _item_req, _item_opt, _dec_auth = _setup_project_and_stage(
        db, tmp_path
    )
    compiler = ContextCompiler(repo)
    gov = GovernanceService(repo, compiler=compiler)

    base = compiler.compile_route(stage.id, RouteType.FOCUS, 4000)
    tight = base.fixed_tokens + base.required_tokens + 20

    # package_format=None + external_candidates=() idêntico byte-a-byte ao legado
    res_none = compiler.compile_route(stage.id, RouteType.FOCUS, tight)
    assert res_none.snapshot.get("recoverable_pointers") is None

    res_v2_no_ext = compiler.compile_route(
        stage.id, RouteType.FOCUS, tight, package_format=PackageFormat.V2
    )
    assert res_v2_no_ext.snapshot.get("recoverable_pointers") is not None
    assert res_v2_no_ext.compilation_fingerprint != res_none.compilation_fingerprint

    ext_1 = ExternalContextCandidate(
        candidate_id="ast:c1",
        entity_type=ExternalCandidateType.CODE_SYMBOL,
        locator="src/a.py:1-2#f1",
        origin="ast_retriever",
        content="def f1():\n    return 1",
        estimated_tokens=8,
        content_hash=compute_content_hash("def f1():\n    return 1"),
        file_hash=file_a_hash,
        untrusted=True,
    )
    ext_2 = ExternalContextCandidate(
        candidate_id="ast:c2",
        entity_type=ExternalCandidateType.CODE_SYMBOL,
        locator="src/a.py:4-5#f2",
        origin="ast_retriever",
        content="def f2():\n    return 2",
        estimated_tokens=8,
        content_hash=compute_content_hash("def f2():\n    return 2"),
        file_hash=file_a_hash,
        untrusted=True,
    )

    with pytest.raises(ValueError):
        compiler.compile_route(
            stage.id, RouteType.FOCUS, 4000, external_candidates=(ext_1,), package_format=PackageFormat.V1
        )
    with pytest.raises(ValueError):
        compiler.compile_route(
            stage.id, RouteType.FOCUS, 4000, package_format="v2"  # type: ignore[arg-type]
        )
    with pytest.raises(ValueError):
        gov.approve_and_freeze_package(
            stage_id=stage.id,
            route=RouteType.FOCUS,
            budget_limit=4000,
            rationale="Inválido",
            external_candidates=(ext_1,),
            package_format=PackageFormat.V1,
        )
    with pytest.raises(ValueError):
        gov.approve_and_freeze_package(
            stage_id=stage.id,
            route=RouteType.FOCUS,
            budget_limit=4000,
            rationale="Inválido",
            package_format="v2",  # type: ignore[arg-type]
        )

    # Idempotency-Key: v1 vs v2 conflita; candidatos distintos conflitam; ordem invertida faz replay
    app_v1 = gov.approve_and_freeze_package(
        stage_id=stage.id,
        route=RouteType.FOCUS,
        budget_limit=tight,
        rationale="Aprovação v1",
        idempotency_key="idem-v1-v2",
    )
    assert app_v1.status == ServiceStatus.OK
    conflict_v2 = gov.approve_and_freeze_package(
        stage_id=stage.id,
        route=RouteType.FOCUS,
        budget_limit=tight,
        rationale="Aprovação v1",
        package_format=PackageFormat.V2,
        idempotency_key="idem-v1-v2",
    )
    assert conflict_v2.status == ServiceStatus.CONFLICT

    app_ext = gov.approve_and_freeze_package(
        stage_id=stage.id,
        route=RouteType.FOCUS,
        budget_limit=4000,
        rationale="Aprovação ext",
        external_candidates=(ext_1, ext_2),
        package_format=PackageFormat.V2,
        idempotency_key="idem-ext-order",
    )
    assert app_ext.status == ServiceStatus.OK
    assert app_ext.data is not None

    replay_reversed = gov.approve_and_freeze_package(
        stage_id=stage.id,
        route=RouteType.FOCUS,
        budget_limit=4000,
        rationale="Aprovação ext",
        external_candidates=(ext_2, ext_1),
        package_format=PackageFormat.V2,
        idempotency_key="idem-ext-order",
    )
    assert replay_reversed.status == ServiceStatus.OK
    assert replay_reversed.details.get("idempotent_replay") is True
    assert replay_reversed.data is not None
    assert replay_reversed.data.id == app_ext.data.id

    conflict_diff_ext = gov.approve_and_freeze_package(
        stage_id=stage.id,
        route=RouteType.FOCUS,
        budget_limit=4000,
        rationale="Aprovação ext",
        external_candidates=(ext_1,),
        package_format=PackageFormat.V2,
        idempotency_key="idem-ext-order",
    )
    assert conflict_diff_ext.status == ServiceStatus.CONFLICT


def test_r5_resolve_external_pointer_for_access_adapter(tmp_path: Path) -> None:
    repo_dir = tmp_path / "repo"
    (repo_dir / "src").mkdir(parents=True)
    (repo_dir / "src" / "mod.py").write_text(
        "def fn() -> int:\n    return 42\n", encoding="utf-8", newline="\n"
    )
    sha = _init_git_repo(repo_dir)
    raw_file_text = "def fn() -> int:\n    return 42\n"
    raw_content = "def fn() -> int:\n    return 42"
    ptr = RecoverablePointer(
        entity_type="external_evidence",
        entity_id="ast:fn",
        locator="src/mod.py:1-2#fn",
        reason_code="excluded_budget",
        estimated_tokens=8,
        retrieval_ref="external://src/mod.py:1-2#fn",
        expected_content_hash=compute_content_hash(raw_content),
        expected_file_hash=compute_content_hash(raw_file_text),
        expected_commit_sha=sha,
    )

    res_obj = resolve_external_pointer_for_access(
        pointer=ptr,
        source_root=repo_dir,
        allowed_read_paths=("src",),
    )
    assert res_obj.status == PointerResolutionStatus.RESOLVED_CURRENT

    res_map = resolve_external_pointer_for_access(
        pointer=ptr.to_dict(),
        source_root=str(repo_dir),
        allowed_read_paths=("src",),
        max_bytes=4096,
        max_tokens=500,
    )
    assert res_map.status == PointerResolutionStatus.RESOLVED_CURRENT

    with pytest.raises(TypeError):
        resolve_external_pointer_for_access(
            pointer="invalid",  # type: ignore[arg-type]
            source_root=repo_dir,
            allowed_read_paths=("src",),
        )
    with pytest.raises(ValueError):
        resolve_external_pointer_for_access(
            pointer=ptr,
            source_root=repo_dir,
            allowed_read_paths=("src",),
            max_bytes=True,  # type: ignore[arg-type]
        )
    with pytest.raises(ValueError):
        resolve_external_pointer_for_access(
            pointer=ptr,
            source_root=repo_dir,
            allowed_read_paths=("src",),
            max_tokens=0,
        )


def test_r5_tcb_modules_never_import_retrieval_or_mcp_entrypoint() -> None:
    repo_root = Path(__file__).resolve().parents[1]
    forbidden_prefixes = ("cockpit.retrieval", "cockpit.mcp_entrypoint")
    for tcb_rel in TRUSTED_TCB_PATHS:
        target = repo_root / tcb_rel
        py_files = [target] if target.is_file() else list(target.rglob("*.py"))
        for py_file in py_files:
            if not py_file.exists() or py_file.suffix != ".py":
                continue
            source = py_file.read_text(encoding="utf-8")
            tree = ast.parse(source, filename=str(py_file))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        assert not alias.name.startswith(forbidden_prefixes), str(py_file)
                elif isinstance(node, ast.ImportFrom) and node.module:
                    assert not node.module.startswith(forbidden_prefixes), str(py_file)
                elif (
                    isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Attribute)
                    and node.func.attr == "import_module"
                    and node.args
                    and isinstance(node.args[0], ast.Constant)
                    and isinstance(node.args[0].value, str)
                ):
                    assert not node.args[0].value.startswith(forbidden_prefixes), str(py_file)


@pytest.mark.parametrize(
    "field_name",
    ["origin", "candidate_id", "commit_sha", "relevance_signals", "locator_symbol"],
)
def test_r5_rejects_secret_in_external_candidate_metadata_before_freeze(
    tmp_path: Path, field_name: str
) -> None:
    from cockpit.domain.models import ExternalContextCandidate

    repo_dir = tmp_path / "repo"
    (repo_dir / "src").mkdir(parents=True)
    mod_file = repo_dir / "src" / "clean.py"
    clean_text = "def ok() -> int:\n    return 1\n"
    mod_file.write_text(clean_text, encoding="utf-8", newline="\n")
    head_sha = _init_git_repo(repo_dir)

    db = Database(tmp_path / "meta_secret.db")
    repo, _project, stage, _req, _opt, _dec = _setup_project_and_stage(db, repo_dir)
    gov = GovernanceService(repo)

    tok = "ghp_" + ("M" * 36)
    excerpt = "def ok() -> int:\n    return 1"
    kwargs: dict[str, Any] = {
        "candidate_id": "ast:meta_ok",
        "entity_type": ExternalCandidateType.CODE_SYMBOL,
        "locator": "src/clean.py:1-2#ok",
        "origin": "ast_retriever",
        "content": excerpt,
        "estimated_tokens": 8,
        "content_hash": compute_content_hash(excerpt),
        "file_hash": compute_content_hash(clean_text),
        "commit_sha": head_sha,
        "untrusted": True,
        "relevance_signals": ("ast_symbol_match",),
    }
    if field_name == "origin":
        kwargs["origin"] = tok
    elif field_name == "candidate_id":
        kwargs["candidate_id"] = f"ast:{tok}"
    elif field_name == "commit_sha":
        kwargs["commit_sha"] = tok
    elif field_name == "relevance_signals":
        kwargs["relevance_signals"] = (tok,)
    elif field_name == "locator_symbol":
        kwargs["locator"] = f"src/clean.py:1-2#{tok}"

    cand = ExternalContextCandidate(**kwargs)
    with pytest.raises(ValueError) as exc_info:
        gov.approve_and_freeze_package(
            stage_id=stage.id,
            route=RouteType.FOCUS,
            budget_limit=4000,
            rationale="Deve bloquear segredo em metadados",
            external_candidates=(cand,),
            package_format=PackageFormat.V2,
        )
    assert tok not in str(exc_info.value)
    assert repo.list_packages_for_stage(stage.id) == []


def test_r5_rejects_adulterated_model_with_secret_and_no_cause_leak(tmp_path: Path) -> None:
    from cockpit.domain.models import ExternalContextCandidate

    repo_dir = tmp_path / "repo"
    (repo_dir / "src").mkdir(parents=True)
    (repo_dir / "src" / "clean.py").write_text(
        "def ok() -> int:\n    return 1\n", encoding="utf-8", newline="\n"
    )
    _init_git_repo(repo_dir)

    db = Database(tmp_path / "adulterated_secret.db")
    repo, _project, stage, _req, _opt, _dec = _setup_project_and_stage(db, repo_dir)
    gov = GovernanceService(repo)

    tok = "ghp_" + ("X" * 36)
    adulterated = ExternalContextCandidate.model_construct(
        candidate_id=tok,
        entity_type="INVALID_TYPE",
        locator="src/clean.py:1-2#ok",
        origin="ast_retriever",
        content="def ok() -> int:\n    return 1",
        estimated_tokens=8,
        content_hash=compute_content_hash("def ok() -> int:\n    return 1"),
        untrusted=True,
    )
    with pytest.raises(ValueError) as exc_info:
        gov.approve_and_freeze_package(
            stage_id=stage.id,
            route=RouteType.FOCUS,
            budget_limit=4000,
            rationale="Deve rejeitar modelo adulterado sem vazar segredo",
            external_candidates=(adulterated,),
            package_format=PackageFormat.V2,
        )
    assert tok not in str(exc_info.value)
    assert exc_info.value.__cause__ is None
    assert repo.list_packages_for_stage(stage.id) == []


@pytest.mark.parametrize(
    "bad_rel",
    [".env ", ".env.", ".git./x.py", ".git /x.py", "a.pem.", "a.pem "],
)
def test_r5_blocks_trailing_dot_and_space_sensitive_paths(
    tmp_path: Path, bad_rel: str
) -> None:
    from cockpit.domain.models import ExternalContextCandidate
    from cockpit.retrieval.ast_retriever import _is_sensitive_relpath
    from cockpit.services.governance import _is_sensitive_path_parts

    assert _is_sensitive_relpath(bad_rel) is True
    assert _is_sensitive_path_parts(bad_rel.split("/")) is True

    repo_dir = tmp_path / "repo"
    (repo_dir / "src").mkdir(parents=True)
    (repo_dir / ".env").write_text("SECRET=1\n", encoding="utf-8", newline="\n")
    (repo_dir / "a.pem").write_text("PEMDATA\n", encoding="utf-8", newline="\n")
    _init_git_repo(repo_dir)

    rep = retrieve_python_ast_context(
        repo_root=repo_dir,
        signals=TaskSignals(explicit_paths=(bad_rel,)),
        scope=RetrievalScope(allowed_read_paths=(".",)),
    )
    assert rep.candidates == ()

    db = Database(tmp_path / "trailing_dot_space.db")
    repo, _project, stage, _req, _opt, _dec = _setup_project_and_stage(db, repo_dir)
    gov = GovernanceService(repo)

    cand = ExternalContextCandidate(
        candidate_id="ast:bad_rel",
        entity_type=ExternalCandidateType.CODE_EXCERPT,
        locator=f"{bad_rel}:1-1",
        origin="ast_retriever",
        content="x = 1",
        estimated_tokens=2,
        content_hash=compute_content_hash("x = 1"),
        untrusted=True,
    )
    with pytest.raises(ValueError, match="segmento inválido"):
        gov.approve_and_freeze_package(
            stage_id=stage.id,
            route=RouteType.FOCUS,
            budget_limit=4000,
            rationale="Deve bloquear caminho com ponto/espaço final",
            external_candidates=(cand,),
            package_format=PackageFormat.V2,
        )
    assert repo.list_packages_for_stage(stage.id) == []
