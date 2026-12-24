"""Testes da Onda 2A (AUD-006): grants MCP execution-bound, isolamento e stdio E2E."""

from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client

from cockpit.access import create_governed_access_layer
from cockpit.access.audit import AuditStore
from cockpit.access.credentials import CredentialStore
from cockpit.access.models import AccessPurpose, AuditEventType, GrantScope
from cockpit.domain.enums import (
    ContextItemType,
    LifecycleState,
    MissionEnvelopeStatus,
    PackageStatus,
    RouteType,
    StageStatus,
)
from cockpit.domain.models import (
    CommandSpec,
    ContextItem,
    ContextItemEvidence,
    Decision,
    EngineeringMemoryEntry,
    EngineeringMemoryEvent,
    Evidence,
    MissionEnvelopeTransition,
    MissionExecutionRecord,
    Package,
    PackageItem,
    Project,
    Stage,
    utc_now_iso,
)
from cockpit.export.renderer import _hash_snapshot_core
from cockpit.harness.win_appcontainer import (
    AppContainerConfig,
    AppContainerResult,
    ExecutionEvidence,
    PhaseStatus,
    TerminationState,
)
from cockpit.repositories.database import DEFAULT_MIGRATIONS_DIR, DEFAULT_SCHEMA_PATH, Database
from cockpit.repositories.store import CockpitRepository
from cockpit.services import mission_executor as mission_executor_mod
from cockpit.services.mission_envelope import MissionEnvelopeService
from cockpit.services.mission_executor import MissionExecutorService, sanitize_non_mcp_env
from cockpit.services.opencode_adapter import _build_minimal_env

ROOT = Path(__file__).resolve().parent.parent


def _copy_migrations_up_to(dest_dir: Path, max_version: int) -> None:
    dest_dir.mkdir(parents=True, exist_ok=True)
    for mig in sorted(DEFAULT_MIGRATIONS_DIR.glob("*.sql")):
        prefix = mig.name.split("_", 1)[0]
        if prefix.isdigit() and int(prefix) <= max_version:
            shutil.copy2(mig, dest_dir / mig.name)


def _write_v22_schema(dest_path: Path) -> Path:
    text = DEFAULT_SCHEMA_PATH.read_text(encoding="utf-8")
    # Remove os acréscimos da v23 para obter um schema v22 fiel
    text = text.replace("PRAGMA user_version = 23;", "PRAGMA user_version = 22;")
    text = text.replace(
        "    grant_scope TEXT NOT NULL DEFAULT 'legacy_project'\n"
        "        CHECK (grant_scope IN ('legacy_project', 'execution_bound')),\n"
        "    mission_id TEXT NULL,\n"
        "    envelope_id TEXT NULL REFERENCES mission_envelopes(id) ON DELETE RESTRICT,\n"
        "    execution_id TEXT NULL REFERENCES mission_executions(id) ON DELETE RESTRICT,\n",
        "",
    )
    text = text.replace(
        "CREATE INDEX IF NOT EXISTS idx_mcp_cred_scope ON mcp_client_credentials(grant_scope);\n"
        "CREATE INDEX IF NOT EXISTS idx_mcp_cred_mission_exec\n"
        "    ON mcp_client_credentials(mission_id, envelope_id, execution_id);\n",
        "",
    )
    text = re.sub(
        r"CREATE TRIGGER IF NOT EXISTS trg_mcp_cred_validate_scope.*?^END;\r?\n",
        "",
        text,
        flags=re.S | re.M,
    )
    text = text.replace(
        "    created_at TEXT NOT NULL,\n"
        "    mission_id TEXT NULL,\n"
        "    envelope_id TEXT NULL,\n"
        "    execution_id TEXT NULL\n",
        "    created_at TEXT NOT NULL\n",
    )
    text = text.replace(
        "CREATE INDEX IF NOT EXISTS idx_mcp_audit_mission_exec\n"
        "    ON mcp_audit_events(mission_id, envelope_id, execution_id);\n",
        "",
    )
    dest_path.write_text(text, encoding="utf-8")
    return dest_path


