"""Testes da Onda 5.3b-1 — Continuidade pós-execução e vínculo criptográfico de retry."""

from __future__ import annotations

import hashlib
import json
import subprocess
import threading
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from cockpit.api.app import create_app
from cockpit.domain.enums import (
    ExternalCandidateType,
    LifecycleState,
    MissionEnvelopeStatus,
    PackageFormat,
    RouteType,
    ServiceStatus,
    StageStatus,
    ValidityState,
)
from cockpit.domain.models import (
    CommandSpec,
    Decision,
    ExternalContextCandidate,
    MissionEnvelope,
    MissionEnvelopeTransition,
    Package,
    Project,
    Stage,
)
from cockpit.domain.security import compute_content_hash
from cockpit.repositories._errors import ConcurrentModificationError
from cockpit.repositories.database import Database
from cockpit.repositories.store import CockpitRepository
from cockpit.services.agent_gateway import (
    AgentProposalRequest,
    AgentProposalResult,
    AgentProposalStatus,
)
from cockpit.services.agent_proposal import AgentProposalService
from cockpit.services.governance import GovernanceService
from cockpit.services.mission_envelope import (
    EnvelopeIntegrityError,
    EnvelopeStateError,
    EnvelopeValidationError,
    MissionEnvelopeService,
)


def _init_git_repo(repo_root: Path) -> str:
    repo_root.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init"], cwd=repo_root, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "ci@cockpit.local"], cwd=repo_root, check=True)
    subprocess.run(["git", "config", "user.name", "Cockpit CI"], cwd=repo_root, check=True)
    (repo_root / "src").mkdir(parents=True, exist_ok=True)
    (repo_root / "src" / "app.py").write_bytes(
        b"def compute_total(x: int) -> int:\n    return x + 1\n"
    )
    subprocess.run(["git", "add", "."], cwd=repo_root, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo_root, check=True, capture_output=True)
    return (
        subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=repo_root,
            check=True,
            capture_output=True,
            text=True,
        )
        .stdout.strip()
    )


def _create_approved_v2_package(
    repo: CockpitRepository,
    *,
    project: Project,
    stage: Stage,
    repo_root: Path,
    base_sha: str,
) -> Package:
    src_file = repo_root / "src" / "app.py"
    file_text = src_file.read_bytes().decode("utf-8")
    excerpt = "\n".join(file_text.splitlines()[0:2])
    cand = ExternalContextCandidate(
        candidate_id="ext_app_compute_total",
        entity_type=ExternalCandidateType.CODE_SYMBOL,
        locator="src/app.py:1-2",
        origin="ast_retriever",
        content=excerpt,
        estimated_tokens=16,
        content_hash=compute_content_hash(excerpt),
        commit_sha=base_sha,
        file_hash=compute_content_hash(file_text),
        validity_state=ValidityState.CURRENT,
    )
    gov = GovernanceService(repo)
    res = gov.approve_and_freeze_package(
        stage_id=stage.id,
        route=RouteType.FOCUS,
        budget_limit=800,
        rationale="Aprovação real v2 R5",
        actor="lead",
        external_candidates=(cand,),
        package_format=PackageFormat.V2,
    )
    assert res.status == ServiceStatus.OK and res.data is not None, res.message
    return res.data


def _seed_env(
    tmp_path: Path,
    *,
    with_v2_package: bool = True,
) -> tuple[
    Path,
    Path,
    Database,
    CockpitRepository,
    Project,
    Stage,
    Decision,
    Package | None,
    str,
]:
    repo_root = tmp_path / "repo"
    base_sha = _init_git_repo(repo_root)
    db_path = tmp_path / "wave5_3b.db"
    db = Database(db_path)
    repo = CockpitRepository(db)

    project = repo.create_project(
        Project(name="Wave53b", north_star="Continuidade governada", source_root=str(repo_root))
    )
    stage = repo.create_stage(
        Stage(
            project_id=project.id,
            title="5.3b",
            objective="Follow-up pós-execução e vínculo de retry",
            status=StageStatus.ACTIVE,
        )
    )
    dec = repo.create_decision(
        Decision(
            project_id=project.id,
            stage_id=stage.id,
            statement="Autorizar execução e follow-up",
            rationale="Mandato validado",
            author="lead",
            lifecycle_state=LifecycleState.APPROVED,
        )
    )
    pkg = (
        _create_approved_v2_package(
            repo, project=project, stage=stage, repo_root=repo_root, base_sha=base_sha
        )
        if with_v2_package
        else None
    )
    return repo_root, db_path, db, repo, project, stage, dec, pkg, base_sha


