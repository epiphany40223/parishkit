"""The pull request help check (#3017): the topics a change can make wrong.

The first part checks the check's parts with small stand-ins: which files a
topic covers, which spec lines a diff changes, and the verdict on a pull
request's description. The second part checks the real topics: every page's
files are found, and every covered path and spec section exists, so no
topic quietly covers nothing.
"""

import fnmatch
import importlib.util
import os
import subprocess
from types import SimpleNamespace

import pytest

from parishkit.stewardship.accounts import admin_navigation as navigation
from parishkit.stewardship.help import coverage, topics

SPEC = """# Title

## Mail

Intro.

### Pause

Held.

```text
## Not a heading
```

## Other

End.
"""

# A topic names only Stewardship's own spec sections, whose changes run the
# Stewardship CI steps that hold the help check.
STEWARDSHIP_SPECS = "docs/specs/stewardship/"
TEMPLATES = "src/parishkit/stewardship/accounts/templates/stewardship/"


def topic(*pages, covers=(), specs=()):
    """A stand-in topic: its pages' keys, covered paths and spec sections."""
    return SimpleNamespace(
        pages=tuple(topics.PageRef(key) for key in pages), covers=covers, specs=specs
    )


# --- The check's parts --------------------------------------------------------


def test_a_section_runs_to_the_next_heading_of_its_level_or_above():
    found = coverage.sections(SPEC)
    assert found["title"] == range(1, 19)
    assert found["mail"] == range(3, 15)
    assert found["pause"] == range(7, 15)
    assert found["other"] == range(15, 19)
    # A heading in a fenced example is no heading.
    assert "not-a-heading" not in found


def test_anchors_are_githubs():
    assert coverage.anchor("Live delivery pause") == "live-delivery-pause"
    assert coverage.anchor("`pk-admin` get/post, v2") == "pk-admin-getpost-v2"


def test_a_diff_changes_the_lines_it_adds_and_the_line_before_a_removal():
    diff = "@@ -3 +3 @@\n-a\n+b\n@@ -9,2 +10,3 @@\n@@ -20,4 +22,0 @@\n"
    assert coverage.hunk_lines(diff) == {3, 10, 11, 12, 22}


def test_a_file_more_than_shared_topics_draw_covers_none():
    pages = {
        "users": {"views.py", "users.html", "dialog.html"},
        **{f"p{n}": {"dialog.html", f"p{n}.html"} for n in range(coverage.SHARED)},
    }
    found = {"users": topic("users", covers=("jobs/",))} | {
        f"t{n}": topic(f"p{n}") for n in range(coverage.SHARED)
    }
    files = coverage.covered(found, pages)
    assert files["users"] == {"views.py", "users.html", "jobs/"}
    assert files["t0"] == {"p0.html"}
    # At the limit a file is still each topic's.
    del found["users"]
    assert coverage.covered(found, pages)["t0"] == {"p0.html", "dialog.html"}


def test_a_change_touches_files_folders_and_spec_sections():
    spec = "docs/specs/x/spec.md"
    found = {
        "a": topic(covers=("jobs/",)),
        "b": topic(specs=(f"{spec}#pause",)),
        "c": topic(specs=(f"{spec}#other",)),
        "d": topic(specs=(f"{spec}#gone",)),
        "e": topic(),
    }
    files = {"a": {"views.py", "jobs/"}, "b": set(), "c": set(), "d": set(), "e": set()}
    changed = {"views.py": set(), "jobs/send.py": set(), spec: {8}}

    def affected(changes):
        """The topics ``changes`` touch, with what of each."""
        return coverage.affected(found, files, changes, text=lambda path: SPEC)

    assert affected(changed) == {
        "a": ["jobs/send.py", "views.py"],
        "b": [f"{spec}#pause"],
        # A section whose anchor is gone counts as changed.
        "d": [f"{spec}#gone"],
    }
    # A folder covers what is under it, not a file that starts with its name.
    assert affected({"jobs-old.py": set(), "jobs": set()}) == {}
    # The heading's own line is the section's; the next section's is not.
    assert "c" in affected({spec: {15}}) and "b" not in affected({spec: {15}})


