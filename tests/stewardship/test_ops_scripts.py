"""The operator helper scripts in tools/stewardship-ops (#459).

They drive GitHub and a deployment's host, so, like the upgrade and local
scripts' tests, these run them with stand-ins on PATH: a scripted `gh` that
answers as Actions would, and a recording `ssh` whose answers stand in for
psql and docker on the host. The release helper runs against a real
temporary git repository with a bare remote, so its version check, tag and
push are the real thing. What is pinned: argument handling and refusals
(nothing reaches gh, git push or ssh after a refusal), the timeout records,
the generic psql invocation, the ssh limits, and the send report's SQL being
taken from its guide at run time. The scripts' own SQL runs against the
PostgreSQL test schema in database/test_ops_sql_postgresql.py.
"""

# PS-R-018: this file may run only in a test container; outside one,
# tests/conftest.py leaves it out before import and this refuses the import.
# ruff: noqa: E402
import os
import sys

if sys.platform != "linux" or os.environ.get("PARISHKIT_CONTAINER_TESTS") != "1":
    raise RuntimeError(
        f"{__name__} runs only on Linux with PARISHKIT_CONTAINER_TESTS=1 "
        "(a test container or CI; PS-R-018, tests/conftest.py)"
    )

import json
import re
import shlex
import shutil
import subprocess
from pathlib import Path

import pytest

from .test_ops_ssh_kex import (
    NO_PQ,
    SSH_OPTIONS,
    SSH_OPTIONS_OLD,
    SSH_Q,
    SSH_Q_NONE,
    SSH_Q_OLD,
)

# This module runs the operator scripts for real, kill paths included, so all of
# it, its static checks and any test added later too, runs only isolated
# (tests/conftest.py, #2743).
pytestmark = pytest.mark.container_only

ROOT = Path(__file__).resolve().parents[2]
OPS = ROOT / "tools" / "stewardship-ops"
SCRIPTS = (
    "ci-watch.sh",
    "merge-train.sh",
    "release.sh",
    "predeploy-check.sh",
    "send-monitor.sh",
    "send-report.sh",
)
REPORT_GUIDE = ROOT / "docs" / "guides" / "stewardship-mail-send-report.md"
OPS_GUIDE = ROOT / "docs" / "guides" / "stewardship-operator-scripts.md"
RUNBOOK = ROOT / "docs" / "guides" / "stewardship-deployment-runbook.md"
IMAGE = "ghcr.io/epiphany40223/parishkit/stewardship@sha256:" + "e" * 64
PSQL = (
    "docker exec -i stewardship-postgres-1 psql -X -U {login} "
    "-d stewardship -v ON_ERROR_STOP=1"
)
# The scripts that only read use the SELECT-only login; the send report's
# temporary view needs the operator (#3805).
INSPECT_PSQL = PSQL.format(login="pk_stewardship_inspect")
OPERATOR_PSQL = PSQL.format(login="pk_stewardship_operator")


def executable_stub(bin_dir, name, body):
    """Write a bash stand-in into a directory that can run it."""
    bin_dir.mkdir(parents=True, exist_ok=True)
    probe = bin_dir / "probe"
    if not probe.exists():
        probe.write_text("#!/usr/bin/env bash\nexit 0\n")
        probe.chmod(0o755)
        # The Compose test container mounts /tmp noexec, so the stand-ins
        # could not run there; the other CI jobs still run these tests.
        try:
            subprocess.run([str(probe)])
        except PermissionError:
            pytest.skip("the temporary directory cannot run the stand-in programs")
    path = bin_dir / name
    path.write_text(f"#!/usr/bin/env bash\n{body}\n")
    path.chmod(0o755)


def clean_env(tmp_path, bin_dir, **extra):
    """The environment without the operator's own STEWARDSHIP_ settings."""
    base = {k: v for k, v in os.environ.items() if not k.startswith("STEWARDSHIP_")}
    return {
        **base,
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "STEWARDSHIP_POLL_SECONDS": "1",
        "STEWARDSHIP_OPS_LOG": str(tmp_path / "ops.log"),
        **extra,
    }


# A pause is at least a second (#2671 B1), and a watch limit at least a
# minute, so the scripts the tests run use a copy of lib.sh on a test clock:
# a pause moves $SECONDS on by its length instead of sleeping. Only the
# signal tests below, which need a real pause, run lib.sh as it is.
TEST_CLOCK = (
    "\n# The tests' clock (test_ops_scripts.py): a pause moves $SECONDS on.\n"
    "ops_sleep() { SECONDS=$((SECONDS + $1)); }\n"
)


def on_test_clock(lib):
    """Put a copy of lib.sh on the test clock (once)."""
    text = lib.read_text()
    if TEST_CLOCK not in text:
        lib.write_text(text + TEST_CLOCK)


def clocked(tmp_path, script):
    """The script to run: a copy beside a lib.sh on the test clock.

    A script of this checkout is copied, with the files it reads (its SQL,
    and the send report's guide at its path relative to the script), into
    tmp_path/clock; a copy already in a test's tree gets its own lib.sh
    put on the clock.
    """
    if script.parent != OPS:
        on_test_clock(script.parent / "lib.sh")
        return script
    ops = tmp_path / "clock" / "tools" / "stewardship-ops"
    ops.mkdir(parents=True, exist_ok=True)
    # lib.sh sources ssh-kex.sh from its own directory (#2594).
    for path in (script, OPS / "lib.sh", OPS / "ssh-kex.sh", *OPS.glob("*.sql")):
        shutil.copy(path, ops / path.name)
    guides = ops.parent.parent / "docs" / "guides"
    guides.mkdir(parents=True, exist_ok=True)
    shutil.copy(REPORT_GUIDE, guides / REPORT_GUIDE.name)
    on_test_clock(ops / "lib.sh")
    return ops / script.name


def lines(path):
    """The lines a recording stand-in wrote, or none."""
    return path.read_text().splitlines() if path.exists() else []


def test_scripts_are_executable_strict_bash():
    """Shebang, executable bit, strict mode, `bash -n` and a usage header."""
    for name in SCRIPTS:
        script = OPS / name
        text = script.read_text()
        assert text.startswith("#!/usr/bin/env bash\n"), name
        assert os.access(script, os.X_OK), name
        assert "set -euo pipefail" in text, name
        assert "# Usage: tools/stewardship-ops/" + name in text, name
        assert subprocess.run(["bash", "-n", str(script)]).returncode == 0, name
    for name in ("lib.sh", "ssh-kex.sh"):
        assert subprocess.run(["bash", "-n", str(OPS / name)]).returncode == 0


