"""tools/ci/pr_ready.py judges a PR's CI from recorded gh api responses (#2817).

Each fixture under tests/fixtures/pr_ready holds the trimmed responses one
real ``pr-ready`` call fetched; the needs-skip and old-head cases edit a
recorded green run. No test touches the network or git.
"""

import copy
import importlib.util
import json
import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "ci_pr_ready", ROOT / "tools" / "ci" / "pr_ready.py"
)
pr_ready = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(pr_ready)

# The real git helper, kept before guard_git hides it from every test.
GIT_MAIN_CHANGES = pr_ready.git_main_changes

FIXTURES = ROOT / "tests" / "fixtures" / "pr_ready"
REPO = "repos/epiphany40223/parishkit"
RUNS = f"{REPO}/actions/workflows/ci.yml/runs"


@pytest.fixture(autouse=True)
def guard_git(monkeypatch):
    """No test runs real git by accident (#3211 review): check() falls back
    to the module's git_main_changes, so it fails the test unless the test
    passes or patches in its own."""
    monkeypatch.setattr(
        pr_ready, "git_main_changes", lambda base: pytest.fail(f"real git: {base}")
    )


def load(name):
    """Return a fixture's PR number and its recorded responses."""
    data = json.loads((FIXTURES / f"{name}.json").read_text())
    return data["number"], data["responses"]


def fetcher(responses):
    """Stand in for gh api: serve recorded responses, as gh would.

    A log the recording could not fetch (a cancelled validate has none)
    raises RuntimeError like gh; any other unrecorded path fails the test.
    The recordings predate the title check (#3241), so a pull request gets a
    good title and no commits unless the responses have them.
    """

    def fetch(path):
        if path.endswith("/commits?per_page=100&page=1"):
            return copy.deepcopy(responses.get(path, []))
        if re.search(r"/pulls/\d+$", path):
            good = {"title": "fix(stewardship): a title", "body": None}
            return copy.deepcopy({**good, **responses[path]})
        if path.endswith("/logs"):
            if path not in responses:
                raise RuntimeError(f"gh api {path} failed: HTTP 404")
            return "\n".join(responses[path])
        return copy.deepcopy(responses[path])

    return fetch


def judge(name=None, responses=None, number=None, merge=None):
    """Run check() on a fixture (or edited responses); return lines, verdict."""
    if name:
        number, responses = load(name)
    return pr_ready.check(number, fetch=fetcher(responses), merge_tree=merge)


def jobs_of(responses):
    """Return the recorded job list of a fixture's only run."""
    return next(body for path, body in responses.items() if "/jobs?" in path)["jobs"]


def test_filter_skips_are_ready():
    """Skipped jobs whose aggregate passed leave the PR ready: Sync's five
    (sync-process too) under sync (#2814), Stewardship's browser engines
    under stewardship-browser."""
    lines, verdict = judge("ready-filter-skips", merge=lambda n, sha: None)
    assert verdict == "READY"
    text = "\n".join(lines)
    for job in (
        "sync-tests",
        "sync-process",
        "sync-browser-engine",
        "sync-browser",
        "sync-image",
        "stewardship-browser-engine",
    ):
        assert f"skipped     {job}  (its aggregate judges this skip)" in text, job
    # sync-podman, a runner fact no aggregate gates, skips with Sync's jobs.
    assert "skipped     sync-podman  (not gated; skipped with Sync's jobs)" in text
    assert "  success     sync\n" in f"{text}\n"
    assert "merge-tree vs origin/main: clean" in text


def test_green_run_reports_outputs_engines_and_other_runs():
    """A green run is ready; the plan, label and other runs are reported."""
    lines, verdict = judge("green")
    assert verdict == "READY"
    assert "browser engines: chromium (4 jobs); label 'ci: all-engines': not set" in (
        lines
    )
    # This run is from before Sync's plan line (#3334): its job names tell.
    assert "Sync browser engines: chromium firefox webkit" in lines
    assert any(line.startswith("decision outputs: postgresql=true") for line in lines)
    assert any("other run on this head (not judged)" in line for line in lines)
    # Natural order: shard (2) before shard (10).
    shards = [line for line in lines if "postgresql-shard" in line]
    assert shards[1].endswith("(2)") and shards[-1].endswith("(10)")


def test_a_sync_jobs_needs_skip_is_the_sync_aggregates_to_fail():
    """A Sync job skipped because a need failed fails the sync aggregate
    (#2814), which is the reason; pr_ready no longer reads validate's
    outputs to judge Sync's skips."""
    number, responses = load("green")
    for job in jobs_of(responses):
        if job["name"] == "sync-tests":
            job["conclusion"] = "skipped"
        if job["name"] == "sync":
            job["conclusion"] = "failure"
    _, verdict = judge(responses=responses, number=number)
    assert verdict == "NOT READY: sync failure"


def test_cancelled_run_is_not_ready():
    """A cancelled run, and its cancelled and failed jobs, are reasons."""
    lines, verdict = judge("cancelled")
    assert verdict.startswith("NOT READY: run concluded cancelled; ")
    assert "validate cancelled" in verdict
    assert "stewardship-compose failure" in verdict
    assert any("validate log unavailable" in line for line in lines)
    assert "decision outputs: postgresql=? browser=?" in "\n".join(lines)


def test_pending_run_waits():
    """A queued run with nothing failed yet is WAIT, not READY."""
    lines, verdict = judge("pending")
    assert verdict.startswith("WAIT: ")
    assert "run queued" in verdict
    assert "browser engines: none (browser=false); label" in "\n".join(lines)


def moved_head(head_runs):
    """Return green's PR on a new head whose CI runs are HEAD_RUNS."""
    number, recorded = load("green")
    pull = copy.deepcopy(recorded[f"{REPO}/pulls/{number}"])
    runs = next(body for path, body in recorded.items() if "head_sha=" in path)
    pull["head"]["sha"] = "a" * 40
    responses = {
        f"{REPO}/pulls/{number}": pull,
        f"{RUNS}?head_sha={'a' * 40}&per_page=100": {
            "total_count": len(head_runs),
            "workflow_runs": head_runs,
        },
        f"{RUNS}?event=pull_request&branch={pull['head']['ref']}&per_page=1": {
            "total_count": 1,
            "workflow_runs": [runs["workflow_runs"][0]],
        },
    }
    return number, responses, runs["workflow_runs"]


def test_run_on_an_older_head_is_not_ready():
    """With no run on the current head, the newest PR run's older head is named."""
    number, responses, _ = moved_head([])
    _, verdict = judge(responses=responses, number=number)
    assert verdict == (
        "NOT READY: no pull_request run on head aaaaaaaaaaaa (just pushed? rerun "
        "shortly); newest PR run 47668584156 is on 5c39393ae5b2"
    )


