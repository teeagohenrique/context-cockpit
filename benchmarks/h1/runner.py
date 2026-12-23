"""Runner isolado e avaliador de veredito para o Experimento A/B da H1."""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import shutil
import sqlite3
import statistics
import subprocess
import sys
import tempfile
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Literal

BASE_SHA = "f7b71d94c670dc3b573e82058273bfbb2a4a41eb"
FROZEN_MODEL = "google/gemini-3.8-flash"
DEFAULT_PROJECT_ID = "prj_ced2e27d0084"
MAX_REWORK_ROUNDS = 2
DEFAULT_TIMEOUT_SECONDS = 300

VerdictType = Literal["GANHO_REAL_COMPROVADO", "FALHA_HONESTA", "INCONCLUSIVO"]

TASK_SPECS: dict[str, dict[str, Any]] = {
    "T1": {
        "order": ("without_cockpit", "with_cockpit"),
        "targets": ["src/cockpit/export/renderer.py"],
        "subsystem_tests": [
            "tests/test_renderer.py",
            "tests/test_progressive_disclosure_contract.py",
        ],
    },
    "T2": {
        "order": ("with_cockpit", "without_cockpit"),
        "targets": [
            "src/cockpit/services/observability_correlation.py",
            "src/cockpit/services/observability_summary.py",
            "src/cockpit/api/evolution_routes.py",
        ],
        "subsystem_tests": [
            "tests/test_observability_summary.py",
            "tests/test_observability_correlation.py",
        ],
    },
    "T3": {
        "order": ("without_cockpit", "with_cockpit"),
        "targets": [
            "src/cockpit/services/egress_governance.py",
            "src/cockpit/services/agent_gateway.py",
            "src/cockpit/services/agent_proposal.py",
        ],
        "subsystem_tests": [
            "tests/test_egress_governance.py",
            "tests/test_propose_egress_gate.py",
        ],
    },
    "T4": {
        "order": ("with_cockpit", "without_cockpit"),
        "targets": [
            "src/cockpit/ingestion/skill_resources.py",
            "src/cockpit/services/skill_resource_governance.py",
            "src/cockpit/api/app.py",
        ],
        "subsystem_tests": [
            "tests/test_skill_resources_security.py",
            "tests/test_skill_resource_governance.py",
            "tests/test_api_n3_resources.py",
        ],
    },
    "T5": {
        "order": ("without_cockpit", "with_cockpit"),
        "targets": [
            "src/cockpit/services/planner.py",
            "src/cockpit/services/compiler.py",
        ],
        "subsystem_tests": [
            "tests/test_controlled_planning.py",
            "tests/test_compiler_v03.py",
        ],
    },
}

_WIN_USER_PATH_RE = re.compile(r"[A-Za-z]:\\Users\\[^\s\"'`]+", re.IGNORECASE)
_POSIX_HOME_RE = re.compile(r"/(?:home|Users)/[^\s\"'`]+")


def sanitize_text(text: str) -> str:
    """Remove caminhos locais de usuário antes de persistir saídas."""
    cleaned = _WIN_USER_PATH_RE.sub("<USER_PATH>", text)
    return _POSIX_HOME_RE.sub("<USER_PATH>", cleaned)


@dataclass(frozen=True)
class ParsedNdjsonMetrics:
    """Métricas agregadas de múltiplos eventos ``step_finish`` (fail-closed)."""

    tokens_source: Literal["PROVIDER_REPORTED", "UNAVAILABLE"]
    input_uncached: int | None
    cache_read: int | None
    cache_write: int | None
    output: int | None
    reasoning: int | None
    actual_tokens: int | None
    total_tokens_with_cache: int | None
    cost_usd: float | None
    step_count: int
    error_reason: str = ""


