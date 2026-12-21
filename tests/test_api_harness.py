"""HTTP integration tests for ``/api/harness/execute-python`` with mocked harness."""

from __future__ import annotations

import asyncio
import concurrent.futures
import os
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import httpx2 as httpx
import pytest
from fastapi.testclient import TestClient

import cockpit.api.app as app_module
from cockpit.api.app import create_app
from cockpit.harness import (
    AclPolicyError,
    AppContainerConfig,
    AppContainerResult,
    ExecutionEvidence,
    PathContainmentError,
    PhaseStatus,
    TerminationState,
)
from session_test_helpers import (
    authenticate_async_client_via_bootstrap,
    authenticate_client_via_bootstrap,
)


def _fake_result(
    *,
    termination_state: TerminationState = TerminationState.TERMINATION_CONFIRMED,
    cleanup: PhaseStatus = PhaseStatus.VERIFIED,
    cleanup_errors: tuple[str, ...] = (),
) -> AppContainerResult:
    return AppContainerResult(
        exit_code=0,
        stdout="OK\n",
        stderr="",
        output_truncated=False,
        timed_out=False,
        termination_state=termination_state,
        evidence=ExecutionEvidence(
            creation=PhaseStatus.VERIFIED,
            identity=PhaseStatus.VERIFIED,
            environment=PhaseStatus.VERIFIED,
            filesystem=PhaseStatus.VERIFIED,
            network=PhaseStatus.NOT_APPLICABLE,
            termination=termination_state,
            cleanup=cleanup,
        ),
        cleanup_errors=cleanup_errors,
        profile_name="cockpit.ac.mock",
        work_root=Path(r"C:\ProgramData\CockpitSandbox\run_mock"),
        cwd=Path(r"C:\ProgramData\CockpitSandbox\run_mock\cwd"),
    )


def test_execute_python_success_and_production_defaults(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("COCKPIT_HARNESS_ENABLED", "1")
    monkeypatch.setenv("COCKPIT_PYTHON_EXE", r"C:\ProgramData\CockpitRuntime\python314\python.exe")
    monkeypatch.setenv("COCKPIT_SANDBOX_ROOT", r"C:\ProgramData\CockpitSandbox")

    captured: dict[str, object] = {}

    def fake_runner(cfg: AppContainerConfig, args: list[str]) -> AppContainerResult:
        captured["cfg"] = cfg
        captured["args"] = args
        return _fake_result()

    monkeypatch.setattr(app_module, "run_python_in_appcontainer", fake_runner)
    monkeypatch.setattr(app_module, "os", SimpleNamespace(name="nt", environ=os.environ))
    app = create_app(tmp_path / "cockpit.db")
    with TestClient(app) as client:
        authenticate_client_via_bootstrap(client, app)
        resp = client.post("/api/harness/execute-python", json={"code": "print('OK')"})
    assert resp.status_code == 200
    data = resp.json()
    assert data["succeeded"] is True
    assert data["termination_state"] == "termination_confirmed"
    assert data["has_cleanup_errors"] is False
    assert data["cleanup_errors_count"] == 0

    cfg = captured["cfg"]
    assert isinstance(cfg, AppContainerConfig)
    assert cfg.timeout_seconds == 10.0
    assert cfg.max_output_bytes == 262144
    assert cfg.active_process_limit == 8
    assert cfg.job_memory_limit_bytes == 256 * 1024 * 1024
    assert captured["args"] == ["-c", "print('OK')"]


def test_execute_python_preserves_termination_unconfirmed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("COCKPIT_HARNESS_ENABLED", "TRUE")
    monkeypatch.setenv("COCKPIT_PYTHON_EXE", r"C:\ProgramData\CockpitRuntime\python314\python.exe")
    monkeypatch.setattr(app_module, "os", SimpleNamespace(name="nt", environ=os.environ))
    monkeypatch.setattr(
        app_module,
        "run_python_in_appcontainer",
        lambda _cfg, _args: _fake_result(termination_state=TerminationState.TERMINATION_UNCONFIRMED),
    )
    app = create_app(tmp_path / "cockpit.db")
    with TestClient(app) as client:
        authenticate_client_via_bootstrap(client, app)
        resp = client.post("/api/harness/execute-python", json={"code": "print('OK')"})
    assert resp.status_code == 200
    data = resp.json()
    assert data["succeeded"] is False
    assert data["termination_state"] == "termination_unconfirmed"


@pytest.mark.parametrize("flag_value", [None, "", "0", "false", "no"])
def test_execute_python_returns_503_when_disabled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, flag_value: str | None
) -> None:
    if flag_value is None:
        monkeypatch.delenv("COCKPIT_HARNESS_ENABLED", raising=False)
    else:
        monkeypatch.setenv("COCKPIT_HARNESS_ENABLED", flag_value)
    monkeypatch.setenv("COCKPIT_PYTHON_EXE", r"C:\ProgramData\CockpitRuntime\python314\python.exe")

    app = create_app(tmp_path / "cockpit.db")
    client = authenticate_client_via_bootstrap(TestClient(app), app)
    resp = client.post("/api/harness/execute-python", json={"code": "print('OK')"})
    assert resp.status_code == 503


