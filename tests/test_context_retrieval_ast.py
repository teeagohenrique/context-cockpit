"""Testes da camada externa read-only de Sinais + AST Python + Âncoras (Fatia 4.2c)."""

from __future__ import annotations

import ast
import subprocess
from pathlib import Path

import pytest

from cockpit.domain.enums import (
    ContextItemType,
    LifecycleState,
    RouteType,
    ValidityState,
)
from cockpit.domain.models import ContextItem, Project, Stage
from cockpit.repositories.database import Database
from cockpit.repositories.store import CockpitRepository
from cockpit.retrieval import (
    RetrievalLimits,
    RetrievalScope,
    evaluate_validity_state,
    extract_task_signals,
    resolve_head_commit_sha,
    retrieve_python_ast_context,
)
from cockpit.services.compiler import ContextCompiler
from cockpit.services.workspace_isolation import TRUSTED_TCB_PATHS, _is_tcb_path


def _init_git_repo(repo_dir: Path) -> str:
    subprocess.run(["git", "init"], cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "ci@cockpit.local"], cwd=repo_dir, check=True)
    subprocess.run(["git", "config", "user.name", "Cockpit CI"], cwd=repo_dir, check=True)
    subprocess.run(["git", "add", "."], cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo_dir, check=True, capture_output=True)
    return subprocess.check_output(
        ["git", "rev-parse", "HEAD"], cwd=repo_dir, text=True
    ).strip()


def test_extract_task_signals_deterministic_ignores_dot_and_traversal() -> None:
    signals = extract_task_signals(
        "Não remover validações em `src/app.py` nem `Service.run` (../secret.py e .).",
        allowed_read_paths=[".", "src/helper.py", "../outside.py"],
        acceptance_criteria=["Testar `cockpit.services.compiler`"],
        error_text='Traceback:\n  File "src/app.py", line 12, in compute_total\n',
    )
    assert signals.explicit_paths == ("src/app.py", "src/helper.py")
    assert "." not in signals.explicit_paths
    assert "Service" in signals.symbol_names
    assert "run" in signals.symbol_names
    assert "compute_total" in signals.symbol_names
    assert "cockpit.services.compiler" in signals.module_names
    assert signals == extract_task_signals(
        "Não remover validações em `src/app.py` nem `Service.run` (../secret.py e .).",
        allowed_read_paths=[".", "src/helper.py", "../outside.py"],
        acceptance_criteria=["Testar `cockpit.services.compiler`"],
        error_text='Traceback:\n  File "src/app.py", line 12, in compute_total\n',
    )


