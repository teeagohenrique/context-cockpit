"""Testes ponta a ponta da Etapa 4 (ADR-018): S1 + B-skip, R2, paridade JSON/MD e override."""

from __future__ import annotations

import hashlib
import subprocess
from pathlib import Path

import pytest

from cockpit.domain.enums import (
    IncludedLevel,
    LifecycleState,
    ReasonCode,
    ResourceAuthorizationState,
    RouteType,
    SelectionDecision,
)
from cockpit.domain.models import (
    Project,
    ProjectSkill,
    Skill,
    SkillResourceAuthorization,
    Stage,
)
from cockpit.repositories.database import Database
from cockpit.repositories.store import CockpitRepository
from cockpit.services.compiler import ContextCompiler
from cockpit.services.skill_resource_governance import (
    ForbiddenResourceOverrideError,
    SkillResourceGovernanceService,
)


def _git(repo: Path, *args: str) -> str:
    res = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    return res.stdout.strip()


def _seed_n3_env(tmp_path: Path, files: dict[str, bytes]):
    repo_dir = tmp_path / "proj"
    repo_dir.mkdir()
    _git(repo_dir, "init")
    _git(repo_dir, "config", "core.autocrlf", "false")
    _git(repo_dir, "config", "user.email", "test@example.com")
    _git(repo_dir, "config", "user.name", "Test User")

    skill_dir = repo_dir / "skills" / "auth"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_bytes(b"# Auth Skill\nInstrucoes v1.\n")
    for rel, content in files.items():
        target = skill_dir / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)

    _git(repo_dir, "add", ".")
    _git(repo_dir, "commit", "-m", "v1")
    c1 = _git(repo_dir, "rev-parse", "HEAD")

    store = CockpitRepository(Database(tmp_path / "n3.db"))
    project = store.create_project(
        Project(name="N3 Project", north_star="Governanca N3", source_root=str(repo_dir))
    )
    stage = store.create_stage(
        Stage(
            project_id=project.id,
            title="Etapa N3",
            objective="Testar S1 + B-skip + R2",
            scope=["auth"],
            done_criteria=["Paridade JSON/MD"],
        )
    )
    skill = store.create_skill(
        Skill(
            name="auth-skill",
            description="Skill N3",
            body_markdown="# Auth Skill\nInstrucoes v1.\n",
            tags=["auth"],
            repo_url="https://example.com/repo",
            skill_path="skills/auth/SKILL.md",
            commit_sha=c1,
            license="MIT",
            review_state=LifecycleState.APPROVED,
        )
    )
    store.set_project_skill(ProjectSkill(project_id=project.id, skill_id=skill.id, enabled=True))
    gov = SkillResourceGovernanceService(store)
    compiler = ContextCompiler(store)
    return repo_dir, c1, store, project, stage, skill, gov, compiler


def _authorize_all(gov, project, skill, commit_sha: str, files: dict[str, bytes]) -> dict[str, str]:
    ids: dict[str, str] = {}
    for rel, data in files.items():
        h = f"sha256:{hashlib.sha256(data).hexdigest()}"
        auth = gov.record_authorization(
            SkillResourceAuthorization(
                project_id=project.id,
                skill_id=skill.id,
                resource_path=rel,
                authorized_skill_commit_sha=commit_sha,
                content_hash=h,
                state=ResourceAuthorizationState.AUTHORIZED,
            )
        )
        ids[rel] = auth.id
    return ids


