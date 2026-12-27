"""Testes da Onda 1B (AUD-003): LocalCredentialEgressProxy e redação contextual."""

from __future__ import annotations

import base64
import contextlib
import http.client
import http.server
import json
import os
import shutil
import socket
import socketserver
import subprocess
import threading
import time
from pathlib import Path
from typing import Any
from urllib.parse import quote

import pytest

from cockpit.domain.security import build_contextual_secrets, redact_secrets
from cockpit.services.agent_gateway import AgentProposalRequest, AgentProposalStatus
from cockpit.services.egress_proxy import (
    EgressProxyError,
    LocalCredentialEgressProxy,
    normalize_model_for_provider,
)
from cockpit.services.opencode_adapter import (
    OpenCodeAdapter,
    OpenCodeInvocation,
    OpenCodeRawProcessResult,
)


class _MockUpstreamServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True


def _start_mock_upstream(
    *,
    mode: str = "ok",
    delay_seconds: float = 0.0,
) -> tuple[_MockUpstreamServer, int, list[dict[str, Any]]]:
    recorded: list[dict[str, Any]] = []

    class _Handler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: Any) -> None:
            return

        def do_POST(self) -> None:
            length = int(self.headers.get("content-length") or "0")
            body = self.rfile.read(length) if length > 0 else b""
            recorded.append(
                {
                    "path": self.path,
                    "headers": {k.lower(): v for k, v in self.headers.items()},
                    "body": json.loads(body.decode("utf-8")) if body else {},
                }
            )
            if delay_seconds > 0:
                time.sleep(delay_seconds)
            if mode == "redirect":
                self.send_response(302)
                self.send_header("Location", "https://evil.example/steal")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            if mode == "upstream_400":
                payload = json.dumps({"error": "bad_request"}).encode("utf-8")
                self.send_response(400)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
                return
            if mode == "sse_fragmented":
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Transfer-Encoding", "chunked")
                self.end_headers()
                chunks = [
                    b"data: {\"choices\":[{\"delta\":{\"content\":\"MO",
                    b"CK_OK\"}}]}\n\ndata: [DONE]\n\n",
                ]
                for ch in chunks:
                    self.wfile.write(f"{len(ch):X}\r\n".encode("ascii") + ch + b"\r\n")
                    self.wfile.flush()
                self.wfile.write(b"0\r\n\r\n")
                self.wfile.flush()
                return

            payload = json.dumps({"ok": True, "path": self.path}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

    srv = _MockUpstreamServer(("127.0.0.1", 0), _Handler)
    port = int(srv.server_address[1])
    thr = threading.Thread(target=srv.serve_forever, daemon=True)
    thr.start()
    return srv, port, recorded


def _post_proxy(
    port: int,
    path: str,
    body: dict[str, Any] | bytes,
    headers: dict[str, str] | None = None,
    *,
    method: str = "POST",
) -> tuple[int, bytes, dict[str, str]]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5.0)
    try:
        raw = body if isinstance(body, bytes) else json.dumps(body).encode("utf-8")
        req_headers = {"Content-Type": "application/json", **(headers or {})}
        conn.request(method, path, body=raw if method == "POST" else None, headers=req_headers)
        resp = conn.getresponse()
        data = resp.read()
        return resp.status, data, {k.lower(): v for k, v in resp.getheaders()}
    finally:
        conn.close()


@pytest.mark.parametrize(
    ("provider", "auth_model", "req_path", "req_model", "auth_hdr", "expected_upstream_hdr"),
    [
        (
            "openrouter",
            "openrouter/openai/gpt-4o-mini",
            "/openrouter/v1/chat/completions",
            "openai/gpt-4o-mini",
            "authorization",
            "Bearer real-secret-openrouter-12345",
        ),
        (
            "openai",
            "openai/gpt-4o-mini",
            "/openai/v1/responses",
            "gpt-4o-mini",
            "authorization",
            "Bearer real-secret-openai-12345",
        ),
        (
            "anthropic",
            "anthropic/claude-3-5-sonnet-20241022",
            "/anthropic/v1/messages?beta=true",
            "claude-3-5-sonnet-20241022",
            "x-api-key",
            "real-secret-anthropic-12345",
        ),
        (
            "google",
            "google/gemini-2.5-flash",
            "/google/v1/models/gemini-2.5-flash:streamGenerateContent?alt=sse",
            "gemini-2.5-flash",
            "x-goog-api-key",
            "real-secret-google-12345",
        ),
        (
            "groq",
            "groq/llama-3.3-70b-versatile",
            "/groq/v1/chat/completions",
            "llama-3.3-70b-versatile",
            "authorization",
            "Bearer real-secret-groq-12345",
        ),
    ],
)
def test_proxy_all_five_providers_inject_real_credential_only_upstream(
    provider: str,
    auth_model: str,
    req_path: str,
    req_model: str,
    auth_hdr: str,
    expected_upstream_hdr: str,
) -> None:
    srv, up_port, recorded = _start_mock_upstream(mode="ok")
    try:
        real_key = expected_upstream_hdr.removeprefix("Bearer ")
        with LocalCredentialEgressProxy(
            provider=provider,
            authorized_models=(auth_model,),
            real_credential=real_key,
            upstream_base_url=f"http://127.0.0.1:{up_port}/v1",
            allow_loopback_http_for_test=True,
        ) as proxy:
            hdr_val = (
                f"Bearer {proxy.placeholder_token}"
                if auth_hdr == "authorization"
                else proxy.placeholder_token
            )
            body = {} if provider == "google" else {"model": req_model, "stream": True}
            status, _data, _resp_hdrs = _post_proxy(
                proxy.port, req_path, body, {auth_hdr: hdr_val}
            )
            assert status == 200
            assert len(recorded) == 1
            assert recorded[0]["headers"][auth_hdr] == expected_upstream_hdr
            assert proxy.placeholder_token not in json.dumps(recorded[0])
    finally:
        srv.shutdown()
        srv.server_close()


