"""Base limpa determinística de ``f7b71d94`` + compilação via Context Engine v2 da ``main``."""

from __future__ import annotations

import contextlib
import hashlib
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

BASE_SHA = "f7b71d94c670dc3b573e82058273bfbb2a4a41eb"
SEED_VERSION = "f7b71d94-clean-v1"
CLEAN_PROJECT_ID = "prj_h1_f7b71d94"
CLEAN_STAGE_ID = "stg_h1_f7b71d94"
_FIXED_SEED_TIMESTAMP = "2026-12-21T00:00:00+00:00"


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _ensure_main_src_on_sys_path(repo_root: Path) -> None:
    src_str = str((repo_root / "src").resolve())
    if src_str in sys.path:
        sys.path.remove(src_str)
    sys.path.insert(0, src_str)


def _extract_baseline_checkout(repo_root: Path, dest_dir: Path) -> None:
    dest_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="h1-seed-arch-") as tmp_arch:
        tar_path = Path(tmp_arch) / "base.tar"
        subprocess.run(
            ["git", "archive", "--format=tar", "-o", str(tar_path), BASE_SHA],
            cwd=str(repo_root),
            stdin=subprocess.DEVNULL,
            check=True,
        )
        subprocess.run(
            ["tar", "-xf", str(tar_path), "-C", str(dest_dir)],
            stdin=subprocess.DEVNULL,
            check=True,
        )


