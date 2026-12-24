"""Testes da Onda 2B (AUD-008): fechamento AST do oráculo e CapabilityCount em AppContainer."""

from __future__ import annotations

import ctypes
import ntpath
import os
import shutil
import subprocess
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

import cockpit.harness.win_appcontainer as wa_mod
from cockpit.domain.enums import (
    GovernanceVerdict,
    LifecycleState,
    MissionEnvelopeStatus,
    PackageStatus,
    RouteType,
    StageStatus,
)
from cockpit.domain.models import (
    CommandSpec,
    Decision,
    MissionExecutionRecord,
    Package,
    Project,
    Stage,
    utc_now_iso,
)
from cockpit.export.renderer import _hash_snapshot_core
from cockpit.harness.win_appcontainer import (
    AppContainerConfig,
    AppContainerExecutionError,
    AppContainerResult,
    ExecutionEvidence,
    PhaseStatus,
    TerminationState,
    inspect_python_runtime_acl,
    resolve_harness_paths_from_env,
    verify_sandbox_root,
)
from cockpit.repositories.database import Database
from cockpit.repositories.store import CockpitRepository
from cockpit.services.mission_envelope import MissionEnvelopeService
from cockpit.services.mission_executor import MissionExecutorService
from cockpit.services.workspace_isolation import (
    TCB_VERSION,
    analyze_oracle_closure,
    detect_self_modified_oracle,
)


def _write_file(base: Path, rel: str, content: str) -> Path:
    target = base / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    return target


# =====================================================================
# Eixo 1: Fechamento transitivo AST do oráculo e TCB
# =====================================================================


def test_oracle_direct_match_blocks_even_inside_allowed_paths(tmp_path: Path) -> None:
    _write_file(tmp_path, "tests/test_sample.py", "def test_ok(): assert True\n")
    _write_file(tmp_path, "conftest.py", "# root\n")

    res = analyze_oracle_closure(
        ["tests/test_sample.py", "conftest.py"],
        workspace_root=tmp_path,
        allowed_paths=["tests", "conftest.py"],
    )
    assert res.blocked is True
    assert set(res.compromised_paths) == {"conftest.py", "tests/test_sample.py"}
    assert set(res.direct_oracle_paths) == {"conftest.py", "tests/test_sample.py"}


def test_oracle_transitive_three_levels_relative_init_and_cycles(tmp_path: Path) -> None:
    _write_file(
        tmp_path,
        "tests/test_chain.py",
        "import helpers.lvl1\nimport os\nimport json\n",
    )
    _write_file(tmp_path, "helpers/__init__.py", "from . import lvl1\n")
    _write_file(tmp_path, "helpers/lvl1.py", "from .sub import lvl2\n")
    _write_file(tmp_path, "helpers/sub/__init__.py", "")
    _write_file(tmp_path, "helpers/sub/lvl2.py", "from .. import lvl3\n")
    _write_file(tmp_path, "helpers/lvl3.py", "from . import lvl1\nVAL = 42\n")

    res = analyze_oracle_closure(
        ["helpers/lvl3.py"],
        workspace_root=tmp_path,
        allowed_paths=["src/app"],
    )
    assert res.blocked is True
    assert res.compromised_paths == ("helpers/lvl3.py",)
    assert res.imported_modules[0].classification == "outside_allowed_paths"
    assert "tests/test_chain.py" in res.imported_modules[0].roots

    # __init__.py modificado também é detectado
    res_init = analyze_oracle_closure(
        ["helpers/sub/__init__.py"],
        workspace_root=tmp_path,
        allowed_paths=["src/app"],
    )
    assert res_init.blocked is True
    assert res_init.compromised_paths == ("helpers/sub/__init__.py",)


def test_oracle_pytest_plugins_importlib_and_external_stdlib(tmp_path: Path) -> None:
    _write_file(
        tmp_path,
        "conftest.py",
        (
            "import importlib\n"
            "import pytest\n"
            "pytest_plugins = ['local_plugins.plug_a']\n"
            "m = importlib.import_module('local_plugins.plug_b')\n"
            "m2 = __import__('local_plugins.plug_c')\n"
        ),
    )
    _write_file(tmp_path, "local_plugins/__init__.py", "")
    _write_file(tmp_path, "local_plugins/plug_a.py", "A = 1\n")
    _write_file(tmp_path, "local_plugins/plug_b.py", "B = 2\n")
    _write_file(tmp_path, "local_plugins/plug_c.py", "C = 3\n")

    res = analyze_oracle_closure(
        ["local_plugins/plug_a.py", "local_plugins/plug_b.py", "local_plugins/plug_c.py"],
        workspace_root=tmp_path,
        allowed_paths=["src/app"],
    )
    assert res.blocked is True
    assert set(res.compromised_paths) == {
        "local_plugins/plug_a.py",
        "local_plugins/plug_b.py",
        "local_plugins/plug_c.py",
    }
    assert res.fail_closed_errors == ()