def test_a_dispatched_run_alone_is_never_judged():
    """A dispatch on the head is named, not judged, when no PR run exists.

    A product=stewardship dispatch turns Sync's outputs false, so judging it
    would accept Sync's skips as filter skips.
    """
    number, recorded = load("green")
    runs = next(body for path, body in recorded.items() if "head_sha=" in path)
    dispatch = next(r for r in runs["workflow_runs"] if r["event"] != "pull_request")
    number, responses, _ = moved_head([dispatch])
    _, verdict = judge(responses=responses, number=number)
    assert verdict.startswith("NOT READY: no pull_request run on head aaaaaaaaaaaa")
    assert verdict.endswith("; workflow_dispatch run 47668582387 not judged")


def test_unretargeted_stacked_pr_is_not_ready():
    """A PR based on another branch was tested against that base."""
    number, responses = load("green")
    responses[f"{REPO}/pulls/{number}"]["base"]["ref"] = "pr/parent"
    lines, verdict = judge(responses=responses, number=number)
    assert lines[0].startswith("PR #2797 pr/ci-pr-chromium-only -> pr/parent head")
    assert verdict == (
        "NOT READY: base is pr/parent, not main (retarget it, then rerun CI)"
    )


@pytest.mark.parametrize(
    ("title", "body", "reason"),
    [
        ("feat(stewardship): a page", "", None),
        ("fix(stewardship): a page", "", "its type gives a patch version change"),
        ("stewardship: a page", "", "is not a commit header"),
        ("feat(stewardship): a page", "Uses BEGIN_COMMIT_OVERRIDE.", "outside a block"),
    ],
)
def test_a_title_edited_since_ci_ran_is_judged_again(title, body, reason):
    """Editing a title or description starts no CI run (#3241), so the
    check's own rule is asked once more, over every page of commits but
    merge commits."""
    number, responses = load("green")
    responses[f"{REPO}/pulls/{number}"] |= {"title": title, "body": body}

    def commit(message, parents=1):
        return {"commit": {"message": message}, "parents": [{}] * parents}

    pages = f"{REPO}/pulls/{number}/commits?per_page=100&page="
    responses[f"{pages}1"] = [commit("test: one")] * 99 + [commit("feat!: no", 2)]
    responses[f"{pages}2"] = [commit("feat(stewardship): a page\n\nWhy.")]
    _, verdict = judge(responses=responses, number=number)
    if reason is None:
        assert verdict == "READY"
    else:
        assert verdict.startswith("NOT READY: title: ") and reason in verdict


def test_unmodelled_skip_and_missing_aggregate_are_reasons():
    """A skip no aggregate judges, or a finished run's missing aggregate, blocks."""
    number, responses = load("green")
    jobs = jobs_of(responses)
    jobs.append(
        {
            "id": 1,
            "name": "sync-new-job",
            "status": "completed",
            "conclusion": "skipped",
        }
    )
    jobs[:] = [job for job in jobs if job["name"] != "sync"]
    _, verdict = judge(responses=responses, number=number)
    # A run from before the sync aggregate (#2814) lacks it, as here.
    assert verdict == "NOT READY: unmodelled job sync-new-job skipped; sync missing"


def test_a_skipped_sync_aggregate_is_not_ready():
    """Only a push skips the aggregates, so a PR run's skipped sync blocks."""
    number, responses = load("green")
    for job in jobs_of(responses):
        if job["name"] == "sync":
            job["conclusion"] = "skipped"
    _, verdict = judge(responses=responses, number=number)
    assert verdict == "NOT READY: aggregate sync skipped"


def test_unreadable_validate_log_leaves_filter_skips_ready():
    """The aggregates judge every skip, so validate's log only feeds the
    report: unreadable, its outputs show as unknown and the PR stays ready."""
    number, responses = load("ready-filter-skips")
    for path in [path for path in responses if path.endswith("/logs")]:
        del responses[path]
    lines, verdict = judge(responses=responses, number=number)
    assert verdict == "READY"
    assert any("validate log unavailable" in line for line in lines)
    assert "decision outputs: postgresql=? browser=?" in "\n".join(lines)


def with_decide(name):
    """A fixture as a run since #3334 records it: validate's log, with every
    decision line, is decide's, and validate's own holds none."""
    number, responses = load(name)
    jobs = jobs_of(responses)
    (validate,) = [job for job in jobs if job["name"] == "validate"]
    jobs.append({**validate, "id": 1, "name": "decide"})
    jobs.append({**validate, "id": 2, "name": "stop-heavy-jobs"})
    jobs[-1]["conclusion"] = "skipped"
    for path in list(responses):
        if "/jobs?" in path:
            responses[path]["total_count"] = len(jobs)
        if path.endswith(f"/jobs/{validate['id']}/logs"):
            responses[f"{REPO}/actions/jobs/1/logs"] = responses[path]
            responses[path] = ["T1 no decision here"]
    return number, responses


def test_the_decision_is_read_from_decides_log():
    """decide (#3334) prints what validate used to; the report is the same
    but for the two new jobs, and nothing to stop is no reason."""
    before, verdict = judge("ready-filter-skips")
    number, responses = with_decide("ready-filter-skips")
    after, now = judge(responses=responses, number=number)
    assert verdict == now == "READY"
    added = [
        "  success     decide",
        "  skipped     stop-heavy-jobs  (runs only when validate did not pass)",
    ]
    assert [line for line in after if line not in added] == before
    assert all(line in after for line in added)


def test_a_stopped_run_names_validate_first():
    """When validate fails, the run is stopped (#3334): the reasons begin
    with validate and count the cancelled jobs once, and the gates, which
    still ran, are reasons of their own. A job that failed by itself is
    still named."""
    number, responses = with_decide("green")
    stopped = 0
    for path, body in responses.items():
        if path.startswith(RUNS):
            for run in body["workflow_runs"]:
                run["conclusion"] = "cancelled"
    for job in jobs_of(responses):
        name = job["name"].split(" (")[0]
        if name in ("validate", "sync-tests", *pr_ready.AGGREGATES):
            job["conclusion"] = "failure"
        elif name == "stop-heavy-jobs" or name in pr_ready.AGGREGATED:
            job["conclusion"] = "cancelled"
            stopped += 1
    _, verdict = judge(responses=responses, number=number)
    assert stopped > 5
    assert verdict.startswith(
        "NOT READY: run concluded cancelled; validate failure; "
    ), verdict
    assert f"; {stopped} jobs stopped because validate did not pass" in verdict
    assert 'use "Re-run failed jobs", not validate alone' in verdict
    assert "shard" not in verdict
    for name in ("sync-tests", *pr_ready.AGGREGATES):
        assert f"; {name} failure" in verdict