def build_and_compile_clean_f7b71d94_context(
    *,
    repo_root: Path,
    db_copy: Path,
    budget_limit: int = 8000,
    baseline_dir: Path | None = None,
) -> tuple[str, float, dict[str, Any]]:
    """Constrói banco descartável limpo em ``%TEMP%`` e compila via ``ContextCompiler`` da ``main``."""
    _ensure_main_src_on_sys_path(repo_root)

    from cockpit.domain.enums import (  # noqa: PLC0415
        ContextItemType,
        LifecycleState,
        RouteType,
        ServiceStatus,
        StageStatus,
        VerificationState,
    )
    from cockpit.domain.models import ContextItem, Decision, Project, Stage  # noqa: PLC0415
    from cockpit.domain.security import compute_content_hash  # noqa: PLC0415
    from cockpit.repositories.database import Database  # noqa: PLC0415
    from cockpit.repositories.store import CockpitRepository  # noqa: PLC0415
    from cockpit.services.compiler import ContextCompiler  # noqa: PLC0415

    t0 = time.monotonic()
    if db_copy.exists():
        db_copy.unlink()

    temp_checkout: Path | None = None
    try:
        if baseline_dir is None:
            temp_checkout = Path(tempfile.mkdtemp(prefix="h1-seed-f7b71d94-"))
            _extract_baseline_checkout(repo_root, temp_checkout)
            scan_root = temp_checkout
        else:
            scan_root = baseline_dir

        db = Database(db_copy)
        repo = CockpitRepository(db)

        repo.create_project(
            Project(
                id=CLEAN_PROJECT_ID,
                name="context-cockpit",
                north_star=(
                    "Camada local-first de governança de contexto e compilação determinística "
                    "em Python para desenvolvimento assistido por IA."
                ),
                description=(
                    "Baseline f7b71d94 do Context Cockpit: domínio Pydantic v2, persistência SQLite, "
                    "compilador determinístico de 6 passagens, ingestão read-only e autonomia governada."
                ),
                source_root=str(scan_root),
                created_at=_FIXED_SEED_TIMESTAMP,
                updated_at=_FIXED_SEED_TIMESTAMP,
            )
        )

        repo.create_stage(
            Stage(
                id=CLEAN_STAGE_ID,
                project_id=CLEAN_PROJECT_ID,
                title="Evolução governada do núcleo Python do Context Cockpit (baseline f7b71d94)",
                objective=(
                    "Evoluir módulos de domínio, serviços, ingestão, exportação e API local do "
                    "Context Cockpit mantendo determinismo, comportamento fail-closed e testes verdes."
                ),
                scope=["src/cockpit/", "tests/"],
                done_criteria=[
                    "Todos os testes pytest afetados passam sem regressões",
                    "ruff check limpo nos arquivos Python modificados",
                    "Comportamento determinístico e fail-closed preservado",
                ],
                status=StageStatus.ACTIVE,
                created_at=_FIXED_SEED_TIMESTAMP,
                updated_at=_FIXED_SEED_TIMESTAMP,
            )
        )

        # Ingestão real read-only de manifestos sobre o checkout limpo de f7b71d94
        # (promovendo apenas fatos Python/backend relevantes, sem ruído frontend).
        from cockpit.ingestion.manifest_scanner import scan_project_manifests  # noqa: PLC0415

        scan_report = scan_project_manifests(CLEAN_PROJECT_ID, scan_root)
        item_count = 0
        for idx, cand in enumerate(scan_report.candidates):
            if cand.relative_path != "pyproject.toml":
                continue
            payload = dict(cand.payload)
            item_id = f"ctx_seed_manifest_{idx + 1}"
            repo.create_context_item(
                ContextItem(
                    id=item_id,
                    project_id=CLEAN_PROJECT_ID,
                    stage_id=CLEAN_STAGE_ID,
                    item_type=ContextItemType.HARD_FACT,
                    title=cand.title,
                    payload=payload,
                    scope=["pyproject.toml", "src/cockpit/"],
                    lifecycle_state=LifecycleState.APPROVED,
                    verification_state=VerificationState.VERIFIED,
                    mandatory=False,
                    author="human",
                    version=1,
                    content_hash=compute_content_hash(payload),
                    created_at=_FIXED_SEED_TIMESTAMP,
                    updated_at=_FIXED_SEED_TIMESTAMP,
                )
            )
            item_count += 1

        # Fatos e restrições arquiteturais globais extraídos dos 9 ADRs reais de f7b71d94
        # (ADR-002 e ADR-013..ADR-020), sem menção a tarefas T1..T5 ou dicas de solução.
        seed_items: list[tuple[str, ContextItemType, str, dict[str, Any], list[str], bool]] = [
            (
                "ctx_seed_arch_layers",
                ContextItemType.CONSTRAINT,
                "Separação estrita entre núcleo Python e camada HTTP/API (ADR-002)",
                {
                    "summary": (
                        "A camada src/cockpit/api/ expõe rotas FastAPI finas sem regras de negócio; "
                        "toda lógica de domínio, compilação, governança e observabilidade reside em "
                        "domain/, repositories/, services/, export/ e ingestion/."
                    )
                },
                ["src/cockpit/"],
                True,
            ),
            (
                "ctx_seed_fail_closed",
                ContextItemType.CONSTRAINT,
                "Política fail-closed e validação explícita em Pydantic v2 (ADR-019, ADR-020)",
                {
                    "summary": (
                        "Valores ausentes, corrompidos ou não comprovados nunca devem ser convertidos "
                        "silenciosamente em 0 ou ALLOW. Modelos Pydantic v2 e validadores explícitos "
                        "devem rejeitar entradas inválidas ou estados ambíguos em cada fronteira."
                    )
                },
                ["src/cockpit/"],
                True,
            ),
            (
                "ctx_seed_two_graphs",
                ContextItemType.HARD_FACT,
                "Descoberta read-only vs memória aprovada (ADR-013, ADR-014)",
                {
                    "summary": (
                        "src/cockpit/ingestion/ realiza varredura somente-leitura no repositório sem "
                        "mutar context_items automaticamente; promoção e governança ficam nos serviços."
                    )
                },
                ["src/cockpit/ingestion/", "src/cockpit/services/"],
                False,
            ),
            (
                "ctx_seed_codebase_map",
                ContextItemType.HARD_FACT,
                "Organização dos pacotes Python em f7b71d94",
                {
                    "summary": (
                        "Pacotes principais sob src/cockpit/: domain/ (modelos Pydantic v2 e enums), "
                        "repositories/ (SQLite transacional), services/ (compilador, planner, "
                        "governança de egresso, observabilidade, recursos N3), export/ (renderer "
                        "canônico), ingestion/ (manifest_scanner, skill_resources) e api/ (rotas FastAPI)."
                    )
                },
                ["src/cockpit/"],
                False,
            ),
        ]

        for item_id, item_type, title, payload, scope, mandatory in seed_items:
            repo.create_context_item(
                ContextItem(
                    id=item_id,
                    project_id=CLEAN_PROJECT_ID,
                    stage_id=CLEAN_STAGE_ID,
                    item_type=item_type,
                    title=title,
                    payload=payload,
                    scope=scope,
                    lifecycle_state=LifecycleState.APPROVED,
                    verification_state=VerificationState.VERIFIED,
                    mandatory=mandatory,
                    author="human",
                    version=1,
                    content_hash=compute_content_hash(payload),
                    created_at=_FIXED_SEED_TIMESTAMP,
                    updated_at=_FIXED_SEED_TIMESTAMP,
                )
            )
            item_count += 1

        seed_decisions: list[tuple[str, str, str, list[str], bool]] = [
            (
                "dec_seed_determinism",
                "Preservar serialização canônica determinística, hashes e fronteiras de sucessão (ADR-016, ADR-017)",
                (
                    "Operações de compilação e renderização devem produzir saída determinística "
                    "com chaves ordenadas e ordenação estável, preservando a estabilidade de hashes "
                    "SHA-256 e as fronteiras de sucessão e revalidação."
                ),
                ["src/cockpit/"],
                True,
            ),
            (
                "dec_seed_egress_and_n3",
                "Separar local_only vs cloud_allowlisted e manter governança N3 (ADR-018, ADR-020)",
                (
                    "Manter separação estrita entre execução local (local_only) e egresso governado "
                    "(cloud_allowlisted), e preservar na governança N3 de recursos a validação de "
                    "origem Git, path-traversal, symlinks e limites de tamanho."
                ),
                ["src/cockpit/services/", "src/cockpit/ingestion/"],
                False,
            ),
            (
                "dec_seed_telemetry",
                "Escopo local-first e proveniência explícita PROVIDER_REPORTED vs UNAVAILABLE sem métricas DORA (ADR-015)",
                (
                    "O diagnóstico permanece estritamente local-first (sem métricas DORA), "
                    "preservando a distinção explícita de proveniência entre PROVIDER_REPORTED e "
                    "UNAVAILABLE para tokens e custos."
                ),
                ["src/cockpit/services/", "src/cockpit/api/"],
                False,
            ),
        ]

        for dec_id, statement, rationale, scope, mandatory in seed_decisions:
            repo.create_decision(
                Decision(
                    id=dec_id,
                    project_id=CLEAN_PROJECT_ID,
                    stage_id=CLEAN_STAGE_ID,
                    statement=statement,
                    rationale=rationale,
                    scope=scope,
                    author="human",
                    lifecycle_state=LifecycleState.APPROVED,
                    verification_state=VerificationState.VERIFIED,
                    mandatory=mandatory,
                    approved_at=_FIXED_SEED_TIMESTAMP,
                )
            )

        compiler = ContextCompiler(repo)
        compiled = compiler.compile_route(
            stage_id=CLEAN_STAGE_ID,
            route=RouteType.FOCUS,
            budget_limit=budget_limit,
        )
        if compiled.status != ServiceStatus.OK or compiled.blocking_reasons or not compiled.can_approve:
            raise RuntimeError(
                f"Falha ao compilar contexto limpo de f7b71d94: "
                f"status={compiled.status.value}, can_approve={compiled.can_approve}, "
                f"blocking_reasons={compiled.blocking_reasons}"
            )

        elapsed = round(time.monotonic() - t0, 3)
        db_sha = _sha256_file(db_copy)
        db_bytes = db_copy.stat().st_size
        with contextlib.closing(
            sqlite3.connect(f"{db_copy.resolve().as_uri()}?mode=ro", uri=True)
        ) as conn:
            user_version = int(conn.execute("PRAGMA user_version").fetchone()[0])

        rendered_md = compiled.markdown_render
        db_meta: dict[str, Any] = {
            "seed_version": SEED_VERSION,
            "compiled_context_sha256": _sha256_bytes(rendered_md.encode("utf-8")),
            "compiled_estimated_tokens": compiled.estimated_tokens,
            "compiled_item_count": item_count,
            "db_copy_sha256": db_sha,
            "db_copy_bytes": db_bytes,
            "db_copy_user_version": user_version,
        }
        return rendered_md, elapsed, db_meta
    finally:
        if temp_checkout is not None and temp_checkout.exists():
            shutil.rmtree(temp_checkout, ignore_errors=True)