def test_oracle_distinguishes_legitimate_sut_vs_tcb_and_outside_allowed(tmp_path: Path) -> None:
    _write_file(
        tmp_path,
        "tests/test_sut.py",
        "from sut_pkg import calc\nfrom cockpit.harness import win_appcontainer\n",
    )
    _write_file(tmp_path, "src/sut_pkg/__init__.py", "")
    _write_file(tmp_path, "src/sut_pkg/calc.py", "def add(a, b): return a + b\n")
    _write_file(tmp_path, "src/cockpit/harness/__init__.py", "")
    _write_file(tmp_path, "src/cockpit/harness/win_appcontainer.py", "X = 1\n")

    # 1. SUT legítimo dentro de allowed_paths é permitido
    res_sut = analyze_oracle_closure(
        ["src/sut_pkg/calc.py"],
        workspace_root=tmp_path,
        allowed_paths=["src/sut_pkg"],
    )
    assert res_sut.blocked is False
    assert res_sut.compromised_paths == ()
    assert res_sut.sut_allowed_paths == ("src/sut_pkg/calc.py",)
    assert res_sut.tcb_version == TCB_VERSION

    # 2. TCB bloqueada mesmo quando aparece em allowed_paths
    res_tcb = analyze_oracle_closure(
        ["src/cockpit/harness/win_appcontainer.py"],
        workspace_root=tmp_path,
        allowed_paths=["src/cockpit/harness", "src/sut_pkg"],
    )
    assert res_tcb.blocked is True
    assert res_tcb.tcb_paths == ("src/cockpit/harness/win_appcontainer.py",)
    assert res_tcb.compromised_paths == ("src/cockpit/harness/win_appcontainer.py",)