def _build_authorized_env(
    repo: CockpitRepository,
    *,
    project: Project,
    dec: Decision,
    base_sha: str,
    pkg: Package | None = None,
    mission_id: str | None = None,
) -> MissionEnvelope:
    svc = MissionEnvelopeService(repo)
    env = svc.create_envelope(
        project_id=project.id,
        goal_id="goal_53b",
        mission_id=mission_id,
        base_ref=base_sha,
        objective="Corrigir compute_total",
        package_id=pkg.id if pkg is not None else None,
        context_hash=pkg.content_hash if pkg is not None else "",
        decision_ids=[dec.id],
        allowed_read_paths=["src"],
        allowed_write_paths=["src"],
        allowed_commands=[CommandSpec(executable="python", argv=["-c", "pass"])],
        acceptance_criteria=["Testes passam"],
        execution_policy_id="local_only",
    )
    env = svc.validate_envelope(env.id, actor="validator")
    return svc.authorize_envelope(
        env.id,
        authorized_by="lead",
        authorization_ref=dec.id,
        reason="Autorizado para teste",
    )


class _StubProposalAdapter:
    adapter_name = "stub_53b_adapter"

    def __init__(
        self,
        *,
        on_call: Any = None,
        raise_exc: Exception | None = None,
    ) -> None:
        self.calls: list[AgentProposalRequest] = []
        self._lock = threading.Lock()
        self._on_call = on_call
        self._raise_exc = raise_exc

    def generate_proposal(self, request: AgentProposalRequest) -> AgentProposalResult:
        with self._lock:
            self.calls.append(request)
        if self._on_call is not None:
            self._on_call(request)
        if self._raise_exc is not None:
            raise self._raise_exc
        return AgentProposalResult(
            observable_repo_integrity_verified=True,
            status=AgentProposalStatus.PROPOSAL_READY,
            termination_state="termination_confirmed",
            exit_code=0,
            proposal_kind="patch_proposal",
            proposed_plan={"steps": ["apply fix"]},
            proposed_patch_summary="Ajusta compute_total",
            proposed_files=["src/app.py"],
            adapter_name=self.adapter_name,
            model=request.model,
            request_hash=compute_content_hash(request.model_dump(mode="json")),
            output_hash="b" * 64,
            started_at="2026-12-27T19:00:00+00:00",
            finished_at="2026-12-27T19:00:01+00:00",
        )


def test_legacy_envelope_hash_and_sqlite_roundtrip_without_retry_key(tmp_path: Path) -> None:
    _repo_root, db_path, db, repo, project, _stage, dec, _pkg, base_sha = _seed_env(
        tmp_path, with_v2_package=False
    )
    env = _build_authorized_env(repo, project=project, dec=dec, base_sha=base_sha)

    payload = env.contract_payload()
    assert "retry_context_sha256" not in payload
    assert env.retry_context_sha256 is None

    expected_legacy_payload = {
        "id": env.id,
        "mission_id": env.mission_id,
        "envelope_version": 1,
        "supersedes_envelope_id": None,
        "goal_id": "goal_53b",
        "project_id": project.id,
        "base_ref": base_sha,
        "objective": "Corrigir compute_total",
        "package_id": None,
        "context_hash": "",
        "decision_ids": [dec.id],
        "check_rule_refs": [],
        "assumptions": [],
        "planning_verdict": "valid",
        "knowledge_refs": [],
        "allowed_read_paths": ["src"],
        "allowed_write_paths": ["src"],
        "forbidden_paths": [],
        "allowed_commands": [cmd.model_dump() for cmd in env.allowed_commands],
        "resource_budget": {},
        "retry_budget": 0,
        "acceptance_criteria": ["Testes passam"],
        "required_checks": [],
        "expected_evidence": [],
        "stop_conditions": [],
        "execution_policy_id": "local_only",
        "replan_rationale": None,
        "prior_verification_ref": None,
    }
    assert payload == expected_legacy_payload
    assert env.compute_envelope_hash() == compute_content_hash(expected_legacy_payload)

    # Verifica leitura de registro legado em contract_json sem a chave retry_context_sha256
    with db.connect() as conn:
        raw_contract = conn.execute(
            "SELECT contract_json FROM mission_envelopes WHERE id = ?", (env.id,)
        ).fetchone()["contract_json"]
    assert "retry_context_sha256" not in json.loads(raw_contract)

    reopened_repo = CockpitRepository(Database(db_path))
    reloaded = reopened_repo.get_mission_envelope(env.id)
    assert reloaded is not None
    assert reloaded.retry_context_sha256 is None
    assert reloaded.verify_integrity() is True


