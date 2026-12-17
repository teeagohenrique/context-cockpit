"""CLI para gerenciar o banco isolado de testes manuais (data/cockpit-playground.db).

Uso no Windows PowerShell (encerre o Uvicorn antes de rodar seed/reset):
  1. Popular cenário inicial:
     python scripts/playground.py seed
  2. Subir o Cockpit apontando para o Playground:
     $env:COCKPIT_ENV="playground"; python -m uvicorn cockpit.api.app:app --host 127.0.0.1 --port 8000 --reload
  3. Zerar o Playground (após encerrar o Uvicorn com Ctrl+C):
     python scripts/playground.py reset
  4. Voltar para o banco oficial na mesma janela do PowerShell:
     Remove-Item Env:COCKPIT_ENV -ErrorAction SilentlyContinue
"""

from __future__ import annotations

import argparse
import os
import stat
import sys
from collections.abc import Mapping
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[1]
_SRC_DIR = _REPO_ROOT / "src"
if str(_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(_SRC_DIR))

from cockpit.config import (  # noqa: E402
    DEFAULT_DB_PATH,
    PLAYGROUND_DB_PATH,
    canonical_path_key,
    paths_equivalent,
)
from cockpit.domain.enums import ContextItemType, ContextRelationType, LifecycleState, StageStatus  # noqa: E402
from cockpit.domain.models import ContextItem, ContextRelation, Decision, Project, Stage  # noqa: E402
from cockpit.repositories.database import Database  # noqa: E402
from cockpit.repositories.store import CockpitRepository  # noqa: E402
from cockpit.services.governance import GovernanceService  # noqa: E402

# Identificadores determinísticos privados ao script de Playground (não são contrato do domínio).
SEED_PROJECT_ID = "prj_playground_demo"
SEED_STAGE_ID = "stg_playground_demo"
SEED_FACT_ID = "ctx_playground_fact"
SEED_CONSTRAINT_ID = "ctx_playground_constraint"
SEED_CRITERION_ID = "ctx_playground_criterion"
SEED_DECISION_ID = "dec_playground_demo"
SEED_RELATION_ID = "rel_playground_dep"


def _fail(reason: str, target: Path, hint: str) -> int:
    print(
        f"[playground] RECUSADO: {reason}\n"
        f"  Destino canônico do Playground: {canonical_path_key(PLAYGROUND_DB_PATH)}\n"
        f"  Alvo avaliado: {canonical_path_key(target)}\n"
        f"  Orientação: {hint}",
        file=sys.stderr,
    )
    return 1


def _is_symlink_or_reparse(path: Path) -> bool:
    """Detecta symlink ou reparse point no Windows sem seguir o alvo."""
    if path.is_symlink():
        return True
    try:
        st = os.lstat(path)
    except OSError:
        return False
    reparse_flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
    attrs = getattr(st, "st_file_attributes", 0)
    return bool(reparse_flag and (attrs & reparse_flag))


def _validate_playground_target(
    explicit_db_path: str | Path | None,
    env: Mapping[str, str],
) -> Path | None:
    """Valida Política B antes de qualquer acesso ou instanciação de Database."""
    target = PLAYGROUND_DB_PATH

    if _is_symlink_or_reparse(target) or _is_symlink_or_reparse(target.parent):
        _fail(
            "Destino do Playground é um symlink ou reparse point.",
            target,
            "Remova o link simbólico/reparse point em data/cockpit-playground.db antes de prosseguir.",
        )
        return None

    if explicit_db_path is not None and str(explicit_db_path).strip():
        candidate = Path(explicit_db_path)
        if paths_equivalent(candidate, DEFAULT_DB_PATH):
            _fail(
                "Operação proibida sobre o banco oficial (data/cockpit.db).",
                candidate,
                "Execute sem --db-path ou aponte apenas para data/cockpit-playground.db.",
            )
            return None
        if not paths_equivalent(candidate, target):
            _fail(
                "Política B: o CLI aceita exclusivamente o caminho canônico do Playground.",
                candidate,
                "Remova o argumento --db-path divergente.",
            )
            return None

    env_db_path = env.get("COCKPIT_DB_PATH", "").strip()
    if env_db_path:
        candidate = Path(env_db_path)
        if paths_equivalent(candidate, DEFAULT_DB_PATH):
            _fail(
                "COCKPIT_DB_PATH aponta para o banco oficial (data/cockpit.db).",
                candidate,
                "Limpe COCKPIT_DB_PATH (Remove-Item Env:COCKPIT_DB_PATH) antes de rodar o CLI.",
            )
            return None
        if not paths_equivalent(candidate, target):
            _fail(
                "COCKPIT_DB_PATH conflita com o destino canônico do Playground.",
                candidate,
                "Limpe COCKPIT_DB_PATH ou aponte para data/cockpit-playground.db.",
            )
            return None

    if paths_equivalent(target, DEFAULT_DB_PATH):
        _fail(
            "Configuração inválida: destino do Playground coincide com o banco oficial.",
            target,
            "Verifique cockpit.config antes de continuar.",
        )
        return None

    return target