def test_oracle_fail_closed_on_syntax_decode_oserror_ambiguous_and_traversal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 1. SyntaxError
    ws_syn = tmp_path / "ws_syn"
    _write_file(ws_syn, "tests/test_bad.py", "def broken(:\n")
    res_syn = analyze_oracle_closure(["src/app.py"], workspace_root=ws_syn, allowed_paths=["src"])
    assert res_syn.blocked is True
    assert any("SyntaxError" in e for e in res_syn.fail_closed_errors)

    # 2. UnicodeDecodeError
    ws_dec = tmp_path / "ws_dec"
    bad_file = _write_file(ws_dec, "tests/test_bin.py", "")
    bad_file.write_bytes(b"\xff\xfe\x00\x80")
    res_dec = analyze_oracle_closure(["src/app.py"], workspace_root=ws_dec, allowed_paths=["src"])
    assert res_dec.blocked is True
    assert any("UnicodeDecodeError" in e for e in res_dec.fail_closed_errors)

    # 3. OSError na leitura
    ws_os = tmp_path / "ws_os"
    _write_file(ws_os, "tests/test_os.py", "x = 1\n")
    orig_read_text = Path.read_text

    def _boom_read(self: Path, *args: Any, **kwargs: Any) -> str:
        if self.name == "test_os.py":
            raise OSError("disk read error")
        return orig_read_text(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", _boom_read)
    res_os = analyze_oracle_closure(["src/app.py"], workspace_root=ws_os, allowed_paths=["src"])
    assert res_os.blocked is True
    assert any("OSError" in e for e in res_os.fail_closed_errors)
    monkeypatch.undo()

    # 4. Resolução local ambígua (pkg.py e pkg/__init__.py)
    ws_amb = tmp_path / "ws_amb"
    _write_file(ws_amb, "tests/test_amb.py", "import dup\n")
    _write_file(ws_amb, "dup.py", "X = 1\n")
    _write_file(ws_amb, "dup/__init__.py", "X = 2\n")
    res_amb = analyze_oracle_closure(["src/app.py"], workspace_root=ws_amb, allowed_paths=["src"])
    assert res_amb.blocked is True
    assert any("ambígua" in e.lower() for e in res_amb.fail_closed_errors)

    # 5. Traversal / caminho inválido
    ws_trav = tmp_path / "ws_trav"
    _write_file(ws_trav, "tests/test_ok.py", "x = 1\n")
    res_trav = analyze_oracle_closure(
        ["../escape.py"], workspace_root=ws_trav, allowed_paths=["src"]
    )
    assert res_trav.blocked is True
    assert res_trav.fail_closed_errors

    # 6. Symlink / reparse point (determinístico via mock de _is_reparse_point_win32)
    ws_sym = tmp_path / "ws_sym"
    _write_file(ws_sym, "tests/test_sym.py", "import bad_link\n")
    _write_file(ws_sym, "bad_link.py", "X = 1\n")
    monkeypatch.setattr(
        "cockpit.services.workspace_isolation._is_reparse_point_win32",
        lambda p: Path(p).name == "bad_link.py",
    )
    res_sym = analyze_oracle_closure(["src/app.py"], workspace_root=ws_sym, allowed_paths=["src"])
    assert res_sym.blocked is True
    assert any("reparse point" in e.lower() or "symlink" in e.lower() for e in res_sym.fail_closed_errors)


def test_oracle_dynamic_imports_recorded_as_limitations_without_blocking_valid_tests(
    tmp_path: Path,
) -> None:
    _write_file(
        tmp_path,
        "tests/test_dyn.py",
        (
            "import importlib\n"
            "import sys\n"
            "name = 'json'\n"
            "mod = importlib.import_module(name)\n"
            "mod2 = __import__(name)\n"
            "exec('x = 1')\n"
            "y = eval('1 + 1')\n"
            "_ = sys.meta_path\n"
        ),
    )
    _write_file(tmp_path, "src/app.py", "def f(): return 1\n")

    res = analyze_oracle_closure(
        ["src/app.py"],
        workspace_root=tmp_path,
        allowed_paths=["src"],
    )
    assert res.blocked is False
    assert len(res.analysis_limitations) >= 4
    assert detect_self_modified_oracle(["src/app.py"], workspace_root=tmp_path, allowed_paths=["src"]) == []


# =====================================================================
# Eixo 2: AppContainer — CREATE_SUSPENDED -> Token Inspection -> ResumeThread
# =====================================================================


def _setup_appcontainer_audit_stubs(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    create_process_ok: bool = True,
    assign_job_ok: bool = True,
    open_token_ok: bool = True,
    get_token_probe_ok: bool = True,
    get_token_read_ok: bool = True,
    get_token_is_app_container_read_ok: bool = True,
    is_app_container_probe_mode: str = "expected",
    is_app_container_read_ret_len_mode: str = "exact",
    token_is_app_container_value: int = 1,
    token_group_count: int = 0,
    configured_cap_count: int = 0,
) -> tuple[Path, list[str], list[int]]:
    sandbox_root = tmp_path / "sb"
    sandbox_root.mkdir(parents=True, exist_ok=True)
    work_root = sandbox_root / "run_1"
    work_root.mkdir(exist_ok=True)
    cwd = work_root / "cwd"
    py_exe = tmp_path / "python.exe"
    py_exe.write_text("", encoding="utf-8")

    order: list[str] = []
    closed_handles: list[int] = []
    last_error_state = {"value": 0}
    active_app_handles: set[int] = set()
    app_handle_ids = {1001, 2001, 2002, 4001}

    class _FakeKernel32:
        def LocalFree(self, _ptr) -> int:
            return 0

        def CreateJobObjectW(self, _sa, _name) -> int:
            active_app_handles.add(1001)
            return 1001

        def SetInformationJobObject(self, _h, _cls, _ptr, _sz) -> int:
            return 1

        def InitializeProcThreadAttributeList(self, buf, _cnt, _res, size_ptr) -> int:
            if buf is None:
                ctypes.cast(size_ptr, ctypes.POINTER(ctypes.c_size_t)).contents.value = 8
                return 0
            return 1

        def UpdateProcThreadAttribute(self, *_args) -> int:
            attr_id = _args[2]
            if attr_id == wa_mod.PROC_THREAD_ATTRIBUTE_SECURITY_CAPABILITIES and configured_cap_count:
                sec_ptr = ctypes.cast(_args[3], ctypes.POINTER(wa_mod._SECURITY_CAPABILITIES))
                sec_ptr.contents.CapabilityCount = configured_cap_count
            return 1

        def DeleteProcThreadAttributeList(self, _buf) -> None:
            return None

        def CreateProcessW(self, *_args) -> int:
            flags = _args[5]
            assert flags & wa_mod.CREATE_SUSPENDED
            order.append("CreateProcessW(CREATE_SUSPENDED)")
            if not create_process_ok:
                return 0
            pi_obj = ctypes.cast(
                _args[-1], ctypes.POINTER(wa_mod._PROCESS_INFORMATION)
            ).contents
            pi_obj.hProcess = 2001
            pi_obj.hThread = 2002
            pi_obj.dwProcessId = 3001
            pi_obj.dwThreadId = 3002
            active_app_handles.update({2001, 2002})
            return 1

        def AssignProcessToJobObject(self, _hj, _hp) -> int:
            order.append("AssignProcessToJobObject")
            return 1 if assign_job_ok else 0

        def ResumeThread(self, _ht) -> int:
            order.append("ResumeThread")
            return 1

        def WaitForSingleObject(self, _hp, _ms) -> int:
            order.append("WaitForSingleObject")
            return 0

        def GetExitCodeProcess(self, _hp, code_ptr) -> int:
            ctypes.cast(code_ptr, ctypes.POINTER(wa_mod.wintypes.DWORD)).contents.value = 0
            return 1

        def TerminateJobObject(self, _hj, _code) -> int:
            order.append("TerminateJobObject")
            return 1

        def TerminateProcess(self, _hp, _code) -> int:
            order.append("TerminateProcess")
            return 1

        def CloseHandle(self, h) -> int:
            handle = int(h)
            closed_handles.append(handle)
            if handle in active_app_handles:
                active_app_handles.remove(handle)
            elif handle in app_handle_ids:
                raise AssertionError(f"double close of app handle {handle}")
            return 1

    class _FakeAdvapi32:
        def ConvertSidToStringSidW(self, _sid, _p_str) -> int:
            return 1

        def FreeSid(self, _sid) -> None:
            return None

        def OpenProcessToken(self, _hp, _access, h_token_ptr) -> int:
            order.append("OpenProcessToken")
            if not open_token_ok:
                return 0
            ctypes.cast(h_token_ptr, ctypes.POINTER(wa_mod.wintypes.HANDLE)).contents.value = 4001
            active_app_handles.add(4001)
            return 1

        def GetTokenInformation(self, _ht, _cls, buf, buf_len, ret_len_ptr) -> int:
            ret_len = ctypes.cast(
                ret_len_ptr, ctypes.POINTER(wa_mod.wintypes.DWORD)
            ).contents
            dword_size = ctypes.sizeof(wa_mod.wintypes.DWORD)
            if _cls == wa_mod.TokenIsAppContainer:
                if buf is None:
                    order.append("GetTokenInformation(TokenIsAppContainer,probe)")
                    if is_app_container_probe_mode == "expected":
                        last_error_state["value"] = wa_mod.ERROR_INSUFFICIENT_BUFFER
                        ret_len.value = dword_size
                        return 0
                    if is_app_container_probe_mode == "true":
                        last_error_state["value"] = wa_mod.ERROR_INSUFFICIENT_BUFFER
                        ret_len.value = dword_size
                        return 1
                    if is_app_container_probe_mode == "wrong_error":
                        last_error_state["value"] = 5
                        ret_len.value = dword_size
                        return 0
                    if is_app_container_probe_mode == "ret_len_zero":
                        last_error_state["value"] = wa_mod.ERROR_INSUFFICIENT_BUFFER
                        ret_len.value = 0
                        return 0
                    if is_app_container_probe_mode == "ret_len_too_small":
                        last_error_state["value"] = wa_mod.ERROR_INSUFFICIENT_BUFFER
                        ret_len.value = dword_size - 1
                        return 0
                    if is_app_container_probe_mode == "ret_len_too_large":
                        last_error_state["value"] = wa_mod.ERROR_INSUFFICIENT_BUFFER
                        ret_len.value = dword_size + 4
                        return 0
                    raise AssertionError(
                        f"unknown is_app_container_probe_mode: {is_app_container_probe_mode}"
                    )
                order.append("GetTokenInformation(TokenIsAppContainer,read)")
                if not get_token_is_app_container_read_ok:
                    last_error_state["value"] = 5
                    return 0
                if is_app_container_read_ret_len_mode == "exact":
                    ret_len.value = dword_size
                elif is_app_container_read_ret_len_mode == "zero":
                    ret_len.value = 0
                elif is_app_container_read_ret_len_mode == "too_small":
                    ret_len.value = dword_size - 1
                elif is_app_container_read_ret_len_mode == "too_large":
                    ret_len.value = dword_size + 4
                else:
                    raise AssertionError(
                        "unknown is_app_container_read_ret_len_mode: "
                        f"{is_app_container_read_ret_len_mode}"
                    )
                if ret_len.value:
                    ctypes.memmove(
                        buf,
                        ctypes.byref(
                            wa_mod.wintypes.DWORD(token_is_app_container_value)
                        ),
                        min(ret_len.value, dword_size),
                    )
                last_error_state["value"] = 0
                return 1
            if buf is None:
                order.append("GetTokenInformation(TokenCapabilities,probe)")
                if not get_token_probe_ok:
                    last_error_state["value"] = 5
                    ret_len.value = 0
                    return 0
                needed = ctypes.sizeof(wa_mod._TOKEN_GROUPS)
                last_error_state["value"] = wa_mod.ERROR_INSUFFICIENT_BUFFER
                ret_len.value = needed
                return 0
            order.append("GetTokenInformation(TokenCapabilities,read)")
            if not get_token_read_ok:
                last_error_state["value"] = 5
                return 0
            needed = ctypes.sizeof(wa_mod._TOKEN_GROUPS)
            ret_len.value = needed
            tg = wa_mod._TOKEN_GROUPS()
            tg.GroupCount = token_group_count
            ctypes.memmove(buf, ctypes.byref(tg), needed)
            last_error_state["value"] = 0
            return 1

    class _FakeUserenv:
        def CreateAppContainerProfile(self, *_args) -> int:
            ctypes.cast(_args[-1], ctypes.POINTER(ctypes.c_void_p)).contents.value = 999
            return 0

        def DeleteAppContainerProfile(self, _name) -> int:
            return 0

    fake_k32 = _FakeKernel32()
    fake_adv = _FakeAdvapi32()
    fake_ue = _FakeUserenv()

    def _fake_windll(name: str, use_last_error: bool = False) -> Any:
        return {"kernel32": fake_k32, "advapi32": fake_adv, "userenv": fake_ue}[name]

    os_proxy = SimpleNamespace(
        name="nt",
        environ={"LOCALAPPDATA": str(tmp_path / "host_lad"), "SYSTEMROOT": r"C:\Windows"},
        mkdir=os.mkdir,
        fspath=os.fspath,
        path=os.path,
        chmod=os.chmod,
        lstat=os.lstat,
        lexists=os.path.lexists,
    )
    monkeypatch.setattr(wa_mod, "os", os_proxy)
    monkeypatch.setattr(wa_mod.ctypes, "WinDLL", _fake_windll, raising=False)
    monkeypatch.setattr(
        wa_mod.ctypes, "get_last_error", lambda: last_error_state["value"], raising=False
    )
    monkeypatch.setattr(wa_mod, "verify_sandbox_root", lambda _p: None)
    monkeypatch.setattr(wa_mod, "inspect_python_runtime_acl", lambda _p, **_kw: None)
    monkeypatch.setattr(wa_mod, "apply_execution_acls", lambda *_a: None)
    monkeypatch.setattr(wa_mod, "get_appcontainer_folder_relpath", lambda _s, _l: "ac_rel")
    monkeypatch.setattr(
        wa_mod, "prepare_appcontainer_localappdata_dirs", lambda c, s, r: (c, c / "temp")
    )
    monkeypatch.setattr(wa_mod, "resolve_env_localappdata", lambda *_a, **_kw: str(cwd))
    monkeypatch.setattr(wa_mod, "create_unique_work_root", lambda _r, _id: work_root)
    monkeypatch.setattr(wa_mod, "validate_handle_containment", lambda *_a, **_kw: None)
    monkeypatch.setattr(wa_mod, "_create_inheritable_pipe", lambda _k: (11, 12))
    monkeypatch.setattr(wa_mod, "_read_pipe_bounded", lambda *_a, **_kw: None)
    monkeypatch.setattr(wa_mod, "_poll_job_drained", lambda *_a, **_kw: True)
    if os.name != "nt":
        orig_build = wa_mod.build_minimal_env_block

        def _portable_env_block(*args: Any, **kwargs: Any) -> Any:
            py_dir = kwargs.get("python_runtime_dir")
            if isinstance(py_dir, str) and py_dir.startswith("/"):
                kwargs = {**kwargs, "python_runtime_dir": f"C:{ntpath.normpath(py_dir)}"}
            return orig_build(*args, **kwargs)

        monkeypatch.setattr(wa_mod, "build_minimal_env_block", _portable_env_block)

    return py_exe, order, closed_handles


def _assert_fail_closed_and_cleaned(order: list[str], closed: list[int]) -> None:
    assert "ResumeThread" not in order
    assert "TerminateJobObject" in order
    terminate_idx = order.index("TerminateJobObject")
    assert "WaitForSingleObject" in order
    assert terminate_idx < order.index("WaitForSingleObject")
    assert closed.count(1001) == 1
    assert closed.count(2001) == 1
    assert closed.count(2002) == 1
    assert closed.count(4001) == order.count("OpenProcessToken")


def test_appcontainer_suspended_token_validation_order_and_zero_counts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    py_exe, order, closed = _setup_appcontainer_audit_stubs(tmp_path, monkeypatch)
    res = wa_mod.run_python_in_appcontainer(
        AppContainerConfig(python_exe=py_exe, sandbox_root=tmp_path / "sb"),
        ["-c", "pass"],
    )
    assert res.succeeded is True
    assert res.capability_count == 0
    assert res.token_capability_count == 0
    assert res.evidence.capability_count == 0
    assert res.evidence.token_capability_count == 0
    assert order == [
        "CreateProcessW(CREATE_SUSPENDED)",
        "AssignProcessToJobObject",
        "OpenProcessToken",
        "GetTokenInformation(TokenCapabilities,probe)",
        "GetTokenInformation(TokenCapabilities,read)",
        "OpenProcessToken",
        "GetTokenInformation(TokenIsAppContainer,probe)",
        "GetTokenInformation(TokenIsAppContainer,read)",
        "ResumeThread",
        "WaitForSingleObject",
    ]
    assert 4001 in closed and 2001 in closed and 2002 in closed and 1001 in closed


@pytest.mark.parametrize(
    "kwargs",
    [
        {"create_process_ok": False},
        {"assign_job_ok": False},
        {"open_token_ok": False},
        {"get_token_probe_ok": False},
        {"get_token_read_ok": False},
        {"token_group_count": 2},
        {"configured_cap_count": 1},
    ],
)
def test_appcontainer_fail_closed_never_resumes_and_closes_handles(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kwargs: dict[str, Any]
) -> None:
    py_exe, order, closed = _setup_appcontainer_audit_stubs(tmp_path, monkeypatch, **kwargs)
    with pytest.raises(AppContainerExecutionError):
        wa_mod.run_python_in_appcontainer(
            AppContainerConfig(python_exe=py_exe, sandbox_root=tmp_path / "sb"),
            ["-c", "pass"],
        )
    assert "ResumeThread" not in order
    if not kwargs.get("create_process_ok", True):
        assert 1001 in closed
    else:
        assert 2001 in closed and 2002 in closed and 1001 in closed
    if kwargs.get("open_token_ok", True) and kwargs.get("create_process_ok", True) and kwargs.get("assign_job_ok", True) and not kwargs.get("configured_cap_count", 0):
        assert 4001 in closed


def test_appcontainer_token_is_app_container_consulted_before_resume(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    py_exe, order, closed = _setup_appcontainer_audit_stubs(tmp_path, monkeypatch)
    res = wa_mod.run_python_in_appcontainer(
        AppContainerConfig(python_exe=py_exe, sandbox_root=tmp_path / "sb"),
        ["-c", "pass"],
    )
    assert res.succeeded is True
    assert res.token_is_app_container is True
    assert res.evidence.token_is_app_container is True
    capability_read_idx = order.index("GetTokenInformation(TokenCapabilities,read)")
    token_probe_idx = order.index("GetTokenInformation(TokenIsAppContainer,probe)")
    token_read_idx = order.index("GetTokenInformation(TokenIsAppContainer,read)")
    resume_idx = order.index("ResumeThread")
    assert capability_read_idx < token_probe_idx < token_read_idx < resume_idx


@pytest.mark.parametrize("dword_value", [0, 2])
def test_appcontainer_token_is_app_container_non_one_dword_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, dword_value: int
) -> None:
    py_exe, order, closed = _setup_appcontainer_audit_stubs(
        tmp_path, monkeypatch, token_is_app_container_value=dword_value
    )
    with pytest.raises(AppContainerExecutionError):
        wa_mod.run_python_in_appcontainer(
            AppContainerConfig(python_exe=py_exe, sandbox_root=tmp_path / "sb"),
            ["-c", "pass"],
        )
    probe_idx = order.index("GetTokenInformation(TokenIsAppContainer,probe)")
    read_idx = order.index("GetTokenInformation(TokenIsAppContainer,read)")
    assert probe_idx < read_idx < order.index("TerminateJobObject")
    _assert_fail_closed_and_cleaned(order, closed)


def test_appcontainer_token_is_app_container_read_api_false_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    py_exe, order, closed = _setup_appcontainer_audit_stubs(
        tmp_path, monkeypatch, get_token_is_app_container_read_ok=False
    )
    with pytest.raises(AppContainerExecutionError):
        wa_mod.run_python_in_appcontainer(
            AppContainerConfig(python_exe=py_exe, sandbox_root=tmp_path / "sb"),
            ["-c", "pass"],
        )
    assert order.count("GetTokenInformation(TokenIsAppContainer,probe)") == 1
    assert order.count("GetTokenInformation(TokenIsAppContainer,read)") == 1
    probe_idx = order.index("GetTokenInformation(TokenIsAppContainer,probe)")
    read_idx = order.index("GetTokenInformation(TokenIsAppContainer,read)")
    assert probe_idx < read_idx < order.index("TerminateJobObject")
    _assert_fail_closed_and_cleaned(order, closed)


@pytest.mark.parametrize(
    "probe_mode",
    [
        "true",
        "wrong_error",
        "ret_len_zero",
        "ret_len_too_small",
        "ret_len_too_large",
    ],
)
def test_appcontainer_token_is_app_container_probe_contract_violations_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, probe_mode: str
) -> None:
    py_exe, order, closed = _setup_appcontainer_audit_stubs(
        tmp_path, monkeypatch, is_app_container_probe_mode=probe_mode
    )
    with pytest.raises(AppContainerExecutionError):
        wa_mod.run_python_in_appcontainer(
            AppContainerConfig(python_exe=py_exe, sandbox_root=tmp_path / "sb"),
            ["-c", "pass"],
        )
    assert order.count("GetTokenInformation(TokenIsAppContainer,probe)") == 1
    assert "GetTokenInformation(TokenIsAppContainer,read)" not in order
    probe_idx = order.index("GetTokenInformation(TokenIsAppContainer,probe)")
    assert probe_idx < order.index("TerminateJobObject")
    _assert_fail_closed_and_cleaned(order, closed)


