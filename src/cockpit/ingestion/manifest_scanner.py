"""Leitor determinístico read-only de pyproject.toml e package.json (Marco 4A — ADR-013/014)."""

from __future__ import annotations

import hashlib
import json
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from cockpit.domain.enums import CandidateStatus, ContextItemType
from cockpit.domain.models import DiscoveredCandidate
from cockpit.domain.security import compute_content_hash, detect_secrets
from cockpit.services.repo_root_guard import (
    RepoRootValidationError,
    read_regular_file_secure,
    resolve_contained_path,
    validate_trusted_source_root,
)


class InvalidManifestError(ValueError):
    """Manifesto estruturalmente inválido (ex.: raiz não-objeto em package.json)."""

_IGNORED_DIRS: frozenset[str] = frozenset(
    {".git", "node_modules", ".venv", "venv", "dist", "build", "__pycache__", ".mypy_cache", ".pytest_cache"}
)
_TARGET_MANIFESTS: tuple[str, ...] = ("pyproject.toml", "package.json")
MAX_MANIFEST_BYTES = 1_048_576  # 1 MiB para arquivos de manifesto (pyproject.toml / package.json)


@dataclass
class ScanReport:
    """Resultado estruturado da varredura read-only (sem escrita automática em context_items)."""

    source_root: str
    candidates: list[DiscoveredCandidate] = field(default_factory=list)
    skipped_files: list[str] = field(default_factory=list)
    secret_blocked: list[str] = field(default_factory=list)


def _is_ignored_name(name: str) -> bool:
    lower = name.lower()
    return lower == ".env" or lower.startswith(".env.") or name in _IGNORED_DIRS


def _resolve_within_root(path: Path, root: Path) -> Path | None:
    """Resolve o caminho dentro de ``root`` rejeitando traversal, symlinks e junctions."""
    try:
        rel = path.relative_to(root)
        return resolve_contained_path(root, rel)
    except (RepoRootValidationError, OSError, ValueError):
        return None


def _iter_manifest_files(root: Path) -> tuple[list[tuple[Path, str]], list[str]]:
    """Localiza pyproject.toml e package.json na raiz e em 1 nível de subdiretório, com guardrails."""
    found: list[tuple[Path, str]] = []
    skipped: list[str] = []

    dirs_to_check: list[Path] = [root]
    for child in sorted(root.iterdir(), key=lambda p: p.name):
        if _is_ignored_name(child.name):
            continue
        if child.is_dir():
            resolved_dir = _resolve_within_root(child, root)
            if resolved_dir is None or not resolved_dir.is_dir():
                skipped.append(f"{child.name} (symlink ou caminho inválido fora da raiz autorizada)")
                continue
            dirs_to_check.append(resolved_dir)

    for directory in dirs_to_check:
        for manifest_name in _TARGET_MANIFESTS:
            candidate_file = directory / manifest_name
            if not candidate_file.exists() and not candidate_file.is_symlink():
                continue
            resolved_file = _resolve_within_root(candidate_file, root)
            if resolved_file is None or not resolved_file.is_file():
                rel_raw = candidate_file.relative_to(root).as_posix()
                skipped.append(f"{rel_raw} (link inválido ou fora da raiz autorizada)")
                continue
            rel_path = resolved_file.relative_to(root).as_posix()
            found.append((resolved_file, rel_path))

    return found, skipped


def _make_candidate(
    *,
    project_id: str,
    source_root: str,
    relative_path: str,
    source_hash: str,
    candidate_type: ContextItemType,
    title: str,
    payload: dict[str, Any],
    excerpt: str,
    scope: list[str],
) -> tuple[DiscoveredCandidate | None, str | None]:
    """Cria candidato após validar ausência de segredos; calcula excerpt_hash do trecho."""
    findings = detect_secrets({"title": title, "payload": payload, "excerpt": excerpt}, relative_path)
    if findings:
        rules = ", ".join(sorted({f.rule_name for f in findings}))
        return None, f"{relative_path}::{title} ({rules})"
    excerpt_hash = compute_content_hash({"excerpt": excerpt, "payload": payload})
    return (
        DiscoveredCandidate(
            project_id=project_id,
            source_root=source_root,
            relative_path=relative_path,
            source_hash=source_hash,
            excerpt=excerpt,
            excerpt_hash=excerpt_hash,
            candidate_type=candidate_type,
            title=title,
            payload=payload,
            scope=scope,
            status=CandidateStatus.SUGGESTED,
        ),
        None,
    )


