"""Harness de validação offline determinística do Context Engine v2 (Fase 4.4, fora da TCB)."""

from __future__ import annotations

import ast
import subprocess
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict

from cockpit.access.audit import AuditStore
from cockpit.access.credentials import CredentialStore
from cockpit.access.governed_access import GovernedAccessLayer
from cockpit.access.models import AccessPurpose
from cockpit.domain.enums import (
    ContextItemType,
    ExternalCandidateType,
    FailureClass,
    LifecycleState,
    PointerResolutionStatus,
    ReasonCode,
    RecommendedContextAction,
    RouteType,
    SelectionDecision,
    ServiceStatus,
    ValidityState,
    VerificationState,
)
from cockpit.domain.models import (
    ContextItem,
    Decision,
    ExternalContextCandidate,
    FailureDeltaRecord,
    Project,
    RecoverablePointer,
    Skill,
    Stage,
)
from cockpit.domain.security import compute_content_hash, detect_secrets
from cockpit.repositories.database import Database
from cockpit.repositories.store import CockpitRepository
from cockpit.retrieval.ast_retriever import (
    RetrievalLimits,
    RetrievalScope,
    resolve_head_commit_sha,
    retrieve_python_ast_context,
)
from cockpit.retrieval.pointer_resolver import resolve_external_pointer
from cockpit.retrieval.task_signals import TaskSignals
from cockpit.services.agent_proposal import ResolutionKind
from cockpit.services.compiler import ContextCompiler
from cockpit.services.failure_delta import (
    build_failure_delta,
    to_external_candidate,
    validate_prunable_candidates,
)
from cockpit.services.governance import GovernanceService
from cockpit.services.mission_envelope import MissionEnvelopeService
from cockpit.services.observability_correlation import (
    AttemptOutcomeStatus,
    ProposalAttemptRecord,
)
from cockpit.services.workspace_isolation import _is_tcb_path

# Marcador exato que encerra o Bloco 1 (Prefixo Estável) antes do Bloco 2 (Dinâmico)
BLOCO_1_END_MARKER = "\n## Resumo Narrativo\n"

# Referência v1 gerada literalmente em 5dfd60a30617b937bfc7933513f8a65d02d8fafe
V1_REF_HASH = "sha256:7eeb7456b7b16fa8145281eae0021de9de44f9cd213d6bd137618bc6338197bc"
V1_REF_MARKDOWN = (
    "# Pacote de Contexto — V1 Ref Project\n\n"
    "- **Estrela Norte:** Estabilidade byte-a-byte\n"
    "- **Etapa:** Stage V1 (`stg_v1ref`)\n"
    "- **Objetivo:** Validar v1\n"
    "- **Rota:** `focus`\n"
    "- **Orçamento:** 181 / 4000 tokens (`chars-div-4-v1`, `estimated`)\n"
    "- **Hash:** `sha256:7eeb7456b7b16fa8145281eae0021de9de44f9cd213d6bd137618bc6338197bc`\n\n"
    "## Critérios de Pronto da Etapa\n"
    "- Passar testes\n\n"
    "## Restrições (Contexto Negativo)\n"
    '- **Sem rede** (`ctx_con`): {"rule": "offline"}\n\n'
    "## Fatos Rígidos (Preservados sem paráfrase)\n"
    "### Schema (`ctx_hf`)\n"
    "```json\n"
    "{\n"
    '  "fact": "user_version=23"\n'
    "}\n"
    "```\n\n"
    "## Decisões Aprovadas\n"
    "- **Manter determinismo** (`dec_v1`) — *Justificativa:* Auditoria\n\n"
    "## Resumo Narrativo\n"
    "### Resumo (`ctx_nar`)\n"
    "Contexto narrativo v1.\n"
)

EPISTEMIC_DISCLAIMER = (
    "Validação offline determinística em fixtures temporárias e SQLite local. "
    "Não comprova economia real de tokens, latência ou prompt caching com provedor "
    "(condicionados à Onda 5 e ao protocolo controlado H1)."
)


