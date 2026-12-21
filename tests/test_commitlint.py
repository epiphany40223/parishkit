"""The pull request commit message check (#3241) and what it is built from.

CI's ``commits`` job runs commitlint, pinned in tools/ci/commitlint, on every
commit a pull request adds; the rules' own sample messages
(tools/ci/commitlint/commitlint.test.mjs) run in that job, under Node. These
tests need no Node: they hold the pins to the lock file, the documented
types and scopes to the configuration's, the job's shape, and the
grandfathering rule its check step applies, run with stand-ins for
commitlint and gh.
"""

import importlib.util
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
COMMITLINT = ROOT / "tools" / "ci" / "commitlint"
CONVENTIONS = json.loads((COMMITLINT / "conventions.json").read_text())
SPEC = "docs/specs/intro/spec.md"
CHECK_STEP = "Check the pull request's commit messages"
LABEL = "commits: grandfathered"
BEFORE, AFTER = "2026-12-15T16:52:57Z", "2026-12-16T00:00:00Z"


def commits_job():
    """The CI workflow's commits job."""
    workflow = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())
    return workflow["jobs"]["commits"]


def step(name):
    """The commits job's step called NAME."""
    (found,) = [s for s in commits_job()["steps"] if s.get("name") == name]
    return found


def test_commitlint_is_pinned_exactly_by_its_lock_file():
    """Like the browser test packages, every direct dependency is an exact
    version that the lock file records, with an integrity hash for every
    package it installs."""
    package = json.loads((COMMITLINT / "package.json").read_text())
    lock = json.loads((COMMITLINT / "package-lock.json").read_text())
    pins = package["devDependencies"]
    assert set(pins) == {"@commitlint/cli", "@commitlint/config-conventional"}
    assert not package.get("dependencies")
    for name, version in pins.items():
        assert re.fullmatch(r"\d+\.\d+\.\d+", version), name
        assert lock["packages"][f"node_modules/{name}"]["version"] == version
    assert lock["packages"][""]["devDependencies"] == pins
    installed = {k: v for k, v in lock["packages"].items() if k}
    assert installed
    assert all(entry.get("integrity") for entry in installed.values())


def listed(text, label):
    """The backticked words after LABEL ("Types:") up to the sentence's end."""
    found = re.search(rf"{label}:(.*?)\.(?:\s|$)", text, re.S)
    assert found, label
    return re.findall(r"`([^`]+)`", found[1])


def text_of(document):
    """A document's text with its line breaks and runs of spaces collapsed."""
    return " ".join((ROOT / document).read_text().split())


def test_the_spec_lists_exactly_the_configured_types_and_scopes():
    """The intro spec names the types and scopes commitlint enforces, in
    the same order, so the lists cannot drift. CLAUDE.md links to the spec
    rather than copying them."""
    text = (ROOT / SPEC).read_text()
    assert listed(text, "Types") == CONVENTIONS["types"]
    assert listed(text, "Scopes") == CONVENTIONS["scopes"]
    assert "Types:" not in (ROOT / "CLAUDE.md").read_text()


@pytest.mark.parametrize(
    ("document", "header", "body"),
    [
        ("CLAUDE.md", "of at most {} characters", "lines at {} characters"),
        (SPEC, "at most {} characters", "longer than {} characters"),
    ],
)
def test_the_documents_state_the_configured_limits(document, header, body):
    """CLAUDE.md and the intro spec give the header and line limits
    commitlint enforces."""
    text = text_of(document)
    assert header.format(CONVENTIONS["header_max_length"]) in text
    assert body.format(CONVENTIONS["body_max_line_length"]) in text


def test_the_spec_gives_the_job_s_cut_over():
    """The spec's grandfathering cut-over is the job's."""
    env = step(CHECK_STEP)["env"]
    assert f"({env['GRANDFATHER_OPENED_BEFORE']}," in text_of(SPEC)


