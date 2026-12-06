"""The frozen-migration number registry and its pre-push check (#2791).

The check, tools/stewardship-migration-numbers.py, is a standalone script, so
it is loaded by path. Every git and gh call goes through its ``call()``,
which these tests replace with a fake that answers from in-memory trees:
nothing here starts a program, touches the network or reaches a kill path.
"""

from __future__ import annotations

import json
import subprocess
import sys
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "tools" / "stewardship-migration-numbers.py"


def load_tool():
    """Import the standalone check script as a module."""
    spec = spec_from_file_location("stewardship_migration_numbers", SCRIPT)
    module = module_from_spec(spec)
    sys.modules[module.__name__] = module
    spec.loader.exec_module(module)
    return module


tool = load_tool()
MAIN_FILES = ["0216_carry_send_stop.sql", "0215_testing_credentials.sql"]


def registry(*entries) -> str:
    """Render registry TOML from (number, issue, branch, status) tuples."""
    return "".join(
        f'[[reservation]]\nnumber = {n}\nissue = {i}\nbranch = "{b}"\n'
        f'status = "{s}"\n\n'
        for n, i, b, s in entries
    )


class FakeRepo:
    """Answer the check's git and gh calls from in-memory trees.

    ``trees`` maps a ref to its frozen file names, ``registries`` a ref to
    its registry text, and ``prs`` is gh's JSON (or an int: gh's exit
    status, failing). ``calls`` records every command.
    """

    def __init__(self, trees, registries=None, prs=(), branch="pr/mine", fetch_rc=0):
        self.trees = trees
        self.fetch_rc = fetch_rc
        self.registries = registries or {}
        self.prs = prs
        self.branch = branch
        self.calls = []

    def done(self, command, stdout="", returncode=0, stderr=""):
        """Build the CompletedProcess the real runner would return."""
        return subprocess.CompletedProcess(command, returncode, stdout, stderr)

    def __call__(self, command, limit):
        """Dispatch one git or gh command."""
        self.calls.append(command)
        assert limit > 0
        if command[0] == "gh":
            if isinstance(self.prs, int):
                return self.done(command, returncode=self.prs, stderr="offline")
            if isinstance(self.prs, str):
                return self.done(command, self.prs)
            return self.done(command, json.dumps(self.prs))
        args = command[1:]
        if args[0] == "fetch":
            return self.done(command, returncode=self.fetch_rc, stderr="no network")
        if args[:2] == ["rev-parse", "--abbrev-ref"]:
            return self.done(command, f"{self.branch}\n")
        if args[0] == "ls-tree":
            ref, path = args[2], args[4]
            if ref not in self.trees:
                return self.done(command, returncode=128, stderr=f"bad ref {ref}")
            if path == tool.REGISTRY:
                return self.done(command, path if ref in self.registries else "")
            names = self.trees[ref]
            return self.done(command, "".join(f"{path}{n}\n" for n in names))
        if args[0] == "cat-file":
            ref = args[2].split(":")[0]
            return self.done(command, self.registries[ref])
        raise AssertionError(f"unexpected command {command}")


def run(monkeypatch, capsys, fake, *argv, split=False):
    """Run the check's main() against a fake repository; return (rc, out),
    or (rc, stdout, stderr) with ``split``."""
    monkeypatch.setattr(tool, "call", fake)
    rc = tool.main(list(argv))
    captured = capsys.readouterr()
    if split:
        return rc, captured.out, captured.err
    return rc, captured.out + captured.err


def pr(number, head, *names):
    """One gh pr list entry with the given frozen files."""
    files = [{"path": f"{tool.MIGRATIONS}/{n}"} for n in names]
    return {"number": number, "headRefName": head, "files": files}


# --------------------------------------------------------------------------
# The committed registry
# --------------------------------------------------------------------------


def test_the_committed_registry_is_well_formed_and_matches_the_frozen_files():
    """The registry parses (unique, ascending, typed entries), and each
    "merged" number has exactly one frozen file in this tree."""
    text = (ROOT / tool.REGISTRY).read_text(encoding="utf-8")
    reservations = tool.parse_registry(text, tool.REGISTRY)
    on_disk = tool.frozen_files(p.name for p in (ROOT / tool.MIGRATIONS).glob("*"))
    for reservation in reservations:
        files = [n for n, num in on_disk.items() if num == reservation.number]
        assert len(files) <= 1, (reservation, files)
        if reservation.status == "merged":
            assert files, f"{reservation.number:04d} is merged but has no file"