@pytest.mark.parametrize("read_len_mode", ["zero", "too_small", "too_large"])
def test_appcontainer_token_is_app_container_read_invalid_ret_len_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, read_len_mode: str
) -> None:
    py_exe, order, closed = _setup_appcontainer_audit_stubs(
        tmp_path, monkeypatch, is_app_container_read_ret_len_mode=read_len_mode
    )
    with pytest.raises(AppContainerExecutionError):
        wa_mod.run_python_in_appcontainer(
            AppContainerConfig(python_exe=py_exe, sandbox_root=tmp_path / "sb"),
            ["-c", "pass"],
        )
    assert order.count("GetTokenInformation(TokenIsAppContainer,probe)") == 1
    assert order.count("GetTokenInformation(TokenIsAppContainer,read)") == 1
    probe_idx = order.index("GetTokenInformation(TokenIsAppContainer,probe)")
    read_idx = order.index("GetTokenInformation(TokenIsAppContainer,read)")
    assert probe_idx < read_idx < order.index("TerminateJobObject")
    _assert_fail_closed_and_cleaned(order, closed)


def test_mission_executor_rejects_nonzero_capabilities_and_oracle_fail_closed(
    tmp_path: Path,
) -> None:
    repo_root = tmp_path / "repo"
    repo_root.mkdir()
    subprocess.run(["git", "init"], cwd=repo_root, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "t@t.local"], cwd=repo_root, check=True)
    subprocess.run(["git", "config", "user.name", "T"], cwd=repo_root, check=True)
    _write_file(repo_root, "src/app.py", "def f(): return 1\n")
    _write_file(repo_root, "tests/test_app.py", "from src.app import f\n")
    subprocess.run(["git", "add", "."], cwd=repo_root, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo_root, check=True, capture_output=True)

    db = Database(tmp_path / "exec.db")
    repo = CockpitRepository(db)
    project = repo.create_project(Project(name="W2B", north_star="Isolation"))
    stage = repo.create_stage(
        Stage(project_id=project.id, title="S", objective="O", status=StageStatus.ACTIVE)
    )
    dec = repo.create_decision(
        Decision(
            project_id=project.id,
            stage_id=stage.id,
            statement="D",
            rationale="R",
            author="lead",
            lifecycle_state=LifecycleState.APPROVED,
        )
    )
    snap: dict[str, Any] = {
        "project": {"id": project.id, "name": project.name, "north_star": project.north_star},
        "stage": {"id": stage.id, "title": stage.title, "objective": stage.objective, "done_criteria": []},
        "selection": {"route": "focus"},
        "constraints": [],
        "acceptance_criteria": [],
        "hard_facts": [],
        "narrative_summary": [],
        "decisions": [],
        "skills": [],
        "budget": {"limit": 2000, "estimated_tokens": 20, "estimator": "approx", "precision": "exact"},
    }
    snap["content_hash"] = _hash_snapshot_core(snap)
    pkg = repo.save_package(
        Package(
            stage_id=stage.id,
            version=1,
            route=RouteType.FOCUS,
            compiler_version="1.0",
            budget_limit=2000,
            fixed_tokens=10,
            required_tokens=10,
            estimated_tokens=20,
            estimator="approx",
            precision="exact",
            status=PackageStatus.APPROVED,
            snapshot=snap,
            markdown_render="# W2B\n",
            content_hash=snap["content_hash"],
            approved_by="lead",
            approved_at=utc_now_iso(),
            approval_rationale="OK",
        ),
        [],
    )
    env_svc = MissionEnvelopeService(repo)
    env = env_svc.create_envelope(
        project_id=project.id,
        goal_id="g1",
        mission_id="msn_w2b",
        base_ref="HEAD",
        objective="Testar capabilities",
        package_id=pkg.id,
        context_hash=pkg.content_hash,
        decision_ids=[dec.id],
        allowed_read_paths=["src"],
        allowed_write_paths=["src"],
        forbidden_paths=[],
        allowed_commands=[CommandSpec(executable="python.exe", argv=["-c", "pass"])],
        acceptance_criteria=["pytest pass"],
        execution_policy_id="local_only",
    )
    env = env_svc.validate_envelope(env.id, actor="val")
    env = env_svc.authorize_envelope(env.id, authorized_by="lead", authorization_ref=dec.id)

    def _harness_nonzero_caps(
        config: AppContainerConfig,
        python_args: Sequence[str],
        *,
        working_subdir: str | None = None,
        pre_execution_hook: Callable[[Path], None] | None = None,
        post_execution_hook: Callable[[Path, AppContainerResult], None] | None = None,
    ) -> AppContainerResult:
        work_dir = tmp_path / "sb_exec"
        if work_dir.exists():
            shutil.rmtree(work_dir)
        cwd = work_dir / (working_subdir or "cwd")
        work_dir.mkdir(parents=True, exist_ok=True)
        if pre_execution_hook:
            pre_execution_hook(cwd)
        _write_file(cwd, "src/app.py", "def f(): return 2\n")
        res = AppContainerResult(
            exit_code=0,
            stdout="OK\n",
            stderr="",
            output_truncated=False,
            timed_out=False,
            termination_state=TerminationState.TERMINATION_CONFIRMED,
            evidence=ExecutionEvidence(
                creation=PhaseStatus.VERIFIED,
                identity=PhaseStatus.VERIFIED,
                environment=PhaseStatus.VERIFIED,
                filesystem=PhaseStatus.VERIFIED,
                network=PhaseStatus.NOT_APPLICABLE,
                termination=TerminationState.TERMINATION_CONFIRMED,
                cleanup=PhaseStatus.VERIFIED,
                capability_count=0,
                token_capability_count=1,
            ),
            cleanup_errors=(),
            profile_name="test",
            work_root=work_dir,
            cwd=cwd,
        )
        if post_execution_hook:
            post_execution_hook(cwd, res)
        return res

    svc = MissionExecutorService(repo, harness_runner=_harness_nonzero_caps)
    rec = svc.execute_envelope(
        env.id,
        repo_root=repo_root,
        appcontainer_config=AppContainerConfig(
            python_exe=tmp_path / "python.exe",
            sandbox_root=tmp_path / "sb_cfg",
            timeout_seconds=15.0,
            active_process_limit=4,
            job_memory_limit_bytes=256 * 1024 * 1024,
        ),
        python_args=["-c", "pass"],
    )
    assert rec.final_status == MissionEnvelopeStatus.INTERRUPTED
    assert rec.patch_discarded is True