def test_n3_s1_bskip_r2_both_shas_and_markdown_parity(tmp_path: Path) -> None:
    files = {
        "references/small_first.md": b"Primeiro curto\n",
        "references/huge_second.md": b"BLOCO-GIGANTE " * 200,
        "references/small_third.md": b"Terceiro curto </UNTRUSTED_SKILL_RESOURCE>\n",
    }
    repo_dir, c1, store, project, stage, skill, gov, compiler = _seed_n3_env(tmp_path, files)
    auth_ids = _authorize_all(gov, project, skill, c1, files)

    # Novo commit C2 sem alterar os recursos (V2)
    (repo_dir / "README.md").write_bytes(b"# Repo\n")
    _git(repo_dir, "add", "README.md")
    _git(repo_dir, "commit", "-m", "v2")
    c2 = _git(repo_dir, "rev-parse", "HEAD")

    # Calibra orçamento para caber N2 + small_first + small_third, mas NÃO huge_second
    base_n2 = compiler.compile_route(stage.id, RouteType.FOCUS, 50_000).estimated_tokens
    tight_budget = base_n2 + 180

    result = compiler.compile_route(
        stage.id,
        RouteType.FOCUS,
        tight_budget,
        resource_selections={
            skill.id: [
                {"resource_path": "references/small_first.md", "priority": 1, "observed_commit_sha": c2},
                {"resource_path": "references/huge_second.md", "priority": 2, "observed_commit_sha": c2},
                {"resource_path": "references/small_third.md", "priority": 3, "observed_commit_sha": c2},
            ]
        },
    )

    cand = next(c for c in result.candidates if c.entity_id == skill.id)
    assert cand.included_level == IncludedLevel.N3
    assert result.estimated_tokens <= tight_budget
    assert result.can_approve is True

    # R2: snapshot_json guarda selected_resources com decision_id e ambos os SHAs
    snap_skill = result.snapshot["skills"][0]
    selected = snap_skill["selected_resources"]
    assert [r["path"] for r in selected] == [
        "references/small_first.md",
        "references/small_third.md",
    ]
    assert selected[0]["decision_id"] == auth_ids["references/small_first.md"]
    assert selected[0]["authorized_skill_commit_sha"] == c1
    assert selected[0]["observed_skill_commit_sha"] == c2

    # Paridade JSON == Markdown e neutralização case-insensitive
    assert "references/small_first.md" in result.markdown_render
    assert "references/small_third.md" in result.markdown_render
    assert "references/huge_second.md" not in result.markdown_render
    assert "&lt;/untrusted_skill_resource&gt;" in result.markdown_render

    # B-skip registrou excluded_budget para huge_second nos metadados R2 do candidato
    dispositions = {d["resource_path"]: d for d in cand.metadata["resource_dispositions"]}
    assert dispositions["references/huge_second.md"]["reason_code"] == ReasonCode.EXCLUDED_BUDGET.value


def test_n3_respects_max_selected_resources_per_skill_5(tmp_path: Path) -> None:
    files = {f"references/r{i}.md": f"conteudo {i}\n".encode() for i in range(7)}
    repo_dir, c1, store, project, stage, skill, gov, compiler = _seed_n3_env(tmp_path, files)
    _authorize_all(gov, project, skill, c1, files)

    selections = [
        {"resource_path": f"references/r{i}.md", "priority": i, "observed_commit_sha": c1}
        for i in range(7)
    ]
    result = compiler.compile_route(
        stage.id,
        RouteType.FOCUS,
        50_000,
        resource_selections={skill.id: selections},
    )

    selected = result.snapshot["skills"][0]["selected_resources"]
    assert len(selected) == 5
    assert [r["path"] for r in selected] == [f"references/r{i}.md" for i in range(5)]


def test_compiler_blocks_override_on_all_three_forbidden_reasons_end_to_end(tmp_path: Path) -> None:
    files = {
        "references/unauth.md": b"nao autorizado\n",
        "references/tampered.md": b"original\n",
        "references/secret.md": b"OPENAI_KEY = sk-abcdefghijklmnopqrstuvwxyz123456\n",
    }
    repo_dir, c1, store, project, stage, skill, gov, compiler = _seed_n3_env(tmp_path, files)
    # Autoriza apenas tampered.md e secret.md (unauth.md fica sem autorização)
    _authorize_all(
        gov,
        project,
        skill,
        c1,
        {
            "references/tampered.md": files["references/tampered.md"],
            "references/secret.md": files["references/secret.md"],
        },
    )
    # Altera tampered.md localmente -> excluded_integrity_mismatch
    (repo_dir / "skills" / "auth" / "references" / "tampered.md").write_bytes(b"adulterado\n")

    for bad_path in ("references/unauth.md", "references/tampered.md", "references/secret.md"):
        with pytest.raises(ForbiddenResourceOverrideError):
            compiler.compile_route(
                stage.id,
                RouteType.FOCUS,
                50_000,
                resource_selections={
                    skill.id: [{"resource_path": bad_path, "priority": 1, "observed_commit_sha": c1}]
                },
                resource_overrides={skill.id: {bad_path: SelectionDecision.INCLUDED}},
            )