def test_the_commits_job_checks_every_pull_request_on_its_own():
    """The job runs for every pull request event, drafts too, needs nothing
    and nothing needs it, so it never waits for or skips a test job. It
    installs the pinned commitlint without install scripts, tests the rules
    on their samples first, then checks the test merge commit's parents'
    range, with the whole history fetched."""
    workflow = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())
    jobs = workflow["jobs"]
    job = jobs["commits"]
    assert job["if"] == "${{ github.event_name == 'pull_request' }}"
    assert "needs" not in job
    for other in jobs.values():
        needs = other.get("needs", [])
        assert "commits" not in ([needs] if isinstance(needs, str) else needs)
    assert job["timeout-minutes"] <= 5
    assert job["permissions"] == {"contents": "read", "pull-requests": "read"}
    assert "continue-on-error" not in job
    assert not [s for s in job["steps"] if "continue-on-error" in s]
    checkout = job["steps"][0]
    assert checkout["with"]["fetch-depth"] == 0
    assert checkout["with"]["persist-credentials"] is False
    (node,) = [s for s in job["steps"] if "actions/setup-node" in s.get("uses", "")]
    assert node["with"]["cache-dependency-path"] == (
        "tools/ci/commitlint/package-lock.json"
    )
    install = step("Install commitlint")["run"]
    assert install.startswith("npm ci --ignore-scripts ")
    assert "--prefix tools/ci/commitlint" in install
    names = [s.get("name") for s in job["steps"]]
    assert names.index("Test the commit message rules") < names.index(CHECK_STEP)
    assert step("Test the commit message rules")["run"] == (
        "node --test tools/ci/commitlint/commitlint.test.mjs"
    )
    # Release Please's changelog clean-up (#3444), which needs Node too.
    assert step("Test the changelog clean-up")["run"] == (
        "node --test tools/ci/changelog-once.test.cjs"
    )
    check = step(CHECK_STEP)
    assert "git rev-list --no-merges --reverse HEAD^1..HEAD^2" in check["run"]
    assert "--config tools/ci/commitlint/commitlint.config.mjs" in check["run"]
    assert "if" not in check
    # Values reach the script through env, never interpolated into it.
    assert "${{" not in check["run"]
    assert check["env"]["CREATED"] == "${{ github.event.pull_request.created_at }}"
    assert check["env"]["GRANDFATHER_OPENED_BEFORE"] == AFTER
    assert check["env"]["LABEL"] == LABEL


