"""Proxy HTTP local de diagnóstico para conciliação estrita OpenRouter vs NDJSON (fora da TCB)."""

from __future__ import annotations

import contextlib
import http.client
import json
import math
import threading
import urllib.parse
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from benchmarks.h1.runner import ParsedNdjsonMetrics

DEFAULT_OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1"
_HOP_BY_HOP_HEADERS = frozenset(
    {
        "connection",
        "keep-alive",
        "proxy-authenticate",
        "proxy-authorization",
        "te",
        "trailers",
        "transfer-encoding",
        "upgrade",
    }
)


def _is_non_neg_int(val: Any) -> bool:
    return isinstance(val, int) and not isinstance(val, bool) and val >= 0


def _is_non_neg_number(val: Any) -> bool:
    return (
        isinstance(val, (int, float))
        and not isinstance(val, bool)
        and math.isfinite(float(val))
        and float(val) >= 0.0
    )


@dataclass(frozen=True)
class ProxyUsageSummary:
    """Resumo thread-safe e sanitizado do tráfego HTTP observado pelo proxy."""

    request_count: int
    max_concurrent_requests: int
    status_codes: tuple[int, ...]
    prompt_tokens: int
    completion_tokens: int
    cached_tokens: int
    cache_write_tokens: int
    reasoning_tokens: int
    cost_usd: float | None
    cost_reported: bool
    parse_errors: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "request_count": self.request_count,
            "max_concurrent_requests": self.max_concurrent_requests,
            "status_codes": list(self.status_codes),
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "cached_tokens": self.cached_tokens,
            "cache_write_tokens": self.cache_write_tokens,
            "reasoning_tokens": self.reasoning_tokens,
            "cost_usd": self.cost_usd,
            "cost_reported": self.cost_reported,
            "parse_errors": list(self.parse_errors),
        }


def _extract_usage_from_json_bytes(raw_body: bytes) -> tuple[dict[str, Any] | None, str | None]:
    text = raw_body.decode("utf-8", errors="replace").strip()
    if not text:
        return None, "empty_response_body"
    try:
        payload = json.loads(text)
    except json.JSONDecodeError:
        return None, "invalid_json_response"
    if not isinstance(payload, dict):
        return None, "non_object_json_response"
    usage = payload.get("usage")
    if usage is None:
        return None, "missing_usage_in_json"
    if not isinstance(usage, dict):
        return None, "invalid_usage_object"
    return usage, None


def _extract_usage_from_sse_bytes(raw_body: bytes) -> tuple[dict[str, Any] | None, str | None]:
    text = raw_body.decode("utf-8", errors="replace")
    last_usage: dict[str, Any] | None = None
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith(":"):
            continue
        if not line.startswith("data:"):
            continue
        data_part = line[5:].strip()
        if data_part == "[DONE]":
            continue
        try:
            chunk = json.loads(data_part)
        except json.JSONDecodeError:
            return None, "invalid_sse_json_chunk"
        if not isinstance(chunk, dict):
            return None, "non_object_sse_chunk"
        if "usage" in chunk and chunk["usage"] is not None:
            if not isinstance(chunk["usage"], dict):
                return None, "invalid_sse_usage_object"
            last_usage = chunk["usage"]
    if last_usage is None:
        return None, "missing_usage_in_sse"
    return last_usage, None


def _extract_usage_from_http_response(
    content_type: str, raw_body: bytes
) -> tuple[dict[str, Any] | None, str | None]:
    ct_lower = content_type.lower()
    if "text/event-stream" in ct_lower or raw_body.lstrip().startswith(b"data:"):
        return _extract_usage_from_sse_bytes(raw_body)
    return _extract_usage_from_json_bytes(raw_body)


