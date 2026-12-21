"""Judge whether a pull request's CI makes it ready to merge (#2817).

``tools/ci/pr-ready N`` reads PR N, the newest CI run on its head and that
run's jobs, and ends with one verdict line: ``READY``, ``NOT READY: reasons``
or ``WAIT: what is pending``. It covers the mechanical part of the merge
checklist; reviews and ``gh pr merge --match-head-commit`` stay with the
person merging. It is read-only: it never merges,
dispatches, cancels or edits anything. Its only write is the optional local
``git fetch`` before ``git merge-tree`` (``--no-merge-tree`` skips both).

It judges only the PR's own ``pull_request`` run on the current head, which
the branch ruleset reads, never a dispatched run: a one-product dispatch
turns the other product's outputs false, so its skips would look like filter
skips. A PR whose base is not main (an unretargeted stacked PR) is not
ready, nor is one whose title or commit override block Release Please would
misread (``release_please.problems``, #3241): CI checks that too, but editing
either starts no run. In that run:

- any job that concluded other than success or skipped is a reason; when
  validate failed and the run was stopped for it (``STOP``, #3334), the jobs
  that this cancelled are one reason, after validate's own;
- the aggregates (``AGGREGATES``) judge their own jobs' skips
  (``AGGREGATED``), so a skipped shard, engine or Sync job is fine when its
  aggregate passed: Stewardship's three, and sync (#2814), which accepts a
  Sync job's skip only when decide's matching output was ``false`` (a
  filter skip), never one caused by a failed or cancelled need; a skipped
  aggregate (push runs only), a missing one (a run from before it existed),
  or a skipped job this module does not know, is a reason; sync-podman,
  help-check and stop-heavy-jobs, which no aggregate gates, may be skipped
  (``UNGATED``);
- the commit message check, commits (#3241), which every pull request run
  has and the branch ruleset requires by name (``PULL_REQUEST_CHECKS``),
  must have passed: its skip, or its absence from a finished run created
  since the check reached main (``COMMITS_CHECK_SINCE``), is a reason; a
  run from before then is not held to it.

decide's outputs are not in the API, so they come from its log for the
report (from validate's in a run from before decide, #3334):
tools/ci/affected.py prints each ``output=true|false`` line it writes, and
``quality_browser --plan`` prints ``CI_BROWSER_PLAN EVENT: N job(s) testing
ENGINES``, as ``tools/ci/sync_browser.py`` prints ``CI_SYNC_BROWSER_PLAN``
for Sync's browser jobs (#3334). Pull-request runs test Chromium only unless
the PR carries the ``ci: all-engines`` label (#2797), which covers both
products; the tool reports the engines and the label but does not judge
them. ``quality_select`` prints a ``CI_DATABASE_SHADOW``
line with what the database test selection would have run (shadow mode,
#2844), a ``CI_DATABASE_SHADOW_OWN`` line with what it would have run
for the pull request's own diff alone, ``CI_DATABASE_SHADOW_TEMPLATE``
(and, while it is not applied, ``CI_DATABASE_SHADOW_OWN_TEMPLATE``) lines
with both again under the template rule, and a
``CI_DATABASE_SHADOW_OWN_MODULE`` line with the own diff under the module
rule too; the tool reports them without judging them. Its
``CI_DATABASE_APPLY`` line is the decision that applied
(``quality_select.apply_decision``): ``subset: N of M tests, J jobs``
means only the own diff's template-aware selection ran, in shard jobs 1 to
J, and the others never started; ``all: reason`` means every shard job ran.
A subset run is complete pull-request evidence, judged like any other (the
``stewardship-postgresql`` aggregate accepts the missing jobs only for
that decision), and the report says so; the tool also requires the shard
jobs that ran to be exactly jobs 1 to J, and reports the ``ci:
all-database`` label, refusing a subset run on a pull request that now
carries it (the label is read only when a run starts). With
``quality_select.APPLY_PULL_REQUESTS`` off, the line says ``carriers
only`` (an empty own-diff selection ran only the carrier shard jobs) or
``whole group``. Every run tested the pull request on main as it was
when the run started (the test merge commit's first parent, from
checkout's line in decide's log), and branches need not be up to date.
For a run that narrowed (``subset`` or ``carriers only``), where this
matters most because fewer tests ran, the tool lists, after the
merge-tree fetch, the source and test files origin/main has changed since
that base (``MAIN_CHANGE_KINDS``) and prints a WARNING naming them
(#3211). The warning is never a reason; a base or diff it cannot read, or
a failed fetch, gives a short note. The help-check job (#3017)
prints a ``CI_HELP_CHECK`` line naming the help topics the change covers, which the
tool reports for the reviewer from that job's log; a failed check is already
a reason, as that job's failure.
"""