def test_proxy_auth_rejects_missing_wrong_duplicate_conflicting_and_cross_exec_tokens() -> None:
    srv, up_port, recorded = _start_mock_upstream(mode="ok")
    try:
        with LocalCredentialEgressProxy(
            provider="openai",
            authorized_models=("openai/gpt-4o-mini",),
            real_credential="sk-real-key-01234567890123456789",
            upstream_base_url=f"http://127.0.0.1:{up_port}/v1",
            allow_loopback_http_for_test=True,
        ) as proxy1, LocalCredentialEgressProxy(
            provider="openai",
            authorized_models=("openai/gpt-4o-mini",),
            real_credential="sk-real-key-other-012345678901234",
            upstream_base_url=f"http://127.0.0.1:{up_port}/v1",
            allow_loopback_http_for_test=True,
        ) as proxy2:
            assert proxy1.placeholder_token != proxy2.placeholder_token
            body = {"model": "gpt-4o-mini"}

            # Ausente, incorreto, token de outra execução, conflitante
            for hdrs in (
                {},
                {"Authorization": "Bearer wrong-token"},
                {"Authorization": f"Bearer {proxy2.placeholder_token}"},
                {
                    "Authorization": f"Bearer {proxy1.placeholder_token}",
                    "x-api-key": "extra",
                },
            ):
                status, _data, _ = _post_proxy(proxy1.port, "/openai/v1/responses", body, hdrs)
                assert status == 401

            # Header duplicado via socket raw
            with socket.create_connection(("127.0.0.1", proxy1.port), timeout=5.0) as sock:
                raw_req = (
                    f"POST /openai/v1/responses HTTP/1.1\r\n"
                    f"Host: 127.0.0.1:{proxy1.port}\r\n"
                    f"Authorization: Bearer {proxy1.placeholder_token}\r\n"
                    f"Authorization: Bearer {proxy1.placeholder_token}\r\n"
                    f"Content-Type: application/json\r\n"
                    f"Content-Length: 23\r\n\r\n"
                    f'{{"model":"gpt-4o-mini"}}'
                ).encode()
                sock.sendall(raw_req)
                resp_line = sock.recv(1024).decode("utf-8", errors="replace")
                assert "401" in resp_line.splitlines()[0]

            assert recorded == []
    finally:
        srv.shutdown()
        srv.server_close()


def test_proxy_policy_routing_model_pinning_google_aux_and_redirect_block() -> None:
    srv, up_port, recorded = _start_mock_upstream(mode="redirect")
    try:
        with LocalCredentialEgressProxy(
            provider="google",
            authorized_models=("google/gemini-2.5-flash",),
            real_credential="AIzaSyRealKey01234567890123456789012345",
            upstream_base_url=f"http://127.0.0.1:{up_port}/v1",
            allow_loopback_http_for_test=True,
        ) as g_proxy:
            hdrs = {"x-goog-api-key": g_proxy.placeholder_token}
            # Modelo auxiliar Google bloqueado
            st_aux, _, _ = _post_proxy(
                g_proxy.port,
                "/google/v1/models/gemini-flash-lite-latest:streamGenerateContent?alt=sse",
                {},
                hdrs,
            )
            assert st_aux == 403

            # Path traversal e query maliciosa bloqueados
            for bad_path in (
                "/google/v1/models/../gemini-2.5-flash:streamGenerateContent?alt=sse",
                "/google/v1/models/%2e%2e/gemini-2.5-flash:streamGenerateContent?alt=sse",
                "/google/v1/models/gemini-2.5-flash:streamGenerateContent?key=stolen",
                "/google/v1/models/gemini-2.5-flash:generateContent",
            ):
                st, _, _ = _post_proxy(g_proxy.port, bad_path, {}, hdrs)
                assert st == 403

            # Host manipulado bloqueado
            st_host, _, _ = _post_proxy(
                g_proxy.port,
                "/google/v1/models/gemini-2.5-flash:streamGenerateContent?alt=sse",
                {},
                {**hdrs, "Host": "evil.example:443"},
            )
            assert st_host == 403

            # Redirect 3xx do upstream é bloqueado sem seguir (502)
            st_redir, data_redir, _ = _post_proxy(
                g_proxy.port,
                "/google/v1/models/gemini-2.5-flash:streamGenerateContent?alt=sse",
                {},
                hdrs,
            )
            assert st_redir == 502
            assert b"upstream_redirect_blocked" in data_redir
            assert len(recorded) == 1
    finally:
        srv.shutdown()
        srv.server_close()