def parse_multistep_ndjson(raw_stdout: str) -> ParsedNdjsonMetrics:
    """Soma todos os ``step_finish`` do NDJSON em modo estritamente fail-closed."""
    step_count = 0
    total_in = 0
    total_cache_read = 0
    total_cache_write = 0
    total_out = 0
    total_reasoning = 0
    total_cost = 0.0

    for line in raw_stdout.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        try:
            event = json.loads(stripped)
        except json.JSONDecodeError:
            continue
        if not isinstance(event, dict) or event.get("type") != "step_finish":
            continue
        part = event.get("part")
        if not isinstance(part, dict):
            return ParsedNdjsonMetrics(
                tokens_source="UNAVAILABLE",
                input_uncached=None,
                cache_read=None,
                cache_write=None,
                output=None,
                reasoning=None,
                actual_tokens=None,
                total_tokens_with_cache=None,
                cost_usd=None,
                step_count=0,
                error_reason="step_finish_missing_part",
            )
        tokens = part.get("tokens")
        if not isinstance(tokens, dict):
            return ParsedNdjsonMetrics(
                tokens_source="UNAVAILABLE",
                input_uncached=None,
                cache_read=None,
                cache_write=None,
                output=None,
                reasoning=None,
                actual_tokens=None,
                total_tokens_with_cache=None,
                cost_usd=None,
                step_count=0,
                error_reason="step_finish_missing_tokens",
            )
        inp = tokens.get("input")
        out = tokens.get("output")
        if not isinstance(inp, int) or not isinstance(out, int) or inp < 0 or out < 0:
            return ParsedNdjsonMetrics(
                tokens_source="UNAVAILABLE",
                input_uncached=None,
                cache_read=None,
                cache_write=None,
                output=None,
                reasoning=None,
                actual_tokens=None,
                total_tokens_with_cache=None,
                cost_usd=None,
                step_count=0,
                error_reason="invalid_input_or_output_tokens",
            )
        reasoning = tokens.get("reasoning", 0)
        if not isinstance(reasoning, int) or reasoning < 0:
            reasoning = 0
        cache = tokens.get("cache") if isinstance(tokens.get("cache"), dict) else {}
        c_read = cache.get("read", 0)
        c_write = cache.get("write", 0)
        if not isinstance(c_read, int) or c_read < 0:
            c_read = 0
        if not isinstance(c_write, int) or c_write < 0:
            c_write = 0
        cost = part.get("cost")
        if isinstance(cost, (int, float)) and cost >= 0:
            total_cost += float(cost)

        step_count += 1
        total_in += inp
        total_cache_read += c_read
        total_cache_write += c_write
        total_out += out
        total_reasoning += reasoning

    if step_count == 0:
        return ParsedNdjsonMetrics(
            tokens_source="UNAVAILABLE",
            input_uncached=None,
            cache_read=None,
            cache_write=None,
            output=None,
            reasoning=None,
            actual_tokens=None,
            total_tokens_with_cache=None,
            cost_usd=None,
            step_count=0,
            error_reason="no_step_finish_events",
        )

    actual = total_in + total_cache_write + total_out + total_reasoning
    return ParsedNdjsonMetrics(
        tokens_source="PROVIDER_REPORTED",
        input_uncached=total_in,
        cache_read=total_cache_read,
        cache_write=total_cache_write,
        output=total_out,
        reasoning=total_reasoning,
        actual_tokens=actual,
        total_tokens_with_cache=actual + total_cache_read,
        cost_usd=round(total_cost, 8),
        step_count=step_count,
    )


def evaluate_h1_verdict(runs: list[dict[str, Any]]) -> dict[str, Any]:
    """Calcula as medianas pareadas e o veredito oficial da H1."""
    without_runs = [r for r in runs if r.get("arm") == "without_cockpit"]
    with_runs = [r for r in runs if r.get("arm") == "with_cockpit"]
    if not without_runs or not with_runs:
        return {
            "verdict": "INCONCLUSIVO",
            "reason": "Amostra incompleta: faltam execuções em um ou ambos os braços.",
            "pairs_count": min(len(without_runs), len(with_runs)),
        }

    without_rate = sum(1 for r in without_runs if r.get("task_succeeded")) / len(without_runs)
    with_rate = sum(1 for r in with_runs if r.get("task_succeeded")) / len(with_runs)

    without_tokens = [
        r["actual_tokens"] for r in without_runs if isinstance(r.get("actual_tokens"), int)
    ]
    with_tokens = [
        r["actual_tokens"] for r in with_runs if isinstance(r.get("actual_tokens"), int)
    ]
    without_rework = [
        r["rework_rounds"] for r in without_runs if isinstance(r.get("rework_rounds"), int)
    ]
    with_rework = [
        r["rework_rounds"] for r in with_runs if isinstance(r.get("rework_rounds"), int)
    ]

    if not without_tokens or not with_tokens:
        return {
            "verdict": "INCONCLUSIVO",
            "reason": "actual_tokens ausente em um ou ambos os braços.",
        }

    med_tok_without = float(statistics.median(without_tokens))
    med_tok_with = float(statistics.median(with_tokens))
    med_rew_without = float(statistics.median(without_rework)) if without_rework else 0.0
    med_rew_with = float(statistics.median(with_rework)) if with_rework else 0.0

    tok_reduction_pct = (
        ((med_tok_without - med_tok_with) / med_tok_without) * 100.0
        if med_tok_without > 0
        else 0.0
    )
    rew_reduction_pct = (
        ((med_rew_without - med_rew_with) / med_rew_without) * 100.0
        if med_rew_without > 0
        else (0.0 if med_rew_with == 0 else -100.0)
    )

    all_succeeded = all(bool(r.get("task_succeeded")) for r in without_runs + with_runs)
    success_worsened = with_rate < without_rate
    rework_worsened = med_rew_with > med_rew_without
    tokens_worsened = med_tok_with > med_tok_without

    verdict: VerdictType
    if success_worsened:
        verdict = "FALHA_HONESTA"
    elif all_succeeded and (
        (tok_reduction_pct >= 20.0 and not rework_worsened)
        or (rew_reduction_pct >= 30.0 and not tokens_worsened)
    ):
        verdict = "GANHO_REAL_COMPROVADO"
    elif tok_reduction_pct < 10.0 and med_rew_with >= med_rew_without:
        verdict = "FALHA_HONESTA"
    else:
        verdict = "INCONCLUSIVO"

    return {
        "verdict": verdict,
        "without_cockpit_success_rate": without_rate,
        "with_cockpit_success_rate": with_rate,
        "median_actual_tokens_without": med_tok_without,
        "median_actual_tokens_with": med_tok_with,
        "token_reduction_pct": round(tok_reduction_pct, 2),
        "median_rework_without": med_rew_without,
        "median_rework_with": med_rew_with,
        "rework_reduction_pct": round(rew_reduction_pct, 2),
    }


