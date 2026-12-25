"""Local Credential-Injecting Egress Proxy efêmero para o Fluxo 1 (AUD-003)."""

from __future__ import annotations

import contextlib
import hmac
import http.client
import http.server
import json
import re
import secrets
import socket
import socketserver
import ssl
import threading
import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

from cockpit.domain.security import build_contextual_secrets, redact_secrets

DEFAULT_PROVIDER_UPSTREAM_BASES: dict[str, str] = {
    "openrouter": "https://openrouter.ai/api/v1",
    "openai": "https://api.openai.com/v1",
    "anthropic": "https://api.anthropic.com/v1",
    "google": "https://generativelanguage.googleapis.com/v1beta",
    "groq": "https://api.groq.com/openai/v1",
}

_HOP_BY_HOP_HEADERS: frozenset[str] = frozenset(
    {
        "connection",
        "keep-alive",
        "proxy-authenticate",
        "proxy-authorization",
        "te",
        "trailers",
        "transfer-encoding",
        "upgrade",
        "host",
        "content-length",
    }
)

_SAFE_CONTENT_TYPES: dict[str, str] = {
    "application/json": "application/json",
    "text/event-stream": "text/event-stream",
    "text/plain": "text/plain",
}

_SAFE_CACHE_CONTROL_TOKENS: dict[str, str] = {
    "no-cache": "no-cache",
    "no-store": "no-store",
    "no-transform": "no-transform",
    "private": "private",
    "public": "public",
    "must-revalidate": "must-revalidate",
    "max-age=0": "max-age=0",
}

_HEADER_NAME_RE = re.compile(r"^[A-Za-z0-9-]+$")
_DIGITS_RE = re.compile(r"^[0-9]+$")

_ALL_AUTH_HEADERS: frozenset[str] = frozenset(
    {"authorization", "x-api-key", "x-goog-api-key", "api-key", "x-auth-token"}
)


class EgressProxyError(RuntimeError):
    """Erro de configuração ou ciclo de vida do proxy local de egresso."""


@dataclass(frozen=True)
class ProviderRouteContract:
    """Contrato HTTP explícito por provedor para o OpenCode v2.3.0."""

    provider: str
    auth_header: str
    auth_scheme: str | None
    fixed_subpath: str | None
    allowed_query: dict[str, frozenset[str]]
    model_in_body: bool
    model_in_google_path: bool = False


_PROVIDER_CONTRACTS: dict[str, ProviderRouteContract] = {
    "openrouter": ProviderRouteContract(
        provider="openrouter",
        auth_header="authorization",
        auth_scheme="Bearer",
        fixed_subpath="/chat/completions",
        allowed_query={},
        model_in_body=True,
    ),
    "openai": ProviderRouteContract(
        provider="openai",
        auth_header="authorization",
        auth_scheme="Bearer",
        fixed_subpath="/responses",
        allowed_query={},
        model_in_body=True,
    ),
    "anthropic": ProviderRouteContract(
        provider="anthropic",
        auth_header="x-api-key",
        auth_scheme=None,
        fixed_subpath="/messages",
        allowed_query={"beta": frozenset({"true"})},
        model_in_body=True,
    ),
    "google": ProviderRouteContract(
        provider="google",
        auth_header="x-goog-api-key",
        auth_scheme=None,
        fixed_subpath=None,
        allowed_query={"alt": frozenset({"sse"})},
        model_in_body=False,
        model_in_google_path=True,
    ),
    "groq": ProviderRouteContract(
        provider="groq",
        auth_header="authorization",
        auth_scheme="Bearer",
        fixed_subpath="/chat/completions",
        allowed_query={},
        model_in_body=True,
    ),
}