def test_a_description_checks_topics_with_a_reason():
    body = (
        "Intro.\r\n"
        "Help checked: mail-queue, sent-mail unchanged because the page moved.\r\n"
        "  Help checked: `users` unchanged because it says nothing of this\n"
        "Help checked: glossary unchanged\n"
        "Help checked: timeline unchanged because \n"
        "No. Help checked: system-logs unchanged because x\n"
    )
    assert coverage.checked(body) == {"mail-queue", "sent-mail", "users"}


def test_a_description_line_may_be_a_list_item_or_bold_in_any_case():
    body = (
        "- Help checked: mail-queue; sent-mail. unchanged because only CSS\n"
        "* **Help checked:** users unchanged because the layout moved\n"
        "> help CHECKED:\tglossary unchanged because it names no control\n"
        "**Help checked**: timeline unchanged because copy only\n"
        "1. Help checked: system-logs unchanged because tests only\n"
        "  2) Help checked: pledges unchanged because tests only\n"
        "> - Help checked: users-2 unchanged because quoted\n"
        ">Help checked: users-3 unchanged because quoted\n"
    )
    assert coverage.checked(body) == {
        "mail-queue",
        "sent-mail",
        "users",
        "glossary",
        "timeline",
        "system-logs",
        "pledges",
        "users-2",
        "users-3",
    }


def test_a_placeholder_reason_or_a_hidden_line_checks_nothing():
    """The hint's own line pasted as printed gives no reason, and a line in
    an HTML comment is one the reviewer cannot see."""
    for reason in ("...", "…", "<reason>", " <reason>.", "", "-- "):
        body = f"Help checked: mail-queue unchanged because {reason}\n"
        assert coverage.checked(body) == set(), reason
    # The spec's template, pasted as it is.
    template = "Help checked: <topics> unchanged because <reason>"
    assert coverage.checked(template) == set()
    hidden = "<!--\nHelp checked: users unchanged because x\n-->\n"
    assert coverage.checked(hidden) == set()
    assert (
        coverage.checked("<!-- open\nHelp checked: users unchanged because x") == set()
    )
    assert coverage.checked(hidden + "Help checked: users unchanged because y") == {
        "users"
    }
    indented = "   <!-- open\nHelp checked: users unchanged because x"
    assert coverage.checked(indented) == set()
    # An inline "<!--", such as one in a code span, is shown as text and
    # hides nothing.
    inline = "Hide with `<!--` in Markdown.\nHelp checked: users unchanged because x"
    assert coverage.checked(inline) == {"users"}


def test_every_covered_topic_must_be_changed_or_checked():
    found = {"users": ["views.py"], "mail-queue": ["queue.html"]}
    changed = {"src/parishkit/stewardship/help/en/users.md": set()}
    lines, passed = coverage.judge(found, changed, "")
    assert not passed
    assert lines[:2] == [
        "  mail-queue: NOT CHECKED; covers queue.html",
        "  users: changed; covers views.py",
    ]
    assert "Help checked: mail-queue unchanged because <reason>" in lines
    assert lines[-1] == "CI_HELP_CHECK fail: not checked: mail-queue"
    body = "Help checked: mail-queue unchanged because only its colour changed."
    lines, passed = coverage.judge(found, changed, body)
    assert passed
    assert "  mail-queue: checked in the description; covers queue.html" in lines
    assert lines[-1] == "CI_HELP_CHECK ok: changed or checked: mail-queue, users"
    assert coverage.judge({}, changed, "") == (
        ["CI_HELP_CHECK ok: no help topic covers this change"],
        True,
    )


