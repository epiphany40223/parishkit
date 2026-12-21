"""A release's changelog lists each change once (#3444): ``once`` in
tools/ci/release_please.py, over histories like main's.

tools/ci/changelog-once.test.cjs has the script that applies it to what
Release Please sends; CI's ``commits`` job runs it under Node.
"""

import importlib.util
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

TOOL = Path(__file__).resolve().parents[1] / "tools" / "ci" / "release_please.py"
SPEC = importlib.util.spec_from_file_location("ci_release_please_once", TOOL)
tool = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(tool)
URL = "https://github.com/o/r"


class History:
    """A repository of main's shape, its last release at minute 0. Commits
    are dated by minute, since Release Please reads them in that order."""

    def __init__(self, path):
        self.path = path
        self.git(0, "init", "-q", "-b", "main")
        self.release = self.commit(0, "chore(release): release")

    def git(self, minute, *args):
        """A git command's output, with commits dated at that minute."""
        when = f"@{1700000000 + 60 * minute} +0000"
        who = ("-c", "user.name=T", "-c", "user.email=t@example.org")
        return subprocess.run(
            ["git", *who, *args],
            cwd=self.path,
            env={**os.environ, "GIT_COMMITTER_DATE": when, "GIT_AUTHOR_DATE": when},
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()

    def commit(self, minute, text):
        """Commit text on the branch checked out; the commit."""
        self.git(minute, "commit", "-q", "--allow-empty", "-m", text)
        return self.git(0, "rev-parse", "HEAD")

    def merge(self, minute, title, *commits, into="main"):
        """Merge a pull request of (minute, message) commits, as GitHub does;
        the merge commit and its own ones."""
        self.git(0, "switch", "-q", "-c", "topic")
        own = [self.commit(*commit) for commit in commits]
        return self.land(minute, title, "topic", into), own

    def land(self, minute, title, branch, into="main"):
        """Merge branch into another and delete it; the merge commit."""
        self.git(0, "switch", "-q", into)
        text = f"Merge pull request #1 from o/{branch}\n\n{title}"
        self.git(minute, "merge", "-q", "--no-ff", "-m", text, branch)
        self.git(0, "branch", "-q", "-D", branch)
        return self.git(0, "rev-parse", "HEAD")

    def section(self):
        """The changelog section Release Please writes for this history: an
        entry for every fix and feature in each commit it reads, merges
        included, by their words and then newest first."""
        groups = {"feat": [], "fix": []}
        for sha in self.git(0, "rev-list", "HEAD").split():
            if sha == self.release:
                break
            text = tool.message(sha)
            issues = [
                f"[#{n}]({URL}/issues/{n})"
                for n in re.findall(r"^Refs #(\d+)", text, re.M)
            ]
            for part in text.split("\n\n"):
                if match := re.fullmatch(r"(feat|fix)!?: (.+)", part):
                    groups[match[1]].append(
                        f"* {match[2]} ([{sha[:7]}]({URL}/commit/{sha}))"
                        + (f", refs {' '.join(issues)}" if issues else "")
                    )
        lines = [f"## [1.1.0]({URL}/compare/v1...v1.1.0) (2054-10-01)", ""]
        for title, group in (("Features", "feat"), ("Bug Fixes", "fix")):
            if groups[group]:
                listed = sorted(groups[group], key=lambda line: line.split(" ([")[0])
                lines += ["", f"### {title}", "", *listed, ""]
        return "\n".join(lines).rstrip()


@pytest.fixture
def history(tmp_path, monkeypatch):
    """An empty history, in the current directory."""
    monkeypatch.chdir(tmp_path)
    return History(tmp_path)


def entries(section):
    """A section's entries: words, commit, and the issues each refers to."""
    found = [tool.ENTRY.fullmatch(line) for line in section.split("\n")]
    return [
        (m["words"][2:], m["sha"], re.findall(r"\[#(\d+)\]", m["issues"] or ""))
        for m in found
        if m
    ]


def test_a_pull_request_newer_than_the_release_is_listed_once(history):
    """Its merge commit's entry stays, with the issues that its commits
    named, each once."""
    merge, (first, second) = history.merge(
        3, "feat: a", (1, "feat: a\n\nRefs #7\nRefs #8"), (2, "feat: a\n\nRefs #7")
    )
    section = history.section()
    assert entries(section) == [
        ("a", merge, []),
        ("a", second, ["7"]),
        ("a", first, ["7", "8"]),
    ]
    assert entries(tool.once(section)) == [("a", merge, ["7", "8"])]


def test_a_pull_request_older_than_the_release_keeps_its_one_entry(history):
    """Release Please never reads its commit, which is dated before."""
    merge, _ = history.merge(3, "fix: a", (-5, "fix: a"))
    section = history.section()
    assert entries(section) == [("a", merge, [])]
    assert tool.once(section) == section


def test_a_change_its_title_does_not_name_stays(history):
    """The title and each other user-visible commit are all listed, under
    their own headings; only the commit that says the same as the title
    goes. The same words under another heading are another entry."""
    merge, (_, b, c, d) = history.merge(
        9, "feat: a", (2, "feat: a"), (3, "feat: b"), (4, "fix: c"), (5, "fix: a")
    )
    assert sorted(entries(tool.once(history.section()))) == sorted(
        [("a", merge, []), ("b", b, []), ("c", c, []), ("a", d, [])]
    )


def test_two_pull_requests_with_one_title_are_two_changes(history):
    first, _ = history.merge(3, "fix: a", (2, "fix: a"))
    second, _ = history.merge(6, "fix: a", (5, "fix: a"))
    assert sorted(entries(tool.once(history.section()))) == sorted(
        [("a", first, []), ("a", second, [])]
    )


def test_a_commit_of_main_itself_stays(history):
    """Even with the words of a pull request beside it."""
    direct = history.commit(1, "fix: a")
    merge, _ = history.merge(3, "fix: a", (2, "fix: a"))
    assert sorted(entries(tool.once(history.section()))) == sorted(
        [("a", direct, []), ("a", merge, [])]
    )


def test_a_train_lists_each_of_its_pull_requests_once(history):
    """An integration branch's merge names every change in its body; so do
    the merges in it, and their commits. Their issues all reach the one
    entry that stays, each once."""
    history.git(0, "switch", "-q", "-c", "train")
    history.merge(3, "fix: a", (2, "fix: a\n\nRefs #7"), into="train")
    history.merge(5, "fix: b", (4, "fix: b\n\nRefs #8\nRefs #7"), into="train")
    train = history.land(6, "fix: a\n\nfix: b", "train")
    assert entries(tool.once(history.section())) == [
        ("a", train, ["7"]),
        ("b", train, ["8", "7"]),
    ]


def test_a_breaking_change_keeps_every_note(history):
    """An override block's entries repeat for each of the pull request's
    commits; its notes name no commit, so nothing says whose they are."""
    merge, (own, other) = history.merge(4, "feat: a", (2, "feat!: a"), (3, "test: b"))
    note = "* need PostgreSQL 19"
    lines = [f"* a ([{sha[:7]}]({URL}/commit/{sha}))" for sha in (merge, own, other)]
    head = ["## [2.0.0](x) (2054-10-01)", "", "", "### ⚠ BREAKING CHANGES", ""]
    section = "\n".join([*head, note, note, note, "", "### Features", "", *lines])
    cleaned = "\n".join([*head, note, note, note, "", "### Features", "", lines[0]])
    assert tool.once(section) == cleaned


def test_real_entries_are_read_and_the_rest_is_left_alone(history):
    """Lines of Stewardship's 1.51.0 and 1.52.0, with this history's
    commits, beside lines that are not entries."""
    merge, (own,) = history.merge(3, "fix: a", (2, "fix: a"))
    site = "https://github.com/epiphany40223/parishkit"

    def line(words, sha, *issues):
        """An entry in Release Please's own format."""
        links = " ".join(f"[#{n}]({site}/issues/{n})" for n in issues)
        entry = f"* **stewardship:** {words} ([{sha[:7]}]({site}/commit/{sha}))"
        return entry + (f", refs {links}" if links else "")

    judge = "judge a submit's Ministry requests by one rule"
    hold = 'hold "cannot contribute" still (and hide the panel) with `a (b)` &lt;c&gt;'
    other = ["* an entry without a link", "* **a:** b ([#1](x/commit/1))", "text"]
    other.append(line(judge, own) + ", closes [#7](x)")
    section = [line(judge, merge), line(judge, own, 3307, 3312), *other]
    section += [line(hold, own), line(hold, merge)]
    assert tool.once("\n".join(section)).split("\n") == [
        line(judge, merge, 3307, 3312),
        *other,
        line(hold, merge),
    ]


def test_the_command_fails_rather_than_guess(history):
    """A commit that the checkout does not have, such as one merged since:
    the caller then keeps the section as it was."""
    history.merge(3, "fix: a", (2, "fix: a"))

    def once(text):
        """Run the command on text, as changelog-once.cjs does."""
        return subprocess.run(
            [sys.executable, TOOL, "once"], input=text, capture_output=True, text=True
        )

    section = history.section()
    assert once(section).stdout == tool.once(section) != section
    unknown = once(f"{section}\n* b ([{'0' * 7}]({URL}/commit/{'0' * 40}))")
    assert unknown.returncode != 0 and unknown.stdout == ""