def sanitize_response_header(name: str, value: str) -> tuple[str, str] | None:
    """Reconstrói apenas headers estritamente necessários a partir de constantes controladas."""
    if not isinstance(name, str) or not isinstance(value, str):
        return None
    if any(ord(ch) < 0x20 and ch != "\t" or ord(ch) == 0x7F for ch in value):
        return None
    if "\r" in value or "\n" in value or "\x00" in value:
        return None

    lower_name = name.strip().lower()
    if lower_name in _HOP_BY_HOP_HEADERS or lower_name == "set-cookie":
        return None

    if lower_name == "content-type":
        parts = [p.strip().lower() for p in value.split(";") if p.strip()]
        if not parts:
            return None
        base_ct = _SAFE_CONTENT_TYPES.get(parts[0])
        if base_ct is None:
            return None
        has_utf8 = any(p == "charset=utf-8" for p in parts[1:])
        return ("content-type", f"{base_ct}; charset=utf-8" if has_utf8 else base_ct)

    if lower_name == "cache-control":
        tokens = [
            _SAFE_CACHE_CONTROL_TOKENS[tok]
            for raw_tok in value.split(",")
            if (tok := raw_tok.strip().lower()) in _SAFE_CACHE_CONTROL_TOKENS
        ]
        if not tokens:
            return None
        return ("cache-control", ", ".join(tokens))

    if lower_name == "pragma" and value.strip().lower() == "no-cache":
        return ("pragma", "no-cache")

    if lower_name == "retry-after" and _DIGITS_RE.fullmatch(value.strip()):
        return ("retry-after", str(int(value.strip())))

    return None


def normalize_model_for_provider(provider: str, model: str) -> str:
    """Normaliza o identificador de modelo de forma determinística por provedor."""
    if not isinstance(provider, str) or not isinstance(model, str):
        raise ValueError("Provider e model devem ser strings.")
    prov = provider.strip().lower()
    if prov not in _PROVIDER_CONTRACTS:
        raise ValueError(f"Provedor não suportado pelo proxy: {provider!r}")
    raw = model.strip()
    if (
        not raw
        or "\x00" in raw
        or any(ch.isspace() for ch in raw)
        or "\\" in raw
        or ".." in raw.split("/")
    ):
        raise ValueError("Identificador de modelo inválido.")

    prefix = f"{prov}/"
    normalized = raw[len(prefix) :] if raw.lower().startswith(prefix) else raw

    if not normalized or normalized.startswith("/") or normalized.endswith("/"):
        raise ValueError("Identificador de modelo vazio ou malformado.")

    if prov not in {"openrouter", "groq"} and "/" in normalized:
        raise ValueError(f"Prefixo de provedor inesperado em modelo para {prov}: {model!r}")
    if prov in {"openrouter", "groq"} and normalized.lower().startswith(prefix):
        raise ValueError(f"Prefixo {prov} duplicado no identificador de modelo.")

    return normalized


def validate_upstream_base_url(
    endpoint: str,
    *,
    allow_loopback_http_for_test: bool = False,
) -> tuple[str, str, int, str]:
    """Valida URL base upstream (HTTPS obrigatório em produção, sem userinfo/query/fragment)."""
    if not isinstance(endpoint, str) or "\x00" in endpoint:
        raise EgressProxyError("Endpoint upstream inválido.")
    raw = endpoint.strip()
    if not raw or any(ch.isspace() for ch in raw) or "://" not in raw:
        raise EgressProxyError("Endpoint upstream exige URL válida sem espaços.")

    parts = urlsplit(raw)
    scheme = parts.scheme.lower()
    hostname = (parts.hostname or "").lower()
    if (
        not hostname
        or parts.username is not None
        or parts.password is not None
        or "@" in parts.netloc
        or parts.query
        or parts.fragment
        or "?" in raw
        or "#" in raw
    ):
        raise EgressProxyError("Endpoint upstream não pode conter userinfo, query ou fragment.")

    if scheme == "https":
        port = parts.port or 443
    elif scheme == "http" and allow_loopback_http_for_test and hostname == "127.0.0.1":
        port = parts.port or 80
    else:
        raise EgressProxyError("Endpoint upstream exige esquema HTTPS.")

    base_path = parts.path.rstrip("/")
    return scheme, hostname, port, base_path


class _LoopbackThreadingHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = False
    address_family = socket.AF_INET