def _seed_two_missions_dispatched(tmp_path: Path) -> dict[str, Any]:
    db_path = tmp_path / "wave2a.db"
    db = Database(db_path)
    repo = CockpitRepository(db)

    project = repo.create_project(Project(name="Wave 2A", north_star="Isolamento MCP"))
    stage_a = repo.create_stage(
        Stage(
            project_id=project.id,
            title="Stage A",
            objective="Missão A",
            status=StageStatus.ACTIVE,
        )
    )
    stage_b = repo.create_stage(
        Stage(
            project_id=project.id,
            title="Stage B",
            objective="Missão B",
            status=StageStatus.ACTIVE,
        )
    )

    dec_a = repo.create_decision(
        Decision(
            project_id=project.id,
            stage_id=stage_a.id,
            statement="Decisão A do pacote",
            rationale="Base A",
            author="lead",
            lifecycle_state=LifecycleState.APPROVED,
        )
    )
    dec_b = repo.create_decision(
        Decision(
            project_id=project.id,
            stage_id=stage_b.id,
            statement="Decisão B confidencial",
            rationale="Base B",
            author="lead",
            lifecycle_state=LifecycleState.APPROVED,
        )
    )

    item_a = repo.create_context_item(
        ContextItem(
            project_id=project.id,
            stage_id=stage_a.id,
            item_type=ContextItemType.HARD_FACT,
            title="Fato A",
            payload={"summary": "Conteúdo A"},
            lifecycle_state=LifecycleState.APPROVED,
        )
    )
    item_b = repo.create_context_item(
        ContextItem(
            project_id=project.id,
            stage_id=stage_b.id,
            item_type=ContextItemType.HARD_FACT,
            title="Fato B",
            payload={"summary": "Conteúdo B"},
            lifecycle_state=LifecycleState.APPROVED,
        )
    )

    ev_a = repo.create_evidence(
        Evidence(
            project_id=project.id,
            source_type="local_file",
            locator="src/a.py",
            notes="Evidência A",
        )
    )
    ev_b = repo.create_evidence(
        Evidence(
            project_id=project.id,
            source_type="local_file",
            locator="src/b.py",
            notes="Evidência B",
        )
    )
    repo.link_evidence(
        ContextItemEvidence(
            evidence_id=ev_a.id, context_item_id=item_a.id, relation_type="supports"
        )
    )
    repo.link_evidence(
        ContextItemEvidence(
            evidence_id=ev_b.id, context_item_id=item_b.id, relation_type="supports"
        )
    )

    snap_a = {
        "project": {"id": project.id, "name": project.name, "north_star": project.north_star},
        "stage": {
            "id": stage_a.id,
            "title": stage_a.title,
            "objective": stage_a.objective,
            "done_criteria": [],
        },
        "selection": {"route": "focus"},
        "constraints": [],
        "acceptance_criteria": [],
        "hard_facts": [{"id": item_a.id, "title": item_a.title, "payload": item_a.payload}],
        "narrative_summary": [],
        "decisions": [{"id": dec_a.id, "statement": dec_a.statement, "rationale": dec_a.rationale}],
        "skills": [],
        "budget": {
            "limit": 2000,
            "estimated_tokens": 20,
            "estimator": "approx",
            "precision": "exact",
        },
    }
    hash_a = _hash_snapshot_core(snap_a)
    snap_a["content_hash"] = hash_a
    pkg_a = repo.save_package(
        Package(
            stage_id=stage_a.id,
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
            snapshot=snap_a,
            markdown_render="# Pacote A\n",
            content_hash=hash_a,
            approved_by="lead",
            approved_at=utc_now_iso(),
            approval_rationale="OK",
        ),
        [
            PackageItem(
                package_id="pkg_a_tmp",
                entity_type="context_item",
                entity_id=item_a.id,
                decision="included",
                included_level="full",
                reason_code="required_by_stage",
                reason_text="ok",
                estimated_tokens=10,
            ),
            PackageItem(
                package_id="pkg_a_tmp",
                entity_type="decision",
                entity_id=dec_a.id,
                decision="included",
                included_level="full",
                reason_code="required_by_stage",
                reason_text="ok",
                estimated_tokens=10,
            ),
        ],
    )

    snap_b = {
        "project": {"id": project.id, "name": project.name, "north_star": project.north_star},
        "stage": {
            "id": stage_b.id,
            "title": stage_b.title,
            "objective": stage_b.objective,
            "done_criteria": [],
        },
        "selection": {"route": "focus"},
        "constraints": [],
        "acceptance_criteria": [],
        "hard_facts": [{"id": item_b.id, "title": item_b.title, "payload": item_b.payload}],
        "narrative_summary": [],
        "decisions": [{"id": dec_b.id, "statement": dec_b.statement, "rationale": dec_b.rationale}],
        "skills": [],
        "budget": {
            "limit": 2000,
            "estimated_tokens": 20,
            "estimator": "approx",
            "precision": "exact",
        },
    }
    hash_b = _hash_snapshot_core(snap_b)
    snap_b["content_hash"] = hash_b
    pkg_b = repo.save_package(
        Package(
            stage_id=stage_b.id,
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
            snapshot=snap_b,
            markdown_render="# Pacote B\n",
            content_hash=hash_b,
            approved_by="lead",
            approved_at=utc_now_iso(),
            approval_rationale="OK",
        ),
        [],
    )

    env_svc = MissionEnvelopeService(repo)
    env_a = env_svc.create_envelope(
        project_id=project.id,
        goal_id="goal_a",
        mission_id="msn_a",
        base_ref="HEAD",
        objective="Executar A",
        package_id=pkg_a.id,
        context_hash=pkg_a.content_hash,
        decision_ids=[dec_a.id],
        allowed_read_paths=["src"],
        allowed_write_paths=["src"],
        forbidden_paths=[],
        allowed_commands=[CommandSpec(executable="python.exe", argv=["-c", "pass"])],
        acceptance_criteria=["pytest pass"],
        execution_policy_id="local_only",
    )
    env_a = env_svc.validate_envelope(env_a.id, actor="val")
    env_a = env_svc.authorize_envelope(env_a.id, authorized_by="lead", authorization_ref=dec_a.id)

    env_b = env_svc.create_envelope(
        project_id=project.id,
        goal_id="goal_b",
        mission_id="msn_b",
        base_ref="HEAD",
        objective="Executar B",
        package_id=pkg_b.id,
        context_hash=pkg_b.content_hash,
        decision_ids=[dec_b.id],
        allowed_read_paths=["src"],
        allowed_write_paths=["src"],
        forbidden_paths=[],
        allowed_commands=[CommandSpec(executable="python.exe", argv=["-c", "pass"])],
        acceptance_criteria=["pytest pass"],
        execution_policy_id="local_only",
    )
    env_b = env_svc.validate_envelope(env_b.id, actor="val")
    env_b = env_svc.authorize_envelope(env_b.id, authorized_by="lead", authorization_ref=dec_b.id)

    now = utc_now_iso()
    env_a_disp, exec_a = repo.claim_mission_execution_atomic(
        env_a.id,
        expected_envelope_hash=env_a.envelope_hash,
        transition=MissionEnvelopeTransition(
            envelope_id=env_a.id,
            from_status=MissionEnvelopeStatus.AUTHORIZED,
            to_status=MissionEnvelopeStatus.DISPATCHED,
            actor="exec",
            decision_ref=env_a.authorization_ref,
            reason="claim A",
            recorded_at=now,
        ),
        record=MissionExecutionRecord(
            project_id=project.id,
            mission_id=env_a.mission_id,
            envelope_id=env_a.id,
            base_commit_sha="1" * 40,
            final_status=MissionEnvelopeStatus.DISPATCHED,
            started_at=now,
        ),
    )
    env_b_disp, exec_b = repo.claim_mission_execution_atomic(
        env_b.id,
        expected_envelope_hash=env_b.envelope_hash,
        transition=MissionEnvelopeTransition(
            envelope_id=env_b.id,
            from_status=MissionEnvelopeStatus.AUTHORIZED,
            to_status=MissionEnvelopeStatus.DISPATCHED,
            actor="exec",
            decision_ref=env_b.authorization_ref,
            reason="claim B",
            recorded_at=now,
        ),
        record=MissionExecutionRecord(
            project_id=project.id,
            mission_id=env_b.mission_id,
            envelope_id=env_b.id,
            base_commit_sha="2" * 40,
            final_status=MissionEnvelopeStatus.DISPATCHED,
            started_at=now,
        ),
    )

    mem_a_entry = EngineeringMemoryEntry(
        project_id=project.id,
        memory_type="verified_fact",
        title="Memória A",
        summary="Fato exclusivo da missão A",
        origin_kind="mission",
        origin_ref=env_a.id,
        author="lead",
        mission_id="msn_a",
        envelope_id=env_a.id,
        validity_status="active",
        review_state="approved",
        reviewed_by="lead",
        reviewed_at=now,
        review_rationale="OK",
    )
    mem_a_entry = mem_a_entry.model_copy(
        update={"content_hash": mem_a_entry.compute_memory_hash()}
    )
    mem_a = repo.create_engineering_memory(
        mem_a_entry,
        EngineeringMemoryEvent(
            memory_id=mem_a_entry.id,
            event_type="created",
            to_validity="active",
            to_review="approved",
            actor="lead",
            rationale="OK",
        ),
    )
    mem_b_entry = EngineeringMemoryEntry(
        project_id=project.id,
        memory_type="verified_fact",
        title="Memória B",
        summary="Fato exclusivo da missão B",
        origin_kind="mission",
        origin_ref=env_b.id,
        author="lead",
        mission_id="msn_b",
        envelope_id=env_b.id,
        validity_status="active",
        review_state="approved",
        reviewed_by="lead",
        reviewed_at=now,
        review_rationale="OK",
    )
    mem_b_entry = mem_b_entry.model_copy(
        update={"content_hash": mem_b_entry.compute_memory_hash()}
    )
    mem_b = repo.create_engineering_memory(
        mem_b_entry,
        EngineeringMemoryEvent(
            memory_id=mem_b_entry.id,
            event_type="created",
            to_validity="active",
            to_review="approved",
            actor="lead",
            rationale="OK",
        ),
    )

    return {
        "db_path": db_path,
        "db": db,
        "repo": repo,
        "project": project,
        "env_a": env_a_disp,
        "env_b": env_b_disp,
        "exec_a": exec_a,
        "exec_b": exec_b,
        "pkg_a": pkg_a,
        "pkg_b": pkg_b,
        "dec_a": dec_a,
        "dec_b": dec_b,
        "ev_a": ev_a,
        "ev_b": ev_b,
        "mem_a": mem_a,
        "mem_b": mem_b,
    }