def test_retry_context_sha256_strict_validation_and_extra_forbid() -> None:
    base_kwargs: dict[str, Any] = {
        "goal_id": "g1",
        "project_id": "prj_1",
        "base_ref": "a" * 40,
        "objective": "Obj",
    }
    for bad_val in (
        True,
        False,
        123,
        "",
        "   ",
        "A" * 64,
        "a" * 63,
        "a" * 65,
        "g" * 64,
        ("a" * 64) + "\n",
    ):
        with pytest.raises(ValidationError):
            MissionEnvelope(**base_kwargs, retry_context_sha256=bad_val)

    with pytest.raises(ValidationError):
        MissionEnvelope(**base_kwargs, unknown_field="nope")

    valid = MissionEnvelope(**base_kwargs, retry_context_sha256="0123456789abcdef" * 4)
    assert valid.retry_context_sha256 == "0123456789abcdef" * 4
    assert "retry_context_sha256" in valid.contract_payload()


def test_followup_persistence_across_db_reopen_and_r5_package_linkage(tmp_path: Path) -> None:
    _repo_root, db_path, _db, repo, project, _stage, dec, pkg, base_sha = _seed_env(
        tmp_path, with_v2_package=True
    )
    assert pkg is not None
    svc = MissionEnvelopeService(repo)
    env1 = _build_authorized_env(repo, project=project, dec=dec, base_sha=base_sha, pkg=pkg)
    env1 = svc.transition_status(
        env1.id, MissionEnvelopeStatus.DISPATCHED, actor="exec", reason="Disparado"
    )
    env1 = svc.transition_status(
        env1.id, MissionEnvelopeStatus.INTERRUPTED, actor="exec", reason="Falhou"
    )

    retry_ctx = "# Retry Context\nFAILURE_DELTA: ajustar compute_total"
    retry_sha = hashlib.sha256(retry_ctx.encode("utf-8")).hexdigest()
    env2 = svc.create_followup_envelope(
        env1.id,
        actor="self_correction",
        replan_rationale="Retry após falha isolada",
        prior_verification_ref="ver_1",
        retry_context_sha256=retry_sha,
    )
    env2 = svc.validate_envelope(env2.id, actor="validator")
    env2 = svc.authorize_envelope(env2.id, authorized_by="lead", authorization_ref=dec.id)

    items_before = repo.list_package_items(pkg.id)
    del repo

    reopened_repo = CockpitRepository(Database(db_path))
    reloaded_env2 = reopened_repo.get_mission_envelope(env2.id)
    assert reloaded_env2 is not None
    assert reloaded_env2.retry_context_sha256 == retry_sha
    assert reloaded_env2.supersedes_envelope_id == env1.id
    assert reloaded_env2.prior_verification_ref == "ver_1"
    assert reloaded_env2.envelope_version == 2
    assert reloaded_env2.package_id == pkg.id
    assert reloaded_env2.context_hash == pkg.content_hash
    assert reloaded_env2.verify_integrity() is True
    assert reopened_repo.list_package_items(pkg.id) == items_before


@pytest.mark.parametrize(
    "terminal_status",
    [MissionEnvelopeStatus.COMPLETED, MissionEnvelopeStatus.INTERRUPTED],
)
def test_followup_from_completed_or_interrupted_preserves_terminal_immutability(
    tmp_path: Path,
    terminal_status: MissionEnvelopeStatus,
) -> None:
    _repo_root, _db_path, _db, repo, project, _stage, dec, pkg, base_sha = _seed_env(
        tmp_path, with_v2_package=True
    )
    svc = MissionEnvelopeService(repo)
    env1 = _build_authorized_env(repo, project=project, dec=dec, base_sha=base_sha, pkg=pkg)
    env1 = svc.transition_status(
        env1.id, MissionEnvelopeStatus.DISPATCHED, actor="exec", reason="Disparado"
    )
    env1 = svc.transition_status(env1.id, terminal_status, actor="exec", reason="Finalizado")

    retry_sha = hashlib.sha256(b"retry ctx").hexdigest()
    env2 = svc.create_followup_envelope(
        env1.id,
        actor="orchestrator",
        replan_rationale="Continuar missão",
        prior_verification_ref="ev_prior_1",
        retry_context_sha256=retry_sha,
    )

    refetched_src = repo.get_mission_envelope(env1.id)
    assert refetched_src is not None
    assert refetched_src.status == terminal_status
    assert refetched_src.updated_at == env1.updated_at

    assert env2.status == MissionEnvelopeStatus.DRAFT
    assert env2.authorized_by is None
    assert env2.authorized_at is None
    assert env2.authorization_ref is None
    assert env2.retry_budget == 0
    assert env2.envelope_version == env1.envelope_version + 1
    assert env2.supersedes_envelope_id == env1.id
    assert env2.retry_context_sha256 == retry_sha