def _make_repo_and_envelope(tmp_path: Path) -> tuple[CockpitRepository, str]:
    repo_root = tmp_path / "repo"
    repo_root.mkdir()
    subprocess.run(["git", "init"], cwd=repo_root, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "t@t.local"], cwd=repo_root, check=True)
    subprocess.run(["git", "config", "user.name", "T"], cwd=repo_root, check=True)
    _write_file(repo_root, "src/app.py", "def f(): return 1\n")
    _write_file(repo_root, "tests/test_app.py", "from src.app import f\n")
    subprocess.run(["git", "add", "."], cwd=repo_root, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo_root, check=True, capture_output=True)

    db = Database(tmp_path / "exec.db")
    repo = CockpitRepository(db)
    project = repo.create_project(Project(name="LOC", north_star="Isolation"))
    stage = repo.create_stage(
        Stage(project_id=project.id, title="S", objective="O", status=StageStatus.ACTIVE)
    )
    dec = repo.create_decision(
        Decision(
            project_id=project.id,
            stage_id=stage.id,
            statement="D",
            rationale="R",
            author="lead",
            lifecycle_state=LifecycleState.APPROVED,
        )
    )
    snap: dict[str, Any] = {
        "project": {"id": project.id, "name": project.name, "north_star": project.north_star},
        "stage": {"id": stage.id, "title": stage.title, "objective": stage.objective, "done_criteria": []},
        "selection": {"route": "focus"},
        "constraints": [],
        "acceptance_criteria": [],
        "hard_facts": [],
        "narrative_summary": [],
        "decisions": [],
        "skills": [],
        "budget": {"limit": 2000, "estimated_tokens": 20, "estimator": "approx", "precision": "exact"},
    }
    snap["content_hash"] = _hash_snapshot_core(snap)
    pkg = repo.save_package(
        Package(
            stage_id=stage.id,
            version=1,
            route=RouteType.FOCUS,
            compiler_version="1.0",
            budget_limit=2000,
            fixed_tokens=10,
            required_tokens=10,
            estimated_tokens=20,
            estimator="approx",
            precision="exact",
            status=PackageStatus.APPROVED,
            snapshot=snap,
            markdown_render="# LOC\n",
            content_hash=snap["content_hash"],
            approved_by="lead",
            approved_at=utc_now_iso(),
            approval_rationale="OK",
        ),
        [],
    )
    env_svc = MissionEnvelopeService(repo)
    env = env_svc.create_envelope(
        project_id=project.id,
        goal_id="g1",
        mission_id="msn_loc",
        base_ref="HEAD",
        objective="Testar LOCAL_ONLY",
        package_id=pkg.id,
        context_hash=pkg.content_hash,
        decision_ids=[dec.id],
        allowed_read_paths=["src"],
        allowed_write_paths=["src"],
        forbidden_paths=[],
        allowed_commands=[CommandSpec(executable="python.exe", argv=["-c", "pass"])],
        acceptance_criteria=["pytest pass"],
        execution_policy_id="local_only",
    )
    env = env_svc.validate_envelope(env.id, actor="val")
    env = env_svc.authorize_envelope(env.id, authorized_by="lead", authorization_ref=dec.id)
    return repo, env.id