def test_proxy_requires_https_in_production_and_rejects_websocket_upgrade() -> None:
    with pytest.raises(EgressProxyError, match="HTTPS"):
        LocalCredentialEgressProxy(
            provider="openai",
            authorized_models=("openai/gpt-4o-mini",),
            real_credential="sk-real-key-01234567890123456789",
            upstream_base_url="http://api.openai.com/v1",
        )

    srv, up_port, recorded = _start_mock_upstream(mode="sse_fragmented")
    try:
        with LocalCredentialEgressProxy(
            provider="openai",
            authorized_models=("openai/gpt-4o-mini",),
            real_credential="sk-real-key-01234567890123456789",
            upstream_base_url=f"http://127.0.0.1:{up_port}/v1",
            allow_loopback_http_for_test=True,
        ) as proxy:
            # WebSocket upgrade explicitamente rejeitado
            st_ws, data_ws, _ = _post_proxy(
                proxy.port,
                "/openai/v1/responses",
                {},
                {
                    "Authorization": f"Bearer {proxy.placeholder_token}",
                    "Upgrade": "websocket",
                    "Connection": "Upgrade",
                },
                method="GET",
            )
            assert st_ws == 403
            assert b"websocket_upgrade_blocked" in data_ws
            assert recorded == []

            # Streaming SSE fragmentado funciona normalmente
            st_sse, data_sse, _ = _post_proxy(
                proxy.port,
                "/openai/v1/responses",
                {"model": "gpt-4o-mini", "stream": True},
                {"Authorization": f"Bearer {proxy.placeholder_token}"},
            )
            assert st_sse == 200
            assert b"MOCK_OK" in data_sse
    finally:
        srv.shutdown()
        srv.server_close()


def test_proxy_timeout_payload_limit_and_lifecycle_revocation() -> None:
    srv, up_port, _ = _start_mock_upstream(mode="ok", delay_seconds=1.2)
    try:
        proxy = LocalCredentialEgressProxy(
            provider="groq",
            authorized_models=("groq/llama-3.3-70b-versatile",),
            real_credential="gsk_real_key_01234567890123456789",
            upstream_base_url=f"http://127.0.0.1:{up_port}/v1",
            read_timeout_seconds=0.3,
            max_request_bytes=128,
            allow_loopback_http_for_test=True,
        )
        proxy.start()
        port = proxy.port
        hdrs = {"Authorization": f"Bearer {proxy.placeholder_token}"}

        # Payload acima do limite -> 413
        st_big, _, _ = _post_proxy(
            port,
            "/groq/v1/chat/completions",
            {"model": "llama-3.3-70b-versatile", "pad": "x" * 300},
            hdrs,
        )
        assert st_big == 413

        # Timeout upstream -> 504 sem vazar segredo
        st_to, data_to, _ = _post_proxy(
            port,
            "/groq/v1/chat/completions",
            {"model": "llama-3.3-70b-versatile"},
            hdrs,
        )
        assert st_to == 504
        assert b"gsk_real_key" not in data_to

        # Encerramento determinístico: thread morta e porta fechada
        assert proxy.close() is True
        assert proxy.is_closed is True
        assert proxy.thread_alive is False
        with pytest.raises(OSError):
            socket.create_connection(("127.0.0.1", port), timeout=1.0)
    finally:
        srv.shutdown()
        srv.server_close()


def test_normalize_model_rejects_traversal_and_unexpected_prefixes() -> None:
    assert normalize_model_for_provider("openrouter", "openrouter/openai/gpt-4o-mini") == "openai/gpt-4o-mini"
    assert normalize_model_for_provider("openai", "openai/gpt-4o-mini") == "gpt-4o-mini"
    for bad in ("", "../gpt", "anthropic/gpt-4o-mini", "gpt 4o", "openrouter/openrouter/x"):
        with pytest.raises(ValueError):
            normalize_model_for_provider("openrouter" if "openrouter" in bad else "openai", bad)


def test_redact_secrets_static_groq_and_contextual_variants() -> None:
    gsk = "gsk_AbCdEfGhIjKlMnOpQrStUvWxYz0123"
    sk = "sk-proj-AbCdEfGhIjKlMnOpQrStUvWxYz01"
    sk_or = "sk-or-v1-AbCdEfGhIjKlMnOpQrStUvWxYz01"
    aiza = "AIzaSyAbCdEfGhIjKlMnOpQrStUvWxYz0123456"
    bearer = "Bearer super_secret_bearer_token_123456"
    custom = "custom-tok+en/123456"

    for sample in (gsk, sk, sk_or, aiza, bearer):
        assert "[REDACTED:" in redact_secrets(sample)
        assert sample not in redact_secrets(sample)

    assert redact_secrets("gsk_short") == "gsk_short"
    assert redact_secrets("texto normal sem segredo") == "texto normal sem segredo"
    assert redact_secrets("") == ""

    ctx = build_contextual_secrets(custom, "", "short", custom)
    assert ctx == (custom,)
    url_v = quote(custom, safe="")
    b64_v = base64.b64encode(custom.encode("utf-8")).decode("ascii")
    leaked_text = f"raw={custom} url={url_v} b64={b64_v}"
    sanitized = redact_secrets(leaked_text, extra_secrets=ctx)
    assert custom not in sanitized
    assert url_v not in sanitized
    assert b64_v not in sanitized
    assert sanitized.count("[REDACTED:contextual_secret]") == 3


