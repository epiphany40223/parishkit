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

A whole button or label whose "ID" names no owner ("Fix ID", a column
headed "ID") fails too, since on these pages it is a DUID (#3262). Only
the label's own words are judged, so an ID that says whose it is ("Client
ID", "Key ID", "Slack channel ID") passes, and so does prose: "ID number",
where the text explains what a DUID is, or "the ID (not the name) of the
channel". It knows "ID" alone or after one of the common verbs in ``VERBS``;
another word before it ("New ID") is for a reviewer to catch.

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
# A button or label that says "ID" and not whose: "ID", "Fix ID", "Change the
# ID", with the punctuation a label may end in.
VERBS = (
    "Add|Change|Check|Choose|Clear|Copy|Correct|Edit|Enter|Find|Fix|Open|Record|"
    "Remove|Replace|Save|See|Set|Show|Update|View"
)
VERB = rf"(?i:(?:{VERBS})\s+(?:(?:a|an|the|this|its|new|correct|right)\s+)*)"
OWNERLESS = r"IDs?\s*[.:?\u2026]?"
# A whole string literal of a module. A verb is needed there, since "ID" alone
# is another system's key (``os_release["ID"]``).
OWNERLESS_LITERAL = re.compile(rf"\s*({VERB}{OWNERLESS})\s*")
# In a file read whole: all the text of an element, a quoted string (a
# translate tag's, an attribute's, a script's) or bold help text.
OWNERLESS_LABEL = re.compile(
    rf"""(?:[>"'`*]|%\}})\s*({VERB}?{OWNERLESS})\s*(?=[<"'`*]|\{{%)"""
)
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
    # An ownerless label's "ID", which ends its literal.
    r"""|(?<!DU)IDs?(?:\s|\\\w+)*[.:?\u2026]?(?:\s|\\\w+)*["']"""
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
    """A match's words (its last group's, where it has one) on one line,
    however the text wrapped them."""
    return " ".join(match.group(match.lastindex or 0).split())


def python_hits(source):
    """``(line, words)`` for each retired name in a module's string literals,
    and each literal that is an ownerless label, at the line where the
    literal starts.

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
        for match in (
            *RETIRED.finditer(node.value),
            *filter(None, [OWNERLESS_LITERAL.fullmatch(node.value)]),
        )
    ]


def text_hits(text):
    """``(line, words)`` for each retired name and ownerless label in a
    template, script, stylesheet or help topic, read whole so that one
    wrapped across lines is found, at the line where it starts."""
    return [
        (text.count("\n", 0, match.start(match.lastindex or 0)) + 1, _words(match))
        for pattern in (RETIRED, OWNERLESS_LABEL)
        for match in pattern.finditer(text)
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
    """Every retired name and ownerless label in the user-facing sources
    under ``src``, as ``path:line: words``."""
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
    and Member DUID, and no button or label says only "ID"."""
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


def test_the_guard_finds_an_ownerless_label(tmp_path):
    """#3262: a whole button or label that says "ID" and not whose fails, in
    a module, a template, a script or a help topic. An ID that names its
    owner, prose about one, "ID number" and another system's key pass."""
    templates = tmp_path / "stewardship" / "templates"
    help_dir = tmp_path / "stewardship" / "help" / "en"
    for folder in (templates, help_dir):
        folder.mkdir(parents=True)
    (tmp_path / "stewardship" / "rows.py").write_text(
        'REMARK = Remark(button="Fix ID")\n'
        'OTHER = ("Add "\n'
        '         "ID")\n'
        'name = release.get("ID")\n'
        'FINE = ["Fix DUID", "Client ID", "Message-ID", "Enter the client ID",\n'
        '        "Two keys share an ID.", "Enter a Slack channel ID."]\n'
    )
    (templates / "bad.html").write_text(
        "<button><svg></svg> Change the ID</button>\n<th>\n  ID\n</th>\n"
        '{% translate "Correct ID:" %}\n'
        "{% blocktranslate %}Show IDs{% endblocktranslate %}\n"
    )
    (templates / "fine.html").write_text(
        "<dt>Key ID</dt><label>Application (client) ID</label>\n"
        '{% translate "Family DUID is the Family\'s ID number in ParishSoft." %}\n'
        "<p>Google also sends the account's fixed ID number.</p>\n"
        "<label>{{ owner }} ID</label>\n"
        '{% translate "The ID (not the name) of the Slack channel" %}\n'
        '{% translate "Find an organization by name or ID" %}\n'
    )
    (templates / "page.js").write_text('button.textContent = "Add ID";\n')
    (help_dir / "topic.md").write_text(
        "Choose **Fix ID** on its row.\n"
        "Paste the **channel ID**, not its name.\n"
        "A DUID is ParishSoft's ID number for a Family.\n"
    )
    assert violations(tmp_path) == [
        "stewardship/rows.py:2: Add ID",
        "stewardship/rows.py:1: Fix ID",
        "stewardship/templates/bad.html:1: Change the ID",
        "stewardship/templates/bad.html:3: ID",
        "stewardship/templates/bad.html:5: Correct ID:",
        "stewardship/templates/bad.html:6: Show IDs",
        "stewardship/templates/page.js:1: Add ID",
        "stewardship/help/en/topic.md:1: Fix ID",
    ]