def _extract_google_secret_readonly() -> str:
    """Lê a credencial Google em modo estritamente read-only sem imprimir segredos."""
    env_key = os.environ.get("GOOGLE_GENERATIVE_AI_API_KEY", "").strip()
    if env_key:
        return env_key
    candidates = []
    user_profile = os.environ.get("USERPROFILE", "").strip()
    if user_profile:
        candidates.append(Path(user_profile) / ".local" / "share" / "opencode" / "opencode.db")
    local_app = os.environ.get("LOCALAPPDATA", "").strip()
    if local_app:
        candidates.append(Path(local_app) / "opencode" / "opencode.db")
    for db_path in candidates:
        if not db_path.is_file() or db_path.is_symlink():
            continue
        with contextlib.closing(
            sqlite3.connect(f"{db_path.resolve().as_uri()}?mode=ro", uri=True)
        ) as conn:
            row = conn.execute(
                "SELECT value FROM credential WHERE integration_id='google' AND active=1 "
                "ORDER BY time_updated DESC LIMIT 1"
            ).fetchone()
            if row and isinstance(row[0], str) and row[0].strip():
                val = row[0].strip()
                if val.startswith("{"):
                    parsed = json.loads(val)
                    for field in ("key", "apiKey", "token"):
                        cand = parsed.get(field)
                        if isinstance(cand, str) and cand.strip():
                            return cand.strip()
                return val
    raise RuntimeError("Credencial Google não encontrada em ambiente nem em opencode.db.")


def _prepare_clean_workspace(repo_root: Path, dest_dir: Path) -> None:
    if dest_dir.exists():
        shutil.rmtree(dest_dir)
    dest_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="h1-archive-") as tmp_arch:
        tar_path = Path(tmp_arch) / "base.tar"
        subprocess.run(
            ["git", "archive", "--format=tar", "-o", str(tar_path), BASE_SHA],
            cwd=str(repo_root),
            check=True,
        )
        subprocess.run(["tar", "-xf", str(tar_path), "-C", str(dest_dir)], check=True)


def _compile_cockpit_context(
    *,
    repo_root: Path,
    workspace_dir: Path,
    project_id: str,
) -> tuple[str, float]:
    """Copia ``data/cockpit.db`` para %TEMP% e compila um pacote real em modo descartável."""
    src_db = repo_root / "data" / "cockpit.db"
    if not src_db.is_file():
        raise FileNotFoundError("data/cockpit.db não encontrado para cópia descartável.")
    db_copy = workspace_dir.parent / f"{workspace_dir.name}-cockpit.db"
    shutil.copy2(src_db, db_copy)

    t0 = time.monotonic()
    sys.path.insert(0, str(workspace_dir / "src"))
    from cockpit.domain.enums import RouteType  # noqa: PLC0415
    from cockpit.repositories.database import Database  # noqa: PLC0415
    from cockpit.repositories.store import CockpitRepository  # noqa: PLC0415
    from cockpit.services.compiler import ContextCompilerService  # noqa: PLC0415

    db = Database(db_copy)
    repo = CockpitRepository(db)
    stages = repo.list_stages(project_id)
    if not stages:
        raise RuntimeError(f"Nenhuma stage encontrada para {project_id}.")
    compiler = ContextCompilerService(repo)
    pkg = compiler.compile_package(
        project_id=project_id,
        stage_id=stages[0].id,
        route=RouteType.FOCUS,
        budget_limit=8000,
    )
    elapsed = time.monotonic() - t0
    return pkg.markdown_bundle, round(elapsed, 3)