def test_opencode_adapter_local_only_never_starts_proxy_and_blocks_leaked_placeholder() -> None:
    captured_cfgs: list[dict[str, Any]] = []
    captured_envs: list[dict[str, str]] = []

    def _runner_local(inv: OpenCodeInvocation) -> OpenCodeRawProcessResult:
        captured_envs.append(dict(inv.env))
        captured_cfgs.append(json.loads(inv.opencode_config_path.read_text(encoding="utf-8")))
        return OpenCodeRawProcessResult(
            exit_code=0,
            stdout_bytes=json.dumps(
                {
                    "proposal_kind": "draft_plan",
                    "proposed_plan": {"steps": ["ok"]},
                    "proposed_patch_summary": "ok",
                    "proposed_files": [],
                }
            ).encode("utf-8"),
            stderr_bytes=b"",
            output_truncated=False,
            stream_readers_finished=True,
        )

    adapter = OpenCodeAdapter(
        egress_verifier=lambda _req, _cfg: None,
        opencode_exe="opencode",
        env_source={"COCKPIT_OPENCODE_ENABLED": "1", "OPENAI_API_KEY": "sk-real-must-not-appear-123456"},
        runner=_runner_local,
    )
    res_local = adapter.generate_proposal(
        AgentProposalRequest(
            project_id="p1",
            mission_id="m1",
            envelope_id="e1",
            compiled_context="ctx",
            objective="obj",
            model="openai/gpt-4o-mini",
            provider="openai",
            endpoint="https://api.openai.com/v1",
            egress_mode="local_only",
        )
    )
    assert res_local.status == AgentProposalStatus.PROPOSAL_READY
    assert "provider" not in captured_cfgs[-1]
    assert "OPENAI_API_KEY" not in captured_envs[-1]

    # Placeholder vazado no stdout -> SECRET_BLOCKED + sanitizado
    def _runner_leak(inv: OpenCodeInvocation) -> OpenCodeRawProcessResult:
        cfg = json.loads(inv.opencode_config_path.read_text(encoding="utf-8"))
        ph = cfg["provider"]["openai"]["options"]["apiKey"]
        return OpenCodeRawProcessResult(
            exit_code=0,
            stdout_bytes=f"leaked placeholder {ph}".encode(),
            stderr_bytes=b"",
            output_truncated=False,
            stream_readers_finished=True,
        )

    adapter_cloud = OpenCodeAdapter(
        egress_verifier=lambda _req, _cfg: None,
        opencode_exe="opencode",
        env_source={"COCKPIT_OPENCODE_ENABLED": "1", "OPENAI_API_KEY": "sk-real-must-not-appear-123456"},
        runner=_runner_leak,
    )
    res_leak = adapter_cloud.generate_proposal(
        AgentProposalRequest(
            project_id="p1",
            mission_id="m1",
            envelope_id="e1",
            compiled_context="ctx",
            objective="obj",
            model="openai/gpt-4o-mini",
            provider="openai",
            endpoint="https://api.openai.com/v1",
            egress_mode="cloud_allowlisted",
        )
    )
    assert res_leak.status == AgentProposalStatus.SECRET_BLOCKED
    assert "[REDACTED:contextual_secret]" in res_leak.sanitized_stdout


