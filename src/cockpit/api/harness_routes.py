"""Rotas FastAPI para execução isolada de Python no harness AppContainer."""

from __future__ import annotations

import asyncio
import concurrent.futures
import os
import threading
import time
from collections.abc import Callable
from typing import Any

from fastapi import APIRouter, Depends, HTTPException

from cockpit.api.schemas import HarnessExecutePythonRequest
from cockpit.api.session_auth import LocalSessionManager
from cockpit.harness import (
    AclPolicyError,
    AppContainerConfig,
    AppContainerExecutionError,
    EnvContractError,
    PathContainmentError,
    resolve_harness_paths_from_env,
    run_python_in_appcontainer,
)


def create_harness_router(
    *,
    harness_semaphore: threading.BoundedSemaphore,
    harness_executor: concurrent.futures.ThreadPoolExecutor,
    is_shutting_down: Callable[[], bool],
    harness_acquire_timeout_seconds: float,
    harness_acquire_poll_seconds: float,
    session_manager: LocalSessionManager,
    get_os: Callable[[], Any] = lambda: os,
    get_runner: Callable[[], Callable[..., Any]] = lambda: run_python_in_appcontainer,
) -> APIRouter:
    """Cria APIRouter dedicado à execução isolada de Python via AppContainer."""
    router = APIRouter()

    @router.post(
        "/api/harness/execute-python",
        dependencies=[Depends(session_manager.require_session)],
    )
    async def execute_python_in_harness(body: HarnessExecutePythonRequest) -> dict[str, Any]:
        os_mod = get_os()
        harness_enabled = (
            os_mod.environ.get("COCKPIT_HARNESS_ENABLED", "").strip().lower() in {"1", "true"}
        )
        if not harness_enabled:
            raise HTTPException(
                status_code=503,
                detail="AppContainer harness is disabled",
            )

        if os_mod.name != "nt":
            raise HTTPException(
                status_code=503,
                detail="AppContainer harness unavailable on this platform",
            )

        sandbox_root, python_exe = resolve_harness_paths_from_env()
        if python_exe is None:
            raise HTTPException(
                status_code=503,
                detail="AppContainer harness runtime is not configured",
            )

        if is_shutting_down():
            raise HTTPException(
                status_code=503,
                detail="AppContainer harness is shutting down",
            )

        deadline = time.monotonic() + harness_acquire_timeout_seconds
        acquired = harness_semaphore.acquire(blocking=False)
        while not acquired and time.monotonic() < deadline:
            await asyncio.sleep(harness_acquire_poll_seconds)
            acquired = harness_semaphore.acquire(blocking=False)

        if not acquired:
            raise HTTPException(
                status_code=429,
                detail="Harness execution concurrency limit reached; retry shortly",
            )

        slot_lock = threading.Lock()
        released = False

        def release_once() -> None:
            nonlocal released
            with slot_lock:
                if released:
                    return
                released = True
            harness_semaphore.release()

        def _on_done(fut: concurrent.futures.Future[Any]) -> None:
            try:
                if not fut.cancelled():
                    fut.exception()
            finally:
                release_once()

        scheduled = False
        try:
            if is_shutting_down():
                raise RuntimeError("Harness executor is shutting down")

            cfg = AppContainerConfig(
                python_exe=python_exe,
                sandbox_root=sandbox_root,
                timeout_seconds=10.0,
                max_output_bytes=262144,
                active_process_limit=8,
                job_memory_limit_bytes=256 * 1024 * 1024,
            )

            cf_future = harness_executor.submit(
                get_runner(), cfg, ["-c", body.code]
            )
            cf_future.add_done_callback(_on_done)
            scheduled = True
            res = await asyncio.wrap_future(cf_future)
        except (
            AclPolicyError,
            PathContainmentError,
            EnvContractError,
            AppContainerExecutionError,
            OSError,
            RuntimeError,
        ) as exc:
            if not scheduled:
                release_once()
            raise HTTPException(
                status_code=503,
                detail="AppContainer harness unavailable or failed policy verification",
            ) from exc
        except BaseException:
            if not scheduled:
                release_once()
            raise

        return {
            "succeeded": res.succeeded,
            "exit_code": res.exit_code,
            "stdout": res.stdout,
            "stderr": res.stderr,
            "output_truncated": res.output_truncated,
            "timed_out": res.timed_out,
            "termination_state": res.termination_state.value,
            "evidence": {
                "creation": res.evidence.creation.value,
                "identity": res.evidence.identity.value,
                "environment": res.evidence.environment.value,
                "filesystem": res.evidence.filesystem.value,
                "network": res.evidence.network.value,
                "termination": res.evidence.termination.value,
                "cleanup": res.evidence.cleanup.value,
            },
            "has_cleanup_errors": bool(res.cleanup_errors),
            "cleanup_errors_count": len(res.cleanup_errors),
        }

    return router