def test_the_registry_path_is_the_one_the_schema_policy_names():
    """Workers find the registry and the check from the schema policy."""
    spec = (ROOT / "docs/specs/stewardship/operations/spec.md").read_text()
    assert tool.REGISTRY in spec
    assert "tools/stewardship-migration-numbers.py" in spec
    assert (ROOT / tool.MIGRATIONS).is_dir()


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("number = 1", "only [[reservation]]"),
        ("[[reservation]]\nnumber = 220\n", "missing ['issue', 'branch', 'status']"),
        (registry((220, 1, "b", "merged")) + "extra = 1\n", "unknown ['extra']"),
        (registry((220, 1, "b", "done")), "status must be one of"),
        (registry((220, 1, "", "reserved")), "branch must be a non-empty str"),
        (registry((1, 1, "b", "reserved")), "number must be from 2"),
        (registry((220, 1, "b", "reserved"), (220, 2, "c", "reserved")), "unique"),
        (registry((221, 1, "b", "reserved"), (220, 2, "c", "reserved")), "ascending"),
        (
            '[[reservation]]\nnumber = 220\nissue = true\nbranch = "b"\n'
            'status = "reserved"\n',
            "issue must be a non-empty int",
        ),
        ("[[reservation", "not valid TOML"),
    ],
)
def test_a_malformed_registry_is_refused(text, message):
    """Each kind of mistake in the registry is refused with its reason."""
    with pytest.raises(tool.CheckError) as error:
        tool.parse_registry(text, "copy")
    assert message in str(error.value)
    assert str(error.value).startswith("copy")


def test_an_optional_pr_field_is_accepted():
    """``pr`` is the only optional field, and is named in messages."""
    text = registry((220, 9, "pr/x", "reserved")) + "pr = 77\n"
    (reservation,) = tool.parse_registry(text, "copy")
    assert reservation.describe() == "branch pr/x (issue #9, PR #77)"


# --------------------------------------------------------------------------
# The check
# --------------------------------------------------------------------------


def test_a_number_reserved_for_this_branch_passes(monkeypatch, capsys):
    """A new file whose number main lacks and the registry gives this
    branch passes; other open PRs' different numbers do not matter."""
    fake = FakeRepo(
        {"origin/main": MAIN_FILES, "HEAD": [*MAIN_FILES, "0217_mine.sql"]},
        {"origin/main": registry((217, 5, "pr/mine", "reserved"))},
        prs=[pr(1, "pr/other", "0218_theirs.sql")],
    )
    rc, out = run(monkeypatch, capsys, fake)
    assert rc == 0, out
    assert "OK: 0217_mine.sql" in out
    assert "warning" not in out
    assert ["git", "fetch", "--quiet", "origin", "main"] in fake.calls


def test_a_number_already_on_main_conflicts(monkeypatch, capsys):
    """A new file reusing a number main already has fails, naming main's
    file and the next free number."""
    fake = FakeRepo(
        {"origin/main": MAIN_FILES, "HEAD": [*MAIN_FILES, "0216_mine.sql"]},
        prs=[pr(1, "pr/other", "0217_theirs.sql")],
    )
    rc, out = run(monkeypatch, capsys, fake)
    assert rc == 1
    assert "CONFLICT 0216_mine.sql: 0216 is already on" in out
    assert "as 0216_carry_send_stop.sql" in out
    assert "next free number is 0218" in out


def test_a_number_reserved_for_another_branch_conflicts(monkeypatch, capsys):
    """A reservation for another branch, in main's or this branch's copy
    of the registry, fails and names its holder."""
    fake = FakeRepo(
        {"origin/main": MAIN_FILES, "HEAD": [*MAIN_FILES, "0217_mine.sql"]},
        {
            "origin/main": registry((217, 5, "pr/other", "reserved")),
            "HEAD": registry((218, 6, "pr/third", "reserved")),
        },
        prs=1,
    )
    rc, out = run(monkeypatch, capsys, fake)
    assert rc == 1
    assert "0217 is reserved for branch pr/other (issue #5)" in out
    assert "--base origin/pr/other" in out
    assert "warning: skipping the open pull request check: offline" in out
    assert "not reserved for pr/mine" in out
    assert "next free number is 0219" in out