import argparse
import importlib.util
import json
import re
import subprocess
import sys
from pathlib import Path

REPO = "epiphany40223/parishkit"
WORKFLOW = "ci.yml"
ALL_ENGINES_LABEL = "ci: all-engines"
# quality_select.ALL_DATABASE_LABEL: a pull request carrying it runs every
# database test (#2844).
ALL_DATABASE_LABEL = "ci: all-database"
# The job whose log holds the run's decisions, and the one that held them
# before it existed (#3334).
DECISION_JOBS = ("decide", "validate")
# Cancels a pull request's run when validate did not pass (#3334).
STOP = "stop-heavy-jobs"
# decide's group outputs, in ci.yml's order, and baseline: false when a
# release pull request's validate ran only the tests that read its files
# instead of its fast contracts and its half of the non-database suite, and
# stewardship-baseline, the other half, was skipped (#3334, #3573).
OUTPUTS = (
    "postgresql",
    "browser",
    "compose",
    "operational",
    "baseline",
    "sync",
    "sync_browser",
    "sync_image",
)
AGGREGATES = (
    "stewardship-compose",
    "stewardship-browser",
    "stewardship-postgresql",
    "sync",
)
# Jobs whose skip their aggregate judges: sync-browser's engines through
# sync-browser, sync-browser itself through sync, and stewardship-baseline,
# half of a skipped database group's non-database suite (#3573), through
# stewardship-postgresql.
AGGREGATED = (
    "stewardship-compose-core",
    "stewardship-operational",
    "stewardship-browser-engine",
    "stewardship-baseline",
    "stewardship-postgresql-shard",
    "sync-tests",
    "sync-process",
    "sync-browser-engine",
    "sync-browser",
    "sync-image",
)
# Jobs no aggregate gates, whose skip is fine, and why it is: sync-podman
# proves a fact about the runner (#2225), and needs only decide, whose own
# failure is already a reason, so its only other skip is the filter's; the
# help check (#3017) skips for a change to Sync's or Statements' paths
# alone; and nothing has to be stopped (STOP) when validate passed.
UNGATED = {
    "sync-podman": "not gated; skipped with Sync's jobs",
    "help-check": "not gated; skipped for a Sync or Statements change alone",
    STOP: "runs only when validate did not pass",
}
# When the commit message check (#3241) reached main: ci.yml's
# GRANDFATHER_OPENED_BEFORE, which tests/test_ci_pr_ready.py holds equal and
# which the coordinator sets to #3241's merge time just before merging it.
# A pull request run uses its test merge commit's workflow, which has the
# job once main has it, so only a run created before then can lack it.
COMMITS_CHECK_SINCE = "2026-12-16T00:00:00Z"
# Jobs every pull request run has whatever its paths, which no aggregate
# gates because the branch ruleset requires each by name, each with the
# time from which runs have it: the commit message check (#3241). A skip is
# a reason, as for an aggregate, and so is a missing one in a run created
# since then; an older run, from before the job existed, is not held to it.
PULL_REQUEST_CHECKS = {"commits": COMMITS_CHECK_SINCE}
OUTPUT_LINE = re.compile(rf"^\S+ ({'|'.join(OUTPUTS)})=(true|false)\s*$")
PLAN_LINE = re.compile(r"CI_BROWSER_PLAN \S+: (\d+) job\(s\) testing ?(.*?)\s*$")
# The engines of Sync's browser jobs (#3334).
SYNC_PLAN_LINE = re.compile(
    r"^\S+ CI_SYNC_BROWSER_PLAN \S+: \d+ job\(s\) testing (.*?)\s*$"
)
# Only the selector's own line: a log timestamp, then the token, so a test's
# output that merely contains the token is never shown as the selection.
SHADOW_LINE = re.compile(r"^\S+ CI_DATABASE_SHADOW ((?:subset|all): .*?)\s*$")
SHADOW_OWN_LINE = re.compile(r"^\S+ CI_DATABASE_SHADOW_OWN ((?:subset|all): .*?)\s*$")
SHADOW_TEMPLATE_LINE = re.compile(
    r"^\S+ CI_DATABASE_SHADOW_TEMPLATE ((?:subset|all): .*?)\s*$"
)
SHADOW_OWN_TEMPLATE_LINE = re.compile(
    r"^\S+ CI_DATABASE_SHADOW_OWN_TEMPLATE ((?:subset|all): .*?)\s*$"
)
SHADOW_OWN_MODULE_LINE = re.compile(
    r"^\S+ CI_DATABASE_SHADOW_OWN_MODULE ((?:subset|all): .*?)\s*$"
)
# The database test selection a pull request applied (#2844): "subset: N of
# M tests, J jobs (...)" or "all: reason" (quality_select.applied_message);
# with quality_select.APPLY_PULL_REQUESTS off, "carriers only" when only the
# carrier shard jobs ran for an empty selection, or "whole group" and why.
APPLY_LINE = re.compile(
    r"^\S+ CI_DATABASE_APPLY ((?:subset|all|carriers only|whole group): .*?)\s*$"
)
APPLIED = "carriers only"
# The shard jobs an applied subset ran: "J jobs" in its line.
APPLIED_JOBS = re.compile(r"^subset: [\d,]+ of [\d,]+ tests, (\d+) jobs\b")
SHARD = "stewardship-postgresql-shard"
# Applied decisions that ran fewer than every database test (#2844).
NARROWED = ("subset:", f"{APPLIED}:")
# actions/checkout's line for GitHub's test merge commit in decide's log,
# "HEAD is now at 3572826 Merge <head sha> into <base sha>": the base is
# the main commit the run tested the pull request on (#3211).
CHECKOUT_LINE = re.compile(
    r"^\S+ HEAD is now at [0-9a-f]+ Merge [0-9a-f]{40} into ([0-9a-f]{40})\s*$"
)
# The files main changed that the behind-main warning counts (#3211):
# each tree's suffixes. Templates count because the applied selection is
# template-aware; database tests and their helpers because a test main
# added never ran against the pull request's code. Paths are top-anchored
# so the tool works from any directory of the clone.
MAIN_CHANGE_KINDS = (("src/", (".py", ".html")), ("tests/stewardship/", (".py",)))
# Sync's and Statements' own changes, which Stewardship's database tests
# never reach.
MAIN_CHANGE_EXCLUDED = ("src/parishkit/sync/", "src/parishkit/statements/")
# How many of main's changed files the behind-main warning names.
BEHIND_SHOWN = 10
# git_merge_tree's reason when its fetch failed: origin/main may be stale,
# so the behind-main check is skipped.
FETCH_FAILED = "merge-tree not checked: git fetch failed"
# The shadow decisions' lines and how the report names each (#2844).
SHADOW_LINES = (
    (SHADOW_LINE, "database selection (shadow, not applied)"),
    (SHADOW_OWN_LINE, "database selection, own diff (shadow, not applied)"),
    (SHADOW_TEMPLATE_LINE, "database selection, template rule (shadow, not applied)"),
    (
        SHADOW_OWN_TEMPLATE_LINE,
        "database selection, own diff, template rule (shadow, not applied)",
    ),
    (
        SHADOW_OWN_MODULE_LINE,
        "database selection, own diff, module rule (shadow, not applied)",
    ),
)
# The help-check job's line (#3017): its verdict and the topics it names.
HELP_LINE = re.compile(r"^\S+ CI_HELP_CHECK (.*?)\s*$")
# "(firefox:1/4)" in Stewardship's browser job names, "(webkit, 1/3)" in Sync's.
ENGINE_IN_NAME = re.compile(r"(\w+)(?::|, )\d+/\d+")
# Exit statuses (2 is argparse's usage error, and also a gh or git error).
EXIT = {"READY": 0, "NOT READY": 1, "WAIT": 3}
GH_TIMEOUT = 120
GIT_TIMEOUT = 300