def test_changes_are_read_from_git_since_the_merge_base(tmp_path, monkeypatch):
    # The developer's own git configuration (hooks, signing) is not this test's.
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")

    def git(*args):
        """Run git in the stand-in repository."""
        subprocess.run(
            ["git", "-c", "user.name=T", "-c", "user.email=t@example.com"]
            + ["-c", "commit.gpgsign=false", *args],
            cwd=tmp_path,
            check=True,
            capture_output=True,
            timeout=60,
        )

    spec = tmp_path / "spec.md"
    spec.write_text("a\nb\nc\nd\n")
    (tmp_path / "old.py").write_text("x\n")
    git("init", "-q", "-b", "main")
    git("add", ".")
    git("commit", "-q", "-m", "base")
    git("checkout", "-q", "-b", "topic")
    spec.write_text("a\nB\nc\n")
    git("mv", "old.py", "new.py")
    git("commit", "-q", "-am", "change")
    git("checkout", "-q", "main")
    (tmp_path / "later.py").write_text("y\n")
    git("add", ".")
    git("commit", "-q", "-m", "main moves on")
    git("checkout", "-q", "topic")
    monkeypatch.setattr(coverage, "ROOT", tmp_path)
    # main's own later change is not the branch's; a rename is both names.
    assert coverage.changes("main", {"spec.md"}) == {
        "new.py": set(),
        "old.py": set(),
        "spec.md": {2, 3},
    }


def test_the_command_prints_the_verdict_and_exits_with_it(
    tmp_path, monkeypatch, capsys
):
    page = "src/parishkit/stewardship/accounts/templates/stewardship/mail-queue.html"
    changed = {page: set()}
    monkeypatch.setattr(coverage, "changes", lambda base, specs: changed)
    assert coverage.main(["--base", "main"]) == 1
    assert capsys.readouterr().out.splitlines()[-1] == (
        "CI_HELP_CHECK fail: not checked: mail-queue"
    )
    body = tmp_path / "description.md"
    body.write_text("Help checked: mail-queue unchanged because tests only.\n")
    assert coverage.main(["--body-file", str(body)]) == 0
    assert capsys.readouterr().out.splitlines()[-1] == (
        "CI_HELP_CHECK ok: changed or checked: mail-queue"
    )
    assert coverage.main(["--list"]) == 0
    assert "mail-queue (staff, during): Mail queue" in capsys.readouterr().out


# --- The real topics ----------------------------------------------------------


@pytest.fixture(scope="module")
def every():
    """Every help topic, read as the portal reads them."""
    return topics.load_topics()


def test_every_page_has_its_view_module_and_templates():
    """A page whose view the check cannot find would cover nothing."""
    pages = coverage.page_files()
    assert sorted(set(navigation.PAGES) - set(pages)) == []
    for key, files in pages.items():
        modules = [path for path in files if path.endswith(".py")]
        assert len(modules) == 1 and (coverage.ROOT / modules[0]).is_file(), key
    assert f"{TEMPLATES}mail-queue.html" in pages["mail_queue"]
    # A page's own script, which its template names, is the page's too.
    script = "src/parishkit/stewardship/accounts/static/stewardship/users-v2.js"
    assert script in pages["user_new"]


def test_shared_scripts_cover_no_topic_but_page_scripts_do(every):
    files = coverage.covered(every, coverage.page_files())
    found = {path.rsplit("/", 1)[1] for paths in files.values() for path in paths}
    assert {"users-v2.js", "report-email-editor-v1.js", "calendar-v1.js"} <= found
    assert not {"live-status-v1.js", "ui-v1.js"} & found
    # Style sheets set how a section's pages look, which help seldom says.
    assert not [name for name in found if name.endswith(".css")]


def test_review_lists_covers_every_part_of_the_shared_worklist(every):
    """The worklist's parts are past the shared limit (the review sections and
    the hub draw them too), so review-lists names each in its covers."""
    parts = (coverage.ROOT / TEMPLATES / "components").glob("review-worklist*.html")
    names = {coverage._relative(path) for path in parts}
    assert names and names <= set(every["review-lists"].covers)