def test_v22_to_v23_migration_preserves_legacy_grants_and_append_only_triggers(
    tmp_path: Path,
) -> None:
    migs_v22 = tmp_path / "migs_v22"
    _copy_migrations_up_to(migs_v22, 22)
    schema_v22 = _write_v22_schema(tmp_path / "schema_v22.sql")
    db_path = tmp_path / "upgrade23.db"

    db_v22 = Database(db_path, schema_path=schema_v22, migrations_dir=migs_v22)
    with db_v22.transaction() as conn:
        assert conn.execute("PRAGMA user_version;").fetchone()[0] == 22
        raw_tok = CredentialStore.generate_opaque_token()
        cred_hash = CredentialStore.hash_credential(raw_tok)
        conn.execute(
            """
            INSERT INTO mcp_client_credentials (
                token_id, credential_hash, client_id_institutional,
                allowed_purposes, allowed_projects, allowed_tools, created_at
            ) VALUES (
                'mct_legacy_1', ?, 'cli_legacy',
                '["project_brief_read"]', '["prj_1"]', '["get_project_brief"]',
                '2026-01-01T00:00:00Z'
            );
            """,
            (cred_hash,),
        )

    # Upgrade v22 -> v23 e idempotência
    Database(db_path)
    db_reopened = Database(db_path)
    with db_reopened.transaction() as conn:
        assert conn.execute("PRAGMA user_version;").fetchone()[0] == 23
        row = conn.execute(
            """
            SELECT grant_scope, mission_id, envelope_id, execution_id
            FROM mcp_client_credentials WHERE token_id = 'mct_legacy_1';
            """
        ).fetchone()
        assert tuple(row) == ("legacy_project", None, None, None)

        # Triggers append-only preservados
        with pytest.raises(sqlite3.IntegrityError, match="append_only_violation"):
            conn.execute(
                "UPDATE mcp_client_credentials SET client_id_institutional = 'x' WHERE token_id = 'mct_legacy_1';"
            )
        with pytest.raises(sqlite3.IntegrityError, match="append_only_violation"):
            conn.execute("DELETE FROM mcp_client_credentials WHERE token_id = 'mct_legacy_1';")