def test_a_number_another_open_pr_uses_conflicts(monkeypatch, capsys):
    """Another open PR's file with the same number fails; this branch's own
    PR and a stacked PR's identical file do not."""
    fake = FakeRepo(
        {"origin/main": MAIN_FILES, "HEAD": [*MAIN_FILES, "0217_mine.sql"]},
        prs=[
            pr(1, "pr/mine", "0217_mine.sql"),
            pr(2, "pr/other", "0217_theirs.sql"),
            pr(3, "pr/stacked", "0217_mine.sql"),
        ],
    )
    rc, out = run(monkeypatch, capsys, fake)
    assert rc == 1
    assert out.count("CONFLICT") == 1, out
    assert "0217 is used by open PR #2 (pr/other) as 0217_theirs.sql" in out


def test_a_stacked_branch_counts_only_its_own_files(monkeypatch, capsys):
    """With --base set to the parent PR's branch, the parent's frozen file
    and reservation are not this branch's; main is still checked."""
    parent = [*MAIN_FILES, "0217_parent.sql"]
    fake = FakeRepo(
        {
            "origin/main": MAIN_FILES,
            "origin/pr/parent": parent,
            "HEAD": [*parent, "0218_mine.sql"],
        },
        {
            "origin/main": registry(
                (217, 5, "pr/parent", "reserved"), (218, 6, "pr/mine", "reserved")
            )
        },
        prs=[pr(2, "pr/parent", "0217_parent.sql")],
    )
    rc, out = run(monkeypatch, capsys, fake, "--base", "origin/pr/parent")
    assert rc == 0, out
    assert "OK: 0218_mine.sql" in out


def test_two_new_files_with_one_number_conflict(monkeypatch, capsys):
    """Two new files on the branch cannot share a number."""
    head = [*MAIN_FILES, "0217_a.sql", "0217_b.sql"]
    fake = FakeRepo({"origin/main": MAIN_FILES, "HEAD": head})
    rc, out = run(monkeypatch, capsys, fake, "--offline")
    assert rc == 1
    assert "0217_a.sql: 0217 is used by two new files" in out


def test_offline_skips_fetch_and_gh(monkeypatch, capsys):
    """--offline starts neither git fetch nor gh; an unreserved number only
    warns."""
    fake = FakeRepo({"origin/main": MAIN_FILES, "HEAD": [*MAIN_FILES, "0217_x.sql"]})
    rc, out = run(monkeypatch, capsys, fake, "--offline")
    assert rc == 0, out
    assert "warning: 0217_x.sql: 0217 is not reserved for pr/mine" in out
    assert not [c for c in fake.calls if c[0] == "gh" or c[1] == "fetch"]


def test_no_new_files_passes(monkeypatch, capsys):
    """A branch without new frozen files has nothing to check."""
    fake = FakeRepo({"origin/main": MAIN_FILES, "HEAD": MAIN_FILES})
    rc, out = run(monkeypatch, capsys, fake, "--offline")
    assert rc == 0
    assert "No new frozen migration files on pr/mine" in out


def test_next_prints_the_next_free_number(monkeypatch, capsys):
    """--next counts main, both registry copies and open PRs."""
    fake = FakeRepo(
        {"origin/main": MAIN_FILES, "HEAD": MAIN_FILES},
        {"origin/main": registry((217, 5, "pr/a", "reserved"))},
        prs=[pr(2, "pr/b", "0219_b.sql")],
    )
    rc, out = run(monkeypatch, capsys, fake, "--next")
    assert (rc, out) == (0, "0220\n")


def test_next_keeps_warnings_off_standard_output(monkeypatch, capsys):
    """With the fetch and gh failing, --next's stdout is still the number."""
    fake = FakeRepo({"origin/main": MAIN_FILES, "HEAD": MAIN_FILES}, prs=1, fetch_rc=1)
    rc, out, err = run(monkeypatch, capsys, fake, "--next", split=True)
    assert (rc, out) == (0, "0217\n")
    assert "checking against the local origin/main" in err
    assert "skipping the open pull request check" in err