def _make_harness_result(
    tmp_path: Path,
    *,
    capability_count: int | None,
    token_capability_count: int | None,
    token_is_app_container: bool | None,
) -> AppContainerResult:
    return AppContainerResult(
        exit_code=0,
        stdout="OK\n",
        stderr="",
        output_truncated=False,
        timed_out=False,
        termination_state=TerminationState.TERMINATION_CONFIRMED,
        evidence=ExecutionEvidence(
            creation=PhaseStatus.VERIFIED,
            identity=PhaseStatus.VERIFIED,
            environment=PhaseStatus.VERIFIED,
            filesystem=PhaseStatus.VERIFIED,
            network=PhaseStatus.NOT_APPLICABLE,
            termination=TerminationState.TERMINATION_CONFIRMED,
            cleanup=PhaseStatus.VERIFIED,
            capability_count=capability_count,
            token_capability_count=token_capability_count,
            token_is_app_container=token_is_app_container,
        ),
        cleanup_errors=(),
        profile_name="test",
        work_root=tmp_path / "sb",
        cwd=tmp_path / "sb" / "cwd",
    )


def _run_locally_only(
    tmp_path: Path,
    repo: CockpitRepository,
    env_id: str,
    capability_count: int | None,
    token_capability_count: int | None,
    token_is_app_container: bool | None,
) -> MissionExecutionRecord:
    work_dir = tmp_path / "sb_exec"
    if work_dir.exists():
        shutil.rmtree(work_dir)
    cwd = work_dir / "cwd"
    work_dir.mkdir(parents=True, exist_ok=True)

    def _harness(
        config: AppContainerConfig,
        python_args: Sequence[str],
        *,
        working_subdir: str | None = None,
        pre_execution_hook: Callable[[Path], None] | None = None,
        post_execution_hook: Callable[[Path, AppContainerResult], None] | None = None,
    ) -> AppContainerResult:
        if pre_execution_hook:
            pre_execution_hook(cwd)
        _write_file(cwd, "src/app.py", "def f(): return 2\n")
        res = _make_harness_result(
            tmp_path,
            capability_count=capability_count,
            token_capability_count=token_capability_count,
            token_is_app_container=token_is_app_container,
        )
        if post_execution_hook:
            post_execution_hook(cwd, res)
        return res

    svc = MissionExecutorService(repo, harness_runner=_harness)
    return svc.execute_envelope(
        env_id,
        repo_root=tmp_path / "repo",
        appcontainer_config=AppContainerConfig(
            python_exe=tmp_path / "python.exe",
            sandbox_root=tmp_path / "sb_cfg",
            timeout_seconds=15.0,
            active_process_limit=4,
            job_memory_limit_bytes=256 * 1024 * 1024,
        ),
        python_args=["-c", "pass"],
    )