def test_retrieve_python_ast_context_extracts_symbols_and_respects_import_depth(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    (repo / "src").mkdir(parents=True)
    (repo / "src" / "helper.py").write_text(
        "def helper_fn(x: int) -> int:\n    return x + 1\n",
        encoding="utf-8",
    )
    (repo / "src" / "app.py").write_text(
        "from src.helper import helper_fn\n\ndef main_fn() -> int:\n    return helper_fn(1)\n",
        encoding="utf-8",
    )
    head_sha = _init_git_repo(repo)
    signals = extract_task_signals("Corrigir `main_fn` e `helper_fn` em `src/app.py`.")

    rep_depth1 = retrieve_python_ast_context(
        repo_root=repo,
        signals=signals,
        scope=RetrievalScope(allowed_read_paths=("src",)),
        limits=RetrievalLimits(max_import_depth=1),
    )
    assert rep_depth1.commit_sha == head_sha
    assert rep_depth1.files_inspected == 2
    locators = [c.locator for c in rep_depth1.candidates]
    assert any(loc.startswith("src/app.py:") and loc.endswith("#main_fn") for loc in locators)
    assert any(loc.startswith("src/helper.py:") and loc.endswith("#helper_fn") for loc in locators)
    assert all(c.untrusted is True for c in rep_depth1.candidates)
    assert all(c.validity_state == ValidityState.CURRENT for c in rep_depth1.candidates)

    rep_depth0 = retrieve_python_ast_context(
        repo_root=repo,
        signals=signals,
        scope=RetrievalScope(allowed_read_paths=("src",)),
        limits=RetrievalLimits(max_import_depth=0),
    )
    assert rep_depth0.files_inspected == 1
    assert all(c.locator.startswith("src/app.py:") for c in rep_depth0.candidates)


def test_ast_parser_never_executes_target_code(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    (repo / "src").mkdir(parents=True)
    pwned = tmp_path / "pwned.txt"
    (repo / "src" / "evil.py").write_text(
        f"import pathlib\npathlib.Path({str(pwned)!r}).write_text('boom')\n\ndef target():\n    return 1\n",
        encoding="utf-8",
    )
    signals = extract_task_signals("Inspecionar `target` em `src/evil.py`.")
    rep = retrieve_python_ast_context(
        repo_root=repo,
        signals=signals,
        scope=RetrievalScope(allowed_read_paths=("src",)),
    )
    assert not pwned.exists()
    assert len(rep.candidates) == 1
    assert rep.candidates[0].validity_state == ValidityState.UNKNOWN


def test_security_guards_forbidden_unidirectional_sensitive_syntax_size_and_secrets(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    (repo / "src" / "sub").mkdir(parents=True)
    (repo / "other").mkdir(parents=True)
    (repo / ".env").write_text("SECRET=1\n", encoding="utf-8")
    (repo / "src" / "sub" / "secret_mod.py").write_text(
        "def run():\n    return 1\n", encoding="utf-8"
    )
    (repo / "other" / "outside.py").write_text("def run():\n    return 2\n", encoding="utf-8")
    (repo / "src" / "broken.py").write_text("def broken(:\n", encoding="utf-8")
    (repo / "src" / "big.py").write_text("def big():\n    return '" + ("x" * 500) + "'\n", encoding="utf-8")
    (repo / "src" / "leaked.py").write_text(
        "def leaked():\n    token = 'sk-" + ("A" * 32) + "'\n    return token\n",
        encoding="utf-8",
    )

    signals = extract_task_signals(
        "Checar `run`, `broken`, `big`, `leaked` em `src/sub/secret_mod.py`, "
        "`other/outside.py`, `src/broken.py`, `src/big.py`, `src/leaked.py`."
    )
    # Unidirectional: allowed_read_paths=('src/sub/secret_mod.py',) does NOT allow 'src/' parent,
    # and forbidden_paths=('src/sub',) wins over allowed_read_paths.
    scope = RetrievalScope(
        allowed_read_paths=("src/sub/secret_mod.py", "src/broken.py", "src/big.py", "src/leaked.py"),
        forbidden_paths=("src/sub",),
    )
    rep = retrieve_python_ast_context(
        repo_root=repo,
        signals=signals,
        scope=scope,
        limits=RetrievalLimits(max_file_bytes=200),
    )
    reasons = {s.locator: s.reason_code for s in rep.skipped}
    assert reasons["src/sub/secret_mod.py"] == "SKIPPED_FORBIDDEN_PATH"
    assert reasons["other/outside.py"] == "SKIPPED_OUTSIDE_ALLOWED_READ"
    assert reasons["src/broken.py"] == "SKIPPED_PARSE_ERROR"
    assert reasons["src/big.py"] == "SKIPPED_FILE_TOO_LARGE"
    assert any(k.startswith("src/leaked.py:") and v == "SKIPPED_SECRET_DETECTED" for k, v in reasons.items())
    assert rep.candidates == ()


def test_symlink_or_reparse_point_is_blocked(tmp_path: Path, monkeypatch) -> None:
    repo = tmp_path / "repo"
    (repo / "src").mkdir(parents=True)
    target = repo / "src" / "mod.py"
    target.write_text("def ok():\n    return 1\n", encoding="utf-8")

    monkeypatch.setattr(
        "cockpit.retrieval.ast_retriever.is_symlink_or_reparse_point",
        lambda p: Path(p).name == "mod.py",
    )
    signals = extract_task_signals("Checar `ok` em `src/mod.py`.")
    rep = retrieve_python_ast_context(
        repo_root=repo,
        signals=signals,
        scope=RetrievalScope(allowed_read_paths=("src",)),
    )
    assert rep.candidates == ()
    assert any(s.reason_code == "SKIPPED_SYMLINK_OR_REPARSE" for s in rep.skipped)


def test_missing_git_binary_degrades_to_unknown_without_crash(tmp_path: Path, monkeypatch) -> None:
    repo = tmp_path / "repo"
    (repo / "src").mkdir(parents=True)
    (repo / "src" / "mod.py").write_text("def fn():\n    return 1\n", encoding="utf-8")

    def _raise_no_git(*_args, **_kwargs):
        raise FileNotFoundError("git not found")

    monkeypatch.setattr(subprocess, "run", _raise_no_git)
    assert resolve_head_commit_sha(repo) is None
    rep = retrieve_python_ast_context(
        repo_root=repo,
        signals=extract_task_signals("Checar `fn` em `src/mod.py`."),
        scope=RetrievalScope(allowed_read_paths=("src",)),
    )
    assert rep.commit_sha is None
    assert len(rep.candidates) == 1
    assert rep.candidates[0].validity_state == ValidityState.UNKNOWN


def test_evaluate_validity_state_current_stale_and_unknown(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    (repo / "src").mkdir(parents=True)
    mod = repo / "src" / "mod.py"
    mod.write_text("def fn():\n    return 1\n", encoding="utf-8")
    head_sha = _init_git_repo(repo)

    scope = RetrievalScope(allowed_read_paths=("src",))
    rep = retrieve_python_ast_context(
        repo_root=repo,
        signals=extract_task_signals("Checar `fn` em `src/mod.py`."),
        scope=scope,
    )
    cand = rep.candidates[0]
    assert evaluate_validity_state(cand, repo_root=repo, current_commit_sha=head_sha, scope=scope) == ValidityState.CURRENT
    assert evaluate_validity_state(cand, repo_root=repo, current_commit_sha="0" * 40, scope=scope) == ValidityState.STALE

    mod.write_text("def fn():\n    return 2\n", encoding="utf-8")
    assert evaluate_validity_state(cand, repo_root=repo, current_commit_sha=head_sha, scope=scope) == ValidityState.STALE

    mod.unlink()
    assert evaluate_validity_state(cand, repo_root=repo, current_commit_sha=head_sha, scope=scope) == ValidityState.STALE

    cand_no_commit = cand.model_copy(update={"commit_sha": None})
    mod.write_text("def fn():\n    return 1\n", encoding="utf-8")
    assert evaluate_validity_state(cand_no_commit, repo_root=repo, current_commit_sha=head_sha, scope=scope) == ValidityState.UNKNOWN


def test_limits_and_e2e_integration_with_context_compiler(tmp_path: Path) -> None:
    repo_dir = tmp_path / "repo"
    (repo_dir / "src").mkdir(parents=True)
    (repo_dir / "src" / "mod.py").write_text(
        "def f1():\n    return 1\n\ndef f2():\n    return 2\n\ndef f3():\n    return 3\n",
        encoding="utf-8",
    )
    _init_git_repo(repo_dir)
    signals = extract_task_signals("Checar `f1`, `f2`, `f3` em `src/mod.py`.")
    rep = retrieve_python_ast_context(
        repo_root=repo_dir,
        signals=signals,
        scope=RetrievalScope(allowed_read_paths=("src",)),
        limits=RetrievalLimits(max_symbols=2),
    )
    assert len(rep.candidates) == 2
    assert any(s.reason_code == "SKIPPED_SYMBOL_LIMIT" for s in rep.skipped)

    db_repo = CockpitRepository(Database(tmp_path / "e2e.db"))
    compiler = ContextCompiler(db_repo)
    project = db_repo.create_project(Project(name="E2E 4.2c", north_star="AST governado"))
    stage = db_repo.create_stage(
        Stage(project_id=project.id, title="Stage", objective="Obj", scope=["src"])
    )
    db_repo.create_context_item(
        ContextItem(
            project_id=project.id,
            stage_id=stage.id,
            item_type=ContextItemType.CONSTRAINT,
            title="Regra",
            payload={"text": "Nunca executar código externo."},
            lifecycle_state=LifecycleState.APPROVED,
            mandatory=True,
        )
    )

    compiled = compiler.compile_route(
        stage.id, RouteType.FOCUS, 4000, external_candidates=rep.candidates
    )
    assert "<untrusted_code_evidence" in compiled.markdown_render
    assert "def f1():" in compiled.markdown_render

    # Após editar o arquivo, reavaliação marca STALE e compilador exclui automaticamente
    (repo_dir / "src" / "mod.py").write_text("def f1():\n    return 999\n", encoding="utf-8")
    stale_cands = tuple(
        c.model_copy(
            update={
                "validity_state": evaluate_validity_state(
                    c,
                    repo_root=repo_dir,
                    scope=RetrievalScope(allowed_read_paths=("src",)),
                )
            }
        )
        for c in rep.candidates
    )
    compiled_stale = compiler.compile_route(
        stage.id, RouteType.FOCUS, 4000, external_candidates=stale_cands
    )
    assert "<untrusted_code_evidence" not in compiled_stale.markdown_render
    assert len(compiled_stale.recoverable_pointers) == 2
    assert all(p.validity_state == ValidityState.STALE for p in compiled_stale.recoverable_pointers)


def test_retrieval_package_is_outside_tcb_and_not_imported_by_compiler() -> None:
    assert _is_tcb_path("src/cockpit/retrieval/__init__.py") is False
    assert _is_tcb_path("src/cockpit/retrieval/ast_retriever.py") is False
    assert not any("retrieval" in p for p in TRUSTED_TCB_PATHS)

    repo_root = Path(__file__).resolve().parents[1]
    for rel in (
        "src/cockpit/services/compiler.py",
        "src/cockpit/services/compiler_selection.py",
        "src/cockpit/services/compiler_estimation.py",
    ):
        target_file = repo_root / rel
        tree = ast.parse(target_file.read_text(encoding="utf-8"), filename=str(target_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                assert all("retrieval" not in a.name for a in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert "retrieval" not in node.module


def test_limits_reject_invalid_values() -> None:
    with pytest.raises(ValueError):
        RetrievalLimits(max_files=True)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        RetrievalLimits(max_total_tokens=0)
    with pytest.raises(ValueError):
        RetrievalLimits(max_import_depth=-1)


def test_empty_or_omitted_allowed_read_paths_denies_all_reads_fail_closed(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    (repo / "src").mkdir(parents=True)
    (repo / "src" / "mod.py").write_text("def target():\n    return 1\n", encoding="utf-8")

    signals = extract_task_signals("Checar `target` em `src/mod.py`.")

    rep_omitted = retrieve_python_ast_context(repo_root=repo, signals=signals)
    assert rep_omitted.candidates == ()
    assert any(
        s.locator == "src/mod.py" and s.reason_code == "SKIPPED_OUTSIDE_ALLOWED_READ"
        for s in rep_omitted.skipped
    )

    rep_empty = retrieve_python_ast_context(
        repo_root=repo,
        signals=signals,
        scope=RetrievalScope(allowed_read_paths=()),
    )
    assert rep_empty.candidates == ()
    assert any(
        s.locator == "src/mod.py" and s.reason_code == "SKIPPED_OUTSIDE_ALLOWED_READ"
        for s in rep_empty.skipped
    )


def test_module_resolution_validates_scope_before_probing_filesystem(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import cockpit.retrieval.ast_retriever as ast_mod

    repo = tmp_path / "repo"
    (repo / "src").mkdir(parents=True)
    (repo / "other").mkdir(parents=True)
    (repo / "src" / "main.py").write_text(
        "import forbidden_mod\ndef run():\n    return 1\n", encoding="utf-8"
    )
    (repo / "src" / "forbidden_mod.py").write_text("SECRET = 1\n", encoding="utf-8")
    (repo / "other" / "secret_mod.py").write_text("SECRET = 1\n", encoding="utf-8")

    probed_paths: list[str] = []
    real_lexists = ast_mod.os.path.lexists

    def spy_lexists(path: str | Path) -> bool:
        probed_paths.append(Path(path).as_posix())
        return real_lexists(path)

    monkeypatch.setattr(ast_mod.os.path, "lexists", spy_lexists)

    signals = extract_task_signals("Checar `run` em `src/main.py` e módulo `other.secret_mod`.")
    rep = retrieve_python_ast_context(
        repo_root=repo,
        signals=signals,
        scope=RetrievalScope(
            allowed_read_paths=("src",),
            forbidden_paths=("src/forbidden_mod.py",),
        ),
    )
    assert len(rep.candidates) == 1
    repo_posix = repo.as_posix()
    assert not any(p.startswith(f"{repo_posix}/other/") for p in probed_paths)
    assert not any(p.endswith("/src/forbidden_mod.py") for p in probed_paths)


def test_windows_case_insensitive_deduplication_preserves_original_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import cockpit.retrieval.ast_retriever as ast_mod

    repo = tmp_path / "repo"
    (repo / "src").mkdir(parents=True)
    (repo / "src" / "Mod.py").write_text("def target():\n    return 1\n", encoding="utf-8")

    monkeypatch.setattr(ast_mod, "_is_case_insensitive_fs", lambda: True)
    signals = extract_task_signals("Checar `target` em `src/Mod.py` e `src/mod.py`.")
    rep = retrieve_python_ast_context(
        repo_root=repo,
        signals=signals,
        scope=RetrievalScope(allowed_read_paths=("src",)),
    )
    assert rep.files_inspected == 1
    assert len(rep.candidates) == 1
    assert rep.candidates[0].locator.startswith("src/Mod.py:")


def test_max_files_limit_emits_skipped_file_limit(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    (repo / "src").mkdir(parents=True)
    (repo / "src" / "a.py").write_text("def fa():\n    return 1\n", encoding="utf-8")
    (repo / "src" / "b.py").write_text("def fb():\n    return 2\n", encoding="utf-8")

    signals = extract_task_signals("Checar `fa` em `src/a.py` e `fb` em `src/b.py`.")
    rep = retrieve_python_ast_context(
        repo_root=repo,
        signals=signals,
        scope=RetrievalScope(allowed_read_paths=("src",)),
        limits=RetrievalLimits(max_files=1),
    )
    assert rep.files_inspected == 1
    assert len(rep.candidates) == 1
    assert any(s.reason_code == "SKIPPED_FILE_LIMIT" for s in rep.skipped)


def test_max_total_tokens_limit_emits_skipped_token_limit(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    (repo / "src").mkdir(parents=True)
    (repo / "src" / "mod.py").write_text(
        "def f1():\n    return 1\n\n"
        "def f2():\n    # " + ("x" * 200) + "\n    return 2\n",
        encoding="utf-8",
    )

    signals = extract_task_signals("Checar `f1` e `f2` em `src/mod.py`.")
    rep = retrieve_python_ast_context(
        repo_root=repo,
        signals=signals,
        scope=RetrievalScope(allowed_read_paths=("src",)),
        limits=RetrievalLimits(max_total_tokens=15),
    )
    assert len(rep.candidates) == 1
    assert rep.candidates[0].estimated_tokens <= 15
    assert any(s.reason_code == "SKIPPED_TOKEN_LIMIT" for s in rep.skipped)