def test_repository_followup_defense_in_depth_rejects_invalid_inputs(tmp_path: Path) -> None:
    _repo_root, _db_path, _db, repo, project, _stage, dec, _pkg, base_sha = _seed_env(
        tmp_path, with_v2_package=False
    )
    svc = MissionEnvelopeService(repo)
    env1 = _build_authorized_env(repo, project=project, dec=dec, base_sha=base_sha)
    env1 = svc.transition_status(
        env1.id, MissionEnvelopeStatus.DISPATCHED, actor="exec", reason="Disparado"
    )
    env1 = svc.transition_status(
        env1.id, MissionEnvelopeStatus.INTERRUPTED, actor="exec", reason="Falhou"
    )

    def _valid_child(**overrides: Any) -> MissionEnvelope:
        base: dict[str, Any] = {
            "mission_id": env1.mission_id,
            "envelope_version": env1.envelope_version + 1,
            "supersedes_envelope_id": env1.id,
            "goal_id": env1.goal_id,
            "project_id": env1.project_id,
            "base_ref": env1.base_ref,
            "objective": env1.objective,
            "prior_verification_ref": "ver_ok",
            "replan_rationale": "ok",
            "status": MissionEnvelopeStatus.DRAFT,
            "retry_budget": 0,
        }
        explicit_hash = overrides.pop("envelope_hash", None)
        base.update(overrides)
        child = MissionEnvelope.model_construct(**base)
        computed = child.compute_envelope_hash() if explicit_hash is None else explicit_hash
        return child.model_copy(update={"envelope_hash": computed})

    def _tr(child: MissionEnvelope, **overrides: Any) -> MissionEnvelopeTransition:
        base: dict[str, Any] = {
            "envelope_id": child.id,
            "from_status": None,
            "to_status": MissionEnvelopeStatus.DRAFT,
            "actor": "repo_test",
            "reason": "test",
        }
        base.update(overrides)
        return MissionEnvelopeTransition.model_construct(**base)

    # Origem esperada fora de COMPLETED/INTERRUPTED
    child_ok = _valid_child()
    with pytest.raises(ValueError):
        repo.create_followup_mission_envelope(
            source_envelope_id=env1.id,
            expected_source_status=MissionEnvelopeStatus.AUTHORIZED,
            new_envelope=child_ok,
            new_initial_transition=_tr(child_ok),
        )

    # Origem em status real diferente (AUTHORIZED)
    env_auth = _build_authorized_env(repo, project=project, dec=dec, base_sha=base_sha)
    with pytest.raises(ConcurrentModificationError):
        repo.create_followup_mission_envelope(
            source_envelope_id=env_auth.id,
            expected_source_status=MissionEnvelopeStatus.COMPLETED,
            new_envelope=_valid_child(
                mission_id=env_auth.mission_id,
                supersedes_envelope_id=env_auth.id,
            ),
            new_initial_transition=_tr(child_ok),
        )

    bad_cases = [
        _valid_child(mission_id="msn_wrong"),
        _valid_child(project_id="prj_wrong"),
        _valid_child(envelope_version=1),
        _valid_child(supersedes_envelope_id="env_wrong"),
        _valid_child(status=MissionEnvelopeStatus.AUTHORIZED),
        _valid_child(retry_budget=1),
        _valid_child(retry_budget=True),
        _valid_child(authorized_by="lead"),
        _valid_child(authorized_at="2026-12-27T00:00:00+00:00"),
        _valid_child(authorization_ref="dec_1"),
        _valid_child(prior_verification_ref="   "),
        _valid_child(prior_verification_ref=None),
        _valid_child(envelope_hash=""),
        _valid_child(envelope_hash="0" * 64),
    ]
    for bad_child in bad_cases:
        with pytest.raises(ValueError):
            repo.create_followup_mission_envelope(
                source_envelope_id=env1.id,
                expected_source_status=MissionEnvelopeStatus.INTERRUPTED,
                new_envelope=bad_child,
                new_initial_transition=_tr(bad_child),
            )

    bad_transitions = [
        _tr(child_ok, envelope_id="env_other"),
        _tr(child_ok, from_status=MissionEnvelopeStatus.INTERRUPTED),
        _tr(child_ok, to_status=MissionEnvelopeStatus.AUTHORIZED),
        _tr(child_ok, actor="   "),
    ]
    for bad_tr in bad_transitions:
        with pytest.raises(ValueError):
            repo.create_followup_mission_envelope(
                source_envelope_id=env1.id,
                expected_source_status=MissionEnvelopeStatus.INTERRUPTED,
                new_envelope=child_ok,
                new_initial_transition=bad_tr,
            )


