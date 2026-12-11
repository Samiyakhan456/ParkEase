"""Static checks on the frontend (spec 15.1): vendored libraries are the verified downloads,
and pages work under the site's Content Security Policy (no inline scripts, styles or
event handlers; only local scripts and stylesheets, plus Google Fonts)."""

import hashlib
import re
from html.parser import HTMLParser
from pathlib import Path

import pytest

FRONTEND = Path(__file__).resolve().parents[2] / "frontend"
VENDOR = FRONTEND / "vendor"
PAGES = sorted(page for page in FRONTEND.rglob("*.html") if VENDOR not in page.parents)


def test_vendored_files_match_their_recorded_hashes() -> None:
    listed = dict(
        (path.removeprefix("./"), digest)
        for digest, path in re.findall(
            r"^([0-9a-f]{64})  (\S+)$", (VENDOR / "README.md").read_text(), re.M
        )
    )
    on_disk = {
        str(path.relative_to(VENDOR))
        for path in VENDOR.rglob("*")
        if path.is_file() and path.name != "README.md"
    }
    assert on_disk == set(listed), "every vendored file is listed, and nothing else"
    for name, digest in listed.items():
        assert hashlib.sha256((VENDOR / name).read_bytes()).hexdigest() == digest, name


class _PageAudit(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.problems: list[str] = []
        self.local_files: list[str] = []
        self.modules = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = dict(attrs)
        for name in attributes:
            if name == "style" or name.startswith("on"):
                self.problems.append(f"<{tag} {name}=...>")
        if tag == "style":
            self.problems.append("<style> element")
        if tag == "script":
            source = attributes.get("src")
            if not source:
                self.problems.append("inline <script>")
            else:
                self._local(source)
            if attributes.get("type") == "module":
                self.modules += 1
        if tag == "link" and attributes.get("rel") == "stylesheet":
            href = attributes.get("href") or ""
            if href.startswith("https://fonts.googleapis.com/"):
                return
            self._local(href)

    def _local(self, reference: str) -> None:
        if reference.startswith(("http:", "https:", "//")):
            self.problems.append(f"remote file {reference}")
        else:
            self.local_files.append(reference)


@pytest.mark.parametrize("page", PAGES, ids=[str(page.relative_to(FRONTEND)) for page in PAGES])
def test_pages_work_under_the_content_security_policy(page: Path) -> None:
    audit = _PageAudit()
    audit.feed(page.read_text())
    assert audit.problems == []
    assert audit.modules == 1, "one entry module per page (spec 15.1)"
    for reference in audit.local_files:
        target = FRONTEND / reference[1:] if reference.startswith("/") else page.parent / reference
        assert target.is_file(), reference


def test_the_scanner_page_is_checked_too() -> None:
    assert FRONTEND / "scanner" / "index.html" in PAGES


def test_scripts_never_build_html_from_strings_except_the_fixed_layout() -> None:
    offenders = []
    for script in FRONTEND.joinpath("js").rglob("*.js"):
        code = script.read_text()
        code = re.sub(r"//.*", "", code)  # comments may mention innerHTML
        for pattern in ("innerHTML", "outerHTML", "insertAdjacentHTML", "eval(", "new Function"):
            if pattern in code and script.name != "layout.js":
                offenders.append(f"{script.name}: {pattern}")
    assert offenders == []
    layout = FRONTEND.joinpath("js", "layout.js").read_text()
    assert layout.count("innerHTML") == 1  # the constant header and footer markup
    assert "${" not in layout.split("const HEADER")[1].split("function fragment")[0]


_IMPORT = re.compile(r"import\s*\{([^}]*)\}\s*from\s*'([^']+)'", re.S)
_EXPORT = re.compile(
    r"^export\s+(?:async\s+)?(?:function\*?|const|let|class)\s+([A-Za-z_$][\w$]*)", re.M
)


def test_every_imported_name_is_exported_by_its_module() -> None:
    """There is no build step, so a wrong import would only fail in the browser (Gate 9a)."""
    problems = []
    for script in sorted(FRONTEND.joinpath("js").rglob("*.js")):
        for names, source in _IMPORT.findall(script.read_text()):
            target = (script.parent / source).resolve()
            if not target.is_file():
                problems.append(f"{script.name}: no file {source}")
                continue
            exported = set(_EXPORT.findall(target.read_text()))
            for name in (part.split(" as ")[0].strip() for part in names.split(",")):
                if name and name not in exported:
                    problems.append(f"{script.name}: {source} has no export {name}")
    assert problems == []


def test_every_figure_on_the_fees_page_has_a_value_and_none_is_typed_in() -> None:
    # fees.html holds the sentences, fees.js fills each [data-fee] slot from GET /config/public
    # (D86): a slot with no value would show empty, and a number typed into the page could go
    # stale when an admin changes the settings.
    page = (FRONTEND / "fees.html").read_text()
    slots = set(re.findall(r'data-fee="(\w+)"', page))
    script = (FRONTEND / "js" / "pages" / "fees.js").read_text()
    body = script[script.index("function values(") :]
    filled = set(re.findall(r"^\s{4}(\w+):", body[: body.index("};")], re.M))
    assert slots and slots == filled
    terms = page[page.index("<div data-terms") :]
    assert not re.search(r"₹\s?\d|\d+\s?(?:%|minutes?|hours?)\b", terms)
