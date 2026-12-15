"""User-facing text says "Family DUID" and "Member DUID" (UI-R-050, #3233).

DUID is ParishSoft's own name for a Family's or a Member's number, and
parish staff know it from ParishSoft, so no page, help topic, dialog or
message calls it a "Family ID" or "Member ID" (the Administrator,
2026-12-15, #3227 decision D9). This guard reads every product's
user-facing sources in this checkout (Stewardship, Sync and the shared
``parishkit.ui`` app):

- templates, scripts and stylesheets, whole: their comments sit beside
  the words the page shows and use the same words, so the code's words
  match the page's;
- help topics (Markdown under a ``help`` directory), whole;
- Python string literals, except docstrings, which no reader sees.

A name split across a line break or by extra spaces ("Member\\nID", as a
hard-wrapped help topic or template has it) counts too.

Python comments and docstrings, code identifiers (``family_id``,
``member_id``, ``--member-id``) and frozen migrations are not scanned: they
may name ParishSoft's API fields, which are not user-facing text.
"""

import ast
import re
from pathlib import Path

# This checkout's package, not whichever one the interpreter imports: a
# worktree run without PYTHONPATH would otherwise check another tree.
SRC = Path(__file__).resolve().parents[1] / "src" / "parishkit"
# The products whose text the rule governs.
PRODUCTS = ("stewardship", "sync", "ui")
# The retired names: "Family ID", "Member IDs", "Family id" and so on.
# Capitalized "Family"/"Member" only, so lower-case prose about other
# systems' ids ("an old PDS member id") and identifiers are left alone.
# Any whitespace may separate the words: wrapped text breaks between them.
RETIRED = re.compile(r"\b(?:Family|Member)\s+(?:ID|Id|id)s?\b")
# A cheap, looser test of a module's raw text, so that only the few modules
# that could hold a retired name are parsed (parsing every module costs
# seconds). Between the words it also allows what joins them only once
# parsed: an escape ("Member\nID"), a line continuation, and the quotes,
# prefixes and comments between implicitly concatenated literals ("...
# Member " then "ID ..." on the next line). It has no word boundaries, which
# an escape before a name ("...\nMember") would defeat in the raw text. It
# must find at least every module that python_hits would.
MAYBE_RETIRED = re.compile(
    r"(?:Family|Member)"
    r"""(?:\s|\\N\{[^}]*\}|\\\w+|\\\s|#[^\n]*|[rRbBuUfF]*["'])+"""
    r"(?:ID|Id|id)"
)
# Files read whole: templates (pages and emails), scripts and stylesheets.
WHOLE_SUFFIXES = {".html", ".txt", ".js", ".css"}


def _docstrings(tree):
    """The ids of a module's docstring constants, which no reader sees."""
    return {
        id(node.body[0].value)
        for node in ast.walk(tree)
        if isinstance(
            node, ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef
        )
        and node.body
        and isinstance(node.body[0], ast.Expr)
        and isinstance(node.body[0].value, ast.Constant)
    }


def _words(match):
    """A match's words on one line, however the text wrapped them."""
    return " ".join(match.group(0).split())


def python_hits(source):
    """``(line, words)`` for each retired name in a module's string literals,
    at the line where the literal starts.

    Docstrings are skipped; comments never reach the syntax tree. A module
    whose raw text cannot hold a retired name is not parsed.
    """
    if not MAYBE_RETIRED.search(source):
        return []
    tree = ast.parse(source)
    skipped = _docstrings(tree)
    return [
        (node.lineno, _words(match))
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and id(node) not in skipped
        for match in RETIRED.finditer(node.value)
    ]


def text_hits(text):
    """``(line, words)`` for each retired name in a template, script,
    stylesheet or help topic, read whole so that a name wrapped across lines
    is found, at the line where it starts."""
    return [
        (text.count("\n", 0, match.start()) + 1, _words(match))
        for match in RETIRED.finditer(text)
    ]


def scanned_files(src):
    """The user-facing sources under ``src``, by kind: ``python``, ``whole``
    (templates, scripts and stylesheets) and ``help``. Frozen migrations are
    left out."""
    kinds = {"python": [], "whole": [], "help": []}
    for product in PRODUCTS:
        for path in sorted((src / product).rglob("*")):
            if not path.is_file() or "migrations" in path.parts:
                continue
            if path.suffix == ".py":
                kinds["python"].append(path)
            elif path.suffix in WHOLE_SUFFIXES:
                kinds["whole"].append(path)
            elif path.suffix == ".md" and "help" in path.parts:
                kinds["help"].append(path)
    return kinds