def test_followup_fail_closed_and_concurrent_antifork_barrier(tmp_path: Path) -> None:
    _repo_root, _db_path, _db, repo, project, _stage, dec, _pkg, base_sha = _seed_env(
        tmp_path, with_v2_package=False
    )
    svc = MissionEnvelopeService(repo)

    # Origem inválida (DRAFT, VALIDATED, AUTHORIZED, DISPATCHED, SUPERSEDED)
    env_draft = svc.create_envelope(
        project_id=project.id,
        goal_id="g_inv",
        base_ref=base_sha,
        objective="Obj",
        decision_ids=[dec.id],
        allowed_read_paths=["src"],
        allowed_write_paths=["src"],
        acceptance_criteria=["ok"],
    )
    with pytest.raises(EnvelopeStateError):
        svc.create_followup_envelope(
            env_draft.id, actor="a", replan_rationale="r", prior_verification_ref="v"
        )
    env_val = svc.validate_envelope(env_draft.id, actor="val")
    with pytest.raises(EnvelopeStateError):
        svc.create_followup_envelope(
            env_val.id, actor="a", replan_rationale="r", prior_verification_ref="v"
        )
    env_sup = svc.replan_envelope(env_val.id, actor="a", replan_rationale="r")
    env_val_reloaded = repo.get_mission_envelope(env_val.id)
    assert env_val_reloaded is not None and env_val_reloaded.status == MissionEnvelopeStatus.SUPERSEDED
    with pytest.raises(EnvelopeStateError):
        svc.create_followup_envelope(
            env_val.id, actor="a", replan_rationale="r", prior_verification_ref="v"
        )
    env_auth = svc.authorize_envelope(
        svc.validate_envelope(env_sup.id, actor="val").id,
        authorized_by="lead",
        authorization_ref=dec.id,
    )
    with pytest.raises(EnvelopeStateError):
        svc.create_followup_envelope(
            env_auth.id, actor="a", replan_rationale="r", prior_verification_ref="v"
        )
    env_disp = svc.transition_status(
        env_auth.id, MissionEnvelopeStatus.DISPATCHED, actor="exec", reason="run"
    )
    with pytest.raises(EnvelopeStateError):
        svc.create_followup_envelope(
            env_disp.id, actor="a", replan_rationale="r", prior_verification_ref="v"
        )

    env_term = svc.transition_status(
        env_disp.id, MissionEnvelopeStatus.INTERRUPTED, actor="exec", reason="fail"
    )
    with pytest.raises(EnvelopeValidationError):
        svc.create_followup_envelope(
            env_term.id, actor="a", replan_rationale="r", prior_verification_ref="   "
        )
    with pytest.raises(EnvelopeValidationError):
        svc.create_followup_envelope(
            env_term.id, actor="a", replan_rationale="r", prior_verification_ref="v", retry_budget=1
        )
    with pytest.raises(EnvelopeValidationError):
        svc.create_followup_envelope(
            env_term.id,
            actor="a",
            replan_rationale="r",
            prior_verification_ref="v",
            retry_budget=True,  # type: ignore[arg-type]
        )

    # Concorrência anti-fork (2 threads com Barrier(2))
    barrier = threading.Barrier(2)
    results: list[MissionEnvelope] = []
    errors: list[Exception] = []
    res_lock = threading.Lock()

    def _worker(idx: int) -> None:
        barrier.wait()
        try:
            created = svc.create_followup_envelope(
                env_term.id,
                actor=f"worker_{idx}",
                replan_rationale=f"Followup {idx}",
                prior_verification_ref=f"ver_{idx}",
            )
            with res_lock:
                results.append(created)
        except Exception as exc:  # noqa: BLE001
            with res_lock:
                errors.append(exc)

    t1 = threading.Thread(target=_worker, args=(1,))
    t2 = threading.Thread(target=_worker, args=(2,))
    t1.start()
    t2.start()
    t1.join()
    t2.join()

    assert len(results) == 1
    assert len(errors) == 1
    assert isinstance(errors[0], ConcurrentModificationError)

    # 2º follow-up sequencial bloqueado
    with pytest.raises(ConcurrentModificationError):
        svc.create_followup_envelope(
            env_term.id, actor="a", replan_rationale="dup", prior_verification_ref="v_dup"
        )

    # Follow-up de versão antiga também bloqueado
    children = [
        e
        for e in repo.list_mission_envelopes(project.id)
        if e.mission_id == env_term.mission_id and e.supersedes_envelope_id == env_term.id
    ]
    assert len(children) == 1


