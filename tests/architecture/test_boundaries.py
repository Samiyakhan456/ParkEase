"""Module boundary rules (spec 6.2), enforced with import-linter (mandatory test 14)."""

import os
import shutil
import subprocess
import sys
from pathlib import Path

import grimp
import pytest

from tests.architecture.contracts import ModuleBoundariesContract

ROOT = Path(__file__).resolve().parents[2]
FIXTURES = Path(__file__).resolve().parent / "fixtures"


def test_the_project_keeps_every_import_contract() -> None:
    lint_imports = shutil.which("lint-imports") or str(Path(sys.executable).parent / "lint-imports")
    result = subprocess.run(
        [lint_imports], cwd=ROOT, capture_output=True, text=True, timeout=120, check=False
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "0 broken" in result.stdout


@pytest.fixture
def fake_graph(monkeypatch: pytest.MonkeyPatch) -> grimp.ImportGraph:
    monkeypatch.syspath_prepend(str(FIXTURES))
    return grimp.build_graph("fakeapp", cache_dir=None)


def _contract() -> ModuleBoundariesContract:
    return ModuleBoundariesContract(
        name="fixture",
        session_options={"root_packages": ["fakeapp"]},
        contract_options={
            "modules_package": "fakeapp.modules",
            "public_submodules": ["service", "schemas"],
        },
    )


def test_contract_flags_a_module_reaching_into_another_modules_models(
    fake_graph: grimp.ImportGraph,
) -> None:
    check = _contract().check(fake_graph, verbose=False)
    assert not check.kept
    assert [(v["importer"], v["imported"]) for v in check.metadata["violations"]] == [
        ("fakeapp.modules.beta.router", "fakeapp.modules.alpha.models")
    ]


def test_contract_allows_service_imports_and_imports_within_a_module(
    fake_graph: grimp.ImportGraph,
) -> None:
    fake_graph.remove_import(
        importer="fakeapp.modules.beta.router", imported="fakeapp.modules.alpha.models"
    )
    check = _contract().check(fake_graph, verbose=False)
    assert check.kept, check.metadata


_NO_HTTP_CONFIG = """
[importlinter]
root_package = fakeapp
include_external_packages = True

[importlinter:contract:no-http]
name = Services contain no HTTP concepts
type = forbidden
source_modules =
    fakeapp.modules.*.service
forbidden_modules =
    fastapi
    starlette
allow_indirect_imports = True
"""


def test_no_http_contract_catches_a_service_importing_fastapi(tmp_path: Path) -> None:
    """The same wildcard contract as pyproject.toml, run on the fixture package, must break."""
    config = tmp_path / "importlinter.ini"
    config.write_text(_NO_HTTP_CONFIG)
    lint_imports = shutil.which("lint-imports") or str(Path(sys.executable).parent / "lint-imports")
    result = subprocess.run(
        [lint_imports, "--config", str(config), "--no-cache"],
        cwd=FIXTURES,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
        env={**os.environ, "PYTHONPATH": str(FIXTURES)},
    )
    assert result.returncode == 1, result.stdout + result.stderr
    assert "fakeapp.modules.gamma.service -> fastapi" in result.stdout
    assert "beta.service" not in result.stdout  # services that import no framework pass