class DiagnosticOpenRouterProxy:
    """Proxy HTTP local em ``127.0.0.1:0`` que injeta a credencial real e audita ``usage``."""

    def __init__(
        self,
        *,
        real_credential: str,
        upstream_base_url: str = DEFAULT_OPENROUTER_BASE_URL,
        timeout_seconds: float = 120.0,
        max_spend_usd: float | None = None,
    ) -> None:
        if not real_credential or not real_credential.strip():
            raise ValueError("Credencial real obrigatória para DiagnosticOpenRouterProxy.")
        parsed = urllib.parse.urlsplit(upstream_base_url.rstrip("/"))
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise ValueError(f"upstream_base_url inválida: {upstream_base_url!r}")
        if parsed.scheme == "http" and parsed.hostname not in {"127.0.0.1", "localhost", "::1"}:
            raise ValueError("HTTP puro só é permitido em loopback local para testes.")

        self._real_credential = real_credential
        self._upstream_scheme = parsed.scheme
        self._upstream_host = parsed.hostname or ""
        self._upstream_port = parsed.port or (443 if parsed.scheme == "https" else 80)
        self._upstream_prefix = parsed.path.rstrip("/")
        self._timeout_seconds = timeout_seconds
        self._max_spend_usd = max_spend_usd

        self._lock = threading.Lock()
        self._request_count = 0
        self._active_requests = 0
        self._max_concurrent_requests = 0
        self._status_codes: list[int] = []
        self._prompt_tokens = 0
        self._completion_tokens = 0
        self._cached_tokens = 0
        self._cache_write_tokens = 0
        self._reasoning_tokens = 0
        self._cost_usd = 0.0
        self._any_cost_observed = False
        self._cost_reported_all = True
        self._any_usage_recorded = False
        self._parse_errors: list[str] = []

        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    @property
    def base_url(self) -> str:
        if self._server is None:
            raise RuntimeError("Proxy ainda não iniciado.")
        host, port = self._server.server_address[:2]
        return f"http://{host}:{port}"

    def __enter__(self) -> DiagnosticOpenRouterProxy:
        self.start()
        return self

    def __exit__(self, *_: object) -> None:
        self.stop()

    def start(self) -> None:
        if self._server is not None:
            return
        proxy = self

        class _Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return

            def _handle(self) -> None:
                proxy._forward_request(self)

            def do_GET(self) -> None:
                self._handle()

            def do_POST(self) -> None:
                self._handle()

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self._server.daemon_threads = True
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        srv = self._server
        if srv is not None:
            with contextlib.suppress(Exception):
                srv.shutdown()
            with contextlib.suppress(Exception):
                srv.server_close()
            self._server = None
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None

    def _forward_request(self, handler: BaseHTTPRequestHandler) -> None:
        budget_exceeded = False
        with self._lock:
            if self._max_spend_usd is not None and self._cost_usd >= self._max_spend_usd:
                budget_exceeded = True
                self._status_codes.append(402)
                self._parse_errors.append("proxy_budget_cap_exceeded")
            else:
                self._request_count += 1
                self._active_requests += 1
                if self._active_requests > self._max_concurrent_requests:
                    self._max_concurrent_requests = self._active_requests

        if budget_exceeded:
            content_len = int(handler.headers.get("Content-Length") or "0")
            if content_len > 0:
                _ = handler.rfile.read(content_len)
            err_payload = json.dumps({"error": {"message": "proxy_budget_cap_exceeded"}}).encode(
                "utf-8"
            )
            with contextlib.suppress(OSError):
                handler.send_response(402)
                handler.send_header("Content-Type", "application/json")
                handler.send_header("Content-Length", str(len(err_payload)))
                handler.send_header("Connection", "close")
                handler.end_headers()
                handler.wfile.write(err_payload)
            return

        conn: http.client.HTTPConnection | None = None
        try:
            content_len = int(handler.headers.get("Content-Length") or "0")
            body = handler.rfile.read(content_len) if content_len > 0 else b""

            req_split = urllib.parse.urlsplit(handler.path)
            target_path = f"{self._upstream_prefix}{req_split.path}"
            if req_split.query:
                target_path = f"{target_path}?{req_split.query}"

            up_headers: dict[str, str] = {}
            for k, v in handler.headers.items():
                kl = k.lower()
                if kl in _HOP_BY_HOP_HEADERS or kl in {"host", "authorization", "accept-encoding", "content-length"}:
                    continue
                up_headers[k] = v
            up_headers["Authorization"] = f"Bearer {self._real_credential}"
            up_headers["Accept-Encoding"] = "identity"
            if body:
                up_headers["Content-Length"] = str(len(body))

            if self._upstream_scheme == "https":
                conn = http.client.HTTPSConnection(
                    self._upstream_host,
                    self._upstream_port,
                    timeout=self._timeout_seconds,
                )
            else:
                conn = http.client.HTTPConnection(
                    self._upstream_host,
                    self._upstream_port,
                    timeout=self._timeout_seconds,
                )

            conn.request(handler.command, target_path, body=body if body else None, headers=up_headers)
            resp = conn.getresponse()
            resp_body = resp.read()
            resp_ct = resp.getheader("Content-Type", "")

            self._record_upstream_response(handler.command, resp.status, resp_ct, resp_body)

            handler.send_response(resp.status)
            for hk, hv in resp.getheaders():
                if hk.lower() in _HOP_BY_HOP_HEADERS or hk.lower() == "content-length":
                    continue
                handler.send_header(hk, hv)
            handler.send_header("Content-Length", str(len(resp_body)))
            handler.send_header("Connection", "close")
            handler.end_headers()
            handler.wfile.write(resp_body)
        except Exception as exc:  # noqa: BLE001
            with self._lock:
                self._status_codes.append(502)
                self._parse_errors.append(f"proxy_forward_error:{type(exc).__name__}")
            err_payload = json.dumps({"error": {"message": f"proxy_error:{type(exc).__name__}"}}).encode("utf-8")
            with contextlib.suppress(OSError):
                handler.send_response(502)
                handler.send_header("Content-Type", "application/json")
                handler.send_header("Content-Length", str(len(err_payload)))
                handler.send_header("Connection", "close")
                handler.end_headers()
                handler.wfile.write(err_payload)
        finally:
            if conn is not None:
                with contextlib.suppress(Exception):
                    conn.close()
            with self._lock:
                self._active_requests -= 1

    def _record_upstream_response(
        self, method: str, status: int, content_type: str, resp_body: bytes
    ) -> None:
        with self._lock:
            self._status_codes.append(status)
            if method != "POST":
                self._parse_errors.append(f"unexpected_http_method:{method}")
                return
            if status != 200:
                return
            usage, err = _extract_usage_from_http_response(content_type, resp_body)
            if err is not None or usage is None:
                self._parse_errors.append(err or "missing_usage")
                return

            pt = usage.get("prompt_tokens")
            ct = usage.get("completion_tokens")
            if not _is_non_neg_int(pt) or not _is_non_neg_int(ct):
                self._parse_errors.append("invalid_prompt_or_completion_tokens")
                return

            p_details = usage.get("prompt_tokens_details")
            cached = 0
            cache_write = 0
            if isinstance(p_details, dict):
                if p_details.get("cached_tokens") is not None:
                    if not _is_non_neg_int(p_details["cached_tokens"]):
                        self._parse_errors.append("invalid_cached_tokens")
                        return
                    cached = p_details["cached_tokens"]
                if p_details.get("cache_write_tokens") is not None:
                    if not _is_non_neg_int(p_details["cache_write_tokens"]):
                        self._parse_errors.append("invalid_cache_write_tokens")
                        return
                    cache_write = p_details["cache_write_tokens"]

            c_details = usage.get("completion_tokens_details")
            reasoning = 0
            if isinstance(c_details, dict) and c_details.get("reasoning_tokens") is not None:
                if not _is_non_neg_int(c_details["reasoning_tokens"]):
                    self._parse_errors.append("invalid_reasoning_tokens")
                    return
                reasoning = c_details["reasoning_tokens"]

            cost_val = usage.get("cost")
            if cost_val is not None:
                if not _is_non_neg_number(cost_val):
                    self._parse_errors.append("invalid_usage_cost")
                    return
                self._cost_usd += float(cost_val)
                self._any_cost_observed = True
            else:
                self._cost_reported_all = False

            self._any_usage_recorded = True
            self._prompt_tokens += pt
            self._completion_tokens += ct
            self._cached_tokens += cached
            self._cache_write_tokens += cache_write
            self._reasoning_tokens += reasoning

    def summary(self) -> ProxyUsageSummary:
        with self._lock:
            cost_reported = self._any_usage_recorded and self._cost_reported_all
            return ProxyUsageSummary(
                request_count=self._request_count,
                max_concurrent_requests=self._max_concurrent_requests,
                status_codes=tuple(self._status_codes),
                prompt_tokens=self._prompt_tokens,
                completion_tokens=self._completion_tokens,
                cached_tokens=self._cached_tokens,
                cache_write_tokens=self._cache_write_tokens,
                reasoning_tokens=self._reasoning_tokens,
                cost_usd=round(self._cost_usd, 10) if self._any_cost_observed else None,
                cost_reported=cost_reported,
                parse_errors=tuple(self._parse_errors),
            )