@pytest.mark.parametrize(
    "capability_count,token_capability_count,token_is_app_container,expected_status",
    [
        (None, 0, True, MissionEnvelopeStatus.INTERRUPTED),
        (0, None, True, MissionEnvelopeStatus.INTERRUPTED),
        (0, 0, None, MissionEnvelopeStatus.INTERRUPTED),
        (0, 0, False, MissionEnvelopeStatus.INTERRUPTED),
        (0, 0, True, MissionEnvelopeStatus.COMPLETED),
    ],
)
def test_mission_executor_local_only_capability_evidence_strict(
    tmp_path: Path,
    capability_count: int | None,
    token_capability_count: int | None,
    token_is_app_container: bool | None,
    expected_status: MissionEnvelopeStatus,
) -> None:
    repo, env_id = _make_repo_and_envelope(tmp_path)
    rec = _run_locally_only(
        tmp_path,
        repo,
        env_id,
        capability_count,
        token_capability_count,
        token_is_app_container,
    )
    assert rec.final_status == expected_status
    if expected_status == MissionEnvelopeStatus.COMPLETED:
        assert rec.patch_discarded is False
        assert rec.governance_verdict == GovernanceVerdict.ALLOW
    else:
        assert rec.patch_discarded is True


@pytest.mark.skipif(os.name != "nt", reason="Windows-only real AppContainer test")
def test_real_windows_appcontainer_zero_capabilities_before_resume() -> None:
    """Executa AppContainer real no Windows quando sandbox_root e runtime estiverem provisionados."""
    sandbox_root, python_exe = resolve_harness_paths_from_env(
        default_python_exe=Path(sys.executable)
    )
    assert python_exe is not None
    try:
        verify_sandbox_root(sandbox_root)
        inspect_python_runtime_acl(python_exe)
    except Exception as exc:  # noqa: BLE001
        pytest.skip(f"Ambiente Windows sem sandbox provisionado para AppContainer real: {exc}")

    res = wa_mod.run_python_in_appcontainer(
        AppContainerConfig(python_exe=python_exe, sandbox_root=sandbox_root),
        ["-c", "print('ac_zero_caps_ok')"],
    )
    assert res.succeeded is True
    assert res.capability_count == 0
    assert res.token_capability_count == 0
    assert res.token_is_app_container is True
    assert res.evidence.capability_count == 0
    assert res.evidence.token_capability_count == 0
    assert res.evidence.token_is_app_container is True
    assert "ac_zero_caps_ok" in res.stdout


def test_oracle_closure_handles_utf8_bom_in_root_and_transitive_modules(tmp_path: Path) -> None:
    _write_file(
        tmp_path,
        "tests/test_bom_root.py",
        "\ufeffimport src.helper_bom\n\ndef test_ok():\n    assert True\n",
    )
    _write_file(
        tmp_path,
        "src/helper_bom.py",
        "\ufeffdef helper():\n    return 42\n",
    )
    _write_file(tmp_path, "src/app.py", "def main():\n    return 1\n")

    ok_res = analyze_oracle_closure(
        ["src/app.py"],
        workspace_root=tmp_path,
        allowed_paths=["src/app.py"],
    )
    assert ok_res.fail_closed_errors == ()
    assert ok_res.blocked is False

    bad_res = analyze_oracle_closure(
        ["src/helper_bom.py"],
        workspace_root=tmp_path,
        allowed_paths=["src/app.py"],
    )
    assert bad_res.fail_closed_errors == ()
    assert bad_res.blocked is True
    assert bad_res.compromised_paths == ("src/helper_bom.py",)
