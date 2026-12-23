from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from runner import evaluate_h1_verdict, parse_multistep_ndjson  # noqa: E402


def test_parse_multistep_ndjson_sums_steps_correctly() -> None:
    ndjson = "\n".join(
        [
            json.dumps({"type": "step_start", "part": {}}),
            json.dumps(
                {
                    "type": "step_finish",
                    "part": {
                        "cost": 0.005,
                        "tokens": {
                            "input": 100,
                            "output": 20,
                            "reasoning": 10,
                            "cache": {"read": 400, "write": 30},
                        },
                    },
                }
            ),
            json.dumps(
                {
                    "type": "step_finish",
                    "part": {
                        "cost": 0.0025,
                        "tokens": {
                            "input": 50,
                            "output": 10,
                            "reasoning": 5,
                            "cache": {"read": 200, "write": 0},
                        },
                    },
                }
            ),
        ]
    )
    res = parse_multistep_ndjson(ndjson)
    assert res.tokens_source == "PROVIDER_REPORTED"
    assert res.step_count == 2
    assert res.input_uncached == 150
    assert res.cache_read == 600
    assert res.cache_write == 30
    assert res.output == 30
    assert res.reasoning == 15
    assert res.actual_tokens == 150 + 30 + 30 + 15
    assert res.total_tokens_with_cache == res.actual_tokens + 600
    assert res.cost_usd == 0.0075


def test_parse_multistep_ndjson_fail_closed_on_missing_steps_or_tokens() -> None:
    empty = parse_multistep_ndjson('{"type":"text","part":{"text":"hi"}}\n')
    assert empty.tokens_source == "UNAVAILABLE"
    assert empty.actual_tokens is None
    assert empty.step_count == 0

    missing_tok = parse_multistep_ndjson(
        json.dumps({"type": "step_finish", "part": {"cost": 0.01}})
    )
    assert missing_tok.tokens_source == "UNAVAILABLE"
    assert missing_tok.actual_tokens is None


def _make_pair(task_id: str, tok_sem: int, tok_com: int, rew_sem: int = 0, rew_com: int = 0, ok_com: bool = True) -> list[dict]:
    return [
        {
            "task_id": task_id,
            "arm": "without_cockpit",
            "task_succeeded": True,
            "actual_tokens": tok_sem,
            "rework_rounds": rew_sem,
        },
        {
            "task_id": task_id,
            "arm": "with_cockpit",
            "task_succeeded": ok_com,
            "actual_tokens": tok_com,
            "rework_rounds": rew_com,
        },
    ]


def test_verdict_ganho_real_comprovado() -> None:
    runs = []
    for i in range(1, 6):
        runs.extend(_make_pair(f"T{i}", tok_sem=1000, tok_com=750, rew_sem=1, rew_com=1))
    report = evaluate_h1_verdict(runs)
    assert report["verdict"] == "GANHO_REAL_COMPROVADO"
    assert report["token_reduction_pct"] == 25.0


def test_verdict_falha_honesta() -> None:
    runs = []
    for i in range(1, 6):
        runs.extend(_make_pair(f"T{i}", tok_sem=1000, tok_com=950, rew_sem=1, rew_com=1))
    report = evaluate_h1_verdict(runs)
    assert report["verdict"] == "FALHA_HONESTA"


def test_verdict_inconclusivo() -> None:
    runs = []
    for i in range(1, 6):
        runs.extend(_make_pair(f"T{i}", tok_sem=1000, tok_com=850, rew_sem=1, rew_com=1))
    report = evaluate_h1_verdict(runs)
    assert report["verdict"] == "INCONCLUSIVO"