def _run_opencode_agent(
    *,
    workspace_dir: Path,
    xdg_dir: Path,
    prompt_text: str,
    model: str,
    timeout_seconds: int,
) -> tuple[int, str, float]:
    for sub in ("data/opencode", "config/opencode", "cache", "state", "tmp", "localappdata"):
        (xdg_dir / sub).mkdir(parents=True, exist_ok=True)
    (xdg_dir / "config" / "opencode" / "opencode.json").write_text(
        json.dumps({"mcp": {}}, indent=2),
        encoding="utf-8",
    )
    env = {
        k: os.environ[k]
        for k in ("PATH", "PATHEXT", "SYSTEMROOT", "COMSPEC", "WINDIR")
        if k in os.environ
    }
    env.update(
        {
            "USERPROFILE": str(xdg_dir),
            "HOME": str(xdg_dir),
            "LOCALAPPDATA": str(xdg_dir / "localappdata"),
            "XDG_DATA_HOME": str(xdg_dir / "data"),
            "XDG_CONFIG_HOME": str(xdg_dir / "config"),
            "XDG_CACHE_HOME": str(xdg_dir / "cache"),
            "XDG_STATE_HOME": str(xdg_dir / "state"),
            "TEMP": str(xdg_dir / "tmp"),
            "TMP": str(xdg_dir / "tmp"),
            "GOOGLE_GENERATIVE_AI_API_KEY": _extract_google_secret_readonly(),
        }
    )
    t0 = time.monotonic()
    res = subprocess.run(
        [
            "opencode",
            "run",
            "--standalone",
            "--format",
            "json",
            "--archived",
            "--model",
            model,
            prompt_text,
        ],
        cwd=str(workspace_dir),
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=timeout_seconds,
    )
    return res.returncode, res.stdout, round(time.monotonic() - t0, 3)


def _verify_workspace(
    *,
    repo_root: Path,
    workspace_dir: Path,
    task_id: str,
) -> tuple[bool, str]:
    spec = TASK_SPECS[task_id]
    oracle = repo_root / "benchmarks" / "h1" / "tasks" / task_id / "test_oracle.py"
    env = dict(os.environ)
    env["PYTHONPATH"] = str(workspace_dir / "src")

    pytest_cmd = [
        sys.executable,
        "-m",
        "pytest",
        "-q",
        str(oracle),
        *spec["subsystem_tests"],
    ]
    p_res = subprocess.run(
        pytest_cmd,
        cwd=str(workspace_dir),
        env=env,
        capture_output=True,
        text=True,
    )
    ruff_cmd = [sys.executable, "-m", "ruff", "check", *spec["targets"]]
    r_res = subprocess.run(
        ruff_cmd,
        cwd=str(workspace_dir),
        env=env,
        capture_output=True,
        text=True,
    )
    ok = p_res.returncode == 0 and r_res.returncode == 0
    feedback = sanitize_text(
        f"pytest_rc={p_res.returncode}\n{p_res.stdout[-1500:]}\n{p_res.stderr[-500:]}\n"
        f"ruff_rc={r_res.returncode}\n{r_res.stdout[-800:]}"
    )
    return ok, feedback