def test_tampering_retry_context_sha256_after_authorization_fails_integrity(tmp_path: Path) -> None:
    _repo_root, _db_path, db, repo, project, _stage, dec, pkg, base_sha = _seed_env(
        tmp_path, with_v2_package=True
    )
    svc = MissionEnvelopeService(repo)
    env1 = _build_authorized_env(repo, project=project, dec=dec, base_sha=base_sha, pkg=pkg)
    env1 = svc.transition_status(
        env1.id, MissionEnvelopeStatus.DISPATCHED, actor="exec", reason="run"
    )
    env1 = svc.transition_status(
        env1.id, MissionEnvelopeStatus.INTERRUPTED, actor="exec", reason="fail"
    )

    ctx_text = "Contexto de retry válido"
    ctx_sha = hashlib.sha256(ctx_text.encode("utf-8")).hexdigest()
    env2 = svc.create_followup_envelope(
        env1.id,
        actor="orch",
        replan_rationale="Retry",
        prior_verification_ref="ver_1",
        retry_context_sha256=ctx_sha,
    )
    env2 = svc.validate_envelope(env2.id, actor="val")
    env2 = svc.authorize_envelope(env2.id, authorized_by="lead", authorization_ref=dec.id)

    # Adulteração em memória
    tampered_copy = env2.model_copy(update={"retry_context_sha256": "f" * 64})
    assert tampered_copy.verify_integrity() is False

    # Adulteração no JSON persistido
    with db.immediate_transaction() as conn:
        row = conn.execute(
            "SELECT contract_json FROM mission_envelopes WHERE id = ?", (env2.id,)
        ).fetchone()
        data = json.loads(row["contract_json"])
        data["retry_context_sha256"] = "f" * 64
        conn.execute(
            "UPDATE mission_envelopes SET contract_json = ? WHERE id = ?",
            (json.dumps(data, sort_keys=True), env2.id),
        )

    reloaded = repo.get_mission_envelope(env2.id)
    assert reloaded is not None and reloaded.verify_integrity() is False

    proposal_svc = AgentProposalService(
        repo, _StubProposalAdapter(), allow_unverified_test_adapter=True
    )
    with pytest.raises(EnvelopeIntegrityError):
        proposal_svc.generate_and_evaluate_proposal(
            env2.id, model="local-model", compiled_context=ctx_text
        )