def test_a_cancelled_run_is_not_blamed_on_validate():
    """Without a failed validate, each cancelled job is its own reason."""
    number, responses = with_decide("green")
    for job in jobs_of(responses):
        if job["name"].endswith("shard (2)"):
            job["conclusion"] = "cancelled"
    _, verdict = judge(responses=responses, number=number)
    assert verdict == "NOT READY: stewardship-postgresql-shard (2) cancelled"


def test_jobs_are_read_page_by_page():
    """A run with more jobs than one page holds is read to its total."""
    pages = {
        "repos/o/r/actions/runs/7/jobs?filter=latest&per_page=100&page=1": {
            "total_count": 2,
            "jobs": [{"name": "a"}],
        },
        "repos/o/r/actions/runs/7/jobs?filter=latest&per_page=100&page=2": {
            "total_count": 2,
            "jobs": [{"name": "b"}],
        },
    }
    assert pr_ready.fetch_jobs(pages.__getitem__, "o/r", 7) == [
        {"name": "a"},
        {"name": "b"},
    ]


@pytest.mark.parametrize(
    ("code", "stdout", "expected"),
    [
        (0, "tree\n", None),
        (
            1,
            "tree\na.py\nb.py\n\nAuto-merging a.py\nCONFLICT (content)\n",
            "conflicts with origin/main: a.py, b.py",
        ),
        (128, "", "merge-tree not checked: fatal: bad object"),
    ],
)
def test_merge_tree_reads_git_exit_status(monkeypatch, code, stdout, expected):
    """git merge-tree exit 0 is clean, 1 lists conflicts, other is unchecked."""
    calls = []

    def fake_run(args, limit):
        calls.append(args[:2])
        if args[1] == "fetch":
            return subprocess.CompletedProcess(args, 0, "", "")
        return subprocess.CompletedProcess(args, code, stdout, "fatal: bad object\n")

    monkeypatch.setattr(pr_ready, "run", fake_run)
    assert pr_ready.git_merge_tree(5, "abc") == expected
    assert calls == [["git", "fetch"], ["git", "merge-tree"]]


def test_failed_aggregate_is_not_ready():
    """Failed jobs and the aggregates they fail are all named."""
    lines, verdict = judge("failed-aggregate")
    assert verdict == (
        "NOT READY: stewardship-compose failure; stewardship-compose-core failure; "
        "stewardship-postgresql failure; stewardship-postgresql-shard (1) failure"
    )
    # Before #2797's plan line, engines come from the job names.
    assert "browser engines: chromium firefox webkit; label" in "\n".join(lines)


def test_the_decision_line_shows_whether_validate_ran_its_whole_suite():
    """A release pull request's run shows baseline=false: its validate ran
    only the tests that read the release files (#3334). An older log,
    without the line, shows it unknown."""
    lines, _ = judge("green")
    assert any(
        line.startswith("decision outputs: ") and " baseline=? " in line
        for line in lines
    )
    number, responses = load("green")
    (log,) = [path for path in responses if path.endswith("/logs")]
    responses[log] = [*responses[log], "2026-12-17T01:00:00Z baseline=false"]
    lines, _ = judge(responses=responses, number=number)
    shown = next(line for line in lines if line.startswith("decision outputs: "))
    assert "operational=true baseline=false sync=true" in shown


def test_merge_conflict_and_draft_are_reasons():
    """A merge-tree conflict and a draft PR each block an otherwise green PR."""
    number, responses = load("green")
    responses[f"{REPO}/pulls/{number}"]["draft"] = True
    _, verdict = judge(
        responses=responses,
        number=number,
        merge=lambda n, sha: "conflicts with origin/main: a.py",
    )
    assert verdict == (
        "NOT READY: PR is a draft (its heavy jobs do not run); "
        "conflicts with origin/main: a.py"
    )


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        (
            "2026-12-06T16:44:45.8269738Z sync_image=false",
            ({"sync_image": "false"}, None),
        ),
        ("2026-12-17T01:00:00Z baseline=false", ({"baseline": "false"}, None)),
        (
            "2026-12-06T16:44:46Z CI_BROWSER_PLAN pull_request: 4 job(s) "
            "testing chromium",
            ({}, (4, "chromium")),
        ),
        ("2026-12-06T16:44:45Z echo sync=true", ({}, None)),
        # A later step echoing an output line does not override the classifier.
        ("T1 sync=false\nT2 sync=true", ({"sync": "false"}, None)),
    ],
)
def test_decision_outputs_parse_only_printed_lines(line, expected):
    """Only the classifier's own lines and the plan line count as outputs."""
    assert pr_ready.decision_outputs(line) == expected


@pytest.mark.parametrize(
    ("log", "expected"),
    [
        ("T CI_SYNC_BROWSER_PLAN pull_request: 2 job(s) testing chromium", "chromium"),
        (
            "T CI_SYNC_BROWSER_PLAN pull_request: 8 job(s) testing "
            "chromium firefox webkit",
            "chromium firefox webkit",
        ),
        ("T sync_browser=false", "none (sync_browser=false)"),
        ("T CI_BROWSER_PLAN pull_request: 4 job(s) testing chromium", "unknown"),
    ],
)
def test_syncs_browser_engines_are_reported(log, expected):
    """Sync's own plan line (#3334) is reported, never Stewardship's, nor
    the engines at all when the filter skipped the jobs."""
    outputs, _ = pr_ready.decision_outputs(log)
    plan = pr_ready.report_line(log, pr_ready.SYNC_PLAN_LINE)
    assert pr_ready.sync_engines_line([], outputs, plan) == (
        f"Sync browser engines: {expected}"
    )


def test_the_engines_label_and_plan_line_are_the_ones_ci_uses(capsys, tmp_path):
    """pr_ready's label is Stewardship's constant, and it reads the line
    tools/ci/sync_browser.py really prints."""
    from parishkit.stewardship.quality_sharding import ALL_ENGINES_LABEL

    assert pr_ready.ALL_ENGINES_LABEL == ALL_ENGINES_LABEL
    spec = importlib.util.spec_from_file_location(
        "ci_sync_browser", ROOT / "tools" / "ci" / "sync_browser.py"
    )
    tool = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(tool)
    assert tool.main(["--event", "pull_request", "--output", str(tmp_path / "o")]) == 0
    line = f"2026-12-17T00:00:00Z {capsys.readouterr().out}"
    assert pr_ready.report_line(line, pr_ready.SYNC_PLAN_LINE) == "chromium"


