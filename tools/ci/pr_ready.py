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
ready. In that run:

- any job that concluded other than success or skipped is a reason;
- the aggregates (``AGGREGATES``) judge their own jobs' skips
  (``AGGREGATED``), so a skipped shard, engine or Sync job is fine when its
  aggregate passed: Stewardship's three, and sync (#2814), which accepts a
  Sync job's skip only when validate's matching output was ``false`` (a
  filter skip), never one caused by a failed or cancelled need; a skipped
  aggregate (push runs only), a missing one (a run from before it existed),
  or a skipped job this module does not know, is a reason; sync-podman and
  help-check, which no aggregate gates, may be skipped (``UNGATED``).

validate's outputs are not in the API, so they come from validate's log for
the report:
tools/ci/affected.py prints each ``output=true|false`` line it writes, and
``quality_browser --plan`` prints ``CI_BROWSER_PLAN EVENT: N job(s) testing
ENGINES``. Pull-request runs test Chromium only unless the PR carries the
``ci: all-engines`` label (#2797); the tool reports the engines and the label
but does not judge them. ``quality_select`` prints a ``CI_DATABASE_SHADOW``
line with what the database test selection would have run (shadow mode,
#2844), a ``CI_DATABASE_SHADOW_OWN`` line with what it would have run
for the pull request's own diff alone, ``CI_DATABASE_SHADOW_TEMPLATE``
and ``CI_DATABASE_SHADOW_OWN_TEMPLATE`` lines with both again under the
template rule, and a ``CI_DATABASE_SHADOW_OWN_MODULE`` line with the own
diff under the module rule too; the tool reports them without judging them,
since every database test still runs. The exception is its
``CI_DATABASE_APPLY`` line (``quality_select.carriers_only``): ``carriers
only`` means the own-diff selection was empty and applied, so only the
carrier shard jobs ran and the others never started. That run is complete
pull-request evidence, judged like any other (the ``stewardship-postgresql``
aggregate accepts the missing jobs only for that decision), and the report
says so; ``whole group`` means every shard job ran. The help-check job (#3017)
prints a ``CI_HELP_CHECK`` line naming the help topics the change covers, which the
tool reports for the reviewer from that job's log; a failed check is already
a reason, as that job's failure.
"""

import argparse
import json
import re
import subprocess
import sys

REPO = "epiphany40223/parishkit"
WORKFLOW = "ci.yml"
ALL_ENGINES_LABEL = "ci: all-engines"
# validate's group outputs, in ci.yml's order.
OUTPUTS = (
    "postgresql",
    "browser",
    "compose",
    "operational",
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
# sync-browser, and sync-browser itself through sync.
AGGREGATED = (
    "stewardship-compose-core",
    "stewardship-operational",
    "stewardship-browser-engine",
    "stewardship-postgresql-shard",
    "sync-tests",
    "sync-process",
    "sync-browser-engine",
    "sync-browser",
    "sync-image",
)
# Jobs no aggregate gates, whose skip is fine, and why it is: sync-podman
# proves a fact about the runner (#2225), and needs only validate, whose own
# failure is already a reason, so its only other skip is the filter's; the
# help check (#3017) skips for a Sync-only change.
UNGATED = {
    "sync-podman": "not gated; skipped with Sync's jobs",
    "help-check": "not gated; skipped for a Sync-only change",
}
OUTPUT_LINE = re.compile(rf"^\S+ ({'|'.join(OUTPUTS)})=(true|false)\s*$")
PLAN_LINE = re.compile(r"CI_BROWSER_PLAN \S+: (\d+) job\(s\) testing ?(.*?)\s*$")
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
# Whether the empty own-diff selection applied (#2844): "carriers only"
# when only the carrier shard jobs ran, or "whole group" and why not.
APPLY_LINE = re.compile(
    r"^\S+ CI_DATABASE_APPLY ((?:carriers only|whole group): .*?)\s*$"
)
APPLIED = "carriers only"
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
ENGINE_IN_NAME = re.compile(r"(\w+):\d+/\d+")
# Exit statuses (2 is argparse's usage error, and also a gh or git error).
EXIT = {"READY": 0, "NOT READY": 1, "WAIT": 3}
GH_TIMEOUT = 120
GIT_TIMEOUT = 300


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
        return f"merge-tree not checked: git fetch failed: {fetch.stderr.strip()}"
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


def newest(runs):
    """Return the most recently created run, or None."""
    return max(runs, key=lambda run: (run["created_at"], run["id"]), default=None)


def validate_outputs(log):
    """Return validate's group outputs and its browser plan from its log.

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

    ``pattern`` picks the line: one of validate's, the shadow database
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
    """Report the shadow decisions and whether the empty selection applied.

    ``shadows`` holds each ``SHADOW_LINES`` decision (or None) and
    ``applied`` the ``CI_DATABASE_APPLY`` decision (or None, as in a run
    from before it or one whose database group did not run). When it
    applied, the own-diff decision is named as applied, not shadow, and a
    note says the missing shard jobs are by design: the run is complete
    pull-request evidence, as the ``stewardship-postgresql`` aggregate
    judges.
    """
    carriers = applied is not None and applied.startswith(f"{APPLIED}:")
    lines = []
    for (pattern, label), shadow in zip(SHADOW_LINES, shadows, strict=True):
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
    return lines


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
    reasons.append(f"unmodelled job {base} skipped")
    return "  (UNMODELLED SKIP)"


def judge_jobs(jobs, finished, reasons, pending):
    """Return one line per job, appending reasons and pending jobs."""
    lines = []
    for job in sorted(jobs, key=lambda job: natural(job["name"])):
        name, base, note = job["name"], job["name"].split(" (")[0], ""
        if job["status"] != "completed":
            state = job["status"]
            pending.append(name)
        else:
            state = job["conclusion"]
            if state == "skipped":
                note = skip_note(base, reasons)
            elif state != "success":
                reasons.append(f"{name} {state}")
        lines.append(f"  {state:<11} {name}{note}")
    # A finished run lists every job; a running one may not have created all.
    seen = {job["name"].split(" (")[0] for job in jobs}
    for base in AGGREGATES:
        if base not in seen:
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
        names = [
            j["name"]
            for j in jobs
            if j["name"].startswith("stewardship-browser-engine")
        ]
        found = sorted({e for name in names for e in ENGINE_IN_NAME.findall(name)})
        tested = " ".join(found) or "unknown"
    return f"browser engines: {tested}; label '{ALL_ENGINES_LABEL}': {label}"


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


def check(number, fetch=None, merge_tree=git_merge_tree, repo=REPO):
    """Judge PR NUMBER; return its report lines and the verdict line.

    ``fetch(path)`` stands for ``gh api`` (the default, ``gh``);
    ``merge_tree(number, sha)`` returns None or a reason, and None skips the
    merge-tree check.
    """
    fetch = fetch or gh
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

    runs_path = f"repos/{repo}/actions/workflows/{WORKFLOW}/runs"
    runs = fetch(f"{runs_path}?head_sha={sha}&per_page=100")["workflow_runs"]
    chosen = newest([r for r in runs if r["event"] == "pull_request"])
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
        lines += judge_run(chosen, runs, fetch, repo, labels, reasons, pending)

    if merge_tree is not None:
        problem = merge_tree(number, sha)
        lines.append(f"merge-tree vs origin/main: {problem or 'clean'}")
        if problem:
            reasons.append(problem)
    if reasons:
        verdict = "NOT READY: " + "; ".join(reasons)
    elif pending:
        shown = ", ".join(pending[:4]) + (", ..." if len(pending) > 4 else "")
        verdict = f"WAIT: {len(pending)} pending ({shown})"
    else:
        verdict = "READY"
    return lines, verdict


def judge_run(chosen, runs, fetch, repo, labels, reasons, pending):
    """Report and judge one CI run; return its report lines."""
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
    validate = next((j for j in jobs if j["name"] == "validate"), None)
    outputs, plan, shadows = {}, None, [None] * len(SHADOW_LINES)
    applied = None
    if validate and validate["status"] == "completed":
        try:
            log = fetch(f"repos/{repo}/actions/jobs/{validate['id']}/logs")
            outputs, plan = validate_outputs(log)
            shadows = [report_line(log, pattern) for pattern, _ in SHADOW_LINES]
            applied = report_line(log, APPLY_LINE)
        except RuntimeError as error:
            lines.append(f"  validate log unavailable: {error}")
    # The help-check job's line (#3017), once that job has run.
    help_job = next((j for j in jobs if j["name"] == "help-check"), None)
    help_check = None
    if help_job and help_job["conclusion"] in ("success", "failure"):
        try:
            log = fetch(f"repos/{repo}/actions/jobs/{help_job['id']}/logs")
            help_check = report_line(log, HELP_LINE)
        except RuntimeError as error:
            lines.append(f"  help-check log unavailable: {error}")
    shown = " ".join(f"{name}={outputs.get(name, '?')}" for name in OUTPUTS)
    lines.append(f"validate outputs: {shown}")
    lines.append(engines_line(jobs, outputs, plan, labels))
    lines += database_lines(shadows, applied)
    lines.append(f"help check: {help_check or 'none'}")
    lines.append("jobs:")
    before = len(reasons)
    lines += judge_jobs(jobs, finished, reasons, pending)
    # A failed run is explained by its failed jobs; say so only when none is.
    explained = conclusion == "failure" and len(reasons) > before
    if finished and conclusion != "success" and not explained:
        reasons.insert(before, f"run concluded {conclusion}")
    return lines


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
