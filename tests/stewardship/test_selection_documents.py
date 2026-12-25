"""Which database tests a change to help topics and documents runs (#3854).

Nothing here starts git, so unlike test_quality_select.py this module runs
anywhere.
"""

import re
from pathlib import Path

import pytest

from parishkit.stewardship import quality_paths
from parishkit.stewardship import quality_select as qs

ROOT = Path(__file__).parents[2]
TOPIC = "src/parishkit/stewardship/help/en/users.md"
GUIDE = "docs/guides/stewardship-launch-runbooks.md"
HALT = "tests/stewardship/database/test_mail_halt_clear_page_postgresql.py"
BROWSER_HELPER = "tests/shared_ui/help_panel.py"
VISITOR, OTHER = (f"tests/stewardship/database/test_{x}.py::t" for x in "vo")
TEST_MAP = {"tests": [OTHER, VISITOR], "files": {qs.HELP_VIEWS: [1]}}
TEXT = """---
title: Users
pages: [users, user_new#change]
roles: [administrator]
---

Words.

## Change a user {#change}
"""
# Code that names a topic, the help's pages or package, or a document.
IN_STRINGS = re.compile(
    r"[/:]help\b|stewardship\.help\b|\bhelp/|data-help|#help-|help_topic|\.md\b|\bdocs\b(?!\.google)"
    r"|(?:^|\0)help(?:\0|\Z)"
)
IN_IMPORTS = re.compile(r"stewardship\.help\b|help_views|(?:^|\0)help(?:\0|\Z)")


def names_text(imports, strings):
    """Whether a test file's code (``_code_names``) names the help or a
    document."""
    return bool(IN_STRINGS.search(strings) or IN_IMPORTS.search(imports))


def test_every_database_test_that_names_the_help_or_a_document_is_listed():
    """A file missing here would not run for a change to the text it reads:
    add it to ``DOCUMENT_READERS``. A helper can't be listed: keep such names
    in the test files. (No database test loads the one here.)"""
    loaded = quality_paths.database_modules(ROOT)
    assert loaded >= qs.DOCUMENT_READERS, "a listed file is gone"
    assert BROWSER_HELPER not in loaded
    sources = qs._namers(ROOT, loaded)
    found = {path for path, names in sources.items() if names_text(*names)}
    tests = {path for path in found if path.startswith("tests/")}
    assert HALT in tests
    assert tests - qs.DOCUMENT_READERS == {BROWSER_HELPER}


@pytest.mark.parametrize(
    ("source", "named"),
    [
        ('get("/admin/help/users/")\n', True),
        ("assert b'data-help-toggle=\"' in body\n", True),
        ('run("get", "help")\n', True),
        ('get(reverse("admin:help"))\n', True),
        ('patch("parishkit.stewardship.help.topics.x", 1)\n', True),
        ("from parishkit.stewardship.help import rendering\n", True),
        ('(ROOT / "docs" / name).read_text()\n', True),
        ('assert "runbook.md#outage" in words\n', True),
        ('"""See docs/guides/a.md."""\n', False),
        ('LINK = "https://docs.google.com/x"\n', False),
    ],
)
def test_the_guard_sees_code_and_not_prose(source, named):
    """What counts as naming the help or a document."""
    assert names_text(*qs._code_names(source)) is named


def judged(paths=(TOPIC, GUIDE), modified=None, refused=(), old=TEXT, new=TEXT):
    """``documents_only``'s answer for a diff."""
    listed = paths if modified is None else modified
    return qs.documents_only(
        paths, lambda: listed, refused, lambda path: (old, new), TEST_MAP
    )


def test_a_change_of_text_runs_only_the_tests_that_see_it():
    """The listed files and the mapped visitors of a help page run, though a
    listed file names the changed runbook (as for #3889)."""
    new = TEXT.replace("Words.", "Better words.") + "\n## More {#more}\n"
    refused = [f"{GUIDE}, which {HALT} names"]
    documents = judged(refused=refused, new=new)
    assert documents[0]["tests"] == [VISITOR]
    assert set(documents[0]["files"]) == qs.DOCUMENT_READERS
    own = {"template": (None, "whole"), "paths": [], "refused_paths": refused}
    own["documents"] = documents
    decision = qs.apply_decision(own, "pull_request", 33)
    assert decision["selection"]["files"] and decision["jobs"] < 13
    assert qs.apply_decision(own, "workflow_dispatch", 33)["selection"] is None
    own["documents"] = None
    assert qs.apply_decision(own, "pull_request", 33)["reason"] == "whole"


@pytest.mark.parametrize(
    "change",
    [
        # Another kind of file, and one added, deleted or renamed.
        {"paths": (TOPIC, "src/parishkit/stewardship/help/topics.py")},
        {"paths": (TOPIC, "README.md")},
        {"modified": (TOPIC,)},
        # Named by a file that is not listed, a symlink, or unknown.
        {"refused": [f"{GUIDE}, which tests/stewardship/helper.py names"]},
        {"refused": [f"{GUIDE}, a symlink or a symlink's target"]},
        {"refused": None},
        # A topic that changes other pages' Help controls, or can't be read.
        {"new": TEXT.replace("[users, ", "[")},
        {"new": TEXT.replace("[administrator]", "[staff]")},
        {"old": None},
    ],
)
def test_every_other_change_is_left_to_the_other_rules(change):
    """One doubt, and the rule says nothing."""
    assert judged(**change) is None


@pytest.mark.parametrize("extra", [(), ("README.md",)])
def test_the_applied_decision_uses_the_rule(tmp_path, monkeypatch, extra):
    """The whole decision, from the diff to the tests a pull request runs."""
    paths = [TOPIC, *extra]
    for name in (*paths, HALT):
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text("" if name == HALT else TEXT)
    monkeypatch.setattr(qs, "find_map", lambda *a, **k: (TEST_MAP, "c" * 40, "7"))
    monkeypatch.setattr(qs, "own_base", lambda *a: "b" * 40)
    monkeypatch.setattr(qs, "diff_paths", lambda *a: paths)

    def tool(root, *command, **_options):
        """Git's old version of each file; nothing else answers."""
        return TEXT.splitlines() if command[:2] == ("git", "show") else None

    own = qs.decide_shadow(tmp_path, tmp_path, 33, tool, own=True)[3]
    decision = qs.apply_decision(own, "pull_request", 33)
    assert (decision["selection"] is None) is bool(extra), decision["reason"]