def test_main_exit_status_follows_the_verdict(monkeypatch, capsys):
    """main prints the report and exits 0 READY, 1 NOT READY, 3 WAIT."""
    for name, status in (("green", 0), ("failed-aggregate", 1), ("pending", 3)):
        number, responses = load(name)
        monkeypatch.setattr(pr_ready, "gh", fetcher(responses))
        assert pr_ready.main([str(number), "--no-merge-tree"]) == status
        assert capsys.readouterr().out.splitlines()[-1].split(":")[0] in pr_ready.EXIT


def test_every_ci_job_is_modelled():
    """pr_ready knows how to judge a skip of every ci.yml job, and names no
    job ci.yml lacks (#2814): a new job would otherwise read NOT READY as
    an unmodelled skip until someone added it here. decide and validate
    never skip, and main-tree-evidence runs on pushes only."""
    import yaml

    jobs = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())["jobs"]
    groups = (
        pr_ready.AGGREGATES,
        pr_ready.AGGREGATED,
        pr_ready.UNGATED,
        pr_ready.PULL_REQUEST_CHECKS,
        pr_ready.DECISION_JOBS,
        ("main-tree-evidence",),
    )
    named = [name for group in groups for name in group]
    assert len(named) == len(set(named))
    assert set(named) == set(jobs)


def test_shadow_database_selection_is_reported_not_judged():
    """validate's CI_DATABASE_SHADOW line (#2844) is printed; it never
    changes the verdict, since every database test still ran."""
    number, responses = load("green")
    log = next(path for path in responses if path.endswith("/logs"))
    line = (
        "CI_DATABASE_SHADOW subset: 15 of 9,219 known tests in 3 of 412 files, "
        "about 60 of 41,000 estimated seconds, about 2 of 11 jobs; strict "
        "rules: all; selector 21 s"
    )
    responses[log] = [*responses[log], f"2026-12-08T10:00:00Z {line}"]
    lines, verdict = judge(responses=responses, number=number)
    assert verdict == "READY"
    shown = line.split("CI_DATABASE_SHADOW ", 1)[1]
    assert f"database selection (shadow, not applied): {shown}" in lines
    lines, verdict = judge("green")
    assert "database selection (shadow, not applied): none" in lines
    # Only a line that starts with the timestamp and the token counts: not
    # an echo, nor test output quoting it.
    for other in (
        "T echo CI_DATABASE_SHADOW all: x",
        "2026-12-08T10:00:01Z E   assert 'CI_DATABASE_SHADOW all: x'",
        "2026-12-08T10:00:01Z FAILED t - CI_DATABASE_SHADOW subset: 1 of 2",
    ):
        assert pr_ready.report_line(other) is None, other
    assert pr_ready.report_line(f"T0 {line}\nT1 x CI_DATABASE_SHADOW all: y") == (shown)


def test_own_diff_shadow_selection_is_printed_next_to_the_other():
    """validate's CI_DATABASE_SHADOW_OWN line (#2844 step 2) is printed
    right after the CI_DATABASE_SHADOW one, and neither is mistaken for the
    other; it never changes the verdict."""
    number, responses = load("green")
    log = next(path for path in responses if path.endswith("/logs"))
    shadow = "CI_DATABASE_SHADOW all: map from run 7 (abc): ci.yml always runs"
    own = (
        "CI_DATABASE_SHADOW_OWN subset: 3 of 8,776 known tests in 1 of 677 "
        "files, about 9 of 27,736 estimated seconds, about 2 of 11 jobs; "
        "strict rules: all; own diff added 1 s"
    )
    responses[log] = [
        *responses[log],
        f"2026-12-09T10:00:00Z {own}",
        f"2026-12-09T10:00:00Z {shadow}",
    ]
    lines, verdict = judge(responses=responses, number=number)
    assert verdict == "READY"
    first = lines.index(
        f"database selection (shadow, not applied): {shadow.split(' ', 1)[1]}"
    )
    assert lines[first + 1] == (
        f"database selection, own diff (shadow, not applied): {own.split(' ', 1)[1]}"
    )
    lines, verdict = judge("green")
    assert "database selection, own diff (shadow, not applied): none" in lines
    own_line = pr_ready.SHADOW_OWN_LINE
    assert pr_ready.report_line(f"T {own}") is None
    assert pr_ready.report_line(f"T {shadow}", own_line) is None
    assert pr_ready.report_line(f"T echo {own}", own_line) is None
    assert (
        pr_ready.report_line("T CI_DATABASE_SHADOW_OWN misses: 1 of 2 failed", own_line)
        is None
    )


def test_help_check_line_is_reported_for_the_reviewer():
    """The help-check job's CI_HELP_CHECK line (#3017) is printed with the
    topics it names; the job's failure is the reason, so the line itself
    judges nothing, and its skip (a Sync or Statements change alone) is
    fine. Only the line right after the timestamp counts, not the hint or
    test output quoting it."""
    number, responses = load("green")
    jobs = jobs_of(responses)
    line = "CI_HELP_CHECK ok: changed or checked: mail-queue, sent-mail"
    jobs.append(
        {"id": 7, "name": "help-check", "status": "completed", "conclusion": "success"}
    )
    responses[f"{REPO}/actions/jobs/7/logs"] = [
        "2026-12-11T10:00:00Z E   assert 'CI_HELP_CHECK fail: x'",
        f"2026-12-11T10:00:00Z {line}",
    ]
    lines, verdict = judge(responses=responses, number=number)
    assert verdict == "READY"
    assert "help check: ok: changed or checked: mail-queue, sent-mail" in lines
    jobs[-1]["conclusion"] = "failure"
    lines, verdict = judge(responses=responses, number=number)
    assert verdict == "NOT READY: help-check failure"
    jobs[-1]["conclusion"] = "skipped"
    lines, verdict = judge(responses=responses, number=number)
    assert verdict == "READY"
    assert "help check: none" in lines
    reason = "not gated; skipped for a Sync or Statements change alone"
    assert f"skipped     help-check  ({reason})" in "\n".join(lines)


def created(responses, when):
    """Set the creation time of every run on a fixture's head to WHEN."""
    body = next(body for path, body in responses.items() if "/runs?head_sha=" in path)
    for run in body["workflow_runs"]:
        run["created_at"] = when


