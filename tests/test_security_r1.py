"""Testes unitários, de regressão, idempotência e resistência a ReDoS para R1 (domain/security.py)."""

from __future__ import annotations

import json
import subprocess
import time
from pathlib import Path

import pytest

from cockpit.domain.enums import FailureClass, RecommendedContextAction
from cockpit.domain.models import FailureDeltaRecord, RecoverablePointer
from cockpit.domain.security import (
    build_contextual_secrets,
    canonical_json,
    detect_secrets,
    redact_secrets,
)
from cockpit.retrieval.ast_retriever import RetrievalScope, TaskSignals, retrieve_python_ast_context
from cockpit.retrieval.pointer_resolver import PointerResolutionStatus, resolve_external_pointer
from cockpit.services.failure_delta import to_external_candidate


def _dyn_ghp(ch: str) -> str:
    return "ghp_" + (ch * 36)


def _dyn_sk(ch: str) -> str:
    return "sk-" + (ch * 24)


def _dyn_gsk(ch: str) -> str:
    return "gsk_" + (ch * 24)


def _dyn_aiza(ch: str) -> str:
    return "AIza" + (ch * 35)


def _dyn_akia(ch: str) -> str:
    return "AKIA" + (ch * 16)


# ---------------------------------------------------------------------------
# 1) JSON válido após redação + JSON escapado
# ---------------------------------------------------------------------------


def test_r1_json_preserves_valid_json_and_is_idempotent() -> None:
    pwd = "Sup3rSecretValue123"
    payload_str = json.dumps({"password": pwd})
    redacted = redact_secrets(payload_str)
    assert pwd not in redacted
    assert json.loads(redacted) == {"password": "[REDACTED:generic_secret_assignment]"}
    assert detect_secrets(payload_str)
    assert detect_secrets(redacted) == []

    for key in ("api_key", "client_secret", "access_token", "refresh_token"):
        val = "Val!@#Secr3tKey987"
        raw = json.dumps({key: val})
        red = redact_secrets(raw)
        assert val not in red
        assert json.loads(red) == {key: "[REDACTED:generic_secret_assignment]"}
        assert detect_secrets(raw)
        assert detect_secrets(red) == []

    # Placeholders não permitidos sob chaves sensíveis (devem ser detectados e redigidos)
    for sensitive_payload, sensitive_needle in (
        ({"api_key": "OPENAI_API_KEY"}, "OPENAI_API_KEY"),
        ({"password": "ABCD_EFGH_IJKLMNOP"}, "ABCD_EFGH_IJKLMNOP"),
        ({"password": "<Sup3r!Secret@123>"}, "<Sup3r!Secret@123>"),
    ):
        assert detect_secrets(sensitive_payload)
        raw_sensitive = json.dumps(sensitive_payload)
        assert detect_secrets(raw_sensitive)
        red_sensitive = redact_secrets(raw_sensitive)
        assert sensitive_needle not in red_sensitive
        key_name = next(iter(sensitive_payload))
        assert json.loads(red_sensitive) == {key_name: "[REDACTED:generic_secret_assignment]"}
        assert detect_secrets(red_sensitive) == []

    # JSON escapado dentro de canonical_json
    inner = json.dumps({"password": pwd})
    outer = canonical_json({"attempt_error": inner})
    red_outer = redact_secrets(outer)
    assert pwd not in red_outer
    parsed_outer = json.loads(red_outer)
    assert json.loads(parsed_outer["attempt_error"]) == {
        "password": "[REDACTED:generic_secret_assignment]"
    }
    assert detect_secrets(red_outer) == []


# ---------------------------------------------------------------------------
# 2) Preservação de prefixo operacional (ANSI, \n/\r/\t, \\n, TOKEN_)
# ---------------------------------------------------------------------------


def test_r1_preserves_operational_prefixes_and_handles_all_token_types() -> None:
    ghp_w = _dyn_ghp("W")
    ghp_q = _dyn_ghp("Q")
    ghp_e = _dyn_ghp("E")

    assert redact_secrets(r"\n" + ghp_w) == r"\n[REDACTED:github_pat]"
    assert redact_secrets("\x1b[31m" + ghp_q) == "\x1b[31m[REDACTED:github_pat]"
    assert redact_secrets("TOKEN_" + ghp_e) == "TOKEN_[REDACTED:github_pat]"
    assert redact_secrets(r"erro step 1\n" + ghp_w) == r"erro step 1\n[REDACTED:github_pat]"

    samples = [
        ("\r" + ghp_w, ghp_w, "\r"),
        (r"\r" + ghp_w, ghp_w, r"\r"),
        (r"\t" + ghp_w, ghp_w, r"\t"),
        (r"\\n" + ghp_w, ghp_w, r"\\n"),
        (r"\u001b[31m" + _dyn_sk("A"), _dyn_sk("A"), r"\u001b[31m"),
        (r"\x1b[33m" + _dyn_gsk("B"), _dyn_gsk("B"), r"\x1b[33m"),
        ("\x1b[32m" + _dyn_aiza("C"), _dyn_aiza("C"), "\x1b[32m"),
        ("VAR_" + _dyn_akia("D"), _dyn_akia("D"), "VAR_"),
        ("MY_KEY_" + _dyn_sk("F"), _dyn_sk("F"), "MY_KEY_"),
        ("ENV_" + _dyn_gsk("G"), _dyn_gsk("G"), "ENV_"),
        (r"\nBearer " + ("Z" * 24), "Z" * 24, r"\n"),
        ("\x1b[31mpassword=SuperSecretPass123", "SuperSecretPass123", "\x1b[31m"),
        (r"\nhttps://usr1:Passw0rd123@example.com/repo", "Passw0rd123", r"\n"),
    ]
    for sample, needle, prefix in samples:
        assert detect_secrets(sample), f"Esperava detecção para {sample!r}"
        redacted = redact_secrets(sample)
        assert needle not in redacted
        assert redacted.startswith(prefix)
        assert detect_secrets(redacted) == []