@pytest.mark.parametrize("output", ["not json", "{}", '[{"number": 1}]'])
def test_unexpected_gh_output_skips_the_pr_check(monkeypatch, capsys, output):
    """gh output that is not the expected list warns instead of failing."""
    fake = FakeRepo(
        {"origin/main": MAIN_FILES, "HEAD": [*MAIN_FILES, "0217_x.sql"]}, prs=output
    )
    rc, out = run(monkeypatch, capsys, fake)
    assert rc == 0, out
    assert "skipping the open pull request check: unexpected gh output" in out


def test_a_number_ahead_of_main_warns_of_the_gap(monkeypatch, capsys):
    """A reserved number above unmerged ones passes but names the gap and
    its holders, since the sequence test fails until they merge."""
    fake = FakeRepo(
        {"origin/main": MAIN_FILES, "HEAD": [*MAIN_FILES, "0219_mine.sql"]},
        {
            "origin/main": registry(
                (217, 5, "pr/a", "reserved"), (219, 7, "pr/mine", "reserved")
            )
        },
        prs=[pr(2, "pr/b", "0218_b.sql")],
    )
    rc, out = run(monkeypatch, capsys, fake)
    assert rc == 0, out
    assert "0217 (branch pr/a (issue #5)), 0218 (open PR #2 (pr/b))" in out
    assert "merges after them" in out


def test_mains_registry_copy_wins_over_the_branchs(monkeypatch, capsys):
    """A number main reassigned to this branch is not held by the branch's
    stale copy; the branch's copy still adds numbers main lacks."""
    fake = FakeRepo(
        {"origin/main": MAIN_FILES, "HEAD": [*MAIN_FILES, "0217_mine.sql"]},
        {
            "origin/main": registry((217, 5, "pr/mine", "reserved")),
            "HEAD": registry(
                (217, 4, "pr/abandoned", "reserved"), (218, 6, "pr/x", "reserved")
            ),
        },
    )
    rc, out = run(monkeypatch, capsys, fake, "--offline")
    assert rc == 0, out
    assert "pr/abandoned" not in out
    rc, out = run(monkeypatch, capsys, fake, "--offline", "--next")
    assert out == "0219\n"


@pytest.mark.parametrize(
    ("fake", "argv", "message"),
    [
        (FakeRepo({"origin/main": [], "HEAD": []}, branch="HEAD"), [], "detached"),
        (FakeRepo({"HEAD": []}), ["--offline"], "bad ref origin/main"),
        (
            FakeRepo({"origin/main": [], "HEAD": []}, {"origin/main": "status = 1\n"}),
            ["--offline"],
            "only [[reservation]]",
        ),
    ],
)
def test_a_check_that_cannot_run_exits_2(monkeypatch, capsys, fake, argv, message):
    """A detached HEAD, an unknown ref or a bad registry exit 2."""
    rc, out = run(monkeypatch, capsys, fake, *argv)
    assert rc == 2
    assert message in out


def test_a_base_that_looks_like_an_option_is_refused(capsys):
    """--base is passed to git, so a leading '-' is refused (PS-R-001)."""
    with pytest.raises(SystemExit):
        tool.parse_args(["--base=-x"])
    assert "must not start with '-'" in capsys.readouterr().err


def test_calls_go_through_the_preflight_runner(monkeypatch):
    """call() uses the pre-flight tool's limited() with a no-prompt, fixed
    locale environment (PS-R-002, PS-R-012); a fake runner records it."""
    seen = {}

    def limited(command, limit, *, what=None, env=None):
        seen.update(command=command, limit=limit, env=env)
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr(tool.preflight, "limited", limited)
    monkeypatch.setenv("LC_ALL", "fr_FR.UTF-8")
    tool.call(["git", "status"], 5)
    assert seen["command"] == ["git", "status"] and seen["limit"] == 5
    env = seen["env"]
    assert env["LC_ALL"] == "C"
    assert env["GIT_TERMINAL_PROMPT"] == "0" and env["GH_PROMPT_DISABLED"] == "1"
