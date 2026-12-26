"""Testes de contrato dos modelos e enums aditivos do Context Engine v2 (AUD-004 / Fatia 4.2a)."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from cockpit.domain.enums import (
    ExternalCandidateType,
    MemoryValidityStatus,
    ValidityState,
)
from cockpit.domain.models import ExternalContextCandidate, RecoverablePointer
from cockpit.domain.security import compute_content_hash


def _make_candidate(**overrides) -> ExternalContextCandidate:
    content = overrides.get("content", "class ContextCompiler: ...")
    base = {
        "candidate_id": "cand-001",
        "entity_type": ExternalCandidateType.CODE_SYMBOL,
        "locator": "src/cockpit/services/compiler.py:62-108",
        "origin": "ast_python_readonly",
        "content": content,
        "estimated_tokens": 42,
        "content_hash": compute_content_hash(content),
        "commit_sha": "6415c98ab3d5c6aec7b4d171f0de188bb184e5c7",
        "file_hash": "sha256:def456",
        "validity_state": ValidityState.CURRENT,
        "relevance_signals": ["scope_match", "ast_symbol"],
    }
    base.update(overrides)
    return ExternalContextCandidate(**base)


def _make_pointer(**overrides) -> RecoverablePointer:
    base = {
        "entity_type": "code_excerpt",
        "entity_id": "cand-001",
        "locator": "src/cockpit/services/compiler.py:62-108",
        "reason_code": "BUDGET_EXCEEDED",
        "estimated_tokens": 120,
        "retrieval_ref": "mcp://context/cand-001",
        "validity_state": ValidityState.CURRENT,
    }
    base.update(overrides)
    return RecoverablePointer(**base)


def test_enums_validity_state_and_external_candidate_type_coexist_with_memory_validity() -> None:
    assert [s.value for s in ValidityState] == ["CURRENT", "STALE", "UNKNOWN"]
    assert [t.value for t in ExternalCandidateType] == [
        "CODE_SYMBOL",
        "CODE_EXCERPT",
        "FAILURE_DELTA",
    ]
    assert [m.value for m in MemoryValidityStatus] == [
        "candidate",
        "active",
        "stale",
        "superseded",
        "retired",
    ]


def test_external_context_candidate_valid_immutability_and_extra_forbid() -> None:
    cand = _make_candidate()
    assert cand.untrusted is True
    assert cand.validity_state == ValidityState.CURRENT
    assert cand.relevance_signals == ("scope_match", "ast_symbol")

    with pytest.raises(ValidationError):
        cand.estimated_tokens = 99  # type: ignore[misc]

    with pytest.raises(ValidationError):
        _make_candidate(unexpected_extra_field="boom")


def test_external_context_candidate_deep_immutability_isolates_input_list() -> None:
    signals = ["scope_match", "ast_symbol"]
    cand = _make_candidate(relevance_signals=signals)
    signals.append("mutated_after_construction")

    assert cand.relevance_signals == ("scope_match", "ast_symbol")
    assert cand.fingerprint_payload()["relevance_signals"] == ["scope_match", "ast_symbol"]


@pytest.mark.parametrize("bad_untrusted", [False, None, 1, "true"])
def test_external_context_candidate_rejects_non_true_untrusted(bad_untrusted) -> None:
    with pytest.raises(ValidationError):
        _make_candidate(untrusted=bad_untrusted)


@pytest.mark.parametrize("bad_tokens", [True, False, -1, "10", 1.5, None])
def test_external_context_candidate_rejects_invalid_estimated_tokens(bad_tokens) -> None:
    with pytest.raises(ValidationError):
        _make_candidate(estimated_tokens=bad_tokens)


@pytest.mark.parametrize(
    "field_name,bad_value",
    [
        ("candidate_id", ""),
        ("candidate_id", "   "),
        ("locator", ""),
        ("locator", "\t\n"),
        ("origin", ""),
        ("origin", "   "),
        ("content", ""),
        ("content", "   "),
        ("content_hash", ""),
        ("content_hash", "   "),
        ("commit_sha", ""),
        ("commit_sha", "   "),
        ("file_hash", ""),
        ("file_hash", "   "),
        ("relevance_signals", ["ok", ""]),
        ("relevance_signals", ["   "]),
        ("relevance_signals", "not_a_sequence"),
    ],
)
def test_external_context_candidate_rejects_empty_or_invalid_strings(
    field_name: str, bad_value
) -> None:
    with pytest.raises(ValidationError):
        _make_candidate(**{field_name: bad_value})


def test_external_context_candidate_rejects_mismatched_content_hash() -> None:
    with pytest.raises(ValidationError):
        _make_candidate(content_hash="sha256:0000000000000000000000000000000000000000000000000000000000000000")


def test_external_context_candidate_rejects_unknown_enum_values() -> None:
    with pytest.raises(ValidationError):
        _make_candidate(validity_state="INVALID_STATE")
    with pytest.raises(ValidationError):
        _make_candidate(entity_type="INVALID_TYPE")


def test_external_context_candidate_fingerprint_payload_is_deterministic_and_sensitive() -> None:
    c1 = _make_candidate()
    c2 = _make_candidate()
    assert c1.fingerprint_payload() == c2.fingerprint_payload()

    for field_name, alt_val in [
        ("candidate_id", "cand-002"),
        ("entity_type", ExternalCandidateType.CODE_EXCERPT),
        ("locator", "src/other.py:1-10"),
        ("origin", "other_origin"),
        ("content", "class OtherClass: ..."),
        ("file_hash", "sha256:888"),
        ("commit_sha", "0000000"),
        ("validity_state", ValidityState.STALE),
        ("estimated_tokens", 43),
        ("relevance_signals", ("ast_symbol",)),
    ]:
        c_alt = _make_candidate(**{field_name: alt_val})
        assert c_alt.fingerprint_payload() != c1.fingerprint_payload()


def test_recoverable_pointer_valid_immutability_and_extra_forbid() -> None:
    ptr = _make_pointer()
    assert ptr.validity_state == ValidityState.CURRENT
    assert ptr.to_dict() == {
        "entity_type": "code_excerpt",
        "entity_id": "cand-001",
        "locator": "src/cockpit/services/compiler.py:62-108",
        "reason_code": "BUDGET_EXCEEDED",
        "estimated_tokens": 120,
        "retrieval_ref": "mcp://context/cand-001",
        "validity_state": "CURRENT",
    }

    with pytest.raises(ValidationError):
        ptr.estimated_tokens = 1  # type: ignore[misc]

    with pytest.raises(ValidationError):
        _make_pointer(extra_field="nope")


@pytest.mark.parametrize("bad_tokens", [True, False, -5, "120", 12.5, None])
def test_recoverable_pointer_rejects_invalid_estimated_tokens(bad_tokens) -> None:
    with pytest.raises(ValidationError):
        _make_pointer(estimated_tokens=bad_tokens)


@pytest.mark.parametrize(
    "field_name,bad_value",
    [
        ("entity_type", ""),
        ("entity_type", "  "),
        ("entity_id", ""),
        ("locator", "   "),
        ("reason_code", ""),
        ("retrieval_ref", "  "),
    ],
)
def test_recoverable_pointer_rejects_empty_required_fields(field_name: str, bad_value: str) -> None:
    with pytest.raises(ValidationError):
        _make_pointer(**{field_name: bad_value})


def test_recoverable_pointer_rejects_unknown_validity_state() -> None:
    with pytest.raises(ValidationError):
        _make_pointer(validity_state="UNKNOWN_INVALID")