def reconcile_proxy_vs_ndjson(
    proxy_summary: ProxyUsageSummary,
    parsed_metrics: ParsedNdjsonMetrics,
    *,
    cost_tol: float = 1e-9,
) -> tuple[bool, list[str]]:
    """Concilia 1:1 o tráfego HTTP bruto do proxy contra o NDJSON ``step_finish``."""
    reasons: list[str] = []

    if proxy_summary.max_concurrent_requests > 1:
        reasons.append(f"concurrent_requests={proxy_summary.max_concurrent_requests}")
    if proxy_summary.request_count < 1:
        reasons.append("proxy_request_count_zero")
    if proxy_summary.parse_errors:
        reasons.append("proxy_parse_errors=" + ",".join(proxy_summary.parse_errors))
    if not proxy_summary.status_codes or any(code != 200 for code in proxy_summary.status_codes):
        reasons.append(f"non_200_status_codes={list(proxy_summary.status_codes)}")

    if parsed_metrics.tokens_source != "PROVIDER_REPORTED":
        reasons.append(f"ndjson_tokens_source={parsed_metrics.tokens_source}")
        return False, reasons

    expected_input = (
        proxy_summary.prompt_tokens
        - proxy_summary.cached_tokens
        - proxy_summary.cache_write_tokens
    )
    expected_output = proxy_summary.completion_tokens - proxy_summary.reasoning_tokens

    if parsed_metrics.input_uncached != expected_input:
        reasons.append(
            f"input_mismatch:ndjson={parsed_metrics.input_uncached}!="
            f"proxy_uncached={expected_input}"
        )
    if parsed_metrics.output != expected_output:
        reasons.append(
            f"output_mismatch:ndjson={parsed_metrics.output}!="
            f"proxy_output={expected_output}"
        )

    ndjson_reasoning = parsed_metrics.reasoning or 0
    if ndjson_reasoning != proxy_summary.reasoning_tokens:
        reasons.append(
            f"reasoning_mismatch:ndjson={parsed_metrics.reasoning}!="
            f"proxy={proxy_summary.reasoning_tokens}"
        )

    ndjson_cache_read = parsed_metrics.cache_read or 0
    if ndjson_cache_read != proxy_summary.cached_tokens:
        reasons.append(
            f"cache_read_mismatch:ndjson={parsed_metrics.cache_read}!="
            f"proxy={proxy_summary.cached_tokens}"
        )

    ndjson_cache_write = parsed_metrics.cache_write or 0
    if ndjson_cache_write != proxy_summary.cache_write_tokens:
        reasons.append(
            f"cache_write_mismatch:ndjson={parsed_metrics.cache_write}!="
            f"proxy={proxy_summary.cache_write_tokens}"
        )

    if (
        not proxy_summary.cost_reported
        or proxy_summary.cost_usd is None
        or parsed_metrics.cost_source != "PROVIDER_REPORTED"
        or parsed_metrics.cost_usd is None
    ):
        reasons.append(
            f"cost_unreported:proxy={proxy_summary.cost_reported},ndjson={parsed_metrics.cost_source}"
        )
    elif abs(float(parsed_metrics.cost_usd) - float(proxy_summary.cost_usd)) > cost_tol:
        reasons.append(
            f"cost_mismatch:ndjson={parsed_metrics.cost_usd}!=proxy={proxy_summary.cost_usd}"
        )

    return len(reasons) == 0, reasons
