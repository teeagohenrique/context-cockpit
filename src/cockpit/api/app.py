"""API FastAPI local expondo o núcleo determinístico do Cockpit de Contexto."""

from __future__ import annotations

import concurrent.futures
import os
import threading
import time
from collections.abc import Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from cockpit import __version__
from cockpit.api.compilation_routes import create_compilation_router
from cockpit.api.evolution_routes import create_evolution_router
from cockpit.api.harness_routes import create_harness_router
from cockpit.api.l2_routes import create_l2_router
from cockpit.api.l3_routes import create_l3_router
from cockpit.api.projects_routes import create_projects_router
from cockpit.api.schemas import (
    ApproveRequest,
    CandidateDismissRequest,
    CandidatePromoteRequest,
    CompileRequest,
    ContextItemCreateRequest,
    DecisionCreateRequest,
    DecisionRevokeRequest,
    HarnessExecutePythonRequest,
    ItemRetireRequest,
    ItemStateUpdateRequest,
    OutcomeCreateRequest,
    ProjectCreateRequest,
    ProjectSourceRootRequest,
    ResourceSelectionInput,
    SkillResourceAuthorizeRequest,
    SkillResourceCatalogItem,
    SkillResourceCatalogResponse,
    SkillResourceRevokeRequest,
    SkillResourceRevokeResponse,
    SkillToggleRequest,
    StageCreateRequest,
)
from cockpit.api.session_auth import SESSION_COOKIE_NAME, LocalSessionManager
from cockpit.api.skills_routes import create_skills_router
from cockpit.config import resolve_db_path
from cockpit.harness import run_python_in_appcontainer
from cockpit.repositories.database import Database
from cockpit.repositories.store import CockpitRepository
from cockpit.services.compiler import ContextCompiler
from cockpit.services.governance import GovernanceService
from cockpit.services.mission_executor import McpServerLauncher, MissionExecutorService

__all__ = [
    "ApproveRequest", "CandidateDismissRequest", "CandidatePromoteRequest", "CompileRequest",
    "ContextItemCreateRequest", "DecisionCreateRequest", "DecisionRevokeRequest",
    "FRONTEND_DIST_DIR", "HarnessExecutePythonRequest", "ItemRetireRequest",
    "ItemStateUpdateRequest", "OutcomeCreateRequest", "ProjectCreateRequest",
    "ProjectSourceRootRequest", "ResourceSelectionInput", "SkillResourceAuthorizeRequest",
    "SkillResourceCatalogItem", "SkillResourceCatalogResponse", "SkillResourceRevokeRequest",
    "SkillResourceRevokeResponse", "SkillToggleRequest", "StageCreateRequest", "create_app",
]

FRONTEND_DIST_DIR = Path(__file__).resolve().parents[3] / "frontend" / "dist"

_BOOTSTRAP_EXPIRED_HTML = (
    '<!DOCTYPE html>\n<html lang="pt-BR">\n<head>\n  <meta charset="utf-8" />\n'
    "  <title>Sessão expirada — Context Cockpit</title>\n</head>\n<body>\n  <main>\n"
    "    <h1>Link de acesso expirado ou já utilizado</h1>\n"
    "    <p>O código de bootstrap é válido por 300 segundos e pode ser utilizado apenas uma vez.</p>\n"
    "    <p>Para acessar novamente o Control Plane, abra a nova URL de bootstrap exibida no terminal do Cockpit.</p>\n"
    "  </main>\n</body>\n</html>\n"
)