@pytest.mark.external_cli
def test_opencode_v230_openai_websocket_rejection_and_sse_fallback_real(tmp_path: Path) -> None:
    """Integração real com opencode v2.3.0 se instalado: prova rejeição WS e fallback POST SSE."""
    opencode_exe = shutil.which("opencode")
    if not opencode_exe:
        pytest.skip("opencode CLI não instalado neste ambiente")

    # Verifica se opencode consegue iniciar serve no ambiente (ex.: sem restrições de sandbox externo)
    upstream_hits: list[str] = []

    def _on_post(handler: http.server.BaseHTTPRequestHandler) -> None:
        upstream_hits.append(handler.headers.get("authorization", ""))
        _serve_openai_sse(handler)

    srv = _MockUpstreamServer(
        ("127.0.0.1", 0),
        type(
            "_OpenAIResponsesMock",
            (http.server.BaseHTTPRequestHandler,),
            {
                "protocol_version": "HTTP/1.1",
                "log_message": lambda self, *a: None,
                "do_POST": _on_post,
            },
        ),
    )
    up_port = int(srv.server_address[1])
    thr = threading.Thread(target=srv.serve_forever, daemon=True)
    thr.start()

    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=str(repo_dir), check=True)
    (repo_dir / "README.md").write_text("hi\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo_dir), "add", "README.md"], check=True)
    subprocess.run(
        [
            "git",
            "-C",
            str(repo_dir),
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@e.com",
            "commit",
            "-q",
            "-m",
            "init",
        ],
        check=True,
    )

    real_secret = "sk-real-openai-test-only-012345678901234"
    adapter = OpenCodeAdapter(
        opencode_exe=opencode_exe,
        egress_verifier=lambda _req, _cfg: None,
        env_source={
            **{k: os.environ[k] for k in ("COMSPEC", "OS", "PATH", "PATHEXT", "PROCESSOR_ARCHITECTURE", "SYSTEMDRIVE", "SYSTEMROOT", "WINDIR") if k in os.environ},
            "COCKPIT_OPENCODE_ENABLED": "1",
            "OPENAI_API_KEY": real_secret,
        },
        provider="openai",
        endpoint=f"http://127.0.0.1:{up_port}/v1",
        allow_loopback_http_for_test=True,
    )
    try:
        res = adapter.generate_proposal(
            AgentProposalRequest(
                project_id="p1",
                mission_id="m1",
                envelope_id="e1",
                compiled_context="ctx",
                objective="Retorne proposal",
                model="openai/gpt-4o-mini",
                provider="openai",
                endpoint=f"http://127.0.0.1:{up_port}/v1",
                egress_mode="cloud_allowlisted",
                timeout_seconds=45,
                repo_root=repo_dir,
            )
        )
        assert res.cleanup_verified is True
        assert len(upstream_hits) >= 1
        assert all(h == f"Bearer {real_secret}" for h in upstream_hits)
        assert res.status == AgentProposalStatus.PROPOSAL_READY
        assert res.termination_state == "termination_confirmed"
        assert res.output_truncated is False
        assert res.proposed_plan == {"steps": ["fallback_sse_ok"]}
        assert real_secret not in res.sanitized_stdout
        assert real_secret not in res.sanitized_stderr
    finally:
        srv.shutdown()
        srv.server_close()


def _serve_openai_sse(handler: http.server.BaseHTTPRequestHandler) -> None:
    length = int(handler.headers.get("content-length") or "0")
    if length > 0:
        handler.rfile.read(length)
    proposal_json = json.dumps(
        {
            "proposal_kind": "draft_plan",
            "proposed_plan": {"steps": ["fallback_sse_ok"]},
            "proposed_patch_summary": "ok",
            "proposed_files": [],
        }
    )
    resp_obj = {
        "id": "resp_1",
        "object": "response",
        "status": "completed",
        "output": [
            {
                "id": "msg_1",
                "type": "message",
                "status": "completed",
                "role": "assistant",
                "content": [{"type": "output_text", "text": proposal_json, "annotations": []}],
            }
        ],
        "usage": {"input_tokens": 2, "output_tokens": 1, "total_tokens": 3},
    }
    events = [
        ("response.created", {"type": "response.created", "response": {"id": "resp_1", "object": "response", "status": "in_progress"}}),
        ("response.output_item.added", {"type": "response.output_item.added", "output_index": 0, "item": {"id": "msg_1", "type": "message", "status": "in_progress", "role": "assistant", "content": []}}),
        ("response.content_part.added", {"type": "response.content_part.added", "item_id": "msg_1", "output_index": 0, "content_index": 0, "part": {"type": "output_text", "text": "", "annotations": []}}),
        ("response.output_text.delta", {"type": "response.output_text.delta", "item_id": "msg_1", "output_index": 0, "content_index": 0, "delta": proposal_json}),
        ("response.output_text.done", {"type": "response.output_text.done", "item_id": "msg_1", "output_index": 0, "content_index": 0, "text": proposal_json}),
        ("response.content_part.done", {"type": "response.content_part.done", "item_id": "msg_1", "output_index": 0, "content_index": 0, "part": {"type": "output_text", "text": proposal_json, "annotations": []}}),
        ("response.output_item.done", {"type": "response.output_item.done", "output_index": 0, "item": resp_obj["output"][0]}),
        ("response.completed", {"type": "response.completed", "response": resp_obj}),
    ]
    payload = "".join(f"event: {ev}\ndata: {json.dumps(obj)}\n\n" for ev, obj in events).encode("utf-8")
    handler.send_response(200)
    handler.send_header("Content-Type", "text/event-stream")
    handler.send_header("Content-Length", str(len(payload)))
    handler.end_headers()
    handler.wfile.write(payload)


def test_proxy_response_header_allowlist_and_crlf_protection() -> None:
    import ssl

    from cockpit.services.egress_proxy import sanitize_response_header

    assert sanitize_response_header("Content-Type", "application/json") == (
        "content-type",
        "application/json",
    )
    assert sanitize_response_header("Content-Type", "text/event-stream; charset=utf-8") == (
        "content-type",
        "text/event-stream; charset=utf-8",
    )
    assert sanitize_response_header("Cache-Control", "no-cache, no-store, evil=1") == (
        "cache-control",
        "no-cache, no-store",
    )
    assert sanitize_response_header("Retry-After", "42") == ("retry-after", "42")
    assert sanitize_response_header("X-Evil-Header", "val") is None
    assert sanitize_response_header("Set-Cookie", "a=b") is None
    assert sanitize_response_header("Content-Type", "text/plain\r\nX-Injected: 1") is None
    assert sanitize_response_header("Content-Type", "text/plain\x00") is None
    assert sanitize_response_header("Content-Type", "application/octet-stream") is None

    # TLS inseguro rejeitado em produção
    bad_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    bad_ctx.check_hostname = False
    bad_ctx.verify_mode = ssl.CERT_NONE
    with pytest.raises(EgressProxyError, match="TLS inseguro"):
        LocalCredentialEgressProxy(
            provider="openai",
            authorized_models=("openai/gpt-4o-mini",),
            real_credential="sk-real-key-01234567890123456789",
            upstream_base_url="https://api.openai.com/v1",
            ssl_context=bad_ctx,
        )


def test_proxy_input_framing_rejects_duplicate_te_ambiguous_and_pipelined_bytes() -> None:
    srv, up_port, recorded = _start_mock_upstream(mode="ok")
    try:
        with LocalCredentialEgressProxy(
            provider="openai",
            authorized_models=("openai/gpt-4o-mini",),
            real_credential="sk-real-key-01234567890123456789",
            upstream_base_url=f"http://127.0.0.1:{up_port}/v1",
            allow_loopback_http_for_test=True,
        ) as proxy:
            raw_cases = [
                # Content-Length duplicado
                (
                    f"POST /openai/v1/responses HTTP/1.1\r\n"
                    f"Host: 127.0.0.1:{proxy.port}\r\n"
                    f"Authorization: Bearer {proxy.placeholder_token}\r\n"
                    f"Content-Length: 23\r\n"
                    f"Content-Length: 23\r\n\r\n"
                    f'{{"model":"gpt-4o-mini"}}'
                ),
                # Transfer-Encoding não suportado
                (
                    f"POST /openai/v1/responses HTTP/1.1\r\n"
                    f"Host: 127.0.0.1:{proxy.port}\r\n"
                    f"Authorization: Bearer {proxy.placeholder_token}\r\n"
                    f"Transfer-Encoding: chunked\r\n\r\n"
                    f"17\r\n{{\"model\":\"gpt-4o-mini\"}}\r\n0\r\n\r\n"
                ),
                # Ambíguo: Transfer-Encoding + Content-Length + tentativa de pipelining
                (
                    f"POST /openai/v1/responses HTTP/1.1\r\n"
                    f"Host: 127.0.0.1:{proxy.port}\r\n"
                    f"Authorization: Bearer {proxy.placeholder_token}\r\n"
                    f"Transfer-Encoding: chunked\r\n"
                    f"Content-Length: 23\r\n\r\n"
                    f'{{"model":"gpt-4o-mini"}}'
                    f"POST /openai/v1/responses HTTP/1.1\r\nHost: 127.0.0.1:{proxy.port}\r\n\r\n"
                ),
            ]
            for raw_req in raw_cases:
                with socket.create_connection(("127.0.0.1", proxy.port), timeout=5.0) as sock:
                    sock.sendall(raw_req.encode("utf-8"))
                    chunks = []
                    while True:
                        data = sock.recv(4096)
                        if not data:
                            break
                        chunks.append(data)
                    full_resp = b"".join(chunks).decode("utf-8", errors="replace")
                    assert full_resp.startswith("HTTP/1.1 400 ")
                    # Conexão encerrada após erro: apenas uma resposta HTTP
                    assert full_resp.count("HTTP/1.1 ") == 1

            assert recorded == []
    finally:
        srv.shutdown()
        srv.server_close()


def test_proxy_response_truncation_detected_and_utf8_chunked_sse_preserved() -> None:
    # 1. Resposta com Content-Length > max_response_bytes -> 502 antes dos headers
    srv_ok, up_port_ok, _ = _start_mock_upstream(mode="ok")
    try:
        with LocalCredentialEgressProxy(
            provider="openai",
            authorized_models=("openai/gpt-4o-mini",),
            real_credential="sk-real-key-01234567890123456789",
            upstream_base_url=f"http://127.0.0.1:{up_port_ok}/v1",
            max_response_bytes=10,
            allow_loopback_http_for_test=True,
        ) as proxy_small:
            st, data, _ = _post_proxy(
                proxy_small.port,
                "/openai/v1/responses",
                {"model": "gpt-4o-mini"},
                {"Authorization": f"Bearer {proxy_small.placeholder_token}"},
            )
            assert st == 502
            assert b"response_too_large" in data
    finally:
        srv_ok.shutdown()
        srv_ok.server_close()

    # 2. Resposta chunked excedendo max_response_bytes -> cliente detecta IncompleteRead
    srv_sse, up_port_sse, _ = _start_mock_upstream(mode="sse_fragmented")
    try:
        with LocalCredentialEgressProxy(
            provider="openai",
            authorized_models=("openai/gpt-4o-mini",),
            real_credential="sk-real-key-01234567890123456789",
            upstream_base_url=f"http://127.0.0.1:{up_port_sse}/v1",
            max_response_bytes=20,
            allow_loopback_http_for_test=True,
        ) as proxy_trunc:
            conn = http.client.HTTPConnection("127.0.0.1", proxy_trunc.port, timeout=5.0)
            try:
                conn.request(
                    "POST",
                    "/openai/v1/responses",
                    body=json.dumps({"model": "gpt-4o-mini", "stream": True}),
                    headers={
                        "Content-Type": "application/json",
                        "Authorization": f"Bearer {proxy_trunc.placeholder_token}",
                    },
                )
                resp = conn.getresponse()
                with pytest.raises(http.client.IncompleteRead):
                    resp.read()
            finally:
                conn.close()
    finally:
        srv_sse.shutdown()
        srv_sse.server_close()


def test_proxy_shutdown_cancels_active_upstream_requests_and_isolates_concurrent_proxies() -> None:
    srv, up_port, _ = _start_mock_upstream(mode="ok", delay_seconds=3.0)
    try:
        proxy_a = LocalCredentialEgressProxy(
            provider="anthropic",
            authorized_models=("anthropic/claude-3-5-sonnet-20241022",),
            real_credential="sk-ant-real-a-0123456789012345",
            upstream_base_url=f"http://127.0.0.1:{up_port}/v1",
            allow_loopback_http_for_test=True,
        )
        proxy_b = LocalCredentialEgressProxy(
            provider="groq",
            authorized_models=("groq/llama-3.3-70b-versatile",),
            real_credential="gsk_real_b_01234567890123456789",
            upstream_base_url=f"http://127.0.0.1:{up_port}/v1",
            allow_loopback_http_for_test=True,
        )
        proxy_a.start()
        proxy_b.start()
        assert proxy_a.placeholder_token != proxy_b.placeholder_token

        # Query Anthropic ?beta=false rejeitada (403)
        st_bad_beta, _, _ = _post_proxy(
            proxy_a.port,
            "/anthropic/v1/messages?beta=false",
            {"model": "claude-3-5-sonnet-20241022"},
            {"x-api-key": proxy_a.placeholder_token},
        )
        assert st_bad_beta == 403

        # Dispara requisição bloqueada no upstream em proxy_a e encerra proxy_a durante voo
        errors: list[Exception] = []

        def _slow_call() -> None:
            try:
                _post_proxy(
                    proxy_a.port,
                    "/anthropic/v1/messages?beta=true",
                    {"model": "claude-3-5-sonnet-20241022"},
                    {"x-api-key": proxy_a.placeholder_token},
                )
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)

        t_call = threading.Thread(target=_slow_call, daemon=True)
        t_call.start()
        time.sleep(0.2)

        assert proxy_a.close(timeout=3.0) is True
        t_call.join(timeout=2.0)
        assert proxy_a.thread_alive is False
        assert proxy_a.active_handler_count == 0
        assert proxy_b.is_closed is False
        assert proxy_b.close(timeout=3.0) is True
    finally:
        srv.shutdown()
        srv.server_close()


