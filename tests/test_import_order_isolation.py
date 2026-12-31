from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent


def _run_clean_import(code: str) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PYTHONPATH"] = str(REPO_ROOT / "src")
    return subprocess.run(
        [sys.executable, "-c", code],
        cwd=str(REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )


@pytest.mark.parametrize(
    "snippet",
    [
        "import cockpit.ingestion.skill_resources as m; assert hasattr(m, 'load_verified_skill_resource')",
        "import cockpit.ingestion.manifest_scanner as m; assert hasattr(m, 'scan_project_manifests')",
        (
            "import cockpit.ingestion as m; "
            "assert set(m.__all__) == {'ScanReport', 'scan_project_manifests'}; "
            "assert m.ScanReport is not None and callable(m.scan_project_manifests)"
        ),
        (
            "import cockpit.services as m; "
            "assert set(m.__all__) == {'ContextCompiler', 'GovernanceService'}; "
            "assert m.ContextCompiler is not None and m.GovernanceService is not None"
        ),
        "import cockpit.services.governance as m; assert hasattr(m, 'GovernanceService')",
    ],
)
def test_clean_subprocess_import_order_isolation(snippet: str) -> None:
    res = _run_clean_import(snippet)
    assert res.returncode == 0


def test_pep562_unknown_attribute_raises_literal_attribute_error() -> None:
    import cockpit.ingestion as ingestion_pkg
    import cockpit.services as services_pkg

    with pytest.raises(
        AttributeError,
        match=r"^module 'cockpit\.ingestion' has no attribute 'nonexistent_symbol'$",
    ):
        _ = ingestion_pkg.nonexistent_symbol

    with pytest.raises(
        AttributeError,
        match=r"^module 'cockpit\.services' has no attribute 'nonexistent_symbol'$",
    ):
        _ = services_pkg.nonexistent_symbol