# Templates no Admin help topic describes, so the next test lets them be
# drawn by no Admin page and named in no topic's covers: fnmatch patterns
# under the templates' stewardship/ folder.
NOT_ADMIN_HELP = (
    # Family and public pages, whose help is their own wording.
    "family.html",
    "family-assist-refused.html",
    "family-base.html",
    "family-denied.html",
    "family-error.html",
    "family-login.html",
    "family-maintenance.html",
    "family-unavailable.html",
    "public-*.html",
    "hosted-file-unavailable.html",
    # The shell, and the sign-in, access and error pages every section shares.
    "base.html",
    "availability.html",
    "denied.html",
    "error.html",
    "local-sign-in.html",
    # The setup wizard, which is no Admin page (admin_navigation.NON_PAGES)
    # and explains each step on the step; integrations covers its mail test.
    "setup*.html",
    # The classic Admin base: since the report pages converted (#3072) only
    # the setup wizard's steps extend it, and those are no Admin page. Its
    # deletion (#3076) removes this line with it.
    "admin-base.html",
    # Shared parts that template tags and form widgets draw on many pages.
    "components/clamped-value.html",
    "components/export-actions.html",
    "components/google-account-help.html",
    "components/menu-link.html",
    "components/table-actions.html",
    "table-sort-*.html",
    "field-tip.html",
    "widgets/*.html",
    # Drawn by no view.
    "cleanup-state.html",
    "components/progress.html",
    "components/table.html",
)


def test_every_admin_template_is_some_topics_or_listed(every):
    """Every template is drawn by an Admin page, named in a topic's covers,
    or listed as no topic's (NOT_ADMIN_HELP), so a template that a view
    names by a built name (the Ministries tabs, the System health panels) or
    that a module the view imports names cannot silently cover no topic."""
    root = coverage.ROOT / TEMPLATES
    names = {path.relative_to(root).as_posix() for path in root.rglob("*.html")}
    paths = [
        *set().union(*coverage.page_files().values()),
        *(path for topic in every.values() for path in topic.covers),
    ]
    missing = [
        name
        for name in sorted(names)
        if not any(fnmatch.fnmatch(name, pattern) for pattern in NOT_ADMIN_HELP)
        and not any(coverage.within(TEMPLATES + name, path) for path in paths)
    ]
    assert missing == []
    # Every pattern still names a template.
    for pattern in NOT_ADMIN_HELP:
        assert fnmatch.filter(names, pattern), pattern


def test_every_topic_with_pages_covers_a_file(every):
    files = coverage.covered(every, coverage.page_files())
    empty = [slug for slug, topic in every.items() if topic.pages and not files[slug]]
    assert sorted(empty) == []


def stewardship_needs():
    """tools/ci/affected.py's test of whether a path runs Stewardship's
    validate steps, the help check among them."""
    spec = importlib.util.spec_from_file_location(
        "ci_affected_help", coverage.ROOT / "tools/ci/affected.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.stewardship_needs


def test_every_covered_path_and_spec_section_exists(every):
    needs = stewardship_needs()
    for slug, topic in every.items():
        for path in topic.covers:
            # A path git names, whose change runs the help check: not an
            # absolute or climbing path, and not Sync's alone.
            assert not path.startswith("/") and ".." not in path.split("/"), path
            assert needs(path.rstrip("/")), (
                f"{slug}.md covers {path}, not Stewardship's"
            )
            found = coverage.ROOT / path
            assert found.exists(), f"{slug}.md covers {path}, which is gone"
            assert found.is_dir() == path.endswith("/"), (
                f"{slug}.md: a folder, and only a folder, ends in /: {path}"
            )
        for spec in topic.specs:
            path, _hash, name = spec.partition("#")
            assert path.startswith(STEWARDSHIP_SPECS), spec
            assert path.endswith("/spec.md"), spec
            text = (coverage.ROOT / path).read_text(encoding="utf-8")
            assert name in coverage.sections(text), (
                f"{slug}.md: {path} has no section #{name}"
            )
