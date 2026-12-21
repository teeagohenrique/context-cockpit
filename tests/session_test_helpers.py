"""Helper compartilhado de autenticação via bootstrap HTTP real para testes de API."""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI
from fastapi.testclient import TestClient


def authenticate_client_via_bootstrap(
    client: TestClient,
    app: FastAPI,
    *,
    bootstrap_code: str | None = None,
) -> TestClient:
    """Estabelece sessão local real via GET /?bootstrap=<code> (303 + cookie HttpOnly)."""
    code = bootstrap_code or app.state.session_manager.initial_bootstrap_code
    if not code:
        raise AssertionError("bootstrap_code indisponível no session_manager do app.")
    resp = client.get(f"/?bootstrap={code}", follow_redirects=False)
    if resp.status_code != 303:
        raise AssertionError(f"Falha no bootstrap da sessão de teste: HTTP {resp.status_code}")
    return client


def make_authenticated_client(app: FastAPI, **client_kwargs: Any) -> TestClient:
    """Cria TestClient já autenticado pelo fluxo real de bootstrap."""
    client = TestClient(app, **client_kwargs)
    return authenticate_client_via_bootstrap(client, app)


async def authenticate_async_client_via_bootstrap(
    client: Any,
    app: FastAPI,
    *,
    bootstrap_code: str | None = None,
) -> Any:
    """Estabelece sessão local real em httpx.AsyncClient via GET /?bootstrap=<code>."""
    code = bootstrap_code or app.state.session_manager.initial_bootstrap_code
    if not code:
        raise AssertionError("bootstrap_code indisponível no session_manager do app.")
    resp = await client.get(f"/?bootstrap={code}", follow_redirects=False)
    if resp.status_code != 303:
        raise AssertionError(f"Falha no bootstrap da sessão async: HTTP {resp.status_code}")
    return client