def test_trg_mcp_cred_validate_scope_negatives(tmp_path: Path) -> None:
    seeded = _seed_two_missions_dispatched(tmp_path)
    db: Database = seeded["db"]
    project = seeded["project"]
    env_a = seeded["env_a"]
    env_b = seeded["env_b"]
    exec_a = seeded["exec_a"]
    exec_b = seeded["exec_b"]
    future = (datetime.now(UTC) + timedelta(minutes=10)).isoformat()

    def _insert_raw(
        *,
        token_id: str,
        grant_scope: str,
        allowed_projects: str,
        expires_at: str | None,
        mission_id: str | None,
        envelope_id: str | None,
        execution_id: str | None,
    ) -> None:
        h = CredentialStore.hash_credential(f"tok_{token_id}")
        with db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO mcp_client_credentials (
                    token_id, credential_hash, client_id_institutional,
                    allowed_purposes, allowed_projects, allowed_tools,
                    created_at, expires_at, grant_scope,
                    mission_id, envelope_id, execution_id
                ) VALUES (?, ?, 'cli', '["project_brief_read"]', ?, '["get_project_brief"]',
                          '2026-01-01T00:00:00Z', ?, ?, ?, ?, ?);
                """,
                (
                    token_id,
                    h,
                    allowed_projects,
                    expires_at,
                    grant_scope,
                    mission_id,
                    envelope_id,
                    execution_id,
                ),
            )

    # 1. legacy_project com mission_id != NULL
    with pytest.raises(sqlite3.IntegrityError, match="legacy_project_must_not_bind_mission"):
        _insert_raw(
            token_id="bad_leg",
            grant_scope="legacy_project",
            allowed_projects=json.dumps([project.id]),
            expires_at=future,
            mission_id="msn_a",
            envelope_id=None,
            execution_id=None,
        )

    # 2. execution_bound sem execution_id / sem expires_at
    for tid, ex_id, exp in (
        ("bad_no_exec", None, future),
        ("bad_no_exp", exec_a.id, None),
    ):
        with pytest.raises(sqlite3.IntegrityError, match="execution_bound_scope_violation"):
            _insert_raw(
                token_id=tid,
                grant_scope="execution_bound",
                allowed_projects=json.dumps([project.id]),
                expires_at=exp,
                mission_id="msn_a",
                envelope_id=env_a.id,
                execution_id=ex_id,
            )

    # 3. allowed_projects com 0, 2, "*" ou projeto divergente
    for tid, projs in (
        ("bad_0", "[]"),
        ("bad_2", json.dumps([project.id, "prj_other"])),
        ("bad_star", '["*"]'),
        ("bad_other", '["prj_other"]'),
    ):
        with pytest.raises(sqlite3.IntegrityError, match="execution_bound_scope_violation"):
            _insert_raw(
                token_id=tid,
                grant_scope="execution_bound",
                allowed_projects=projs,
                expires_at=future,
                mission_id="msn_a",
                envelope_id=env_a.id,
                execution_id=exec_a.id,
            )

    # 4. mission/envelope desalinhado e execution_id de outra missão
    with pytest.raises(sqlite3.IntegrityError, match="execution_bound_scope_violation"):
        _insert_raw(
            token_id="bad_msn",
            grant_scope="execution_bound",
            allowed_projects=json.dumps([project.id]),
            expires_at=future,
            mission_id="msn_b",
            envelope_id=env_a.id,
            execution_id=exec_a.id,
        )
    with pytest.raises(sqlite3.IntegrityError, match="execution_bound_scope_violation"):
        _insert_raw(
            token_id="bad_cross_exec",
            grant_scope="execution_bound",
            allowed_projects=json.dumps([project.id]),
            expires_at=future,
            mission_id="msn_a",
            envelope_id=env_a.id,
            execution_id=exec_b.id,
        )

    # 5. me.project_id vazio ou mx.project_id != me.project_id (bypass via PRAGMA ignore_check/direct)
    with db.transaction() as conn:
        conn.execute("PRAGMA ignore_check_constraints = ON;")
        conn.execute("PRAGMA foreign_keys = OFF;")
        conn.execute(
            "INSERT INTO mission_envelopes (id, mission_id, envelope_version, goal_id, project_id, base_ref, objective, contract_json, status, envelope_hash, created_at, updated_at) "
            "VALUES ('env_bad_p', 'msn_bad', 1, 'g', '', 'HEAD', 'o', '{}', 'dispatched', 'h', 't', 't');"
        )
        conn.execute(
            "INSERT INTO mission_executions (id, project_id, mission_id, envelope_id, base_commit_sha, termination_state, final_status, started_at) "
            "VALUES ('exec_bad_p', 'prj_other', 'msn_bad', 'env_bad_p', 'c', 'termination_confirmed', 'dispatched', 't');"
        )
    with pytest.raises(sqlite3.IntegrityError, match="execution_bound_scope_violation"):
        _insert_raw(
            token_id="bad_proj_mismatch",
            grant_scope="execution_bound",
            allowed_projects='["prj_other"]',
            expires_at=future,
            mission_id="msn_bad",
            envelope_id="env_bad_p",
            execution_id="exec_bad_p",
        )
    # Garantir também caso env_b com exec_b onde allowed_projects é igual mas mx.project_id != me.project_id
    seeded["repo"].create_project(Project(id="prj_x", name="X", north_star="X"))
    with db.transaction() as conn:
        conn.execute("UPDATE mission_envelopes SET project_id = 'prj_x' WHERE id = ?", (env_b.id,))
    with pytest.raises(sqlite3.IntegrityError, match="execution_bound_scope_violation"):
        _insert_raw(
            token_id="bad_me_mx_diff",
            grant_scope="execution_bound",
            allowed_projects='["prj_x"]',
            expires_at=future,
            mission_id="msn_b",
            envelope_id=env_b.id,
            execution_id=exec_b.id,
        )


def test_execution_bound_isolation_across_all_4_tools_and_audit(tmp_path: Path) -> None:
    seeded = _seed_two_missions_dispatched(tmp_path)
    db_path: Path = seeded["db_path"]
    db: Database = seeded["db"]
    project = seeded["project"]
    env_a = seeded["env_a"]
    env_b = seeded["env_b"]
    exec_a = seeded["exec_a"]
    pkg_a = seeded["pkg_a"]
    pkg_b = seeded["pkg_b"]
    dec_a = seeded["dec_a"]
    dec_b = seeded["dec_b"]
    ev_a = seeded["ev_a"]
    ev_b = seeded["ev_b"]
    mem_a = seeded["mem_a"]
    mem_b = seeded["mem_b"]

    cred_store = CredentialStore(db)
    future = (datetime.now(UTC) + timedelta(minutes=10)).isoformat()
    raw_a, _ = cred_store.issue_credential(
        raw_token=CredentialStore.generate_opaque_token(),
        client_id_institutional="exec_a_client",
        allowed_purposes=[p.value for p in AccessPurpose],
        allowed_projects=[project.id],
        allowed_tools=[
            "get_project_brief",
            "get_envelope_state",
            "get_governed_knowledge",
            "get_compiled_context",
        ],
        expires_at=future,
        grant_scope=GrantScope.EXECUTION_BOUND,
        mission_id="msn_a",
        envelope_id=env_a.id,
        execution_id=exec_a.id,
    )
    raw_leg, _ = cred_store.issue_credential(
        raw_token=CredentialStore.generate_opaque_token(),
        client_id_institutional="leg_client",
        allowed_purposes=[p.value for p in AccessPurpose],
        allowed_projects=[project.id],
        allowed_tools=["get_project_brief"],
        expires_at=future,
        grant_scope=GrantScope.LEGACY_PROJECT,
    )

    ga_strict = create_governed_access_layer(db_path, require_execution_bound=True)

    # Legacy grant rejeitado quando require_execution_bound=True
    leg_res = ga_strict.get_project_brief(
        raw_token=raw_leg, project_id=project.id, request_id="req_leg_deny"
    )
    assert leg_res.allowed is False and leg_res.reason_code == "scope_denied"

    # 1. get_project_brief: conta apenas 1 envelope da missão A
    brief = ga_strict.get_project_brief(
        raw_token=raw_a, project_id=project.id, request_id="req_brief_a"
    )
    assert brief.allowed is True and brief.data["envelope_count"] == 1

    # 2. get_envelope_state: aceita env_a e nega env_b
    st_ok = ga_strict.get_envelope_state(
        raw_token=raw_a, project_id=project.id, envelope_id=None, request_id="req_env_ok"
    )
    assert st_ok.allowed is True and st_ok.data["current_envelope"]["envelope_id"] == env_a.id
    st_cross = ga_strict.get_envelope_state(
        raw_token=raw_a, project_id=project.id, envelope_id=env_b.id, request_id="req_env_cross"
    )
    assert st_cross.allowed is False and st_cross.reason_code == "scope_denied"

    # 3. get_compiled_context: aceita DISPATCHED de env_a; bloqueia direct_package e env_b
    ctx_ok = ga_strict.get_compiled_context(
        raw_token=raw_a, project_id=project.id, envelope_id=env_a.id, request_id="req_ctx_ok"
    )
    assert ctx_ok.allowed is True and ctx_ok.data["package"]["id"] == pkg_a.id
    ctx_direct = ga_strict.get_compiled_context(
        raw_token=raw_a, project_id=project.id, package_id=pkg_b.id, request_id="req_ctx_dir"
    )
    assert ctx_direct.allowed is False and ctx_direct.reason_code == "scope_denied"
    ctx_cross = ga_strict.get_compiled_context(
        raw_token=raw_a, project_id=project.id, envelope_id=env_b.id, request_id="req_ctx_cross"
    )
    assert ctx_cross.allowed is False and ctx_cross.reason_code == "scope_denied"

    # 4. get_governed_knowledge: decisões, memórias e evidências isoladas
    k_dec = ga_strict.get_governed_knowledge(
        raw_token=raw_a, project_id=project.id, kind="decisions", request_id="req_k_dec"
    )
    assert k_dec.allowed is True
    assert [i["entity_id"] for i in k_dec.data["items"]] == [dec_a.id]
    assert dec_b.id not in [i["entity_id"] for i in k_dec.data["items"]]

    k_mem = ga_strict.get_governed_knowledge(
        raw_token=raw_a, project_id=project.id, kind="memories", request_id="req_k_mem"
    )
    assert k_mem.allowed is True
    assert [i["entity_id"] for i in k_mem.data["items"]] == [mem_a.id]
    assert mem_b.id not in [i["entity_id"] for i in k_mem.data["items"]]

    k_ev = ga_strict.get_governed_knowledge(
        raw_token=raw_a, project_id=project.id, kind="evidence", request_id="req_k_ev"
    )
    assert k_ev.allowed is True
    assert [i["entity_id"] for i in k_ev.data["items"]] == [ev_a.id]
    assert ev_b.id not in [i["entity_id"] for i in k_ev.data["items"]]

    # Auditoria correlacionada com (mission_id, envelope_id, execution_id) pós-auth
    events = AuditStore(db).list_events(request_id="req_ctx_ok")
    assert events
    assert events[0].event_type == AuditEventType.REQUEST_RECEIVED
    assert (events[0].mission_id, events[0].envelope_id, events[0].execution_id) == (
        None,
        None,
        None,
    )
    post_auth = [e for e in events if e.event_type != AuditEventType.REQUEST_RECEIVED]
    assert post_auth and all(
        (e.mission_id, e.envelope_id, e.execution_id) == ("msn_a", env_a.id, exec_a.id)
        for e in post_auth
    )


def _init_git_repo(repo_dir: Path) -> None:
    repo_dir.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init"], cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "ci@cockpit.local"], cwd=repo_dir, check=True)
    subprocess.run(["git", "config", "user.name", "Cockpit CI"], cwd=repo_dir, check=True)
    (repo_dir / "src").mkdir(exist_ok=True)
    (repo_dir / "src" / "app.py").write_text("print('base')\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo_dir, check=True, capture_output=True)


def test_mission_executor_stdio_e2e_lifecycle_and_reconcile(tmp_path: Path) -> None:
    repo_root = tmp_path / "repo"
    _init_git_repo(repo_root)
    db_path = tmp_path / "e2e_stdio.db"
    db = Database(db_path)
    repo = CockpitRepository(db)

    project = repo.create_project(Project(name="E2E MCP", north_star="Stdio Real"))
    stage = repo.create_stage(
        Stage(project_id=project.id, title="S1", objective="O1", status=StageStatus.ACTIVE)
    )
    dec = repo.create_decision(
        Decision(
            project_id=project.id,
            stage_id=stage.id,
            statement="OK",
            rationale="OK",
            author="lead",
            lifecycle_state=LifecycleState.APPROVED,
        )
    )
    snap_e2e = {
        "project": {"id": project.id, "name": project.name, "north_star": project.north_star},
        "stage": {
            "id": stage.id,
            "title": stage.title,
            "objective": stage.objective,
            "done_criteria": [],
        },
        "selection": {"route": "focus"},
        "constraints": [],
        "acceptance_criteria": [],
        "hard_facts": [],
        "narrative_summary": [],
        "decisions": [],
        "skills": [],
        "budget": {
            "limit": 2000,
            "estimated_tokens": 20,
            "estimator": "approx",
            "precision": "exact",
        },
    }
    hash_e2e = _hash_snapshot_core(snap_e2e)
    snap_e2e["content_hash"] = hash_e2e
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
            snapshot=snap_e2e,
            markdown_render="# E2E\n",
            content_hash=hash_e2e,
            approved_by="lead",
            approved_at=utc_now_iso(),
            approval_rationale="OK",
        ),
        [],
    )

    env_svc = MissionEnvelopeService(repo)
    env1 = env_svc.create_envelope(
        project_id=project.id,
        goal_id="g1",
        mission_id="msn_e2e",
        base_ref="HEAD",
        objective="Testar MCP stdio",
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
    env1 = env_svc.validate_envelope(env1.id, actor="val")
    env1 = env_svc.authorize_envelope(env1.id, authorized_by="lead", authorization_ref=dec.id)

    captured_tokens: list[str] = []
    non_mcp_env_had_token: list[bool] = []

    def _run_stdio_call(mcp_env: dict[str, str]) -> None:
        captured_tokens.append(mcp_env["COCKPIT_MCP_TOKEN"])
        assert "COCKPIT_MCP_TOKEN" not in os.environ

        async def _call() -> dict[str, Any]:
            child_env = {k: v for k, v in os.environ.items() if k != "COCKPIT_MCP_TOKEN"}
            child_env.update(mcp_env)
            child_env["PYTHONPATH"] = str(ROOT / "src")
            params = StdioServerParameters(
                command=sys.executable,
                args=["-m", "cockpit.mcp.server"],
                env=child_env,
                cwd=str(ROOT),
            )
            async with stdio_client(params) as (read, write), ClientSession(read, write) as ses:
                await ses.initialize()
                res = await ses.call_tool(
                    "get_compiled_context",
                    {
                        "project_id": project.id,
                        "envelope_id": env1.id,
                        "request_id": "req_stdio_e2e",
                    },
                )
                return json.loads("".join(c.text for c in res.content if c.type == "text"))

        payload = asyncio.run(_call())
        assert payload["allowed"] is True, payload
        assert payload["data"]["package"]["id"] == pkg.id

    def _harness_ok(
        config: AppContainerConfig,
        python_args: Sequence[str],
        *,
        working_subdir: str | None = None,
        pre_execution_hook: Callable[[Path], None] | None = None,
        post_execution_hook: Callable[[Path, AppContainerResult], None] | None = None,
    ) -> AppContainerResult:
        non_mcp_env_had_token.append("COCKPIT_MCP_TOKEN" in os.environ)
        work_dir = tmp_path / "sb_ok"
        if work_dir.exists():
            shutil.rmtree(work_dir)
        cwd = work_dir / (working_subdir or "cwd")
        work_dir.mkdir(parents=True, exist_ok=True)
        if pre_execution_hook:
            pre_execution_hook(cwd)
        (cwd / "src" / "app.py").write_text("print('v2')\n", encoding="utf-8")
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
                token_capability_count=0,
                token_is_app_container=True,
            ),
            cleanup_errors=(),
            profile_name="test",
            work_root=work_dir,
            cwd=cwd,
        )
        if post_execution_hook:
            post_execution_hook(cwd, res)
        return res

    svc = MissionExecutorService(
        repo,
        harness_runner=_harness_ok,
    )
    rec1 = svc.execute_envelope(
        env1.id,
        repo_root=repo_root,
        appcontainer_config=AppContainerConfig(
            python_exe=tmp_path / "python.exe",
            sandbox_root=tmp_path / "sb",
            timeout_seconds=15.0,
            active_process_limit=4,
            job_memory_limit_bytes=256 * 1024 * 1024,
        ),
        python_args=["-c", "pass"],
        mcp_session_runner=_run_stdio_call,
    )
    assert rec1.final_status == MissionEnvelopeStatus.COMPLETED, rec1.error_message
    assert non_mcp_env_had_token == [False]
    assert "COCKPIT_MCP_TOKEN" not in os.environ

    # Token revogado após saída normal: nova chamada falha fechado
    ga = create_governed_access_layer(db_path, require_execution_bound=True)
    after = ga.get_compiled_context(
        raw_token=captured_tokens[0],
        project_id=project.id,
        envelope_id=env1.id,
        request_id="req_after_end",
    )
    assert after.allowed is False and after.reason_code == "authentication_failed"

    # Eventos de auditoria: DELIVERY_ATTEMPTED presente, TRANSPORT_WRITE_COMPLETED ausente
    ev_types = [e.event_type for e in AuditStore(db).list_events(request_id="req_stdio_e2e")]
    assert AuditEventType.DELIVERY_ATTEMPTED in ev_types
    assert AuditEventType.TRANSPORT_WRITE_COMPLETED not in ev_types

    # Cenário de exceção + retry + reconcile_abandoned_executions isolado
    env2 = env_svc.create_envelope(
        project_id=project.id,
        goal_id="g1",
        mission_id="msn_e2e_2",
        base_ref="HEAD",
        objective="Retry pós terminal",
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
    env2 = env_svc.validate_envelope(env2.id, actor="val")
    env2 = env_svc.authorize_envelope(env2.id, authorized_by="lead", authorization_ref=dec.id)

    def _harness_boom(*_a: Any, **_kw: Any) -> AppContainerResult:
        raise RuntimeError(f"boom {captured_tokens[-1]}")

    svc_err = MissionExecutorService(repo, harness_runner=_harness_boom)
    rec2 = svc_err.execute_envelope(
        env2.id,
        repo_root=repo_root,
        appcontainer_config=AppContainerConfig(
            python_exe=tmp_path / "python.exe",
            sandbox_root=tmp_path / "sb2",
            timeout_seconds=15.0,
            active_process_limit=4,
            job_memory_limit_bytes=256 * 1024 * 1024,
        ),
        python_args=["-c", "pass"],
        mcp_session_runner=lambda env: captured_tokens.append(env["COCKPIT_MCP_TOKEN"]),
    )
    assert rec2.final_status == MissionEnvelopeStatus.INTERRUPTED
    assert captured_tokens[-1] not in rec2.error_message
    assert "[REDACTED:contextual_secret]" in rec2.error_message
    assert ga.get_project_brief(
        raw_token=captured_tokens[-1], project_id=project.id, request_id="req_err_rev"
    ).allowed is False

    # Reconciliação revoga execução órfã sem afetar outra execução ativa
    seeded_a = _seed_two_missions_dispatched(tmp_path / "rec_a")
    seeded_b = _seed_two_missions_dispatched(tmp_path / "rec_b")
    cs_a = CredentialStore(seeded_a["db"])
    cs_b = CredentialStore(seeded_b["db"])
    future = (datetime.now(UTC) + timedelta(minutes=10)).isoformat()
    tok_a, _ = cs_a.issue_credential(
        raw_token=CredentialStore.generate_opaque_token(),
        client_id_institutional="a",
        allowed_purposes=[AccessPurpose.PROJECT_BRIEF_READ.value],
        allowed_projects=[seeded_a["project"].id],
        allowed_tools=["get_project_brief"],
        expires_at=future,
        grant_scope=GrantScope.EXECUTION_BOUND,
        mission_id="msn_a",
        envelope_id=seeded_a["env_a"].id,
        execution_id=seeded_a["exec_a"].id,
    )
    tok_b, _ = cs_b.issue_credential(
        raw_token=CredentialStore.generate_opaque_token(),
        client_id_institutional="b",
        allowed_purposes=[AccessPurpose.PROJECT_BRIEF_READ.value],
        allowed_projects=[seeded_b["project"].id],
        allowed_tools=["get_project_brief"],
        expires_at=future,
        grant_scope=GrantScope.EXECUTION_BOUND,
        mission_id="msn_b",
        envelope_id=seeded_b["env_b"].id,
        execution_id=seeded_b["exec_b"].id,
    )
    MissionExecutorService(seeded_a["repo"]).reconcile_abandoned_executions(
        project_id=seeded_a["project"].id
    )
    ga_a = create_governed_access_layer(seeded_a["db_path"], require_execution_bound=True)
    ga_b = create_governed_access_layer(seeded_b["db_path"], require_execution_bound=True)
    assert (
        ga_a.get_project_brief(
            raw_token=tok_a, project_id=seeded_a["project"].id, request_id="r_a"
        ).allowed
        is False
    )
    assert (
        ga_b.get_project_brief(
            raw_token=tok_b, project_id=seeded_b["project"].id, request_id="r_b"
        ).allowed
        is True
    )


def _mcp_stdio_rpc_call(
    proc: subprocess.Popen[bytes],
    project_id: str,
    envelope_id: str,
    request_id: str,
) -> dict[str, Any]:
    assert proc.stdin is not None and proc.stdout is not None
    init_req = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": "2024-11-05",
            "capabilities": {},
            "clientInfo": {"name": "wave2a-test", "version": "1.0"},
        },
    }
    proc.stdin.write((json.dumps(init_req) + "\n").encode("utf-8"))
    proc.stdin.flush()
    init_line = proc.stdout.readline().decode("utf-8")
    if not init_line:
        rc = proc.poll()
        err_txt = proc.stderr.read().decode("utf-8", errors="replace") if proc.stderr else ""
        raise AssertionError(
            f"Servidor MCP encerrou stdout antes da resposta initialize (rc={rc}): {err_txt}"
        )
    init_resp = json.loads(init_line)
    assert "result" in init_resp, init_resp

    notif = {"jsonrpc": "2.0", "method": "notifications/initialized"}
    proc.stdin.write((json.dumps(notif) + "\n").encode("utf-8"))
    proc.stdin.flush()

    call_req = {
        "jsonrpc": "2.0",
        "id": 2,
        "method": "tools/call",
        "params": {
            "name": "get_compiled_context",
            "arguments": {
                "project_id": project_id,
                "envelope_id": envelope_id,
                "request_id": request_id,
            },
        },
    }
    proc.stdin.write((json.dumps(call_req) + "\n").encode("utf-8"))
    proc.stdin.flush()
    call_line = proc.stdout.readline().decode("utf-8")
    assert call_line, "Servidor MCP encerrou stdout antes da resposta tools/call"
    call_resp = json.loads(call_line)
    assert "result" in call_resp, call_resp
    text = "".join(c["text"] for c in call_resp["result"]["content"] if c["type"] == "text")
    return json.loads(text)


def _seed_single_authorized_envelope(
    tmp_path: Path, *, mission_id: str = "msn_lifecyc"
) -> dict[str, Any]:
    db_path = tmp_path / "wave2a_lifecycle.db"
    db = Database(db_path)
    repo = CockpitRepository(db)

    repo_root = tmp_path / "repo"
    repo_root.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init"], cwd=repo_root, check=True, capture_output=True)
    subprocess.run(
        ["git", "config", "user.email", "t@t.local"], cwd=repo_root, check=True, capture_output=True
    )
    subprocess.run(["git", "config", "user.name", "T"], cwd=repo_root, check=True, capture_output=True)
    (repo_root / "src").mkdir(exist_ok=True)
    (repo_root / "src" / "app.py").write_text("print('v1')\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo_root, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo_root, check=True, capture_output=True)

    project = repo.create_project(Project(name="Lifecycle", north_star="MCP Lifecycle"))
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
        "stage": {
            "id": stage.id,
            "title": stage.title,
            "objective": stage.objective,
            "done_criteria": [],
        },
        "selection": {"route": "focus"},
        "constraints": [],
        "acceptance_criteria": [],
        "hard_facts": [],
        "narrative_summary": [],
        "decisions": [],
        "skills": [],
        "budget": {
            "limit": 2000,
            "estimated_tokens": 20,
            "estimator": "approx",
            "precision": "exact",
        },
    }
    snap_hash = _hash_snapshot_core(snap)
    snap["content_hash"] = snap_hash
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
            markdown_render="# LC\n",
            content_hash=snap_hash,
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
        mission_id=mission_id,
        base_ref="HEAD",
        objective="Testar lifecycle MCP",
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
    return {
        "db_path": db_path,
        "db": db,
        "repo": repo,
        "repo_root": repo_root,
        "project": project,
        "pkg": pkg,
        "env": env,
    }


def test_wave2a_post_claim_issue_credential_failure_finalizes_interrupted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Falha em issue_credential pós-claim finaliza mission_executions como interrupted."""
    seeded = _seed_single_authorized_envelope(tmp_path)
    repo: CockpitRepository = seeded["repo"]
    env = seeded["env"]

    def _boom_issue(*_a: Any, **_kw: Any) -> Any:
        raise RuntimeError("falha simulada na emissão da credencial")

    monkeypatch.setattr(CredentialStore, "issue_credential", _boom_issue)

    svc = MissionExecutorService(repo)
    rec = svc.execute_envelope(
        env.id,
        repo_root=seeded["repo_root"],
        appcontainer_config=AppContainerConfig(
            python_exe=tmp_path / "python.exe",
            sandbox_root=tmp_path / "sb_fail_issue",
            timeout_seconds=15.0,
            active_process_limit=4,
            job_memory_limit_bytes=256 * 1024 * 1024,
        ),
        python_args=["-c", "pass"],
    )
    assert rec.final_status == MissionEnvelopeStatus.INTERRUPTED
    assert rec.finished_at is not None

    persisted_exec = repo.get_mission_execution(rec.id)
    persisted_env = repo.get_mission_envelope(env.id)
    assert persisted_exec is not None
    assert persisted_exec.final_status == MissionEnvelopeStatus.INTERRUPTED
    assert persisted_exec.finished_at is not None
    assert persisted_env is not None and persisted_env.status == MissionEnvelopeStatus.INTERRUPTED
    assert svc.reconcile_abandoned_executions(project_id=seeded["project"].id) == []