@pytest.mark.parametrize(
    "payload",
    [
        {"code": "print('OK')", "extra_field": 1},
        {"code": "print('\x00')"},
        {"code": ""},
        {"code": "x" * 16385},
    ],
)
def test_execute_python_rejects_invalid_payloads_with_422(
    tmp_path: Path, payload: dict[str, object]
) -> None:
    app = create_app(tmp_path / "cockpit.db")
    client = authenticate_client_via_bootstrap(TestClient(app), app)
    resp = client.post("/api/harness/execute-python", json=payload)
    assert resp.status_code == 422


def test_execute_python_returns_503_when_runtime_missing_blank_or_non_windows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("COCKPIT_HARNESS_ENABLED", "1")
    monkeypatch.delenv("COCKPIT_PYTHON_EXE", raising=False)
    app = create_app(tmp_path / "cockpit.db")
    client = authenticate_client_via_bootstrap(TestClient(app), app)

    resp = client.post("/api/harness/execute-python", json={"code": "print('OK')"})
    assert resp.status_code == 503

    monkeypatch.setenv("COCKPIT_PYTHON_EXE", "   ")
    resp_blank = client.post("/api/harness/execute-python", json={"code": "print('OK')"})
    assert resp_blank.status_code == 503

    monkeypatch.setenv("COCKPIT_PYTHON_EXE", r"C:\ProgramData\CockpitRuntime\python314\python.exe")
    monkeypatch.setattr(app_module, "os", SimpleNamespace(name="posix", environ=os.environ))
    resp_posix = client.post("/api/harness/execute-python", json={"code": "print('OK')"})
    assert resp_posix.status_code == 503


@pytest.mark.parametrize(
    "exc",
    [
        AclPolicyError(r"C:\SecretHostPath\sandbox_root failed"),
        PathContainmentError(r"C:\SecretHostPath\escaped"),
    ],
)
def test_execute_python_sanitizes_503_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, exc: Exception
) -> None:
    monkeypatch.setenv("COCKPIT_HARNESS_ENABLED", "1")
    monkeypatch.setenv("COCKPIT_PYTHON_EXE", r"C:\ProgramData\CockpitRuntime\python314\python.exe")

    def failing_runner(_cfg: AppContainerConfig, _args: list[str]) -> AppContainerResult:
        raise exc

    monkeypatch.setattr(app_module, "run_python_in_appcontainer", failing_runner)
    monkeypatch.setattr(app_module, "os", SimpleNamespace(name="nt", environ=os.environ))
    app = create_app(tmp_path / "cockpit.db")
    with TestClient(app) as client:
        authenticate_client_via_bootstrap(client, app)
        resp = client.post("/api/harness/execute-python", json={"code": "print('OK')"})
    assert resp.status_code == 503
    assert "SecretHostPath" not in resp.text
    assert "Traceback" not in resp.text