def test_retry_envelope_single_use_concurrent_and_exception_release(tmp_path: Path) -> None:
    _repo_root, _db_path, _db, repo, project, _stage, dec, pkg, base_sha = _seed_env(
        tmp_path, with_v2_package=True
    )
    svc = MissionEnvelopeService(repo)
    env1 = _build_authorized_env(repo, project=project, dec=dec, base_sha=base_sha, pkg=pkg)
    env1 = svc.transition_status(
        env1.id, MissionEnvelopeStatus.DISPATCHED, actor="exec", reason="run"
    )
    env1 = svc.transition_status(
        env1.id, MissionEnvelopeStatus.INTERRUPTED, actor="exec", reason="fail"
    )

    retry_ctx = "Contexto selado de retry único"
    retry_sha = hashlib.sha256(retry_ctx.encode("utf-8")).hexdigest()
    env2 = svc.create_followup_envelope(
        env1.id,
        actor="orch",
        replan_rationale="Retry único",
        prior_verification_ref="ver_1",
        retry_context_sha256=retry_sha,
    )
    env2 = svc.validate_envelope(env2.id, actor="val")
    env2 = svc.authorize_envelope(env2.id, authorized_by="lead", authorization_ref=dec.id)

    entered_adapter = threading.Event()
    release_adapter = threading.Event()

    def _blocking_call(_req: AgentProposalRequest) -> None:
        entered_adapter.set()
        assert release_adapter.wait(timeout=5.0)

    adapter = _StubProposalAdapter(on_call=_blocking_call)
    prop_svc = AgentProposalService(repo, adapter, allow_unverified_test_adapter=True)

    results: list[Any] = []
    errors: list[Exception] = []
    lock = threading.Lock()

    def _first() -> None:
        try:
            res = prop_svc.generate_and_evaluate_proposal(
                env2.id, model="local-model", compiled_context=retry_ctx
            )
            with lock:
                results.append(res)
        except Exception as exc:  # noqa: BLE001
            with lock:
                errors.append(exc)

    def _second() -> None:
        assert entered_adapter.wait(timeout=5.0)
        try:
            res = prop_svc.generate_and_evaluate_proposal(
                env2.id, model="local-model", compiled_context=retry_ctx
            )
            with lock:
                results.append(res)
        except Exception as exc:  # noqa: BLE001
            with lock:
                errors.append(exc)
        finally:
            release_adapter.set()

    t1 = threading.Thread(target=_first)
    t2 = threading.Thread(target=_second)
    t1.start()
    t2.start()
    t1.join()
    t2.join()

    assert len(adapter.calls) == 1
    assert len(results) == 1
    assert len(errors) == 1
    assert isinstance(errors[0], EnvelopeStateError)
    attempts = repo.list_proposal_attempts(project.id, envelope_id=env2.id)
    assert len(attempts) == 1

    # 3ª chamada sequencial pós-término também falha via consulta persistida
    with pytest.raises(EnvelopeStateError):
        prop_svc.generate_and_evaluate_proposal(
            env2.id, model="local-model", compiled_context=retry_ctx
        )
    assert len(adapter.calls) == 1

    # Liberação da reserva em caso de exceção antes da persistência
    env_exc_src = _build_authorized_env(repo, project=project, dec=dec, base_sha=base_sha, pkg=pkg)
    env_exc_src = svc.transition_status(
        env_exc_src.id, MissionEnvelopeStatus.DISPATCHED, actor="exec", reason="run"
    )
    env_exc_src = svc.transition_status(
        env_exc_src.id, MissionEnvelopeStatus.INTERRUPTED, actor="exec", reason="fail"
    )
    env_exc = svc.create_followup_envelope(
        env_exc_src.id,
        actor="orch",
        replan_rationale="Testa liberação",
        prior_verification_ref="ver_exc",
        retry_context_sha256=retry_sha,
    )
    env_exc = svc.authorize_envelope(
        svc.validate_envelope(env_exc.id, actor="val").id,
        authorized_by="lead",
        authorization_ref=dec.id,
    )

    failing_prop_svc = AgentProposalService(
        repo,
        _StubProposalAdapter(raise_exc=RuntimeError("boom")),
        allow_unverified_test_adapter=True,
    )
    res_fail = failing_prop_svc.generate_and_evaluate_proposal(
        env_exc.id, model="local-model", compiled_context=retry_ctx
    )
    assert res_fail.proposal_valid is False

    # Como houve persistência da tentativa falha, nova chamada é barrada por consulta persistida (não por lock preso)
    with pytest.raises(EnvelopeStateError, match="consumido"):
        failing_prop_svc.generate_and_evaluate_proposal(
            env_exc.id, model="local-model", compiled_context=retry_ctx
        )


def test_http_propose_route_enforces_retry_guards_and_legacy_compat(tmp_path: Path) -> None:
    _repo_root, db_path, _db, repo, project, _stage, dec, pkg, base_sha = _seed_env(
        tmp_path, with_v2_package=True
    )
    svc = MissionEnvelopeService(repo)
    env1 = _build_authorized_env(repo, project=project, dec=dec, base_sha=base_sha, pkg=pkg)
    env1 = svc.transition_status(
        env1.id, MissionEnvelopeStatus.DISPATCHED, actor="exec", reason="run"
    )
    env1 = svc.transition_status(
        env1.id, MissionEnvelopeStatus.INTERRUPTED, actor="exec", reason="fail"
    )

    retry_ctx = "Contexto HTTP de retry"
    retry_sha = hashlib.sha256(retry_ctx.encode("utf-8")).hexdigest()
    env_retry = svc.create_followup_envelope(
        env1.id,
        actor="orch",
        replan_rationale="Retry HTTP",
        prior_verification_ref="ver_http",
        retry_context_sha256=retry_sha,
    )

    # Envelope legado (retry_context_sha256=None)
    env_legacy = _build_authorized_env(repo, project=project, dec=dec, base_sha=base_sha, pkg=pkg)

    app = create_app(db_path=str(db_path))
    app.state.agent_adapter = _StubProposalAdapter()
    app.state.allow_unverified_test_adapter = True
    client = TestClient(app)

    code = app.state.session_manager.initial_bootstrap_code
    assert code is not None
    login = client.get(f"/?bootstrap={code}", follow_redirects=False)
    assert login.status_code == 303

    # DRAFT -> 409 (EnvelopeStateError)
    r_draft = client.post(
        f"/api/envelopes/{env_retry.id}/propose",
        json={"model": "local-model", "compiled_context": retry_ctx},
    )
    assert r_draft.status_code == 409

    # VALIDATED -> 409 (EnvelopeStateError, retry exige AUTHORIZED)
    svc.validate_envelope(env_retry.id, actor="val")
    r_val = client.post(
        f"/api/envelopes/{env_retry.id}/propose",
        json={"model": "local-model", "compiled_context": retry_ctx},
    )
    assert r_val.status_code == 409

    svc.authorize_envelope(env_retry.id, authorized_by="lead", authorization_ref=dec.id)

    # compiled_context ausente -> 409 (EnvelopeIntegrityError)
    r_missing = client.post(
        f"/api/envelopes/{env_retry.id}/propose",
        json={"model": "local-model"},
    )
    assert r_missing.status_code == 409

    # compiled_context adulterado -> 409 (EnvelopeIntegrityError)
    r_tampered = client.post(
        f"/api/envelopes/{env_retry.id}/propose",
        json={"model": "local-model", "compiled_context": "adulterado"},
    )
    assert r_tampered.status_code == 409

    # compiled_context válido -> 200
    r_ok = client.post(
        f"/api/envelopes/{env_retry.id}/propose",
        json={"model": "local-model", "compiled_context": retry_ctx},
    )
    assert r_ok.status_code == 200
    assert r_ok.json()["context_hash"] == compute_content_hash(retry_ctx)

    # 2ª chamada no mesmo envelope de retry -> 409 (EnvelopeStateError)
    r_reuse = client.post(
        f"/api/envelopes/{env_retry.id}/propose",
        json={"model": "local-model", "compiled_context": retry_ctx},
    )
    assert r_reuse.status_code == 409

    # Envelope legado (retry_context_sha256=None) continua aceito -> 200
    r_legacy = client.post(
        f"/api/envelopes/{env_legacy.id}/propose",
        json={"model": "local-model"},
    )
    assert r_legacy.status_code == 200