def test_the_commit_message_check_must_pass():
    """The commits job (#3241) runs on every pull request and the branch
    ruleset requires it, so its failure, its skip, or its absence from a
    finished run created since the check reached main is a reason, and a
    running one is waited for."""
    number, responses = load("green")
    created(responses, pr_ready.COMMITS_CHECK_SINCE)
    jobs = jobs_of(responses)
    (commits,) = [job for job in jobs if job["name"] == "commits"]
    lines, verdict = judge(responses=responses, number=number)
    assert verdict == "READY"
    assert "  success     commits" in lines
    commits["conclusion"] = "failure"
    assert judge(responses=responses, number=number)[1] == (
        "NOT READY: commits failure"
    )
    commits["conclusion"] = "skipped"
    lines, verdict = judge(responses=responses, number=number)
    assert verdict == "NOT READY: commits skipped"
    assert "  skipped     commits  (SKIPPED: it runs on every pull request)" in lines
    commits.update(status="in_progress", conclusion=None)
    assert judge(responses=responses, number=number)[1].startswith("WAIT: ")
    jobs.remove(commits)
    body = next(body for path, body in responses.items() if "/jobs?" in path)
    body["total_count"] -= 1
    assert judge(responses=responses, number=number)[1] == (
        "NOT READY: commits missing"
    )


def test_a_run_from_before_the_commit_message_check_is_not_held_to_it():
    """A run created before the commits job reached main (#3241 review A
    P3-8) used a workflow without it, so its absence is reported but is
    no reason: open pull requests need no new run just for it. A run from
    then that has the job is still judged by it."""
    number, responses = load("green")
    created(responses, "2026-12-15T23:59:59Z")
    jobs = jobs_of(responses)
    (commits,) = [job for job in jobs if job["name"] == "commits"]
    jobs.remove(commits)
    body = next(body for path, body in responses.items() if "/jobs?" in path)
    body["total_count"] -= 1
    lines, verdict = judge(responses=responses, number=number)
    assert verdict == "READY"
    assert "  absent      commits  (the run predates this check)" in lines
    jobs.append({**commits, "conclusion": "failure"})
    body["total_count"] += 1
    assert judge(responses=responses, number=number)[1] == (
        "NOT READY: commits failure"
    )


def test_the_check_since_time_is_the_workflow_cut_over():
    """pr_ready's COMMITS_CHECK_SINCE is ci.yml's grandfathering cut-over,
    which the coordinator sets to the check's merge time: the two move
    together."""
    workflow = (ROOT / ".github/workflows/ci.yml").read_text()
    assert f'GRANDFATHER_OPENED_BEFORE: "{pr_ready.COMMITS_CHECK_SINCE}"' in workflow
    assert pr_ready.PULL_REQUEST_CHECKS == {"commits": pr_ready.COMMITS_CHECK_SINCE}


def test_template_aware_shadow_selections_follow_the_others():
    """validate's CI_DATABASE_SHADOW_TEMPLATE and ..._OWN_TEMPLATE lines
    (#2844 step 2) are printed after the own-diff line, each under its own
    label; no line is mistaken for another, and the verdict is unchanged."""
    number, responses = load("green")
    log = next(path for path in responses if path.endswith("/logs"))
    shadow = "CI_DATABASE_SHADOW all: map from run 7 (abc): x.html no coverage"
    own = "CI_DATABASE_SHADOW_OWN all: own diff: x.html has no coverage record"
    template = "CI_DATABASE_SHADOW_TEMPLATE all: drift; template rules added 1 s"
    own_template = (
        "CI_DATABASE_SHADOW_OWN_TEMPLATE subset: 3 of 8,776 known tests in 1 "
        "of 677 files, about 9 of 27,736 estimated seconds, about 2 of 11 "
        "jobs; refined rules: all; template rules added 1 s"
    )
    responses[log] = [
        *responses[log],
        *(f"2026-12-10T10:00:00Z {line}" for line in (own_template, template)),
        *(f"2026-12-10T10:00:00Z {line}" for line in (own, shadow)),
    ]
    lines, verdict = judge(responses=responses, number=number)
    assert verdict == "READY"
    first = lines.index(
        f"database selection, own diff (shadow, not applied): {own.split(' ', 1)[1]}"
    )
    assert lines[first + 1 : first + 3] == [
        "database selection, template rule (shadow, not applied): "
        + template.split(" ", 1)[1],
        "database selection, own diff, template rule (shadow, not applied): "
        + own_template.split(" ", 1)[1],
    ]
    lines, _ = judge("green")
    assert (
        "database selection, own diff, template rule (shadow, not applied): none"
        in lines
    )
    patterns = [pattern for pattern, _ in pr_ready.SHADOW_LINES]
    for text in (shadow, own, template, own_template):
        found = [p for p in patterns if pr_ready.report_line(f"T {text}", p)]
        assert len(found) == 1, text


def test_module_aware_shadow_selection_follows_the_template_aware_ones():
    """validate's CI_DATABASE_SHADOW_OWN_MODULE line (#2844 proposal 4) is
    printed last, under its own label; no other line is mistaken for it,
    nor it for another, and the verdict is unchanged."""
    number, responses = load("green")
    log = next(path for path in responses if path.endswith("/logs"))
    own_template = "CI_DATABASE_SHADOW_OWN_TEMPLATE all: forms.py changes code"
    module = (
        "CI_DATABASE_SHADOW_OWN_MODULE subset: 3 of 8,776 known tests in 1 "
        "of 677 files, about 9 of 27,736 estimated seconds, about 2 of 11 "
        "jobs; template rules: all; module rules added 1 s"
    )
    responses[log] = [
        *responses[log],
        *(f"2026-12-10T10:00:00Z {line}" for line in (module, own_template)),
    ]
    lines, verdict = judge(responses=responses, number=number)
    assert verdict == "READY"
    first = lines.index(
        "database selection, own diff, template rule (shadow, not applied): "
        + own_template.split(" ", 1)[1]
    )
    assert lines[first + 1] == (
        "database selection, own diff, module rule (shadow, not applied): "
        + module.split(" ", 1)[1]
    )
    lines, _ = judge("green")
    assert (
        "database selection, own diff, module rule (shadow, not applied): none" in lines
    )
    patterns = [pattern for pattern, _ in pr_ready.SHADOW_LINES]
    for text in (own_template, module):
        found = [p for p in patterns if pr_ready.report_line(f"T {text}", p)]
        assert len(found) == 1, text
    assert (
        pr_ready.report_line(
            "T CI_DATABASE_SHADOW_OWN_MODULE misses: 1 of 2 failed",
            pr_ready.SHADOW_OWN_MODULE_LINE,
        )
        is None
    )


APPLIED_OWN = (
    "CI_DATABASE_SHADOW_OWN subset: 0 of 8,840 known tests in 0 of 680 "
    "files, about 0 of 27,900 estimated seconds, about 2 of 11 jobs; strict "
    "rules: all; own diff added 0 s"
)
APPLIED = (
    "CI_DATABASE_APPLY carriers only: the pull request's own diff selects "
    "no database test and changes no Python under src/ and no template, so "
    "only shard jobs 1-2 (the non-database baseline) run and jobs 3-11 "
    "never start; complete pull-request evidence, never release evidence"
)