def _extract_from_pyproject(
    project_id: str, source_root: str, file_path: Path, relative_path: str
) -> tuple[list[DiscoveredCandidate], list[str]]:
    raw_bytes = read_regular_file_secure(Path(source_root), relative_path, max_bytes=MAX_MANIFEST_BYTES)
    file_hash = f"sha256:{hashlib.sha256(raw_bytes).hexdigest()}"
    data: dict[str, Any] = tomllib.loads(raw_bytes.decode("utf-8"))

    proj = data.get("project", {}) if isinstance(data.get("project"), dict) else {}
    tool = data.get("tool", {}) if isinstance(data.get("tool"), dict) else {}
    candidates: list[DiscoveredCandidate] = []
    blocked: list[str] = []

    # 1. Versão mínima do Python (alto sinal decisório: restringe sintaxe/APIs)
    req_py = proj.get("requires-python")
    if isinstance(req_py, str) and req_py.strip():
        cand, err = _make_candidate(
            project_id=project_id,
            source_root=source_root,
            relative_path=relative_path,
            source_hash=file_hash,
            candidate_type=ContextItemType.CONSTRAINT,
            title=f"Restrição de runtime Python ({relative_path})",
            payload={"requires_python": req_py.strip(), "manifest": relative_path},
            excerpt=f'requires-python = "{req_py.strip()}"',
            scope=["python", "backend"],
        )
        if cand:
            candidates.append(cand)
        elif err:
            blocked.append(err)

    # 2. Dependências principais declaradas
    deps = proj.get("dependencies")
    if isinstance(deps, list) and deps:
        clean_deps = [str(d).strip() for d in deps if str(d).strip()]
        if clean_deps:
            cand, err = _make_candidate(
                project_id=project_id,
                source_root=source_root,
                relative_path=relative_path,
                source_hash=file_hash,
                candidate_type=ContextItemType.HARD_FACT,
                title=f"Dependências principais Python ({relative_path})",
                payload={"dependencies": clean_deps, "manifest": relative_path},
                excerpt="dependencies = " + json.dumps(clean_deps, ensure_ascii=False),
                scope=["python", "backend", "dependencies"],
            )
            if cand:
                candidates.append(cand)
            elif err:
                blocked.append(err)

    # 3. Configuração de testes/qualidade (pytest / ruff)
    quality_cfg: dict[str, Any] = {}
    if isinstance(tool.get("pytest"), dict):
        quality_cfg["pytest"] = tool["pytest"]
    if isinstance(tool.get("ruff"), dict):
        quality_cfg["ruff"] = tool["ruff"]
    if quality_cfg:
        cand, err = _make_candidate(
            project_id=project_id,
            source_root=source_root,
            relative_path=relative_path,
            source_hash=file_hash,
            candidate_type=ContextItemType.HARD_FACT,
            title=f"Configuração de testes e lint Python ({relative_path})",
            payload={"tools": sorted(quality_cfg.keys()), "config": quality_cfg, "manifest": relative_path},
            excerpt=json.dumps(quality_cfg, ensure_ascii=False, sort_keys=True),
            scope=["python", "testing", "quality"],
        )
        if cand:
            candidates.append(cand)
        elif err:
            blocked.append(err)

    return candidates, blocked