def test_an_inherited_timeout_return_is_reset(tmp_path):
    """OPS_TIMEOUT_RETURNS from the environment (a caller's prefix
    assignment, which bash exports) never changes how a timeout ends."""
    result = subprocess.run(
        ["bash", "-c", f'. "{OPS / "lib.sh"}"\nprintf "[%s]" "$OPS_TIMEOUT_RETURNS"'],
        env=clean_env(tmp_path, tmp_path, OPS_TIMEOUT_RETURNS="1"),
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == "[]"


def test_a_job_gets_no_pager_and_no_prompt(tmp_path):
    """A limited call is a background job that never gets the terminal, so a
    pager (the operator's PAGER=less) or a prompt would stop it until its
    limit: gh and git run with no pager and no prompt (ops_start)."""
    bin_dir = tmp_path / "bin"
    executable_stub(
        bin_dir,
        "gh",
        'echo "gh $GH_PAGER $GIT_PAGER $GH_PROMPT_DISABLED $GIT_TERMINAL_PROMPT"',
    )
    script = f'. "{OPS / "lib.sh"}"\nops_gh pr view 1\nops_job "a test" gh\n'
    result = subprocess.run(
        ["bash", "-c", script],
        env=clean_env(
            tmp_path,
            bin_dir,
            PAGER="less",
            GH_PAGER="less",
            GIT_PAGER="less",
            GH_PROMPT_DISABLED="",
            GIT_TERMINAL_PROMPT="1",
        ),
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == "gh cat cat 1 0\n" * 2


def test_shellcheck_is_clean():
    """Every script and the shared library pass shellcheck at default severity."""
    if shutil.which("shellcheck") is None:
        if os.environ.get("GITHUB_ACTIONS") == "true":
            pytest.fail("the CI runner lacks shellcheck")
        pytest.skip("shellcheck is not installed")
    result = subprocess.run(
        [
            "shellcheck",
            "-s",
            "bash",
            *(str(OPS / n) for n in (*SCRIPTS, "lib.sh", "ssh-kex.sh")),
        ],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_nothing_names_a_host_or_deployment():
    """The repository is public: hosts and UUIDs come from the environment."""
    uuid = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
    # Any dotted host name, apart from the public services the scripts use.
    host = re.compile(r"\b(?:[a-z0-9-]+\.)+(?:org|com|net|io|us|church|edu)\b")
    allowed = {"github.com", "ghcr.io"}
    for path in OPS.iterdir():
        # OpenSSH's own key exchange name (ssh-kex.sh) is no host or user.
        text = path.read_text().replace("sntrup761x25519-sha512@openssh.com", "")
        assert not uuid.search(text), path
        assert {m.group(0) for m in host.finditer(text)} <= allowed, path
        # No user@host ssh destination either (the GitHub URL form aside).
        assert not re.search(r"\b(?!git@github)[a-z_][a-z0-9_-]*@[a-z0-9]", text), path


@pytest.mark.parametrize("name", SCRIPTS)
def test_help_prints_the_header(tmp_path, name):
    """-h prints the usage header and touches nothing."""
    result = subprocess.run(
        ["bash", str(OPS / name), "-h"],
        env=clean_env(tmp_path, tmp_path / "bin"),
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    assert "Usage: tools/stewardship-ops/" + name in result.stdout
    assert "STEWARDSHIP_" in result.stdout


def test_the_guides_link_the_scripts():
    """The operator guide names every script; the runbook and report link it."""
    text = OPS_GUIDE.read_text()
    for name in SCRIPTS:
        assert f"tools/stewardship-ops/{name}" in text, name
    assert "stewardship-operator-scripts.md" in RUNBOOK.read_text()
    assert "stewardship-operator-scripts.md" in REPORT_GUIDE.read_text()


def sql_literals(text, column):
    """The quoted values compared with `column` (= or IN) in a SQL file."""
    found = set()
    for match in re.finditer(
        rf"\b{column}\s*(?:=\s*'([a-z_]+)'|IN\s*\(([^)]*)\))", text
    ):
        if match.group(1):
            found.add(match.group(1))
        else:
            found.update(re.findall(r"'([a-z_]+)'", match.group(2)))
    return found


def task_states():
    """TASK_STATES from jobs/models.py, read without importing Django."""
    import ast

    source = (ROOT / "src/parishkit/stewardship/jobs/models.py").read_text()
    for node in ast.parse(source).body:
        if isinstance(node, ast.Assign) and any(
            getattr(target, "id", None) == "TASK_STATES" for target in node.targets
        ):
            return set(ast.literal_eval(node.value))
    raise AssertionError("TASK_STATES not found")


def test_sql_state_literals_are_real_states():
    """Every state the scripts' SQL names exists in the application's vocabulary."""
    from parishkit.stewardship.jobs.delivery_states import DeliveryState

    delivery = {state.value for state in DeliveryState}
    vocabulary = {
        "stewardship_task_run": task_states(),
        "stewardship_outbox_message": delivery,
    }
    named = {table: set() for table in vocabulary}
    # Each state literal belongs to the table of the FROM before it.
    parts = re.split(
        r"FROM (stewardship_task_run|stewardship_outbox_message)\b",
        (OPS / "predeploy.sql").read_text(),
    )
    for table, segment in zip(parts[1::2], parts[2::2], strict=True):
        named[table] |= sql_literals(segment, "state")
    for table, states in named.items():
        assert states and states <= vocabulary[table], (table, states)
    # The unfinished task states are the application's nonterminal four.
    assert {"queued", "running", "retry_wait", "abandoned"} <= named[
        "stewardship_task_run"
    ]
    # send-monitor.sh's settled rule names the in-flight delivery states.
    monitor = (OPS / "send-monitor.sh").read_text()
    in_flight = re.search(r"\((pending\|submitting\|retry_wait)\)=", monitor)
    assert in_flight and set(in_flight.group(1).split("|")) <= delivery


# ---------------------------------------------------------------------------
# A scripted gh. FAKE_RUN_STATE is every run's status|conclusion|failed jobs
# (default a success); FAKE_GH_FAIL makes `run view` fail and FAKE_GH_SLEEP
# makes it hang that many seconds first; FAKE_MERGEABLE is
# what a pull request answers; FAKE_HEAD, FAKE_EVENT and FAKE_TITLE are a
# run's default commit, event and run name; ci_runs (a file) lists the
# dispatch CI runs, newest first, one "id[|commit[|run name]]" per line, and
# watching a run puts FAKE_NEWER at its top (a run started meanwhile); the
# run list that
# release_evidence.py reads renders ci_runs as JSON, and a run's jobs list
# FAKE_RUN_STATE's failed jobs and every other REQUIRED_JOBS job (passed);
# FAKE_PULL is the open release pull request, "NUMBER HEAD", and `pr merge`
# merges it into the bare remote FAKE_REMOTE's main as GitHub would, then
# tags the merge commit FAKE_TAG as Release Please would (no tag without
# it), unless FAKE_MERGE_FAIL is set; with FAKE_RACE, main first gains a
# commit that changes a file; FAKE_MERGE_STATES is what GitHub answers for its
# merge state, one per read and the last one from then on, FAKE_PULL_TITLE and
# FAKE_PULL_NOW its title and head, FAKE_CHECKS its checks ("bucket name"
# lines; by default every required one passed) and FAKE_BUILDS the Release
# Please builds on main's head, newest first;
# FAKE_RELEASE_RUN is a release.yml run that exists once FAKE_REMOTE holds a
# tag; a run's log names IMAGE on its "Application image:" line, plus
# FAKE_LOG_EXTRA (another line) when set; `attestation verify` passes unless
# FAKE_ATTEST_FAIL is set, and its --help names the flags release.sh uses
# except FAKE_GH_LACKS (one flag, then named only in prose), as an older
# gh does; with FAKE_HELP_FAIL it fails as a gh without attestation does.
# With FAKE_MOVE_MAIN, that --help call (in release.sh's step 1, after it
# read main) also lands an empty commit on FAKE_REMOTE's main.
# Every product's required jobs (release_evidence.REQUIRED_JOBS, which
# test_release_evidence.py pins this to), which a fake run's jobs list.
REQUIRED_JOBS = (
    "validate stewardship-compose stewardship-browser stewardship-postgresql "
    "sync-tests sync-browser sync-image sync-process sync"
)
# What main's branch rules require of a pull request.
RELEASE_CHECKS = "validate stewardship-compose sync DCO"
FAKE_GH = rf"""
echo "gh $*" >>"$FAKE_DIR/gh.calls"
runs=$FAKE_DIR/ci_runs
prepend() {{ {{ echo "$1"; cat "$runs"; }} >"$runs.new"; mv "$runs.new" "$runs"; }}
bare=(git --git-dir="$FAKE_REMOTE")
case "$*" in
    "api repos/"*/actions/runs/*/jobs*)
        # A run's jobs (#2208): each job FAKE_RUN_STATE names as failed
        # failed; every product's other required job passed.
        IFS='|' read -r _ _ failed <<<"${{FAKE_RUN_STATE:-completed|success|}}"
        jobs='' n=0
        for name in {REQUIRED_JOBS}; do
            case ", $failed, " in *", $name, "*) continue ;; esac
            jobs+=',{{"name":"'"$name"'","conclusion":"success"}}' n=$((n + 1))
        done
        while IFS= read -r name; do
            [ -n "$name" ] || continue
            jobs+=',{{"name":"'"$name"'","conclusion":"failure"}}' n=$((n + 1))
        done <<<"${{failed//, /$'\n'}}"
        printf '{{"total_count":%s,"jobs":[%s]}}\n' "$n" "${{jobs#,}}" ;;
    "api repos/"*/actions/runs/*)
        # The direct read of one run (#730); FAKE_UNLISTED (run ids,
        # space separated) hides runs from the listing but not from this
        # read, as a partial page does, and FAKE_API_STATE overrides
        # FAKE_RUN_STATE here only, as a lagging listing does.
        want=${{2##*/}}
        state=${{FAKE_API_STATE:-${{FAKE_RUN_STATE:-completed|success|}}}}
        IFS='|' read -r st co _ <<<"$state"
        while IFS='|' read -r id rsha title; do
            [ "$id" = "$want" ] || continue
            rsha=${{rsha:-$FAKE_HEAD}} title=${{title:-${{FAKE_TITLE-CI (jobs: all)}}}}
            printf '{{"id":%s,"head_sha":"%s","status":"%s",' "$id" "$rsha" "$st"
            if [ -n "$co" ]; then printf '"conclusion":"%s",' "$co"
            else printf '"conclusion":null,'; fi
            printf '"display_title":"%s","event":"%s",' \
                "$title" "${{FAKE_EVENT:-workflow_dispatch}}"
            printf '"path":".github/workflows/ci.yml"}}\n'
            exit 0
        done <"$runs"
        echo "gh: Not Found (HTTP 404)" >&2; exit 1 ;;
    "run list"*ci.yml*displayTitle*)
        IFS='|' read -r st co _ <<<"${{FAKE_RUN_STATE:-completed|success|}}"
        sep=""
        printf '['
        while IFS='|' read -r id rsha title; do
            [ -n "$id" ] || continue
            case " ${{FAKE_UNLISTED-}} " in *" $id "*) continue ;; esac
            rsha=${{rsha:-$FAKE_HEAD}} title=${{title:-${{FAKE_TITLE-CI (jobs: all)}}}}
            printf '%s{{"databaseId":%s,"headSha":"%s",' "$sep" "$id" "$rsha"
            printf '"status":"%s","conclusion":"%s",' "$st" "$co"
            printf '"displayTitle":"%s","event":"%s"}}' \
                "$title" "${{FAKE_EVENT:-workflow_dispatch}}"
            sep=,
        done <"$runs"
        echo ']' ;;
    "api repos/"*/rules/branches/main*) printf '%s\n' {RELEASE_CHECKS} ;;
    "pr checks"*)
        printf '%s\n' "${{FAKE_CHECKS-$(printf 'pass %s\n' {RELEASE_CHECKS} other)}}" ;;
    "run list"*release-please.yml*) echo "${{FAKE_BUILDS-completed/success}}" ;;
    "run list"*release.yml*)
        if [ -n "${{FAKE_RELEASE_RUN-}}" ] && [ -n "$("${{bare[@]}}" tag -l)" ]; then
            echo "$FAKE_RELEASE_RUN"
        fi ;;
    "run list"*ci.yml*)
        limit=$(printf '%s\n' "$@" | grep -A1 -x -- --limit | tail -n 1)
        head -n "$limit" "$runs" | cut -d'|' -f1 ;;
    "run view"*--log*)
        echo "publish Application image: \`{IMAGE}\`"
        if [ -n "${{FAKE_LOG_EXTRA-}}" ]; then echo "$FAKE_LOG_EXTRA"; fi ;;
    "attestation verify --help")
        if [ -n "${{FAKE_MOVE_MAIN-}}" ]; then
            moved=$("${{bare[@]}}" commit-tree -p main -m moved "main^{{tree}}")
            "${{bare[@]}}" update-ref refs/heads/main "$moved"
        fi
        if [ -n "${{FAKE_HELP_FAIL-}}" ]; then
            echo "unknown command \"attestation\" for \"gh\"" >&2; exit 1
        fi
        # FAKE_HELP_BOOL lists the boolean flag as gh 2.105+ does, with its
        # optional value. A gh that lacks the flag mentions it only in
        # prose; in the new format that mention carries the suffix too.
        for f in --signer-workflow --source-ref --deny-self-hosted-runners; do
            shown=$f
            if [ -n "${{FAKE_HELP_BOOL-}}" ] &&
                [ "$f" = --deny-self-hosted-runners ]; then
                shown="$f[=true|false]"
            fi
            if [ "$f" = "${{FAKE_GH_LACKS-}}" ]; then
                echo "Use $shown to pin the signer."
            else
                echo "      $shown   a flag"
            fi
        done ;;
    "attestation verify"*)
        if [ -n "${{FAKE_ATTEST_FAIL-}}" ]; then
            echo "Error: verification failed" >&2; exit 1
        fi
        echo "The following policy criteria will be enforced" ;;
    "run view"*status,conclusion,jobs*)
        if [ -n "${{FAKE_NEWER-}}" ] && ! grep -qx "$FAKE_NEWER" "$runs"; then
            prepend "$FAKE_NEWER"
        fi
        if [ -n "${{FAKE_GH_SLEEP-}}" ]; then sleep "$FAKE_GH_SLEEP" >/dev/null 2>&1; fi
        if [ -n "${{FAKE_GH_FAIL-}}" ]; then echo "no such run" >&2; exit 1; fi
        # Failed job names come joined by the unit separator, as
        # ci-watch.sh's query joins them; FAKE_RUN_STATE lists them with ", ".
        # FAKE_RELEASE_STATE, when set, is the release run's own state.
        state=${{FAKE_RUN_STATE:-completed|success|}}
        if [ "$3" = "${{FAKE_RELEASE_RUN-}}" ] &&
            [ -n "${{FAKE_RELEASE_STATE-}}" ]; then
            state=$FAKE_RELEASE_STATE
        fi
        echo "${{state//, /$'\x1f'}}" ;;
    "pr list"*) if [ -n "${{FAKE_PULL-}}" ]; then echo "$FAKE_PULL"; fi ;;
    "pr merge"*)
        if [ -n "${{FAKE_MERGE_FAIL-}}" ]; then
            echo "required status check \"validate\" is expected" >&2; exit 1
        fi
        if [ -n "${{FAKE_RACE-}}" ]; then
            blob=$("${{bare[@]}}" hash-object -w --stdin <<<raced)
            entry=$(printf '100644 blob %s\traced' "$blob")
            tree=$({{ "${{bare[@]}}" ls-tree main; echo "$entry"; }} |
                "${{bare[@]}}" mktree)
            moved=$("${{bare[@]}}" commit-tree -p main -m raced "$tree")
            "${{bare[@]}}" update-ref refs/heads/main "$moved"
        fi
        pull=${{FAKE_PULL#* }}
        tree=$("${{bare[@]}}" merge-tree --write-tree main "$pull")
        merge=$("${{bare[@]}}" commit-tree -p main -p "$pull" -m merge "$tree")
        "${{bare[@]}}" update-ref refs/heads/main "$merge"
        echo "$merge" >"$FAKE_DIR/merged"
        if [ -n "${{FAKE_TAG-}}" ]; then "${{bare[@]}}" tag "$FAKE_TAG" "$merge"; fi ;;
    "pr view"*mergeCommit*) cat "$FAKE_DIR/merged" ;;
    "pr view"*headRefOid,mergeStateStatus,title*)
        read -r -a states <<<"${{FAKE_MERGE_STATES-CLEAN}}"
        n=$(grep -c 'headRefOid,mergeStateStatus,title' "$FAKE_DIR/gh.calls")
        if [ "$n" -gt "${{#states[@]}}" ]; then n=${{#states[@]}}; fi
        echo "${{FAKE_PULL_NOW-${{FAKE_PULL#* }}}} ${{states[n - 1]}}" \
            "${{FAKE_PULL_TITLE-chore(release): release stewardship 1.2.3}}" ;;
    "pr view"*) echo "${{FAKE_MERGEABLE:-MERGEABLE}}" ;;
    *) echo "unexpected gh $*" >&2; exit 9 ;;
esac
"""


def fake_gh(tmp_path, ci_runs=""):
    """Install the scripted gh; return its bin directory."""
    bin_dir = tmp_path / "bin"
    executable_stub(bin_dir, "gh", FAKE_GH)
    (tmp_path / "ci_runs").write_text(ci_runs)
    return bin_dir


def run_watch(tmp_path, *args, **env):
    """Run ci-watch.sh with the scripted gh; return (result, gh calls)."""
    bin_dir = fake_gh(tmp_path)
    result = subprocess.run(
        ["bash", str(clocked(tmp_path, OPS / "ci-watch.sh")), *args],
        env=clean_env(tmp_path, bin_dir, FAKE_DIR=str(tmp_path), **env),
        capture_output=True,
        text=True,
        timeout=30,
    )
    return result, lines(tmp_path / "gh.calls")


def test_watch_refuses_bad_arguments_before_gh(tmp_path):
    """A non-numeric run or PR, or a bad limit, never reaches gh."""
    for n, (args, env, needle) in enumerate(
        (
            (("abc",), {}, "RUN_ID must be"),
            (("123", "x"), {}, "PR_NUMBER must be"),
            (("123",), {"STEWARDSHIP_WATCH_MINUTES": "-1"}, "WATCH_MINUTES"),
            (("123",), {"STEWARDSHIP_POLL_SECONDS": "soon"}, "POLL_SECONDS"),
            # Every limit and pause is bounded below and above (#2671 B1,
            # A7; PS-R-012): a pause of 0 would poll gh without a break.
            (("123",), {"STEWARDSHIP_WATCH_MINUTES": "0"}, "from 1 to 1440"),
            (("123",), {"STEWARDSHIP_WATCH_MINUTES": "1441"}, "WATCH_MINUTES"),
            (("123",), {"STEWARDSHIP_POLL_SECONDS": "0"}, "from 1 to 3600"),
            (("123",), {"STEWARDSHIP_POLL_SECONDS": "3601"}, "POLL_SECONDS"),
            (("123",), {"STEWARDSHIP_POLL_SECONDS": "060"}, "POLL_SECONDS"),
            (("123",), {"STEWARDSHIP_GH_SECONDS": "0"}, "GH_SECONDS"),
            (("123",), {"STEWARDSHIP_GH_SECONDS": "3601"}, "GH_SECONDS"),
        )
    ):
        result, calls = run_watch(tmp_path / str(n), *args, **env)
        assert result.returncode == 1, args
        assert needle in result.stderr and "refusing" in result.stderr
        assert calls == []
    for n, args in enumerate(((), ("1", "2", "3"))):
        result, calls = run_watch(tmp_path / f"u{n}", *args)
        assert result.returncode == 2 and "usage:" in result.stderr
        assert calls == []


@pytest.mark.parametrize(
    ("state", "ignore", "code", "needle"),
    [
        # Another product's own failed job is ignored, here and at the end.
        (
            "completed|failure|sync-tests",
            "sync-tests",
            0,
            "only ignored jobs failed: sync-tests",
        ),
        # Unless nothing is ignored, or the job is not that product's.
        ("completed|failure|sync-tests", "", 1, "FAILED EARLY"),
        ("completed|failure|sync-tests", "stewardship-compose", 1, "FAILED EARLY"),
        # Ids match whole: a new job named like a product's is counted.
        ("completed|failure|sync-lint", "sync-tests", 1, "FAILED EARLY"),
        ("completed|failure|sync-tests-extra", "sync-tests", 1, "FAILED EARLY"),
        # A counted job beside an ignored one still fails early.
        (
            "in_progress||sync-tests, stewardship-browser-engine (firefox:1/4)",
            "sync-tests",
            1,
            "failed jobs: stewardship-browser-engine (firefox:1/4)",
        ),
        # An ignored id covers its matrix entries.
        (
            "completed|failure|stewardship-browser-engine (firefox:1/4)",
            "stewardship-browser-engine stewardship-browser",
            0,
            "only ignored jobs failed",
        ),
        # Only a plain failure is forgiven: a cancelled run never is.
        ("completed|cancelled|sync-tests", "sync-tests", 1, "FAILED: run 123"),
        ("completed|failure|", "sync-tests", 1, "FAILED: run 123"),
    ],
)
def test_watch_ignores_only_the_named_jobs(tmp_path, state, ignore, code, needle):
    """release.sh names another product's jobs, whose failures do not count (#2208)."""
    result, _ = run_watch(
        tmp_path, "123", FAKE_RUN_STATE=state, STEWARDSHIP_WATCH_IGNORE_JOBS=ignore
    )
    assert result.returncode == code, result.stdout + result.stderr
    assert needle in result.stdout


def test_watch_query_names_every_job_that_did_not_pass():
    """ci-watch.sh's own jq filter, which the fake gh does not run (#2208).

    A cancelled or timed-out job, or one completed with no conclusion,
    counts as failed, so an ignored job's failure can never hide it;
    skipped, neutral and unfinished jobs do not.
    """
    jq = shutil.which("jq")
    if jq is None:
        pytest.skip("jq is not installed")
    script = (OPS / "ci-watch.sh").read_text()
    query = script.split("--json status,conclusion,jobs \\\n        -q '")[1]
    query = query.split("' || query=$?")[0]
    document = {
        "status": "completed",
        "conclusion": "failure",
        "jobs": [
            {"name": name, "status": status, "conclusion": conclusion}
            for name, status, conclusion in (
                ("validate", "completed", "success"),
                ("sync-tests", "completed", "failure"),
                ("stewardship-browser", "completed", "cancelled"),
                ("stewardship-compose", "completed", "timed_out"),
                ("stewardship-operational", "completed", "skipped"),
                ("main-tree-evidence", "completed", "neutral"),
                ("stewardship-postgresql", "in_progress", None),
                ("stewardship-pending", "queued", ""),
                ("stewardship-blank", "completed", None),
                ("stewardship-empty", "completed", ""),
            )
        ],
    }
    result = subprocess.run(
        [jq, "-r", query],
        input=json.dumps(document),
        capture_output=True,
        text=True,
        check=True,
    )
    assert result.stdout.split("|") == [
        "completed",
        "failure",
        "sync-tests\x1fstewardship-browser\x1fstewardship-compose"
        "\x1fstewardship-blank\x1fstewardship-empty\n",
    ]


def test_watch_keeps_a_matrix_job_name_whole(tmp_path):
    """A matrix job with two values (a ", " in its name) is one ignored job."""
    bin_dir = fake_gh(tmp_path)
    stub = bin_dir / "gh"
    stub.write_text(
        stub.read_text().replace(
            "echo \"${state//, /$'\\x1f'}\" ;;",
            "printf 'completed|failure|sync-tests (a, b)\\x1fsync-tests (c)\\n' ;;",
        )
    )
    result = subprocess.run(
        ["bash", str(clocked(tmp_path, OPS / "ci-watch.sh")), "123"],
        env=clean_env(
            tmp_path,
            bin_dir,
            FAKE_DIR=str(tmp_path),
            STEWARDSHIP_WATCH_IGNORE_JOBS="sync-tests",
        ),
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert (
        "only ignored jobs failed: sync-tests (a, b), sync-tests (c)" in result.stdout
    )


def test_watch_refuses_a_run_it_cannot_read(tmp_path):
    """A first query that fails (a wrong run id) is a refusal, not a long wait."""
    result, calls = run_watch(tmp_path, "123", FAKE_GH_FAIL="1")
    assert result.returncode == 1
    assert "Cannot read Actions run 123" in result.stderr
    assert len(calls) == 1


def test_watch_outcomes(tmp_path):
    """Success, a failed job, a failed run and a conflict each end the watch."""
    result, calls = run_watch(tmp_path / "ok", "123", "45")
    assert result.returncode == 0 and "DONE: run 123" in result.stdout
    assert calls[0].startswith("gh run view 123 --repo epiphany40223/parishkit")
    result, _ = run_watch(
        tmp_path / "job", "123", FAKE_RUN_STATE="in_progress||Database shard 3"
    )
    assert result.returncode == 1
    assert "FAILED EARLY" in result.stdout and "Database shard 3" in result.stdout
    result, _ = run_watch(
        tmp_path / "run", "123", FAKE_RUN_STATE="completed|cancelled|"
    )
    assert result.returncode == 1 and "cancelled" in result.stdout
    result, _ = run_watch(
        tmp_path / "pr",
        "123",
        "45",
        FAKE_RUN_STATE="in_progress||",
        FAKE_MERGEABLE="CONFLICTING",
    )
    assert result.returncode == 1 and "MERGE CONFLICT" in result.stdout
    result, calls = run_watch(
        tmp_path / "repo", "123", STEWARDSHIP_GH_REPO="example/other"
    )
    assert "--repo example/other" in calls[0]


def test_watch_timeout_is_recorded(tmp_path):
    """At the limit it says what, the limit and the elapsed time, and keeps it."""
    result, calls = run_watch(
        tmp_path,
        "123",
        FAKE_RUN_STATE="in_progress||",
        STEWARDSHIP_WATCH_MINUTES="1",
        STEWARDSHIP_POLL_SECONDS="30",
    )
    assert result.returncode == 3
    assert len(calls) == 3
    record = (tmp_path / "ops.log").read_text()
    for text in (result.stderr, record):
        assert "timed out waiting for Actions run 123" in text
        assert "limit 1 minutes, elapsed 6" in text


# ---------------------------------------------------------------------------
# The release helper, in a temporary repository whose remote is configured
# as the GitHub URL and rewritten (url.insteadOf) to a local bare repository.

GIT_ENV = {
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_AUTHOR_NAME": "Test",
    "GIT_AUTHOR_EMAIL": "test@example.invalid",
    "GIT_COMMITTER_NAME": "Test",
    "GIT_COMMITTER_EMAIL": "test@example.invalid",
}
GITHUB_URL = "https://github.com/epiphany40223/parishkit.git"


def git(*args, cwd):
    """Run git with a neutral configuration; return its stdout."""
    return subprocess.run(
        ["git", *args],
        cwd=cwd,
        env={**os.environ, **GIT_ENV},
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


VERSION_FILE = "src/parishkit/stewardship/version.py"


def commit_all(work, message):
    """Commit everything in the checkout; return the commit."""
    git("add", "-A", cwd=work)
    git("commit", "-q", "-m", message, cwd=work)
    return git("rev-parse", "HEAD", cwd=work)


def land(work, path, text="changed\n"):
    """Commit a change of path on main and push it; return the commit."""
    (work / path).parent.mkdir(parents=True, exist_ok=True)
    (work / path).write_text(text)
    sha = commit_all(work, f"change {path}")
    git("push", "-q", "origin", "main", cwd=work)
    return sha


def release_repo(tmp_path, version="1.2.3"):
    """A checkout holding the release scripts, pushed to a bare remote with
    the branch of a release pull request for version.

    Returns the checkout, the remote, main's head and the pull request's.
    """
    if shutil.which("git") is None:
        pytest.skip("git is not installed")
    work, remote = tmp_path / "work", tmp_path / "remote.git"
    git("init", "-q", "--bare", "-b", "main", str(remote), cwd=tmp_path)
    git("init", "-q", "-b", "main", str(work), cwd=tmp_path)
    ops = work / "tools" / "stewardship-ops"
    ops.mkdir(parents=True)
    for name in (
        "release.sh",
        "ci-watch.sh",
        "lib.sh",
        "ssh-kex.sh",
        "release_evidence.py",
    ):
        shutil.copy(OPS / name, ops / name)
    on_test_clock(ops / "lib.sh")
    # release_evidence.py loads the shared release tag rule and #2207's
    # classifier from tools/.
    shutil.copy(OPS.parent / "release_tags.py", ops.parent / "release_tags.py")
    (ops.parent / "ci").mkdir()
    shutil.copy(OPS.parent / "ci" / "affected.py", ops.parent / "ci" / "affected.py")
    # The floor check (#3517) runs the release's own record tool and files,
    # with a floor these releases are above.
    release_floor(work, "1.2.1")
    (work / VERSION_FILE).parent.mkdir(parents=True, exist_ok=True)
    (work / VERSION_FILE).write_text('"""Version."""\n\nVERSION = "1.2.2"  # x\n')
    main = commit_all(work, "main")
    git("remote", "add", "origin", GITHUB_URL, cwd=work)
    git("config", f"url.{remote}.insteadOf", GITHUB_URL, cwd=work)
    git("push", "-q", "origin", "main", cwd=work)
    return work, remote, main, build_release(work, version)


def release_floor(work, floor, prerequisites="[major]\n"):
    """Give the checkout work the release record tool, the files it reads
    and docs/, with UPGRADE_FLOOR set to floor and prerequisites as the
    prerequisites file (#3517); uncommitted."""
    (work / "tools" / "ci").mkdir(parents=True, exist_ok=True)
    shutil.copy(
        OPS.parent / "ci" / "release_record.py",
        work / "tools" / "ci" / "release_record.py",
    )
    (work / "tools" / "stewardship-release-prerequisites.toml").write_text(
        prerequisites
    )
    tags = work / "tools" / "release_tags.py"
    text = OPS.parent.joinpath("release_tags.py").read_text()
    text, count = re.subn(
        r'^UPGRADE_FLOOR = "[^"]*"$', f'UPGRADE_FLOOR = "{floor}"', text, flags=re.M
    )
    assert count == 1
    tags.write_text(text)
    fingerprint = work / "src" / "parishkit" / "schema_fingerprint.py"
    fingerprint.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy(ROOT / "src" / "parishkit" / "schema_fingerprint.py", fingerprint)
    guide = work / "docs" / "guides" / "upgrade.md"
    guide.parent.mkdir(parents=True, exist_ok=True)
    guide.write_text("# Upgrade\n")


def build_release(work, version="1.2.3"):
    """Build the release pull request's branch on main's head, as Release
    Please does, always as one commit (#3241); return that commit."""
    git("checkout", "-q", "-B", "release", "main", cwd=work)
    (work / VERSION_FILE).write_text(f'"""Version."""\n\nVERSION = "{version}"  # x\n')
    (work / ".release-please-manifest.json").write_text(f'{{".": "{version}"}}\n')
    (work / "docs" / "changelog").mkdir(parents=True, exist_ok=True)
    (work / "docs" / "changelog" / "stewardship.md").write_text(f"## {version}\n")
    pull = commit_all(work, f"chore(release): release stewardship {version}")
    git("checkout", "-q", "main", cwd=work)
    git("push", "-q", "--force", "origin", "release", cwd=work)
    return pull


def run_release(tmp_path, work, *args, ci_runs="", stdin="", **env):
    """Run the copied release.sh; return (result, gh calls)."""
    import sys

    bin_dir = fake_gh(tmp_path, ci_runs)
    result = subprocess.run(
        ["bash", str(work / "tools" / "stewardship-ops" / "release.sh"), *args],
        env=clean_env(
            tmp_path,
            bin_dir,
            **{
                "FAKE_DIR": str(tmp_path),
                "FAKE_REMOTE": str(work.parent / "remote.git"),
                "FAKE_TAG": "stewardship-v1.2.3",
                "STEWARDSHIP_PYTHON": sys.executable,
                **GIT_ENV,
                **env,
            },
        ),
        input=stdin,
        capture_output=True,
        text=True,
        timeout=60,
    )
    return result, lines(tmp_path / "gh.calls")


# A commit no repository holds: its run can never be evidence.
UNKNOWN = "0" * 40


def merged_release(remote, main, pull, tag="stewardship-v1.2.3"):
    """Whether main's head is the merge of pull into main, tagged with tag."""
    parents = git("rev-list", "--parents", "-n", "1", "main", cwd=remote).split()
    tags = git("tag", "--points-at", "main", cwd=remote)
    return parents[1:] == [main, pull] and tags == tag


def nothing_released(remote, main):
    """Whether the remote's main has not moved and holds no tag."""
    return git("rev-parse", "main", cwd=remote) == main and not git(
        "tag", "-l", cwd=remote
    )


def test_release_refuses_bad_arguments_before_anything(tmp_path):
    """A bad VERSION or run id, or an unknown option, reaches neither git nor gh."""
    work, remote, main, _ = release_repo(tmp_path)
    for n, (args, code, needle) in enumerate(
        (
            (("1.2",), 1, "VERSION must be"),
            (("v1.2.3",), 1, "VERSION must be"),
            (("01.2.3",), 1, "VERSION must be"),
            (("--test-first", "1.2.3", "run"), 1, "CI_RUN_ID must be"),
            ((), 2, "usage:"),
            (("--force", "1.2.3"), 2, "usage:"),
            (("--test-first", "1.2.3", "1", "2"), 2, "usage:"),
            # Merging first waits for no run, so it takes none.
            (("1.2.3", "77"), 2, "usage:"),
            # A failed major version would be the costly one.
            (("--yes", "2.0.0"), 1, "use --test-first"),
            # A release is main's head plus the pull request, so no commit
            # can be chosen any more (#3241).
            (("--commit", main, "1.2.3"), 2, "usage:"),
        )
    ):
        result, calls = run_release(tmp_path / str(n), work, *args)
        assert result.returncode == code, args
        assert needle in result.stderr, args
        assert calls == []
    for name, value in (
        ("STEWARDSHIP_FIND_MINUTES", "0"),
        ("STEWARDSHIP_FIND_MINUTES", "1441"),
        ("STEWARDSHIP_WATCH_MINUTES", "0"),
        ("STEWARDSHIP_RELEASE_MINUTES", "1441"),
        ("STEWARDSHIP_POLL_SECONDS", "0"),
        ("STEWARDSHIP_POLL_SECONDS", "3601"),
        ("STEWARDSHIP_CONFIRM_MINUTES", "0"),
        ("STEWARDSHIP_CONFIRM_MINUTES", "1441"),
        # Checked at startup: the first gh call is captured with its stderr,
        # so a refusal there would vanish with the capture's file.
        ("STEWARDSHIP_GH_SECONDS", "0"),
        ("STEWARDSHIP_GH_SECONDS", "3601"),
    ):
        place = tmp_path / f"{name}-{value}"
        result, calls = run_release(place, work, "1.2.3", **{name: value})
        assert result.returncode == 1 and name in result.stderr, (name, value)
        assert "must be a whole number from" in result.stderr, (name, value)
        assert calls == []
    assert nothing_released(remote, main)


def test_release_refuses_a_remote_that_is_not_the_repository(tmp_path):
    """The remote's configured URL must name STEWARDSHIP_GH_REPO on GitHub."""
    work, remote, _, _ = release_repo(tmp_path)
    result, calls = run_release(
        tmp_path / "repo", work, "--yes", "1.2.3", STEWARDSHIP_GH_REPO="other/fork"
    )
    assert result.returncode == 1 and "not GitHub's other/fork" in result.stderr
    assert calls == []
    git("remote", "set-url", "origin", str(remote), cwd=work)
    result, calls = run_release(tmp_path / "path", work, "--yes", "1.2.3")
    assert result.returncode == 1 and "Git remote origin is" in result.stderr
    assert calls == []


def test_release_finds_the_products_own_open_pull_request(tmp_path):
    """The branch is Release Please's for Stewardship, on this repository (a
    fork can use the same name); without one there is nothing to release."""
    work, remote, main, _ = release_repo(tmp_path)
    result, calls = run_release(tmp_path / "none", work, "--yes", "1.2.3")
    assert result.returncode == 1
    assert "No open Release Please pull request" in result.stderr
    (listing,) = calls
    assert listing.startswith(
        "gh pr list --repo epiphany40223/parishkit --state open --base main "
        "--head release-please--branches--main--components--stewardship "
    )
    assert "select(.isCrossRepository | not)" in listing
    assert nothing_released(remote, main)


def test_release_refuses_a_version_the_pull_request_does_not_carry(tmp_path):
    """VERSION must be the one the merge would release."""
    work, remote, main, pull = release_repo(tmp_path, version="1.3.0")
    result, calls = run_release(
        tmp_path, work, "--yes", "1.2.3", FAKE_PULL=f"41 {pull}"
    )
    assert result.returncode == 1
    assert "#41 would release version '1.3.0', not 1.2.3" in result.stderr
    assert len(calls) == 1
    assert nothing_released(remote, main)


def test_release_refuses_a_pull_request_built_before_mains_head(tmp_path):
    """One built on an older main would release main's newest change without
    a changelog entry, perhaps under too low a version, and no later release
    would list it either."""
    work, remote, main, pull = release_repo(tmp_path)
    moved = land(work, "src/parishkit/stewardship/views.py")
    result, calls = run_release(
        tmp_path / "old", work, "--yes", "1.2.3", FAKE_PULL=f"41 {pull}"
    )
    assert result.returncode == 1
    assert f"was built on {main}, not on main's head {moved}" in result.stderr
    assert REBUILD in result.stderr
    assert len(calls) == 1
    assert nothing_released(remote, moved)


REBUILD = (
    "gh workflow run release-please.yml --repo epiphany40223/parishkit --ref main "
    "-f product=stewardship"
)
PASSING = "pass validate\npass stewardship-compose\npass sync\npass DCO"


@pytest.mark.parametrize(
    ("env", "needle"),
    [
        # Its checks, whatever GitHub would let this login do.
        ({"FAKE_CHECKS": PASSING.replace("pass sync", "fail sync")}, "sync has not"),
        ({"FAKE_CHECKS": PASSING.replace("pass DCO", "pending DCO")}, "(pending)"),
        ({"FAKE_CHECKS": PASSING.replace("pass DCO", "skipping DCO")}, "(skipping)"),
        ({"FAKE_CHECKS": PASSING + "\nfail DCO"}, "DCO has not passed"),
        ({"FAKE_CHECKS": PASSING.replace("\npass DCO", "")}, "(not reported)"),
        # GitHub's own verdict, for what is not a check.
        ({"FAKE_MERGE_STATES": "BLOCKED"}, "(BLOCKED) although its required checks"),
        ({"FAKE_MERGE_STATES": "BEHIND"}, "cannot be merged (BEHIND)"),
        ({"FAKE_MERGE_STATES": "UNKNOWN"}, "cannot be merged (UNKNOWN)"),
        ({"FAKE_MERGE_STATES": "UNKNOWN BLOCKED"}, "cannot be merged (BLOCKED)"),
        # The title names the tag, and a pull request can be retitled.
        ({"FAKE_PULL_TITLE": "chore(release): release stewardship 1.3.0"}, "is titled"),
        ({"FAKE_PULL_NOW": "a" * 40}, "head is aaaa"),
        # A build that failed or still runs may have left it as it was.
        ({"FAKE_BUILDS": ""}, "is missing, not completed/success"),
        ({"FAKE_BUILDS": "in_progress/"}, "is in_progress/, not"),
        ({"FAKE_BUILDS": "completed/failure\ncompleted/success"}, "completed/failure"),
    ],
)
def test_release_refuses_a_pull_request_that_is_not_ready(tmp_path, env, needle):
    """release.sh decides for itself, before it asks about any CI run, and
    starts and merges nothing (#3241)."""
    work, remote, main, pull = release_repo(tmp_path)
    result, calls = run_release(
        tmp_path / "run", work, "--yes", "1.2.3", FAKE_PULL=f"41 {pull}", **env
    )
    assert result.returncode == 1
    assert "Before anything else, " in result.stderr and needle in result.stderr
    assert not any("pr merge" in c or "ci.yml" in c for c in calls)
    assert nothing_released(remote, main)


@pytest.mark.parametrize(
    ("states", "merges"),
    [("UNKNOWN UNKNOWN CLEAN", True), ("UNSTABLE", True), ("CLEAN BLOCKED", False)],
)
def test_release_asks_again_just_before_it_merges(tmp_path, states, merges):
    """An UNKNOWN state is read again until GitHub has worked it out, and what
    was ready in step 1 must still be when it merges."""
    work, remote, main, pull = release_repo(tmp_path)
    result, calls = run_release(
        tmp_path / "run",
        work,
        "--yes",
        "1.2.3",
        FAKE_PULL=f"41 {pull}",
        FAKE_HEAD=main,
        FAKE_RELEASE_RUN="99",
        FAKE_MERGE_STATES=states,
    )
    merged = [c for c in calls if "pr merge" in c]
    if merges:
        assert result.returncode == 0, result.stderr
        assert merged_release(remote, main, pull)
        # The state, the checks and the build are each read twice.
        assert len([c for c in calls if c.startswith("gh pr checks 41 ")]) == 2
    else:
        assert result.returncode == 1 and merged == []
        assert "Just before merging, GitHub says #41 cannot be" in result.stderr
        assert nothing_released(remote, main)


def test_release_names_what_release_please_makes():
    """The pull request's title and branch, and the name of a build's run, as
    Release Please's configuration and workflow make them (#3241)."""
    script = (OPS / "release.sh").read_text()
    root = OPS.parents[1]
    config = json.loads((root / ".github/release-please/stewardship.json").read_text())
    (package,) = config["packages"].values()
    title = config["pull-request-title-pattern"].replace(
        "${component}", f" {package['component']}"
    )
    assert f'\ntitle="{title.replace("${version}", "$version")}"\n' in script
    branch = f"release-please--branches--main--components--{package['component']}"
    assert f'\nbranch="{branch}"\n' in script
    workflow = (root / ".github/workflows/release-please.yml").read_text()
    assert 'run-name: "Release Please (${{ ' in workflow
    assert "format('build: {0}', inputs.product || " in workflow
    assert '.displayTitle == "Release Please (build: stewardship)")' in script


def release_query(after):
    """One of release.sh's own jq filters, which the fake gh does not run."""
    script = (OPS / "release.sh").read_text()
    return script.split(after, 1)[1].split("-q '", 1)[1].split("'\n", 1)[0]


def test_release_queries_read_what_github_answers():
    """The filters for the pull request, the required checks, its checks and
    the newest Release Please build, on GitHub's shapes."""
    jq = shutil.which("jq")
    if jq is None:
        pytest.skip("jq is not installed")

    def run_names(*names):
        return [
            {"displayTitle": f"Release Please ({name})", "status": "completed"}
            | {"conclusion": str(n)}
            for n, name in enumerate(names)
        ]

    rules = [
        {"type": "deletion"},
        {
            "type": "required_status_checks",
            "parameters": {
                "required_status_checks": [{"context": "validate"}, {"context": "DCO"}]
            },
        },
    ]
    pull = {"headRefOid": "abc", "mergeStateStatus": "CLEAN", "title": "a: b"}
    for after, document, expected in (
        ('read_gh state "', pull, "abc CLEAN a: b\n"),
        ('read_gh required "', rules, "validate\nDCO\n"),
        (
            'read_gh checks "',
            [{"bucket": "pass", "name": "sync-browser-engine (webkit, 1/3)"}],
            "pass sync-browser-engine (webkit, 1/3)\n",
        ),
        # Never a push's run, which only tags, nor Sync's build.
        (
            'read_gh builds "',
            run_names("tag", "build: sync", "build: stewardship"),
            "completed/2\n",
        ),
    ):
        result = subprocess.run(
            [jq, "-r", release_query(after)],
            input=json.dumps(document),
            capture_output=True,
            text=True,
            check=True,
        )
        assert result.stdout == expected, after


@pytest.mark.parametrize(
    ("listed", "state", "outcome"),
    [
        (False, None, "release.yml will start one on stewardship-v1.2.3"),
        (True, "completed|success|", "release.yml will not run another"),
        (True, "in_progress||", "release.yml will wait for it"),
        (True, "completed|failure|validate", None),
        (True, "completed|cancelled|", None),
    ],
)
def test_release_merges_first_unless_a_covering_run_failed(
    tmp_path, listed, state, outcome
):
    """The default: no run has to have passed, so main need not hold still
    (#2659); release.yml tests the tag. A run that covers the release and did
    not pass would fail it after the version was spent, so refuse."""
    work, remote, main, pull = release_repo(tmp_path)
    env = {"FAKE_RUN_STATE": state, "FAKE_RELEASE_STATE": "completed|success|"}
    result, calls = run_release(
        tmp_path / "run",
        work,
        "--yes",
        "1.2.3",
        ci_runs=f"77|{main}\n" if listed else "",
        FAKE_PULL=f"41 {pull}",
        FAKE_RELEASE_RUN="99",
        **(env if state else {}),
    )
    # It never starts a run, nor watches any but the release's.
    assert not any("workflow run" in c or "run view 77" in c for c in calls)
    if outcome:
        assert result.returncode == 0, result.stderr
        assert result.stderr.count(outcome) == 2
        assert merged_release(remote, main, pull)
    else:
        assert result.returncode == 1
        assert "full CI run 77 covers #41 and did not pass" in result.stderr
        assert nothing_released(remote, main)


def test_release_refuses_an_unreadable_newer_run_before_merging(tmp_path):
    """release.yml would refuse it too, with the version spent."""
    work, remote, main, pull = release_repo(tmp_path)
    result, _ = run_release(
        tmp_path / "run",
        work,
        "--yes",
        "1.2.3",
        ci_runs=f"77|{UNKNOWN}\n",
        FAKE_PULL=f"41 {pull}",
    )
    assert result.returncode == 1
    assert f"its commit {UNKNOWN} cannot be fetched" in result.stderr
    assert nothing_released(remote, main)


@pytest.mark.parametrize("existing", ["stewardship-v1.2.3", "v1.2.3"])
def test_release_refuses_an_existing_tag(tmp_path, existing):
    """A version already tagged, on the remote or in the checkout, under
    either prefix (#2203), was released or is being released."""
    work, _, _, pull = release_repo(tmp_path)
    git("tag", existing, cwd=work)
    git("push", "-q", "origin", existing, cwd=work)
    common = {"FAKE_PULL": f"41 {pull}"}
    result, _ = run_release(tmp_path / "local", work, "--yes", "1.2.3", **common)
    assert result.returncode == 1
    assert f"Tag {existing} already exists in this checkout" in result.stderr
    git("tag", "-d", existing, cwd=work)
    result, _ = run_release(tmp_path / "remote", work, "--yes", "1.2.3", **common)
    assert result.returncode == 1 and "already exists on origin" in result.stderr


def test_release_refuses_a_tree_that_needs_an_earlier_release(tmp_path):
    """The digest retirement cannot ship before a release with the conversion."""
    work, _, _, _ = release_repo(tmp_path)
    migrations = "src/parishkit/stewardship/schema/migrations"
    git("tag", "-a", "v1.2.1", "-m", "release", cwd=work)
    converted = land(work, f"{migrations}/0161_report_conversion.sql")
    land(work, f"{migrations}/0171_retire_digests.sql")
    git("push", "-q", "--tags", "origin", cwd=work)
    common = {"FAKE_PULL": f"41 {build_release(work)}", "FAKE_MERGE_FAIL": "1"}
    result, calls = run_release(tmp_path / "both", work, "--yes", "1.2.3", **common)
    assert result.returncode == 1
    assert "previous release (v1.2.1) does not" in result.stderr
    assert "#41 cannot be released yet" in result.stderr
    assert not any("pr merge" in c for c in calls)
    # Once a release carries the conversion, the check passes (the merge
    # then fails here). Release Please's tag is a lightweight one.
    git("tag", "stewardship-v1.2.2", converted, cwd=work)
    git("push", "-q", "origin", "stewardship-v1.2.2", cwd=work)
    result, _ = run_release(tmp_path / "after", work, "--yes", "1.2.3", **common)
    assert "cannot be released yet" not in result.stderr
    assert "GitHub did not merge #41" in result.stderr


def test_release_refuses_a_tree_whose_record_breaks_the_floor_rules(tmp_path):
    """release.yml's check-tag would refuse it once the tag exists, which
    spends the number (#3517), so release.sh asks the pull request's own
    record tool and files first: here a floor newer than the release
    before it, then one that passes."""
    work, remote, main, _ = release_repo(tmp_path)
    git("tag", "stewardship-v1.2.0", cwd=work)
    git("push", "-q", "--tags", "origin", cwd=work)
    common = {"FAKE_PULL": f"41 {build_release(work)}", "FAKE_MERGE_FAIL": "1"}
    result, calls = run_release(tmp_path / "newer", work, "--yes", "1.2.3", **common)
    assert result.returncode == 1
    assert "::error::the floor, 1.2.1" in result.stderr
    assert "is newer than 1.2.0" in result.stderr
    assert "#41's release record would break the floor" in result.stderr
    assert not any("pr merge" in c for c in calls)
    assert git("rev-parse", "main", cwd=remote) == main
    # The floor at that release, in the pull request's tree: it passes (the
    # merge then fails here).
    release_floor(work, "1.2.0")
    commit_all(work, "lower the floor")
    git("push", "-q", "origin", "main", cwd=work)
    common["FAKE_PULL"] = f"41 {build_release(work)}"
    result, _ = run_release(tmp_path / "at", work, "--yes", "1.2.3", **common)
    assert "would break the floor" not in result.stderr
    assert "#41 installs over stewardship-v1.2.0 or later" in result.stderr
    assert "GitHub did not merge #41" in result.stderr


def test_release_refuses_a_run_release_yml_would_not_check(tmp_path):
    """The named run must be the newest full CI run that covers the release."""
    work, remote, main, pull = release_repo(tmp_path)
    result, calls = run_release(
        tmp_path,
        work,
        "--yes",
        "--test-first",
        "1.2.3",
        "77",
        ci_runs="78\n77\n",
        FAKE_HEAD=main,
        FAKE_PULL=f"41 {pull}",
    )
    assert result.returncode == 1
    assert "is not the full CI run that release.yml will check" in result.stderr
    # The listing names 78; a persistent disagreement decides none (#730).
    assert "(that is 'none')" in result.stderr
    # gh's attestation support is checked first, then the named run is read
    # directly (#730), then the listing decides, re-read a bounded number of
    # times while another run decides.
    help_call = calls.index("gh attestation verify --help")
    assert calls[help_call + 1] == (
        "gh api repos/epiphany40223/parishkit/actions/runs/77"
    )
    listings = [c for c in calls if "--workflow ci.yml --event workflow_dispatch" in c]
    assert len(listings) == 4
    assert "run 78 decides instead of run 77" in result.stderr
    assert "gave up re-reading the run listing" in result.stderr
    assert nothing_released(remote, main)


def test_release_refuses_a_failed_mismatched_or_superseded_run(tmp_path):
    """A failed watch, a run on another event, or a newer run never merges."""
    work, remote, main, pull = release_repo(tmp_path)
    args = ("--yes", "--test-first", "1.2.3", "77")
    common = {"ci_runs": "77\n", "FAKE_HEAD": main, "FAKE_PULL": f"41 {pull}"}
    result, _ = run_release(
        tmp_path / "fail", work, *args, FAKE_RUN_STATE="completed|failure|", **common
    )
    assert result.returncode == 1 and "did not pass; not merging" in result.stderr
    result, _ = run_release(
        tmp_path / "event", work, *args, FAKE_EVENT="push", **common
    )
    assert result.returncode == 1
    assert "not the full CI run that release.yml will check" in result.stderr
    result, _ = run_release(tmp_path / "newer", work, *args, FAKE_NEWER="80", **common)
    assert result.returncode == 1
    assert "After the watch, the full CI run release.yml will check" in result.stderr
    assert "is 'none', not 77" in result.stderr
    assert "run 80 decides instead of run 77" in result.stderr
    # Only an all-jobs dispatch is evidence (#626): a jobs=affected run, or
    # one named anything else, is refused before it is watched.
    for n, title in enumerate(("CI (jobs: affected)", "CI", "")):
        result, calls = run_release(
            tmp_path / f"title{n}", work, *args, FAKE_TITLE=title, **common
        )
        assert result.returncode == 1, title
        assert "not the full CI run that release.yml will check" in result.stderr
        assert not any("status,conclusion,jobs" in c for c in calls)
    result, _ = run_release(
        tmp_path / "slow",
        work,
        *args,
        FAKE_RUN_STATE="in_progress||",
        STEWARDSHIP_WATCH_MINUTES="1",
        STEWARDSHIP_POLL_SECONDS="60",
        **common,
    )
    assert result.returncode == 3 and "timed out waiting for Actions run 77" in (
        result.stderr
    )
    assert nothing_released(remote, main)


def confirmation_block():
    """release.sh's step 3 prompt, the block that waits for the tag name."""
    script = (OPS / "release.sh").read_text()
    (block,) = re.findall(
        r'^if \[ "\$yes" != 1 \]; then\n.*?^fi\n', script, re.M | re.S
    )
    assert 'read -r -t "$confirm_seconds" answer' in block
    assert "confirm_seconds=$((confirm_minutes * 60))\n" in script
    return block


def run_confirmation(tmp_path, shell, setup, stdin, **env):
    """Run the confirmation block in ``shell`` after lib.sh and ``setup``."""
    body = (
        f'. "{OPS / "lib.sh"}"\n'
        "yes=0 tag=stewardship-v1.2.3 pull=41 confirm_minutes=7\n"
        + setup
        + confirmation_block()
    )
    return subprocess.run(
        [shell, "-c", body, "release.sh"],
        env=clean_env(tmp_path, tmp_path, FAKE_DIR=str(tmp_path), **env),
        stdin=stdin,
        capture_output=True,
        text=True,
        timeout=30,
    )


@pytest.mark.parametrize(
    "status,advance,needle",
    [(142, 0, "timed out"), (1, 420, "timed out"), (1, 0, "not confirmed")],
    ids=["past-limit-bash4", "past-limit-bash32", "end-of-input"],
)
def test_release_waits_for_the_confirmation_within_its_limit(
    tmp_path, status, advance, needle
):
    """The tag name is waited for STEWARDSHIP_CONFIRM_MINUTES (#2671 B3,
    PS-R-012). Here `read` is a stub that answers as a read past its -t
    limit would (above 128 in bash 4 and newer; 1, as at end of input, in
    bash 3.2, once the limit's time has passed) or as end of input would:
    a timeout is recorded with what, the limit and the elapsed time, and
    exits 3; end of input is a refusal. Nothing is merged either way."""
    setup = (
        "confirm_seconds=420\n"
        'read() { printf "%s\\n" "$*" >"$FAKE_DIR/read.args"\n'
        "    SECONDS=$((SECONDS + FAKE_ADVANCE))\n"
        '    return "$FAKE_STATUS"; }\n'
    )
    result = run_confirmation(
        tmp_path,
        "bash",
        setup,
        subprocess.DEVNULL,
        FAKE_STATUS=str(status),
        FAKE_ADVANCE=str(advance),
    )
    assert (tmp_path / "read.args").read_text() == "-r -t 420 answer\n"
    assert needle in result.stderr
    if needle == "not confirmed":
        assert result.returncode == 1
        return
    assert result.returncode == 3
    record = (tmp_path / "ops.log").read_text()
    assert "timed out waiting for the tag stewardship-v1.2.3 to be confirmed" in record
    assert re.search(rf"limit 7 minutes, elapsed ({advance}|{advance + 1}) s", record)


# The shells the real read below runs under: bash on the PATH, and a
# Mac's /bin/bash 3.2 where there is one (its read returns 1 past -t's
# limit, not a status above 128).
CONFIRM_SHELLS = ["/bin/bash", "bash"] if Path("/bin/bash").exists() else ["bash"]


@pytest.mark.parametrize("shell", CONFIRM_SHELLS)
def test_a_real_read_past_its_limit_is_a_timeout(tmp_path, shell):
    """bash's own read -t, on a pipe that is held open and never written,
    is recorded as a timeout and exits 3 under every bash, with a one
    second limit standing in for the minutes."""
    reader, writer = os.pipe()
    try:
        result = run_confirmation(tmp_path, shell, "confirm_seconds=1\n", reader)
    finally:
        os.close(reader)
        os.close(writer)
    assert result.returncode == 3, result.stderr
    assert "not confirmed" not in result.stderr
    record = (tmp_path / "ops.log").read_text()
    assert "timed out waiting for the tag stewardship-v1.2.3 to be confirmed" in record
    assert re.search(r"limit 7 minutes, elapsed [12] s", record)


@pytest.mark.parametrize("mode", [(), ("--test-first",), ("--test-first", "77")])
def test_release_merges_the_pull_request_and_prints_the_digest(tmp_path, mode):
    """Typed confirmation, the merge, then the digest on stdout.

    Tested first, the evidence is the run on main's head, which the release
    differs from only in the pull request's own files.
    """
    work, remote, main, pull = release_repo(tmp_path)
    args = (*mode[:1], "1.2.3", *mode[1:])
    common = {
        "ci_runs": "77\n" if mode else "",
        "FAKE_HEAD": main,
        "FAKE_PULL": f"41 {pull}",
        "FAKE_RELEASE_RUN": "99",
    }
    result, _ = run_release(tmp_path / "wrong", work, *args, stdin="yes\n", **common)
    assert result.returncode == 1 and "not confirmed" in result.stderr
    assert nothing_released(remote, main)
    result, calls = run_release(
        tmp_path / "ok", work, *args, stdin="stewardship-v1.2.3\n", **common
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == IMAGE + "\n"
    assert merged_release(remote, main, pull)
    tested_first = f"CI run 77 on {main} (3 paths differ from what #41" in result.stderr
    assert tested_first == bool(mode)
    assert "WARNING" not in result.stderr
    # Only the head that was checked.
    assert (
        f"gh pr merge 41 --repo epiphany40223/parishkit --merge "
        f"--match-head-commit {pull}" in calls
    )
    assert not any("workflow run" in c for c in calls)
    merged = git("rev-parse", "main", cwd=remote)
    release_list = next(c for c in calls if "release.yml" in c)
    assert f"--branch stewardship-v1.2.3 --commit {merged} --event push" in release_list
    # The digest printed is the one whose provenance was verified, last.
    assert calls[-1] == (
        f"gh attestation verify oci://{IMAGE} --repo epiphany40223/parishkit "
        "--signer-workflow epiphany40223/parishkit/.github/workflows/release.yml "
        "--source-ref refs/tags/stewardship-v1.2.3 --deny-self-hosted-runners"
    )
    assert f"verified the build provenance of {IMAGE}" in result.stderr
    # The checkout is as it was: no branch, tag or worktree of the release's.
    assert git("tag", "-l", cwd=work) == ""
    assert git("rev-parse", "main", cwd=work) == main
    assert git("worktree", "list", "--porcelain", cwd=work).count("worktree ") == 1


def test_a_major_version_can_be_released_tested_first(tmp_path):
    """--test-first is what a major version needs, and all it needs."""
    work, remote, main, pull = release_repo(tmp_path, version="2.0.0")
    result, _ = run_release(
        tmp_path / "run",
        work,
        "--yes",
        "--test-first",
        "2.0.0",
        ci_runs=f"77|{main}\n",
        FAKE_PULL=f"41 {pull}",
        FAKE_PULL_TITLE="chore(release): release stewardship 2.0.0",
        FAKE_TAG="stewardship-v2.0.0",
        FAKE_RELEASE_RUN="99",
    )
    assert result.returncode == 0, result.stderr
    assert merged_release(remote, main, pull, "stewardship-v2.0.0")


@pytest.mark.parametrize(
    "path", ["docs/guides/note.md", "CLAUDE.md", "src/parishkit/sync/views.py"]
)
def test_release_reuses_a_run_from_before_an_ignored_change(tmp_path, path):
    """A run before a documentation or Sync change on main still covers the
    release (#662, #2208), found or named; release.yml makes the re-checks,
    on Linux."""
    work, remote, tested, _ = release_repo(tmp_path)
    main = land(work, path)
    pull = build_release(work)
    result, calls = run_release(
        tmp_path / "found",
        work,
        "--yes",
        "--test-first",
        "1.2.3",
        ci_runs=f"60|{tested}\n",
        FAKE_HEAD=main,
        FAKE_PULL=f"41 {pull}",
        FAKE_RELEASE_RUN="99",
    )
    assert result.returncode == 0, result.stderr
    assert f"CI run 60 on {tested} (4 paths differ" in result.stderr
    assert any(c.startswith("gh run view 60 ") for c in calls)
    assert merged_release(remote, main, pull)


@pytest.mark.parametrize(
    "path",
    [
        "README.md",
        "docs/guides/stewardship-mail-send-report.md",
        "tools/x.sh",
        "src/parishkit/stewardship/views.py",
    ],
)
def test_test_first_refuses_when_main_moved_past_its_evidence(tmp_path, path):
    """Any other change since the run is not covered (#662): refuse, start
    nothing, and name the run to start."""
    work, remote, tested, _ = release_repo(tmp_path)
    main = land(work, path)
    pull = build_release(work)
    result, calls = run_release(
        tmp_path,
        work,
        "--yes",
        "--test-first",
        "1.2.3",
        ci_runs=f"60|{tested}\n",
        FAKE_HEAD=main,
        FAKE_PULL=f"41 {pull}",
    )
    assert result.returncode == 1
    assert f"No passing or pending full CI run covers #41 on main ({main})" in (
        result.stderr
    )
    assert (
        "gh workflow run ci.yml --repo epiphany40223/parishkit --ref main "
        "-f jobs=all -f product=stewardship"
    ) in result.stderr
    assert not any("workflow run" in c for c in calls)
    assert nothing_released(remote, main)


def test_release_merges_only_onto_the_main_it_checked(tmp_path):
    """main moved after step 1 read it: refuse, merging nothing."""
    work, remote, main, pull = release_repo(tmp_path)
    result, calls = run_release(
        tmp_path,
        work,
        "--yes",
        "1.2.3",
        ci_runs=f"77|{main}\n",
        FAKE_HEAD=main,
        FAKE_PULL=f"41 {pull}",
        FAKE_MOVE_MAIN="1",
    )
    assert result.returncode == 1
    moved = git("rev-parse", "main", cwd=remote)
    assert f"main has moved since step 1 (it is now {moved}, not {main})" in (
        result.stderr
    )
    assert not any("pr merge" in c for c in calls)


def test_release_says_when_main_moved_as_it_merged(tmp_path):
    """The last moment cannot be closed from here: release.yml tests the tag
    all the same, but the operator is told what the changelog misses."""
    work, remote, main, pull = release_repo(tmp_path)
    result, _ = run_release(
        tmp_path,
        work,
        "--yes",
        "1.2.3",
        ci_runs=f"77|{main}\n",
        FAKE_HEAD=main,
        FAKE_PULL=f"41 {pull}",
        FAKE_RACE="1",
        FAKE_RELEASE_RUN="99",
    )
    assert result.returncode == 0, result.stderr
    assert "WARNING: main moved as #41 merged" in result.stderr
    merged = git("rev-parse", "main", cwd=remote)
    assert f"what git log {main}..{merged}^1 lists" in result.stderr


def test_release_stops_when_github_does_not_merge(tmp_path):
    """Whatever GitHub's reason, gh's own message is shown, and nothing waits
    for a release run."""
    work, remote, main, pull = release_repo(tmp_path)
    result, calls = run_release(
        tmp_path,
        work,
        "--yes",
        "1.2.3",
        ci_runs="77\n",
        FAKE_HEAD=main,
        FAKE_PULL=f"41 {pull}",
        FAKE_MERGE_FAIL="1",
        FAKE_RELEASE_RUN="99",
    )
    assert result.returncode == 1
    assert 'required status check "validate" is expected' in result.stderr
    assert "GitHub did not merge #41" in result.stderr
    assert not any("release.yml" in c for c in calls)
    assert nothing_released(remote, main)


def test_release_refuses_an_image_whose_provenance_does_not_verify(tmp_path):
    """A failed attestation check prints no digest and exits 1 (#392 M2)."""
    work, remote, main, pull = release_repo(tmp_path)
    result, calls = run_release(
        tmp_path,
        work,
        "--yes",
        "1.2.3",
        ci_runs="77\n",
        FAKE_HEAD=main,
        FAKE_PULL=f"41 {pull}",
        FAKE_RELEASE_RUN="99",
        FAKE_ATTEST_FAIL="1",
    )
    assert result.returncode == 1
    assert result.stdout == ""
    assert "Error: verification failed" in result.stderr
    assert f"The build provenance of {IMAGE} did not verify" in result.stderr
    assert any(c.startswith("gh attestation verify ") for c in calls)
    # The release was made before this check; it stays.
    assert merged_release(remote, main, pull)


def test_release_reads_the_digest_only_from_the_application_image_line(tmp_path):
    """Another reference to the repository in the log is never the digest,
    and two different "Application image:" lines are refused."""
    work, _, main, pull = release_repo(tmp_path)
    other = IMAGE.replace("e" * 64, "f" * 64)
    common = {
        "ci_runs": "77\n",
        "FAKE_HEAD": main,
        "FAKE_PULL": f"41 {pull}",
        "FAKE_RELEASE_RUN": "99",
    }
    result, calls = run_release(
        tmp_path / "other",
        work,
        "--yes",
        "1.2.3",
        FAKE_LOG_EXTRA=f"attest Attestation uploaded to registry {other}",
        **common,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == IMAGE + "\n"
    assert not any(other in c for c in calls)
    (tmp_path / "again").mkdir()
    work, _, main, pull = release_repo(tmp_path / "again")
    common.update(FAKE_HEAD=main, FAKE_PULL=f"41 {pull}")
    result, calls = run_release(
        tmp_path / "two",
        work,
        "--yes",
        "1.2.3",
        FAKE_LOG_EXTRA=f"publish Application image: `{other}`",
        **common,
    )
    assert result.returncode == 1
    assert result.stdout == ""
    assert "Release run 99 names more than one" in result.stderr
    # Neither digest is verified or printed.
    assert not any(c.startswith("gh attestation verify oci:") for c in calls)


@pytest.mark.parametrize("bool_help", ["", "1"])
def test_release_needs_a_gh_that_can_verify_before_merging(tmp_path, bool_help):
    """Both gh help formats for a boolean flag pass the gh check (#2480): gh
    before 2.105 lists "--deny-self-hosted-runners", newer ones
    "--deny-self-hosted-runners[=true|false]". A gh lacking a flag, or
    without attestation at all, is refused before the merge, with its own
    error; a prose mention never counts, in either format."""
    work, remote, main, pull = release_repo(tmp_path)
    args = ("--yes", "1.2.3")
    common = {
        "ci_runs": "77\n",
        "FAKE_HEAD": main,
        "FAKE_PULL": f"41 {pull}",
        "FAKE_RELEASE_RUN": "99",
        "FAKE_HELP_BOOL": bool_help,
    }
    for flag in ("--source-ref", "--deny-self-hosted-runners", "--signer-workflow"):
        result, calls = run_release(
            tmp_path / flag, work, *args, FAKE_GH_LACKS=flag, **common
        )
        assert result.returncode == 1 and result.stdout == ""
        assert f"cannot run gh attestation verify {flag}" in result.stderr
        assert calls[-1] == "gh attestation verify --help"
    result, calls = run_release(
        tmp_path / "none", work, *args, FAKE_HELP_FAIL="1", **common
    )
    assert result.returncode == 1 and result.stdout == ""
    assert 'unknown command "attestation"' in result.stderr
    assert calls[-1] == "gh attestation verify --help"
    assert nothing_released(remote, main)
    result, _ = run_release(tmp_path / "ok", work, *args, **common)
    assert result.returncode == 0, result.stderr
    assert merged_release(remote, main, pull)


def test_release_refuses_a_named_run_the_listing_omits(tmp_path):
    """A run gh run list never shows is refused: release.yml could not see it.

    The direct read (#730) proves the run exists and passed, and the listing
    is re-read a bounded number of times, but only the listing decides.
    """
    work, remote, main, pull = release_repo(tmp_path)
    result, calls = run_release(
        tmp_path,
        work,
        "--yes",
        "--test-first",
        "1.2.3",
        "77",
        ci_runs="77\n",
        FAKE_HEAD=main,
        FAKE_PULL=f"41 {pull}",
        FAKE_UNLISTED="77",
    )
    assert result.returncode == 1
    assert "(that is 'none')" in result.stderr
    assert "gh run list returned 0 of 100 requested runs" in result.stderr
    assert "run 77 is missing from the listing" in result.stderr
    assert "gave up re-reading the run listing" in result.stderr
    assert "gh api repos/epiphany40223/parishkit/actions/runs/77" in calls
    assert not any("status,conclusion,jobs" in c for c in calls)
    assert nothing_released(remote, main)


def test_release_refuses_a_stale_listed_success(tmp_path):
    """A listed success the direct read contradicts never releases.

    A re-run keeps its run id, so the listing can still show the old success
    while the run is running again (or failed); release.sh refuses (#730).
    """
    work, remote, main, pull = release_repo(tmp_path)
    for state in ("in_progress||", "completed|failure|"):
        result, calls = run_release(
            tmp_path / state.split("|")[0],
            work,
            "--yes",
            "--test-first",
            "1.2.3",
            "77",
            ci_runs="77\n",
            FAKE_HEAD=main,
            FAKE_PULL=f"41 {pull}",
            FAKE_API_STATE=state,
        )
        assert result.returncode == 1, state
        assert "(that is 'none')" in result.stderr
        assert "no run decides, so the caller refuses" in result.stderr
        assert not any("status,conclusion,jobs" in c for c in calls)
        assert nothing_released(remote, main)


@pytest.mark.parametrize(
    ("failed", "release_state", "outcome"),
    [
        ("sync-tests", "completed|success|", "released"),
        ("stewardship-operational", "completed|success|", "untested"),
        # Only the CI run's watch ignores Sync's jobs, never the release run's.
        ("sync-tests", "completed|failure|sync-tests", "release-failed"),
    ],
)
def test_release_needs_only_stewardships_jobs_green(
    tmp_path, failed, release_state, outcome
):
    """A red Sync job neither ends the CI watch nor the evidence check (#2208)."""
    work, remote, main, pull = release_repo(tmp_path)
    result, _ = run_release(
        tmp_path,
        work,
        "--yes",
        "--test-first",
        "1.2.3",
        "51",
        ci_runs="51\n",
        FAKE_HEAD=main,
        FAKE_PULL=f"41 {pull}",
        FAKE_RELEASE_RUN="99",
        FAKE_RUN_STATE=f"completed|failure|{failed}",
        FAKE_RELEASE_STATE=release_state,
    )
    output = result.stdout + result.stderr
    if outcome == "untested":
        assert result.returncode == 1, output
        assert "CI run 51 did not pass; not merging" in result.stderr
        assert nothing_released(remote, main)
        return
    assert "only ignored jobs failed: sync-tests" in result.stderr
    assert merged_release(remote, main, pull)
    if outcome == "released":
        assert result.returncode == 0, output
    else:
        assert result.returncode == 1, output
        assert "FAILED EARLY: run 99 (completed): failed jobs: sync-tests" in output
        # It may have been published all the same; the run's summary says.
        assert "Release run 99 did not pass; its summary says whether" in result.stderr


def test_release_refuses_evidence_the_remote_does_not_serve(tmp_path):
    """An evidence commit only this checkout holds never releases.

    release.yml's fresh clone could not read it (a deleted train branch), so
    release_evidence.py fetches it from the remote into an empty repository
    first.
    """
    work, remote, main, pull = release_repo(tmp_path)
    git("checkout", "-q", "-b", "train", cwd=work)
    git("commit", "-q", "--allow-empty", "-m", "train head", cwd=work)
    train = git("rev-parse", "HEAD", cwd=work)
    git("checkout", "-q", "main", cwd=work)
    args = ("--yes", "--test-first", "1.2.3", "60")
    common = {
        "ci_runs": f"60|{train}\n",
        "FAKE_HEAD": main,
        "FAKE_PULL": f"41 {pull}",
        "FAKE_RELEASE_RUN": "99",
    }
    result, calls = run_release(tmp_path / "run", work, *args, **common)
    assert result.returncode == 1
    assert f"The commit {train} of CI run 60 cannot be fetched" in result.stderr
    assert not any("status,conclusion,jobs" in c for c in calls)
    assert nothing_released(remote, main)
    # Once the remote serves it again, the same run is accepted.
    git("push", "-q", "origin", "train", cwd=work)
    result, _ = run_release(tmp_path / "pushed", work, *args, **common)
    assert result.returncode == 0, result.stderr
    assert merged_release(remote, main, pull)


def test_release_timeouts_are_recorded(tmp_path):
    """A release run that never appears, because Release Please has not tagged
    the merge commit, is a recorded timeout that says so."""
    work, remote, main, pull = release_repo(tmp_path)
    result, _ = run_release(
        tmp_path,
        work,
        "--yes",
        "1.2.3",
        ci_runs="50\n",
        FAKE_HEAD=main,
        FAKE_PULL=f"41 {pull}",
        FAKE_TAG="",
        FAKE_RELEASE_RUN="99",
        STEWARDSHIP_FIND_MINUTES="1",
        STEWARDSHIP_POLL_SECONDS="60",
    )
    assert result.returncode == 3
    merged = git("rev-parse", "main", cwd=remote)
    needle = (
        "the release.yml run for stewardship-v1.2.3 to appear "
        f"(has the Release Please workflow tagged {merged}?)"
    )
    assert needle in result.stderr
    record = (tmp_path / "ops.log").read_text()
    assert needle in record and "limit 1 minutes, elapsed" in record


# ---------------------------------------------------------------------------
# The host scripts, with a recording ssh. It records its options and the
# remote command (its last argument). A psql call prints the next line of
# psql.lines when that file has one, else FAKE_PSQL; any other remote
# command prints the log counts. FAKE_SSH_STATUS is its exit status and
# FAKE_SSH_SLEEP makes it hang that many seconds first.
FAKE_SSH = (
    SSH_Q
    + r"""
remote=${@: -1}
printf '%s\n' "$*" >>"$FAKE_DIR/ssh.argv"
printf '%s\n' "$remote" >>"$FAKE_DIR/ssh.calls"
# The sleep holds no output pipe, as real ssh leaves none behind when killed.
if [ -n "${FAKE_SSH_SLEEP-}" ]; then sleep "$FAKE_SSH_SLEEP" >/dev/null 2>&1; fi
case "$remote" in
    *psql*)
        cat >>"$FAKE_DIR/ssh.stdin"
        queue=$FAKE_DIR/psql.lines
        if [ -s "$queue" ]; then
            head -n 1 "$queue"
            tail -n +2 "$queue" >"$queue.new"
            mv "$queue.new" "$queue"
        else
            printf '%s\n' "${FAKE_PSQL-}"
        fi ;;
    *) echo "deadlock=0 errors=1" ;;
esac
exit "${FAKE_SSH_STATUS:-0}"
"""
)


def run_host(
    tmp_path, script, *args, unset=(), psql_lines=(), fake_ssh=FAKE_SSH, **env
):
    """Run a host script with the recording ssh; return (result, calls, stdin)."""
    bin_dir = tmp_path / "bin"
    executable_stub(bin_dir, "ssh", fake_ssh)
    if psql_lines:
        (tmp_path / "psql.lines").write_text("".join(f"{x}\n" for x in psql_lines))
    full = clean_env(
        tmp_path,
        bin_dir,
        **{"FAKE_DIR": str(tmp_path), "STEWARDSHIP_HOST": "host.invalid", **env},
    )
    for name in unset:
        full.pop(name, None)
    result = subprocess.run(
        ["bash", str(clocked(tmp_path, script)), *args],
        env=full,
        capture_output=True,
        text=True,
        timeout=30,
    )
    stdin = tmp_path / "ssh.stdin"
    return (
        result,
        lines(tmp_path / "ssh.calls"),
        (stdin.read_text() if stdin.exists() else ""),
    )


def psql_argv(call):
    """The remote psql command, split, with the statement_timeout -c checked."""
    argv = shlex.split(call)
    assert argv[:2] == ["docker", "exec"]
    assert argv[-4:] == ["-c", "SET statement_timeout = '5min'", "-f", "-"]
    return argv


WINDOW = ("--since", "2026-10-03 12:00Z", "--until", "now")


@pytest.mark.parametrize(
    "script,args",
    [
        ("predeploy-check.sh", ()),
        ("send-monitor.sh", ()),
        ("send-report.sh", WINDOW),
    ],
)
def test_host_scripts_refuse_a_bad_setting_before_ssh(tmp_path, script, args):
    """Host, project, database, time zone and limits are checked first."""
    result, calls, _ = run_host(
        tmp_path / "host", OPS / script, *args, unset=("STEWARDSHIP_HOST",)
    )
    assert result.returncode == 1 and "Set STEWARDSHIP_HOST" in result.stderr
    assert calls == []
    for n, (name, value) in enumerate(
        (
            ("STEWARDSHIP_HOST", "-oProxyCommand=x"),
            ("STEWARDSHIP_PROJECT", "x; rm -rf /"),
            ("STEWARDSHIP_DATABASE", "db name"),
            # Two exact values, so nothing else is run on the host (#3951).
            ("STEWARDSHIP_DOCKER", "sudo docker"),
            ("STEWARDSHIP_DOCKER", "sudo -n docker "),
            ("STEWARDSHIP_DOCKER", "docker; id"),
            ("STEWARDSHIP_DOCKER", "podman"),
            ("STEWARDSHIP_STATEMENT_TIMEOUT", "forever"),
            ("STEWARDSHIP_REMOTE_SECONDS", "-5"),
            ("STEWARDSHIP_REMOTE_SECONDS", "0"),
            # Upper bounds and plain forms (#2671 A7, PS-R-012).
            ("STEWARDSHIP_REMOTE_SECONDS", "86401"),
            ("STEWARDSHIP_REMOTE_SECONDS", "0360"),
            ("STEWARDSHIP_REMOTE_SECONDS", "9" * 30),
            ("STEWARDSHIP_STATEMENT_TIMEOUT", "5ms"),
            ("STEWARDSHIP_STATEMENT_TIMEOUT", "1441min"),
            ("STEWARDSHIP_STATEMENT_TIMEOUT", "86401s"),
            ("STEWARDSHIP_STATEMENT_TIMEOUT", "86400001ms"),
            ("STEWARDSHIP_STATEMENT_TIMEOUT", "9999999999s"),
        )
    ):
        result, calls, _ = run_host(
            tmp_path / str(n), OPS / script, *args, **{name: value}
        )
        assert result.returncode == 1 and name in result.stderr, name
        assert calls == []
    if script != "send-report.sh":
        result, calls, _ = run_host(
            tmp_path / "tz", OPS / script, STEWARDSHIP_TIMEZONE="UTC'; DROP"
        )
        assert result.returncode == 1 and "STEWARDSHIP_TIMEZONE" in result.stderr
        assert calls == []


def test_the_post_quantum_exchange_this_ssh_knows_is_required(tmp_path):
    """An older ssh offers the name it knows; with one that knows none, each
    host script is refused before any connection (#2594)."""
    run_host(
        tmp_path / "old",
        OPS / "predeploy-check.sh",
        fake_ssh=FAKE_SSH.replace(SSH_Q, SSH_Q_OLD),
        FAKE_PSQL="predeploy: blocking=0",
    )
    argv = lines(tmp_path / "old" / "ssh.argv")
    assert len(argv) == 1 and argv[0].startswith(f"{SSH_OPTIONS_OLD} -o ConnectT")
    for script, args in (
        ("predeploy-check.sh", ()),
        ("send-monitor.sh", ()),
        ("send-report.sh", WINDOW),
    ):
        result, calls, _ = run_host(
            tmp_path / script,
            OPS / script,
            *args,
            fake_ssh=FAKE_SSH.replace(SSH_Q, SSH_Q_NONE),
        )
        assert result.returncode == 1 and NO_PQ in result.stderr, script
        assert calls == [], script


def test_ssh_carries_the_dead_network_options(tmp_path):
    """Every ssh call requires a post-quantum key exchange on a connection of
    its own (#2594), and bounds connecting and a silent connection."""
    run_host(tmp_path, OPS / "predeploy-check.sh", FAKE_PSQL="predeploy: blocking=0")
    argv = lines(tmp_path / "ssh.argv")[0]
    assert argv.startswith(
        f"{SSH_OPTIONS} "
        "-o ConnectTimeout=15 -o ServerAliveInterval=15 -o ServerAliveCountMax=4 "
        "-- host.invalid docker exec"
    )


def test_predeploy_runs_its_sql_read_only_and_reads_the_count(tmp_path):
    """Generic psql over ssh, the SQL file on stdin, exit status from the count."""
    script = OPS / "predeploy-check.sh"
    result, calls, stdin = run_host(
        tmp_path / "clear", script, FAKE_PSQL="rows\npredeploy: blocking=0"
    )
    assert result.returncode == 0, result.stderr
    assert "Clear to upgrade" in result.stderr and "rows" in result.stdout
    assert calls[0].startswith(INSPECT_PSQL + " -q -v tz=UTC -c ")
    psql_argv(calls[0])
    sql = (OPS / "predeploy.sql").read_text()
    assert stdin == sql
    assert "BEGIN READ ONLY;" in sql and sql.rstrip().endswith("ROLLBACK;")
    result, _, _ = run_host(
        tmp_path / "busy", script, FAKE_PSQL="predeploy: blocking=2"
    )
    assert result.returncode == 1 and "Not clear to upgrade: 2" in result.stderr
    result, _, _ = run_host(tmp_path / "none", script, FAKE_PSQL="garbage")
    assert result.returncode == 1 and "no blocking count" in result.stderr
    result, calls, _ = run_host(
        tmp_path / "env",
        script,
        FAKE_PSQL="predeploy: blocking=0",
        STEWARDSHIP_PROJECT="pk",
        STEWARDSHIP_DATABASE="db",
        STEWARDSHIP_TIMEZONE="America/New_York",
    )
    argv = psql_argv(calls[0])
    assert argv[3] == "pk-postgres-1" and argv[argv.index("-d") + 1] == "db"
    assert "tz=America/New_York" in argv
    result, calls, _ = run_host(tmp_path / "arg", script, "extra")
    assert result.returncode == 2 and calls == []


def test_predeploy_failures_and_timeouts(tmp_path):
    """A failed ssh or psql is a refusal; a hung one is a recorded timeout."""
    script = OPS / "predeploy-check.sh"
    result, _, _ = run_host(
        tmp_path / "fail", script, FAKE_PSQL="ERROR: boom", FAKE_SSH_STATUS="2"
    )
    assert result.returncode == 1
    assert "The checks did not run (ssh or psql exited 2" in result.stderr
    assert "post-quantum" not in result.stderr
    # psql's exit 3 is a failed statement, not the script's time limit, which
    # has the same number (#3954): a refusal, with no timeout recorded.
    result, _, _ = run_host(
        tmp_path / "statement",
        script,
        FAKE_PSQL="predeploy: blocking=0",
        FAKE_SSH_STATUS="3",
    )
    assert result.returncode == 1
    assert "The checks did not run (ssh or psql exited 3" in result.stderr
    assert "timed out" not in result.stderr
    assert "Clear to upgrade" not in result.stderr
    assert not (tmp_path / "statement" / "ops.log").exists()
    # ssh's own failure, such as a refused key exchange, is explained (#2594).
    result, _, _ = run_host(tmp_path / "kex", script, FAKE_SSH_STATUS="255")
    assert result.returncode == 1
    assert "post-quantum key exchange, which these tools require" in result.stderr
    assert "The checks did not run (ssh or psql exited 255" in result.stderr
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    result, _, _ = run_host(
        tmp_path / "hang",
        script,
        FAKE_SSH_SLEEP="10",
        STEWARDSHIP_REMOTE_SECONDS="1",
        TMPDIR=str(scratch),
    )
    assert result.returncode == 3
    assert "The checks did not run" not in result.stderr
    record = (tmp_path / "hang" / "ops.log").read_text()
    assert "timed out waiting for ssh to the host (docker exec)" in record
    assert "limit 1 s, elapsed" in record
    # The captured output's file goes with the exit (lib.sh's ops_exit).
    assert list(scratch.iterdir()) == []


def test_send_monitor_refuses_bad_options_before_ssh(tmp_path):
    """Bad purpose, mode, since or limit, or an unknown option, never reach ssh."""
    script = OPS / "send-monitor.sh"
    for n, (args, code, needle) in enumerate(
        (
            (("-m", "live"), 1, "MODE must be"),
            (("-p", "Initial;"), 1, "PURPOSE must be"),
            (("-n", "soon"), 1, "MINUTES must be"),
            (("-n", "0"), 1, "MINUTES must be a whole number from 1 to 1440"),
            (("-n", "1441"), 1, "MINUTES must be"),
            (("-s", "yesterday"), 1, "SINCE must be"),
            (("-s", "now"), 1, "SINCE must be a fixed timestamp"),
            (("-s", "2026-10-03'; DROP"), 1, "SINCE must be"),
            (("-x",), 2, "usage:"),
            (("extra",), 2, "usage:"),
        )
    ):
        result, calls, _ = run_host(tmp_path / str(n), script, *args)
        assert result.returncode == code, args
        assert needle in result.stderr, args
        assert calls == []


def test_send_monitor_settles_only_after_seeing_work(tmp_path):
    """A first poll with nothing pending never settles; pending then done does."""
    result, calls, stdin = run_host(
        tmp_path,
        OPS / "send-monitor.sh",
        "-p",
        "reminder",
        "-m",
        "testing",
        "-s",
        "2026-10-03 12:00Z",
        psql_lines=(
            "11:59:00 | delivered=10 | accepted_last_min=0",
            "12:00:00 | pending=3 submitting=1 | accepted_last_min=4",
            "12:01:00 | delivered=14 | accepted_last_min=4",
        ),
    )
    assert result.returncode == 0, result.stderr
    out = result.stdout.splitlines()
    assert len(out) == 4 and out[-1].startswith("settled")
    assert "deadlock=0 errors=1" in out[0]
    assert calls[0].startswith(INSPECT_PSQL + " -qAt -F ")
    psql = psql_argv(calls[0])
    for value in ("purpose=reminder", "mode=testing", "since=2026-10-03 12:00Z"):
        assert value in psql, value
    assert stdin == (OPS / "send-monitor.sql").read_text() * 3
    # The log counts run on the host for this project's labelled containers.
    counts = shlex.split(calls[1])
    # Logs since the poll (1 s here) plus 10 s, then how Docker is called.
    assert counts[:2] == ["sh", "-c"]
    assert counts[-3:] == ["stewardship", "11s", "docker"]
    assert "label=com.docker.compose.project=$p" in counts[2]


def test_send_monitor_defaults_since_and_records_its_timeout(tmp_path):
    """Without -s it counts from shortly before it started; the limit is recorded."""
    result, calls, _ = run_host(
        tmp_path,
        OPS / "send-monitor.sh",
        "-n",
        "1",
        FAKE_PSQL="12:00:00 | delivered=5 pending=3 | accepted_last_min=0",
        STEWARDSHIP_POLL_SECONDS="60",
    )
    assert result.returncode == 3
    assert "settled" not in result.stdout
    since = next(a for a in psql_argv(calls[0]) if a.startswith("since="))
    assert re.fullmatch(r"since=\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", since)
    record = (tmp_path / "ops.log").read_text()
    assert "the production initial send to settle" in record
    assert "limit 1 minutes, elapsed" in record


# ---------------------------------------------------------------------------
# STEWARDSHIP_DOCKER (#3951), with an ssh that runs the remote command here, so
# the scripts' own remote text runs, against a stand-in docker and sudo.
HOST_SSH = (
    SSH_Q
    + r"""
printf '%s\n' "${@: -1}" >>"$FAKE_DIR/ssh.calls"
exec sh -c "${@: -1}"
"""
)
# psql prints the next line of psql.lines. FAKE_NEEDS_SUDO=1 refuses a call
# not made through sudo; FAKE_PS_STATUS and FAKE_BAD_LOG (a container) fail
# those calls. Each container logs one error, and one deadlock on stderr.
HOST_DOCKER = r"""
if [ "${FAKE_NEEDS_SUDO-}" = 1 ] && [ "${FAKE_VIA_SUDO-}" != 1 ]; then
    echo "permission denied while trying to connect to the docker API" >&2
    exit 1
fi
case "$1" in
    exec)
        cat >/dev/null
        queue=$FAKE_DIR/psql.lines
        head -n 1 "$queue"
        tail -n +2 "$queue" >"$queue.new"
        mv "$queue.new" "$queue" ;;
    ps)
        if [ -n "${FAKE_PS_STATUS-}" ]; then
            echo "docker ps failed" >&2
            exit "$FAKE_PS_STATUS"
        fi
        printf '%s\n' ${FAKE_CONTAINERS-web worker} ;;
    logs)
        if [ "${@: -1}" = "${FAKE_BAD_LOG-}" ]; then
            if [ "$2 $3" != "--tail 0" ]; then echo "a private line"; fi
            echo "docker logs failed" >&2
            exit 1
        fi
        echo "ERROR one"
        echo "Deadlock found" >&2 ;;
esac
"""
HOST_SUDO = r"""
printf '%s\n' "$*" >>"$FAKE_DIR/sudo.calls"
if [ "$1" != -n ] || [ -n "${FAKE_SUDO_REFUSES-}" ]; then
    echo "sudo: a password is required" >&2
    exit 1
fi
shift
FAKE_VIA_SUDO=1 exec "$@"
"""
SUDO = "sudo -n docker"
SETTLING = (
    "12:00:00 | pending=3 | accepted_last_min=4",
    "12:01:00 | delivered=3 | accepted_last_min=3",
)


def run_docker(tmp_path, script, *args, psql_lines=SETTLING, **env):
    """run_host with the remote command run here; also return sudo's calls."""
    executable_stub(tmp_path / "bin", "docker", HOST_DOCKER)
    executable_stub(tmp_path / "bin", "sudo", HOST_SUDO)
    result, calls, _ = run_host(
        tmp_path, OPS / script, *args, psql_lines=psql_lines, fake_ssh=HOST_SSH, **env
    )
    return result, calls, lines(tmp_path / "sudo.calls")


@pytest.mark.parametrize("docker", [None, "docker", SUDO])
def test_the_docker_setting_reaches_every_docker_call(tmp_path, docker):
    """Every Docker call goes through sudo -n, or none does; the rest of the
    remote command is the same, and the counts are the containers' own."""
    env = {} if docker is None else {"STEWARDSHIP_DOCKER": docker}
    if docker == SUDO:
        env["FAKE_NEEDS_SUDO"] = "1"
    result, calls, sudo = run_docker(tmp_path / "monitor", "send-monitor.sh", **env)
    assert result.returncode == 0, result.stderr
    out = result.stdout.splitlines()
    assert [x.split(" | ")[-1] for x in out[:2]] == ["deadlock=2 errors=2"] * 2
    assert out[2].startswith("settled")
    if docker == SUDO:
        # Each poll: the query, the list and each container's log.
        assert [x.split()[:3] for x in sudo[:4]] == [
            ["-n", "docker", x] for x in ("exec", "ps", "logs", "logs")
        ]
        assert len(sudo) == 8
        assert calls[0].startswith("sudo -n " + INSPECT_PSQL)
    else:
        assert sudo == []
        assert calls[0].startswith(INSPECT_PSQL)
    for script, args, line, login in (
        ("predeploy-check.sh", (), "predeploy: blocking=0", INSPECT_PSQL),
        ("send-report.sh", WINDOW, "report", OPERATOR_PSQL),
    ):
        result, calls, sudo = run_docker(
            tmp_path / script, script, *args, psql_lines=(line,), **env
        )
        assert result.returncode == 0, result.stderr
        assert line in result.stdout
        assert len(calls) == 1 and len(sudo) == (docker == SUDO)
        assert calls[0].startswith(("sudo -n " if sudo else "") + login)


@pytest.mark.parametrize(
    "env,needle",
    [
        ({"FAKE_PS_STATUS": "1"}, "docker ps failed"),
        ({"FAKE_CONTAINERS": ""}, "No container of project stewardship is running"),
        ({"FAKE_BAD_LOG": "web"}, "The log of web could not be read"),
        ({"FAKE_BAD_LOG": "worker"}, "The log of worker could not be read"),
    ],
    ids=["ps", "none", "first-log", "last-log"],
)
def test_logs_not_read_are_never_counted_as_zero(tmp_path, env, needle):
    """A log count that failed, for one container too, prints ? (#3951), with
    Docker's own error and never a log line."""
    result, _, _ = run_docker(tmp_path, "send-monitor.sh", **env)
    assert result.returncode == 0, result.stderr
    out = result.stdout.splitlines()
    assert [x.split(" | ")[-1] for x in out[:2]] == ["deadlock=? errors=?"] * 2
    assert "errors=0" not in result.stdout and "deadlock=0" not in result.stdout
    assert needle in result.stderr
    assert result.stderr.count("docker logs failed") == 2 * ("FAKE_BAD_LOG" in env)
    assert "private" not in result.stdout + result.stderr


def test_a_refused_docker_names_the_setting_and_never_settles(tmp_path):
    """Without the setting nothing is read, sudo is not tried, and the watch
    goes on to its limit; a sudo that wants a password is not waited for."""
    result, _, sudo = run_docker(
        tmp_path / "plain",
        "send-monitor.sh",
        "-n",
        "1",
        FAKE_NEEDS_SUDO="1",
        STEWARDSHIP_POLL_SECONDS="60",
    )
    assert result.returncode == 3 and sudo == []
    assert set(result.stdout.splitlines()) == {"query failed | deadlock=? errors=?"}
    # The query and the list fail at every poll; the advice is given once.
    polls = len(result.stdout.splitlines())
    refused = "permission denied while trying to connect to the docker API"
    assert polls > 1 and result.stderr.count(refused) == 2 * polls
    assert result.stderr.count("set STEWARDSHIP_DOCKER='sudo -n docker'") == 1
    result, _, sudo = run_docker(
        tmp_path / "password",
        "predeploy-check.sh",
        STEWARDSHIP_DOCKER=SUDO,
        FAKE_SUDO_REFUSES="1",
    )
    assert result.returncode == 1 and len(sudo) == 1
    assert "without one, which STEWARDSHIP_DOCKER=" in result.stderr
    assert "not known to be clear" in result.stderr


def test_a_timeout_through_sudo_names_the_docker_command(tmp_path):
    """The record says what was stopped, not only sudo (PS-R-014)."""
    result, _, _ = run_host(
        tmp_path,
        OPS / "predeploy-check.sh",
        FAKE_SSH_SLEEP="10",
        STEWARDSHIP_DOCKER=SUDO,
        STEWARDSHIP_REMOTE_SECONDS="1",
    )
    assert result.returncode == 3
    record = (tmp_path / "ops.log").read_text()
    assert "timed out waiting for ssh to the host (sudo -n docker exec)" in record


# ---------------------------------------------------------------------------
# The send report runner: its SQL is the guide's.


def guide_report_sql(text):
    """The guide's report, found independently of the script's awk."""
    section = text.split("\n## The report\n", 1)[1]
    return section.split("```sql\n", 1)[1].split("\n```\n", 1)[0]


def test_send_report_takes_its_sql_from_the_guide(tmp_path):
    """--print-sql is exactly the guide's block, read at run time."""
    result, calls, _ = run_host(tmp_path, OPS / "send-report.sh", "--print-sql")
    assert result.returncode == 0, result.stderr
    assert result.stdout == guide_report_sql(REPORT_GUIDE.read_text()) + "\n"
    assert result.stdout.startswith("BEGIN;\n")
    assert result.stdout.endswith("ROLLBACK;\n")
    assert "-- 9. What batching saved" in result.stdout
    assert calls == []
    # The script itself carries none of it.
    assert "send_outcome" not in (OPS / "send-report.sh").read_text()


def report_tree(tmp_path, guide_text):
    """A copy of the script beside a guide with the given text."""
    ops = tmp_path / "tools" / "stewardship-ops"
    ops.mkdir(parents=True)
    for name in ("send-report.sh", "lib.sh", "ssh-kex.sh"):
        shutil.copy(OPS / name, ops / name)
    guides = tmp_path / "docs" / "guides"
    guides.mkdir(parents=True)
    (guides / "stewardship-mail-send-report.md").write_text(guide_text)
    return ops / "send-report.sh"


@pytest.mark.parametrize(
    "guide_text",
    [
        "# No report here\n",
        "## The report\n\nNo SQL block.\n",
        "## The report\n\n```sql\nSELECT 1;\n```\n",
        "## The report\n\n```sql\nBEGIN;\nSELECT 1;\n```\n",
        "## Elsewhere\n\n```sql\nBEGIN;\nROLLBACK;\n```\n",
    ],
)
def test_send_report_refuses_a_guide_without_the_report(tmp_path, guide_text):
    """A reworded or missing block is refused before anything reaches the host."""
    script = report_tree(tmp_path, guide_text)
    result, calls, _ = run_host(tmp_path, script, *WINDOW)
    assert result.returncode == 1
    assert '"The report" SQL block was not found' in result.stderr
    assert calls == []
    # A guide that has the block is used as it stands.
    script = report_tree(
        tmp_path / "good",
        "## The report\n\n```sql\nBEGIN;\nSELECT 2;\nROLLBACK;\n```\n",
    )
    result, _, stdin = run_host(tmp_path / "good", script, *WINDOW)
    assert result.returncode == 0, result.stderr
    assert stdin == "BEGIN;\nSELECT 2;\nROLLBACK;\n"


def test_send_report_refuses_bad_options_before_ssh(tmp_path):
    """Window, purpose and definition are checked before the host is reached."""
    script = OPS / "send-report.sh"
    for n, (args, code, needle) in enumerate(
        (
            (("--since", "2026-10-03"), 2, "Both --since and --until"),
            ((), 2, "Both --since and --until"),
            (("--since", "x", "--until", "now"), 1, "--since must be"),
            (("--since", "now", "--until", "2026-10-03 25"), 1, "--until must be"),
            ((*WINDOW, "--purpose", "spam"), 1, "Unknown --purpose"),
            ((*WINDOW, "--definition", "123"), 1, "--definition must be"),
            (("--since",), 2, "usage:"),
            (("--bogus",), 2, "usage:"),
        )
    ):
        result, calls, _ = run_host(tmp_path / str(n), script, *args)
        assert result.returncode == code, args
        assert needle in result.stderr, args
        assert calls == []


def test_send_report_passes_the_variables_to_psql(tmp_path):
    """The guide's psql variables arrive intact, the SQL on stdin."""
    definition = "0" * 8 + "-0000-4000-8000-" + "0" * 12
    result, calls, stdin = run_host(
        tmp_path,
        OPS / "send-report.sh",
        "--since",
        "2026-10-03 12:00Z",
        "--until",
        "2026-10-04T00:00:00+00:00",
        "--purpose",
        "initial",
        "--definition",
        definition,
    )
    assert result.returncode == 0, result.stderr
    assert calls[0].startswith(OPERATOR_PSQL + " ")
    psql = psql_argv(calls[0])
    for value in (
        "since=2026-10-03 12:00Z",
        "until=2026-10-04T00:00:00+00:00",
        "purpose=initial",
        f"definition={definition}",
    ):
        assert value in psql, value
    assert stdin == guide_report_sql(REPORT_GUIDE.read_text()) + "\n"
    # The empty purpose (all Family mail) and definition are passed as empty.
    result, calls, _ = run_host(tmp_path / "all", OPS / "send-report.sh", *WINDOW)
    assert result.returncode == 0
    assert "purpose=" in psql_argv(calls[0])
    assert "definition=" in psql_argv(calls[0])


@pytest.mark.parametrize("status", ["1", "2", "3", "255"])
def test_send_report_failure_is_not_a_timeout_or_a_usage_error(tmp_path, status):
    """Docker's 1, psql's 2 and 3 and ssh's 255 are failures, so 1 (#3954)."""
    result, _, _ = run_host(
        tmp_path, OPS / "send-report.sh", *WINDOW, FAKE_SSH_STATUS=status
    )
    assert result.returncode == 1
    assert f"did not run to its end (ssh or psql exited {status};" in result.stderr
    assert not (tmp_path / "ops.log").exists()


def test_send_report_past_its_limit_exits_3(tmp_path):
    """A hung report is a recorded timeout, not a failure of the query."""
    result, _, _ = run_host(
        tmp_path,
        OPS / "send-report.sh",
        *WINDOW,
        FAKE_SSH_SLEEP="10",
        STEWARDSHIP_REMOTE_SECONDS="1",
    )
    assert result.returncode == 3
    assert "did not run to its end" not in result.stderr
    assert "limit 1 s, elapsed" in (tmp_path / "ops.log").read_text()


# ---------------------------------------------------------------------------
# ops_limited's edges: a first gh query that hangs, and Ctrl-C during a
# limited call.


def test_watch_first_query_timeout_exits_3(tmp_path):
    """A first query past its limit is a recorded timeout, not a refusal."""
    result, _ = run_watch(
        tmp_path, "123", FAKE_GH_SLEEP="10", STEWARDSHIP_GH_SECONDS="1"
    )
    assert result.returncode == 3
    assert "Cannot read" not in result.stderr
    assert "timed out waiting for gh run view: limit 1 s" in (
        (tmp_path / "ops.log").read_text()
    )


def test_ctrl_c_stops_a_limited_call_at_once(tmp_path):
    """SIGINT to the process group ends the script with 130, not at the limit."""
    import signal
    import time

    bin_dir = tmp_path / "bin"
    executable_stub(bin_dir, "ssh", FAKE_SSH)
    env = clean_env(
        tmp_path,
        bin_dir,
        FAKE_DIR=str(tmp_path),
        FAKE_SSH_SLEEP="30",
        STEWARDSHIP_HOST="host.invalid",
        STEWARDSHIP_REMOTE_SECONDS="60",
    )
    process = subprocess.Popen(
        ["bash", str(OPS / "predeploy-check.sh")],
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    # Wait until the stand-in ssh is running, as a terminal user would see.
    calls = tmp_path / "ssh.calls"
    deadline = time.monotonic() + 10
    while not calls.exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    assert calls.exists()
    started = time.monotonic()
    os.killpg(process.pid, signal.SIGINT)
    assert process.wait(timeout=10) == 130
    assert time.monotonic() - started < 5
    assert not (tmp_path / "ops.log").exists()


# Signals and limits in the starting shell (#2671 step 5, PS-R-013, PS-R-015,
# PS-R-016 and the process-safety spec's shell scripts section). These run
# the scripts for real, so only in the test container (PS-R-017). Every
# process a run starts carries a random mark in its environment; the test
# signals only the script it started (its Popen's PID), and a marked process
# still there afterwards fails the test by its PID and is left alone.


def marked(token):
    """The PIDs of the processes whose environment carries the run's mark."""
    found = []
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        try:
            environ = (entry / "environ").read_bytes()
        except OSError:
            continue
        if f"PK_OPS_TEST_MARK={token}".encode() in environ.split(b"\0"):
            found.append(int(entry.name))
    return found


def assert_nothing_left(token):
    """No marked process remains, a second after the script ended."""
    import time

    deadline = time.monotonic() + 3
    while marked(token) and time.monotonic() < deadline:
        time.sleep(0.1)
    assert marked(token) == [], "left running (and left alone)"


def start_marked(tmp_path, script, *args, preexec=None, ssh=FAKE_SSH, **env):
    """Start a host script with a recording ssh and the scripted gh, marked;
    its standard error goes to tmp_path/stderr.

    Skipped where there is no /proc (a Mac), before anything starts: these
    tests send real signals, and the stopping script sends real group
    signals, so they run only in the test container or Linux CI, and they
    need /proc to find what a run left behind."""
    import uuid

    if not Path("/proc").is_dir():
        pytest.skip("needs /proc (run in the test container)")
    token = uuid.uuid4().hex
    bin_dir = fake_gh(tmp_path)
    executable_stub(bin_dir, "ssh", ssh)
    full = clean_env(
        tmp_path,
        bin_dir,
        FAKE_DIR=str(tmp_path),
        STEWARDSHIP_HOST="host.invalid",
        PK_OPS_TEST_MARK=token,
        **env,
    )
    with (tmp_path / "stderr").open("w") as stderr:
        process = subprocess.Popen(
            ["bash", str(script), *args],
            env=full,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=stderr,
            start_new_session=True,
            preexec_fn=preexec,
        )
    return process, token


def wait_for(path):
    """Wait (up to 10 s) until a stand-in has written path."""
    import time

    deadline = time.monotonic() + 10
    while not path.exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    assert path.exists()


SIGNALS = pytest.mark.parametrize("name", ["SIGHUP", "SIGINT", "SIGTERM"])


@SIGNALS
@pytest.mark.parametrize(
    "script,args,started,env",
    [
        ("predeploy-check.sh", (), "ssh.calls", {"FAKE_SSH_SLEEP": "60"}),
        ("ci-watch.sh", ("123",), "gh.calls", {"FAKE_GH_SLEEP": "60"}),
        # Between polls: the pause is a job too.
        (
            "ci-watch.sh",
            ("123",),
            "gh.calls",
            {"FAKE_RUN_STATE": "in_progress||", "STEWARDSHIP_POLL_SECONDS": "60"},
        ),
    ],
    ids=["predeploy-ssh", "watch-gh", "watch-pause"],
)
def test_a_signal_to_the_script_stops_its_call_at_once(
    tmp_path, name, script, args, started, env
):
    """HUP, INT or TERM sent to the script alone (not its group) stops the
    call it waits for, even one captured for its output, and the script ends
    with 128 plus the signal's number, leaving nothing behind (PS-R-016)."""
    import signal
    import time

    number = getattr(signal, name)
    process, token = start_marked(tmp_path, OPS / script, *args, **env)
    wait_for(tmp_path / started)
    time.sleep(0.3)
    sent = time.monotonic()
    os.kill(process.pid, number)
    assert process.wait(timeout=15) == 128 + number
    assert time.monotonic() - sent < 5
    assert f"{name} received" in (tmp_path / "stderr").read_text()
    assert_nothing_left(token)


# A script that waits in ops_limited while each check of its job list
# lingers 0.2 s after listing, so a signal nearly always lands while the
# shell waits for the list's process to exit. Here `jobs -rp` lists the
# call while /proc shows it alive, dropping it once it is a zombie (a
# little sooner than the builtin, which lists it until it is reaped).
LINGERING_JOB_LIST = """\
set -euo pipefail
. "$1"
jobs() {
    local stat=""
    stat=$(cat "/proc/$OPS_JOB/stat" 2>/dev/null) || true
    case $stat in "" | *") Z "*) ;; *) echo "$OPS_JOB" ;; esac
    exec >&-
    sleep 0.2
}
echo started >"$FAKE_DIR/started"
ops_limited 60 "a long call" sleep 60
"""


@SIGNALS
def test_a_lookup_stopped_by_a_signal_leaves_what_it_had_stopped(tmp_path, name):
    """A signal while a lookup runs ends the script with 128 plus its number,
    and a call the lookup had stopped before is in the log (#3478)."""
    import signal
    import time

    number = getattr(signal, name)
    stand_in = '>>"$RELEASE_EVIDENCE_STOPPED"\n: >"$FAKE_DIR/started"\nexec sleep 60'
    executable_stub(tmp_path / "bin", "lookup", f"echo 'a hung call' {stand_in}")
    script = tmp_path / "script.sh"
    script.write_text('set -euo pipefail\n. "$1"\nops_lookup "the lookup" lookup\n')
    (tmp_path / "tmp").mkdir()
    process, token = start_marked(
        tmp_path, script, str(OPS / "lib.sh"), TMPDIR=str(tmp_path / "tmp")
    )
    wait_for(tmp_path / "started")
    time.sleep(0.3)
    os.kill(process.pid, number)
    assert process.wait(timeout=15) == 128 + number
    (record,) = lines(tmp_path / "ops.log")
    stopped = f"which was itself stopped (status {128 + number}): a hung call"
    assert record.endswith(f" script.sh: timed out in the lookup, {stopped}")
    assert list((tmp_path / "tmp").iterdir()) == []
    assert_nothing_left(token)


def test_a_sigint_while_the_job_list_is_read_stops_the_call_at_once(tmp_path):
    """bash runs a SIGINT trap after a wait only when it waited for a
    foreground job, and loses a SIGINT sent to the script alone while it
    waits for a $(...): ops_job_running reads its list through a pipeline,
    so the signal still stops the call at once (#2853, PS-R-016)."""
    import signal
    import time

    script = tmp_path / "lingering.sh"
    script.write_text(LINGERING_JOB_LIST)
    process, token = start_marked(tmp_path, script, str(OPS / "lib.sh"))
    wait_for(tmp_path / "started")
    time.sleep(0.5)
    sent = time.monotonic()
    os.kill(process.pid, signal.SIGINT)
    assert process.wait(timeout=15) == 128 + signal.SIGINT
    assert time.monotonic() - sent < 5
    assert "SIGINT received; stopping a long call" in (tmp_path / "stderr").read_text()
    assert_nothing_left(token)


def test_a_call_that_ignores_term_gets_kill_after_the_grace(tmp_path):
    """Past its limit the call is recorded, sent TERM, and after the 5 s
    grace KILL, to its whole group (PS-R-013, PS-R-014, PS-R-015)."""
    import time

    ignoring = FAKE_SSH.replace(
        "remote=${@: -1}\n", 'remote=${@: -1}\ntrap "" TERM\n', 1
    )
    process, token = start_marked(
        tmp_path,
        OPS / "predeploy-check.sh",
        ssh=ignoring,
        FAKE_SSH_SLEEP="60",
        STEWARDSHIP_REMOTE_SECONDS="1",
    )
    started = time.monotonic()
    assert process.wait(timeout=30) == 3
    assert time.monotonic() - started >= 5
    stderr = (tmp_path / "stderr").read_text()
    assert "did not end within 5s of TERM; sent KILL" in stderr
    assert "timed out waiting for ssh to the host" in (tmp_path / "ops.log").read_text()
    assert_nothing_left(token)


@pytest.mark.parametrize("name", ["SIGHUP", "SIGINT", "SIGTERM", "SIGCHLD"])
def test_a_signal_ignored_at_start_is_refused(tmp_path, name):
    """It could not stop the script cleanly: refused before any call."""
    import signal

    number = getattr(signal, name)
    process, _ = start_marked(
        tmp_path,
        OPS / "predeploy-check.sh",
        preexec=lambda: signal.signal(number, signal.SIG_IGN),
    )
    assert process.wait(timeout=15) == 1
    stderr = (tmp_path / "stderr").read_text()
    assert f"{name} was ignored when predeploy-check.sh started" in stderr
    assert not (tmp_path / "ssh.calls").exists()


# ---------------------------------------------------------------------------
# merge-train.sh (#158), in a temporary repository like the release helper's.
# The scripted gh answers the train's full CI run (FAKE_RUN_STATE, and
# FAKE_ATTEMPT), and per pull request N: its base (stacked when N is in
# FAKE_STACKED, until `pr edit` retargets it), draft state (FAKE_DRAFT) and
# head (FAKE_HEAD_N); `pr merge` really merges the pinned head into the bare
# remote's main through a scratch clone, after first landing an unrelated
# commit there when N is FAKE_INTRUDE (empty, or adding FAKE_INTRUDE_PATH),
# records the merge commit in merged.N, which `pr view`'s state and
# mergeCommit report (#2659; the first such read after the merge fails when
# FAKE_READ_FAIL_ONCE is set), then lands one more empty commit on main
# when N is FAKE_AFTER (main moved on past the merge), and fails for every
# N in FAKE_MERGE_FAIL; each branch has one unfinished draft run, 90N, on its
# head. Once `pr ready` marked N ready, its listings also show the ready
# run 95N (#2451), from the listing after the first FAKE_LATE_READY_RUN
# ones, and never when FAKE_NO_READY_RUN is set; FAKE_SCAN_RUN adds another
# workflow's pull_request run 97N on the head, FAKE_DISPATCH_RUN an
# unfinished dispatched CI run 98N (merge evidence), FAKE_OTHER_HEAD_RUN a
# pull_request run 99N on another head, and FAKE_LIST_FAIL_ONCE
# fails each branch's first listing after the merge. FAKE_FORK and
# FAKE_MAIN_HEAD name a pull request from a fork, or whose head is main.
# Run 7's jobs are the passing REQUIRED_JOBS plus FAKE_RUN_STATE's failed
# job, if any.
FAKE_MERGE_GH = r"""
echo "gh $*" >>"$FAKE_DIR/gh.calls"
pr=$3
case "$*" in
    "api repos/"*/actions/runs/7/jobs*)
        IFS='|' read -r _ _ failed <<<"${FAKE_RUN_STATE:-completed|success|}"
        jobs='' n=0
        for name in REQUIRED_JOBS; do
            [ "$name" = "$failed" ] && continue
            jobs+=',{"name":"'"$name"'","conclusion":"success"}' n=$((n + 1))
        done
        if [ -n "$failed" ]; then
            jobs+=',{"name":"'"$failed"'","conclusion":"failure"}' n=$((n + 1))
        fi
        printf '{"total_count":%s,"jobs":[%s]}\n' "$n" "${jobs#,}" ;;
    "run list"*ci.yml*displayTitle*)
        IFS='|' read -r st co _ <<<"${FAKE_RUN_STATE:-completed|success|}"
        printf '[{"databaseId":7,"headSha":"%s","status":"%s",' "$FAKE_TRAIN" "$st"
        printf '"conclusion":"%s","displayTitle":"CI (jobs: all)",' "$co"
        printf '"event":"workflow_dispatch","attempt":%s}]\n' "${FAKE_ATTEMPT:-1}" ;;
    "run list"*--branch*)
        branch=$(printf '%s\n' "$@" | grep -A1 -x -- --branch | tail -n 1)
        n=${branch#pr-}
        head=$(eval "echo \"\$FAKE_HEAD_$n\"")
        # Never the snapshot a draft's ready conversion needs first.
        if { [ -e "$FAKE_DIR/ready.$n" ] || [[ " ${FAKE_DRAFT-} " != *" $n "* ]]; } &&
            [ -n "${FAKE_LIST_FAIL_ONCE-}" ] && [ ! -e "$FAKE_DIR/listfail.$n" ]; then
            touch "$FAKE_DIR/listfail.$n"
            echo "HTTP 502" >&2; exit 1
        fi
        echo "90$n in_progress pull_request $head CI"
        if [ -e "$FAKE_DIR/ready.$n" ]; then
            listed=$(($(cat "$FAKE_DIR/listed.$n" 2>/dev/null || echo 0) + 1))
            echo "$listed" >"$FAKE_DIR/listed.$n"
            if [ -n "${FAKE_SCAN_RUN-}" ]; then
                echo "97$n in_progress pull_request $head Code scanning"
            fi
            if [ -n "${FAKE_DISPATCH_RUN-}" ]; then
                echo "98$n in_progress workflow_dispatch $head CI"
            fi
            if [ -n "${FAKE_OTHER_HEAD_RUN-}" ]; then
                echo "99$n in_progress pull_request ${head//?/0} CI"
            fi
            if [ -z "${FAKE_NO_READY_RUN-}" ] &&
                [ "$listed" -gt "${FAKE_LATE_READY_RUN:-0}" ]; then
                echo "95$n in_progress pull_request $head CI"
            fi
        fi ;;
    "run cancel"*) ;;
    "pr view"*baseRefName*)
        if [[ " ${FAKE_STACKED-} " == *" $pr "* ]] &&
            [ ! -e "$FAKE_DIR/edited.$pr" ]; then
            echo "pr-$((pr - 1))"
        else
            echo main
        fi ;;
    "pr edit"*) touch "$FAKE_DIR/edited.$pr" ;;
    "pr view"*headRefName,isCrossRepository*)
        head=pr-$pr fork=false
        if [ "${FAKE_MAIN_HEAD-}" = "$pr" ]; then head=main; fi
        if [ "${FAKE_FORK-}" = "$pr" ]; then fork=true; fi
        echo "$head $fork" ;;
    "pr view"*isDraft*)
        if [[ " ${FAKE_DRAFT-} " == *" $pr "* ]] && [ ! -e "$FAKE_DIR/ready.$pr" ]; then
            echo true
        else
            echo false
        fi ;;
    "pr ready"*) touch "$FAKE_DIR/ready.$pr" ;;
    "pr view"*state,mergeCommit*)
        if [ -s "$FAKE_DIR/merged.$pr" ] && [ -n "${FAKE_READ_FAIL_ONCE-}" ] &&
            [ ! -e "$FAKE_DIR/readfail.$pr" ]; then
            touch "$FAKE_DIR/readfail.$pr"
            echo "HTTP 502" >&2; exit 1
        fi
        if [ -s "$FAKE_DIR/merged.$pr" ]; then
            echo "MERGED $(cat "$FAKE_DIR/merged.$pr")"
        else
            echo "OPEN -"
        fi ;;
    "pr view"*headRefOid*) eval "echo \"\$FAKE_HEAD_$pr\"" ;;
    "pr view"*mergeStateStatus*)
        echo '{"mergeable":"MERGEABLE","mergeStateStatus":"BLOCKED"}' ;;
    "pr merge"*)
        if [[ " ${FAKE_MERGE_FAIL-} " == *" $pr "* ]]; then
            echo "Pull request is not mergeable" >&2; exit 1
        fi
        sha=$(printf '%s\n' "$@" | grep -A1 -x -- --match-head-commit | tail -n 1)
        clone=$FAKE_DIR/clone
        [ -d "$clone" ] || git clone -q "$FAKE_REMOTE" "$clone"
        git -C "$clone" fetch -q origin
        git -C "$clone" checkout -q -B main origin/main
        if [ "${FAKE_INTRUDE-}" = "$pr" ]; then
            if [ -n "${FAKE_INTRUDE_PATH-}" ]; then
                mkdir -p "$clone/$(dirname "$FAKE_INTRUDE_PATH")"
                echo "someone else's" >"$clone/$FAKE_INTRUDE_PATH"
                git -C "$clone" add -A
            fi
            git -C "$clone" commit -q --allow-empty -m "someone else"
        fi
        git -C "$clone" fetch -q origin "$sha"
        # GitHub's own message, never the train's "Merge #N": the same
        # parents, tree, author and second would otherwise make this the
        # train's own merge commit.
        git -C "$clone" merge -q --no-ff -m "Merge pull request #$pr" "$sha"
        git -C "$clone" push -q origin main
        git -C "$clone" rev-parse HEAD >"$FAKE_DIR/merged.$pr"
        if [ "${FAKE_AFTER-}" = "$pr" ]; then
            git -C "$clone" commit -q --allow-empty -m "someone after"
            git -C "$clone" push -q origin main
        fi ;;
    *) echo "unexpected gh $*" >&2; exit 9 ;;
esac
""".replace("REQUIRED_JOBS", REQUIRED_JOBS)


def train_repo(tmp_path, extra=False):
    """main, two stacked PR branches, and a train merging both in order.

    With extra, the train also holds a commit no pull request carries, so
    merging the pull requests cannot reproduce its tree.
    """
    if shutil.which("git") is None:
        pytest.skip("git is not installed")
    work, remote = tmp_path / "work", tmp_path / "remote.git"
    git("init", "-q", "--bare", "-b", "main", str(remote), cwd=tmp_path)
    git("init", "-q", "-b", "main", str(work), cwd=tmp_path)
    ops = work / "tools" / "stewardship-ops"
    ops.mkdir(parents=True)
    for name in ("merge-train.sh", "lib.sh", "ssh-kex.sh", "release_evidence.py"):
        shutil.copy(OPS / name, ops / name)
    on_test_clock(ops / "lib.sh")
    # release_evidence.py loads the shared release tag rule and #2207's
    # classifier from tools/.
    shutil.copy(OPS.parent / "release_tags.py", ops.parent / "release_tags.py")
    (ops.parent / "ci").mkdir()
    shutil.copy(OPS.parent / "ci" / "affected.py", ops.parent / "ci" / "affected.py")
    git("add", "-A", cwd=work)
    git("commit", "-q", "-m", "base", cwd=work)
    git("remote", "add", "origin", GITHUB_URL, cwd=work)
    git("config", f"url.{remote}.insteadOf", GITHUB_URL, cwd=work)
    heads = {}
    for n in (1, 2):
        git("checkout", "-q", "-b", f"pr-{n}", cwd=work)
        (work / f"change{n}.txt").write_text(f"{n}\n")
        git("add", "-A", cwd=work)
        git("commit", "-q", "-m", f"change {n}", cwd=work)
        heads[n] = git("rev-parse", "HEAD", cwd=work)
    git("checkout", "-q", "-b", "train", "main", cwd=work)
    for n in (1, 2):
        git("merge", "-q", "--no-ff", "-m", f"Merge #{n}", f"pr-{n}", cwd=work)
    if extra:
        (work / "extra.txt").write_text("not in any pull request\n")
        git("add", "-A", cwd=work)
        git("commit", "-q", "-m", "train-only fix", cwd=work)
    git("checkout", "-q", "main", cwd=work)
    git("push", "-q", "origin", "main", "pr-1", "pr-2", "train", cwd=work)
    return work, remote, heads, git("rev-parse", "train", cwd=work)


def run_merge_train(tmp_path, work, *args, **env):
    """Run the copied merge-train.sh; return (result, gh calls)."""
    import sys

    bin_dir = tmp_path / "bin"
    executable_stub(bin_dir, "gh", FAKE_MERGE_GH)
    result = subprocess.run(
        ["bash", str(work / "tools" / "stewardship-ops" / "merge-train.sh"), *args],
        # env may replace any of these, STEWARDSHIP_PYTHON included.
        env=clean_env(
            tmp_path,
            bin_dir,
            **{
                "FAKE_DIR": str(tmp_path),
                "FAKE_REMOTE": str(work.parent / "remote.git"),
                "STEWARDSHIP_PYTHON": sys.executable,
                "STEWARDSHIP_MERGE_TRIES": "2",
                # No real pause between merge attempts: the copied lib.sh
                # is on the test clock.
                "STEWARDSHIP_POLL_SECONDS": "1",
                "STEWARDSHIP_READY_RUN_TRIES": "2",
                **GIT_ENV,
                **env,
            },
        ),
        capture_output=True,
        text=True,
        timeout=60,
    )
    return result, lines(tmp_path / "gh.calls")


def train_env(heads, train, **extra):
    """The scripted gh's view of a train's pull requests."""
    return {
        "FAKE_TRAIN": train,
        "FAKE_HEAD_1": heads[1],
        "FAKE_HEAD_2": heads[2],
        **extra,
    }


def test_merge_train_merges_in_order_and_proves_the_tree(tmp_path):
    """Stacked and draft PRs merge in order; main ends on the train's tree.

    Each pull request's unfinished runs are cancelled, but no push to main:
    main-tree-evidence is main's check.
    """
    work, remote, heads, train = train_repo(tmp_path)
    result, calls = run_merge_train(
        tmp_path,
        work,
        "origin/train",
        f"1:{heads[1][:9]}",
        f"2:{heads[2]}",
        **train_env(heads, train, FAKE_STACKED="2", FAKE_DRAFT="2"),
    )
    assert result.returncode == 0, result.stdout + result.stderr
    out = result.stdout
    assert "evidence: full CI run 7 on " + train in out
    assert "RERUN" not in out
    assert out.index("merged #1") < out.index("merged #2") < out.index("TREE-EQUAL")
    assert git("rev-parse", "main^{tree}", cwd=remote) == git(
        "rev-parse", "train^{tree}", cwd=remote
    )
    # The release commit is #2's own merge commit, as GitHub recorded it.
    merged = (tmp_path / "merged.2").read_text().strip()
    assert out.endswith(f"RELEASE-COMMIT {merged}\n")
    assert f"merged #2 as {merged}" in out
    merges = [c for c in calls if c.startswith("gh pr merge")]
    assert merges == [
        f"gh pr merge {n} --repo epiphany40223/parishkit --admin --merge "
        f"--match-head-commit {heads[n]}"
        for n in (1, 2)
    ]
    assert "gh pr edit 2 --repo epiphany40223/parishkit --base main" in calls
    assert "gh pr ready 2 --repo epiphany40223/parishkit" in calls
    assert not [c for c in calls if c.startswith(("gh pr edit 1", "gh pr ready 1"))]
    cancels = [c for c in calls if c.startswith("gh run cancel")]
    # #2's ready conversion started run 952, which is cancelled too (#2451).
    assert cancels == [
        f"gh run cancel {run} --repo epiphany40223/parishkit" for run in (901, 902, 952)
    ]
    assert not [c for c in calls if "--branch main" in c]


@pytest.mark.parametrize(
    ("extra", "cancelled", "gave_up"),
    [
        # GitHub creates the ready run only after the first listing.
        ({"FAKE_LATE_READY_RUN": "1"}, [902, 952], False),
        # It never appears: the bounded wait gives up, logged, and moves on.
        ({"FAKE_NO_READY_RUN": "1"}, [902], True),
        # Another workflow's new pull_request run is neither cancelled nor
        # the ready run, so the wait goes on.
        ({"FAKE_NO_READY_RUN": "1", "FAKE_SCAN_RUN": "1"}, [902], True),
        # A dispatched CI run on the branch (merge evidence) is never
        # cancelled.
        ({"FAKE_DISPATCH_RUN": "1"}, [902, 952], False),
        # Nor is a pull_request run on another head (a fork's same-named
        # branch).
        ({"FAKE_OTHER_HEAD_RUN": "1"}, [902, 952], False),
        # A failed listing after the merge is logged and retried.
        ({"FAKE_LIST_FAIL_ONCE": "1"}, [902, 952], False),
        # So is one for a pull request that was already ready.
        ({"FAKE_LIST_FAIL_ONCE": "1", "FAKE_DRAFT": ""}, [902], False),
    ],
)
def test_merge_train_waits_for_the_ready_run_to_cancel(
    tmp_path, extra, cancelled, gave_up
):
    """A ready conversion's run is cancelled even when GitHub creates it late.

    The draft's own run on the same head does not count as the ready run, so
    the train keeps listing, within its attempt limit, until a new one shows.
    Each run is cancelled once, however many listings still show it.
    """
    work, remote, heads, train = train_repo(tmp_path)
    result, calls = run_merge_train(
        tmp_path,
        work,
        "origin/train",
        f"1:{heads[1]}",
        f"2:{heads[2]}",
        **train_env(heads, train, **{"FAKE_DRAFT": "2", **extra}),
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "TREE-EQUAL" in result.stdout
    cancels = [c for c in calls if c.startswith("gh run cancel 9") and "901" not in c]
    assert cancels == [
        f"gh run cancel {run} --repo epiphany40223/parishkit" for run in cancelled
    ]
    message = "gave up waiting for #2's ready run to cancel: limit 2 listings"
    assert (message in result.stderr) is gave_up
    failed = "could not list #2's runs to cancel (listing 1 of 2)"
    assert (failed in result.stderr) is ("FAKE_LIST_FAIL_ONCE" in extra)
    # A pull request the train did not mark ready is listed once, or twice
    # when that first listing failed.
    listings = [c for c in calls if c.startswith("gh run list") and "pr-1" in c]
    assert len(listings) == (2 if "FAKE_LIST_FAIL_ONCE" in extra else 1)


@pytest.mark.parametrize(
    ("extra", "needle"),
    [
        ({"FAKE_FORK": "2"}, "#2 comes from a fork"),
        ({"FAKE_MAIN_HEAD": "2"}, "#2's head branch is 'main'"),
    ],
)
def test_merge_train_refuses_a_fork_or_main_head_before_merging(
    tmp_path, extra, needle
):
    """A branch that is not the pull request's own is refused up front.

    Step 5 lists runs by branch name, so it could cancel main's push run or
    another branch's runs; the refusal comes before #1 merges.
    """
    work, remote, heads, train = train_repo(tmp_path)
    result, calls = run_merge_train(
        tmp_path,
        work,
        "origin/train",
        f"1:{heads[1]}",
        f"2:{heads[2]}",
        **train_env(heads, train, **extra),
    )
    assert result.returncode == 1, result.stdout + result.stderr
    assert needle in result.stderr
    assert not [
        c
        for c in calls
        if c.startswith(("gh pr merge", "gh pr ready", "gh run cancel"))
        or "--branch" in c
    ]


def test_merge_train_names_the_ci_workflow_it_waits_for():
    """merge-train.sh recognizes the ready run by ci.yml's workflow name.

    Renaming the workflow without the script would make every readied pull
    request wait out the whole bound and never cancel its run (#2451).
    """
    workflow = (ROOT / ".github/workflows/ci.yml").read_text()
    assert workflow.startswith("name: CI\n")
    assert '[ "$run_workflow" = CI ]' in (OPS / "merge-train.sh").read_text()


def test_merge_train_names_a_re_run_evidence_run(tmp_path):
    """A train run that passed after a re-run is named for the train record."""
    work, _, heads, train = train_repo(tmp_path)
    result, _ = run_merge_train(
        tmp_path,
        work,
        train,
        f"1:{heads[1]}",
        f"2:{heads[2]}",
        **train_env(heads, train, FAKE_ATTEMPT="2"),
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "RERUN: full CI run 7 passed on attempt 2" in result.stdout


@pytest.mark.parametrize(
    "state,needle",
    [
        ("completed|failure|", "(completed/failure), not a completed success"),
        (
            "completed|failure|stewardship-operational",
            "(completed/failure), not a completed success",
        ),
        ("in_progress||", "(in_progress/-), not a completed success"),
    ],
)
def test_merge_train_refuses_a_train_without_a_passing_run(tmp_path, state, needle):
    """Nothing merges unless the train's full run completed successfully."""
    work, _, heads, train = train_repo(tmp_path)
    result, calls = run_merge_train(
        tmp_path,
        work,
        train,
        f"1:{heads[1]}",
        f"2:{heads[2]}",
        **train_env(heads, train, FAKE_RUN_STATE=state),
    )
    assert result.returncode == 1
    assert needle in result.stderr
    # Only step 1's read of which pull requests have merged.
    assert not [c for c in calls if c.startswith("gh pr") and "mergeCommit" not in c]


def test_merge_train_refuses_a_run_where_only_syncs_jobs_failed(tmp_path):
    """Landing on main needs every product's jobs green (#2208, --product all).

    A release forgives another product's red jobs; main's health does not,
    so the run's own conclusion decides and its jobs are never read.
    """
    work, _, heads, train = train_repo(tmp_path)
    result, calls = run_merge_train(
        tmp_path,
        work,
        train,
        f"1:{heads[1]}",
        f"2:{heads[2]}",
        **train_env(heads, train, FAKE_RUN_STATE="completed|failure|sync-tests"),
    )
    assert result.returncode == 1, result.stdout + result.stderr
    assert "(completed/failure), not a completed success" in result.stderr
    assert not [
        c
        for c in calls
        if (c.startswith("gh pr") and "mergeCommit" not in c) or "/jobs" in c
    ]


def test_merge_train_refuses_bad_arguments_before_gh(tmp_path):
    """Usage errors exit 2; a malformed PR:SHA is refused before gh."""
    work, _, heads, train = train_repo(tmp_path)
    for n, (args, code, needle) in enumerate(
        (
            ((train,), 2, "usage:"),
            ((train, "1"), 1, "must be PR:SHA"),
            ((train, f"x:{heads[1]}"), 1, "must be PR:SHA"),
            (("no-such-ref", f"1:{heads[1]}"), 1, "is not a commit"),
            ((train, f"1:{heads[2]}", f"2:{'1' * 40}"), 1, "is not in the train"),
        )
    ):
        result, calls = run_merge_train(tmp_path / str(n), work, *args)
        assert result.returncode == code, args
        assert needle in result.stderr, args
        assert calls == [], args
    # Every count and pause is bounded below and above (#2671 B1, PS-R-012).
    for name, value in (
        ("STEWARDSHIP_MERGE_TRIES", "0"),
        ("STEWARDSHIP_MERGE_TRIES", "101"),
        ("STEWARDSHIP_POLL_SECONDS", "0"),
        ("STEWARDSHIP_READY_RUN_TRIES", "0"),
        ("STEWARDSHIP_READY_RUN_TRIES", "101"),
        ("STEWARDSHIP_GH_SECONDS", "0"),
        ("STEWARDSHIP_GH_SECONDS", "3601"),
    ):
        place = tmp_path / f"{name}-{value}"
        result, calls = run_merge_train(
            place, work, train, f"1:{heads[1]}", **{name: value}
        )
        assert result.returncode == 1 and name in result.stderr, (name, value)
        assert calls == [], (name, value)


# Paths a commit that is not the train's may change (#2659): the release
# evidence rule tolerates docs-safe and Sync's own paths, never Stewardship's
# or shared ones.
TOLERATED = ["src/parishkit/sync/intruder.py", "docs/guides/intruder.md"]
UNTOLERATED = ["src/parishkit/stewardship/intruder.py", "tools/intruder.sh"]


def land_on_main(work, path=None):
    """Push a commit that is not the train's to main: empty, or adding path."""
    if path:
        (work / path).parent.mkdir(parents=True, exist_ok=True)
        (work / path).write_text("someone else's\n")
        git("add", "-A", cwd=work)
    git("commit", "-q", "--allow-empty", "-m", "someone else", cwd=work)
    git("push", "-q", "origin", "main", cwd=work)


@pytest.mark.parametrize("path", [None, *TOLERATED])
def test_merge_train_tolerates_what_main_gained_before_it(tmp_path, path):
    """main moved since the train was built, but only where the rule allows.

    The train merges onto the moved main, and its last merge commit is the
    release commit: the train's run covers it (#2659).
    """
    work, remote, heads, train = train_repo(tmp_path)
    land_on_main(work, path)
    result, _ = run_merge_train(
        tmp_path,
        work,
        train,
        f"1:{heads[1]}",
        f"2:{heads[2]}",
        **train_env(heads, train),
    )
    assert result.returncode == 0, result.stdout + result.stderr
    merged = (tmp_path / "merged.2").read_text().strip()
    verdict = "TREE-EQUAL" if path is None else "TREE-COVERED"
    assert f"{verdict}: #2's merge commit {merged}" in result.stdout
    assert result.stdout.endswith(f"RELEASE-COMMIT {merged}\n")
    assert git("rev-parse", "main", cwd=remote) == merged


@pytest.mark.parametrize("path", UNTOLERATED)
def test_merge_train_refuses_what_main_gained_before_it(tmp_path, path):
    """A Stewardship or shared change on main since the train's base refuses.

    The train's run would not cover what it released, so nothing merges.
    """
    work, _, heads, train = train_repo(tmp_path)
    land_on_main(work, path)
    result, calls = run_merge_train(
        tmp_path,
        work,
        train,
        f"1:{heads[1]}",
        f"2:{heads[2]}",
        **train_env(heads, train),
    )
    assert result.returncode == 1, result.stdout + result.stderr
    assert "FOREIGN-CHANGE: the commits on main from " in result.stdout
    assert "rebuild the train on main" in result.stdout
    assert path in result.stderr
    assert "RELEASE-COMMIT" not in result.stdout
    assert not [c for c in calls if c.startswith("gh pr") and "mergeCommit" not in c]


def test_merge_train_refuses_a_head_that_moved(tmp_path):
    """A PR whose head is no longer the tested one is left untouched."""
    work, _, heads, train = train_repo(tmp_path)
    env = train_env(heads, train, FAKE_STACKED="2", FAKE_DRAFT="2")
    env["FAKE_HEAD_2"] = "f" * 40
    result, calls = run_merge_train(
        tmp_path, work, train, f"1:{heads[1]}", f"2:{heads[2]}", **env
    )
    assert result.returncode == 1
    assert f"#2's head is now {'f' * 40}, not the tested {heads[2]}" in result.stderr
    assert [c for c in calls if c.startswith("gh pr merge")] == [
        f"gh pr merge 1 --repo epiphany40223/parishkit --admin --merge "
        f"--match-head-commit {heads[1]}"
    ]
    # Checked before it is retargeted or marked ready.
    assert not [c for c in calls if c.startswith(("gh pr edit", "gh pr ready"))]


@pytest.mark.parametrize("intrude", ["1", "2"])
@pytest.mark.parametrize("path", [None, *TOLERATED])
def test_merge_train_tolerates_a_foreign_commit_mid_train(tmp_path, intrude, path):
    """A Sync-only or docs-only commit landing between merges is tolerated.

    GitHub's merge commit then has the moved main as its first parent; the
    release commit is still the train's last merge, read from the pull
    request, not main's head (#2659).
    """
    work, remote, heads, train = train_repo(tmp_path)
    extra = {"FAKE_INTRUDE_PATH": path} if path else {}
    result, _ = run_merge_train(
        tmp_path,
        work,
        train,
        f"1:{heads[1]}",
        f"2:{heads[2]}",
        **train_env(heads, train, FAKE_INTRUDE=intrude, **extra),
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "MAIN-MOVED" not in result.stdout
    merged = (tmp_path / "merged.2").read_text().strip()
    verdict = "TREE-EQUAL" if path is None else "TREE-COVERED"
    assert f"{verdict}: #2's merge commit {merged}" in result.stdout
    assert result.stdout.endswith(f"RELEASE-COMMIT {merged}\n")
    # The foreign commit is on main's history, inside the release commit.
    assert git("rev-list", "--count", f"{train}..{merged}", cwd=remote) == "3"


@pytest.mark.parametrize("intrude", ["1", "2"])
@pytest.mark.parametrize("path", UNTOLERATED)
def test_merge_train_refuses_a_foreign_stewardship_commit_mid_train(
    tmp_path, intrude, path
):
    """A Stewardship or shared commit landing mid-train stops it.

    One landing before #1's merge is found before #2 merges (FOREIGN-CHANGE);
    one landing just before the last merge leaves a release commit the
    train's run does not cover (TREE-DIFFERS). Neither names a release
    commit.
    """
    work, _, heads, train = train_repo(tmp_path)
    result, calls = run_merge_train(
        tmp_path,
        work,
        train,
        f"1:{heads[1]}",
        f"2:{heads[2]}",
        **train_env(heads, train, FAKE_INTRUDE=intrude, FAKE_INTRUDE_PATH=path),
    )
    assert result.returncode == 1, result.stdout + result.stderr
    assert path in result.stderr
    assert "RELEASE-COMMIT" not in result.stdout
    if intrude == "1":
        assert "merged #1" in result.stdout
        assert "FOREIGN-CHANGE: the commits on main from " in result.stdout
        assert "not this train's" in result.stdout
        assert not [c for c in calls if c.startswith("gh pr merge 2")]
    else:
        assert "merged #2" in result.stdout
        assert "TREE-DIFFERS: #2's merge commit " in result.stdout


def test_merge_train_fails_when_the_tree_differs(tmp_path):
    """TREE-DIFFERS is a failure, not a note (#158)."""
    work, _, heads, train = train_repo(tmp_path, extra=True)
    result, _ = run_merge_train(
        tmp_path,
        work,
        train,
        f"1:{heads[1]}",
        f"2:{heads[2]}",
        **train_env(heads, train),
    )
    assert result.returncode == 1
    assert "merged #2" in result.stdout
    assert "TREE-DIFFERS: #2's merge commit " in result.stdout
    assert "extra.txt" in result.stderr
    assert "TREE-EQUAL" not in result.stdout
    assert "RELEASE-COMMIT" not in result.stdout


def test_merge_train_gives_up_after_its_merge_attempts(tmp_path):
    """A PR that will not merge stops the train, saying how long it tried."""
    work, _, heads, train = train_repo(tmp_path)
    result, calls = run_merge_train(
        tmp_path,
        work,
        train,
        f"1:{heads[1]}",
        f"2:{heads[2]}",
        **train_env(heads, train, FAKE_MERGE_FAIL="1"),
    )
    assert result.returncode == 1
    assert "gave up merging #1: limit 2 attempts, elapsed " in result.stderr
    assert "Could not merge #1" in result.stderr
    assert len([c for c in calls if c.startswith("gh pr merge 1")]) == 2
    assert not [c for c in calls if c.startswith("gh pr merge 2")]


def test_merge_train_resumes_a_train_that_stopped_partway(tmp_path):
    """A re-run with the same arguments skips the PRs already merged."""
    work, remote, heads, train = train_repo(tmp_path)
    args = (train, f"1:{heads[1]}", f"2:{heads[2]}")
    first, _ = run_merge_train(
        tmp_path, work, *args, **train_env(heads, train, FAKE_MERGE_FAIL="2")
    )
    assert first.returncode == 1 and "merged #1" in first.stdout
    (tmp_path / "gh.calls").unlink()
    second, calls = run_merge_train(tmp_path, work, *args, **train_env(heads, train))
    assert second.returncode == 0, second.stdout + second.stderr
    assert "already merged #1" in second.stdout
    assert "TREE-EQUAL" in second.stdout
    assert [c for c in calls if c.startswith("gh pr merge")] == [
        f"gh pr merge 2 --repo epiphany40223/parishkit --admin --merge "
        f"--match-head-commit {heads[2]}"
    ]
    assert git("rev-parse", "main^{tree}", cwd=remote) == git(
        "rev-parse", "train^{tree}", cwd=remote
    )
    # Fully merged: a third run only proves the tree again. What landed on
    # main after the last merge, even a Stewardship change, is not
    # released, so it does not matter (#2659).
    merged = (tmp_path / "merged.2").read_text().strip()
    git("pull", "-q", "--ff-only", "origin", "main", cwd=work)
    land_on_main(work, UNTOLERATED[0])
    (tmp_path / "gh.calls").unlink()
    third, calls = run_merge_train(tmp_path, work, *args, **train_env(heads, train))
    assert third.returncode == 0, third.stdout + third.stderr
    assert "already merged #2" in third.stdout and "TREE-EQUAL" in third.stdout
    assert third.stdout.endswith(f"RELEASE-COMMIT {merged}\n")
    assert not [c for c in calls if c.startswith("gh pr") and "mergeCommit" not in c]


def test_merge_train_refuses_to_resume_out_of_order(tmp_path):
    """A listed pull request merged out of train order is not a resumable prefix."""
    work, _, heads, train = train_repo(tmp_path)
    git("merge", "-q", "--no-ff", "-m", "Merge #2 alone", heads[2], cwd=work)
    git("push", "-q", "origin", "main", cwd=work)
    (tmp_path / "merged.2").write_text(git("rev-parse", "HEAD", cwd=work) + "\n")
    result, calls = run_merge_train(
        tmp_path,
        work,
        train,
        f"1:{heads[1]}",
        f"2:{heads[2]}",
        **train_env(heads, train),
    )
    assert result.returncode == 1
    assert "#2 has merged, but #1 before it in the train has not" in result.stderr
    assert not [c for c in calls if "mergeCommit" not in c]


def test_merge_train_refuses_a_merge_commit_that_is_not_the_tested_head(tmp_path):
    """GitHub's record of a merged pull request must name its tested head."""
    work, _, heads, train = train_repo(tmp_path)
    # #1's recorded merge commit merged something else (here #2's head).
    git("merge", "-q", "--no-ff", "-m", "Merge #1", heads[2], cwd=work)
    git("push", "-q", "origin", "main", cwd=work)
    (tmp_path / "merged.1").write_text(git("rev-parse", "HEAD", cwd=work) + "\n")
    result, calls = run_merge_train(
        tmp_path,
        work,
        train,
        f"1:{heads[1]}",
        f"2:{heads[2]}",
        **train_env(heads, train),
    )
    assert result.returncode == 1
    assert f"is not a merge of its tested head {heads[1]}" in result.stderr
    assert not [c for c in calls if c.startswith("gh pr merge")]
    # Nor may it be a commit that main's history lacks.
    (tmp_path / "merged.1").write_text("1" * 40 + "\n")
    result, _ = run_merge_train(
        tmp_path,
        work,
        train,
        f"1:{heads[1]}",
        f"2:{heads[2]}",
        **train_env(heads, train),
    )
    assert result.returncode == 1
    assert "is not in main's history" in result.stderr


@pytest.mark.parametrize("after", ["1", "2"])
def test_merge_train_reads_the_merge_commit_after_main_moved_on(tmp_path, after):
    """Each merge commit is the pull request's own, not main's moved head.

    A commit lands on main right after a merge, before the script reads it;
    the release commit is still #2's merge commit (#2659).
    """
    work, remote, heads, train = train_repo(tmp_path)
    result, _ = run_merge_train(
        tmp_path,
        work,
        train,
        f"1:{heads[1]}",
        f"2:{heads[2]}",
        **train_env(heads, train, FAKE_AFTER=after),
    )
    assert result.returncode == 0, result.stdout + result.stderr
    for n in (1, 2):
        merged = (tmp_path / f"merged.{n}").read_text().strip()
        assert f"merged #{n} as {merged}" in result.stdout
    assert result.stdout.endswith(f"RELEASE-COMMIT {merged}\n")
    if after == "2":
        # main has moved past the release commit.
        assert git("rev-parse", "main", cwd=remote) != merged
    else:
        # main moved between the merges: #2 merged onto the later commit.
        first = (tmp_path / "merged.1").read_text().strip()
        assert git("rev-parse", f"{merged}^1", cwd=remote) != first


def test_merge_train_re_reads_a_merge_commit_after_a_failed_read(tmp_path):
    """The merge has landed, so a failed read of it is logged and read again."""
    work, _, heads, train = train_repo(tmp_path)
    result, _ = run_merge_train(
        tmp_path,
        work,
        train,
        f"1:{heads[1]}",
        f"2:{heads[2]}",
        **train_env(heads, train, FAKE_READ_FAIL_ONCE="1"),
    )
    assert result.returncode == 0, result.stdout + result.stderr
    for n in (1, 2):
        assert f"could not read #{n}'s merge commit (read 1 of 2)" in result.stderr
    merged = (tmp_path / "merged.2").read_text().strip()
    assert result.stdout.endswith(f"RELEASE-COMMIT {merged}\n")


def test_merge_train_refuses_a_merge_off_mains_first_parent_history(tmp_path):
    """A recorded merge commit must sit on main's first-parent chain, in order.

    Here #1's merge commit reached main only inside another merge, so main's
    history holds it but the train's order on main cannot be read from it.
    """
    work, _, heads, train = train_repo(tmp_path)
    git("checkout", "-q", "-b", "side", "main", cwd=work)
    git("merge", "-q", "--no-ff", "-m", "Merge pull request #1", heads[1], cwd=work)
    inner = git("rev-parse", "HEAD", cwd=work)
    git("checkout", "-q", "main", cwd=work)
    git("merge", "-q", "--no-ff", "-m", "Merge side", "side", cwd=work)
    git("push", "-q", "origin", "main", cwd=work)
    (tmp_path / "merged.1").write_text(inner + "\n")
    result, calls = run_merge_train(
        tmp_path,
        work,
        train,
        f"1:{heads[1]}",
        f"2:{heads[2]}",
        **train_env(heads, train),
    )
    assert result.returncode == 1, result.stdout + result.stderr
    assert f"does not hold #1's merge commit {inner} after the train's" in (
        result.stderr
    )
    assert "FOREIGN-CHANGE" not in result.stdout
    assert not [c for c in calls if c.startswith("gh pr merge")]


def covers_stub(tmp_path, command, status):
    """A STEWARDSHIP_PYTHON whose release_evidence.py command exits with status.

    Past a limit (status 3) release_evidence.py says so on stderr itself, and
    the stub does the same. It runs every other command on the real
    interpreter.
    """
    import sys

    stub = tmp_path / "stub-bin"
    executable_stub(
        stub,
        "python",
        f'if [ "${{2-}}" = {command} ]; then\n'
        f"    [ {status} != 3 ] || echo 'release_evidence: timed out: git"
        " diff-tree (limit 120 s, elapsed 121 s)' >&2\n"
        f"    exit {status}\n"
        "fi\n"
        f'exec "{sys.executable}" "$@"',
    )
    return str(stub / "python")


@pytest.mark.parametrize(
    ("command", "foreign", "what"),
    [
        ("select", False, "release evidence lookup for the train"),
        ("covers", True, "covers of main from "),
        ("covers", False, "covers of #2's merge commit "),
    ],
)
def test_merge_train_records_a_release_evidence_timeout(
    tmp_path, command, foreign, what
):
    """A release_evidence.py call past its limit is recorded and exits 3.

    The lookup before anything merges, the judging of a foreign commit and
    the final tree check each write the ops-log record: what, the limit and
    the time taken.
    """
    work, _, heads, train = train_repo(tmp_path)
    if foreign:
        land_on_main(work)
    result, calls = run_merge_train(
        tmp_path,
        work,
        train,
        f"1:{heads[1]}",
        f"2:{heads[2]}",
        **train_env(heads, train, STEWARDSHIP_PYTHON=covers_stub(tmp_path, command, 3)),
    )
    assert result.returncode == 3, result.stdout + result.stderr
    record = (tmp_path / "ops.log").read_text()
    assert what in record
    assert "limit its own limit, elapsed " in record
    assert "RELEASE-COMMIT" not in result.stdout
    merged = [c for c in calls if c.startswith("gh pr merge")]
    assert len(merged) == (2 if command == "covers" and not foreign else 0)


def stopping_stub(tmp_path, command, ends):
    """A STEWARDSHIP_PYTHON whose first release_evidence.py command reports a
    call stopped at its limit, as the real one does, and then exits 3 (ends
    set) or runs the real command. Everything else runs the real one."""
    import sys

    stub, once = tmp_path / "stub-bin", shlex.quote(str(tmp_path / "once"))
    executable_stub(
        stub,
        "python",
        f'if [ "${{2-}}" = {command} ] && [ ! -e {once} ]; then\n'
        f"    : >{once}\n"
        f"    echo 'release_evidence: timed out: {STOPPED_CALL}' >&2\n"
        f"    echo '{STOPPED_CALL}' >>\"$RELEASE_EVIDENCE_STOPPED\"\n"
        f"    {'exit 3' if ends else ':'}\n"
        "fi\n"
        f'exec "{sys.executable}" "$@"',
    )
    return str(stub / "python")


STOPPED_CALL = "git fetch of a commit (limit 30 s, elapsed 30 s)"


@pytest.mark.parametrize("gave_up", [False, True], ids=["recovered", "gave up"])
@pytest.mark.parametrize(
    ("script", "command", "foreign", "what"),
    [
        ("release.sh", "release-order", False, "the release-order check"),
        ("release.sh", "select", False, "the release evidence lookup"),
        ("merge-train.sh", "select", False, "the release evidence lookup"),
        ("merge-train.sh", "covers", True, "release_evidence.py covers"),
        ("merge-train.sh", "covers", False, "release_evidence.py covers"),
    ],
)
def test_a_call_the_lookup_stopped_is_recorded(
    tmp_path, script, command, foreign, what, gave_up
):
    """Every lookup of release.sh and merge-train.sh: a call it stopped is in
    the log, also when it recovered; its own line still reaches stderr, and
    the script ends as the lookup does (PS-R-014, #3478). The real covers and
    release-order always give up at a limit; here they go on too, only to
    show that each caller records."""
    env = {"STEWARDSHIP_PYTHON": stopping_stub(tmp_path, command, gave_up)}
    if script == "release.sh":
        work, _, main, pull = release_repo(tmp_path)
        env |= {"FAKE_HEAD": main, "FAKE_PULL": f"41 {pull}", "FAKE_RELEASE_RUN": "99"}
        result, _ = run_release(tmp_path, work, "--yes", "1.2.3", **env)
        done = IMAGE + "\n"
    else:
        work, _, heads, train = train_repo(tmp_path)
        if foreign:
            land_on_main(work)
        prs = (f"1:{heads[1]}", f"2:{heads[2]}")
        env = train_env(heads, train, **env)
        result, _ = run_merge_train(tmp_path, work, train, *prs, **env)
        merged = tmp_path / "merged.2"
        done = f"RELEASE-COMMIT {merged.read_text()}" if merged.exists() else "merged"
    assert result.returncode == (3 if gave_up else 0), result.stdout + result.stderr
    assert result.stdout.endswith(done) is not gave_up
    assert STOPPED_CALL not in result.stdout
    own = f"release_evidence: timed out: {STOPPED_CALL}"
    assert result.stderr.splitlines().count(own) == 1
    outcome = "which gave up" if gave_up else "which went on"
    record = f" {script}: timed out in {what}, {outcome}: {STOPPED_CALL}"
    said = [line for line in result.stderr.splitlines() if line.endswith(record)]
    kept = lines(tmp_path / "ops.log")
    assert len(said) == 1 and kept[:1] == said
    # Giving up is also the script's own timeout, as before.
    assert len(kept) == (2 if gave_up else 1)


@pytest.mark.parametrize("foreign", [True, False])
def test_merge_train_tells_a_failed_comparison_from_a_foreign_change(tmp_path, foreign):
    """covers' "cannot compare" is a refusal, never FOREIGN-CHANGE or TREE-DIFFERS."""
    work, _, heads, train = train_repo(tmp_path)
    if foreign:
        land_on_main(work)
    stub = covers_stub(tmp_path, "covers", 4)
    result, _ = run_merge_train(
        tmp_path,
        work,
        train,
        f"1:{heads[1]}",
        f"2:{heads[2]}",
        **train_env(heads, train, STEWARDSHIP_PYTHON=stub),
    )
    assert result.returncode == 1, result.stdout + result.stderr
    assert "Could not compare " in result.stderr and "(named above, exit 4)" in (
        result.stderr
    )
    assert "FOREIGN-CHANGE" not in result.stdout
    assert "TREE-DIFFERS" not in result.stdout
    assert "RELEASE-COMMIT" not in result.stdout