def carriers_only_run(apply_line=APPLIED):
    """The green fixture as a carriers-only run (#2844): its non-carrier
    shard jobs never started, so the API lists none of them, and validate
    logged the own-diff and CI_DATABASE_APPLY lines."""
    number, responses = load("green")
    log = next(path for path in responses if path.endswith("/logs"))
    responses[log] = [
        *responses[log],
        *(f"2026-12-11T10:00:00Z {line}" for line in (APPLIED_OWN, apply_line)),
    ]
    body = next(body for path, body in responses.items() if "/jobs?" in path)
    body["jobs"] = [
        job
        for job in body["jobs"]
        if not job["name"].startswith("stewardship-postgresql-shard (")
        or job["name"]
        in ("stewardship-postgresql-shard (1)", "stewardship-postgresql-shard (2)")
    ]
    body["total_count"] = len(body["jobs"])
    return number, responses


def test_a_carriers_only_run_is_complete_pull_request_evidence():
    """A run that applied the empty own-diff selection (#2844) ran only the
    carrier shard jobs; with its aggregate passed it is READY, and the
    report names the own-diff decision as applied and says the missing
    shard jobs are by design."""
    number, responses = carriers_only_run()
    lines, verdict = judge(responses=responses, number=number)
    assert verdict == "READY"
    text = "\n".join(lines)
    assert "missing" not in text
    shards = [line for line in lines if "stewardship-postgresql-shard (" in line]
    assert len(shards) == 2
    assert (
        "database selection, own diff (APPLIED: carrier shard jobs only): "
        + APPLIED_OWN.split(" ", 1)[1]
    ) in lines
    # Only the own-diff decision applied; the others stay shadow.
    assert "database selection (shadow, not applied): none" in lines
    assert (
        "database selection, own diff, template rule (shadow, not applied): none"
        in (lines)
    )
    at = lines.index(f"database shard jobs: {APPLIED.split(' ', 1)[1]}")
    assert "complete pull-request evidence" in lines[at + 1]
    assert "never release evidence" in lines[at + 1]


def test_a_carriers_only_run_still_needs_its_aggregate():
    """The applied decision explains the missing jobs; it never overrides
    the stewardship-postgresql aggregate, which judges them."""
    number, responses = carriers_only_run()
    body = next(body for path, body in responses.items() if "/jobs?" in path)
    gate = next(job for job in body["jobs"] if job["name"] == "stewardship-postgresql")
    gate["conclusion"] = "failure"
    _, verdict = judge(responses=responses, number=number)
    assert verdict.startswith("NOT READY: stewardship-postgresql failure")


def test_a_whole_group_decision_is_reported_without_the_note():
    """A CI_DATABASE_APPLY whole-group line is reported as it is; the
    own-diff decision stays shadow, and no note excuses missing jobs. A
    run without the line (older, or its database group skipped) reports
    none."""
    whole = (
        "CI_DATABASE_APPLY whole group: the own diff changes "
        "src/parishkit/stewardship/forms.py, Python under src/; every shard job runs"
    )
    number, responses = carriers_only_run(whole)
    lines, _ = judge(responses=responses, number=number)
    assert f"database shard jobs: {whole.split(' ', 1)[1]}" in lines
    assert (
        "database selection, own diff (shadow, not applied): "
        + APPLIED_OWN.split(" ", 1)[1]
    ) in lines
    assert not [line for line in lines if "by design" in line]
    lines, _ = judge("green")
    assert "database shard jobs: none" in lines


APPLIED_SUBSET = (
    "CI_DATABASE_APPLY subset: 41 of 8,967 tests, 3 jobs (jobs 4-11 never "
    "start); 41 mapped tests; complete pull-request evidence, never release "
    "evidence"
)
OWN_TEMPLATE = "CI_DATABASE_SHADOW_OWN_TEMPLATE subset: 41 of 8,967 known tests; x"


def applied_run(apply_line=APPLIED_SUBSET, jobs=3):
    """The green fixture as a run that applied its own diff's
    template-aware selection (#2844): shard jobs 1 to ``jobs`` ran."""
    number, responses = load("green")
    log = next(path for path in responses if path.endswith("/logs"))
    responses[log] = [
        *responses[log],
        *(f"2026-12-12T10:00:00Z {line}" for line in (OWN_TEMPLATE, apply_line)),
    ]
    body = next(body for path, body in responses.items() if "/jobs?" in path)
    body["jobs"] = [
        job
        for job in body["jobs"]
        if not job["name"].startswith("stewardship-postgresql-shard (")
        or int(job["name"].split("(")[1].rstrip(")")) <= jobs
    ]
    body["total_count"] = len(body["jobs"])
    return number, responses


def test_an_applied_selection_is_complete_pull_request_evidence():
    """A run whose own-diff template-aware selection applied ran only the
    shard jobs it planned; with its aggregate passed it is READY, the
    report prints "N of M tests, J jobs" and no shadow line for the
    applied rule (#2844)."""
    number, responses = applied_run()
    lines, verdict = judge(responses=responses, number=number)
    assert verdict == "READY"
    assert f"database shard jobs: {APPLIED_SUBSET.split(' ', 1)[1]}" in lines
    assert not [line for line in lines if "own diff, template rule" in line]
    assert [line for line in lines if "only its database tests ran" in line]
    shards = [line for line in lines if "stewardship-postgresql-shard (" in line]
    assert len(shards) == 3


@pytest.mark.parametrize("jobs", [2, 4, 10])
def test_shard_jobs_other_than_the_planned_ones_are_not_ready(jobs):
    """The shard jobs that ran must be exactly jobs 1 to J of the applied
    line, never a job skipped or added for any other reason (#2844)."""
    number, responses = applied_run(jobs=jobs)
    _, verdict = judge(responses=responses, number=number)
    assert verdict.startswith("NOT READY: ")
    assert (
        f"stewardship-postgresql-shard: {jobs} jobs ran, but the applied "
        "selection planned jobs 1 to 3"
    ) in verdict


def test_a_running_applied_selection_waits_for_its_shard_jobs():
    """While the run is in progress, shard jobs not created yet are
    pending, never a mismatch with the applied plan (#2844 reviews)."""
    number, responses = applied_run(jobs=2)
    run = next(body for path, body in responses.items() if "head_sha=" in path)
    run["workflow_runs"][0].update(status="in_progress", conclusion=None)
    _, verdict = judge(responses=responses, number=number)
    assert verdict.startswith("WAIT: ")
    assert "planned jobs" not in verdict