def create_app(
    db_path: str | Path | None = None,
    *,
    port: int | None = None,
    session_secret: str | None = None,
    bootstrap_code: str | None = None,
    bootstrap_ttl_seconds: float = 300.0,
    session_ttl_seconds: float = 3600.0,
    clock: Callable[[], float] = time.monotonic,
    mcp_server_launcher: McpServerLauncher | None = None,
    mcp_wired: bool = False,
    enable_mcp: bool = False,
) -> FastAPI:
    resolved_db = resolve_db_path(db_path)
    resolved_port = port if port is not None else int(os.environ.get("COCKPIT_PORT", "8000"))
    allowed_ports = {5173, 8000, resolved_port}
    allowed_origins = [
        f"http://{host}:{p}" for host in ("127.0.0.1", "localhost", "[::1]") for p in sorted(allowed_ports)
    ]
    allowed_origins_set = set(allowed_origins)
    db = Database(resolved_db)
    repo = CockpitRepository(db)
    compiler = ContextCompiler(repo)
    gov = GovernanceService(repo, compiler)
    harness_semaphore = threading.BoundedSemaphore(2)
    harness_executor = concurrent.futures.ThreadPoolExecutor(
        max_workers=2, thread_name_prefix="cockpit-harness"
    )
    harness_acquire_timeout_seconds = 0.5
    harness_acquire_poll_seconds = 0.05
    harness_shutting_down = False

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        nonlocal harness_shutting_down
        try:
            yield
        finally:
            harness_shutting_down = True
            harness_executor.shutdown(wait=False, cancel_futures=True)

    app = FastAPI(
        title="Cockpit de Contexto — API Local",
        version=__version__,
        description="API local-first (127.0.0.1) para o núcleo determinístico do Cockpit de Contexto.",
        lifespan=lifespan,
    )
    session_manager = LocalSessionManager(
        session_secret=session_secret,
        bootstrap_code=bootstrap_code,
        bootstrap_ttl_seconds=bootstrap_ttl_seconds,
        session_ttl_seconds=session_ttl_seconds,
        clock=clock,
    )
    app.state.session_manager = session_manager
    if mcp_server_launcher is not None:
        app.state.l3_executor = MissionExecutorService(
            repo,
            mcp_server_launcher=mcp_server_launcher,
            mcp_wired=mcp_wired,
        )

    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost", "testserver"])
    app.add_middleware(
        CORSMiddleware,
        allow_origins=allowed_origins,
        allow_credentials=False,
        allow_methods=["GET", "POST", "PATCH", "OPTIONS"],
        allow_headers=["Content-Type", "Idempotency-Key"],
    )

    @app.middleware("http")
    async def reject_cross_origin_api_requests(request: Request, call_next: Any) -> Any:
        if request.method in {"POST", "PUT", "PATCH", "DELETE"} or request.url.path.startswith("/api/"):
            origin = request.headers.get("origin")
            if origin and origin not in allowed_origins_set:
                return JSONResponse(status_code=403, content={"detail": "Origem não permitida para operações na API local."})
            sec_fetch_site = request.headers.get("sec-fetch-site", "").strip().lower()
            if sec_fetch_site == "cross-site":
                return JSONResponse(status_code=403, content={"detail": "Requisição cross-site bloqueada pela proteção CSRF local."})
        return await call_next(request)

    @app.get("/api/health")
    def health() -> dict[str, str]:
        return {"status": "ok", "version": __version__}

    app.include_router(create_projects_router(repo, gov, session_manager=session_manager))
    app.include_router(create_skills_router(repo, session_manager=session_manager))
    app.include_router(create_compilation_router(repo, compiler, gov, session_manager=session_manager))
    app.include_router(
        create_harness_router(
            harness_semaphore=harness_semaphore,
            harness_executor=harness_executor,
            is_shutting_down=lambda: harness_shutting_down,
            harness_acquire_timeout_seconds=harness_acquire_timeout_seconds,
            harness_acquire_poll_seconds=harness_acquire_poll_seconds,
            session_manager=session_manager,
            get_os=lambda: os,
            get_runner=lambda: run_python_in_appcontainer,
        )
    )
    app.include_router(create_l2_router(repo, session_manager=session_manager))
    app.include_router(
        create_l3_router(
            repo,
            harness_semaphore=harness_semaphore,
            harness_executor=harness_executor,
            is_shutting_down=lambda: harness_shutting_down,
            harness_acquire_timeout_seconds=harness_acquire_timeout_seconds,
            harness_acquire_poll_seconds=harness_acquire_poll_seconds,
            session_manager=session_manager,
            default_enable_mcp=enable_mcp,
        )
    )
    app.include_router(create_evolution_router(repo, session_manager=session_manager))

    @app.post("/api/session/logout", dependencies=[Depends(session_manager.require_session)])
    def logout_session(request: Request) -> JSONResponse:
        session_ctx = request.state.session_ctx
        session_manager.revoke_session(session_ctx.session_id)
        resp = JSONResponse(
            status_code=200, content={"status": "logged_out"}, headers={"Cache-Control": "no-store"}
        )
        resp.delete_cookie(key=SESSION_COOKIE_NAME, path="/")
        return resp

    @app.get("/")
    def root_bootstrap(request: Request, bootstrap: str | None = None) -> Any:
        if bootstrap is not None:
            origin = request.headers.get("origin")
            sec_fetch_site = request.headers.get("sec-fetch-site", "").strip().lower()
            if (origin and origin not in allowed_origins_set) or sec_fetch_site == "cross-site":
                raise HTTPException(status_code=403, detail="Navegação suspeita de origem externa bloqueada no bootstrap.")
            cookie_val = session_manager.consume_bootstrap(bootstrap)
            if cookie_val is None:
                if "text/html" in request.headers.get("accept", "").lower():
                    return HTMLResponse(
                        content=_BOOTSTRAP_EXPIRED_HTML, status_code=401,
                        headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"},
                    )
                raise HTTPException(status_code=401, detail="Código de bootstrap inválido, expirado ou já utilizado.")
            resp = RedirectResponse(url="/", status_code=303, headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})
            resp.set_cookie(key=SESSION_COOKIE_NAME, value=cookie_val, httponly=True, samesite="strict", path="/")
            return resp
        index_file = FRONTEND_DIST_DIR / "index.html"
        if index_file.is_file():
            return FileResponse(index_file)
        return {"status": "ok"}

    if FRONTEND_DIST_DIR.exists():
        app.mount("/", StaticFiles(directory=str(FRONTEND_DIST_DIR), html=True), name="frontend")

    return app


_LAZY_APP: FastAPI | None = None
_LAZY_APP_LOCK = threading.Lock()


def __getattr__(name: str) -> Any:
    """Inicializa ``app`` sob demanda para evitar abertura do banco no import."""
    global _LAZY_APP
    if name == "app":
        with _LAZY_APP_LOCK:
            if _LAZY_APP is None:
                _LAZY_APP = create_app()
            return _LAZY_APP
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