@pytest.mark.anyio
async def test_execute_python_semaphore_returns_429_when_saturated(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("COCKPIT_HARNESS_ENABLED", "1")
    monkeypatch.setenv("COCKPIT_PYTHON_EXE", r"C:\ProgramData\CockpitRuntime\python314\python.exe")

    def slow_runner(_cfg: AppContainerConfig, _args: list[str]) -> AppContainerResult:
        time.sleep(0.8)
        return _fake_result()

    monkeypatch.setattr(app_module, "run_python_in_appcontainer", slow_runner)
    monkeypatch.setattr(app_module, "os", SimpleNamespace(name="nt", environ=os.environ))
    app = create_app(tmp_path / "cockpit.db")

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        await authenticate_async_client_via_bootstrap(client, app)
        responses = await asyncio.gather(
            client.post("/api/harness/execute-python", json={"code": "print(1)"}),
            client.post("/api/harness/execute-python", json={"code": "print(2)"}),
            client.post("/api/harness/execute-python", json={"code": "print(3)"}),
        )

    statuses = sorted(r.status_code for r in responses)
    assert statuses == [200, 200, 429]


@pytest.mark.anyio
async def test_execute_python_cancellation_holds_slot_until_thread_finishes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("COCKPIT_HARNESS_ENABLED", "1")
    monkeypatch.setenv("COCKPIT_PYTHON_EXE", r"C:\ProgramData\CockpitRuntime\python314\python.exe")

    started_1 = threading.Event()
    started_2 = threading.Event()
    release_threads = threading.Event()
    call_counter = 0
    counter_lock = threading.Lock()

    def controlled_runner(_cfg: AppContainerConfig, _args: list[str]) -> AppContainerResult:
        nonlocal call_counter
        with counter_lock:
            call_counter += 1
            idx = call_counter
        if idx == 1:
            started_1.set()
            release_threads.wait(timeout=5.0)
        elif idx == 2:
            started_2.set()
            release_threads.wait(timeout=5.0)
        return _fake_result()

    monkeypatch.setattr(app_module, "run_python_in_appcontainer", controlled_runner)
    monkeypatch.setattr(app_module, "os", SimpleNamespace(name="nt", environ=os.environ))
    app = create_app(tmp_path / "cockpit.db")

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        await authenticate_async_client_via_bootstrap(client, app)
        task_1 = asyncio.create_task(
            client.post("/api/harness/execute-python", json={"code": "print(1)"})
        )
        task_2 = asyncio.create_task(
            client.post("/api/harness/execute-python", json={"code": "print(2)"})
        )

        # Wait until both worker threads have acquired the 2 slots and are running
        wait_deadline = time.monotonic() + 5.0
        while not (started_1.is_set() and started_2.is_set()):
            if task_1.done() or task_2.done() or time.monotonic() > wait_deadline:
                raise AssertionError("Harness worker tasks did not start before deadline")
            await asyncio.sleep(0.01)

        # Cancel request 1 while its worker thread is still blocked
        task_1.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task_1

        # A 3rd request MUST still get 429 because thread 1 has not finished yet
        resp_3 = await client.post("/api/harness/execute-python", json={"code": "print(3)"})
        assert resp_3.status_code == 429

        # Unblock worker threads and verify slot becomes available again
        release_threads.set()
        resp_2 = await task_2
        assert resp_2.status_code == 200

        resp_4 = await client.post("/api/harness/execute-python", json={"code": "print(4)"})
        assert resp_4.status_code == 200


@pytest.mark.anyio
async def test_execute_python_queued_cancellation_does_not_leak_semaphore(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("COCKPIT_HARNESS_ENABLED", "1")
    monkeypatch.setenv("COCKPIT_PYTHON_EXE", r"C:\ProgramData\CockpitRuntime\python314\python.exe")

    real_tpe = concurrent.futures.ThreadPoolExecutor
    monkeypatch.setattr(
        app_module.concurrent.futures,
        "ThreadPoolExecutor",
        lambda max_workers=None, thread_name_prefix="": real_tpe(
            max_workers=1, thread_name_prefix=thread_name_prefix
        ),
    )

    started_1 = threading.Event()
    release_1 = threading.Event()
    calls: list[str] = []

    def runner(_cfg: AppContainerConfig, args: list[str]) -> AppContainerResult:
        calls.append(args[1])
        if len(calls) == 1:
            started_1.set()
            release_1.wait(timeout=5.0)
        return _fake_result()

    monkeypatch.setattr(app_module, "run_python_in_appcontainer", runner)
    monkeypatch.setattr(app_module, "os", SimpleNamespace(name="nt", environ=os.environ))
    app = create_app(tmp_path / "cockpit.db")

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        await authenticate_async_client_via_bootstrap(client, app)
        task_1 = asyncio.create_task(
            client.post("/api/harness/execute-python", json={"code": "print(1)"})
        )
        wait_deadline = time.monotonic() + 5.0
        while not started_1.is_set():
            if task_1.done() or time.monotonic() > wait_deadline:
                raise AssertionError("Harness worker task_1 did not start before deadline")
            await asyncio.sleep(0.01)

        # Req 2 acquires slot 2 and sits queued behind worker 1
        task_2 = asyncio.create_task(
            client.post("/api/harness/execute-python", json={"code": "print(2)"})
        )
        await asyncio.sleep(0.05)

        # Cancel Req 2 while still queued (before runner executes for Req 2)
        task_2.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task_2

        release_1.set()
        resp_1 = await task_1
        assert resp_1.status_code == 200
        assert calls == ["print(1)"]

        # Both semaphore slots must be free (no leak from queued cancellation)
        r3, r4 = await asyncio.gather(
            client.post("/api/harness/execute-python", json={"code": "print(3)"}),
            client.post("/api/harness/execute-python", json={"code": "print(4)"}),
        )
        assert r3.status_code == 200
        assert r4.status_code == 200


def test_execute_python_returns_503_during_or_after_shutdown(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("COCKPIT_HARNESS_ENABLED", "1")
    monkeypatch.setenv("COCKPIT_PYTHON_EXE", r"C:\ProgramData\CockpitRuntime\python314\python.exe")
    monkeypatch.setattr(app_module, "os", SimpleNamespace(name="nt", environ=os.environ))
    monkeypatch.setattr(
        app_module,
        "run_python_in_appcontainer",
        lambda _cfg, _args: _fake_result(),
    )

    app = create_app(tmp_path / "cockpit.db")
    with TestClient(app) as client:
        authenticate_client_via_bootstrap(client, app)
        ok_resp = client.post("/api/harness/execute-python", json={"code": "print('ok')"})
        assert ok_resp.status_code == 200
        saved_cookies = dict(client.cookies)

    # After TestClient exits, lifespan shutdown has set shutting_down=True and shut down executor
    post_shutdown_client = TestClient(app)
    post_shutdown_client.cookies.update(saved_cookies)
    resp_after = post_shutdown_client.post(
        "/api/harness/execute-python", json={"code": "print('after')"}
    )
    assert resp_after.status_code == 503