def labelled(responses, number):
    """Add the ``ci: all-database`` label to a fixture's PR."""
    pull = responses[f"{REPO}/pulls/{number}"]
    pull["labels"] = [*pull["labels"], {"name": "ci: all-database"}]


def test_a_narrowed_run_under_the_all_database_label_is_not_ready():
    """The label is read when a run starts, and adding it starts none: a
    pull request that now carries it but whose run applied a subset has
    not run every database test (#2844 reviews, L1)."""
    number, responses = applied_run()
    lines, verdict = judge(responses=responses, number=number)
    assert verdict == "READY"
    assert "label 'ci: all-database': not set" in lines
    labelled(responses, number)
    lines, verdict = judge(responses=responses, number=number)
    assert "label 'ci: all-database': set" in lines
    assert verdict == (
        "NOT READY: the PR carries 'ci: all-database', but this run ran only "
        "a selection of the database tests (push or close and reopen to run "
        "them all)"
    )
    # A run that ran every database test under the label is ready.
    whole = (
        "CI_DATABASE_APPLY all: the pull request carries the 'ci: all-database' "
        "label; every shard job runs"
    )
    number, responses = applied_run(whole, jobs=99)
    labelled(responses, number)
    assert judge(responses=responses, number=number)[1] == "READY"


def test_the_all_database_label_matches_the_selectors():
    """pr_ready's label is the one quality_select applies."""
    from parishkit.stewardship import quality_select

    assert pr_ready.ALL_DATABASE_LABEL == quality_select.ALL_DATABASE_LABEL


def test_an_applied_whole_group_is_reported_as_it_is():
    """An "all: reason" line is printed as it is, and every shard job ran."""
    whole = (
        "CI_DATABASE_APPLY all: the pull request carries the label; every "
        "shard job runs"
    )
    # Every shard job the fixture holds.
    number, responses = applied_run(whole, jobs=99)
    lines, verdict = judge(responses=responses, number=number)
    assert verdict == "READY"
    assert f"database shard jobs: {whole.split(' ', 1)[1]}" in lines
    assert not [line for line in lines if "by design" in line]
    assert not [line for line in lines if "only its database tests ran" in line]


def test_the_apply_line_is_told_apart_from_the_shadow_lines():
    """Only the selector's own CI_DATABASE_APPLY line counts, and no shadow
    pattern matches it nor it a shadow line."""
    assert (
        pr_ready.report_line(f"T {APPLIED}", pr_ready.APPLY_LINE)
        == (APPLIED.split(" ", 1)[1])
    )
    for pattern, _ in pr_ready.SHADOW_LINES:
        assert pr_ready.report_line(f"T {APPLIED}", pattern) is None
    for text in (
        APPLIED_OWN,
        f"echo {APPLIED}",
        "CI_DATABASE_APPLY maybe: x",
    ):
        assert pr_ready.report_line(f"T {text}", pr_ready.APPLY_LINE) is None


HEAD = "d33bd6f7a842c2ae5a50e481308db967308377ce"
BASE = "fafe5a72dc200291dd24654e890f44127fe0361d"
CHECKOUT = f"HEAD is now at 3572826 Merge {HEAD} into {BASE}"
# behind_main_lines' label for its one-line notes.
CHANGES = "main's source and test changes since this run's base"


def clean_merge(number, sha):
    """Stand for a merge-tree check that found no conflict."""
    return None


def behind(responses, number, main_changes, checkout=CHECKOUT, merge=clean_merge):
    """Judge with checkout's line in validate's log, ``merge`` for the
    merge-tree check and ``main_changes`` standing for git (#3211);
    return lines and verdict."""
    log = next(path for path in responses if path.endswith("/logs"))
    if checkout:
        responses[log] = [f"2026-12-14T19:02:42Z {checkout}", *responses[log]]
    return pr_ready.check(
        number,
        fetch=fetcher(responses),
        merge_tree=merge,
        main_changes=main_changes,
    )


def warning_of(lines):
    """Return the WARNING line and the indented lines that follow it."""
    at = next(i for i, line in enumerate(lines) if line.startswith("WARNING: "))
    end = next(
        (i for i in range(at + 1, len(lines)) if not lines[i].startswith("  ")),
        len(lines),
    )
    return lines[at:end]


HEADER = (
    f"WARNING: this run tested this pull request on main at {BASE[:12]}, and "
    "origin/main has since changed 12 source or test file(s) it never ran "
    "with; this matters most for a narrowed run like this one, because "
    "fewer database tests ran:"
)
MERGE_IN = (
    "  to test them together, merge main in (a new run of this pull "
    "request's own selection on current main"
)


@pytest.mark.parametrize(
    ("run", "remedies"),
    [
        (
            applied_run,
            f"{MERGE_IN}) or add the 'ci: all-database' label and push or close "
            "and reopen (every database test); or merge anyway if the changes "
            "cannot interact",
        ),
        (
            carriers_only_run,
            f"{MERGE_IN}; the 'ci: all-database' label adds nothing to a "
            "carriers-only run); or merge anyway if the changes cannot interact",
        ),
    ],
)
def test_a_narrowed_run_behind_main_warns(run, remedies):
    """A narrowed run whose base lacks main's later changes gets a WARNING
    listing the first ten files on their own lines, a count and what to do,
    never a reason (#3211). git is asked after merge-tree's fetch, for the
    test merge commit's parent; the label is offered only where it runs
    more."""
    files = [f"src/parishkit/m{n}.py" for n in range(12)]
    calls = []

    def merge(number, sha):
        calls.append("merge_tree")

    def main_changes(base):
        calls.append(("main_changes", base))
        return files

    number, responses = run()
    lines, verdict = behind(responses, number, main_changes, merge=merge)
    assert verdict == "READY"
    assert calls == ["merge_tree", ("main_changes", BASE)]
    assert warning_of(lines) == [
        HEADER,
        *(f"  {path}" for path in files[:10]),
        "  and 2 more",
        remedies,
    ]


def test_ten_or_fewer_files_get_no_count():
    """Up to ten files are all listed, with no "and N more" line."""
    number, responses = applied_run()
    lines, _ = behind(responses, number, lambda base: ["src/a.py"])
    assert warning_of(lines)[1:-1] == ["  src/a.py"]


def test_a_run_that_did_not_narrow_never_warns():
    """A whole-group run, or one with no CI_DATABASE_APPLY line, gets no
    line and git is not asked: only narrowed runs warn, to avoid noise."""
    whole = "CI_DATABASE_APPLY all: the PR carries the label; every shard job runs"
    for number, responses in (applied_run(whole, jobs=99), load("green")):
        lines, verdict = behind(responses, number, lambda base: pytest.fail(base))
        assert verdict == "READY"
        assert not [line for line in lines if CHANGES in line or "WARNING" in line]