def test_retry_envelope_pre_persistence_exception_releases_inflight_lock(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from cockpit.services.agent_proposal import _RETRY_INFLIGHT_KEYS, _db_identity_key

    _repo_root, _db_path, _db, repo, project, _stage, dec, pkg, base_sha = _seed_env(
        tmp_path, with_v2_package=True
    )
    svc = MissionEnvelopeService(repo)
    env1 = _build_authorized_env(repo, project=project, dec=dec, base_sha=base_sha, pkg=pkg)
    env1 = svc.transition_status(
        env1.id, MissionEnvelopeStatus.DISPATCHED, actor="exec", reason="run"
    )
    env1 = svc.transition_status(
        env1.id, MissionEnvelopeStatus.INTERRUPTED, actor="exec", reason="fail"
    )

    retry_ctx = "Contexto para teste de liberação pré-persistência"
    retry_sha = hashlib.sha256(retry_ctx.encode("utf-8")).hexdigest()
    env_pre = svc.create_followup_envelope(
        env1.id,
        actor="orch",
        replan_rationale="Testa exceção pré-persistência",
        prior_verification_ref="ver_pre",
        retry_context_sha256=retry_sha,
    )
    env_pre = svc.authorize_envelope(
        svc.validate_envelope(env_pre.id, actor="val").id,
        authorized_by="lead",
        authorization_ref=dec.id,
    )

    adapter = _StubProposalAdapter()
    prop_svc = AgentProposalService(repo, adapter, allow_unverified_test_adapter=True)
    db_key = _db_identity_key(repo.db)
    orig_execute = prop_svc._execute_proposal_attempt

    def _fail_before_persistence(**_kwargs: Any) -> Any:
        assert (db_key, env_pre.id) in _RETRY_INFLIGHT_KEYS
        raise RuntimeError("pre_persistence_boom")

    monkeypatch.setattr(prop_svc, "_execute_proposal_attempt", _fail_before_persistence)
    with pytest.raises(RuntimeError, match="pre_persistence_boom"):
        prop_svc.generate_and_evaluate_proposal(
            env_pre.id, model="local-model", compiled_context=retry_ctx
        )

    assert repo.list_proposal_attempts(project.id, envelope_id=env_pre.id) == []
    assert (db_key, env_pre.id) not in _RETRY_INFLIGHT_KEYS
    assert len(adapter.calls) == 0

    monkeypatch.setattr(prop_svc, "_execute_proposal_attempt", orig_execute)
    result = prop_svc.generate_and_evaluate_proposal(
        env_pre.id, model="local-model", compiled_context=retry_ctx
    )
    assert result.proposal_valid is True
    assert result.intervention_reason is None
    assert len(repo.list_proposal_attempts(project.id, envelope_id=env_pre.id)) == 1
    assert (db_key, env_pre.id) not in _RETRY_INFLIGHT_KEYS

    with pytest.raises(EnvelopeStateError):
        prop_svc.generate_and_evaluate_proposal(
            env_pre.id, model="local-model", compiled_context=retry_ctx
        )