def _extract_from_package_json(
    project_id: str, source_root: str, file_path: Path, relative_path: str
) -> tuple[list[DiscoveredCandidate], list[str]]:
    raw_bytes = read_regular_file_secure(Path(source_root), relative_path, max_bytes=MAX_MANIFEST_BYTES)
    file_hash = f"sha256:{hashlib.sha256(raw_bytes).hexdigest()}"
    raw_loaded = json.loads(raw_bytes.decode("utf-8"))
    if not isinstance(raw_loaded, dict):
        raise InvalidManifestError("package.json deve conter um objeto JSON na raiz.")
    data: dict[str, Any] = raw_loaded

    candidates: list[DiscoveredCandidate] = []
    blocked: list[str] = []

    # 1. Scripts de teste, build e lint (alto sinal decisório)
    scripts = data.get("scripts")
    if isinstance(scripts, dict) and scripts:
        key_scripts = {
            k: str(v)
            for k, v in scripts.items()
            if k in ("test", "build", "lint", "typecheck", "dev")
        }
        if key_scripts:
            cand, err = _make_candidate(
                project_id=project_id,
                source_root=source_root,
                relative_path=relative_path,
                source_hash=file_hash,
                candidate_type=ContextItemType.HARD_FACT,
                title=f"Comandos de teste e build ({relative_path})",
                payload={"scripts": key_scripts, "manifest": relative_path},
                excerpt=json.dumps(key_scripts, ensure_ascii=False, sort_keys=True),
                scope=["frontend", "testing", "build"],
            )
            if cand:
                candidates.append(cand)
            elif err:
                blocked.append(err)

    # 2. Dependências principais de runtime
    deps = data.get("dependencies")
    if isinstance(deps, dict) and deps:
        clean_deps = {str(k): str(v) for k, v in sorted(deps.items())}
        cand, err = _make_candidate(
            project_id=project_id,
            source_root=source_root,
            relative_path=relative_path,
            source_hash=file_hash,
            candidate_type=ContextItemType.HARD_FACT,
            title=f"Dependências principais JS/TS ({relative_path})",
            payload={"dependencies": clean_deps, "manifest": relative_path},
            excerpt=json.dumps(clean_deps, ensure_ascii=False, sort_keys=True),
            scope=["frontend", "dependencies"],
        )
        if cand:
            candidates.append(cand)
        elif err:
            blocked.append(err)

    return candidates, blocked


def scan_project_manifests(project_id: str, root_dir: str | Path) -> ScanReport:
    """Inspeciona pyproject.toml e package.json de forma 100% read-only dentro da raiz autorizada."""
    root = validate_trusted_source_root(root_dir)

    report = ScanReport(source_root=str(root))
    manifest_files, skipped = _iter_manifest_files(root)
    report.skipped_files.extend(skipped)

    for file_path, rel_path in manifest_files:
        try:
            if file_path.name == "pyproject.toml":
                cands, blocked = _extract_from_pyproject(project_id, str(root), file_path, rel_path)
            elif file_path.name == "package.json":
                cands, blocked = _extract_from_package_json(project_id, str(root), file_path, rel_path)
            else:
                continue
        except (
            RepoRootValidationError,
            InvalidManifestError,
            OSError,
            UnicodeDecodeError,
            tomllib.TOMLDecodeError,
            json.JSONDecodeError,
        ) as exc:
            report.skipped_files.append(f"{rel_path} (manifesto inválido: {exc})")
            continue
        report.candidates.extend(cands)
        report.secret_blocked.extend(blocked)

    return report


def infer_manifest_selector(relative_path: str, title: str, excerpt: str) -> str | None:
    """Infere o seletor determinístico de um candidato de manifesto (ADR-016)."""
    if excerpt.startswith("requires-python = "):
        return "pyproject.requires-python"
    if excerpt.startswith("dependencies = "):
        return "pyproject.dependencies"
    if title.startswith("Configuração de testes e lint Python"):
        return "pyproject.quality"
    if title.startswith("Comandos de teste e build"):
        return "package.scripts"
    if title.startswith("Dependências principais JS/TS"):
        return "package.dependencies"
    return None