def violations(src):
    """Every retired name in the user-facing sources under ``src``, as
    ``path:line: words``."""
    found = []
    for kind, paths in scanned_files(src).items():
        for path in paths:
            text = path.read_text(encoding="utf-8")
            hits = python_hits(text) if kind == "python" else text_hits(text)
            name = path.relative_to(src).as_posix()
            found += [f"{name}:{line}: {words}" for line, words in hits]
    return found


def test_no_user_facing_text_says_family_or_member_id():
    """UI-R-050: every product's pages, help and messages say Family DUID
    and Member DUID."""
    assert violations(SRC) == []


def test_the_guard_reads_every_product():
    """The scan is not vacuous: it reads Stewardship's templates, help and
    modules, and Sync's templates and modules."""
    kinds = scanned_files(SRC)
    products = {
        kind: {path.relative_to(SRC).parts[0] for path in paths}
        for kind, paths in kinds.items()
    }
    assert {"stewardship", "sync", "ui"} <= products["whole"]
    assert any(path.suffix == ".css" for path in kinds["whole"])
    assert {"stewardship", "sync"} <= products["python"]
    assert "stewardship" in products["help"]
    assert len(kinds["whole"]) > 300
    assert len(kinds["help"]) > 20
    assert len(kinds["python"]) > 300


def test_the_guard_finds_a_planted_name(tmp_path):
    """A retired name planted in a template, a script, a stylesheet, a help
    topic or a Python string fails the scan, also when a line break or
    extra spaces split it; the same words in a docstring, a comment, an
    identifier, a migration or lower case do not."""
    help_dir = tmp_path / "stewardship" / "help" / "en"
    templates = tmp_path / "sync" / "templates"
    migrations = tmp_path / "stewardship" / "migrations"
    for folder in (help_dir, templates, migrations):
        folder.mkdir(parents=True)
    (templates / "page.html").write_text(
        '<label>{% translate "Family IDs" %}</label>\n{{ row.family_id }}\n'
        "{% blocktranslate %}Check the Family\n  ID first.{% endblocktranslate %}\n"
    )
    (tmp_path / "ui").mkdir()
    (tmp_path / "ui" / "page.js").write_text('say("Wrong Member id");\n')
    (tmp_path / "ui" / "page.css").write_text("/* The Member  IDs box */\n")
    (help_dir / "topic.md").write_text("Type the\nMember ID here.\n")
    (help_dir / "wrapped.md").write_text("Add the ParishSoft Member\nID as you go.\n")
    (tmp_path / "stewardship" / "views.py").write_text(
        '"""Reads the Member ID (a docstring)."""\n'
        "# A comment about the Family ID.\n"
        "member_id = 1\n"
        'LABEL = "Correct the Member ID"\n'
        'OLD = "an old PDS member id"\n'
        'ESCAPED = "Check this.\\nMember\\nID first."\n'
        'SPLIT = ("Correct the Family "  # two literals, joined\n'
        '         "ID")\n'
        'TIP = """Add the Member\n'
        'IDs."""\n'
    )
    (migrations / "0001.py").write_text('NOTE = "Family ID"\n')
    assert violations(tmp_path) == [
        "stewardship/views.py:4: Member ID",
        "stewardship/views.py:6: Member ID",
        "stewardship/views.py:7: Family ID",
        "stewardship/views.py:9: Member IDs",
        "sync/templates/page.html:1: Family IDs",
        "sync/templates/page.html:3: Family ID",
        "ui/page.css:1: Member IDs",
        "ui/page.js:1: Member id",
        "stewardship/help/en/topic.md:2: Member ID",
        "stewardship/help/en/wrapped.md:1: Member ID",
    ]
    assert not RETIRED.search("Family DUID, Member DUIDs, member_id, family ids")
    # A module whose raw text holds no retired name is not even parsed.
    assert not MAYBE_RETIRED.search('LABEL = "Member DUID"\nfamily_id = 1\n')