# ---------------------------------------------------------------------------
# 3) Sufixos após _ e -
# ---------------------------------------------------------------------------


def test_r1_suffixes_after_underscore_and_hyphen() -> None:
    ghp_s = _dyn_ghp("S")
    akia_s = _dyn_akia("K")
    sk_s = _dyn_sk("X") + "-SUFFIX"

    for sample, needle in (
        (ghp_s + "_SUFFIX", ghp_s),
        (akia_s + "_SUFFIX", akia_s),
        (sk_s, sk_s),
    ):
        assert detect_secrets(sample)
        redacted = redact_secrets(sample)
        assert needle not in redacted
        assert detect_secrets(redacted) == []


# ---------------------------------------------------------------------------
# 4) ANSI split e múltiplos CSI
# ---------------------------------------------------------------------------


def test_r1_ansi_split_and_multiple_csi() -> None:
    ghp_q = _dyn_ghp("Q")
    split_tok = "ghp_" + "\x1b[31m" + ("Q" * 36)
    findings = detect_secrets(split_tok)
    assert any(f.rule_name == "github_pat" for f in findings)

    # 2) Preservação operacional + ANSI externos ao token
    msg_split = f"erro \x1b[32mok\x1b[0m: {split_tok}\x1b[0m fim"
    redacted_msg = redact_secrets(msg_split)
    assert redacted_msg == "erro \x1b[32mok\x1b[0m: [REDACTED:github_pat]\x1b[0m fim"
    assert "ghp_" not in redacted_msg
    assert "Q" * 36 not in redacted_msg
    assert detect_secrets(redacted_msg) == []

    # 3) JSON com ANSI split na senha mantém JSON válido
    json_split = '{"password": "Sup3r\x1b[31mSecretValue123"}'
    redacted_json = redact_secrets(json_split)
    assert json.loads(redacted_json) == {"password": "[REDACTED:generic_secret_assignment]"}
    assert detect_secrets(redacted_json) == []

    # 4) Segredo contextual partido por ANSI CSI
    ctx_secret = build_contextual_secrets("custom-ctx-secret-9876")
    ctx_split = "log: custom-ctx-\x1b[31msecret-9876 ok"
    redacted_ctx = redact_secrets(ctx_split, extra_secrets=ctx_secret)
    assert redacted_ctx == "log: [REDACTED:contextual_secret] ok"
    assert "custom-ctx" not in redacted_ctx

    # 5) FailureDeltaRecord com ANSI split agora sanitiza sem expor o token
    rec = FailureDeltaRecord(
        attempt_id="prp_ansi_split",
        mission_id="msn_ansi",
        envelope_id="env_ansi",
        failure_class=FailureClass.AGENT_TECHNICAL,
        failure_code=split_tok,
        recommended_action=RecommendedContextAction.PRESERVE_AND_INVESTIGATE,
        provenance="attempt:prp_ansi_split",
        created_at="2026-12-26T16:00:00Z",
    )
    cand = to_external_candidate(rec)
    assert ghp_q not in cand.content
    assert "Q" * 36 not in cand.content
    assert "[REDACTED:github_pat]" in cand.content

    # 6) Texto seguro com ANSI permanece 100% inalterado
    safe_ansi = "\x1b[31merro comum sem segredo\x1b[0m"
    assert redact_secrets(safe_ansi) == safe_ansi
    assert detect_secrets(safe_ansi) == []

    multi_csi = "\x1b[1m\x1b[31m" + _dyn_ghp("M")
    assert detect_secrets(multi_csi)
    redacted_multi = redact_secrets(multi_csi)
    assert _dyn_ghp("M") not in redacted_multi
    assert redacted_multi == "\x1b[1m\x1b[31m[REDACTED:github_pat]"
    assert detect_secrets(redacted_multi) == []


# ---------------------------------------------------------------------------
# 5) Dict aninhado (M4) e sem duplicação
# ---------------------------------------------------------------------------


