"""Testes de consistência do lockfile de CI (OpenSSF Scorecard — Pinned-Dependencies)."""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PYPROJECT = ROOT / "pyproject.toml"
REQUIREMENTS_CI = ROOT / "requirements-ci.txt"
CI_WORKFLOW = ROOT / ".github" / "workflows" / "ci.yml"


def _normalize_pkg_name(raw_spec: str) -> str:
    """Extrai e normaliza o nome PEP 503 de um especificador de dependência."""
    base = re.split(r"[\s\[<>=!~;]", raw_spec.strip(), maxsplit=1)[0]
    return re.sub(r"[-_.]+", "-", base).lower()


def _parse_requirements_ci(text: str) -> dict[str, list[str]]:
    """Retorna {pkg_normalizado: [hashes_sha256]} para cada entrada de requirements-ci.txt."""
    entries: dict[str, list[str]] = {}
    current_pkg: str | None = None
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("--hash="):
            assert current_pkg is not None, f"Hash órfão encontrado em requirements-ci.txt: {line}"
            clean_hash = line.rstrip("\\").strip()
            entries[current_pkg].append(clean_hash)
            continue
        assert "==" in line, f"Dependência sem versão exata (==) em requirements-ci.txt: {line}"
        pkg_name = _normalize_pkg_name(line.split("==", 1)[0])
        current_pkg = pkg_name
        entries.setdefault(pkg_name, [])
    return entries


def test_requirements_ci_pins_all_pyproject_dependencies_with_sha256_hashes() -> None:
    """Todas as dependências diretas de pyproject.toml (runtime, api, dev, build) devem estar pinadas com hash."""
    assert REQUIREMENTS_CI.is_file(), "requirements-ci.txt não encontrado na raiz do repositório."

    pyproject_data = tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))
    expected_specs: list[str] = []
    expected_specs.extend(pyproject_data.get("build-system", {}).get("requires", []))
    project = pyproject_data.get("project", {})
    expected_specs.extend(project.get("dependencies", []))
    for extra in ("api", "dev"):
        expected_specs.extend(project.get("optional-dependencies", {}).get(extra, []))

    pinned = _parse_requirements_ci(REQUIREMENTS_CI.read_text(encoding="utf-8"))
    assert len(pinned) > 0

    for pkg, hashes in pinned.items():
        assert hashes, f"Pacote '{pkg}' em requirements-ci.txt não possui nenhum --hash=sha256:."
        assert all(
            h.startswith("--hash=sha256:") and len(h) == len("--hash=sha256:") + 64
            for h in hashes
        ), f"Hash SHA-256 inválido em '{pkg}'."

    missing = [
        _normalize_pkg_name(spec)
        for spec in expected_specs
        if _normalize_pkg_name(spec) not in pinned
    ]
    assert not missing, f"Dependências de pyproject.toml ausentes em requirements-ci.txt: {missing}"


def test_ci_workflow_uses_require_hashes_and_no_unpinned_pip_upgrade() -> None:
    """ci.yml deve instalar dependências Python via --require-hashes e sem pip install --upgrade pip."""
    ci_text = CI_WORKFLOW.read_text(encoding="utf-8")
    assert "pip install --upgrade pip" not in ci_text
    assert "python -m pip install --require-hashes -r requirements-ci.txt" in ci_text
    assert "python -m pip install --no-deps --no-build-isolation -e ." in ci_text