def load_release_please():
    """The title check CI's commits job runs (release_please.py), loaded by
    its path beside this file, which need not be on ``sys.path``."""
    path = Path(__file__).resolve().with_name("release_please.py")
    spec = importlib.util.spec_from_file_location("ci_release_please", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


release_please = load_release_please()


def run(args, limit):
    """Run a command and return the CompletedProcess, naming any timeout."""
    try:
        return subprocess.run(
            args, capture_output=True, text=True, check=False, timeout=limit
        )
    except subprocess.TimeoutExpired as error:
        raise RuntimeError(f"{' '.join(args)} timed out after {limit}s") from error


def gh(path):
    """Return ``gh api PATH``: parsed JSON, or the text of a job log."""
    log = path.endswith("/logs")
    # Job logs carry terminal colour codes, which gh refuses to print without
    # this flag.
    args = ["gh", "api", *(["--allow-escape-sequences"] if log else []), path]
    result = run(args, GH_TIMEOUT)
    if result.returncode:
        raise RuntimeError(f"gh api {path} failed: {result.stderr.strip()}")
    return result.stdout if log else json.loads(result.stdout)


def git_merge_tree(number, sha):
    """Return None when SHA merges cleanly into origin/main, else a reason.

    Fetches main and the PR's head first, so it needs a clone of the
    repository as the working directory.
    """
    fetch = run(
        [
            "git",
            "fetch",
            "--quiet",
            "--no-tags",
            "origin",
            "+refs/heads/main:refs/remotes/origin/main",
            f"refs/pull/{number}/head",
        ],
        GIT_TIMEOUT,
    )
    if fetch.returncode:
        return f"{FETCH_FAILED}: {fetch.stderr.strip()}"
    merge = run(
        ["git", "merge-tree", "--write-tree", "--name-only", "origin/main", sha],
        GIT_TIMEOUT,
    )
    if merge.returncode == 0:
        return None
    if merge.returncode == 1:
        # The tree ID, then the conflicted files, then a blank line.
        files = merge.stdout.split("\n\n")[0].splitlines()[1:]
        return f"conflicts with origin/main: {', '.join(files) or 'see git'}"
    return f"merge-tree not checked: {merge.stderr.strip()}"


def main_change_counts(path):
    """Whether the behind-main warning counts PATH, a file main changed:
    a ``MAIN_CHANGE_KINDS`` suffix in its tree, outside Sync."""
    if path.startswith(MAIN_CHANGE_EXCLUDED):
        return False
    return any(
        path.startswith(tree) and path.endswith(suffixes)
        for tree, suffixes in MAIN_CHANGE_KINDS
    )


def git_main_changes(base):
    """Return the files origin/main changed since BASE that the behind-main
    warning counts (``main_change_counts``).

    Raises RuntimeError, with git's stderr, when git cannot tell (BASE not
    fetched, say). Renames are listed as a deletion and an addition, so
    both names show. The pathspecs are top-anchored, so this works from
    any directory of the clone. Two dots suffice: after git_merge_tree's
    fetch, BASE (main when the run started) is an ancestor of origin/main.
    """
    trees = [f":(top){tree}" for tree, _ in MAIN_CHANGE_KINDS]
    diff = run(
        ["git", "diff", "--name-only", "--no-renames", "-z", base, "origin/main"]
        + ["--", *trees],
        GIT_TIMEOUT,
    )
    if diff.returncode:
        # git's stderr, on one line and cut short: enough to name the cause.
        why = " ".join(diff.stderr.split())[:200] or f"exit {diff.returncode}"
        raise RuntimeError(f"git diff failed: {why}")
    return [path for path in diff.stdout.split("\0") if main_change_counts(path)]


def behind_main_lines(applied, base, main_changes, fetched=True):
    """Warn when origin/main changed files since a narrowed run's base (#3211).

    Every run tested the pull request on main at ``base``, and the
    repository does not require branches to be up to date, so what main
    changed since then never ran with this pull request. That matters most
    for a run that narrowed its database tests (``NARROWED``), because
    fewer tests ran, so only such a run is checked; whole-group runs stay
    quiet to avoid noise. Returns the WARNING with the first
    ``BEHIND_SHOWN`` files, a count and what to do; a short note, never a
    reason, when the fetch failed (``fetched`` false: origin/main may be
    stale) or the base or the diff cannot be read.
    """
    if not (applied or "").startswith(NARROWED):
        return []
    label = "main's source and test changes since this run's base"
    if not fetched:
        return [f"{label}: not checked (the fetch failed; origin/main may be stale)"]
    if base is None:
        return [f"{label}: not checked (no base in the run's log)"]
    try:
        files = main_changes(base)
    except (RuntimeError, OSError, ValueError) as error:
        # ValueError covers a file name git prints that is not UTF-8.
        return [f"{label}: not checked ({error})"]
    if not files:
        return [f"{label} {base[:12]}: none"]
    more = len(files) - BEHIND_SHOWN
    merge_in = (
        "merge main in (a new run of this pull request's own selection on current main"
    )
    # The 'ci: all-database' label runs every database test, except with
    # quality_select.APPLY_PULL_REQUESTS off, the only way to a "carriers
    # only" line, where it changes nothing (all_database_line).
    if applied.startswith(f"{APPLIED}:"):
        remedies = (
            f"{merge_in}; the '{ALL_DATABASE_LABEL}' label adds nothing to a "
            "carriers-only run)"
        )
    else:
        remedies = (
            f"{merge_in}) or add the '{ALL_DATABASE_LABEL}' label and push or "
            "close and reopen (every database test)"
        )
    return [
        f"WARNING: this run tested this pull request on main at {base[:12]}, "
        f"and origin/main has since changed {len(files)} source or test "
        "file(s) it never ran with; this matters most for a narrowed run "
        "like this one, because fewer database tests ran:",
        *(f"  {path}" for path in files[:BEHIND_SHOWN]),
        *([f"  and {more} more"] if more > 0 else []),
        f"  to test them together, {remedies}; or merge anyway if the "
        "changes cannot interact",
    ]


def newest(runs):
    """Return the most recently created run, or None."""
    return max(runs, key=lambda run: (run["created_at"], run["id"]), default=None)


def decision_outputs(log):
    """Return the group outputs and the browser plan from decide's log.

    The plan is ``(job count, engines)``, or None when the log lacks it.
    """
    outputs, plan = {}, None
    for line in log.splitlines():
        if match := OUTPUT_LINE.match(line):
            # The classifier prints first; ignore any later echo of a line.
            outputs.setdefault(match[1], match[2])
        elif match := PLAN_LINE.search(line):
            plan = (int(match[1]), match[2] or "none")
    return outputs, plan


def report_line(log, pattern=SHADOW_LINE):
    """Return one of a job's report lines from its log, or None.

    ``pattern`` picks the line: one of decide's, the shadow database
    selection's (#2844) for the map-commit decision by default,
    ``SHADOW_OWN_LINE`` for the own-diff decision's or another of
    ``SHADOW_LINES``; or the help-check job's (``HELP_LINE``, #3017). The
    first match wins.
    """
    for line in log.splitlines():
        if match := pattern.match(line):
            return match[1]
    return None


def database_lines(shadows, applied):
    """Report the shadow decisions and the database decision that applied.

    ``shadows`` holds each ``SHADOW_LINES`` decision (or None) and
    ``applied`` the ``CI_DATABASE_APPLY`` decision (or None, as in a run
    from before it or one whose database group did not run). The own
    diff's template-aware decision, when it applied ("subset: N of M
    tests, J jobs" or "all: reason"), is reported as the shard jobs' line,
    not as a shadow. An empty selection applied in the carrier jobs alone
    (the switched-off form) names the own-diff decision as applied. Either
    way a note says the missing shard jobs are by design: the run is
    complete pull-request evidence, as the ``stewardship-postgresql``
    aggregate judges.
    """
    carriers = applied is not None and applied.startswith(f"{APPLIED}:")
    # The own diff's template-aware decision, applied (#2844): its line is
    # the CI_DATABASE_APPLY one, and it is no shadow.
    templated = applied is not None and applied.startswith(("subset:", "all:"))
    lines = []
    for (pattern, label), shadow in zip(SHADOW_LINES, shadows, strict=True):
        if templated and pattern is SHADOW_OWN_TEMPLATE_LINE:
            continue
        if carriers and pattern is SHADOW_OWN_LINE:
            label = "database selection, own diff (APPLIED: carrier shard jobs only)"
        lines.append(f"{label}: {shadow or 'none'}")
    lines.append(f"database shard jobs: {applied or 'none'}")
    if carriers:
        lines.append(
            "  only the carrier shard jobs ran, by design (#2844): with "
            "stewardship-postgresql passed, this run is complete pull-request "
            "evidence (never release evidence)"
        )
    elif templated and applied.startswith("subset:"):
        lines.append(
            "  the own diff's template-aware selection applied (#2844): only "
            "its database tests ran, in only the shard jobs it needs; with "
            "stewardship-postgresql passed, this run is complete pull-request "
            "evidence (never release evidence)"
        )
    return lines


def all_database_line(labels, applied, reasons):
    """Report the ``ci: all-database`` label; refuse a narrowed run under it.

    The selector reads the label when the run starts, and adding it later
    starts no run (#2844 reviews, L1). So a pull request that carries it
    now, but whose run applied a subset, has not run every database test:
    that is a reason, until a push or a close and reopen runs again. (With
    ``quality_select.APPLY_PULL_REQUESTS`` off the label changes nothing,
    so a ``carriers only`` run is not refused.)
    """
    label = ALL_DATABASE_LABEL in labels
    if label and (applied or "").startswith("subset:"):
        reasons.append(
            f"the PR carries '{ALL_DATABASE_LABEL}', but this run ran only a "
            "selection of the database tests (push or close and reopen to "
            "run them all)"
        )
    return f"label '{ALL_DATABASE_LABEL}': {'set' if label else 'not set'}"


def check_shard_jobs(jobs, applied, finished, reasons):
    """Require an applied subset's shard jobs to be exactly those it planned.

    The ``stewardship-postgresql`` aggregate checks the jobs left out
    against decide's outputs; this checks the jobs that ran against
    decide's log (#2844): an applied subset of J jobs ran shard jobs 1 to
    J, no more and no fewer. A finished run that differs gets a reason; any
    other decision leaves the aggregate to judge.
    """
    match = APPLIED_JOBS.match(applied or "")
    if not match or not finished:
        return
    planned = int(match[1])
    names = sorted(
        (job["name"] for job in jobs if job["name"].startswith(f"{SHARD} (")),
        key=natural,
    )
    if names != [f"{SHARD} ({job})" for job in range(1, planned + 1)]:
        reasons.append(
            f"{SHARD}: {len(names)} jobs ran, but the applied selection "
            f"planned jobs 1 to {planned}"
        )


def natural(name):
    """Sort key putting "shard (2)" before "shard (10)"."""
    return [int(part) if part.isdigit() else part for part in re.split(r"(\d+)", name)]


def skip_note(base, reasons):
    """Explain a skipped job, appending a reason when the skip is not allowed."""
    if base in AGGREGATES:
        reasons.append(f"aggregate {base} skipped")
        return "  (AGGREGATE SKIPPED)"
    if base == "main-tree-evidence":
        return "  (push runs only)"
    if base in AGGREGATED:
        return "  (its aggregate judges this skip)"
    if base in UNGATED:
        return f"  ({UNGATED[base]})"
    if base in PULL_REQUEST_CHECKS:
        reasons.append(f"{base} skipped")
        return "  (SKIPPED: it runs on every pull request)"
    reasons.append(f"unmodelled job {base} skipped")
    return "  (UNMODELLED SKIP)"


def judge_jobs(jobs, finished, reasons, pending, created):
    """Return one line per job, appending reasons and pending jobs.

    ``created`` is the run's creation time (GitHub's UTC form, which
    compares as a string): a pull request check (``PULL_REQUEST_CHECKS``)
    missing from a run created before the check existed is reported, not
    held against it. decide and validate come first: their failure explains
    the rest. Jobs cancelled because the run was stopped for validate
    (``STOP``) make one reason.
    """
    lines = []
    results = {job["name"]: job["conclusion"] for job in jobs}
    # A run from before STOP existed has no such job, as if it was skipped.
    stopped = (
        results.get("validate") in ("failure", "cancelled")
        and results.get(STOP, "skipped") != "skipped"
    )
    cancelled = 0
    for job in sorted(
        jobs, key=lambda job: (job["name"] not in DECISION_JOBS, natural(job["name"]))
    ):
        name, base, note = job["name"], job["name"].split(" (")[0], ""
        if job["status"] != "completed":
            state = job["status"]
            pending.append(name)
        else:
            state = job["conclusion"]
            if state == "skipped":
                note = skip_note(base, reasons)
            elif stopped and state == "cancelled" and name != "validate":
                cancelled += 1
            elif state != "success":
                reasons.append(f"{name} {state}")
        lines.append(f"  {state:<11} {name}{note}")
    if cancelled:
        reasons.append(
            f"{cancelled} jobs stopped because validate did not pass "
            '(to retry, use "Re-run failed jobs", not validate alone)'
        )
    # A finished run lists every job; a running one may not have created all.
    seen = {job["name"].split(" (")[0] for job in jobs}
    for base in (*AGGREGATES, *PULL_REQUEST_CHECKS):
        if base in seen:
            continue
        if created < PULL_REQUEST_CHECKS.get(base, ""):
            lines.append(f"  {'absent':<11} {base}  (the run predates this check)")
        else:
            (reasons if finished else pending).append(f"{base} missing")
    return lines


def engines_line(jobs, outputs, plan, labels):
    """Describe which engines the Stewardship browser jobs test, and the label.

    The plan line names them; runs before #2797 lack it, so the engine job
    names do.
    """
    label = "set" if ALL_ENGINES_LABEL in labels else "not set"
    if outputs.get("browser") == "false":
        tested = "none (browser=false)"
    elif plan:
        tested = f"{plan[1]} ({plan[0]} jobs)"
    else:
        tested = named_engines(jobs, "stewardship-browser-engine") or "unknown"
    return f"browser engines: {tested}; label '{ALL_ENGINES_LABEL}': {label}"


def named_engines(jobs, prefix):
    """The engines in the names of the jobs starting with ``prefix``, sorted."""
    names = [job["name"] for job in jobs if job["name"].startswith(prefix)]
    return " ".join(sorted({e for n in names for e in ENGINE_IN_NAME.findall(n)}))


def sync_engines_line(jobs, outputs, plan):
    """Describe which engines Sync's browser jobs test (#3334).

    ``plan`` is the plan line's engines, or None: a run from before #3334
    lacks it, so its job names say. The label is in ``engines_line``.
    """
    if outputs.get("sync_browser") == "false":
        tested = "none (sync_browser=false)"
    else:
        tested = plan or named_engines(jobs, "sync-browser-engine") or "unknown"
    return f"Sync browser engines: {tested}"


def fetch_jobs(fetch, repo, run_id):
    """Return every job of a run's latest attempt, page by page."""
    jobs, page = [], 1
    while True:
        body = fetch(
            f"repos/{repo}/actions/runs/{run_id}/jobs"
            f"?filter=latest&per_page=100&page={page}"
        )
        jobs += body["jobs"]
        if not body["jobs"] or len(jobs) >= body["total_count"]:
            return jobs
        page += 1


def commit_messages(fetch, repo, number):
    """The messages of a pull request's commits but merge commits (GitHub
    lists its first 250)."""
    messages, page = [], 1
    while True:
        commits = fetch(f"repos/{repo}/pulls/{number}/commits?per_page=100&page={page}")
        messages += [c["commit"]["message"] for c in commits if len(c["parents"]) < 2]
        if len(commits) < 100:
            return messages
        page += 1


def check(
    number,
    fetch=None,
    merge_tree=git_merge_tree,
    repo=REPO,
    main_changes=None,
):
    """Judge PR NUMBER; return its report lines and the verdict line.

    ``fetch(path)`` stands for ``gh api`` (the default, ``gh``);
    ``merge_tree(number, sha)`` returns None or a reason, and None skips the
    merge-tree check and, as it needs the same checkout and fetch, the
    behind-main warning; ``main_changes(base)`` lists the source and test
    files main changed since a narrowed run's base (``behind_main_lines``;
    the default, ``git_main_changes``).
    """
    fetch = fetch or gh
    main_changes = main_changes or git_main_changes
    pr = fetch(f"repos/{repo}/pulls/{number}")
    sha, ref, base = pr["head"]["sha"], pr["head"]["ref"], pr["base"]["ref"]
    labels = {label["name"] for label in pr["labels"]}
    state = "merged" if pr.get("merged_at") else pr["state"]
    state += ", draft" if pr["draft"] else ""
    lines = [f"PR #{number} {ref} -> {base} head {sha[:12]} ({state})"]
    reasons, pending = [], []
    if pr["draft"]:
        reasons.append("PR is a draft (its heavy jobs do not run)")
    if base != "main":
        reasons.append(f"base is {base}, not main (retarget it, then rerun CI)")
    messages = commit_messages(fetch, repo, number)
    reasons += [
        f"title: {problem}"
        for problem in release_please.problems(pr["title"], pr["body"], messages)
    ]

    runs_path = f"repos/{repo}/actions/workflows/{WORKFLOW}/runs"
    runs = fetch(f"{runs_path}?head_sha={sha}&per_page=100")["workflow_runs"]
    chosen = newest([r for r in runs if r["event"] == "pull_request"])
    # The run's applied database decision and its base commit (#3211).
    applied = run_base = None
    if chosen is None:
        older = fetch(f"{runs_path}?event=pull_request&branch={ref}&per_page=1")
        old = newest(older["workflow_runs"])
        where = (
            f"; newest PR run {old['id']} is on {old['head_sha'][:12]}" if old else ""
        )
        others = "".join(f"; {r['event']} run {r['id']} not judged" for r in runs)
        # Right after a push GitHub may not have created the run yet.
        reasons.append(
            f"no pull_request run on head {sha[:12]} (just pushed? rerun shortly)"
            f"{where}{others}"
        )
    else:
        run_lines, applied, run_base = judge_run(
            chosen, runs, fetch, repo, labels, reasons, pending
        )
        lines += run_lines

    if merge_tree is not None:
        problem = merge_tree(number, sha)
        lines.append(f"merge-tree vs origin/main: {problem or 'clean'}")
        if problem:
            reasons.append(problem)
        # After merge_tree's fetch, so origin/main is current, unless that
        # fetch failed; a warning only.
        fetched = not (problem or "").startswith(FETCH_FAILED)
        lines += behind_main_lines(applied, run_base, main_changes, fetched)
    if reasons:
        verdict = "NOT READY: " + "; ".join(reasons)
    elif pending:
        shown = ", ".join(pending[:4]) + (", ..." if len(pending) > 4 else "")
        verdict = f"WAIT: {len(pending)} pending ({shown})"
    else:
        verdict = "READY"
    return lines, verdict


def judge_run(chosen, runs, fetch, repo, labels, reasons, pending):
    """Report and judge one CI run.

    Returns its report lines, its ``CI_DATABASE_APPLY`` decision and its
    base commit (``CHECKOUT_LINE``); either of the last two is None when
    the deciding job's log (``DECISION_JOBS``) lacks it.
    """
    status, conclusion = chosen["status"], chosen["conclusion"]
    finished = status == "completed"
    lines = [
        f"run {chosen['id']} {chosen['event']} {status}/{conclusion or '-'}"
        f" attempt {chosen['run_attempt']}"
    ]
    others = [r for r in runs if r["id"] != chosen["id"]]
    lines += [
        f"  other run on this head (not judged): {r['id']} {r['event']} "
        f"{r['status']}/{r['conclusion'] or '-'}"
        for r in sorted(others, key=lambda r: r["id"])
    ]
    if not finished:
        pending.append(f"run {status}")
    jobs = fetch_jobs(fetch, repo, chosen["id"])
    named = {j["name"]: j for j in jobs}
    decision = next((named[name] for name in DECISION_JOBS if name in named), None)
    outputs, plan, shadows = {}, None, [None] * len(SHADOW_LINES)
    applied = base = sync_plan = None
    if decision and decision["status"] == "completed":
        try:
            log = fetch(f"repos/{repo}/actions/jobs/{decision['id']}/logs")
            outputs, plan = decision_outputs(log)
            shadows = [report_line(log, pattern) for pattern, _ in SHADOW_LINES]
            sync_plan = report_line(log, SYNC_PLAN_LINE)
            applied = report_line(log, APPLY_LINE)
            base = report_line(log, CHECKOUT_LINE)
        except RuntimeError as error:
            lines.append(f"  {decision['name']} log unavailable: {error}")
    # The help-check job's line (#3017), once that job has run.
    help_job = named.get("help-check")
    help_check = None
    if help_job and help_job["conclusion"] in ("success", "failure"):
        try:
            log = fetch(f"repos/{repo}/actions/jobs/{help_job['id']}/logs")
            help_check = report_line(log, HELP_LINE)
        except RuntimeError as error:
            lines.append(f"  help-check log unavailable: {error}")
    shown = " ".join(f"{name}={outputs.get(name, '?')}" for name in OUTPUTS)
    lines.append(f"decision outputs: {shown}")
    lines.append(engines_line(jobs, outputs, plan, labels))
    lines.append(sync_engines_line(jobs, outputs, sync_plan))
    lines += database_lines(shadows, applied)
    lines.append(all_database_line(labels, applied, reasons))
    check_shard_jobs(jobs, applied, finished, reasons)
    lines.append(f"help check: {help_check or 'none'}")
    lines.append("jobs:")
    before = len(reasons)
    lines += judge_jobs(jobs, finished, reasons, pending, chosen["created_at"])
    # A failed run is explained by its failed jobs; say so only when none is.
    explained = conclusion == "failure" and len(reasons) > before
    if finished and conclusion != "success" and not explained:
        reasons.insert(before, f"run concluded {conclusion}")
    return lines, applied, base


def main(argv=None):
    """Print PR N's CI report and verdict; exit 0 READY, 1 NOT READY, 3 WAIT."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("number", type=int, help="pull request number")
    parser.add_argument("--repo", default=REPO, help=f"OWNER/NAME (default {REPO})")
    parser.add_argument(
        "--no-merge-tree",
        action="store_true",
        help="skip the git fetch and merge-tree check (no checkout needed)",
    )
    args = parser.parse_args(argv)
    merge_tree = None if args.no_merge_tree else git_merge_tree
    try:
        lines, verdict = check(args.number, merge_tree=merge_tree, repo=args.repo)
    except (RuntimeError, KeyError, ValueError) as error:
        print(f"pr-ready: {error}", file=sys.stderr)
        return 2
    print("\n".join([*lines, verdict]))
    return EXIT[verdict.split(":")[0]]


if __name__ == "__main__":
    sys.exit(main())
