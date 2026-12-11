"""docs/TRACEABILITY.md stays complete (spec section 0, item 1; Gate 9c).

Every requirement ID in the specification has its own row with the code and the tests that
cover it, and every test the document names still exists: a renamed or deleted test fails here
instead of leaving a dead reference behind.
"""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SPEC = ROOT / "ParkEase_Technical_Specification.md"
TRACEABILITY = ROOT / "docs" / "TRACEABILITY.md"
TESTS = ROOT / "tests"

# "**BOOK-F1** Create booking. **F2** Select start and end time." names BOOK-F1 and BOOK-F2:
# a bare **F2** or **R2** belongs to the last prefixed ID before it on the same line.
SPEC_ID = re.compile(r"\*\*(?:([A-Z]+)-)?([RF]\d+)\*\*")
ROW_ID = re.compile(r"^\| ([A-Z]+-[RF]\d+) \|", re.MULTILINE)
TEST_REF = re.compile(r"((?:[\w/]+/)?test_\w+\.py)?(?:::(test_\w+)(?:\[[^\]]*\])?)?")


def spec_requirement_ids() -> set[str]:
    ids: set[str] = set()
    for line in SPEC.read_text(encoding="utf-8").splitlines():
        prefix = None
        for match in SPEC_ID.finditer(line):
            prefix = match.group(1) or prefix
            if prefix:
                ids.add(f"{prefix}-{match.group(2)}")
    return ids


def table_rows() -> list[list[str]]:
    rows = []
    for line in TRACEABILITY.read_text(encoding="utf-8").splitlines():
        if line.startswith("| ") and not line.startswith(("| ID |", "| Spec item |")):
            rows.append([cell.strip() for cell in line.strip().strip("|").split("|")])
    return rows


def test_the_spec_is_parsed_into_its_requirement_ids() -> None:
    ids = spec_requirement_ids()
    assert {"AUTH-F1", "BOOK-F10", "ADMIN-F11", "GEO-F12", "LIST-F7", "NOTIF-R1"} <= ids
    # Every ID written out in full anywhere in the spec is among them.
    written = set(re.findall(r"\b[A-Z]{2,6}-[RF]\d+\b", SPEC.read_text(encoding="utf-8")))
    assert written <= ids
    assert len(ids) > 150


def test_every_spec_requirement_has_its_own_row() -> None:
    rows = ROW_ID.findall(TRACEABILITY.read_text(encoding="utf-8"))
    spec_ids = spec_requirement_ids()
    assert sorted(spec_ids - set(rows)) == [], "requirements with no row in docs/TRACEABILITY.md"
    assert sorted(set(rows) - spec_ids) == [], "rows for IDs the specification does not have"
    assert sorted({row for row in rows if rows.count(row) > 1}) == [], "requirements listed twice"


def test_every_table_row_has_as_many_cells_as_its_header() -> None:
    # A "|" inside a cell (e.g. `GET|PUT`) would split it and break the table on GitHub.
    width = None
    for number, line in enumerate(TRACEABILITY.read_text(encoding="utf-8").splitlines(), 1):
        if not line.startswith("|"):
            width = None
            continue
        cells = len(line.strip().strip("|").split("|"))
        width = width or cells
        assert cells == width, (
            f"docs/TRACEABILITY.md line {number}: {cells} cells, header has {width}"
        )


def test_every_requirement_row_names_its_code_and_a_test() -> None:
    # Gate 9's exit criterion: every requirement traced to a test (spec 20.2), or marked
    # "not implemented" with a reason (spec 21.3).
    spec_ids = spec_requirement_ids()
    for cells in table_rows():
        if cells[0] in spec_ids:
            assert len(cells) == 4, f"{cells[0]}: expected ID, requirement, code and tests"
            assert all(cells), f"{cells[0]}: an empty cell"
            assert (
                re.search(r"::test_\w+|test_\w+\.py", cells[3])
                or "not implemented" in cells[3].lower()
            ), f"{cells[0]}: names no test"


def test_every_test_the_document_names_exists() -> None:
    files = {path.relative_to(TESTS).as_posix(): path for path in TESTS.rglob("test_*.py")}
    by_basename: dict[str, list[str]] = {}
    for relative in files:
        by_basename.setdefault(relative.rsplit("/", 1)[-1], []).append(relative)
    defined = {
        relative: set(
            re.findall(
                r"^(?:async )?def (test_\w+)", path.read_text(encoding="utf-8"), re.MULTILINE
            )
        )
        for relative, path in files.items()
    }
    named: list[str] = []  # test files in the order the document names them
    missing = []
    for cells in table_rows():
        for reference in re.findall(r"`([^`]+)`", " | ".join(cells)):
            match = TEST_REF.fullmatch(reference)
            if not match or not (match.group(1) or match.group(2)):
                continue  # code, an endpoint or a setting, not a test
            file, name = match.group(1), match.group(2)
            if file:
                candidates = (
                    [file] if file in files else by_basename.get(file.rsplit("/", 1)[-1], [])
                )
                if len(candidates) != 1:
                    missing.append(f"{cells[0]}: no single test file {file}")
                    continue
                named.append(candidates[0])
            if name:
                # `file::name` is in that file; a bare `::name` is in the nearest file named
                # before it (the document's shorthand within a group of rows).
                search = named[-1:] if file else reversed(named)
                if not any(name in defined[relative] for relative in search):
                    missing.append(f"{cells[0]}: {file or ''}::{name}")
    assert missing == [], "tests named in docs/TRACEABILITY.md that do not exist"