@pytest.mark.parametrize("scenario", ["normal", "exception", "timeout"])
def test_wave2a_persistent_real_mcp_server_lifecycle_and_env_isolation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, scenario: str
) -> None:
    """Prova lifecycle real do launcher MCP de produção e isolamento de env não-MCP (Onda 2A).

    Não executa agente LLM/OpenCode real (escopo da Onda 5).
    """
    seeded = _seed_single_authorized_envelope(tmp_path, mission_id=f"msn_{scenario}")
    repo: CockpitRepository = seeded["repo"]
    project = seeded["project"]
    pkg = seeded["pkg"]
    env = seeded["env"]

    live_procs: list[subprocess.Popen[bytes]] = []
    captured_tokens: list[str] = []
    rpc_verified: list[bool] = []
    real_launcher = mission_executor_mod.launch_execution_mcp_server

    def _spy_prod_launcher(
        mcp_env: dict[str, str], *, cwd: Path | None = None
    ) -> subprocess.Popen[bytes]:
        captured_tokens.append(mcp_env["COCKPIT_MCP_TOKEN"])
        proc = real_launcher(mcp_env, cwd=cwd)
        live_procs.append(proc)
        return proc

    monkeypatch.setattr(mission_executor_mod, "launch_execution_mcp_server", _spy_prod_launcher)

    def _harness_runner(
        config: AppContainerConfig,
        python_args: Sequence[str],
        *,
        working_subdir: str | None = None,
        pre_execution_hook: Callable[[Path], None] | None = None,
        post_execution_hook: Callable[[Path, AppContainerResult], None] | None = None,
    ) -> AppContainerResult:
        proc = live_procs[-1]
        assert proc.poll() is None, "Servidor MCP morreu antes do harness_runner"

        rpc_payload = _mcp_stdio_rpc_call(proc, project.id, env.id, f"req_live_{scenario}")
        assert rpc_payload["allowed"] is True, rpc_payload
        assert rpc_payload["data"]["package"]["id"] == pkg.id
        rpc_verified.append(True)

        # Subprocesso não-MCP real usando o builder de produção (_build_minimal_env + sanitize_non_mcp_env)
        assert "COCKPIT_MCP_TOKEN" not in os.environ
        dirty_host_env = dict(os.environ)
        dirty_host_env["COCKPIT_MCP_TOKEN"] = "token_vazado_simulado"
        non_mcp_env = _build_minimal_env(dirty_host_env, tmp_path / f"xdg_{scenario}")
        assert "COCKPIT_MCP_TOKEN" not in non_mcp_env
        sub = subprocess.run(
            [
                sys.executable,
                "-c",
                "import os; print('HAS' if 'COCKPIT_MCP_TOKEN' in os.environ else 'ABSENT')",
            ],
            env=non_mcp_env,
            capture_output=True,
            text=True,
            check=True,
        )
        assert sub.stdout.strip() == "ABSENT"

        if scenario == "exception":
            raise RuntimeError(f"boom_live {captured_tokens[-1]}")

        work_dir = tmp_path / f"sb_{scenario}"
        if work_dir.exists():
            shutil.rmtree(work_dir)
        cwd = work_dir / (working_subdir or "cwd")
        work_dir.mkdir(parents=True, exist_ok=True)
        if pre_execution_hook:
            pre_execution_hook(cwd)
        if scenario == "normal":
            (cwd / "src" / "app.py").write_text("print('v2')\n", encoding="utf-8")

        res = AppContainerResult(
            exit_code=0 if scenario == "normal" else None,
            stdout="OK\n" if scenario == "normal" else "",
            stderr="",
            output_truncated=False,
            timed_out=(scenario == "timeout"),
            termination_state=(
                TerminationState.TERMINATION_CONFIRMED
                if scenario == "normal"
                else TerminationState.TIMED_OUT
            ),
            evidence=ExecutionEvidence(
                creation=PhaseStatus.VERIFIED,
                identity=PhaseStatus.VERIFIED,
                environment=PhaseStatus.VERIFIED,
                filesystem=PhaseStatus.VERIFIED,
                network=PhaseStatus.NOT_APPLICABLE,
                termination=(
                    TerminationState.TERMINATION_CONFIRMED
                    if scenario == "normal"
                    else TerminationState.TIMED_OUT
                ),
                cleanup=PhaseStatus.VERIFIED,
                capability_count=0,
                token_capability_count=0,
                token_is_app_container=True,
            ),
            cleanup_errors=(),
            profile_name="test",
            work_root=work_dir,
            cwd=cwd,
        )
        if post_execution_hook:
            post_execution_hook(cwd, res)
        return res

    svc = MissionExecutorService(repo, harness_runner=_harness_runner)
    rec = svc.execute_envelope(
        env.id,
        repo_root=seeded["repo_root"],
        appcontainer_config=AppContainerConfig(
            python_exe=tmp_path / "python.exe",
            sandbox_root=tmp_path / f"sb_root_{scenario}",
            timeout_seconds=15.0,
            active_process_limit=4,
            job_memory_limit_bytes=256 * 1024 * 1024,
        ),
        python_args=["-c", "pass"],
        enable_mcp=True,
    )

    assert rpc_verified == [True], f"RPC stdio ao vivo falhou: {rec.error_message}"
    if scenario == "normal":
        assert rec.final_status == MissionEnvelopeStatus.COMPLETED, rec.error_message
        assert rec.primary_cleanup_status == "verified"
    else:
        assert rec.final_status == MissionEnvelopeStatus.INTERRUPTED

    proc = live_procs[-1]
    assert proc.poll() is not None, "finally do MissionExecutor deve encerrar e aguardar o servidor"
    assert "COCKPIT_MCP_TOKEN" not in os.environ

    ga = create_governed_access_layer(seeded["db_path"], require_execution_bound=True)
    after = ga.get_compiled_context(
        raw_token=captured_tokens[-1],
        project_id=project.id,
        envelope_id=env.id,
        request_id=f"req_after_{scenario}",
    )
    assert after.allowed is False and after.reason_code == "authentication_failed"