def run_check(tmp_path, status, created, labels=None, gh_fails=0, **git):
    """Run the check step with stand-ins; return the result and the calls.

    git lists the commits SHAS (default "a1 b2"; exit 128 instead when
    REV_LIST_FAILS) and prints "message of SHA" as each one's message.
    commitlint is a script in tmp_path's tools/ci/commitlint that prints its
    arguments, the header it read and whether it sees GH_TOKEN, and exits
    STATUS for commit b2 and 0 for any other. gh prints LABELS (one per
    line) after failing GH_FAILS times, and sleep returns at once. Each git
    and gh call is logged to a file.
    """
    shas = " ".join(git.get("shas", ("a1", "b2")))
    rev_list_status = 128 if git.get("rev_list_fails") else 0
    fake = tmp_path / "tools/ci/commitlint/node_modules/.bin/commitlint"
    fake.parent.mkdir(parents=True, exist_ok=True)
    fake.write_text(
        "#!/bin/sh\n"
        "read -r header\n"
        'echo "commitlint $* header=$header token=${GH_TOKEN-unset}"\n'
        f'case "$header" in *b2) exit {status};; esac\n'
    )
    fake.chmod(0o755)
    calls = tmp_path / "calls"
    stand_ins = (
        "sleep() { :; }\n"
        "git() {\n"
        f'  echo "git $*" >> {calls}\n'
        '  case "$1" in\n'
        f"    rev-list) [ {rev_list_status} = 0 ] || return {rev_list_status};"
        f" printf '%s\\n' {shas} ;;\n"
        '    log) echo "message of ${!#}" ;;\n'
        "  esac\n"
        "}\n"
        "gh() {\n"
        f'  echo "gh $*" >> {calls}\n'
        f'  if [ "$(grep -c ^gh {calls})" -le {gh_fails} ]; then return 1; fi\n'
        f"  printf '%s\\n' {' '.join(repr(label) for label in labels or [])}\n"
        "}\n"
    )
    check = step(CHECK_STEP)
    env = {
        **os.environ,
        **check["env"],
        "GH_TOKEN": "t",
        "GH_REPO": "owner/repo",
        "NUMBER": "7",
        "CREATED": created,
    }
    result = subprocess.run(
        ["bash", "-eo", "pipefail", "-c", stand_ins + check["run"]],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    logged = calls.read_text().splitlines() if calls.exists() else []
    return result, logged


def gh_calls(calls):
    """The gh calls among a run's logged calls."""
    return [call for call in calls if call.startswith("gh ")]


def test_passing_commits_pass_without_reading_labels(tmp_path):
    """Each non-merge commit between the test merge commit's parents is
    checked on its own, oldest first, by a commitlint that never sees the
    token; their success is the job's, and no label is read."""
    result, calls = run_check(tmp_path, 0, AFTER)
    assert result.returncode == 0, result.stderr
    assert calls == [
        "git rev-list --no-merges --reverse HEAD^1..HEAD^2",
        "git log -1 --format=%B a1",
        "git log -1 --format=%B b2",
    ]
    checked = [line for line in result.stdout.splitlines() if "commitlint" in line]
    assert checked == [
        "commitlint --config tools/ci/commitlint/commitlint.config.mjs --verbose"
        f" header=message of {sha} token=unset"
        for sha in ("a1", "b2")
    ]


def test_an_empty_range_passes_and_a_failed_listing_fails(tmp_path):
    """No commits of its own (a pull request whose head main already has)
    passes; a range git cannot list fails rather than check nothing."""
    result, calls = run_check(tmp_path, 1, AFTER, shas=())
    assert result.returncode == 0, result.stderr
    assert "commitlint" not in result.stdout
    result, calls = run_check(tmp_path / "again", 0, AFTER, rev_list_fails=True)
    assert result.returncode == 1
    assert "::error::Commit messages: cannot list" in result.stdout
    assert "commitlint" not in result.stdout


def test_a_failing_commit_fails_the_job_after_every_commit_is_checked(tmp_path):
    """One bad commit fails the job, and the commits after it are still
    checked, so one run names every message to reword."""
    result, _ = run_check(tmp_path, 1, AFTER, shas=("b2", "c3"))
    assert result.returncode == 1
    assert "header=message of c3" in result.stdout
    assert "::error::Commit messages: reword each failing commit" in result.stdout


@pytest.mark.parametrize(
    ("created", "labels", "passes"),
    [
        # Opened before the cut-over and labelled: grandfathered.
        (BEFORE, [LABEL], True),
        (BEFORE, ["ci: all-engines", LABEL], True),
        # Without the label, or with a lookalike, it must be reworded.
        (BEFORE, [], False),
        (BEFORE, ["commits: grandfathered?", "commits"], False),
        # Opened at or after the cut-over: the label never excuses it.
        (AFTER, [LABEL], False),
        ("2027-01-01T00:00:00Z", [LABEL], False),
        # A creation time not in GitHub's form is never before the cut-over.
        ("", [LABEL], False),
        ("2026-12-15", [LABEL], False),
    ],
)
def test_only_an_old_labelled_pull_request_is_grandfathered(
    tmp_path, created, labels, passes
):
    """A failed check passes, with a notice, only for a pull request opened
    before the cut-over that now carries the label; otherwise it fails and
    says how to fix it. Labels are read from the
    API only for a pull request opened before the cut-over."""
    result, calls = run_check(tmp_path, 1, created, labels)
    assert result.returncode == (0 if passes else 1), result.stderr
    if passes:
        assert (
            f"::notice::Commit messages: this pull request was opened before "
            f"the {AFTER} cut-over and carries '{LABEL}'"
        ) in result.stdout
        assert "::error::" not in result.stdout
    else:
        assert "::error::Commit messages: reword each failing commit" in result.stdout
    before = created == BEFORE
    assert gh_calls(calls) == (
        ["gh api repos/owner/repo/pulls/7 --jq .labels[].name"] if before else []
    )


def test_labels_are_read_again_and_a_lost_read_fails(tmp_path):
    """gh is tried three times; two failures then the label passes, and
    three failures warn and fail the check rather than grandfather it."""
    result, calls = run_check(tmp_path, 1, BEFORE, [LABEL], gh_fails=2)
    assert result.returncode == 0, result.stderr
    assert len(gh_calls(calls)) == 3
    result, calls = run_check(tmp_path / "again", 1, BEFORE, [LABEL], gh_fails=3)
    assert result.returncode == 1
    assert len(gh_calls(calls)) == 3
    assert "::warning::Commit messages: GitHub did not return" in result.stdout


TITLE_STEP = "Check the pull request's title"
SPEC_FILE = importlib.util.spec_from_file_location(
    "ci_release_please", ROOT / "tools" / "ci" / "release_please.py"
)
release_please = importlib.util.module_from_spec(SPEC_FILE)
SPEC_FILE.loader.exec_module(release_please)
OWN = ["src/parishkit/stewardship/cli.py", "docs/a.md", "tests/test_a.py"]


def block(*entries):
    """A description with a commit override block, as GitHub stores it."""
    text = "\n\n".join(entries)
    return f"Why.\n\nBEGIN_COMMIT_OVERRIDE\n{text}\nEND_COMMIT_OVERRIDE\n".replace(
        "\n", "\r\n"
    )


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        ("feat(stewardship)!: drop PostgreSQL 18", "major"),
        ("docs!: drop it", "major"),
        ("fix(ui): a\n\nWhy.\n\nBREAKING CHANGE: needs PostgreSQL 19", "major"),
        ("fix(ui): a\n\nThis is no BREAKING CHANGE: it only says so.", "patch"),
        ("feat: a page", "minor"),
        ("fix(ui): a", "patch"),
        ("perf: a", "patch"),
        ("revert: feat: a page", "patch"),
        ("refactor(stewardship): a", "none"),
        ("chore(release): release stewardship 1.49.0", "none"),
        # Old-style commits, as in a grandfathered pull request.
        ("stewardship: a page", "none"),
        ("Merge branch 'main'", "none"),
    ],
)
def test_the_rank_is_the_version_change_release_please_makes(message, expected):
    """Breaking over feat over fix, perf and revert, over everything else."""
    ranked = release_please.RANKS[release_please.rank(message)]
    # An old-style "area: text" header has a form Release Please can parse,
    # but no type that changes a version.
    assert ranked == expected