def test_r1_nested_dict_detection_without_duplication() -> None:
    findings = detect_secrets({"Config": {"Password": "Sup3rSecretValue123"}})
    assert len(findings) == 1
    assert findings[0].rule_name == "generic_secret_assignment"
    assert findings[0].field_path == "root.Config.Password"

    sk_findings = detect_secrets({"password": _dyn_sk("R")})
    assert len(sk_findings) == 1
    assert sk_findings[0].rule_name == "openai_api_key"
    assert sk_findings[0].field_path == "root.password"


# ---------------------------------------------------------------------------
# 6) Negativos (zero falso positivo) e resistência a ReDoS
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "safe_value",
    [
        "task-12345678901234567890",
        "disk-01234567890123456789",
        "POST /v1/auth/password-reset",
        "sha256:87f6125ade1046d6bfb53f1c64982ddefaca6958af59b8dbc3b2c4f09828fc54",
        {"env_var_name": "OPENAI_API_KEY"},
        {"password": "short"},
        {"password": "please use vault manager"},
        "gsk_short",
        {"password": "[REDACTED:generic_secret_assignment]"},
        '{"password": "[REDACTED:generic_secret_assignment]"}',
        {"password": "default_passwd"},
        '{"password": "default_passwd"}',
        {"api_key": "${OPENAI_API_KEY}"},
        {"secret_key": "<YOUR_SECRET_KEY>"},
    ],
)
def test_r1_no_false_positives(safe_value: object) -> None:
    assert detect_secrets(safe_value) == []
    if isinstance(safe_value, str):
        assert redact_secrets(safe_value) == safe_value


@pytest.mark.parametrize(
    "adversarial",
    [
        "a" * 55000,
        "\x1b[" + ("0" * 55000),
        "password" + (" " * 55000),
        '{"password": "' + ("a" * 55000),
        "\x1b[31m" + ("a" * 55000) + "\x1b[0m",
    ],
)
def test_r1_redos_resistance(adversarial: str) -> None:
    start = time.monotonic()
    assert detect_secrets(adversarial) == []
    assert redact_secrets(adversarial) == adversarial
    elapsed = time.monotonic() - start
    assert elapsed < 1.0


# ---------------------------------------------------------------------------
# 7) Regressão em chamadores reais (failure_delta, ast_retriever, pointer_resolver)
# ---------------------------------------------------------------------------


def _init_git_repo(repo: Path) -> str:
    subprocess.run(["git", "-C", str(repo), "init"], check=True, capture_output=True)
    subprocess.run(
        ["git", "-C", str(repo), "config", "core.autocrlf", "false"], check=True, capture_output=True
    )
    subprocess.run(
        ["git", "-C", str(repo), "config", "user.email", "test@example.com"],
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "-C", str(repo), "config", "user.name", "Test User"], check=True, capture_output=True
    )
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True, capture_output=True)
    subprocess.run(
        ["git", "-C", str(repo), "commit", "-m", "init"], check=True, capture_output=True
    )
    res = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "HEAD"],
        check=True,
        capture_output=True,
        text=True,
    )
    return res.stdout.strip()


def test_r1_real_callers_block_new_secret_formats(tmp_path: Path) -> None:
    # failure_delta
    secret_json = json.dumps({"password": "Sup3rSecretValue123"})
    rec = FailureDeltaRecord(
        attempt_id="prp_r1_caller",
        mission_id="msn_r1_caller",
        envelope_id="env_r1_caller",
        failure_class=FailureClass.AGENT_TECHNICAL,
        failure_code=secret_json,
        recommended_action=RecommendedContextAction.PRESERVE_AND_INVESTIGATE,
        provenance="attempt:prp_r1_caller",
        created_at="2026-12-26T16:00:00Z",
    )
    cand = to_external_candidate(rec)
    assert "Sup3rSecretValue123" not in cand.content

    # ast_retriever e pointer_resolver
    repo = tmp_path / "repo"
    (repo / "src").mkdir(parents=True)
    secret_file = repo / "src" / "cfg.py"
    secret_file.write_text(
        f'def load_cfg():\n    return "TOKEN_{_dyn_ghp("Z")}"\n',
        encoding="utf-8",
    )
    commit_sha = _init_git_repo(repo)
    scope = RetrievalScope(allowed_read_paths=("src",))

    ast_res = retrieve_python_ast_context(
        repo_root=repo,
        signals=TaskSignals(explicit_paths=("src/cfg.py",)),
        scope=scope,
    )
    assert ast_res.candidates == ()
    assert any(s.reason_code == "SKIPPED_SECRET_DETECTED" for s in ast_res.skipped)

    ptr = RecoverablePointer(
        entity_type="external_evidence",
        entity_id="ast:cfg",
        locator="src/cfg.py:1-2#load_cfg",
        reason_code="excluded_budget",
        estimated_tokens=10,
        retrieval_ref="external://src/cfg.py:1-2#load_cfg",
        expected_commit_sha=commit_sha,
    )
    ptr_res = resolve_external_pointer(source_root=repo, pointer=ptr, scope=scope)
    assert ptr_res.status == PointerResolutionStatus.SECRET_BLOCKED
    assert ptr_res.content is None