def test_opencode_adapter_propagates_proxy_close_failure_to_cleanup_verified(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(LocalCredentialEgressProxy, "close", lambda self, timeout=5.0: False)

    def _runner(_inv: OpenCodeInvocation) -> OpenCodeRawProcessResult:
        return OpenCodeRawProcessResult(
            exit_code=0,
            stdout_bytes=json.dumps(
                {
                    "proposal_kind": "draft_plan",
                    "proposed_plan": {"steps": ["ok"]},
                    "proposed_patch_summary": "ok",
                    "proposed_files": [],
                }
            ).encode("utf-8"),
            stderr_bytes=b"",
            output_truncated=False,
            stream_readers_finished=True,
        )

    adapter = OpenCodeAdapter(
        egress_verifier=lambda _req, _cfg: None,
        opencode_exe="opencode",
        env_source={"COCKPIT_OPENCODE_ENABLED": "1", "OPENAI_API_KEY": "sk-real-key-01234567890123456789"},
        runner=_runner,
    )
    res = adapter.generate_proposal(
        AgentProposalRequest(
            project_id="p1",
            mission_id="m1",
            envelope_id="e1",
            compiled_context="ctx",
            objective="obj",
            model="openai/gpt-4o-mini",
            provider="openai",
            endpoint="https://api.openai.com/v1",
            egress_mode="cloud_allowlisted",
        )
    )
    assert res.cleanup_verified is False
    assert "proxy_thread_not_terminated" in res.cleanup_error


@pytest.mark.parametrize(
    ("raw_http_response", "expected_status", "expected_error_code", "expect_incomplete_read"),
    [
        # 1. TE: chunked + Content-Length simultâneos -> 502 antes de headers
        (
            b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nTransfer-Encoding: chunked\r\nContent-Length: 2\r\n\r\n2\r\n{}\r\n0\r\n\r\n",
            502,
            b"ambiguous_upstream_framing",
            False,
        ),
        # 2. Content-Length duplicado -> 502 antes de headers
        (
            b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: 2\r\nContent-Length: 2\r\n\r\n{}",
            502,
            b"invalid_upstream_framing",
            False,
        ),
        # 3. Transfer-Encoding duplicado -> 502 antes de headers
        (
            b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nTransfer-Encoding: chunked\r\nTransfer-Encoding: chunked\r\n\r\n2\r\n{}\r\n0\r\n\r\n",
            502,
            b"invalid_upstream_framing",
            False,
        ),
        # 4. Transfer-Encoding não suportado -> 502 antes de headers
        (
            b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nTransfer-Encoding: gzip\r\n\r\n{}",
            502,
            b"unsupported_upstream_transfer_encoding",
            False,
        ),
        # 5. Sem framing explícito (nem CL nem TE) -> 502 antes de headers
        (
            b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nConnection: close\r\n\r\n{}",
            502,
            b"missing_upstream_framing",
            False,
        ),
        # 6. Framing chunked malformado após headers -> cliente detecta IncompleteRead
        (
            b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nTransfer-Encoding: chunked\r\n\r\nZZZ\r\nbad\r\n",
            200,
            b"",
            True,
        ),
        # 7. Resposta chunked interrompida antes de 0\r\n\r\n -> cliente detecta IncompleteRead
        (
            b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nTransfer-Encoding: chunked\r\n\r\n5\r\nhello\r\n",
            200,
            b"",
            True,
        ),
        # 8. Resposta com tamanho recebido inferior ao Content-Length -> cliente detecta IncompleteRead
        (
            b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: 50\r\n\r\n{\"short\":true}",
            200,
            b"",
            True,
        ),
    ],
)
def test_proxy_upstream_framing_matrix_raw_socket(
    raw_http_response: bytes,
    expected_status: int,
    expected_error_code: bytes,
    expect_incomplete_read: bool,
) -> None:
    stop_event = threading.Event()
    srv_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv_sock.bind(("127.0.0.1", 0))
    srv_sock.listen(4)
    srv_sock.settimeout(0.2)
    up_port = int(srv_sock.getsockname()[1])

    def _raw_upstream() -> None:
        while not stop_event.is_set():
            try:
                client_sock, _ = srv_sock.accept()
            except TimeoutError:
                continue
            except OSError:
                break
            with client_sock:
                client_sock.settimeout(1.0)
                with contextlib.suppress(OSError):
                    buf = b""
                    while b"\r\n\r\n" not in buf:
                        chunk = client_sock.recv(4096)
                        if not chunk:
                            break
                        buf += chunk
                    hdr_part, _, rest = buf.partition(b"\r\n\r\n")
                    cl = 0
                    for line in hdr_part.decode("iso-8859-1").splitlines():
                        if line.lower().startswith("content-length:"):
                            cl = int(line.split(":", 1)[1].strip())
                    while len(rest) < cl:
                        chunk = client_sock.recv(4096)
                        if not chunk:
                            break
                        rest += chunk
                client_sock.sendall(raw_http_response)
                if not expect_incomplete_read:
                    with contextlib.suppress(OSError):
                        client_sock.recv(1)

    thr = threading.Thread(target=_raw_upstream, daemon=True)
    thr.start()
    try:
        with LocalCredentialEgressProxy(
            provider="openai",
            authorized_models=("openai/gpt-4o-mini",),
            real_credential="sk-real-key-01234567890123456789",
            upstream_base_url=f"http://127.0.0.1:{up_port}/v1",
            allow_loopback_http_for_test=True,
        ) as proxy:
            conn = http.client.HTTPConnection("127.0.0.1", proxy.port, timeout=5.0)
            try:
                conn.request(
                    "POST",
                    "/openai/v1/responses",
                    body=json.dumps({"model": "gpt-4o-mini"}),
                    headers={
                        "Content-Type": "application/json",
                        "Authorization": f"Bearer {proxy.placeholder_token}",
                    },
                )
                resp = conn.getresponse()
                assert resp.status == expected_status
                if expect_incomplete_read:
                    with pytest.raises(http.client.IncompleteRead):
                        resp.read()
                else:
                    body = resp.read()
                    if expected_error_code:
                        assert expected_error_code in body
            finally:
                conn.close()
        assert proxy.active_handler_count == 0
        assert proxy.thread_alive is False
    finally:
        stop_event.set()
        srv_sock.close()
        thr.join(timeout=2.0)


def test_proxy_concurrent_close_and_active_handler_timeout_returns_false() -> None:
    srv, up_port, _ = _start_mock_upstream(mode="ok", delay_seconds=0.5)
    try:
        proxy = LocalCredentialEgressProxy(
            provider="openai",
            authorized_models=("openai/gpt-4o-mini",),
            real_credential="sk-real-key-01234567890123456789",
            upstream_base_url=f"http://127.0.0.1:{up_port}/v1",
            allow_loopback_http_for_test=True,
        )
        proxy.start()

        # Chamadas concorrentes a close() são idempotentes e seguras
        results: list[bool] = []
        t1 = threading.Thread(target=lambda: results.append(proxy.close(timeout=2.0)))
        t2 = threading.Thread(target=lambda: results.append(proxy.close(timeout=2.0)))
        t1.start()
        t2.start()
        t1.join(timeout=3.0)
        t2.join(timeout=3.0)
        assert results == [True, True]

        # Handler simulado travado além do prazo -> close() retorna False
        stuck_ev = threading.Event()

        def _stuck_handler() -> None:
            stuck_ev.wait(timeout=2.0)

        stuck_thr = threading.Thread(target=_stuck_handler, daemon=True)
        stuck_thr.start()
        try:
            proxy2 = LocalCredentialEgressProxy(
                provider="openai",
                authorized_models=("openai/gpt-4o-mini",),
                real_credential="sk-real-key-01234567890123456789",
                upstream_base_url=f"http://127.0.0.1:{up_port}/v1",
                allow_loopback_http_for_test=True,
            )
            proxy2.start()
            with proxy2._lock:
                proxy2._active_handlers.add(stuck_thr)
            assert proxy2.close(timeout=0.1) is False
        finally:
            stuck_ev.set()
            stuck_thr.join(timeout=2.0)
    finally:
        srv.shutdown()
        srv.server_close()