class LocalCredentialEgressProxy:
    """Proxy reverso efêmero em 127.0.0.1:0 que retém a credencial real fora do processo filho."""

    def __init__(
        self,
        *,
        provider: str,
        authorized_models: tuple[str, ...],
        real_credential: str,
        upstream_base_url: str | None = None,
        connect_timeout_seconds: float = 10.0,
        read_timeout_seconds: float = 60.0,
        max_request_bytes: int = 1_048_576,
        max_response_bytes: int = 8_388_608,
        max_concurrent_requests: int = 4,
        allow_loopback_http_for_test: bool = False,
        ssl_context: ssl.SSLContext | None = None,
    ) -> None:
        prov = provider.strip().lower()
        if prov not in _PROVIDER_CONTRACTS:
            raise EgressProxyError(f"Provedor não suportado pelo proxy: {provider!r}")
        if not isinstance(real_credential, str) or not real_credential.strip():
            raise EgressProxyError("Credencial real do provedor é obrigatória para iniciar o proxy.")
        if not authorized_models:
            raise EgressProxyError("Pelo menos um modelo autorizado deve ser informado ao proxy.")

        self._provider = prov
        self._contract = _PROVIDER_CONTRACTS[prov]
        self._authorized_models = frozenset(
            normalize_model_for_provider(prov, m) for m in authorized_models
        )
        self._real_credential = real_credential.strip()
        self._placeholder_token = secrets.token_urlsafe(32)
        self._contextual_secrets = build_contextual_secrets(
            self._real_credential,
            self._placeholder_token,
        )

        raw_upstream = (
            upstream_base_url.strip()
            if isinstance(upstream_base_url, str) and upstream_base_url.strip()
            else DEFAULT_PROVIDER_UPSTREAM_BASES[prov]
        )
        self._scheme, self._upstream_host, self._upstream_port, self._upstream_base_path = (
            validate_upstream_base_url(
                raw_upstream,
                allow_loopback_http_for_test=allow_loopback_http_for_test,
            )
        )
        self._connect_timeout = connect_timeout_seconds
        self._read_timeout = read_timeout_seconds
        self._max_request_bytes = max_request_bytes
        self._max_response_bytes = max_response_bytes
        self._concurrency_sem = threading.BoundedSemaphore(max_concurrent_requests)

        if self._scheme == "https":
            ctx = ssl_context or ssl.create_default_context()
            if ctx.verify_mode != ssl.CERT_REQUIRED or not ctx.check_hostname:
                raise EgressProxyError(
                    "Contexto TLS inseguro: CERT_REQUIRED e check_hostname=True são obrigatórios."
                )
            self._ssl_context: ssl.SSLContext | None = ctx
        else:
            self._ssl_context = None

        self._lock = threading.Lock()
        self._started = False
        self._closed = False
        self._server: _LoopbackThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self._port: int = 0
        self._active_handlers: set[threading.Thread] = set()
        self._active_conns: set[http.client.HTTPConnection] = set()

    @property
    def provider(self) -> str:
        return self._provider

    @property
    def placeholder_token(self) -> str:
        return self._placeholder_token

    @property
    def port(self) -> int:
        return self._port

    @property
    def is_closed(self) -> bool:
        with self._lock:
            return self._closed

    @property
    def thread_alive(self) -> bool:
        t = self._thread
        if t is not None and t.is_alive():
            return True
        with self._lock:
            return any(h.is_alive() for h in self._active_handlers)

    @property
    def active_handler_count(self) -> int:
        with self._lock:
            return sum(1 for h in self._active_handlers if h.is_alive())

    @property
    def provider_base_url(self) -> str:
        if not self._started or self._port <= 0:
            raise EgressProxyError("Proxy local ainda não foi iniciado.")
        return f"http://127.0.0.1:{self._port}/{self._provider}/v1"

    def _register_handler(self) -> bool:
        cur = threading.current_thread()
        with self._lock:
            if self._closed:
                return False
            self._active_handlers.add(cur)
            return True

    def _unregister_handler(self) -> None:
        cur = threading.current_thread()
        with self._lock:
            self._active_handlers.discard(cur)

    def _register_conn(self, conn: http.client.HTTPConnection) -> bool:
        with self._lock:
            if self._closed:
                return False
            self._active_conns.add(conn)
            return True

    def _unregister_conn(self, conn: http.client.HTTPConnection) -> None:
        with self._lock:
            self._active_conns.discard(conn)

    def start(self) -> str:
        """Inicia o servidor HTTP exclusivamente em 127.0.0.1:<porta efêmera>."""
        with self._lock:
            if self._closed:
                raise EgressProxyError("Proxy já foi encerrado e não pode ser reiniciado.")
            if self._started:
                return self.provider_base_url

            proxy = self

            class _ProxyHandler(http.server.BaseHTTPRequestHandler):
                protocol_version = "HTTP/1.1"

                def log_message(self, format: str, *args: Any) -> None:
                    return

                def _send_json_error(self, status: int, code: str, message: str) -> None:
                    self.close_connection = True
                    if not getattr(self, "_body_consumed", False):
                        te_vals = self.headers.get_all("transfer-encoding") or []
                        cl_vals = self.headers.get_all("content-length") or []
                        if not te_vals and len(cl_vals) == 1 and _DIGITS_RE.fullmatch(cl_vals[0].strip()):
                            cl = int(cl_vals[0].strip())
                            if 0 < cl <= 65_536:
                                with contextlib.suppress(OSError):
                                    self.rfile.read(cl)
                                    self._body_consumed = True
                    safe_msg = redact_secrets(message, extra_secrets=proxy._contextual_secrets)
                    body = json.dumps({"error": code, "detail": safe_msg}).encode("utf-8")
                    with contextlib.suppress(OSError):
                        self.send_response(status)
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Content-Length", str(len(body)))
                        self.send_header("Connection", "close")
                        self.end_headers()
                        self.wfile.write(body)
                        self.wfile.flush()

                def _reject_upgrade_or_method(self) -> bool:
                    upgrade = (self.headers.get("upgrade") or "").strip().lower()
                    conn = (self.headers.get("connection") or "").strip().lower()
                    if upgrade or "upgrade" in conn:
                        self._send_json_error(
                            403,
                            "websocket_upgrade_blocked",
                            "Upgrade de protocolo/WebSocket bloqueado pela política de egresso.",
                        )
                        return True
                    return False

                def _dispatch_rejected_method(self) -> None:
                    if not proxy._register_handler():
                        self._send_json_error(401, "proxy_closed", "Sessão de proxy encerrada.")
                        return
                    try:
                        if self._reject_upgrade_or_method():
                            return
                        self._send_json_error(405, "method_not_allowed", "Método HTTP não permitido.")
                    finally:
                        proxy._unregister_handler()

                def do_GET(self) -> None:
                    self._dispatch_rejected_method()

                def do_PUT(self) -> None:
                    self._dispatch_rejected_method()

                def do_DELETE(self) -> None:
                    self._dispatch_rejected_method()

                def do_PATCH(self) -> None:
                    self._dispatch_rejected_method()

                def do_HEAD(self) -> None:
                    self._dispatch_rejected_method()

                def do_OPTIONS(self) -> None:
                    self._dispatch_rejected_method()

                def do_POST(self) -> None:
                    if not proxy._register_handler():
                        self._send_json_error(401, "proxy_closed", "Sessão de proxy encerrada.")
                        return
                    try:
                        if self._reject_upgrade_or_method():
                            return
                        if not proxy._concurrency_sem.acquire(blocking=False):
                            self._send_json_error(
                                429,
                                "concurrency_limit_exceeded",
                                "Limite de concorrência do proxy atingido.",
                            )
                            return
                        try:
                            proxy._handle_post(self)
                        finally:
                            proxy._concurrency_sem.release()
                    finally:
                        proxy._unregister_handler()

            self._server = _LoopbackThreadingHTTPServer(("127.0.0.1", 0), _ProxyHandler)
            self._port = int(self._server.server_address[1])
            self._thread = threading.Thread(
                target=self._server.serve_forever,
                name=f"cockpit-egress-proxy-{self._provider}",
                daemon=True,
            )
            self._thread.start()
            self._started = True
            return f"http://127.0.0.1:{self._port}/{self._provider}/v1"

    def close(self, timeout: float = 5.0) -> bool:
        """Encerra o proxy, fecha conexões upstream ativas e aguarda todos os handlers."""
        deadline = time.monotonic() + max(0.1, timeout)
        with self._lock:
            self._closed = True
            srv = self._server
            thr = self._thread
            conns = list(self._active_conns)
            handlers = list(self._active_handlers)

        for conn in conns:
            with contextlib.suppress(OSError):
                if conn.sock is not None:
                    conn.sock.shutdown(socket.SHUT_RDWR)
            with contextlib.suppress(Exception):
                conn.close()

        if srv is not None:
            with contextlib.suppress(OSError):
                srv.shutdown()
            with contextlib.suppress(OSError):
                srv.server_close()

        if thr is not None:
            rem = max(0.0, deadline - time.monotonic())
            thr.join(timeout=rem)

        for h in handlers:
            rem = max(0.0, deadline - time.monotonic())
            if h.is_alive():
                h.join(timeout=rem)

        return not self.thread_alive

    def __enter__(self) -> LocalCredentialEgressProxy:
        self.start()
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

    def _validate_host_header(self, handler: Any) -> bool:
        host_vals = handler.headers.get_all("host") or []
        if len(host_vals) != 1:
            return False
        return host_vals[0].strip().lower() == f"127.0.0.1:{self._port}"

    def _validate_auth_headers(self, handler: Any) -> bool:
        expected_hdr = self._contract.auth_header
        for hdr_name in _ALL_AUTH_HEADERS:
            vals = handler.headers.get_all(hdr_name) or []
            if hdr_name != expected_hdr and vals:
                return False
            if hdr_name == expected_hdr and len(vals) != 1:
                return False

        raw_val = (handler.headers.get(expected_hdr) or "").strip()
        if self._contract.auth_scheme is not None:
            parts = raw_val.split(" ", 1)
            if len(parts) != 2 or parts[0] != self._contract.auth_scheme:
                return False
            candidate = parts[1].strip()
        else:
            candidate = raw_val

        if not candidate:
            return False
        return hmac.compare_digest(candidate, self._placeholder_token)

    def _validate_input_framing(self, handler: Any) -> tuple[int | None, tuple[int, str, str] | None]:
        te_vals = handler.headers.get_all("transfer-encoding") or []
        cl_vals = handler.headers.get_all("content-length") or []
        if te_vals and cl_vals:
            return None, (400, "ambiguous_framing", "Transfer-Encoding e Content-Length simultâneos rejeitados.")
        if te_vals:
            return None, (400, "unsupported_transfer_encoding", "Transfer-Encoding não suportado.")
        if len(cl_vals) > 1:
            return None, (400, "duplicate_content_length", "Múltiplos Content-Length rejeitados.")
        if len(cl_vals) == 0:
            return None, (411, "length_required", "Content-Length obrigatório.")
        raw_cl = cl_vals[0].strip()
        if not _DIGITS_RE.fullmatch(raw_cl):
            return None, (400, "invalid_content_length", "Content-Length malformado.")
        cl = int(raw_cl)
        if cl > self._max_request_bytes:
            return None, (413, "payload_too_large", "Payload excede o limite permitido.")
        return cl, None

    def _validate_path_and_query(self, raw_target: str) -> tuple[str, str, str | None] | None:
        if "\x00" in raw_target or "\\" in raw_target:
            return None
        parsed = urlsplit(raw_target)
        if parsed.scheme or parsed.netloc or parsed.fragment:
            return None

        raw_path = parsed.path
        decoded = unquote(raw_path)
        if (
            ".." in raw_path.split("/")
            or ".." in decoded.split("/")
            or "//" in raw_path
            or "//" in decoded
            or "\\" in decoded
        ):
            return None

        expected_prefix = f"/{self._provider}/v1"
        if not raw_path.startswith(expected_prefix):
            return None
        subpath = raw_path[len(expected_prefix) :]

        qs = parse_qs(parsed.query, keep_blank_values=True)
        for qk, qvals in qs.items():
            allowed_vals = self._contract.allowed_query.get(qk)
            if allowed_vals is None or len(qvals) != 1 or qvals[0] not in allowed_vals:
                return None

        path_model: str | None = None
        if self._contract.model_in_google_path:
            if not subpath.startswith("/models/") or not subpath.endswith(":streamGenerateContent"):
                return None
            raw_model = subpath[len("/models/") : -len(":streamGenerateContent")]
            try:
                path_model = normalize_model_for_provider("google", raw_model)
            except ValueError:
                return None
        else:
            if subpath != self._contract.fixed_subpath:
                return None

        upstream_path = f"{self._upstream_base_path}{subpath}"
        if parsed.query:
            upstream_path = f"{upstream_path}?{parsed.query}"
        return upstream_path, subpath, path_model

    def _handle_post(self, handler: Any) -> None:
        handler.close_connection = True
        if not self._validate_host_header(handler):
            handler._send_json_error(403, "invalid_host", "Host header não autorizado.")
            return
        if not self._validate_auth_headers(handler):
            handler._send_json_error(401, "invalid_proxy_auth", "Credencial do proxy inválida ou ausente.")
            return

        content_length, framing_err = self._validate_input_framing(handler)
        if framing_err is not None or content_length is None:
            st, code, msg = framing_err or (400, "invalid_framing", "Framing HTTP inválido.")
            handler._send_json_error(st, code, msg)
            return

        validated_route = self._validate_path_and_query(handler.path)
        if validated_route is None:
            handler._send_json_error(403, "route_not_allowed", "Rota ou query não autorizada pela política.")
            return
        upstream_path, _subpath, path_model = validated_route

        raw_body = handler.rfile.read(content_length)
        handler._body_consumed = True
        if len(raw_body) != content_length:
            handler._send_json_error(400, "incomplete_body", "Corpo da requisição incompleto.")
            return

        try:
            body_json = json.loads(raw_body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            handler._send_json_error(400, "invalid_json", "Corpo JSON inválido.")
            return
        if not isinstance(body_json, dict):
            handler._send_json_error(400, "invalid_json_type", "Corpo JSON deve ser um objeto.")
            return

        if self._contract.model_in_body:
            raw_model = body_json.get("model")
            if not isinstance(raw_model, str):
                handler._send_json_error(403, "model_missing_or_invalid", "Campo model ausente ou inválido.")
                return
            try:
                norm_model = normalize_model_for_provider(self._provider, raw_model)
            except ValueError:
                handler._send_json_error(403, "model_invalid", "Identificador de modelo inválido.")
                return
            if norm_model not in self._authorized_models:
                handler._send_json_error(403, "model_not_authorized", "Modelo não autorizado pela política.")
                return
        elif path_model is not None:
            if path_model not in self._authorized_models:
                handler._send_json_error(403, "model_not_authorized", "Modelo auxiliar ou não autorizado bloqueado.")
                return
            if "model" in body_json:
                raw_body_model = body_json.get("model")
                if not isinstance(raw_body_model, str):
                    handler._send_json_error(403, "model_invalid", "Campo model inválido.")
                    return
                try:
                    if normalize_model_for_provider("google", raw_body_model) != path_model:
                        handler._send_json_error(403, "model_mismatch", "Divergência de modelo entre rota e corpo.")
                        return
                except ValueError:
                    handler._send_json_error(403, "model_invalid", "Campo model inválido.")
                    return

        upstream_headers: dict[str, str] = {}
        for k, v in handler.headers.items():
            lk = k.lower()
            if lk in _HOP_BY_HOP_HEADERS or lk in _ALL_AUTH_HEADERS:
                continue
            upstream_headers[k] = v
        upstream_headers["Content-Length"] = str(len(raw_body))
        if self._contract.auth_scheme is not None:
            upstream_headers[self._contract.auth_header] = (
                f"{self._contract.auth_scheme} {self._real_credential}"
            )
        else:
            upstream_headers[self._contract.auth_header] = self._real_credential

        conn: http.client.HTTPConnection | None = None
        headers_sent = False
        try:
            if self._scheme == "https":
                conn = http.client.HTTPSConnection(
                    self._upstream_host,
                    self._upstream_port,
                    timeout=self._connect_timeout,
                    context=self._ssl_context,
                )
            else:
                conn = http.client.HTTPConnection(
                    self._upstream_host,
                    self._upstream_port,
                    timeout=self._connect_timeout,
                )
            if not self._register_conn(conn):
                handler._send_json_error(401, "proxy_closed", "Sessão de proxy encerrada.")
                return

            conn.request("POST", upstream_path, body=raw_body, headers=upstream_headers)
            if conn.sock is not None:
                conn.sock.settimeout(self._read_timeout)
            resp = conn.getresponse()

            if 300 <= resp.status < 400:
                handler._send_json_error(
                    502,
                    "upstream_redirect_blocked",
                    "Redirecionamento upstream bloqueado pela política de segurança.",
                )
                return

            # Política explícita fail-closed de framing upstream (RFC 9112):
            # - Rejeitar Transfer-Encoding + Content-Length simultâneos;
            # - Rejeitar múltiplos Transfer-Encoding ou codificações diferentes de 'chunked';
            # - Rejeitar múltiplos Content-Length ou Content-Length malformado;
            # - Rejeitar resposta sem framing explícito (nem Content-Length nem TE: chunked).
            upstream_te_vals = resp.headers.get_all("transfer-encoding") or []
            upstream_cl_vals = resp.headers.get_all("content-length") or []
            if upstream_te_vals and upstream_cl_vals:
                handler._send_json_error(
                    502,
                    "ambiguous_upstream_framing",
                    "Resposta upstream com Transfer-Encoding e Content-Length simultâneos rejeitada.",
                )
                return
            if len(upstream_te_vals) > 1:
                handler._send_json_error(
                    502,
                    "invalid_upstream_framing",
                    "Resposta upstream com múltiplos Transfer-Encoding rejeitada.",
                )
                return
            upstream_is_chunked = False
            if len(upstream_te_vals) == 1:
                if upstream_te_vals[0].strip().lower() != "chunked":
                    handler._send_json_error(
                        502,
                        "unsupported_upstream_transfer_encoding",
                        "Codificação Transfer-Encoding upstream não suportada.",
                    )
                    return
                upstream_is_chunked = True

            upstream_cl: int | None = None
            if len(upstream_cl_vals) > 1:
                handler._send_json_error(
                    502,
                    "invalid_upstream_framing",
                    "Resposta upstream com Content-Length duplicado.",
                )
                return
            if len(upstream_cl_vals) == 1:
                raw_ucl = upstream_cl_vals[0].strip()
                if not _DIGITS_RE.fullmatch(raw_ucl):
                    handler._send_json_error(
                        502,
                        "invalid_upstream_framing",
                        "Content-Length upstream inválido.",
                    )
                    return
                upstream_cl = int(raw_ucl)
                if upstream_cl > self._max_response_bytes:
                    handler._send_json_error(
                        502,
                        "response_too_large",
                        "Resposta upstream excede o limite permitido.",
                    )
                    return
            elif not upstream_is_chunked:
                handler._send_json_error(
                    502,
                    "missing_upstream_framing",
                    "Resposta upstream sem Content-Length ou Transfer-Encoding: chunked rejeitada.",
                )
                return

            handler.send_response(resp.status)
            for hk, hv in resp.getheaders():
                sanitized = sanitize_response_header(hk, hv)
                if sanitized is not None:
                    handler.send_header(sanitized[0], sanitized[1])
            if upstream_cl is not None:
                handler.send_header("Content-Length", str(upstream_cl))
            else:
                handler.send_header("Transfer-Encoding", "chunked")
            handler.send_header("Connection", "close")
            handler.end_headers()
            headers_sent = True

            total_bytes = 0
            completed_cleanly = False
            while True:
                if self.is_closed:
                    break
                chunk = resp.read(8192)
                if not chunk:
                    completed_cleanly = True
                    break
                total_bytes += len(chunk)
                if total_bytes > self._max_response_bytes:
                    break
                if upstream_cl is not None:
                    handler.wfile.write(chunk)
                else:
                    handler.wfile.write(f"{len(chunk):x}\r\n".encode("ascii") + chunk + b"\r\n")
                handler.wfile.flush()

            if completed_cleanly and upstream_cl is None and not self.is_closed:
                handler.wfile.write(b"0\r\n\r\n")
                handler.wfile.flush()
            elif not completed_cleanly or (upstream_cl is not None and total_bytes != upstream_cl):
                with contextlib.suppress(OSError):
                    handler.connection.shutdown(socket.SHUT_RDWR)
                with contextlib.suppress(OSError):
                    handler.connection.close()
        except TimeoutError:
            if not headers_sent:
                handler._send_json_error(504, "upstream_timeout", "Timeout na comunicação com o provedor upstream.")
            else:
                with contextlib.suppress(OSError):
                    handler.connection.shutdown(socket.SHUT_RDWR)
        except (BrokenPipeError, ConnectionResetError):
            return
        except (OSError, http.client.HTTPException, ssl.SSLError, ValueError) as exc:
            if not headers_sent:
                handler._send_json_error(
                    502,
                    "upstream_error",
                    f"Falha na comunicação upstream: {type(exc).__name__}",
                )
            else:
                with contextlib.suppress(OSError):
                    handler.connection.shutdown(socket.SHUT_RDWR)
                with contextlib.suppress(OSError):
                    handler.connection.close()
        finally:
            if conn is not None:
                self._unregister_conn(conn)
                with contextlib.suppress(Exception):
                    conn.close()