def _expected_seed_entities() -> dict[str, object]:
    project = Project(
        id=SEED_PROJECT_ID,
        name="Projeto Playground (Demo)",
        north_star="Demonstrar governança determinística de contexto antes da execução de IA.",
        description="Cenário mínimo isolado para experimentação manual no Cockpit.",
    )
    stage = Stage(
        id=SEED_STAGE_ID,
        project_id=SEED_PROJECT_ID,
        title="Etapa 1 — Núcleo de Decisão",
        objective="Reunir fatos, restrições e critérios mínimos para compilar um pacote.",
        scope=["cockpit", "governança", "demo"],
        done_criteria=["Pacote compilado sem bloqueios"],
        status=StageStatus.ACTIVE,
    )
    fact = ContextItem(
        id=SEED_FACT_ID,
        project_id=SEED_PROJECT_ID,
        stage_id=SEED_STAGE_ID,
        item_type=ContextItemType.HARD_FACT,
        title="Banco local isolado via SQLite",
        payload={"fato": "O Cockpit opera 100% local com persistência SQLite determinística."},
        scope=["cockpit"],
        mandatory=False,
    )
    constraint = ContextItem(
        id=SEED_CONSTRAINT_ID,
        project_id=SEED_PROJECT_ID,
        stage_id=SEED_STAGE_ID,
        item_type=ContextItemType.CONSTRAINT,
        title="Proibido enviar segredos ou modificar banco oficial",
        payload={"regra": "Toda escrita passa por detect_secrets e validação de destino."},
        scope=["governança"],
        mandatory=True,
    )
    criterion = ContextItem(
        id=SEED_CRITERION_ID,
        project_id=SEED_PROJECT_ID,
        stage_id=SEED_STAGE_ID,
        item_type=ContextItemType.ACCEPTANCE_CRITERION,
        title="Compilação limpa nas rotas Foco e Cobertura",
        payload={"criterio": "Ambas as rotas devem compilar com can_approve=True."},
        scope=["demo"],
        mandatory=True,
    )
    decision = Decision(
        id=SEED_DECISION_ID,
        project_id=SEED_PROJECT_ID,
        stage_id=SEED_STAGE_ID,
        statement="Manter núcleo determinístico sem LLM interno",
        rationale="Garante reprodutibilidade, auditabilidade e controle humano explícito.",
        scope=["cockpit", "governança"],
        lifecycle_state=LifecycleState.APPROVED,
    )
    relation = ContextRelation(
        id=SEED_RELATION_ID,
        project_id=SEED_PROJECT_ID,
        from_entity_type="context_item",
        from_entity_id=SEED_CONSTRAINT_ID,
        to_entity_type="context_item",
        to_entity_id=SEED_FACT_ID,
        relation_type=ContextRelationType.DEPENDS_ON,
    )
    return {
        "project": project,
        "stage": stage,
        "items": [fact, constraint, criterion],
        "decision": decision,
        "relation": relation,
    }


def _check_existing_seed(repo: CockpitRepository, expected: dict[str, object]) -> list[str]:
    """Compara os 7 registros esperados ignorando timestamps. Retorna lista de divergências."""
    diffs: list[str] = []
    exp_project: Project = expected["project"]  # type: ignore[assignment]
    exp_stage: Stage = expected["stage"]  # type: ignore[assignment]
    exp_items: list[ContextItem] = expected["items"]  # type: ignore[assignment]
    exp_dec: Decision = expected["decision"]  # type: ignore[assignment]
    exp_rel: ContextRelation = expected["relation"]  # type: ignore[assignment]

    proj = repo.get_project(SEED_PROJECT_ID)
    if (
        proj is None
        or proj.name != exp_project.name
        or proj.north_star != exp_project.north_star
        or proj.description != exp_project.description
    ):
        diffs.append(f"projeto '{SEED_PROJECT_ID}' ausente ou alterado")

    stg = repo.get_stage(SEED_STAGE_ID)
    if (
        stg is None
        or stg.project_id != exp_stage.project_id
        or stg.title != exp_stage.title
        or stg.objective != exp_stage.objective
        or stg.scope != exp_stage.scope
        or stg.done_criteria != exp_stage.done_criteria
        or stg.status != exp_stage.status
    ):
        diffs.append(f"etapa '{SEED_STAGE_ID}' ausente ou alterada")

    for exp_item in exp_items:
        item = repo.get_context_item(exp_item.id)
        if (
            item is None
            or item.project_id != exp_item.project_id
            or item.stage_id != exp_item.stage_id
            or item.item_type != exp_item.item_type
            or item.title != exp_item.title
            or item.payload != exp_item.payload
            or item.scope != exp_item.scope
            or item.mandatory != exp_item.mandatory
            or item.lifecycle_state != LifecycleState.APPROVED
        ):
            diffs.append(f"item '{exp_item.id}' ausente ou divergente do estado APPROVED esperado")

    dec = repo.get_decision(SEED_DECISION_ID)
    if (
        dec is None
        or dec.project_id != exp_dec.project_id
        or dec.stage_id != exp_dec.stage_id
        or dec.statement != exp_dec.statement
        or dec.rationale != exp_dec.rationale
        or dec.scope != exp_dec.scope
        or dec.lifecycle_state != LifecycleState.APPROVED
    ):
        diffs.append(f"decisão '{SEED_DECISION_ID}' ausente ou alterada")

    rels = [r for r in repo.list_relations(SEED_PROJECT_ID) if r.id == SEED_RELATION_ID]
    if (
        not rels
        or rels[0].from_entity_type != exp_rel.from_entity_type
        or rels[0].from_entity_id != exp_rel.from_entity_id
        or rels[0].to_entity_type != exp_rel.to_entity_type
        or rels[0].to_entity_id != exp_rel.to_entity_id
        or rels[0].relation_type != exp_rel.relation_type
    ):
        diffs.append(f"relação '{SEED_RELATION_ID}' ausente ou alterada")

    return diffs