def execute_single_run(
    *,
    repo_root: Path,
    task_id: str,
    arm: Literal["without_cockpit", "with_cockpit"],
    model: str = FROZEN_MODEL,
    timeout_seconds: int = DEFAULT_TIMEOUT_SECONDS,
    human_sec: float = 0.0,
) -> dict[str, Any]:
    """Executa uma corrida isolada em %TEMP% com até MAX_REWORK_ROUNDS rodadas."""
    runs_root = Path(tempfile.gettempdir()) / "h1-runs"
    runs_root.mkdir(parents=True, exist_ok=True)
    suffix = "com" if arm == "with_cockpit" else "sem"
    ws = runs_root / f"{task_id}-{suffix}"
    xdg = runs_root / f"{task_id}-{suffix}-xdg"

    _prepare_clean_workspace(repo_root, ws)
    if xdg.exists():
        shutil.rmtree(xdg)
    xdg.mkdir(parents=True, exist_ok=True)

    compile_sec = 0.0
    context_prefix = ""
    if arm == "with_cockpit":
        context_prefix, compile_sec = _compile_cockpit_context(
            repo_root=repo_root,
            workspace_dir=ws,
            project_id=DEFAULT_PROJECT_ID,
        )

    base_prompt = (repo_root / "benchmarks" / "h1" / "tasks" / task_id / "prompt.md").read_text(
        encoding="utf-8"
    )
    full_prompt = (
        f"{context_prefix}\n\n---\n\n{base_prompt}" if context_prefix else base_prompt
    )

    total_in = total_cr = total_cw = total_out = total_reas = total_steps = 0
    total_cost = 0.0
    total_agent_sec = 0.0
    tokens_source: Literal["PROVIDER_REPORTED", "UNAVAILABLE"] = "PROVIDER_REPORTED"
    succeeded = False
    rework_rounds = 0
    last_feedback = ""

    for round_idx in range(MAX_REWORK_ROUNDS + 1):
        prompt_to_send = (
            full_prompt
            if round_idx == 0
            else f"{full_prompt}\n\n## Falhas anteriores (corrija):\n{last_feedback}"
        )
        _, stdout, elapsed = _run_opencode_agent(
            workspace_dir=ws,
            xdg_dir=xdg,
            prompt_text=prompt_to_send,
            model=model,
            timeout_seconds=timeout_seconds,
        )
        total_agent_sec += elapsed
        parsed = parse_multistep_ndjson(stdout)
        if parsed.tokens_source != "PROVIDER_REPORTED" or parsed.actual_tokens is None:
            tokens_source = "UNAVAILABLE"
        else:
            total_in += parsed.input_uncached or 0
            total_cr += parsed.cache_read or 0
            total_cw += parsed.cache_write or 0
            total_out += parsed.output or 0
            total_reas += parsed.reasoning or 0
            total_steps += parsed.step_count
            total_cost += parsed.cost_usd or 0.0

        ok, feedback = _verify_workspace(
            repo_root=repo_root,
            workspace_dir=ws,
            task_id=task_id,
        )
        if ok:
            succeeded = True
            rework_rounds = round_idx
            break
        rework_rounds = round_idx + 1
        last_feedback = feedback

    actual_tokens = (
        total_in + total_cw + total_out + total_reas
        if tokens_source == "PROVIDER_REPORTED"
        else None
    )
    return {
        "task_id": task_id,
        "arm": arm,
        "model": model,
        "base_sha": BASE_SHA,
        "task_succeeded": succeeded,
        "rework_rounds": min(rework_rounds, MAX_REWORK_ROUNDS),
        "tokens_source": tokens_source,
        "input_uncached": total_in if tokens_source == "PROVIDER_REPORTED" else None,
        "cache_read": total_cr if tokens_source == "PROVIDER_REPORTED" else None,
        "cache_write": total_cw if tokens_source == "PROVIDER_REPORTED" else None,
        "output": total_out if tokens_source == "PROVIDER_REPORTED" else None,
        "reasoning": total_reas if tokens_source == "PROVIDER_REPORTED" else None,
        "actual_tokens": actual_tokens,
        "total_tokens_with_cache": (
            (actual_tokens + total_cr) if actual_tokens is not None else None
        ),
        "cost_usd": round(total_cost, 8) if tokens_source == "PROVIDER_REPORTED" else None,
        "step_count": total_steps,
        "human_sec": round(human_sec, 3),
        "compile_sec": compile_sec,
        "agent_sec": round(total_agent_sec, 3),
        "missing_context": [],
        "unnecessary_context": [],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Runner isolado e relatório do Experimento H1.")
    parser.add_argument("--runs-file", default="benchmarks/h1/runs.json")
    parser.add_argument("--report", action="store_true")
    parser.add_argument("--task", choices=sorted(TASK_SPECS.keys()))
    parser.add_argument("--arm", choices=["without_cockpit", "with_cockpit"])
    args = parser.parse_args(argv)

    repo_root = Path(__file__).resolve().parents[2]
    runs_path = (repo_root / args.runs_file).resolve()
    payload = json.loads(runs_path.read_text(encoding="utf-8"))

    if args.report:
        report = evaluate_h1_verdict(payload.get("runs", []))
        print(json.dumps(report, indent=2, ensure_ascii=False))
        return 0

    if args.task and args.arm:
        record = execute_single_run(
            repo_root=repo_root,
            task_id=args.task,
            arm=args.arm,
        )
        payload.setdefault("runs", []).append(record)
        runs_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        print(json.dumps(asdict(parse_multistep_ndjson("")) if False else record, indent=2))
        return 0

    parser.print_help()
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
