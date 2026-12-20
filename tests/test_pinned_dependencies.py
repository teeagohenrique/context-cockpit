"""Testes de consistência do lockfile de CI (OpenSSF Scorecard — Pinned-Dependencies)."""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

from packaging.requirements import Requirement
from packaging.version import Version

ROOT = Path(__file__).resolve().parent.parent
PYPROJECT = ROOT / "pyproject.toml"
REQUIREMENTS_CI = ROOT / "requirements-ci.txt"
REQUIREMENTS_CI_BUILD = ROOT / "requirements-ci-build.in"
CI_WORKFLOW = ROOT / ".github" / "workflows" / "ci.yml"
CONTRIBUTING = ROOT / "CONTRIBUTING.md"

EXPECTED_REGEN_CMD = (
    "uv pip compile pyproject.toml requirements-ci-build.in "
    "--extra api --extra dev --extra mcp --universal --generate-hashes "
    "--python-version 3.11 --no-annotate -o requirements-ci.txt"
)


def _normalize_pkg_name(raw_name: str) -> str:
    """Normaliza um nome de pacote segundo PEP 503."""
    return re.sub(r"[-_.]+", "-", raw_name.strip()).lower()


def _parse_requirements_ci(text: str) -> dict[str, tuple[Version, list[str]]]:
    """Retorna {pkg_normalizado: (Version, [hashes_sha256])} para cada entrada de requirements-ci.txt."""
    entries: dict[str, tuple[Version, list[str]]] = {}
    current_pkg: str | None = None
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("--hash="):
            assert current_pkg is not None, f"Hash órfão encontrado em requirements-ci.txt: {line}"
            clean_hash = line.rstrip("\\").strip()
            entries[current_pkg][1].append(clean_hash)
            continue
        assert "==" in line, f"Dependência sem versão exata (==) em requirements-ci.txt: {line}"
        name_part, rest = line.split("==", 1)
        version_str = rest.split(";", 1)[0].rstrip("\\").strip()
        pkg_name = _normalize_pkg_name(name_part)
        current_pkg = pkg_name
        entries[pkg_name] = (Version(version_str), [])
    return entries


def _find_pin_mismatches(
    expected_specs: list[str],
    pinned: dict[str, tuple[Version, list[str]]],
) -> list[str]:
    """Verifica se cada requisito PEP 508 está presente no lockfile e com versão compatível."""
    issues: list[str] = []
    for raw_spec in expected_specs:
        req = Requirement(raw_spec)
        pkg_name = _normalize_pkg_name(req.name)
        if pkg_name not in pinned:
            issues.append(f"ausente: {raw_spec}")
            continue
        pinned_version, _ = pinned[pkg_name]
        if req.specifier and not req.specifier.contains(pinned_version, prereleases=True):
            issues.append(
                f"incompatível: {raw_spec} não aceita versão pinada {pkg_name}=={pinned_version}"
            )
    return issues


def test_requirements_ci_pins_all_pyproject_dependencies_with_compatible_versions_and_hashes() -> None:
    """Todas as dependências diretas de pyproject.toml devem estar pinadas com versão compatível e SHA-256."""
    assert REQUIREMENTS_CI.is_file(), "requirements-ci.txt não encontrado na raiz do repositório."

    pyproject_data = tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))
    expected_specs: list[str] = []
    expected_specs.extend(pyproject_data.get("build-system", {}).get("requires", []))
    project = pyproject_data.get("project", {})
    expected_specs.extend(project.get("dependencies", []))
    for extra in ("api", "dev", "mcp"):
        expected_specs.extend(project.get("optional-dependencies", {}).get(extra, []))

    pinned = _parse_requirements_ci(REQUIREMENTS_CI.read_text(encoding="utf-8"))
    assert len(pinned) > 0

    for pkg, (_, hashes) in pinned.items():
        assert hashes, f"Pacote '{pkg}' em requirements-ci.txt não possui nenhum --hash=sha256:."
        assert all(
            h.startswith("--hash=sha256:") and len(h) == len("--hash=sha256:") + 64
            for h in hashes
        ), f"Hash SHA-256 inválido em '{pkg}'."

    issues = _find_pin_mismatches(expected_specs, pinned)
    assert not issues, f"Inconsistências entre pyproject.toml e requirements-ci.txt: {issues}"


def test_pinned_version_mismatch_is_detected() -> None:
    """Teste negativo: faixa incompatível em pyproject.toml (ex.: fastapi>=1.0,<2.0) deve falhar."""
    pinned = _parse_requirements_ci(REQUIREMENTS_CI.read_text(encoding="utf-8"))
    issues = _find_pin_mismatches(["fastapi>=1.0,<2.0"], pinned)
    assert len(issues) == 1
    assert "incompatível" in issues[0]
    assert "fastapi" in issues[0]


def test_regeneration_command_and_build_input_file_are_consistent() -> None:
    """requirements-ci-build.in deve cobrir build-system.requires e constar no comando documentado."""
    assert REQUIREMENTS_CI_BUILD.is_file(), "requirements-ci-build.in não encontrado na raiz."
    build_lines = [
        line.strip()
        for line in REQUIREMENTS_CI_BUILD.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]
    pyproject_data = tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))
    for build_req in pyproject_data.get("build-system", {}).get("requires", []):
        assert build_req in build_lines, (
            f"Dependência de build '{build_req}' ausente em requirements-ci-build.in."
        )

    assert EXPECTED_REGEN_CMD in REQUIREMENTS_CI.read_text(encoding="utf-8")
    assert EXPECTED_REGEN_CMD in CONTRIBUTING.read_text(encoding="utf-8")


def test_ci_workflow_uses_require_hashes_and_no_unpinned_pip_upgrade() -> None:
    """ci.yml deve instalar dependências Python via --require-hashes e sem pip install --upgrade pip."""
    ci_text = CI_WORKFLOW.read_text(encoding="utf-8")
    assert "pip install --upgrade pip" not in ci_text
    assert "python -m pip install --require-hashes -r requirements-ci.txt" in ci_text
    assert "python -m pip install --no-deps --no-build-isolation -e ." in ci_text