def extract_manifest_selector_excerpt(
    file_path: Path,
    relative_path: str,
    selector: str,
    *,
    source_root: str | Path | None = None,
) -> tuple[str | None, str | None, str | None]:
    """Lê o arquivo uma única vez via primitiva segura e extrai (file_hash, excerpt, excerpt_hash)."""
    try:
        if source_root is not None:
            raw_bytes = read_regular_file_secure(
                source_root, relative_path, max_bytes=MAX_MANIFEST_BYTES
            )
        else:
            rel_parts = Path(relative_path.replace("\\", "/")).parts
            inferred_root = file_path
            for _ in rel_parts:
                inferred_root = inferred_root.parent
            raw_bytes = read_regular_file_secure(
                inferred_root, relative_path, max_bytes=MAX_MANIFEST_BYTES
            )
    except (RepoRootValidationError, OSError, ValueError):
        return None, None, None

    file_hash = f"sha256:{hashlib.sha256(raw_bytes).hexdigest()}"

    try:
        if selector.startswith("pyproject."):
            data = tomllib.loads(raw_bytes.decode("utf-8"))
            proj = data.get("project", {}) if isinstance(data.get("project"), dict) else {}
            tool = data.get("tool", {}) if isinstance(data.get("tool"), dict) else {}

            if selector == "pyproject.requires-python":
                req_py = proj.get("requires-python")
                if not isinstance(req_py, str) or not req_py.strip():
                    return file_hash, None, None
                excerpt = f'requires-python = "{req_py.strip()}"'
                payload = {"requires_python": req_py.strip(), "manifest": relative_path}
                return file_hash, excerpt, compute_content_hash({"excerpt": excerpt, "payload": payload})

            if selector == "pyproject.dependencies":
                deps = proj.get("dependencies")
                if not isinstance(deps, list) or not deps:
                    return file_hash, None, None
                clean_deps = [str(d).strip() for d in deps if str(d).strip()]
                if not clean_deps:
                    return file_hash, None, None
                excerpt = "dependencies = " + json.dumps(clean_deps, ensure_ascii=False)
                payload = {"dependencies": clean_deps, "manifest": relative_path}
                return file_hash, excerpt, compute_content_hash({"excerpt": excerpt, "payload": payload})

            if selector == "pyproject.quality":
                quality_cfg: dict[str, Any] = {}
                if isinstance(tool.get("pytest"), dict):
                    quality_cfg["pytest"] = tool["pytest"]
                if isinstance(tool.get("ruff"), dict):
                    quality_cfg["ruff"] = tool["ruff"]
                if not quality_cfg:
                    return file_hash, None, None
                excerpt = json.dumps(quality_cfg, ensure_ascii=False, sort_keys=True)
                payload = {
                    "tools": sorted(quality_cfg.keys()),
                    "config": quality_cfg,
                    "manifest": relative_path,
                }
                return file_hash, excerpt, compute_content_hash({"excerpt": excerpt, "payload": payload})

        elif selector.startswith("package."):
            raw_loaded = json.loads(raw_bytes.decode("utf-8"))
            if not isinstance(raw_loaded, dict):
                return file_hash, None, None

            if selector == "package.scripts":
                scripts = raw_loaded.get("scripts")
                if not isinstance(scripts, dict) or not scripts:
                    return file_hash, None, None
                key_scripts = {
                    k: str(v)
                    for k, v in scripts.items()
                    if k in ("test", "build", "lint", "typecheck", "dev")
                }
                if not key_scripts:
                    return file_hash, None, None
                excerpt = json.dumps(key_scripts, ensure_ascii=False, sort_keys=True)
                payload = {"scripts": key_scripts, "manifest": relative_path}
                return file_hash, excerpt, compute_content_hash({"excerpt": excerpt, "payload": payload})

            if selector == "package.dependencies":
                deps = raw_loaded.get("dependencies")
                if not isinstance(deps, dict) or not deps:
                    return file_hash, None, None
                clean_deps = {str(k): str(v) for k, v in sorted(deps.items())}
                excerpt = json.dumps(clean_deps, ensure_ascii=False, sort_keys=True)
                payload = {"dependencies": clean_deps, "manifest": relative_path}
                return file_hash, excerpt, compute_content_hash({"excerpt": excerpt, "payload": payload})
    except (UnicodeDecodeError, ValueError, tomllib.TOMLDecodeError):
        return file_hash, None, None

    return file_hash, None, None