def test_wave2a_mcp_shutdown_failure_sets_primary_cleanup_failed_and_revokes_token(
    tmp_path: Path,
) -> None:
    """Falha no encerramento do processo MCP não é silenciada: persiste primary_cleanup_status='failed' e revoga token."""
    seeded = _seed_single_authorized_envelope(tmp_path, mission_id="msn_cleanup_fail")
    repo: CockpitRepository = seeded["repo"]
    project = seeded["project"]
    env = seeded["env"]
    captured_tokens: list[str] = []

    class _StubbornProc:
        stdin = None
        stdout = None
        stderr = None

        def poll(self) -> int | None:
            return None

        def terminate(self) -> None:
            raise OSError("falha simulada no terminate")

        def wait(self, timeout: float | None = None) -> int:
            raise AssertionError("wait não deveria ser chamado após terminate falhar")

    def _spawn_stubborn(mcp_env: dict[str, str]) -> _StubbornProc:
        captured_tokens.append(mcp_env["COCKPIT_MCP_TOKEN"])
        return _StubbornProc()

    def _harness_ok(
        config: AppContainerConfig,
        python_args: Sequence[str],
        *,
        working_subdir: str | None = None,
        pre_execution_hook: Callable[[Path], None] | None = None,
        post_execution_hook: Callable[[Path, AppContainerResult], None] | None = None,
    ) -> AppContainerResult:
        work_dir = tmp_path / "sb_cleanup_fail"
        if work_dir.exists():
            shutil.rmtree(work_dir)
        cwd = work_dir / (working_subdir or "cwd")
        work_dir.mkdir(parents=True, exist_ok=True)
        if pre_execution_hook:
            pre_execution_hook(cwd)
        (cwd / "src" / "app.py").write_text("print('v2')\n", encoding="utf-8")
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
                token_capability_count=0,
                token_is_app_container=True,
            ),
            cleanup_errors=(),
            profile_name="test",
            work_root=work_dir,
            cwd=cwd,
        )
        if post_execution_hook:
            post_execution_hook(cwd, res)
        return res

    svc = MissionExecutorService(repo, harness_runner=_harness_ok)
    rec = svc.execute_envelope(
        env.id,
        repo_root=seeded["repo_root"],
        appcontainer_config=AppContainerConfig(
            python_exe=tmp_path / "python.exe",
            sandbox_root=tmp_path / "sb_root_cleanup_fail",
            timeout_seconds=15.0,
            active_process_limit=4,
            job_memory_limit_bytes=256 * 1024 * 1024,
        ),
        python_args=["-c", "pass"],
        mcp_session_runner=_spawn_stubborn,
    )

    assert rec.final_status == MissionEnvelopeStatus.INTERRUPTED
    assert rec.primary_cleanup_status == "failed"
    assert "Cleanup MCP falhou" in rec.error_message
    persisted = repo.get_mission_execution(rec.id)
    assert persisted is not None
    assert persisted.primary_cleanup_status == "failed"

    ga = create_governed_access_layer(seeded["db_path"], require_execution_bound=True)
    after = ga.get_compiled_context(
        raw_token=captured_tokens[-1],
        project_id=project.id,
        envelope_id=env.id,
        request_id="req_after_cleanup_fail",
    )
    assert after.allowed is False and after.reason_code == "authentication_failed"


