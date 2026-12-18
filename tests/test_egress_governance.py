"""Testes unitários da Etapa 6.3 — Governança pré-egresso, Selo Real e auditoria (Commit 1)."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from cockpit.repositories.database import DEFAULT_MIGRATIONS_DIR, Database
from cockpit.services.egress_governance import (
    EgressAuthorization,
    EgressMode,
    EgressPackage,
    EgressPolicy,
    EgressTarget,
    PathClassification,
    classify_path,
    compute_egress_package_hash,
    evaluate_egress_policy,
    normalize_endpoint,
    record_egress_authorization,
    verify_sealed_egress,
)


def _sample_policy(*, mode: EgressMode = EgressMode.CLOUD_ALLOWLISTED) -> EgressPolicy:
    return EgressPolicy(
        mode=mode,
        allowed_providers=("anthropic",),
        allowed_models=("claude-sonnet-4-5",),
        allowed_endpoints=("https://api.anthropic.com/v1/messages",),
        restricted_paths=("docs/internal", "notes/private.md"),
        forbidden_paths=(".env", "secrets/"),
        max_egress_bytes=4096,
    )


def _sample_target(**overrides: str) -> EgressTarget:
    base = {
        "provider": "anthropic",
        "model": "claude-sonnet-4-5",
        "endpoint": "HTTPS://API.ANTHROPIC.COM:443/v1/messages/",
        "purpose": "code_proposal",
        "operation": "propose",
        "envelope_id": "env_001",
        "authenticated_principal": "local_operator",
        "authorization_ref": "auth_egress_001",
    }
    base.update(overrides)
    return EgressTarget(**base)


def _sample_package(**overrides: object) -> EgressPackage:
    base: dict[str, object] = {
        "compiled_context": "# Contexto compilado seguro",
        "objective": "Corrigir validação de entrada",
        "opencode_config_json": {"default_agent": "cockpit_proposal_only", "permission": {"*": "deny"}},
        "excluded_paths": (".env", "docs/internal/secret.md"),
    }
    base.update(overrides)
    return EgressPackage(**base)


def test_migration_18_to_19_preserves_existing_data_and_creates_egress_tables(tmp_path: Path) -> None:
    db_path = tmp_path / "upgrade18.db"
    conn = sqlite3.connect(db_path)
    conn.executescript(
        """
        CREATE TABLE projects (id TEXT PRIMARY KEY, name TEXT NOT NULL);
        INSERT INTO projects (id, name) VALUES ('prj_1', 'Cockpit');
        PRAGMA user_version = 18;
        """
    )
    conn.close()

    db = Database(db_path, migrations_dir=DEFAULT_MIGRATIONS_DIR)
    with db.connect() as c:
        version = c.execute("PRAGMA user_version;").fetchone()[0]
        row = c.execute("SELECT name FROM projects WHERE id = 'prj_1';").fetchone()
        tables = {
            r[0]
            for r in c.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table';"
            ).fetchall()
        }

    assert version == 19
    assert row["name"] == "Cockpit"
    assert {"egress_authorizations", "egress_decisions"} <= tables


def test_path_classification_separates_forbidden_restricted_and_allowed() -> None:
    assert (
        classify_path(
            ".env",
            forbidden_paths=(".env", "secrets/"),
            restricted_paths=(".env", "docs/internal"),
        )
        == PathClassification.FORBIDDEN
    )
    assert (
        classify_path(
            "docs/internal/arch.md",
            forbidden_paths=(".env",),
            restricted_paths=("docs/internal",),
        )
        == PathClassification.LOCAL_ONLY_RESTRICTED
    )
    assert (
        classify_path(
            "src/cockpit/api/app.py",
            forbidden_paths=(".env",),
            restricted_paths=("docs/internal",),
        )
        == PathClassification.ALLOWED
    )
    assert classify_path("../outside.txt") == PathClassification.FORBIDDEN


def test_local_only_blocks_external_egress_without_fallback(tmp_path: Path) -> None:
    db = Database(tmp_path / "cockpit.db")
    decision = evaluate_egress_policy(
        _sample_policy(mode=EgressMode.LOCAL_ONLY),
        _sample_target(),
        _sample_package(),
        db=db,
    )
    assert decision.allowed is False
    assert decision.reason_code == "local_only_blocks_external_egress"
    assert decision.mode == EgressMode.LOCAL_ONLY


@pytest.mark.parametrize(
    ("overrides", "expected_reason"),
    [
        ({"provider": ""}, "invalid_egress_target"),
        ({"endpoint": ""}, "invalid_egress_target"),
        ({"authorization_ref": "   "}, "invalid_egress_target"),
        ({"provider": "openai"}, "provider_not_allowlisted"),
        ({"model": "claude-opus-4-1"}, "model_not_allowlisted"),
        ({"endpoint": "https://evil.example.com/v1/messages"}, "endpoint_not_allowlisted"),
    ],
)
def test_blocks_missing_or_non_allowlisted_provider_model_endpoint(
    overrides: dict[str, str],
    expected_reason: str,
) -> None:
    decision = evaluate_egress_policy(
        _sample_policy(),
        _sample_target(**overrides),
        _sample_package(),
    )
    assert decision.allowed is False
    assert decision.reason_code == expected_reason


def test_blocks_secrets_without_leaking_secret_to_db(tmp_path: Path) -> None:
    db = Database(tmp_path / "cockpit.db")
    fake_secret = "sk-" + ("A1b2C3d4E5" * 3)
    pkg = _sample_package(compiled_context=f"token={fake_secret}")

    decision = evaluate_egress_policy(
        _sample_policy(),
        _sample_target(),
        pkg,
        db=db,
    )

    assert decision.allowed is False
    assert decision.reason_code == "secret_detected"
    assert decision.secret_findings_count >= 1
    assert fake_secret not in decision.model_dump_json()

    with db.connect() as c:
        rows = c.execute("SELECT * FROM egress_decisions;").fetchall()
        assert len(rows) == 1
        serialized_row = "|".join(str(v) for v in dict(rows[0]).values())
        assert fake_secret not in serialized_row


def test_inspector_failure_fails_closed() -> None:
    def broken_scanner(_val: object, _field: str) -> list[object]:
        raise RuntimeError("scanner crashed")

    decision = evaluate_egress_policy(
        _sample_policy(),
        _sample_target(),
        _sample_package(),
        secret_scanner=broken_scanner,  # type: ignore[arg-type]
    )
    assert decision.allowed is False
    assert decision.reason_code == "secret_inspection_failed"


def test_sealed_egress_anti_toctou_and_anti_reuse(tmp_path: Path) -> None:
    db = Database(tmp_path / "cockpit.db")
    policy = _sample_policy()
    target = _sample_target()
    package = _sample_package()
    pkg_hash = compute_egress_package_hash(package, target)

    record_egress_authorization(
        db,
        EgressAuthorization(
            authorization_ref=target.authorization_ref,
            envelope_id=target.envelope_id,
            package_hash=pkg_hash,
            provider=target.provider,
            model=target.model,
            endpoint=normalize_endpoint(target.endpoint),
            purpose=target.purpose,
            operation=target.operation,
            declared_actor="human",
            authenticated_principal=target.authenticated_principal,
            auth_mechanism="http_session_cookie",
            human_confirmation_evidence="prefix:abc123",
            expires_at="2099-01-01T00:00:00+00:00",
        ),
    )

    # 1. Mutação de 1 byte no contexto -> bloqueado (anti-TOCTOU)
    mutated_ctx = verify_sealed_egress(
        db,
        policy=policy,
        target=target,
        package=_sample_package(compiled_context="# Contexto compilado seguro!"),
    )
    assert mutated_ctx.allowed is False
    assert mutated_ctx.reason_code == "egress_package_hash_mismatch"

    # 2. Mutação de endpoint / finalidade -> bloqueado por binding mismatch
    mutated_purpose = verify_sealed_egress(
        db,
        policy=policy,
        target=_sample_target(purpose="arbitrary_export"),
        package=package,
    )
    assert mutated_purpose.allowed is False
    assert mutated_purpose.reason_code == "egress_authorization_binding_mismatch"

    # 3. Pacote e destino exatos -> permitido e consome o selo
    ok = verify_sealed_egress(
        db,
        policy=policy,
        target=target,
        package=package,
        expected_package_hash=pkg_hash,
        execution_ref="prp_001",
    )
    assert ok.allowed is True
    assert ok.reason_code == "sealed_egress_verified"

    # 4. Reuso do mesmo authorization_ref -> bloqueado (anti-reuso)
    reused = verify_sealed_egress(
        db,
        policy=policy,
        target=target,
        package=package,
        expected_package_hash=pkg_hash,
    )
    assert reused.allowed is False
    assert reused.reason_code == "egress_authorization_already_consumed"


def test_egress_tables_are_strictly_append_only(tmp_path: Path) -> None:
    db = Database(tmp_path / "cockpit.db")
    target = _sample_target()
    package = _sample_package()
    pkg_hash = compute_egress_package_hash(package, target)

    record_egress_authorization(
        db,
        EgressAuthorization(
            authorization_ref=target.authorization_ref,
            envelope_id=target.envelope_id,
            package_hash=pkg_hash,
            provider=target.provider,
            model=target.model,
            endpoint=target.endpoint,
            purpose=target.purpose,
            operation=target.operation,
            authenticated_principal=target.authenticated_principal,
            expires_at="2099-01-01T00:00:00+00:00",
        ),
    )
    decision = evaluate_egress_policy(_sample_policy(), target, package, db=db)

    with db.connect() as c:
        with pytest.raises(sqlite3.DatabaseError, match="append_only_violation"):
            c.execute(
                "UPDATE egress_decisions SET allowed = 0 WHERE decision_id = ?;",
                (decision.decision_id,),
            )
        with pytest.raises(sqlite3.DatabaseError, match="append_only_violation"):
            c.execute(
                "DELETE FROM egress_decisions WHERE decision_id = ?;",
                (decision.decision_id,),
            )
        with pytest.raises(sqlite3.DatabaseError, match="append_only_violation"):
            c.execute(
                "UPDATE egress_authorizations SET model = 'other' WHERE authorization_ref = ?;",
                (target.authorization_ref,),
            )
        with pytest.raises(sqlite3.DatabaseError, match="append_only_violation"):
            c.execute(
                "DELETE FROM egress_authorizations WHERE authorization_ref = ?;",
                (target.authorization_ref,),
            )
