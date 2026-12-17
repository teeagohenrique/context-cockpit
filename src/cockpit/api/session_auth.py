"""Sessão local efêmera em memória (TTL server-side, logout) e auditoria HTTP (Marco 6.2)."""

from __future__ import annotations

import hashlib
import hmac
import secrets
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass

from fastapi import HTTPException, Request

SESSION_COOKIE_NAME = "cockpit_session"
AUTHENTICATED_PRINCIPAL = "local_authenticated_session"
AUTH_MECHANISM = "session_cookie_httponly"


@dataclass(frozen=True)
class SessionAuthContext:
    """Identidade e mecanismo efetivamente verificados pelo servidor (nunca do cliente)."""

    session_id: str
    authenticated_principal: str = AUTHENTICATED_PRINCIPAL
    auth_mechanism: str = AUTH_MECHANISM
    human_confirmation_evidence: str | None = None

    def to_audit_dict(self, declared_actor: str) -> dict[str, str | None]:
        return {
            "declared_actor": declared_actor,
            "authenticated_principal": self.authenticated_principal,
            "auth_mechanism": self.auth_mechanism,
            "human_confirmation_evidence": self.human_confirmation_evidence,
        }


@dataclass(frozen=True)
class _SessionRecord:
    session_id: str
    expires_at: float


class LocalSessionManager:
    """Gerencia segredo efêmero em memória, bootstrap único com TTL e sessões server-side."""

    def __init__(
        self,
        *,
        session_secret: str | None = None,
        bootstrap_code: str | None = None,
        bootstrap_ttl_seconds: float = 300.0,
        session_ttl_seconds: float = 3600.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._secret = (session_secret or secrets.token_urlsafe(32)).encode("utf-8")
        self._clock = clock
        self._bootstrap_code: str | None = bootstrap_code or secrets.token_urlsafe(24)
        self._bootstrap_expires_at = self._clock() + bootstrap_ttl_seconds
        self._session_ttl_seconds = session_ttl_seconds
        self._sessions: dict[str, _SessionRecord] = {}
        self._lock = threading.Lock()

    @property
    def initial_bootstrap_code(self) -> str | None:
        with self._lock:
            return self._bootstrap_code

    def _sign_session_id(self, session_id: str) -> str:
        sig = hmac.new(self._secret, session_id.encode("utf-8"), hashlib.sha256).hexdigest()
        return f"{session_id}.{sig}"

    def consume_bootstrap(self, candidate: str) -> str | None:
        """Valida em tempo constante + TTL e invalida o bootstrap_code no primeiro uso."""
        if not candidate or "\x00" in candidate:
            return None
        with self._lock:
            now = self._clock()
            expected = self._bootstrap_code
            if expected is None or now > self._bootstrap_expires_at:
                self._bootstrap_code = None
                return None
            if not hmac.compare_digest(candidate, expected):
                return None
            self._bootstrap_code = None
            session_id = secrets.token_urlsafe(32)
            self._sessions[session_id] = _SessionRecord(
                session_id=session_id,
                expires_at=now + self._session_ttl_seconds,
            )
            return self._sign_session_id(session_id)

    def verify_cookie(self, cookie_value: str | None) -> SessionAuthContext | None:
        if not cookie_value or "\x00" in cookie_value or "." not in cookie_value:
            return None
        session_id, sig = cookie_value.split(".", 1)
        if not session_id:
            return None
        expected_sig = hmac.new(
            self._secret, session_id.encode("utf-8"), hashlib.sha256
        ).hexdigest()
        if not hmac.compare_digest(sig, expected_sig):
            return None
        with self._lock:
            rec = self._sessions.get(session_id)
            if rec is None:
                return None
            if self._clock() > rec.expires_at:
                self._sessions.pop(session_id, None)
                return None
        return SessionAuthContext(
            session_id=session_id,
            authenticated_principal=AUTHENTICATED_PRINCIPAL,
            auth_mechanism=AUTH_MECHANISM,
            human_confirmation_evidence=None,
        )

    def revoke_session(self, session_id: str) -> None:
        with self._lock:
            self._sessions.pop(session_id, None)

    def require_session(self, request: Request) -> SessionAuthContext:
        ctx = self.verify_cookie(request.cookies.get(SESSION_COOKIE_NAME))
        if ctx is None:
            raise HTTPException(
                status_code=401,
                detail="Sessão local autenticada obrigatória.",
            )
        request.state.session_ctx = ctx
        return ctx