def test_no_change_on_main_gives_no_warning():
    """Nothing main changed that the warning counts gives a "none" line,
    the evidence that the check ran."""
    number, responses = applied_run()
    lines, verdict = behind(responses, number, lambda base: [])
    assert verdict == "READY"
    assert f"{CHANGES} {BASE[:12]}: none" in lines
    assert not [line for line in lines if line.startswith("WARNING")]


def test_git_counts_source_templates_and_stewardship_tests(monkeypatch):
    """git_main_changes asks git, with top-anchored pathspecs that work from
    any directory, for main's changes since the base, and counts Python
    and templates under src/ and Python under tests/stewardship/; CSS,
    fixtures, other trees and Sync's or Statements' own changes do not
    count."""
    calls = []
    out = "\0".join(
        [
            "src/a/b.py",
            "src/a/templates/a/page.html",
            "src/a/site.css",
            "src/parishkit/sync/views.py",
            "src/parishkit/sync/templates/sync/page.html",
            "src/parishkit/statements/pdf.py",
            "tests/stewardship/database/test_x.py",
            "tests/stewardship/fixtures/data.json",
            "",
        ]
    )

    def fake_run(args, limit):
        calls.append(args)
        return subprocess.CompletedProcess(args, 0, out, "")

    monkeypatch.setattr(pr_ready, "run", fake_run)
    assert GIT_MAIN_CHANGES(BASE) == [
        "src/a/b.py",
        "src/a/templates/a/page.html",
        "tests/stewardship/database/test_x.py",
    ]
    assert calls[0][-5:] == [
        BASE,
        "origin/main",
        "--",
        ":(top)src/",
        ":(top)tests/stewardship/",
    ]
    for path in ("tests/sync/test_y.py", "docs/x.py", "tools/ci/pr_ready.py"):
        assert not pr_ready.main_change_counts(path), path


def test_a_failing_git_diff_names_gits_error(monkeypatch):
    """A failing git diff raises with git's stderr on one line."""
    monkeypatch.setattr(
        pr_ready,
        "run",
        lambda args, limit: subprocess.CompletedProcess(
            args, 128, "", f"fatal: bad object {BASE}\n  hint\n"
        ),
    )
    with pytest.raises(RuntimeError) as error:
        GIT_MAIN_CHANGES(BASE)
    assert str(error.value) == f"git diff failed: fatal: bad object {BASE} hint"


def raise_error(error):
    """Return a main_changes that raises ERROR, as a failing git would."""

    def main_changes(base):
        raise error

    return main_changes


@pytest.mark.parametrize(
    ("checkout", "main_changes", "note"),
    [
        (None, pytest.fail, "no base in the run's log"),
        # A checkout that is not GitHub's test merge commit names no base.
        (
            "HEAD is now at 3572826 Fix a thing",
            pytest.fail,
            "no base in the run's log",
        ),
        (
            CHECKOUT,
            raise_error(RuntimeError("git diff failed: fatal: bad object x")),
            "git diff failed: fatal: bad object x",
        ),
        (
            CHECKOUT,
            raise_error(RuntimeError("git diff timed out after 300s")),
            "git diff timed out after 300s",
        ),
        (
            CHECKOUT,
            raise_error(UnicodeDecodeError("utf-8", b"\xff", 0, 1, "bad byte")),
            "'utf-8' codec can't decode byte 0xff in position 0: bad byte",
        ),
    ],
)
def test_unavailable_data_gives_a_note_and_the_same_verdict(
    checkout, main_changes, note
):
    """No base in the log, or a git diff that fails, times out or prints a
    name that is not UTF-8, gives a short note: no warning, no reason, the
    same verdict (#3211)."""
    number, responses = applied_run()
    lines, verdict = behind(responses, number, main_changes, checkout)
    assert verdict == "READY"
    assert f"{CHANGES}: not checked ({note})" in lines
    assert not [line for line in lines if line.startswith("WARNING")]


def test_a_failed_fetch_skips_the_check():
    """When merge-tree's fetch failed, origin/main may be stale, so git is
    not asked: a note, and the fetch failure stays the reason."""
    number, responses = applied_run()

    def merge(number, sha):
        return f"{pr_ready.FETCH_FAILED}: network down"

    lines, verdict = behind(responses, number, pytest.fail, merge=merge)
    assert verdict == f"NOT READY: {pr_ready.FETCH_FAILED}: network down"
    assert (
        f"{CHANGES}: not checked (the fetch failed; origin/main may be stale)" in lines
    )
    assert not [line for line in lines if line.startswith("WARNING")]


def test_no_merge_tree_skips_the_check():
    """--no-merge-tree (merge_tree None) needs no checkout, so the
    behind-main check, which needs merge-tree's fetch, is skipped too."""
    number, responses = applied_run()
    lines, verdict = behind(responses, number, pytest.fail, merge=None)
    assert verdict == "READY"
    assert not [line for line in lines if CHANGES in line or "WARNING" in line]


def test_the_warning_never_changes_the_exit_status(monkeypatch, capsys):
    """main exits as the verdict says, warning or not."""
    number, responses = applied_run()
    log = next(path for path in responses if path.endswith("/logs"))
    responses[log] = [f"T {CHECKOUT}", *responses[log]]
    monkeypatch.setattr(pr_ready, "gh", fetcher(responses))
    monkeypatch.setattr(pr_ready, "git_merge_tree", lambda n, sha: None)
    monkeypatch.setattr(pr_ready, "git_main_changes", lambda base: ["src/a.py"])
    assert pr_ready.main([str(number)]) == 0
    out = capsys.readouterr().out.splitlines()
    assert out[-1] == "READY"
    assert [line for line in out if line.startswith("WARNING: ")]


def test_the_guide_describes_the_warning():
    """The test-efficiency guide says what the warning means, what counts
    and what to do."""
    # One string, as the other readers of this guide write it: pieces would
    # name the docs/guides root, which test_ci_affected.py's
    # DOCS_ROOT_NAMERS review reserves for tree walkers (#2860).
    guide = (ROOT / "docs/guides/stewardship-test-efficiency.md").read_text()
    text = " ".join(guide.split())
    for phrase in (
        "tested the pull request on `main` as it was when the run started",
        "Python and templates under `src/` and Python under `tests/stewardship/`",
        "never changes the verdict or exit status",
        "add the `ci: all-database` label",
        "`--no-merge-tree` skips it",
    ):
        assert phrase in text, phrase