def _run_seed(target: Path) -> int:
    db = Database(target)
    repo = CockpitRepository(db)
    gov = GovernanceService(repo)
    expected = _expected_seed_entities()

    if repo.get_project(SEED_PROJECT_ID) is not None:
        diffs = _check_existing_seed(repo, expected)
        if not diffs:
            print(f"[playground] Cenário já inicializado e íntegro em: {target}")
            return 0
        return _fail(
            "Cenário do Playground parcial ou divergente: " + "; ".join(diffs),
            target,
            "Execute 'python scripts/playground.py reset' (com o servidor parado) para recriar o Playground.",
        )

    if repo.list_projects():
        return _fail(
            "O Playground já possui projetos pré-existentes antes da inicialização da seed.",
            target,
            "Execute 'python scripts/playground.py reset' para limpar o Playground antes de rodar 'seed'.",
        )

    for orphan_id in (
        SEED_STAGE_ID,
        SEED_FACT_ID,
        SEED_CONSTRAINT_ID,
        SEED_CRITERION_ID,
        SEED_DECISION_ID,
    ):
        if (
            repo.get_stage(orphan_id)
            or repo.get_context_item(orphan_id)
            or repo.get_decision(orphan_id)
        ):
            return _fail(
                f"Registro reservado '{orphan_id}' já existe sem o projeto da seed.",
                target,
                "Execute 'python scripts/playground.py reset' para restaurar um estado limpo.",
            )

    exp_project: Project = expected["project"]  # type: ignore[assignment]
    exp_stage: Stage = expected["stage"]  # type: ignore[assignment]
    exp_items: list[ContextItem] = expected["items"]  # type: ignore[assignment]
    exp_dec: Decision = expected["decision"]  # type: ignore[assignment]
    exp_rel: ContextRelation = expected["relation"]  # type: ignore[assignment]

    gov.register_project(exp_project)
    gov.register_stage(exp_stage)
    for item in exp_items:
        gov.register_context_item(item)
        gov.update_context_item_state(item.id, lifecycle_state=LifecycleState.APPROVED)
    gov.register_decision(exp_dec)
    repo.create_relation(exp_rel)

    print(f"[playground] Cenário demonstrativo criado com sucesso em: {target}")
    return 0


def _run_reset(target: Path) -> int:
    candidates = [Path(f"{target}-wal"), Path(f"{target}-shm"), target]
    existing = [p for p in candidates if p.exists()]
    removed: list[Path] = []

    for path in existing:
        try:
            path.unlink()
            removed.append(path)
        except OSError as exc:
            removed_str = ", ".join(str(p) for p in removed) or "nenhum"
            return _fail(
                f"Falha ao remover '{path}': {exc}. "
                f"Arquivos já removidos nesta tentativa: {removed_str}. "
                "O Playground pode estar parcialmente removido.",
                target,
                "Encerre o servidor Uvicorn antes de executar 'reset' novamente.",
            )

    # Somente após remoção integral bem-sucedida, recria o banco com schema/migrations oficiais.
    Database(target)
    print(f"[playground] Playground reiniciado com schema oficial em: {target}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="playground",
        description="Gerencia o banco isolado de testes manuais (data/cockpit-playground.db).",
    )
    parser.add_argument("command", choices=["seed", "reset"], help="Operação a executar.")
    parser.add_argument(
        "--db-path",
        default=None,
        help="Opcional apenas para validação; Política B aceita exclusivamente o Playground.",
    )
    return parser


def main(argv: list[str] | None = None, *, env: Mapping[str, str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    environ = os.environ if env is None else env

    target = _validate_playground_target(args.db_path, environ)
    if target is None:
        return 1

    if args.command == "seed":
        return _run_seed(target)
    return _run_reset(target)


if __name__ == "__main__":
    raise SystemExit(main())
