"""Module boundary rules (spec 6.2), enforced with import-linter (mandatory test 14)."""

import os
import re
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


def _only_owner_writes(module: str, tables: tuple[str, ...]) -> None:
    """Only app.modules.<module> imports its models, and no other code writes its tables with
    SQL: everyone else goes through `<module>.service` (spec 6.2 rule 1)."""
    graph = grimp.build_graph("app", cache_dir=None)
    package = f"app.modules.{module}"
    outside = {
        importer
        for importer in graph.find_modules_that_directly_import(f"{package}.models")
        if not importer.startswith(package)
    }
    assert outside == set()
    writes = re.compile(rf"\b(UPDATE|INSERT INTO|DELETE FROM)\s+({'|'.join(tables)})\b")
    owner = ROOT / "app" / "modules" / module
    offenders = [
        str(path.relative_to(ROOT))
        for path in (ROOT / "app").rglob("*.py")
        if not path.is_relative_to(owner) and writes.search(path.read_text())
    ]
    assert offenders == []


def test_only_the_booking_module_changes_bookings_BOOK_R1() -> None:
    _only_owner_writes("booking", ("bookings", "booking_status_history"))


def test_only_the_payment_module_writes_payments_and_the_ledger_PAY_R6() -> None:
    _only_owner_writes("payment", ("payments", "payment_events", "ledger_entries"))


def test_only_the_access_module_writes_passes_and_entry_logs() -> None:
    _only_owner_writes("access", ("gates", "scanner_devices", "qr_credentials", "entry_logs"))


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