def test_wave2a_concurrent_reconciliation_same_db_same_project(tmp_path: Path) -> None:
    """Reconciliação no mesmo DB e mesmo projeto revoga apenas órfã e preserva ativa."""
    seeded = _seed_two_missions_dispatched(tmp_path / "same_db")
    db: Database = seeded["db"]
    db_path: Path = seeded["db_path"]
    repo: CockpitRepository = seeded["repo"]
    project: Project = seeded["project"]
    exec_orphan: MissionExecutionRecord = seeded["exec_a"]
    exec_active: MissionExecutionRecord = seeded["exec_b"]

    old_started_at = (datetime.now(UTC) - timedelta(minutes=10)).isoformat()
    with db.transaction() as conn:
        conn.execute(
            "UPDATE mission_executions SET started_at = ? WHERE id = ?;",
            (old_started_at, exec_orphan.id),
        )

    cs = CredentialStore(db)
    future = (datetime.now(UTC) + timedelta(minutes=10)).isoformat()
    tok_orphan, _ = cs.issue_credential(
        raw_token=CredentialStore.generate_opaque_token(),
        client_id_institutional="orphan",
        allowed_purposes=[AccessPurpose.PROJECT_BRIEF_READ.value],
        allowed_projects=[project.id],
        allowed_tools=["get_project_brief"],
        expires_at=future,
        grant_scope=GrantScope.EXECUTION_BOUND,
        mission_id="msn_a",
        envelope_id=seeded["env_a"].id,
        execution_id=exec_orphan.id,
    )
    tok_active, _ = cs.issue_credential(
        raw_token=CredentialStore.generate_opaque_token(),
        client_id_institutional="active",
        allowed_purposes=[AccessPurpose.PROJECT_BRIEF_READ.value],
        allowed_projects=[project.id],
        allowed_tools=["get_project_brief"],
        expires_at=future,
        grant_scope=GrantScope.EXECUTION_BOUND,
        mission_id="msn_b",
        envelope_id=seeded["env_b"].id,
        execution_id=exec_active.id,
    )

    reconciled = MissionExecutorService(repo).reconcile_abandoned_executions(
        project_id=project.id,
        min_age_seconds=60,
    )
    assert [r.id for r in reconciled] == [exec_orphan.id]

    refreshed_orphan = repo.get_mission_execution(exec_orphan.id)
    refreshed_active = repo.get_mission_execution(exec_active.id)
    assert refreshed_orphan is not None
    assert refreshed_orphan.final_status == MissionEnvelopeStatus.INTERRUPTED
    assert refreshed_orphan.finished_at is not None
    assert refreshed_active is not None
    assert refreshed_active.final_status == MissionEnvelopeStatus.DISPATCHED
    assert refreshed_active.finished_at is None

    async def _stdio_brief(token: str, req_id: str) -> dict[str, Any]:
        child_env = sanitize_non_mcp_env()
        child_env.update(
            {
                "COCKPIT_DB_PATH": str(db_path),
                "COCKPIT_MCP_TOKEN": token,
                "COCKPIT_MCP_REQUIRE_EXECUTION_BOUND": "1",
                "PYTHONPATH": str(ROOT / "src"),
            }
        )
        params = StdioServerParameters(
            command=sys.executable,
            args=["-m", "cockpit.mcp.server"],
            env=child_env,
            cwd=str(ROOT),
        )
        async with stdio_client(params) as (read, write), ClientSession(read, write) as ses:
            await ses.initialize()
            res = await ses.call_tool(
                "get_project_brief",
                {"project_id": project.id, "request_id": req_id},
            )
            return json.loads("".join(c.text for c in res.content if c.type == "text"))

    orphan_resp = asyncio.run(_stdio_brief(tok_orphan, "req_orphan_after"))
    active_resp = asyncio.run(_stdio_brief(tok_active, "req_active_after"))
    assert orphan_resp["allowed"] is False
    assert orphan_resp["reason_code"] == "authentication_failed"
    assert active_resp["allowed"] is True