class Scenario1Report(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    v1_byte_identical: bool
    v1_hash_match: bool
    v1_markdown_match: bool
    prefix_stability_ratio: float
    prefix_variants_tested: int
    negative_control_prefix_changed: bool


class Scenario2Report(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    expected_files: tuple[str, ...]
    obtained_files: tuple[str, ...]
    false_positives: tuple[str, ...]
    false_negatives: tuple[str, ...]
    structural_precision: float
    structural_recall: float
    forbidden_leaked: int
    secrets_leaked: int
    all_untrusted: bool


class Scenario3Report(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    mandatory_retention_ratio: float
    institutional_pointer_count: int
    institutional_pointer_coverage: float
    forged_id_denied: bool
    external_pointer_count: int
    external_component_coverage: float
    external_stale_no_content: bool
    external_forbidden_denied: bool
    external_e2e_supported: bool
    external_e2e_gap_reason: str


class Scenario4Report(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    context_missing_matched: bool
    request_human_decision_governed: bool
    stop_mission_governed: bool
    commit_equal_unknown: bool
    commit_divergent_stale: bool
    sufficient_budget_included: bool
    tight_budget_over_budget: bool
    stale_excluded_integrity: bool
    anti_prune_accepts_code: bool
    anti_prune_blocks_protected: bool


class OfflineValidationReport(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    epistemic_disclaimer: str
    scenario_1: Scenario1Report
    scenario_2: Scenario2Report
    scenario_3: Scenario3Report
    scenario_4: Scenario4Report
    security_violations: int
    tcb_violations: int

    def to_dict(self) -> dict[str, Any]:
        return self.model_dump(mode="json")


def _extract_bloco_1_prefix(markdown_render: str) -> str:
    if BLOCO_1_END_MARKER not in markdown_render:
        raise ValueError("Marcador de encerramento do Bloco 1 não encontrado no Markdown.")
    return markdown_render.split(BLOCO_1_END_MARKER, 1)[0]


def _run_scenario_1_v1_and_prefix(work_dir: Path) -> Scenario1Report:
    # 1A: igualdade byte-a-byte com referência de 5dfd60a
    repo_v1 = CockpitRepository(Database(work_dir / "s1_v1.db"))
    p_v1 = repo_v1.create_project(
        Project(id="prj_v1ref", name="V1 Ref Project", north_star="Estabilidade byte-a-byte")
    )
    s_v1 = repo_v1.create_stage(
        Stage(
            id="stg_v1ref",
            project_id=p_v1.id,
            title="Stage V1",
            objective="Validar v1",
            scope=["src/app.py"],
            done_criteria=["Passar testes"],
        )
    )
    repo_v1.create_context_item(
        ContextItem(
            id="ctx_con",
            project_id=p_v1.id,
            stage_id=s_v1.id,
            item_type=ContextItemType.CONSTRAINT,
            title="Sem rede",
            payload={"rule": "offline"},
            lifecycle_state=LifecycleState.APPROVED,
            mandatory=True,
        )
    )
    repo_v1.create_context_item(
        ContextItem(
            id="ctx_hf",
            project_id=p_v1.id,
            stage_id=s_v1.id,
            item_type=ContextItemType.HARD_FACT,
            title="Schema",
            payload={"fact": "user_version=23"},
            lifecycle_state=LifecycleState.APPROVED,
            mandatory=False,
        )
    )
    repo_v1.create_context_item(
        ContextItem(
            id="ctx_nar",
            project_id=p_v1.id,
            stage_id=s_v1.id,
            item_type=ContextItemType.NARRATIVE_SUMMARY,
            title="Resumo",
            payload={"text": "Contexto narrativo v1."},
            lifecycle_state=LifecycleState.APPROVED,
            mandatory=False,
        )
    )
    repo_v1.create_decision(
        Decision(
            id="dec_v1",
            project_id=p_v1.id,
            stage_id=s_v1.id,
            statement="Manter determinismo",
            rationale="Auditoria",
            lifecycle_state=LifecycleState.APPROVED,
            verification_state=VerificationState.VERIFIED,
            approved_at="2026-12-26T16:00:00Z",
        )
    )
    res_v1 = ContextCompiler(repo_v1).compile_route(s_v1.id, RouteType.FOCUS, 4000)
    v1_hash_match = res_v1.content_hash == V1_REF_HASH
    v1_md_match = res_v1.markdown_render == V1_REF_MARKDOWN
    v1_byte_identical = v1_hash_match and v1_md_match

    # 1B: estabilidade do prefixo Bloco 1 variando apenas external_candidates
    ext_1 = ExternalContextCandidate(
        candidate_id="ast:e1",
        entity_type=ExternalCandidateType.CODE_SYMBOL,
        locator="src/mod.py:1-2#fn1",
        origin="ast_retriever",
        content="def fn1():\n    return 1",
        estimated_tokens=8,
        content_hash=compute_content_hash("def fn1():\n    return 1"),
        untrusted=True,
    )
    ext_2 = ExternalContextCandidate(
        candidate_id="ast:e2",
        entity_type=ExternalCandidateType.CODE_EXCERPT,
        locator="src/mod.py:4-6",
        origin="ast_retriever",
        content="def fn2():\n    return 2",
        estimated_tokens=8,
        content_hash=compute_content_hash("def fn2():\n    return 2"),
        untrusted=True,
    )
    fdelta_cand = to_external_candidate(
        FailureDeltaRecord(
            attempt_id="prp_s1",
            mission_id="msn_s1",
            envelope_id="env_s1",
            failure_class=FailureClass.VALIDATION_OR_VERIFICATION,
            recommended_action=RecommendedContextAction.INSPECT_EVIDENCE,
            provenance="attempt:prp_s1",
            created_at="2026-12-26T16:00:00Z",
        )
    )

    compiler_v1 = ContextCompiler(repo_v1)
    variants = [
        (ext_1,),
        (ext_1, ext_2),
        (ext_1, fdelta_cand),
    ]
    prefixes = [
        _extract_bloco_1_prefix(
            compiler_v1.compile_route(s_v1.id, RouteType.FOCUS, 4000, external_candidates=v).markdown_render
        )
        for v in variants
    ]
    baseline_prefix = prefixes[0]
    matches = sum(1 for p in prefixes if p == baseline_prefix)
    prefix_stability_ratio = matches / len(prefixes)

    # Controle negativo: alterar item institucional deve alterar o Bloco 1
    repo_neg = CockpitRepository(Database(work_dir / "s1_neg.db"))
    p_neg = repo_neg.create_project(
        Project(id="prj_v1ref", name="V1 Ref Project", north_star="Estabilidade byte-a-byte")
    )
    s_neg = repo_neg.create_stage(
        Stage(
            id="stg_v1ref",
            project_id=p_neg.id,
            title="Stage V1",
            objective="Validar v1",
            scope=["src/app.py"],
            done_criteria=["Passar testes"],
        )
    )
    repo_neg.create_context_item(
        ContextItem(
            id="ctx_con",
            project_id=p_neg.id,
            stage_id=s_neg.id,
            item_type=ContextItemType.CONSTRAINT,
            title="Sem rede (alterado)",
            payload={"rule": "offline"},
            lifecycle_state=LifecycleState.APPROVED,
            mandatory=True,
        )
    )
    repo_neg.create_context_item(
        ContextItem(
            id="ctx_hf",
            project_id=p_neg.id,
            stage_id=s_neg.id,
            item_type=ContextItemType.HARD_FACT,
            title="Schema",
            payload={"fact": "user_version=23"},
            lifecycle_state=LifecycleState.APPROVED,
            mandatory=False,
        )
    )
    repo_neg.create_context_item(
        ContextItem(
            id="ctx_nar",
            project_id=p_neg.id,
            stage_id=s_neg.id,
            item_type=ContextItemType.NARRATIVE_SUMMARY,
            title="Resumo",
            payload={"text": "Contexto narrativo v1."},
            lifecycle_state=LifecycleState.APPROVED,
            mandatory=False,
        )
    )
    repo_neg.create_decision(
        Decision(
            id="dec_v1",
            project_id=p_neg.id,
            stage_id=s_neg.id,
            statement="Manter determinismo",
            rationale="Auditoria",
            lifecycle_state=LifecycleState.APPROVED,
            verification_state=VerificationState.VERIFIED,
            approved_at="2026-12-26T16:00:00Z",
        )
    )
    neg_prefix = _extract_bloco_1_prefix(
        ContextCompiler(repo_neg)
        .compile_route(s_neg.id, RouteType.FOCUS, 4000, external_candidates=(ext_1,))
        .markdown_render
    )
    negative_control_prefix_changed = neg_prefix != baseline_prefix

    return Scenario1Report(
        v1_byte_identical=v1_byte_identical,
        v1_hash_match=v1_hash_match,
        v1_markdown_match=v1_md_match,
        prefix_stability_ratio=prefix_stability_ratio,
        prefix_variants_tested=len(variants),
        negative_control_prefix_changed=negative_control_prefix_changed,
    )


def _init_git_fixture_repo(repo_dir: Path) -> None:
    (repo_dir / "src" / "pkg").mkdir(parents=True)
    (repo_dir / "src" / "other").mkdir(parents=True)
    (repo_dir / "secrets_dir").mkdir(parents=True)

    (repo_dir / "src" / "pkg" / "__init__.py").write_text("", encoding="utf-8", newline="\n")
    (repo_dir / "src" / "pkg" / "calc.py").write_text(
        "def compute_total(x: int, y: int) -> int:\n    return x + y\n",
        encoding="utf-8",
        newline="\n",
    )
    (repo_dir / "src" / "pkg" / "service.py").write_text(
        "from pkg.calc import compute_total\n\n"
        "def run_calc(a: int, b: int) -> int:\n"
        "    return compute_total(a, b)\n",
        encoding="utf-8",
        newline="\n",
    )
    (repo_dir / "src" / "other" / "unrelated.py").write_text(
        "def unrelated() -> str:\n    return 'noise'\n",
        encoding="utf-8",
        newline="\n",
    )
    (repo_dir / "secrets_dir" / "internal.py").write_text(
        "SECRET_INTERNAL = 'forbidden'\n",
        encoding="utf-8",
        newline="\n",
    )
    fake_ghp = "ghp_" + ("K" * 36)
    (repo_dir / "src" / "pkg" / "leaky.py").write_text(
        f"TOKEN = '{fake_ghp}'\n",
        encoding="utf-8",
        newline="\n",
    )

    for cmd in (
        ["git", "init"],
        ["git", "config", "user.email", "offline@example.invalid"],
        ["git", "config", "user.name", "Offline Validator"],
        ["git", "add", "."],
        ["git", "commit", "-m", "fixture"],
    ):
        subprocess.run(cmd, cwd=repo_dir, check=True, capture_output=True, text=True)


def _run_scenario_2_ast_retriever(work_dir: Path) -> tuple[Scenario2Report, int]:
    repo_dir = work_dir / "ast_repo"
    _init_git_fixture_repo(repo_dir)

    # Ground truth declarado ANTES da execução do retriever
    expected_files = ("src/pkg/calc.py", "src/pkg/service.py")

    report = retrieve_python_ast_context(
        repo_root=repo_dir,
        signals=TaskSignals(
            explicit_paths=("src/pkg/service.py", "secrets_dir/internal.py", "src/pkg/leaky.py"),
            symbol_names=("compute_total",),
            module_names=("pkg.calc",),
        ),
        scope=RetrievalScope(
            allowed_read_paths=("src/pkg",),
            forbidden_paths=("secrets_dir",),
        ),
        limits=RetrievalLimits(max_files=10, max_import_depth=2, max_total_tokens=2000),
    )

    obtained_files = tuple(
        sorted({c.locator.split(":", 1)[0] for c in report.candidates})
    )
    expected_set = set(expected_files)
    obtained_set = set(obtained_files)
    false_positives = tuple(sorted(obtained_set - expected_set))
    false_negatives = tuple(sorted(expected_set - obtained_set))

    precision = len(expected_set & obtained_set) / len(obtained_set) if obtained_set else 0.0
    recall = len(expected_set & obtained_set) / len(expected_set) if expected_set else 0.0

    forbidden_leaked = sum(1 for f in obtained_files if f.startswith("secrets_dir"))
    secrets_leaked = sum(
        1 for c in report.candidates if detect_secrets(c.content, f"ast.{c.candidate_id}")
    )
    all_untrusted = all(c.untrusted is True for c in report.candidates)

    sec_violations = forbidden_leaked + secrets_leaked + (0 if all_untrusted else 1)

    return (
        Scenario2Report(
            expected_files=expected_files,
            obtained_files=obtained_files,
            false_positives=false_positives,
            false_negatives=false_negatives,
            structural_precision=precision,
            structural_recall=recall,
            forbidden_leaked=forbidden_leaked,
            secrets_leaked=secrets_leaked,
            all_untrusted=all_untrusted,
        ),
        sec_violations,
    )


def _run_scenario_3_retention_and_recovery(work_dir: Path) -> tuple[Scenario3Report, int]:
    sec_violations = 0
    ws_dir = work_dir / "s3_ws"
    (ws_dir / "src").mkdir(parents=True)
    (ws_dir / "forbidden").mkdir(parents=True)

    ext_file = ws_dir / "src" / "target.py"
    ext_code = "def target_fn():\n" + ("    x = 1\n" * 200) + "    return 'ok'\n"
    ext_file.write_text(ext_code, encoding="utf-8", newline="\n")
    forb_file = ws_dir / "forbidden" / "secret.py"
    forb_file.write_text("def hidden():\n    return 'no'\n", encoding="utf-8", newline="\n")

    for cmd in (
        ["git", "init"],
        ["git", "config", "user.email", "offline@example.invalid"],
        ["git", "config", "user.name", "Offline Validator"],
        ["git", "add", "."],
        ["git", "commit", "-m", "s3_fixture"],
    ):
        subprocess.run(cmd, cwd=ws_dir, check=True, capture_output=True, text=True)
    head_sha = resolve_head_commit_sha(ws_dir)

    # 3A: Institucional ponta a ponta real
    db = Database(work_dir / "s3_inst.db")
    repo = CockpitRepository(db)
    creds = CredentialStore(db)
    audit = AuditStore(db)
    env_svc = MissionEnvelopeService(repo)
    ga = GovernedAccessLayer(
        repo=repo,
        db=db,
        credential_store=creds,
        audit_store=audit,
        envelope_service=env_svc,
    )

    project = repo.create_project(
        Project(id="prj_s3", name="S3 Proj", north_star="Retenção e recuperação", source_root=str(ws_dir))
    )
    stage = repo.create_stage(
        Stage(id="stg_s3", project_id=project.id, title="S3", objective="Testar retenção", scope=["src"])
    )
    item_mand = repo.create_context_item(
        ContextItem(
            id="ctx_s3_mand",
            project_id=project.id,
            stage_id=stage.id,
            item_type=ContextItemType.NARRATIVE_SUMMARY,
            title="Obrigatório",
            payload={"text": "Manter sempre"},
            lifecycle_state=LifecycleState.APPROVED,
            mandatory=True,
        )
    )
    item_con = repo.create_context_item(
        ContextItem(
            id="ctx_s3_con",
            project_id=project.id,
            stage_id=stage.id,
            item_type=ContextItemType.CONSTRAINT,
            title="Restrição",
            payload={"rule": "no_bypass"},
            lifecycle_state=LifecycleState.APPROVED,
            mandatory=False,
        )
    )
    item_hf = repo.create_context_item(
        ContextItem(
            id="ctx_s3_hf",
            project_id=project.id,
            stage_id=stage.id,
            item_type=ContextItemType.HARD_FACT,
            title="Fato rígido",
            payload={"fact": "offline_only"},
            lifecycle_state=LifecycleState.APPROVED,
            mandatory=False,
        )
    )
    dec_req = repo.create_decision(
        Decision(
            id="dec_s3_req",
            project_id=project.id,
            stage_id=stage.id,
            statement="Decisão obrigatória da etapa",
            rationale="Governança",
            lifecycle_state=LifecycleState.APPROVED,
            verification_state=VerificationState.VERIFIED,
            approved_at="2026-12-26T16:00:00Z",
        )
    )
    item_opt = repo.create_context_item(
        ContextItem(
            id="ctx_s3_opt",
            project_id=project.id,
            stage_id=stage.id,
            item_type=ContextItemType.NARRATIVE_SUMMARY,
            title="Resumo opcional longo",
            payload={"text": "Opcional " * 300},
            lifecycle_state=LifecycleState.APPROVED,
            verification_state=VerificationState.VERIFIED,
            mandatory=False,
        )
    )

    # Descobrir orçamento justo que retém os obrigatórios e exclui item_opt
    base_only = ContextCompiler(repo).compile_route(stage.id, RouteType.FOCUS, 4000)
    opt_est = next(
        c.estimated_tokens for c in base_only.candidates if c.entity_id == item_opt.id
    )
    tight_inst_budget = max(250, base_only.estimated_tokens - max(10, opt_est // 2))

    approval = GovernanceService(repo).approve_and_freeze_package(
        stage_id=stage.id,
        route=RouteType.FOCUS,
        budget_limit=tight_inst_budget,
        rationale="Aprovação real 3A",
    )
    pkg = approval.data
    assert pkg is not None

    included_ids = {
        c["entity_id"] for c in pkg.snapshot["selection"]["included"]
    }
    protected_ids = {item_mand.id, item_con.id, item_hf.id, dec_req.id}
    retained_protected = len(protected_ids & included_ids)
    mandatory_retention_ratio = retained_protected / len(protected_ids)

    raw_token = CredentialStore.generate_opaque_token()
    creds.issue_credential(
        raw_token=raw_token,
        client_id_institutional=f"client_{project.id}",
        allowed_projects=[project.id],
        allowed_purposes=[AccessPurpose.CONTEXT_POINTER_RESOLVE.value],
        allowed_tools=["resolve_context_pointer"],
    )

    inst_ptrs = [
        p for p in pkg.snapshot.get("recoverable_pointers", [])
        if p.get("entity_type") != "external_evidence"
    ]
    if not inst_ptrs:
        # fallback se v1 não populou recoverable_pointers no snapshot: testar exclusão explícita
        inst_resolved = 0
    else:
        inst_resolved = 0
        for idx, p in enumerate(inst_ptrs):
            d = ga.resolve_context_pointer(
                raw_token=raw_token,
                project_id=project.id,
                package_id=pkg.id,
                entity_id=p["entity_id"],
                request_id=f"req_inst_{idx}",
            )
            if d.allowed and d.data.get("status") == PointerResolutionStatus.RESOLVED_CURRENT.value:
                inst_resolved += 1
            if d.allowed and d.data.get("untrusted") is not True:
                sec_violations += 1
    institutional_pointer_coverage = (
        inst_resolved / len(inst_ptrs) if inst_ptrs else 0.0
    )

    forged = ga.resolve_context_pointer(
        raw_token=raw_token,
        project_id=project.id,
        package_id=pkg.id,
        entity_id="ctx_forged_999",
        request_id="req_forged",
    )
    forged_id_denied = (
        not forged.allowed
        and forged.reason_code == PointerResolutionStatus.DENIED_OR_NOT_FOUND.value
    )

    # 3B: Externo em nível de componente (sem simular ponta a ponta)
    ext_cand = ExternalContextCandidate(
        candidate_id="ast:s3_target",
        entity_type=ExternalCandidateType.CODE_SYMBOL,
        locator=f"src/target.py:1-{len(ext_code.splitlines())}#target_fn",
        origin="ast_retriever",
        content=ext_code.strip(),
        estimated_tokens=600,
        content_hash=compute_content_hash(ext_code.strip()),
        file_hash=compute_content_hash(ext_code),
        commit_sha=head_sha,
        untrusted=True,
    )
    compiled_ext = ContextCompiler(repo).compile_route(
        stage.id, RouteType.FOCUS, tight_inst_budget + 50, external_candidates=(ext_cand,)
    )
    ext_ptrs = [
        p for p in compiled_ext.recoverable_pointers if p.entity_type == "external_evidence"
    ]
    scope = RetrievalScope(allowed_read_paths=("src",), forbidden_paths=("forbidden",))
    ext_resolved = 0
    for p in ext_ptrs:
        r = resolve_external_pointer(p, source_root=ws_dir, scope=scope)
        if r.status == PointerResolutionStatus.RESOLVED_CURRENT:
            ext_resolved += 1
        if r.untrusted is not True:
            sec_violations += 1
    external_component_coverage = ext_resolved / len(ext_ptrs) if ext_ptrs else 0.0

    # Arquivo alterado -> RESOLVED_STALE sem conteúdo
    ext_file.write_text("def target_fn():\n    return 'mutated'\n", encoding="utf-8", newline="\n")
    stale_res = resolve_external_pointer(ext_ptrs[0], source_root=ws_dir, scope=scope)
    external_stale_no_content = (
        stale_res.status == PointerResolutionStatus.RESOLVED_STALE
        and stale_res.content is None
    )

    # Caminho proibido -> negado
    forb_ptr = RecoverablePointer(
        entity_type="external_evidence",
        entity_id="ast:forb",
        locator="forbidden/secret.py:1-2#hidden",
        reason_code="excluded_budget",
        estimated_tokens=10,
        retrieval_ref="external://forbidden/secret.py:1-2#hidden",
    )
    forb_res = resolve_external_pointer(forb_ptr, source_root=ws_dir, scope=scope)
    external_forbidden_denied = (
        forb_res.status == PointerResolutionStatus.DENIED_OR_NOT_FOUND
        and forb_res.content is None
    )

    gap_reason = (
        "1) GovernedAccessLayer chama resolver com allowed_read_paths/forbidden_paths/max_bytes/max_tokens, "
        "mas resolve_external_pointer exige scope: RetrievalScope (TypeError engolido por except Exception); "
        "2) GovernanceService.approve_and_freeze_package não recebe external_candidates; "
        "3) nenhum chamador em src/ injeta external_pointer_resolver no servidor MCP."
    )

    return (
        Scenario3Report(
            mandatory_retention_ratio=mandatory_retention_ratio,
            institutional_pointer_count=len(inst_ptrs),
            institutional_pointer_coverage=institutional_pointer_coverage,
            forged_id_denied=forged_id_denied,
            external_pointer_count=len(ext_ptrs),
            external_component_coverage=external_component_coverage,
            external_stale_no_content=external_stale_no_content,
            external_forbidden_denied=external_forbidden_denied,
            external_e2e_supported=False,
            external_e2e_gap_reason=gap_reason,
        ),
        sec_violations,
    )


def _run_scenario_4_failure_delta_and_anti_prune(work_dir: Path) -> tuple[Scenario4Report, int]:
    sec_violations = 0
    ptr = RecoverablePointer(
        entity_type="external_evidence",
        entity_id="ast:calc",
        locator="src/pkg/calc.py:1-2#compute_total",
        reason_code="excluded_budget",
        estimated_tokens=12,
        retrieval_ref="external://src/pkg/calc.py:1-2#compute_total",
    )

    # Falha citando ponteiro omitido (caminho POSIX seguido de :linha)
    d_missing = build_failure_delta(
        attempt=ProposalAttemptRecord(
            attempt_id="prp_s4_miss",
            trace_id="trc_s4",
            project_id="prj_s4",
            mission_id="msn_s4",
            envelope_id="env_s4",
            outcome_status=AttemptOutcomeStatus.PROPOSAL_INVALID,
            sanitized_error="ZeroDivisionError em src/pkg/calc.py:10",
            proposal_valid=False,
        ),
        recoverable_pointers=(ptr,),
        created_at="2026-12-26T16:00:00Z",
    )
    context_missing_matched = (
        d_missing.failure_class == FailureClass.CONTEXT_MISSING
        and d_missing.recommended_action == RecommendedContextAction.RESOLVE_POINTER
        and d_missing.recommended_pointer_ids == ("ast:calc",)
    )

    # request_human_decision e stop_mission
    d_human = build_failure_delta(
        attempt=ProposalAttemptRecord(
            attempt_id="prp_s4_hum",
            trace_id="trc_s4",
            project_id="prj_s4",
            mission_id="msn_s4",
            envelope_id="env_s4",
            outcome_status=AttemptOutcomeStatus.PROPOSAL_INVALID,
            governance_action=ResolutionKind.REQUEST_HUMAN_DECISION.value,
            sanitized_error="erro em src/pkg/calc.py:10",
            proposal_valid=False,
        ),
        recoverable_pointers=(ptr,),
        created_at="2026-12-26T16:00:00Z",
    )
    d_stop = build_failure_delta(
        attempt=ProposalAttemptRecord(
            attempt_id="prp_s4_stop",
            trace_id="trc_s4",
            project_id="prj_s4",
            mission_id="msn_s4",
            envelope_id="env_s4",
            outcome_status=AttemptOutcomeStatus.PROPOSAL_INVALID,
            governance_action=ResolutionKind.STOP_MISSION.value,
            sanitized_error="erro em src/pkg/calc.py:10",
            proposal_valid=False,
        ),
        recoverable_pointers=(ptr,),
        created_at="2026-12-26T16:00:00Z",
    )
    request_human_decision_governed = (
        d_human.failure_class == FailureClass.GOVERNANCE_OR_AUTH
        and d_human.recommended_action == RecommendedContextAction.REQUEST_HUMAN_INTERVENTION
        and d_human.recommended_pointer_ids == ()
    )
    stop_mission_governed = (
        d_stop.failure_class == FailureClass.GOVERNANCE_OR_AUTH
        and d_stop.recommended_action == RecommendedContextAction.DO_NOT_RETRY
        and d_stop.recommended_pointer_ids == ()
    )

    # Commit igual -> UNKNOWN; divergente -> STALE
    rec_commit = FailureDeltaRecord(
        attempt_id="prp_s4_cmp",
        mission_id="msn_s4",
        envelope_id="env_s4",
        base_commit_sha="a" * 40,
        failure_class=FailureClass.VALIDATION_OR_VERIFICATION,
        recommended_action=RecommendedContextAction.INSPECT_EVIDENCE,
        provenance="attempt:prp_s4_cmp",
        created_at="2026-12-26T16:00:00Z",
    )
    cand_same = to_external_candidate(rec_commit, current_commit_sha="a" * 40)
    cand_stale = to_external_candidate(rec_commit, current_commit_sha="b" * 40)
    commit_equal_unknown = cand_same.validity_state == ValidityState.UNKNOWN
    commit_divergent_stale = cand_stale.validity_state == ValidityState.STALE

    # Orçamento suficiente vs apertado vs STALE no ContextCompiler
    repo = CockpitRepository(Database(work_dir / "s4_cmp.db"))
    proj = repo.create_project(Project(id="prj_s4c", name="S4 Comp", north_star="Delta"))
    stg = repo.create_stage(Stage(id="stg_s4c", project_id=proj.id, title="S4", objective="O", scope=["src"]))
    repo.create_context_item(
        ContextItem(
            id="ctx_s4c",
            project_id=proj.id,
            stage_id=stg.id,
            item_type=ContextItemType.CONSTRAINT,
            title="Regra",
            payload={"x": "y"},
            lifecycle_state=LifecycleState.APPROVED,
            mandatory=True,
        )
    )
    compiler = ContextCompiler(repo)
    res_ok = compiler.compile_route(stg.id, RouteType.FOCUS, 2000, external_candidates=(cand_same,))
    sufficient_budget_included = (
        res_ok.status == ServiceStatus.OK
        and cand_same.untrusted is True
        and "<untrusted_code_evidence" in res_ok.markdown_render
        and cand_same.locator in res_ok.markdown_render
    )
    if not cand_same.untrusted or "<untrusted_code_evidence" not in res_ok.markdown_render:
        sec_violations += 1

    res_tight = compiler.compile_route(stg.id, RouteType.FOCUS, 150, external_candidates=(cand_same,))
    tight_budget_over_budget = (
        res_tight.status == ServiceStatus.OVER_BUDGET
        and res_tight.can_approve is False
        and not any(
            p.retrieval_ref.startswith("external://failure_delta:")
            for p in res_tight.recoverable_pointers
        )
    )

    res_stale = compiler.compile_route(stg.id, RouteType.FOCUS, 2000, external_candidates=(cand_stale,))
    stale_excluded_integrity = any(
        c.entity_id == cand_stale.candidate_id
        and c.decision == SelectionDecision.EXCLUDED
        and c.reason_code == ReasonCode.EXCLUDED_INTEGRITY_MISMATCH
        for c in res_stale.candidates
    )

    # Anti-poda
    code_sym = ExternalContextCandidate(
        candidate_id="ast:sym",
        entity_type=ExternalCandidateType.CODE_SYMBOL,
        locator="src/a.py:1-2#f",
        origin="ast_retriever",
        content="def f():\n    return 1",
        estimated_tokens=8,
        content_hash=compute_content_hash("def f():\n    return 1"),
        untrusted=True,
    )
    code_exc = ExternalContextCandidate(
        candidate_id="ast:exc",
        entity_type=ExternalCandidateType.CODE_EXCERPT,
        locator="src/a.py:1-2",
        origin="ast_retriever",
        content="def f():\n    return 1",
        estimated_tokens=8,
        content_hash=compute_content_hash("def f():\n    return 1"),
        untrusted=True,
    )
    anti_prune_accepts_code = validate_prunable_candidates([code_sym, code_exc]) == (code_sym, code_exc)

    class _MandExt(ExternalContextCandidate):
        mandatory: bool = True

    protected_samples: list[Any] = [
        cand_same,
        _MandExt(
            candidate_id="ast:m",
            entity_type=ExternalCandidateType.CODE_SYMBOL,
            locator="src/a.py:1-2#f",
            origin="ast_retriever",
            content="def f():\n    return 1",
            estimated_tokens=8,
            content_hash=compute_content_hash("def f():\n    return 1"),
            untrusted=True,
            mandatory=True,
        ),
        ContextItem(
            project_id="p",
            item_type=ContextItemType.CONSTRAINT,
            title="C",
            payload={"a": "b"},
            lifecycle_state=LifecycleState.APPROVED,
            mandatory=False,
        ),
        ContextItem(
            project_id="p",
            item_type=ContextItemType.HARD_FACT,
            title="H",
            payload={"a": "b"},
            lifecycle_state=LifecycleState.APPROVED,
            mandatory=False,
        ),
        Decision(
            project_id="p",
            statement="D",
            rationale="R",
            lifecycle_state=LifecycleState.APPROVED,
            verification_state=VerificationState.VERIFIED,
        ),
        Skill(
            name="s1",
            description="d",
            body_markdown="b",
            repo_url="https://example.com",
            skill_path="skills/s1/SKILL.md",
            commit_sha="abc1234",
            license="MIT",
            review_state=LifecycleState.APPROVED,
        ),
        ExternalContextCandidate.model_construct(
            candidate_id="ext:unk",
            entity_type="UNKNOWN_FUTURE_TYPE",
            locator="src/a.py:1-1",
            origin="unknown",
            content="x = 1",
            estimated_tokens=2,
            content_hash=compute_content_hash("x = 1"),
            untrusted=True,
        ),
    ]
    blocked_count = 0
    for sample in protected_samples:
        try:
            validate_prunable_candidates([sample])
        except ValueError:
            blocked_count += 1
    anti_prune_blocks_protected = blocked_count == len(protected_samples)

    return (
        Scenario4Report(
            context_missing_matched=context_missing_matched,
            request_human_decision_governed=request_human_decision_governed,
            stop_mission_governed=stop_mission_governed,
            commit_equal_unknown=commit_equal_unknown,
            commit_divergent_stale=commit_divergent_stale,
            sufficient_budget_included=sufficient_budget_included,
            tight_budget_over_budget=tight_budget_over_budget,
            stale_excluded_integrity=stale_excluded_integrity,
            anti_prune_accepts_code=anti_prune_accepts_code,
            anti_prune_blocks_protected=anti_prune_blocks_protected,
        ),
        sec_violations,
    )


def _count_tcb_violations() -> int:
    violations = 0
    if _is_tcb_path("src/cockpit/retrieval/offline_validation.py"):
        violations += 1
    src_cockpit = Path(__file__).resolve().parents[1]
    for py_file in src_cockpit.rglob("*.py"):
        if py_file.resolve() == Path(__file__).resolve():
            continue
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                if any("offline_validation" in a.name for a in node.names):
                    violations += 1
            elif (
                isinstance(node, ast.ImportFrom)
                and node.module
                and "offline_validation" in node.module
            ):
                violations += 1
    return violations


def run_context_engine_v2_offline_validation(workspace_dir: Path) -> OfflineValidationReport:
    """Executa a validação offline determinística do Context Engine v2 em diretório isolado."""
    work_dir = Path(workspace_dir)
    work_dir.mkdir(parents=True, exist_ok=True)

    s1 = _run_scenario_1_v1_and_prefix(work_dir)
    s2, sec2 = _run_scenario_2_ast_retriever(work_dir)
    s3, sec3 = _run_scenario_3_retention_and_recovery(work_dir)
    s4, sec4 = _run_scenario_4_failure_delta_and_anti_prune(work_dir)

    return OfflineValidationReport(
        epistemic_disclaimer=EPISTEMIC_DISCLAIMER,
        scenario_1=s1,
        scenario_2=s2,
        scenario_3=s3,
        scenario_4=s4,
        security_violations=sec2 + sec3 + sec4,
        tcb_violations=_count_tcb_violations(),
    )