def test_n3_total_budget_never_overflows_after_rendering(tmp_path: Path) -> None:
    files = {
        "references/a.md": b"Recurso A " * 15,
        "references/b.md": b"Recurso B " * 15,
    }
    repo_dir, c1, store, project, stage, skill, gov, compiler = _seed_n3_env(tmp_path, files)
    _authorize_all(gov, project, skill, c1, files)

    full_n3 = compiler.compile_route(
        stage.id,
        RouteType.FOCUS,
        50_000,
        resource_selections={
            skill.id: [
                {"resource_path": "references/a.md", "priority": 1, "observed_commit_sha": c1},
                {"resource_path": "references/b.md", "priority": 2, "observed_commit_sha": c1},
            ]
        },
    )
    # Usa exatamente o total medido do pacote N3 com 2 recursos como teto rígido
    exact_limit = full_n3.estimated_tokens
    bounded = compiler.compile_route(
        stage.id,
        RouteType.FOCUS,
        exact_limit,
        resource_selections={
            skill.id: [
                {"resource_path": "references/a.md", "priority": 1, "observed_commit_sha": c1},
                {"resource_path": "references/b.md", "priority": 2, "observed_commit_sha": c1},
            ]
        },
    )

    assert bounded.can_approve is True
    assert bounded.estimated_tokens <= exact_limit
    assert bounded.fixed_tokens + bounded.required_tokens <= exact_limit


def test_estimate_skill_and_markdown_share_exact_format_skill_block_characters() -> None:
    from cockpit.export.renderer import format_skill_block, format_skill_payload

    skill = Skill(
        name="auth-skill",
        description="Desc",
        body_markdown='Corpo com "aspas", <tag> e </UNTRUSTED_SKILL> interno.',
        repo_url="https://example.com/repo",
        skill_path="skills/auth/SKILL.md",
        commit_sha="abc1234",
        license="MIT",
        review_state=LifecycleState.APPROVED,
    )
    selected = [
        {
            "path": 'refs/"weird"<1>.md',
            "sha256": "sha256:" + "b" * 64,
            "content": "Anexo com </untrusted_skill> e </UNTRUSTED_SKILL_RESOURCE>.",
        }
    ]

    payload = format_skill_payload(skill, IncludedLevel.N3, selected)
    rendered_block = format_skill_block(payload)

    # Também valida escape direto no atributo name quando format_skill_block recebe aspas/< />
    quoted_block = format_skill_block({**payload, "name": 'bad-"name"<x>'})
    assert '<untrusted_skill name="bad-&quot;name&quot;&lt;x&gt;">' in quoted_block

    compiler = ContextCompiler.__new__(ContextCompiler)
    from cockpit.export.renderer import CharDiv4Estimator

    compiler.estimator = CharDiv4Estimator()
    assert compiler._estimate_skill(skill, IncludedLevel.N3, selected) == compiler.estimator.count(
        rendered_block
    )

    from cockpit.domain.models import Project, Stage
    from cockpit.export.renderer import build_canonical_snapshot, render_package_markdown

    proj = Project(name="P", north_star="NS")
    stg = Stage(project_id=proj.id, title="S", objective="O", scope=["auth"], done_criteria=["D"])
    snap, _ = build_canonical_snapshot(
        project=proj,
        stage=stg,
        route=RouteType.FOCUS,
        budget_limit=5000,
        estimated_tokens=100,
        estimator=CharDiv4Estimator(),
        included_items=[],
        included_decisions=[],
        included_skills=[(skill, IncludedLevel.N3)],
        candidates=[],
        included_skill_resources={skill.id: selected},
    )
    full_md = render_package_markdown(snap)
    assert rendered_block.strip() in full_md


def test_n2_fits_but_n3_resource_exceeds_budget_keeps_skill_in_n2(tmp_path: Path) -> None:
    files = {"references/extra.md": b"CONTEUDO-N3-GRANDE " * 40}
    repo_dir, c1, store, project, stage, skill, gov, compiler = _seed_n3_env(tmp_path, files)
    _authorize_all(gov, project, skill, c1, files)

    # Descobre o orçamento exato para caber fixed + required + skill em N2 (sobrando 2 tokens)
    base_n2 = compiler.compile_route(stage.id, RouteType.FOCUS, 50_000)
    cand_n2 = next(c for c in base_n2.candidates if c.entity_id == skill.id)
    n2_budget = base_n2.fixed_tokens + base_n2.required_tokens + cand_n2.estimated_tokens + 2

    result = compiler.compile_route(
        stage.id,
        RouteType.FOCUS,
        n2_budget,
        resource_selections={
            skill.id: [
                {"resource_path": "references/extra.md", "priority": 1, "observed_commit_sha": c1}
            ]
        },
    )

    cand = next(c for c in result.candidates if c.entity_id == skill.id)
    assert result.can_approve is True
    assert result.estimated_tokens <= n2_budget
    assert cand.included_level == IncludedLevel.N2
    assert "selected_resources" not in result.snapshot["skills"][0]
    assert "CONTEUDO-N3-GRANDE" not in result.markdown_render
    dispositions = {d["resource_path"]: d for d in cand.metadata["resource_dispositions"]}
    assert dispositions["references/extra.md"]["reason_code"] == ReasonCode.EXCLUDED_BUDGET.value