@pytest.mark.parametrize(
    ("title", "body", "messages", "error"),
    [
        ("fix(sync): a", None, [], None),
        ("feat: a", "", ["fix: a", "feat: b", "test: c"], None),
        # Stronger than its commits is fine: it may say more than they do.
        ("feat: a", "", ["refactor: a"], None),
        # A commit written before the last release is never read, so a weaker
        # title would lose its version change.
        ("fix: a", "", ["test: a", "feat: b"], "'feat: b' gives a minor one"),
        ("refactor: a", "", ["fix: b"], "gives a patch one"),
        ("feat: a", "", ["feat!: b"], "gives a major one"),
        ("docs: a", "", ["fix: b\n\nBREAKING CHANGE: c"], "gives a major one"),
        # The old-style commits of a grandfathered pull request have no type.
        ("fix: a", "", ["stewardship: a page", "tests: b"], None),
        ("stewardship: a page", "", ["stewardship: a page"], "not a commit header"),
        ("Bump grype from 1 to 2", "", [], "not a commit header"),
        # Release Please cannot parse "!" in a merge commit's body.
        ("feat!: a", "Why.", ["feat!: a"], "also needs a BEGIN_COMMIT_OVERRIDE"),
        ("feat!: a", block("feat!: a", "fix: b"), ["feat!: a"], None),
        # The block replaces the title and the commits, so it must rank as
        # high as both.
        ("fix: a", block("fix: a", "feat: b\n\nWhy b."), ["feat: c"], None),
        ("feat: a", block("fix: a"), [], "strongest entry gives a patch"),
        ("feat: a", block("feat: a"), ["feat!: c"], "theirs a major one"),
        ("feat: a", block("feat: a", "BREAKING CHANGE: c"), ["feat!: c"], None),
        ("feat: a", block("- feat: a"), [], "must start with a commit header"),
        ("feat: a", block("oops: a"), [], "'oops: a' is not a commit header"),
        ("feat: a", block(""), [], "must start with a commit header"),
        # Release Please takes any mention for the block (#3241).
        ("feat: a", "A BEGIN_COMMIT_OVERRIDE block.", [], "outside a block"),
        ("feat: a", "See `BEGIN_COMMIT_OVERRIDE`.\n" + block("feat: a"), [], "outside"),
        ("feat: a", block("feat: a") + block("fix: a"), [], "outside a block"),
        ("feat: a", "BEGIN_COMMIT_OVERRIDE\nfeat: a", [], "outside a block"),
        ("feat: a", "    BEGIN_COMMIT_OVERRIDE\nfeat: a", [], "outside a block"),
        ("feat: a", "END_COMMIT_OVERRIDE", [], "outside a block"),
    ],
)
def test_a_title_or_its_override_carries_the_strongest_change(
    title, body, messages, error
):
    """What Release Please would read of the pull request alone must give the
    version its commits earn."""
    found = release_please.problems(title, body, messages, OWN)
    if error is None:
        assert found == []
    else:
        assert len(found) == 1 and error in found[0]


@pytest.mark.parametrize(
    ("path", "products"),
    [
        ("src/parishkit/stewardship/a.py", None),
        ("src/parishkit/ui/a.css", "stewardship and sync"),
        ("src/parishkit/sync/a.py", "stewardship and sync"),
        ("src/parishkit/statements/a.py", "stewardship and statements"),
        ("docs/guides/a.md", None),
    ],
)
def test_a_breaking_change_touches_one_products_files(path, products):
    """Files, not scopes, decide whose release a change is in, so shared code
    beside a breaking change would give the other product a major version. A
    change that breaks nothing may touch both."""
    body = block("feat(stewardship)!: a")
    found = release_please.problems("feat(stewardship)!: a", body, [], [*OWN, path])
    assert bool(found) == bool(products)
    if products:
        assert f"here {products}" in found[0]
    assert release_please.problems("feat: a", "", [], [*OWN, path]) == []


@pytest.mark.parametrize("refused", [False, True])
def test_the_title_step_reads_the_pull_request_as_it_is_now(tmp_path, refused):
    """In a real test merge commit, with stand-ins for gh and commitlint: the
    title comes from the API, the commits and files from git, and commitlint
    judges every header without ever seeing the token."""
    shutil.copytree(ROOT / "tools/ci", tmp_path / "tools/ci", ignore=_no_modules)
    configurations = ROOT / ".github/release-please"
    shutil.copytree(configurations, tmp_path / ".github/release-please")
    fake = tmp_path / "tools/ci/commitlint/node_modules/.bin/commitlint"
    fake.parent.mkdir(parents=True)
    fake.write_text(
        "#!/bin/sh\n"
        '[ -z "${GH_TOKEN-}" ] || exit 9\n'
        "read -r header\n"
        'echo "judged $header"\n'
        "grep -q '^Signed-off-by: ' || exit 1\n"
        f"exit {int(refused)}\n"
    )
    fake.chmod(0o755)
    identity = ["-c", "user.name=T", "-c", "user.email=t@example.org"]

    def git(*args):
        subprocess.run(
            ["git", *identity, *args], cwd=tmp_path, check=True, capture_output=True
        )

    git("init", "-q", "-b", "main")
    git("commit", "-q", "--allow-empty", "-m", "feat!: main's own")
    git("checkout", "-q", "-b", "topic")
    (tmp_path / "a.py").write_text("a\n")
    git("add", "a.py")
    git("commit", "-q", "-m", "feat(stewardship): a page\n\nWhy.")
    git("checkout", "-q", "main")
    git("merge", "-q", "--no-ff", "-m", "Merge", "topic")
    check = step(TITLE_STEP)
    assert "${{" not in check["run"] and "if" not in check
    outputs = []
    for title in ("feat(stewardship): a page", "fix(stewardship): a page"):
        (tmp_path / "answer").write_text(json.dumps({"title": title, "body": None}))
        stand_in = 'gh() { echo "gh $*" >&2; cat answer; }\n'
        result = subprocess.run(
            ["bash", "-eo", "pipefail", "-c", stand_in + check["run"]],
            cwd=tmp_path,
            env={
                **os.environ,
                **check["env"],
                "GH_TOKEN": "t",
                "GH_REPO": "owner/repo",
                "NUMBER": "7",
                "RUNNER_TEMP": str(tmp_path),
            },
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        assert result.stderr == "gh api repos/owner/repo/pulls/7\n"
        assert f"judged {title}\n" in result.stdout
        outputs.append((result.returncode, result.stdout))
    (good, _), (weak, said) = outputs
    assert (good, weak) == (int(refused), 1)
    assert "::error::Pull request title: its type gives a patch" in said
    assert ("commitlint refuses" in said) == refused


def _no_modules(_directory, names):
    """shutil.copytree's ignore: an installed commitlint, left out."""
    return [name for name in names if name in ("node_modules", "__pycache__")]
