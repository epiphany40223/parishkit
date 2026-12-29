"""Path-based CI skipping must only ever skip work a change cannot affect."""

import ast
import functools
import itertools
import json
import os
import shlex
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest
import yaml

from parishkit.stewardship import quality_paths as paths
from parishkit.stewardship.quality_sharding import PULL_REQUEST_PARTITIONS as FULL
from parishkit.stewardship.quality_sharding import carriers, database_plan, job_count

from .source_scope import tracked_paths

ROOT = Path(__file__).resolve().parents[2]
ALL = dict.fromkeys(paths.GROUPS, True)
NONE = dict.fromkeys(paths.GROUPS, False)
# Each protected gate: its (job result, path classification) variables, and
# the decide output (#3334) each classification variable reads.
GATES = {
    "stewardship-postgresql": {"SHARD_RESULT": ("PATH_RUN", "postgresql")},
    "stewardship-browser": {"BROWSER_RESULT": ("PATH_RUN", "browser")},
    "stewardship-compose": {
        "CORE_RESULT": ("CORE_RUN", "compose"),
        "OPERATIONAL_RESULT": ("OPERATIONAL_RUN", "operational"),
    },
}
# The database_skip_jobs values the selector writes (quality_select's
# main, from apply_decision with a pull request's whole count), as JSON
# integers: every shard job but the carriers, which hold the non-database
# baseline, for an empty selection at that count (carriers_only) ...
SKIP_ALL_BUT_CARRIERS = json.dumps(
    [{"job": job} for job in range(carriers(FULL) + 1, job_count(FULL) + 1)],
    separators=(",", ":"),
)
# ... and every job after those a smaller partition count needs: 6
# partitions are the carriers and one job of three.
SKIP_AFTER_SIX = json.dumps(
    [{"job": job} for job in range(job_count(6) + 1, job_count(FULL) + 1)],
    separators=(",", ":"),
)


def planned(event):
    """The gate's inputs for the plan decide makes for ``event`` (#4209)."""
    count, jobs = database_plan(event)
    return {"PARTITIONS": str(count), "SHARD_JOBS": json.dumps(jobs)}


def skip_matches(skip, count):
    """Whether ``skip`` is exactly the selector's value for ``count``
    partitions (decide's database_count), white space aside."""
    if count not in ("6", str(FULL)):
        return False
    expected = SKIP_ALL_BUT_CARRIERS if count == str(FULL) else SKIP_AFTER_SIX
    return "".join(skip.split()) == expected


# A gate's extra inputs and the values they can take: the PostgreSQL gate
# reads decide's database_skip_jobs (shard jobs a ready pull request's
# applied selection left out of the matrix, #2844), database_count (the
# partitions that selection is planned for) and database_selection beside
# its result and classification. Any value but the selector's own for the
# count (one naming a carrier, job 1 to 3, a job as a float, or the jobs of
# another count) is a selector fault the gate refuses (#2844 reviews 1 and
# 2).
EXTRA = {
    "stewardship-postgresql": {
        "SKIP_JOBS": (
            "",
            SKIP_ALL_BUT_CARRIERS,
            SKIP_AFTER_SIX,
            f'[{{"job":2}},{{"job":{job_count(FULL)}}}]',
            SKIP_ALL_BUT_CARRIERS.replace('"job":4}', '"job":4.0}'),
        ),
        "COUNT": (str(FULL), "6", ""),
        "SELECTION": ("subset", ""),
    },
    # The operational scenarios that ran (#4127). A missing value is in
    # test_only_a_ready_pull_request_passes_with_two_scenarios: a third one
    # here would double this table's time.
    # So is compose-core without its two long steps (#4271), in
    # test_only_a_pull_request_decided_two_passes_without_the_long_steps.
    "stewardship-compose": {
        "OPERATIONAL_RAN": ("all", "two"),
        "CORE_STEPS": ("success success",),
        "SCENARIOS": ("all",),
    },
}
# Where each extra input comes from.
EXTRA_SOURCES = {
    "SKIP_JOBS": "${{ needs.decide.outputs.database_skip_jobs }}",
    "COUNT": "${{ needs.decide.outputs.database_count }}",
    "SELECTION": "${{ needs.decide.outputs.database_selection }}",
    "PARTITIONS": "${{ needs.decide.outputs.database_partitions }}",
    "SHARD_JOBS": "${{ needs.decide.outputs.database_jobs }}",
    "OPERATIONAL_RAN": "${{ needs.stewardship-operational.outputs.scenarios }}",
    "CORE_STEPS": "${{ needs.stewardship-compose-core.outputs.long_steps }}",
    "SCENARIOS": "${{ needs.decide.outputs.operational_scenarios }}",
}
HEAVY = {
    "stewardship-postgresql-shard": "postgresql",
    "stewardship-browser-engine": "browser",
    "stewardship-compose-core": "compose",
    "stewardship-operational": "operational",
}
# (EVENT, DRAFT, JOBS, PRODUCT) contexts a gate can see. A pull request has
# no dispatch inputs and a dispatch has no draft flag; the crossed
# combinations prove that neither can unlock the other. Only a Sync-only
# dispatch of main skips Stewardship's jobs on purpose (#2208); each context
# is crossed with REFS.
CONTEXTS = (
    ("pull_request", "false", "", ""),
    ("pull_request", "true", "", ""),
    ("pull_request", "", "", ""),
    ("pull_request", "true", "affected", ""),
    ("pull_request", "true", "", "sync"),
    ("workflow_dispatch", "", "all", "all"),
    ("workflow_dispatch", "", "affected", "all"),
    ("workflow_dispatch", "", "", ""),
    ("workflow_dispatch", "false", "all", "all"),
    ("workflow_dispatch", "", "all", "stewardship"),
    ("workflow_dispatch", "", "all", "sync"),
    ("workflow_dispatch", "", "affected", "sync"),
    ("workflow_dispatch", "", "all", ""),
)


# The refs a gate can see: main, a branch, a pull request's merge ref, none.
REFS = ("refs/heads/main", "refs/heads/pr/topic", "refs/pull/1/merge", "")
# (DECIDE_RESULT, VALIDATE_RESULT) pairs for the truth tables: both passed,
# and validate failed beside the heavy jobs (#3334). Only two, since each
# multiplies the tables; test_gates_require_decide_and_validate has them all.
PREFLIGHT = (("success", "success"), ("success", "failure"))
# The result of a job a gate needs; empty stands for a missing one.
RESULTS = ("success", "failure", "cancelled", "skipped", "")


def workflow():
    """Load the real CI workflow."""
    return yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())


def gate_passes(env, pairs):
    """The gate contract: each job succeeded or was skipped on purpose.

    Nothing passes unless both preflight jobs, decide and validate, did: the
    heavy jobs need only decide, so their success says nothing of
    validate's (#3334). Nor does anything pass on a missing classification,
    even when every job ran and succeeded.

    A skip is intentional only in a ready pull request, an explicitly
    "affected" dispatch or a Sync-only dispatch of main, with that job's
    group classified false. Draft skips, a default or Stewardship dispatch,
    a Sync-only dispatch of any other ref (even an "affected" one: it skips
    Stewardship's jobs whatever its paths), failures and cancellations must
    all fail the gate.

    Shard jobs left out of the matrix (``SKIP_JOBS``, the PostgreSQL gate's
    only) are complete only in a ready pull request whose group ran and
    whose selection applied (``SELECTION`` subset, #2844), and only as the
    selector writes them for its partition count (``COUNT``,
    ``skip_matches``); anything else fails the gate, whatever the shards'
    result.

    An operational job that passed with two of its eight scenarios
    (``OPERATIONAL_RAN``, the compose gate's only) is enough for a ready pull
    request alone (#4127).
    """
    if not env["DECIDE_RESULT"] == env["VALIDATE_RESULT"] == "success":
        return False
    if any(env[run] not in ("true", "false") for run, _group in pairs.values()):
        return False
    allowed = (
        (env["EVENT"] == "pull_request" and env["DRAFT"] == "false")
        or (
            env["EVENT"] == "workflow_dispatch"
            and (env["JOBS"] == "affected" or env["PRODUCT"] == "sync")
        )
    ) and not (env["PRODUCT"] == "sync" and env["REF"] != "refs/heads/main")
    if env.get("SKIP_JOBS") and not (
        allowed
        and env["EVENT"] == "pull_request"
        and env["PATH_RUN"] == "true"
        and env["SELECTION"] == "subset"
        and skip_matches(env["SKIP_JOBS"], env["COUNT"])
    ):
        return False
    if (
        env.get("OPERATIONAL_RAN") == "two"
        and env["OPERATIONAL_RESULT"] == "success"
        and not (env["EVENT"] == "pull_request" and env["DRAFT"] == "false")
    ):
        return False
    return all(
        env[result] == "success"
        or (allowed and env[run] == "false" and env[result] == "skipped")
        for result, (run, _group) in pairs.items()
    )


def assert_gate_truth_table(step, pairs, extra=None):
    """Execute a gate step for every relevant input combination.

    ``extra`` maps the gate's other inputs (``EXTRA``) to their values.

    Thousands of combinations run in one shell, each in its own ``set -e``
    subshell that assigns every input, which is far faster than one Python
    subprocess apiece. Only PATH is inherited, so a CI runner's
    GITHUB_OUTPUT can never receive the gate's output.
    """
    domains = {
        **dict.fromkeys(pairs, RESULTS),
        **dict.fromkeys((run for run, _ in pairs.values()), ("true", "false", "")),
        "PREFLIGHT": PREFLIGHT,
        "CONTEXT": CONTEXTS,
        "REF": REFS,
        **(extra or {}),
    }
    assert set(step["env"]) == set(domains) - {"CONTEXT", "PREFLIGHT"} | {
        "DECIDE_RESULT",
        "VALIDATE_RESULT",
        "EVENT",
        "DRAFT",
        "JOBS",
        "PRODUCT",
    } | (set(planned("")) if "SKIP_JOBS" in domains else set())
    names = list(domains)
    cases = []
    for values in itertools.product(*(domains[name] for name in names)):
        env = dict(zip(names, values, strict=True))
        env["EVENT"], env["DRAFT"], env["JOBS"], env["PRODUCT"] = env.pop("CONTEXT")
        env["DECIDE_RESULT"], env["VALIDATE_RESULT"] = env.pop("PREFLIGHT")
        # Always the event's own plan: test_each_kind_of_run_needs_its_own_plan
        # has the wrong ones.
        if "SKIP_JOBS" in env:
            env |= planned(env["EVENT"])
        cases.append(env)
    script = "".join(
        "(set -e; "
        + " ".join(f"{name}={shlex.quote(value)};" for name, value in env.items())
        + ' eval "$1") >/dev/null 2>&1; echo $?\n'
        for env in cases
    )
    # The script (hundreds of KiB) goes through stdin: Linux caps one argv
    # string at 128 KiB (MAX_ARG_STRLEN). Only the small gate is an argument.
    assert len(step["run"].encode()) < 16 * 1024
    completed = subprocess.run(
        ["sh", "-s", step["run"]],
        input=script,
        env={"PATH": os.environ["PATH"]},
        capture_output=True,
        text=True,
        check=True,
        timeout=120,
    )
    codes = completed.stdout.split()
    assert len(codes) == len(cases)
    for env, code in zip(cases, codes, strict=True):
        assert (code == "0") is gate_passes(env, pairs), env


@pytest.mark.parametrize("name", GATES)
def test_gates_accept_only_success_or_an_intentional_path_skip(name):
    """Each protected gate's full truth table, including path skips."""
    pairs = GATES[name]
    step = workflow()["jobs"][name]["steps"][0]
    for run, group in pairs.values():
        assert step["env"][run] == f"${{{{ needs.decide.outputs.{group} }}}}"
    assert step["env"]["DECIDE_RESULT"] == "${{ needs.decide.result }}"
    assert step["env"]["VALIDATE_RESULT"] == "${{ needs.validate.result }}"
    assert step["env"]["JOBS"] == "${{ inputs.jobs }}"
    assert step["env"]["PRODUCT"] == "${{ inputs.product }}"
    assert step["env"]["REF"] == "${{ github.ref }}"
    for variable in EXTRA.get(name, {}):
        assert step["env"][variable] == EXTRA_SOURCES[variable]
    assert_gate_truth_table(step, pairs, EXTRA.get(name))


def run_gate(name, **env):
    """Run gate ``name``'s first step, as Actions does, for a ready pull
    request whose heavy jobs all ran and passed, with ``env`` on top."""
    values = {
        "PATH": os.environ["PATH"],
        "DECIDE_RESULT": "success",
        "VALIDATE_RESULT": "success",
        "EVENT": "pull_request",
        "DRAFT": "false",
        "JOBS": "",
        "PRODUCT": "",
        "REF": "refs/pull/1/merge",
        **dict.fromkeys(EXTRA.get(name, {}), ""),
        "OPERATIONAL_RAN": "all",
        "CORE_STEPS": "success success",
        "SCENARIOS": "all",
        **planned(env.get("EVENT", "pull_request")),
    }
    for result, (run, _group) in GATES[name].items():
        values[result], values[run] = "success", "true"
    return subprocess.run(
        ["bash", "-e", "-c", workflow()["jobs"][name]["steps"][0]["run"]],
        env={**values, **env},
        capture_output=True,
        text=True,
        timeout=30,
    )


@pytest.mark.parametrize("name", GATES)
def test_gates_require_decide_and_validate(name):
    """Heavy jobs that all passed beside a decide or validate that did not
    still fail their gate, which names the preflight (#3334): before they
    ran side by side, the heavy jobs could not have started. Nor does a
    decision left empty pass, though everything ran."""
    for decided, validated in itertools.product(RESULTS, RESULTS):
        done = run_gate(name, DECIDE_RESULT=decided, VALIDATE_RESULT=validated)
        passes = decided == validated == "success"
        assert (done.returncode == 0) is passes, (decided, validated)
        named = f"(decide: {decided}, validate: {validated})" in done.stdout
        assert named is not passes
    for run, _group in GATES[name].values():
        for value in ("", "True", "null"):
            done = run_gate(name, **{run: value})
            assert done.returncode == 1, (run, value)
            assert "decide did not say whether to run" in done.stdout


def test_only_a_ready_pull_request_passes_with_two_scenarios():
    """The compose gate fails any other run that did not run all eight, and
    one that does not say what it ran, so neither is evidence (#4127)."""
    dispatch = {"EVENT": "workflow_dispatch", "DRAFT": "", "JOBS": "all"}
    affected = {**dispatch, "JOBS": "affected"}
    for context, ran, passes in (
        ({}, "two", True),
        ({}, "all", True),
        (dispatch, "all", True),
        (affected, "all", True),
        (dispatch, "two", False),
        (affected, "two", False),
        ({"DRAFT": "true"}, "two", False),
        ({}, "", False),
        (dispatch, "", False),
        (dispatch, "eight", False),
    ):
        done = run_gate("stewardship-compose", **context, OPERATIONAL_RAN=ran)
        assert (done.returncode == 0) is passes, (context, ran)
        assert ("every other run needs all eight" in done.stdout) is not passes


@pytest.mark.parametrize("scenarios", ["two", "all", "", "Two"])
@pytest.mark.parametrize(
    "steps",
    [
        "success success",
        "skipped skipped",
        "skipped success",
        "success skipped",
        "failure skipped",
        " ",
        "",
    ],
)
def test_only_a_pull_request_decided_two_passes_without_the_long_steps(
    steps, scenarios
):
    """The compose gate refuses compose-core without its whole update and its
    runtime and provisioning tests in every other run, a ready pull request
    without that decision included, so none is evidence (#4271)."""
    for event, draft, jobs, product in CONTEXTS:
        done = run_gate(
            "stewardship-compose",
            EVENT=event,
            DRAFT=draft,
            JOBS=jobs,
            PRODUCT=product,
            CORE_STEPS=steps,
            SCENARIOS=scenarios,
        )
        short = steps == "skipped skipped" and scenarios == "two"
        ready = event == "pull_request" and draft == "false"
        passes = steps == "success success" or (short and ready)
        assert (done.returncode == 0) is passes, (event, draft, jobs, product)
        assert ("every other run needs both" in done.stdout) is not passes
        left_out = "compose-core left out its whole update" in done.stdout
        assert left_out is (passes and short)


@pytest.mark.parametrize("result", [item for item in RESULTS if item != "success"])
def test_a_failed_compose_core_does_not_pass_for_a_short_one(result):
    """A failed image build skips both long steps too, but the job did not
    succeed, so the gate fails although they might be left out (#4271)."""
    short = {"CORE_STEPS": "skipped skipped", "SCENARIOS": "two"}
    assert run_gate("stewardship-compose", **short).returncode == 0
    done = run_gate("stewardship-compose", **short, CORE_RESULT=result)
    assert done.returncode == 1
    assert "compose-core left out" not in done.stdout


@pytest.mark.parametrize("name", GATES)
@pytest.mark.parametrize(
    ("product", "message"),
    [
        ("sync", "this run is not Stewardship evidence"),
        ("", "skipped intentionally"),
    ],
)
def test_gates_say_why_a_job_was_skipped(name, product, message):
    """A Sync-only run's skipped gate says it is no Stewardship evidence."""
    pairs = GATES[name]
    step = workflow()["jobs"][name]["steps"][0]
    env = {
        "PATH": os.environ["PATH"],
        "DECIDE_RESULT": "success",
        "VALIDATE_RESULT": "success",
        "EVENT": "workflow_dispatch",
        "DRAFT": "",
        "JOBS": "affected",
        "PRODUCT": product,
        "REF": "refs/heads/main",
        **planned("workflow_dispatch"),
    }
    for result, (run, _group) in pairs.items():
        env[result], env[run] = "skipped", "false"
    completed = subprocess.run(
        ["bash", "-e", "-c", step["run"]],
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert completed.returncode == 0, completed.stderr
    assert message in completed.stdout


LEFT_OUT = "outside a ready pull request's applied selection"
FAULT = "a selector fault"
# The jobs after the carriers as JSON objects, each written by ``job`` (#2844 review 2).
JOBS = range(carriers(FULL) + 1, job_count(FULL) + 1)


def skip_list(job=lambda n: f'{{"job":{n}}}', jobs=JOBS):
    """A database_skip_jobs value with each job's object written by ``job``."""
    return "[" + ",".join(job(n) for n in jobs) + "]"


RAN_CARRIERS = f"Only shard jobs 1 to {carriers(FULL)} ran"


@pytest.mark.parametrize(
    ("event", "draft", "jobs", "validate", "skip", "count", "passes", "message"),
    [
        (
            "pull_request",
            "false",
            "",
            "success",
            SKIP_ALL_BUT_CARRIERS,
            str(FULL),
            True,
            RAN_CARRIERS,
        ),
        # With spaces, as json.dumps writes it by default, or line ends.
        (
            "pull_request",
            "false",
            "",
            "success",
            json.dumps([{"job": n} for n in JOBS]),
            str(FULL),
            True,
            RAN_CARRIERS,
        ),
        (
            "pull_request",
            "false",
            "",
            "success",
            json.dumps([{"job": n} for n in JOBS], indent=1),
            str(FULL),
            True,
            RAN_CARRIERS,
        ),
        # A selection planned for fewer partitions runs the jobs they need.
        *(
            (
                "pull_request",
                "false",
                "",
                "success",
                skip_list(jobs=range(job_count(count) + 1, JOBS.stop)),
                str(count),
                True,
                f"Only shard jobs 1 to {job_count(count)} ran",
            )
            for count in (4, 6, 9, 15, 29, FULL - 3)
        ),
        (
            "pull_request",
            "true",
            "",
            "success",
            skip_list(),
            str(FULL),
            False,
            LEFT_OUT,
        ),
        (
            "workflow_dispatch",
            "",
            "affected",
            "success",
            skip_list(),
            str(FULL),
            False,
            LEFT_OUT,
        ),
        (
            "workflow_dispatch",
            "",
            "all",
            "success",
            skip_list(),
            str(FULL),
            False,
            LEFT_OUT,
        ),
        # validate failed or was stopped beside the shards the selection
        # planned: the preflight is the cause, not the selection.
        (
            "pull_request",
            "false",
            "",
            "failure",
            skip_list(),
            str(FULL),
            False,
            "did not pass",
        ),
        (
            "pull_request",
            "false",
            "",
            "cancelled",
            skip_list(),
            str(FULL),
            False,
            "did not pass",
        ),
        # Any other value is a selector fault, even in a qualifying run: a
        # carrier left out, other jobs, or a job that is no JSON integer
        # (GitHub's exclude may still match 1.0, "1" or an object with more
        # keys), or no JSON at all ...
        *(
            ("pull_request", "false", "", "success", skip, str(FULL), False, FAULT)
            for skip in [
                skip_list(jobs=range(1, JOBS.stop)),
                skip_list(jobs=[2]),
                skip_list(jobs=JOBS[:-1]),
                skip_list(jobs=[*JOBS, JOBS[-1] + 1]),
                skip_list(jobs=[JOBS[0], *JOBS]),
                skip_list(lambda n: f'{{"job":{n}.0}}'),
                skip_list(lambda n: f'{{"job":"{n}"}}'),
                skip_list(lambda n: f'{{"job":{n},"why":"x"}}'),
                skip_list(lambda n: f'{{"job":1,"job":{n}}}'),
                skip_list(lambda n: "true" if n == JOBS[0] else f'{{"job":{n}}}'),
                '[{"job":1,"why":"x"}]',
                json.dumps([*JOBS]),
                "jobs 4-13",
            ]
        ),
        # ... and so are jobs that do not match the partition count, or a
        # count that is missing or out of range.
        *(
            ("pull_request", "false", "", "success", skip, count, False, FAULT)
            for skip, count in [
                (skip_list(), "6"),
                (skip_list(jobs=JOBS[1:]), str(FULL)),
                (skip_list(jobs=JOBS[2:]), "6"),
                (skip_list(jobs=JOBS[1:]), ""),
                (skip_list(jobs=JOBS[1:]), "2"),
                # Three partitions have only two carriers.
                (skip_list(), "3"),
                (skip_list(jobs=JOBS[1:]), str(FULL + 1)),
                (skip_list(jobs=JOBS[1:]), "6.0"),
                (skip_list(jobs=JOBS[1:]), " 6"),
                (skip_list(jobs=JOBS[1:]), "x"),
            ]
        ),
    ],
)
def test_the_database_gate_names_the_applied_selection(
    event, draft, jobs, validate, skip, count, passes, message
):
    """A ready pull request's applied selection (#2844) says which shard
    jobs ran and that it is pull-request evidence only; any other run with
    shard jobs left out fails, naming a failed preflight, a run that may
    not leave jobs out or a value other than the selector's as the cause
    (#2844 reviews 1 and 2)."""
    step = workflow()["jobs"]["stewardship-postgresql"]["steps"][0]
    env = {
        "PATH": os.environ["PATH"],
        "DECIDE_RESULT": "success",
        "VALIDATE_RESULT": validate,
        "EVENT": event,
        "DRAFT": draft,
        "JOBS": jobs,
        "PRODUCT": "",
        "REF": "refs/pull/1/merge",
        "SHARD_RESULT": "success",
        "PATH_RUN": "true",
        "SKIP_JOBS": skip,
        "COUNT": count,
        "SELECTION": "subset",
        **planned(event),
    }
    completed = subprocess.run(
        ["bash", "-e", "-c", step["run"]],
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert (completed.returncode == 0) is passes, completed.stdout
    assert message in completed.stdout
    if passes:
        assert "never release evidence" in completed.stdout
    else:
        # Exactly one cause is named.
        causes = [LEFT_OUT, "did not pass", FAULT]
        assert [cause for cause in causes if cause in completed.stdout] == [message]


@pytest.mark.parametrize("event", ["pull_request", "workflow_dispatch"])
def test_each_kind_of_run_needs_its_own_plan(event):
    """The database gate passes exactly the plan of its own kind of run
    (#4209), however green the shards: never one that lacks any single job,
    has one too many or another count, nor the other kind's, nor none. An
    applied selection's or an affected dispatch's run is held to it too, and
    so is one whose shards were skipped."""
    other = {"pull_request": "workflow_dispatch", "workflow_dispatch": "pull_request"}
    count, jobs = database_plan(event)
    wrong = [
        *(
            {"SHARD_JOBS": json.dumps([job for job in jobs if job != gone])}
            for gone in jobs
        ),
        {"SHARD_JOBS": json.dumps([*jobs, len(jobs) + 1])},
        {"SHARD_JOBS": ""},
        {"SHARD_JOBS": "[]"},
        {"PARTITIONS": str(count - 1)},
        {"PARTITIONS": ""},
        planned(other[event]),
    ]
    skipped = {"SHARD_RESULT": "skipped", "PATH_RUN": "false"}
    for more in ({}, {"SELECTION": "subset"}, {"JOBS": "affected", **skipped}):
        context = {"EVENT": event, **more}
        done = run_gate("stewardship-postgresql", **context)
        assert done.returncode == 0, done.stdout
        for change in wrong:
            done = run_gate("stewardship-postgresql", **context, **change)
            assert done.returncode == 1, (context, change)
            assert "The database shards were planned as" in done.stdout
    # The right plan passes no shard that did not end well.
    for result in ("failure", "cancelled", "skipped", ""):
        done = run_gate("stewardship-postgresql", EVENT=event, SHARD_RESULT=result)
        assert done.returncode == 1, result


def gate_check():
    """The PostgreSQL gate's embedded check of the jobs left out: its
    Python, between the heredoc's markers."""
    run = workflow()["jobs"]["stewardship-postgresql"]["steps"][0]["run"]
    return run.split("<<'EOF'\n", 1)[1].split("\nEOF\n", 1)[0]


@pytest.mark.parametrize("count", range(carriers(FULL) + 1, FULL + 1))
def test_the_gate_expects_the_selectors_own_skip_list(count):
    """For every partition count beyond the carriers, the gate accepts exactly the jobs
    quality_select.apply_decision leaves out, by the same arithmetic as
    quality_sharding.job_count (#2844), and prints the jobs that ran; at
    FULL, a pull request's whole count, only the carriers-only list (an empty
    selection, carriers_only)."""
    from parishkit.stewardship import quality_select as qs

    if count == FULL:
        own = {
            "refined": ({"tests": [], "files": [], "sql_rules": False}, "empty"),
            "paths": ["docs/a.md"],
            "refused_paths": [],
        }
        skipped, _ = qs.carriers_only(own, "pull_request", FULL)
        running = carriers(FULL)
    else:
        running = job_count(count)
        skipped = list(range(running + 1, job_count(FULL) + 1))
    check = gate_check()
    cases = [
        (qs.skip_value(skipped), True),
        (qs.skip_value([running, *skipped]), False),
    ]
    if skipped:
        # A job it needs not left out is a fault too. (Counts that need
        # every job leave none out, and write no database_skip_jobs.)
        cases.append((qs.skip_value(skipped[1:]), False))
    for skip, accepted in cases:
        completed = subprocess.run(
            ["python3", "-", skip, str(count)],
            input=check,
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert (completed.returncode == 0) is accepted, (skip, count)
        if accepted:
            assert completed.stdout.strip() == str(running)


def test_only_decide_can_leave_shard_jobs_out():
    """The shard matrix is decide's plan, and leaves out only what decide's
    database_skip_jobs names (#2844); an empty output, as on every push,
    dispatch, draft, failed select step or other decision, leaves out none."""
    matrix = workflow()["jobs"]["stewardship-postgresql-shard"]["strategy"]["matrix"]
    assert set(matrix) == {"job", "exclude"}
    assert matrix["exclude"] == (
        "${{ fromJSON(needs.decide.outputs.database_skip_jobs || '[]') }}"
    )


def heavy_condition(group):
    """The ``if`` every heavy job uses: its group runs, in a full-suite event."""
    return (
        f"${{{{ needs.decide.outputs.{group} != 'false' && "
        "(github.event_name == 'workflow_dispatch' || "
        "(github.event_name == 'pull_request' && "
        "github.event.pull_request.draft == false)) }}"
    )


def test_heavy_jobs_follow_their_group_and_decide_exports_every_group():
    """Each heavy job runs only for a full-suite event its group can affect,
    and waits for nothing but the decision (#3334)."""
    jobs = workflow()["jobs"]
    assert "outputs" not in jobs["validate"]
    assert jobs["decide"]["outputs"] == {
        **{group: f"${{{{ steps.paths.outputs.{group} }}}}" for group in paths.GROUPS},
        # Which operational scenarios run, and why (#4127): it narrows,
        # never skips, the group.
        "operational_scenarios": "${{ steps.paths.outputs.operational_scenarios }}",
        "operational_reason": "${{ steps.paths.outputs.operational_reason }}",
        # The database test selection (#858) narrows, never skips, a group.
        "database_selection": "${{ steps.select.outputs.database_selection }}",
        # The partitions and shard jobs of this kind of run (#4209).
        "database_partitions": "${{ steps.plan.outputs.database_partitions }}",
        "database_jobs": "${{ steps.plan.outputs.database_jobs }}",
        # The shard jobs a ready pull request's applied selection leaves
        # out of the matrix (#2844), which narrow, never skip, it ...
        "database_skip_jobs": "${{ steps.select.outputs.database_skip_jobs }}",
        # ... and the partitions that selection is planned for.
        "database_count": "${{ steps.select.outputs.database_count }}",
        # What it would select, reported but never applied (#2844).
        "database_shadow": "${{ steps.select.outputs.database_shadow }}",
        # ... and from the pull request's own diff alone (#2844 step 2).
        "database_shadow_own": "${{ steps.select.outputs.database_shadow_own }}",
        # ... and both with the template rule added (#2844 step 2).
        "database_shadow_template": (
            "${{ steps.select.outputs.database_shadow_template }}"
        ),
        "database_shadow_own_template": (
            "${{ steps.select.outputs.database_shadow_own_template }}"
        ),
        # Whether Stewardship changed, for the help-check job (#3017).
        "stewardship": "${{ steps.paths.outputs.stewardship }}",
        # ... and whether validate runs its fast contracts and, with
        # stewardship-baseline, the non-database suite (#3573), which a
        # release pull request alone does not (#3334).
        "baseline": "${{ steps.paths.outputs.baseline }}",
        # tools/ci/affected.py's switch for the sync-tests job (#2207).
        "sync": "${{ steps.paths.outputs.sync }}",
        # ... for Sync's browser jobs (#2665) ...
        "sync_browser": "${{ steps.paths.outputs.sync_browser }}",
        # ... whose matrix and engines narrow on a pull request (#3334) ...
        "sync_browser_jobs": "${{ steps.sync_browser.outputs.sync_browser_jobs }}",
        "sync_browser_engines": (
            "${{ steps.sync_browser.outputs.sync_browser_engines }}"
        ),
        # ... and for the sync-image job (#2209).
        "sync_image": "${{ steps.paths.outputs.sync_image }}",
        # ... and validate's shared tests of Statements' files (#3413).
        "statements": "${{ steps.paths.outputs.statements }}",
        # The browser engines' matrix and its engines (#2788), which narrow
        # the browser group on a pull request but never skip it.
        "browser_jobs": "${{ steps.browser.outputs.browser_jobs }}",
        "browser_engines": "${{ steps.browser.outputs.browser_engines }}",
    }
    assert set(HEAVY.values()) == set(paths.GROUPS)
    for name, group in HEAVY.items():
        assert jobs[name]["needs"] == "decide"
        assert jobs[name]["if"] == heavy_condition(group)
    for name in GATES:
        assert jobs[name]["needs"][:2] == ["decide", "validate"]


def test_decide_only_decides():
    """decide (#3334) holds every other job back, so it runs no test and no
    lint, and waits for nothing. Its limit leaves its own bounded steps
    (fetching main, the database test selection) room beside its setup."""
    job = workflow()["jobs"]["decide"]
    assert "needs" not in job
    assert job["if"] == "${{ github.event_name != 'push' }}"
    assert [step["name"] for step in job["steps"]] == [
        "Check out repository",
        "Set up Python",
        "Install dependencies",
        "Fetch main for an affected-jobs dispatch",
        "Classify changed paths",
        "Choose the browser jobs",
        "Choose Sync's browser jobs",
        "Choose the database jobs",
        "Select database tests",
        "Retain the database test selection",
        "Retain the shadow database selection",
    ]
    bounded = sum(step.get("timeout-minutes", 0) for step in job["steps"])
    assert bounded + 5 <= job["timeout-minutes"] <= 20
    # Every output comes from a step of this job.
    ids = {step["id"] for step in job["steps"] if "id" in step}
    for value in job["outputs"].values():
        assert value.removeprefix("${{ steps.").split(".")[0] in ids


def test_validate_reads_the_decision_and_fails_without_one():
    """validate runs beside the heavy jobs and takes decide's word for what
    to run, never its own: a second decision could differ. A failed decide
    fails it, in its first step, since a skipped required check would count
    as passed (#3334)."""
    job = workflow()["jobs"]["validate"]
    assert job["needs"] == "decide"
    assert job["if"] == "${{ !cancelled() && github.event_name != 'push' }}"
    assert job["permissions"] == {"contents": "read"}
    first, *steps = job["steps"]
    assert first["env"] == {"DECIDE_RESULT": "${{ needs.decide.result }}"}
    assert "if" not in first and "continue-on-error" not in first
    for result in RESULTS:
        done = subprocess.run(
            ["bash", "-e", "-c", first["run"]],
            env={"PATH": os.environ["PATH"], "DECIDE_RESULT": result},
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert (done.returncode == 0) is (result == "success"), result
    assert not any("affected.py" in step.get("run", "") for step in steps)
    assert not any("steps." in step.get("if", "") for step in steps)
    # Queued with the first of the jobs that start after decide.
    jobs = list(workflow()["jobs"])
    assert jobs[:2] == ["decide", "validate"]


def test_a_failed_validate_stops_a_pull_requests_run():
    """stop-heavy-jobs cancels the run once validate did not pass (#3334):
    only a pull request's (a dispatch may be release evidence), only after
    a decide that let the heavy jobs start, and with an ordinary cancel, so
    that the gates, always() jobs, still run and fail by name. It alone may
    write to Actions, and it runs no code of the repository's."""
    jobs = workflow()["jobs"]
    job = jobs["stop-heavy-jobs"]
    assert job["needs"] == ["decide", "validate"]
    assert job["if"] == (
        "${{ !cancelled() && github.event_name == 'pull_request' && "
        "needs.decide.result == 'success' && needs.validate.result != 'success' }}"
    )
    assert job["permissions"] == {"actions": "write"}
    writers = [
        name
        for name, other in jobs.items()
        if "write" in (other.get("permissions") or {}).values()
    ]
    assert writers == ["stop-heavy-jobs"]
    (step,) = job["steps"]
    assert "uses" not in step
    assert "${{" not in step["run"]
    assert step["env"]["RUN_ID"] == "${{ github.run_id }}"
    assert '"repos/$GH_REPO/actions/runs/$RUN_ID/cancel"' in step["run"]
    assert "force-cancel" not in step["run"]
    for name in (*GATES, "sync"):
        assert jobs[name]["if"].startswith("${{ always() && ")
    # Nothing waits for it, so its own end (usually cancelled) is harmless.
    for other in jobs.values():
        assert "stop-heavy-jobs" not in other.get("needs", [])


def test_a_run_that_cannot_be_stopped_goes_on(tmp_path):
    """A fork's pull request has a read-only token: the refused cancel is a
    warning, not another red job (#3334)."""
    (step,) = workflow()["jobs"]["stop-heavy-jobs"]["steps"]
    log = tmp_path / "calls"
    stub = tmp_path / "gh"
    for status in (0, 1):
        stub.write_text(f'#!/bin/sh\necho "$*" >> "{log}"\nexit {status}\n')
        stub.chmod(0o755)
        done = subprocess.run(
            ["bash", "-e", "-c", step["run"]],
            env={
                "PATH": f"{tmp_path}:{os.environ['PATH']}",
                "GH_REPO": "o/r",
                "RUN_ID": "7",
            },
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert done.returncode == 0
        assert ("::warning::" in done.stdout) is bool(status)
    assert (
        log.read_text().splitlines()
        == ["api --method POST repos/o/r/actions/runs/7/cancel"] * 2
    )


def test_dispatch_runs_everything_unless_affected_jobs_are_requested():
    """Release and merge evidence stays complete by default.

    ``gh workflow run ci.yml`` without ``-f jobs=affected`` (as release.sh
    dispatches it) must run every job; only the explicit choice may skip.
    """
    dispatch = workflow()[True]["workflow_dispatch"]
    assert dispatch["inputs"]["jobs"] == {
        "description": ("Run all jobs, or only those the branch's changes can affect"),
        "type": "choice",
        "options": ["all", "affected"],
        "default": "all",
    }
    steps = workflow()["jobs"]["decide"]["steps"]
    names = [step.get("name") for step in steps]
    fetch = steps[names.index("Fetch main for an affected-jobs dispatch")]
    assert fetch["if"] == (
        "${{ github.event_name == 'workflow_dispatch' && inputs.jobs == 'affected' }}"
    )
    # A failed fetch leaves no merge base, which the classifier runs in full.
    assert fetch["continue-on-error"] is True
    assert "origin +refs/heads/main:refs/remotes/origin/main" in fetch["run"]
    classify = steps[names.index("Classify changed paths")]
    assert classify["env"]["JOBS"] == "${{ inputs.jobs }}"
    assert '--jobs "$JOBS"' in classify["run"]
    assert names.index("Fetch main for an affected-jobs dispatch") < names.index(
        "Classify changed paths"
    )


def test_database_shards_check_out_the_release_history():
    """The upgrade-parity test needs the previous release tag reachable from HEAD.

    actions/checkout defaults to one commit and no tags; depth 0 fetches every
    branch and tag, which is what ``git describe`` needs to find the tag
    (tests/stewardship/database/test_upgrade_parity_postgresql.py).
    """
    steps = workflow()["jobs"]["stewardship-postgresql-shard"]["steps"]
    checkouts = [
        step for step in steps if step.get("uses", "").startswith("actions/checkout@")
    ]
    # The second runs only when the first failed (#4209).
    assert len(checkouts) == 2
    assert all(step["with"]["fetch-depth"] == 0 for step in checkouts)


def test_skipped_shards_are_replaced_by_the_non_database_suite():
    """The carriers' complete non-database suite still runs when shards skip,
    half in validate and half in stewardship-baseline (#3573)."""
    jobs = workflow()["jobs"]
    decide = {step["name"]: step for step in jobs["decide"]["steps"]}
    steps = jobs["validate"]["steps"]
    names = [step.get("name") for step in steps]
    for checkout in (decide["Check out repository"], steps[1]):
        assert checkout["with"]["fetch-depth"] == 2
    classify = decide["Classify changed paths"]
    assert classify["id"] == "paths"
    # tools/ci/affected.py wraps this module per product (#2207).
    assert "tools/ci/affected.py" in classify["run"]
    complete = steps[
        names.index("Fast contracts beside the non-database suite or its split")
    ]
    assert complete["if"] == (
        "${{ needs.decide.outputs.stewardship != 'false' && "
        "needs.decide.outputs.baseline != 'false' }}"
    )
    assert complete["env"]["POSTGRESQL"] == "${{ needs.decide.outputs.postgresql }}"
    # validate's half of the baseline parts, beside the fast contracts (#3334),
    # under the test settings (quality_ci.run_baseline) ...
    assert (
        'if test "$POSTGRESQL" = false; then\n'
        "  nice -n 10 python -m parishkit.stewardship.quality_ci baseline "
        '--index 2 --output "$RUNNER_TEMP/baseline" &\n'
    ) in complete["run"]
    # ... and the others, in a job of their own in exactly the same runs.
    half = jobs["stewardship-baseline"]
    assert half["needs"] == "decide"
    assert half["if"] == (
        "${{ github.event_name != 'push' && "
        "needs.decide.outputs.postgresql == 'false' && "
        "needs.decide.outputs.stewardship != 'false' && "
        "needs.decide.outputs.baseline != 'false' }}"
    )
    (run,) = [s for s in half["steps"] if "quality_ci" in s.get("run", "")]
    assert run["run"] == (
        "python -m parishkit.stewardship.quality_ci baseline "
        '--index 1 --output "$RUNNER_TEMP/baseline"'
    )
    assert "if" not in run and "continue-on-error" not in run


def test_coverage_combination_runs_only_when_shards_ran():
    """An intentional skip has no shard evidence to combine; a real run must,
    unless it is an unmeasured "affected" dispatch (#858) or applied a
    database test selection (#2844)."""
    steps = workflow()["jobs"]["stewardship-postgresql"]["steps"]
    named = {step["name"]: step for step in steps if "name" in step}
    halves = (
        "Download both halves' receipts",
        "Require every part of the non-database suite once",
    )
    splits = ("Download the carriers' baseline splits", "Require one baseline split")
    # Every check comes first, before anything is installed.
    checks = (
        "Require all database shards",
        "Require both halves of the non-database suite",
        *halves,
        *splits,
    )
    assert [step.get("name") for step in steps[: len(checks)]] == list(checks)
    assert named[checks[0]]["id"] == "gate"
    # The other half of the suite is judged in every run (#3573), and the
    # halves' receipts when it ran.
    suite = named[checks[1]]
    assert suite["id"] == "suite" and "if" not in suite
    for name in halves:
        assert named[name]["if"] == "${{ steps.suite.outputs.ran == 'true' }}"
    # The comparison of the carriers' splits runs whenever the shards did.
    for name in splits:
        assert named[name]["if"] == "${{ steps.gate.outputs.intentional != 'true' }}"
    # A pull request has its tests accounted for, without coverage (#4088);
    # any other run combines coverage, and keeps the report and the map.
    only = dict.fromkeys(
        (
            "Scoped line and branch coverage",
            "Retain combined coverage",
            "Retain the database test map",
        ),
        " && github.event_name != 'pull_request'",
    )
    only["Require every database test once, without coverage"] = (
        " && github.event_name == 'pull_request'"
    )
    assert only.keys() <= named.keys()
    for step in steps[len(checks) :]:
        assert step["if"] == (
            "${{ steps.gate.outputs.intentional != 'true' && "
            "inputs.jobs != 'affected' && "
            "needs.decide.outputs.database_selection != 'subset'"
            f"{only.get(step.get('name'), '')} }}}}"
        )


# The real closure function, kept at import: tests/test_ci_affected.py patches
# paths.browser_modules to call reachable(), which would otherwise recurse.
REAL_BROWSER_MODULES = paths.browser_modules
REAL_DATABASE_MODULES = paths.database_modules


@functools.cache
def reachable():
    """The browser closure, computed on first use (about 5 s).

    Computing it at import time charged that cost to every pytest process that
    merely collected this module, including the CI tests that import its
    helpers (#2738).
    """
    return REAL_BROWSER_MODULES(ROOT)


@functools.cache
def database():
    """The database tests' closure in this checkout, which must be known.

    None means a module could not be parsed or imports a name no test path,
    library or installed package holds (logged on stderr); every
    top-level test module would then run the PostgreSQL group (#2981).
    """
    found = REAL_DATABASE_MODULES(ROOT)
    assert found is not None, "database_modules(ROOT) returned None; see stderr"
    return found


@functools.cache
def inputs():
    """This checkout's compose-core inputs, which must be readable.

    compose_inputs returns None when any part cannot be read (which runs
    compose-core for every change); fail with that cause, not a TypeError
    or a misleading classification, in the tests that rely on them.
    """
    found = paths.compose_inputs(ROOT)
    assert found is not None, (
        "compose_inputs(ROOT) returned None: the compose-core job, the tests "
        "service's mounts or a host-side test module could not be read"
    )
    return found


NO_BROWSER = {**ALL, "browser": False}
NO_COMPOSE = {**ALL, "compose": False}
NEITHER = {**NO_BROWSER, "compose": False}
COMPOSE = {**NONE, "compose": True}
TEMPLATES = {**NONE, "postgresql": True, "browser": True, "compose": True}
STATIC = {**NONE, "browser": True, "compose": True}
OPERATIONAL = {**NONE, "operational": True}
CONTAINERS = {**NONE, "compose": True, "operational": True}
# Synthetic application modules: one the browser tests import, one they do not.
UI = "src/parishkit/stewardship/accounts/page_forms.py"
WORKER = "src/parishkit/stewardship/batch_worker.py"
# Top-level test modules a database test or a browser test imports by a bare
# name (#2981); test_classify's closures hold them.
SHARED_SOURCE = "tests/test_parishsoft_source.py"
SHARED_PAGE = "tests/test_page_helpers.py"
# test_classify's closures; tests/test_ci_affected.py classifies with them too.
REACHABLE = frozenset({UI, "tests/stewardship/browser_helpers.py", SHARED_PAGE})
DATABASE = frozenset({SHARED_SOURCE, "tests/stewardship/database/test_x.py"})


@pytest.mark.parametrize(
    "changed,expected",
    [
        # Documentation needs only validate, which then runs the complete
        # non-database suite, traceability included.
        (["docs/guides/a.md", "CLAUDE.md"], NONE),
        (["LICENSE", "AGENTS.md", ".pymarkdown.json"], NONE),
        # Specifications, plans and wrapper READMEs no longer run compose-core,
        # whose image smoke cannot see them (#2800).
        (["docs/specs/stewardship/spec.md"], NONE),
        (["docs/development/stewardship-acceptance.yaml"], NONE),
        (["scripts/pk-cron-runner/README.md"], NONE),
        # The one specification an in-image test reads is mounted.
        (["docs/specs/stewardship/operations/spec.md"], COMPOSE),
        # A guide one of compose-core's host-side tests reads.
        (["docs/development/stewardship.md"], COMPOSE),
        # A help topic is checked by the non-database suite, also in the
        # image, and the database and browser tests read every topic.
        (
            ["src/parishkit/stewardship/help/en/users.md"],
            {**NONE, "postgresql": True, "browser": True, "compose": True},
        ),
        (["src/parishkit/stewardship/DECISIONS.md"], ALL),
        # A guide whose SQL a database test executes keeps the shards.
        (
            ["docs/guides/stewardship-mail-send-report.md"],
            {**NONE, "postgresql": True},
        ),
        # CI, deployment, settings, schema, migrations and CI tooling run
        # everything.
        ([".github/workflows/ci.yml"], ALL),
        ([".github/workflows/release.yml"], ALL),
        ([".github/ISSUE_TEMPLATE/bug.md"], ALL),
        (["docs/a.md", ".github/workflows/ci.yml"], ALL),
        (["tools/ci-pip-install.sh"], ALL),
        (["tools/ci/affected.py"], ALL),
        # The commit message check's pinned commitlint, configuration and
        # samples (#3241): only the commits job and validate read them.
        (["tools/ci/commitlint/package-lock.json"], NONE),
        (["tools/ci/commitlint/commitlint.config.mjs"], NONE),
        (["tools/ci/commitlint/conventions.json", "docs/a.md"], NONE),
        # ... but the rest of tools/ci, the classifiers included, does.
        (["tools/ci/commitlint/package.json", "tools/ci/affected.py"], ALL),
        # Release Please's record of versions (#3241) runs nothing, but its
        # configuration does (test_ci_affected.py has its version files).
        ([".release-please-manifest.json"], NONE),
        ([".github/release-please/sync.json"], ALL),
        (["deploy/stewardship/Dockerfile"], ALL),
        (["deploy/stewardship/compose.yaml"], ALL),
        (["src/parishkit/stewardship/settings/base.py"], ALL),
        (["src/parishkit/stewardship/schema/functions.sql"], ALL),
        (["src/parishkit/stewardship/schema/migrations/0009_x.sql"], ALL),
        (["src/parishkit/stewardship/accounts/migrations/0009_x.py"], ALL),
        (["src/parishkit/stewardship/quality_ci.py"], ALL),
        (["src/parishkit/stewardship/quality_paths.py"], ALL),
        # Requirements, packaging, image inputs and test infrastructure.
        (["requirements/stewardship.txt"], ALL),
        (["requirements/browser.in"], ALL),
        (["requirements/browser.txt"], ALL),
        (["requirements/dev.txt"], ALL),
        (["requirements.txt"], ALL),
        (["pyproject.toml"], ALL),
        (["README.md"], ALL),
        ([".dockerignore"], ALL),
        (["coverage-stewardship.toml"], ALL),
        (["tests/conftest.py"], ALL),
        (["tests/stewardship/conftest.py"], ALL),
        # Stewardship test modules and helpers follow the application rule,
        # but run compose-core only when it observes them (#2800).
        (["tests/stewardship/test_x.py"], NEITHER),
        (["tests/stewardship/browser_helpers.py"], NO_COMPOSE),
        # A host-side test ci.yml's compose-core job names, a test module it
        # imports, a sibling script it runs, and an in-image test (mounted).
        (["tests/stewardship/test_compose.py"], NO_BROWSER),
        (["tests/stewardship/runtime_setup_compose.py"], NO_BROWSER),
        (["tests/stewardship/runtime_setup_probe.py"], NO_BROWSER),
        (["tests/stewardship/test_chart_rendering.py"], NO_BROWSER),
        # Fixtures keep compose-core: its host-side tests read them by name.
        (["tests/stewardship/fixtures/x.py"], NO_BROWSER),
        (["tests/stewardship/fixtures/local-compose.golden.json"], ALL),
        # Unknown paths, including a new top-level directory, run everything.
        (["unknown-top-level-file"], ALL),
        (["newdir/module.py"], ALL),
        (["src/parishkit/stewardship/accounts/data.json"], ALL),
        # Templates skip only the operational scenarios: database tests render
        # pages and mail from them.
        (
            ["src/parishkit/stewardship/accounts/templates/stewardship/a.html"],
            TEMPLATES,
        ),
        # Static assets: browser engines and compose-core only.
        (
            [
                "src/parishkit/stewardship/accounts/static/stewardship/a.css",
                "src/parishkit/stewardship/accounts/static/stewardship/a.js",
            ],
            STATIC,
        ),
        # Application Python skips the engines only outside their reach.
        ([WORKER], NO_BROWSER),
        ([UI], ALL),
        ([WORKER, "src/parishkit/stewardship/accounts/templates/x.html"], ALL),
        # Browser and database tests: their own group and the operational
        # scenarios, not compose-core (#2800).
        (["tests/stewardship/browser/test_x.py"], {**OPERATIONAL, "browser": True}),
        (
            ["tests/stewardship/database/test_x.py"],
            {**OPERATIONAL, "postgresql": True},
        ),
        # Tools, wrappers and non-stewardship tests: the operational scenarios.
        (["tools/x.sh", "scripts/y/run.py", "tests/test_config.py"], OPERATIONAL),
        # A top-level test module a database or browser test imports by its
        # bare name also runs that group (#2981).
        ([SHARED_SOURCE], {**OPERATIONAL, "postgresql": True}),
        ([SHARED_PAGE], {**OPERATIONAL, "browser": True}),
        # A CI helper the compose-core job runs.
        (["tools/ci-docker-mirror.sh"], CONTAINERS),
        # Operator SQL is executed by a database test.
        (["tools/stewardship-ops/report.sql"], {**OPERATIONAL, "postgresql": True}),
        # The host files the image ships (#3473), one of them operator SQL:
        # compose-core compares the built image's copies.
        (["tools/stewardship-ops/predeploy.sql"], {**CONTAINERS, "postgresql": True}),
        (["tools/stewardship-prune-images.sh"], CONTAINERS),
        # Operator tools compose-core's host-side tests run, one named as a
        # path in pieces (ROOT / "tools" / "x").
        (["tools/stewardship-ops/pk-inspect"], {**CONTAINERS, "postgresql": True}),
        (["tools/stewardship-ops/pk-restore"], {**CONTAINERS, "postgresql": True}),
        (["tools/stewardship-upgrade-host.sh"], CONTAINERS),
        # A mixed change runs the union of its needs.
        (
            ["docs/a.md", "src/parishkit/stewardship/accounts/static/a.css"],
            STATIC,
        ),
        (["tests/stewardship/browser/a.py", "deploy/stewardship/compose.yaml"], ALL),
        # Host tooling (#3526): no database or browser test loads it, so
        # its tests need only validate, and its source compose-core, which
        # builds the image from src/.
        (["tests/hosttools/test_durable.py", "tests/hosttools/guard.py"], NONE),
        (["tests/stewardship/host/test_update.py"], NONE),
        (["tests/fixtures/hosttools/stewardship-v1.52.0/release.json"], NONE),
        (["src/parishkit/hosttools/cosign.py"], COMPOSE),
        (["src/parishkit/stewardship/host/update.py"], COMPOSE),
        # An empty diff is suspicious, never a free pass.
        ([], ALL),
        ([""], ALL),
    ],
)
def test_classify(changed, expected):
    """Skip a group only when no changed path needs it."""
    assert paths.classify(changed, REACHABLE, inputs(), database=DATABASE) == expected


def test_no_database_or_browser_test_loads_host_tooling():
    """The host tooling rule (#3526) runs neither the PostgreSQL group nor
    the browser engines for the shared host modules, Stewardship's host
    package or their tests: right only while neither group's tests can load
    any of them. A test that comes to import host code fails here, and the
    rule must then give that group back."""
    for closure in (database(), reachable()):
        loaded = sorted(
            path for path in closure if paths._matches(path, paths.HOST_TOOLING)
        )
        assert loaded == []
    # Mutation check: a closure holding one is caught.
    assert paths._matches("tests/hosttools/fakehost.py", paths.HOST_TOOLING)


def test_unknown_closures_run_their_group_for_top_level_tests():
    """Without the database or browser closure, a top-level test module runs
    that group: some test there may import it (#2981)."""
    plain = ["tests/test_config.py"]
    assert paths.classify(plain, REACHABLE, inputs(), database=DATABASE) == OPERATIONAL
    assert paths.classify(plain, REACHABLE, inputs()) == {
        **OPERATIONAL,
        "postgresql": True,
    }
    assert paths.classify(plain, None, inputs(), database=DATABASE) == {
        **OPERATIONAL,
        "browser": True,
    }


def test_unknown_browser_reach_runs_the_engines_for_application_python():
    """Without the import closure, any application Python runs everything."""
    assert paths.classify([WORKER], None, inputs()) == ALL
    assert paths.classify(["docs/a.md"], None, inputs()) == NONE


def test_compose_mounts_come_from_the_development_tests_service():
    """The mounts are read from the Compose file: what the in-image tests
    read, not the whole test tree (#2800)."""
    mounts = paths.compose_mounts(ROOT)
    assert mounts is not None
    for mount in (
        "src",
        "README.md",
        "deploy/stewardship/Dockerfile",
        "tests/conftest.py",
        "tests/stewardship/test_build.py",
        "docs/specs/stewardship/operations/spec.md",
    ):
        assert mount in mounts
    for broad in ("tests", "docs/specs/stewardship", "tools/stewardship-ops"):
        assert broad not in mounts
    assert all(not mount.startswith(("/", "..")) for mount in mounts)
    assert set(mounts) <= inputs()


def test_compose_job_files_come_from_ci_yml():
    """Every checkout file the compose-core job's commands name, node IDs by
    their file; words that are not files are ignored."""
    named = paths.compose_job_files(ROOT)
    assert named is not None
    for name in (
        "tests/stewardship/test_compose.py",
        "tests/stewardship/test_container_isolation.py",
        "tests/stewardship/test_database_layout.py",
        "tools/ci-docker-mirror.sh",
        "tools/ci-pip-install.sh",
        "deploy/stewardship/compose.development.yaml",
    ):
        assert name in named
    assert all((ROOT / name).is_file() for name in named)
    assert named <= inputs()


@pytest.mark.parametrize(
    "workflow",
    [
        "",
        "{",
        "jobs: {}\n",
        "jobs:\n  stewardship-compose-core: {steps: [{run: tools/x.sh}]}\n",
        "jobs:\n  stewardship-compose-core: {steps: [{run: python -m pytest}]}\n",
    ],
)
def test_an_unreadable_compose_job_runs_compose(tmp_path, workflow):
    """No job, or a job that names no test file, runs compose-core always."""
    (tmp_path / "tools").mkdir()
    (tmp_path / "tools/x.sh").write_text("")
    target = tmp_path / paths.WORKFLOW
    target.parent.mkdir(parents=True)
    target.write_text(workflow)
    assert paths.compose_job_files(tmp_path) is None
    assert paths.compose_inputs(tmp_path) is None


def synthetic_compose_tree(root, module):
    """A minimal checkout: a Compose file, a compose-core job naming one
    host-side test (as a node ID), and that test's text."""
    files = {
        str(paths.COMPOSE_DEVELOPMENT): (
            "services:\n  tests:\n    volumes:\n"
            "      - {source: ../../tests/stewardship/test_image.py,"
            " target: /app/tests/stewardship/test_image.py}\n"
        ),
        str(paths.WORKFLOW): (
            "jobs:\n  stewardship-compose-core:\n    steps:\n"
            "      - run: tools/mirror.sh\n"
            "      - run: >-\n"
            "          python -m pytest 'tests/stewardship/test_host.py::test_a' -q\n"
        ),
        "tools/mirror.sh": "",
        "tools/other.sh": "",
        "tools/pieces.sh": "",
        "tests/stewardship/__init__.py": "",
        "tests/stewardship/test_image.py": "",
        "tests/stewardship/test_host.py": module,
        "tests/stewardship/helper.py": "VALUE = 1\n",
        "tests/stewardship/probe.py": "",
        "tests/stewardship/unrelated.py": "",
        "tests/stewardship/fixtures/golden.txt": "",
    }
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text)


def test_compose_inputs_follow_the_host_tests(tmp_path):
    """Mounts, job files, imported test modules, sibling files and checkout
    paths a host-side test names; nothing else under tests/ or tools/."""
    synthetic_compose_tree(
        tmp_path,
        "from .helper import VALUE\n"
        "PROBE = 'probe.py'\n"
        "TOOL = 'tools/other.sh'\n"
        "PIECES = ROOT / 'tools' / 'pieces.sh'\n"
        "PARTIAL = ROOT / name / 'nowhere' / 'pieces.sh'\n"
        "GOLDEN = 'tests/stewardship/fixtures'\n"
        "IGNORED = ('missing.py', '/etc/passwd', '../outside', 'tests', 'a\\nb')\n"
        # Names too long to exist (Linux stat raises ENAMETOOLONG for them).
        f"LONG = ('{'x' * 300}', 'tools/{'y' * 300}')\n",
    )
    assert paths.compose_inputs(tmp_path) == {
        "tests/stewardship/test_image.py",
        "tools/mirror.sh",
        "tests/stewardship/test_host.py",
        "tests/stewardship/__init__.py",
        "tests/stewardship/helper.py",
        "tests/stewardship/probe.py",
        "tools/other.sh",
        "tools/pieces.sh",
        "tests/stewardship/fixtures",
    }
    inputs = paths.compose_inputs(tmp_path)
    outside = frozenset()  # the browser tests reach neither module
    unrelated = "tests/stewardship/unrelated.py"
    assert paths.classify([unrelated], outside, inputs) == NEITHER
    assert paths.classify(["tests/stewardship/probe.py"], outside, inputs) == NO_BROWSER
    assert paths.classify(["tools/other.sh"], None, inputs) == CONTAINERS


def test_a_deleted_path_runs_compose(tmp_path):
    """A deleted file a host-side test may still name runs compose-core;
    deleted documentation, or a deleted file of the commit message check
    (#3241), does not."""
    synthetic_compose_tree(tmp_path, "")
    assert paths.decide_paths(["tools/gone.sh"], tmp_path) == CONTAINERS
    assert paths.decide_paths(["docs/gone.md"], tmp_path) == NONE
    assert paths.decide_paths(["tools/ci/commitlint/gone.mjs"], tmp_path) == NONE
    assert paths.decide_paths(["tools/other.sh"], tmp_path) == OPERATIONAL


def test_an_unparsable_host_test_runs_compose(tmp_path):
    """A host-side test that does not parse leaves compose-core always on."""
    synthetic_compose_tree(tmp_path, "def broken(:\n")
    assert paths.compose_inputs(tmp_path) is None
    assert paths.classify(["docs/a.md"], None, None) == COMPOSE


@pytest.mark.parametrize(
    "text",
    ["", "services: {}\n", "services:\n  tests:\n    volumes: [a:b]\n", "{"],
)
def test_unreadable_compose_mounts_run_compose(tmp_path, text):
    """A missing or unexpected Compose file can only make compose-core run."""
    target = tmp_path / paths.COMPOSE_DEVELOPMENT
    target.parent.mkdir(parents=True)
    target.write_text(text)
    assert paths.compose_mounts(tmp_path) is None
    assert paths.compose_mounts(tmp_path / "missing") is None
    assert paths.classify(["docs/guides/a.md"], None, None) == COMPOSE


def test_a_whole_repository_mount_runs_compose_for_everything(tmp_path):
    """A mount of the repository root normalises to "", which matches nothing
    by prefix; it must mean "everything is mounted", so compose-core runs."""
    target = tmp_path / paths.COMPOSE_DEVELOPMENT
    target.parent.mkdir(parents=True)
    target.write_text(
        "services:\n  tests:\n    volumes:\n"
        "      - {source: ../.., target: /app}\n"
        "      - {source: ../../src, target: /app/src}\n"
    )
    assert paths.compose_mounts(tmp_path) is None
    assert paths.classify(["LICENSE"], None, None)["compose"] is True


def test_browser_closure_covers_what_the_browser_tests_import():
    """The closure starts at the browser tests and Django's implicit inputs.

    Direct imports, transitive imports, template tag libraries and dotted
    module strings (settings, include()) are all followed, but some
    application Python stays outside, or the rule could never skip anything.
    """
    closure = reachable()
    assert closure is not None
    for module in (
        # tests/stewardship/browser/conftest.py imports these directly.
        "src/parishkit/stewardship/accounts/campaign_forms.py",
        "src/parishkit/stewardship/campaigns/domain.py",
        # Template tag libraries and the settings that name the URL routes.
        "src/parishkit/stewardship/accounts/templatetags/stewardship.py",
        "src/parishkit/stewardship/settings/base.py",
        "src/parishkit/stewardship/urls.py",
        # Django's implicit app modules (django.setup(), admin autodiscover).
        "src/parishkit/stewardship/accounts/apps.py",
        "tests/stewardship/browser/conftest.py",
    ):
        assert module in closure, module
    application = {
        path.relative_to(ROOT).as_posix() for path in (ROOT / "src").rglob("*.py")
    }
    assert application - closure
    # Sync's own tree is never part of it (#2208).
    assert not [path for path in closure if path.startswith("src/parishkit/sync/")]


def test_sync_settings_and_apps_never_start_the_browser_closure(tmp_path):
    """Sync's implicit Django modules are not browser roots (#2208).

    The same file names under Stewardship's tree do start the closure, so
    only the exclusion keeps Sync's out, and a shared change they import no
    longer runs the browser engines for them.
    """
    files = {
        "tests/stewardship/browser/test_page.py": "",
        "src/parishkit/__init__.py": "",
        "src/parishkit/shared.py": "",
        "src/parishkit/sync/__init__.py": "",
        "src/parishkit/sync/settings/test.py": "import parishkit.shared\n",
        "src/parishkit/sync/apps.py": "",
        "src/parishkit/sync/models.py": "",
        "src/parishkit/stewardship/__init__.py": "",
        "src/parishkit/stewardship/apps.py": "",
    }
    for name, text in files.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(text)
    assert paths.browser_modules(tmp_path) == {
        "tests/stewardship/browser/test_page.py",
        "src/parishkit/stewardship/apps.py",
    }


def test_browser_closure_resolves_relative_and_string_imports(tmp_path):
    """A synthetic tree pins each kind of import edge, and parse failures."""
    files = {
        "tests/stewardship/browser/test_page.py": "from parishkit.app import forms\n",
        "src/parishkit/__init__.py": "",
        "src/parishkit/app/__init__.py": "",
        "src/parishkit/app/forms.py": "from . import widgets\nfrom .. import shared\n",
        "src/parishkit/app/widgets.py": "ROUTES = 'parishkit.app.routes'\n",
        "src/parishkit/app/routes.py": "",
        "src/parishkit/shared.py": "",
        "src/parishkit/app/worker.py": "from parishkit.app import forms\n",
        "src/parishkit/app/templatetags/tags.py": "import parishkit.app.filters\n",
        "src/parishkit/app/filters.py": "",
    }
    for name, text in files.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(text)
    reachable = paths.browser_modules(tmp_path)
    assert reachable == {
        name for name in files if name != "src/parishkit/app/worker.py"
    }
    (tmp_path / "src/parishkit/app/routes.py").write_text("def broken(:\n")
    assert paths.browser_modules(tmp_path) is None


def test_deleted_application_modules_run_the_browser_engines(tmp_path):
    """A deleted module's importers cannot be traced, so never skip for it."""
    (tmp_path / "tests/stewardship/browser").mkdir(parents=True)
    (tmp_path / "tests/stewardship/browser/test_a.py").write_text("")
    (tmp_path / "src/parishkit").mkdir(parents=True)
    (tmp_path / "src/parishkit/kept.py").write_text("")
    git = fake_git(["m b h"], ["src/parishkit/kept.py"])
    assert paths.decide("pull_request", tmp_path, git=git) == NO_BROWSER
    git = fake_git(["m b h"], ["src/parishkit/gone.py"])
    assert paths.decide("pull_request", tmp_path, git=git) == ALL


def write_tree(root, files):
    """Write ``files`` (path: text) under ``root``."""
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text)


def test_pytest_path_is_the_root_and_each_test_base_directory(tmp_path):
    """pytest's prepend mode puts each test module's first directory without
    an __init__.py on sys.path; the checkout root comes first (#2981)."""
    write_tree(
        tmp_path,
        {
            "tests/test_a.py": "",
            "tests/pkg/__init__.py": "",
            "tests/pkg/test_b.py": "",
            "tests/pkg/inner/__init__.py": "",
            "tests/pkg/inner/conftest.py": "",
            # A test directory that is no package is a base of its own.
            "tests/loose/test_c.py": "",
            # Helpers alone put nothing on the path, nor do node_modules.
            "tests/helpers_only/helper.py": "",
            "tests/js/node_modules/pkg/test_d.py": "",
        },
    )
    assert paths.pytest_path(tmp_path) == (
        tmp_path,
        tmp_path / "tests",
        tmp_path / "tests/loose",
    )


def test_the_checkouts_tests_resolve_bare_names_from_tests():
    """Every test module's base directory is tests/ itself, which is what
    lets test code import top-level test modules by bare names (#2981)."""
    assert paths.pytest_path(ROOT) == (ROOT, ROOT / "tests")


def test_pytest_configuration_keeps_the_default_import_path():
    """pytest_path models pytest's defaults; a setting that changes them
    (pythonpath, an import mode, other test file names, namespace package
    discovery, a package marker for tests/ itself) needs it changed too
    (#2981)."""
    options = tomllib.loads((ROOT / "pyproject.toml").read_text())["tool"]["pytest"]
    settings = options["ini_options"]
    changes_path = {"pythonpath", "python_files", "consider_namespace_packages"}
    assert not changes_path & set(settings)
    assert "import-mode" not in str(settings.get("addopts", ""))
    for other in ("pytest.ini", "setup.cfg", "tox.ini", "tests/__init__.py"):
        assert not (ROOT / other).exists(), other


def test_bare_module_files_resolve_bare_and_nested_names(tmp_path):
    """Bare names load test-tree files, packages load their __init__ too, and
    names outside the checkout load nothing (#2981)."""
    write_tree(
        tmp_path,
        {
            "tests/test_source.py": "",
            "tests/shared_ui/__init__.py": "",
            "tests/shared_ui/toggletip.py": "",
            "tests/stewardship/__init__.py": "",
            "tests/stewardship/factory.py": "",
        },
    )
    entries = paths.pytest_path(tmp_path)
    tests = tmp_path / "tests"

    def files(name):
        """The resolved files of one name, as a set."""
        return set(paths.bare_module_files(name, entries))

    assert files("test_source") == {tests / "test_source.py"}
    assert files("test_source.family") == {tests / "test_source.py"}
    assert files("shared_ui.toggletip") == {
        tests / "shared_ui/__init__.py",
        tests / "shared_ui/toggletip.py",
    }
    # The same file by its tests.… name, from the root entry.
    assert files("tests.stewardship.factory") == {
        tests / "stewardship/__init__.py",
        tests / "stewardship/factory.py",
    }
    assert files("json") == files("parishkit.config") == files("missing") == set()


@pytest.mark.parametrize(
    "name,lost",
    [
        # Test-tree modules, packages and namespace directories.
        ("test_source", False),
        ("test_source.family", False),
        ("shared_ui.toggletip", False),
        ("tests.stewardship.factory", False),
        # A namespace directory no interpreter path holds.
        ("namespace_2981.helper", False),
        # The standard library and installed packages.
        ("json", False),
        ("os.path", False),
        ("__future__", False),
        ("pytest", False),
        ("yaml", False),
        # Anything else may be a test module the walk cannot place, such as
        # a deleted one a test still imports.
        ("no_such_module_2981", True),
        ("test_deleted_2981.family", True),
        # A test module's name is never a library's, even when one by that
        # name is importable outside the test tree (fake_libraries below).
        ("test_installed_2981", True),
        ("installed_2981_test.family", True),
        ("conftest", True),
        ("installed_2981", False),
    ],
)
def test_unresolved_names_neither_test_files_nor_installed_modules(
    tmp_path, monkeypatch, name, lost
):
    """Only a name no import path entry, library or package holds is lost,
    and a name shaped like a test module is never a library's (#2981)."""
    write_tree(
        tmp_path,
        {
            "tests/test_source.py": "",
            "tests/shared_ui/__init__.py": "",
            "tests/shared_ui/toggletip.py": "",
            "tests/stewardship/factory.py": "",
            "tests/namespace_2981/helper.py": "",
            # Importable from the interpreter's path, outside the entries.
            "fake_libraries/test_installed_2981.py": "",
            "fake_libraries/installed_2981_test.py": "",
            "fake_libraries/conftest.py": "",
            "fake_libraries/installed_2981.py": "",
        },
    )
    monkeypatch.syspath_prepend(tmp_path / "fake_libraries")
    assert paths.unresolved(name, paths.pytest_path(tmp_path)) is lost


def database_tree(root, extra=None):
    """A checkout whose database tests import top-level test modules by
    bare names, directly and through a helper (#2981)."""
    write_tree(
        root,
        {
            "tests/conftest.py": "import pytest\n",
            "tests/test_base.py": "def page():\n    return 1\n",
            "tests/test_source.py": "from test_base import page\n",
            "tests/test_plain.py": "import json\n",
            "tests/test_browser_only.py": "",
            "tests/stewardship/__init__.py": "",
            "tests/stewardship/samples.py": "from test_source import page\n",
            "tests/stewardship/database/__init__.py": "",
            "tests/stewardship/database/test_a.py": (
                "from tests.stewardship.samples import page\n"
            ),
            "tests/stewardship/database/test_b.py": "import test_plain_2\n",
            "tests/test_plain_2.py": "",
            "tests/stewardship/browser/__init__.py": "",
            # A browser test's missing import is no database doubt.
            "tests/stewardship/browser/test_page.py": (
                "import test_browser_only\nimport no_such_module_2981\n"
            ),
            **(extra or {}),
        },
    )
    return root


def test_database_closure_follows_bare_imports(tmp_path):
    """Direct and transitive bare imports of top-level test modules are in
    the database tests' closure; others stay out (#2981)."""
    found = paths.database_modules(database_tree(tmp_path))
    assert {path for path in found if path.count("/") == 1} == {
        "tests/conftest.py",
        "tests/test_base.py",
        "tests/test_source.py",
        "tests/test_plain_2.py",
    }
    assert "tests/stewardship/samples.py" in found
    assert not [path for path in found if "/browser/" in path]


@pytest.mark.parametrize(
    "extra",
    [
        # A database test imports what no path, library or package holds.
        {"tests/stewardship/database/test_c.py": "import test_deleted_2981\n"},
        # So does a helper they reach.
        {"tests/stewardship/samples.py": "from test_gone_2981 import page\n"},
        # A module in the closure does not parse.
        {"tests/test_base.py": "def broken(:\n"},
    ],
)
def test_database_closure_doubts_run_the_group(tmp_path, extra, capsys):
    """An import the walk cannot place or a file it cannot parse leaves the
    closure unknown, which runs the PostgreSQL group (#2981)."""
    root = database_tree(tmp_path, extra)
    assert paths.database_modules(root) is None
    plain = paths.decide_paths(["tests/test_plain.py"], root)
    assert plain["postgresql"] is True
    if "2981" in next(iter(extra.values())):
        assert "_2981" in capsys.readouterr().err


def test_no_database_roots_leave_the_closure_unknown(tmp_path):
    """A tree without database tests or conftests has no closure to trust."""
    write_tree(tmp_path, {"tests/test_plain.py": ""})
    assert paths.database_modules(tmp_path) is None


@pytest.mark.parametrize(
    "path,postgresql,browser",
    [
        ("tests/test_source.py", True, False),
        ("tests/test_base.py", True, False),
        ("tests/test_plain_2.py", True, False),
        ("tests/test_browser_only.py", False, True),
        ("tests/test_plain.py", False, False),
        # A deleted module's importers cannot be traced in either closure
        # (an import inside a function may leave no unresolved name), so
        # it runs both groups.
        ("tests/test_gone.py", True, True),
    ],
)
def test_top_level_test_modules_run_the_groups_that_load_them(
    tmp_path, path, postgresql, browser
):
    """The group decision consults both closures for tests/test_*.py (#2981)."""
    decision = paths.decide_paths([path], database_tree(tmp_path))
    assert decision["operational"] is True
    assert decision["postgresql"] is postgresql
    assert decision["browser"] is browser


@pytest.mark.parametrize(
    "importer",
    [
        # Inside a function: tests.… resolves at its top-level name, so
        # unresolved() sees nothing missing.
        "def load():\n    from tests.test_gone import page\n",
        "def load():\n    import tests.test_gone\n",
        # The bare form, which unresolved() also catches.
        "def load():\n    import test_gone\n",
        # No importer left at all: still never proven unused.
        "",
    ],
)
def test_a_deleted_top_level_test_module_runs_the_shards(tmp_path, importer):
    """A deleted top-level test module counts as loaded by the database
    tests: the checkout cannot show which of them still imports it (#2981)."""
    root = database_tree(tmp_path, {"tests/stewardship/database/test_c.py": importer})
    decision = paths.decide_paths(["tests/test_gone.py"], root)
    assert decision["postgresql"] is True
    assert decision["operational"] is True


@pytest.mark.parametrize(
    "loader",
    [
        'import importlib\nimportlib.import_module("test_dynamic")\n',
        '__import__("test_dynamic")\n',
        'import pytest\npytest.importorskip("test_dynamic")\n',
        'pytest_plugins = ["test_dynamic"]\n',
        (
            "from importlib.util import spec_from_file_location\n"
            'spec_from_file_location("x", "tests/test_dynamic.py")\n'
        ),
    ],
)
def test_top_level_modules_named_in_the_database_closure_count(tmp_path, loader):
    """Loads no import statement shows are caught by a backstop: a top-level
    test module a closure file names in a quoted module name, or in a quoted
    path beside a path loader, counts as loaded, and what it imports or
    names is followed in turn (#2981)."""
    root = database_tree(
        tmp_path,
        {
            "tests/stewardship/database/test_c.py": loader,
            "tests/test_dynamic.py": (
                "from helper_2981 import page\n"
                "NEXT = 'test_round_two'\n"
                # None of these loads test_partial: a longer name, a path
                # with no path loader in this file (as tests/conftest.py
                # lists modules), and a comment.
                "HELPER = 'test_partial_helper'\n"
                "FILES = ['tests/test_partial.py', 'test_partial.py']\n"
                "# test_partial\n"
            ),
            # Reached only by following test_dynamic's imports.
            "tests/helper_2981.py": "from test_followed import page\n",
            "tests/test_followed.py": "page = 1\n",
            "tests/test_round_two.py": "",
            "tests/test_partial.py": "",
        },
    )
    found = paths.database_modules(root)
    assert {
        "tests/test_dynamic.py",
        "tests/helper_2981.py",
        "tests/test_followed.py",
        "tests/test_round_two.py",
    } <= found
    assert "tests/test_partial.py" not in found
    assert paths.decide_paths(["tests/test_dynamic.py"], root)["postgresql"] is True
    plain = paths.decide_paths(["tests/test_partial.py"], root)
    assert plain["postgresql"] is False


def test_the_group_decision_parses_the_database_closure_once(tmp_path, monkeypatch):
    """The shared UI check and the top-level test modules share one
    computation of the database tests' closure (#2975, #2981)."""
    root = database_tree(tmp_path)
    calls = []

    def database_modules(root):
        calls.append(root)
        return frozenset()

    monkeypatch.setattr(paths, "database_modules", database_modules)
    changed = ["tests/shared_ui/toggletip.py", "tests/test_plain.py"]
    decision = paths.decide_paths(changed, root)
    assert calls == [root]
    assert decision["postgresql"] is False


def test_real_database_tests_load_test_parishsoft_source(monkeypatch):
    """The concrete miss of #2981: database tests and the source sample
    builders import tests/test_parishsoft_source.py by its bare name, so a
    change to it, or to the module it imports, runs the PostgreSQL group,
    while a top-level test module nothing imports still does not."""
    monkeypatch.setattr(paths, "browser_modules", lambda root: reachable())
    found = database()
    monkeypatch.setattr(paths, "database_modules", lambda root: found)
    assert {"tests/test_parishsoft_source.py", "tests/test_parishsoft.py"} <= found
    for changed in ("tests/test_parishsoft_source.py", "tests/test_parishsoft.py"):
        assert paths.decide_paths([changed], ROOT)["postgresql"] is True, changed
    assert paths.decide_paths(["tests/test_config.py"], ROOT) == OPERATIONAL
    # compose-core's host-side tests load the ParishSoft sample rows
    # (runtime_setup_compose.py), which live in a helper since #3068.
    assert "tests/parishsoft_samples.py" in inputs()
    assert "tests/test_parishsoft_source.py" not in inputs()


# Every tracked top-level entry, pinned so that a new one is a conscious
# decision. Anything not matched by an explicit rule already runs everything;
# this keeps that default from being silently narrowed later.
TOP_LEVEL = {
    ".dockerignore",
    ".github",
    ".gitignore",
    ".grype.yaml",
    ".pymarkdown.json",
    ".release-please-manifest.json",
    "AGENTS.md",
    "CLAUDE.md",
    "LICENSE",
    "README.md",
    "coverage-stewardship.toml",
    "deploy",
    "docs",
    "install.py",
    "parishkit-logo.png",
    "pyproject.toml",
    "requirements",
    "requirements.txt",
    "scripts",
    "src",
    "tests",
    "tools",
}


# The application image has no git or checkout, where tracked_paths skips;
# validate runs this on the host with --require-no-skips, where both exist.
def test_path_groups_are_pinned_for_every_top_level_entry():
    """A new top-level directory fails here until its path group is decided."""
    listed = tracked_paths()
    assert {path.split("/", 1)[0] for path in listed} == TOP_LEVEL
    # Only these top-level entries have any rule that can skip a group.
    patterns = [
        *(pattern for patterns, _ in paths.RULES for pattern in patterns),
        *paths.APPLICATION_PYTHON,
    ]
    assert {pattern.split("/", 1)[0] for pattern in patterns} == {
        ".pymarkdown.json",
        "AGENTS.md",
        "CLAUDE.md",
        "LICENSE",
        "docs",
        "scripts",
        "src",
        "tests",
        "tools",
    }


# Database and browser test files, and the shared tests/stewardship helpers
# they import, that name a checkout directory outside src/ and tests/: each
# either reads a file there (which must then run its group) or only mentions
# the path in page text (None).
CHECKOUT_READERS = {
    "tests/stewardship/database/test_answers_after_backup_postgresql.py": (
        "docs/guides/stewardship-answers-after-backup.md"
    ),
    "tests/stewardship/database/test_ops_sql_postgresql.py": (
        "tools/stewardship-ops/predeploy.sql"
    ),
    "tests/stewardship/database/test_source_drop_examples_postgresql.py": (
        "tools/stewardship-ops/pk-restore"
    ),
    "tests/stewardship/database/test_upgrade_parity_postgresql.py": (
        "tools/release_tags.py"
    ),
    "tests/stewardship/database/test_mail_send_report_postgresql.py": (
        "docs/guides/stewardship-mail-send-report.md"
    ),
    # The operational restore test reads pk-restore's query (#4246): a change
    # under tools/ runs every operational scenario.
    "tests/stewardship/runtime_backup_restore.py": None,
    # The shell-text helper reads tools/stewardship-ops/ for the operator
    # script tests (test_ops_ssh_kex.py, test_ops_pid_checks.py), which run
    # only in the non-database suite, which every Stewardship run covers
    # (#2890): the carriers, or validate and stewardship-baseline (#3573).
    "tests/stewardship/shell_text.py": None,
    # The updater's state for the recovery tools' tests reads operator
    # scripts for test_updater_recovery.py and host/test_recovery_tools.py,
    # in the same non-database suite (#3550).
    "tests/stewardship/updater_state.py": None,
}
CHECKOUT_DIRECTORIES = ("docs", "tools", "scripts", "deploy", ".github")


def names_checkout_directory(path):
    """Whether a test file has a string naming a non-source checkout path."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    return any(
        isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and node.value.split("/", 1)[0] in CHECKOUT_DIRECTORIES
        for node in ast.walk(tree)
    )


def test_database_and_browser_test_checkout_inputs_are_pinned():
    """A database or browser test reading docs or tools keeps its group.

    The path rules skip the shards for documentation and tools, so a test
    there that reads such a file must be listed in DATABASE_INPUTS. A new
    reader fails here until it is.
    """
    candidates = [
        *(ROOT / "tests/stewardship/database").rglob("*.py"),
        *(ROOT / "tests/stewardship/browser").rglob("*.py"),
        # Shared helpers (factories, fakes, conftest); test modules here run
        # only in the non-database suite, which every Stewardship run covers.
        *(
            path
            for path in (ROOT / "tests/stewardship").glob("*.py")
            if not path.name.startswith("test_")
        ),
    ]
    readers = {
        path.relative_to(ROOT).as_posix()
        for path in candidates
        if "node_modules" not in path.parts and names_checkout_directory(path)
    }
    assert readers == set(CHECKOUT_READERS)
    for reader, input_path in CHECKOUT_READERS.items():
        if input_path is not None:
            group = "postgresql" if "/database/" in reader else "browser"
            assert (ROOT / input_path).exists(), input_path
            assert paths.classify([input_path], reachable())[group] is True


# A help topic, and the test trees whose tests may read the topics.
HELP_TOPIC = "src/parishkit/stewardship/help/en/users.md"
HELP_READERS = {
    "postgresql": "tests/stewardship/database",
    "browser": "tests/stewardship/browser",
}


def test_help_topic_readers_keep_their_groups():
    """A help topic runs each group whose tests read the topics, and no other.

    Tests read the topics at run time (``topics.load_topics``, or a path
    through ``help/en``), so no import edge or coverage record ties a topic
    to them: the help rule must name their group. A new reader in a tree
    fails here until the rule gains its group, and the last one leaving
    fails until the rule drops it (#2844 verification).
    """
    groups = paths.needs(HELP_TOPIC, frozenset())
    for group, tree in HELP_READERS.items():
        readers = [
            path
            for path in (ROOT / tree).rglob("*.py")
            if "node_modules" not in path.parts
            and any(
                word in path.read_text(encoding="utf-8")
                for word in ("load_topics", "help/en")
            )
        ]
        assert (group in groups) == bool(readers), (group, readers)


def fake_git(parents, diff, base=None, show=None):
    """Stub git: answer the parent, merge-base, diff and show queries,
    recording each. ``show`` is a file's text, split into lines unless the
    caller asks for ``lines=False`` as run_git would."""
    calls = []
    answers = {"rev-list": parents, "merge-base": base, "diff": diff, "show": show}

    def run(root, *args, lines=True):
        """Return the canned answer for one git query."""
        calls.append(args)
        answer = answers[args[0]]
        return answer.splitlines() if lines and isinstance(answer, str) else answer

    run.calls = calls
    return run


def test_changed_paths_diffs_the_test_merge_commit_against_its_base():
    """A two-parent HEAD is GitHub's test merge; its first parent is the base."""
    git = fake_git(["merge base head"], ["docs/guide.md"])
    assert paths.changed_paths(Path("."), git) == ["docs/guide.md"]
    assert git.calls == [
        ("rev-list", "--parents", "-n", "1", "HEAD"),
        ("diff", "--name-only", "--no-renames", "HEAD^1", "HEAD"),
    ]
    assert paths.decide("pull_request", ROOT, git=git) == NONE


@pytest.mark.parametrize(
    "parents",
    [None, [], ["single parent"], ["octopus a b c"], ["merge base head", "x"]],
)
def test_anything_but_a_two_parent_merge_runs_everything(parents):
    """A single-parent HEAD would diff only its last commit, so never skip."""
    git = fake_git(parents, ["docs/guide.md"])
    assert paths.changed_paths(Path("."), git) is None
    assert paths.decide("pull_request", ROOT, git=git) == ALL


def test_a_failed_diff_runs_everything():
    """A git failure after the parent check never skips work."""
    assert paths.decide("pull_request", ROOT, git=fake_git(["m b h"], None)) == ALL


@pytest.mark.parametrize(
    "event,jobs",
    [
        ("workflow_dispatch", "all"),
        ("workflow_dispatch", ""),
        ("push", "affected"),
        ("merge_group", "affected"),
    ],
)
def test_other_events_never_consult_git(event, jobs):
    """Pushes, default dispatches and anything else always run every group."""
    git = fake_git(["m b h"], ["docs/guide.md"], ["base"])
    assert paths.decide(event, ROOT, jobs, git) == ALL
    assert git.calls == []


def test_affected_dispatch_diffs_the_branch_against_its_main_merge_base():
    """An explicit "affected" dispatch classifies the branch's own changes."""
    git = fake_git(None, ["docs/guide.md"], ["abc123"])
    assert paths.decide("workflow_dispatch", ROOT, "affected", git) == NONE
    assert git.calls == [
        ("merge-base", "origin/main", "HEAD"),
        ("diff", "--name-only", "--no-renames", "abc123", "HEAD"),
    ]


@pytest.mark.parametrize(
    "base,diff", [(None, ["docs/a.md"]), ([], ["docs/a.md"]), (["a", "b"], ["x"])]
)
def test_affected_dispatch_without_one_merge_base_runs_everything(base, diff):
    """No fetched main (or an ambiguous answer) can never thin a dispatch."""
    git = fake_git(None, diff, base)
    assert paths.decide("workflow_dispatch", ROOT, "affected", git) == ALL


def test_a_git_query_past_its_limit_is_logged_and_runs_everything(monkeypatch, capsys):
    """A hung git is stopped at its limit, logged (#287), and never skips work."""

    def hang(command, **kwargs):
        """Behave like quality_process.run when the time limit passes."""
        assert kwargs["timeout"] == paths.GIT_TIMEOUT_SECONDS
        raise subprocess.TimeoutExpired(command, kwargs["timeout"])

    monkeypatch.setattr(paths.quality_process, "run", hang)
    assert paths.run_git(ROOT, "merge-base", "origin/main", "HEAD") is None
    message = capsys.readouterr().err
    assert "stopped 'git merge-base origin/main HEAD' after" in message
    assert f"(limit {paths.GIT_TIMEOUT_SECONDS}s)" in message
    assert paths.decide("workflow_dispatch", ROOT, "affected") == ALL


def test_missing_git_runs_everything(tmp_path, monkeypatch, capsys):
    """The slim application image has no git; that must not skip anything."""
    monkeypatch.setenv("PATH", str(tmp_path))
    assert paths.run_git(tmp_path, "status") is None
    assert "cannot run 'git status'" in capsys.readouterr().err
    assert paths.decide("pull_request", tmp_path) == ALL
    assert paths.decide("workflow_dispatch", tmp_path, "affected") == ALL


def git(root, *args):
    """Run git quietly in a throwaway repository."""
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
        cwd=root,
        check=True,
        capture_output=True,
    )


def commit(root, name, text):
    """Write one file and commit it."""
    (root / name).parent.mkdir(parents=True, exist_ok=True)
    (root / name).write_text(text)
    git(root, "add", ".")
    git(root, "commit", "-q", "-m", name)


@pytest.mark.skipif(shutil.which("git") is None, reason="git is not installed")
def test_a_failed_git_query_is_logged(tmp_path, capsys):
    """A non-zero git exit is logged with its reason and runs everything."""
    git(tmp_path, "init", "-q")
    # A fresh repository has no HEAD commit, so this exits non-zero.
    assert paths.run_git(tmp_path, "rev-parse", "--verify", "HEAD") is None
    message = capsys.readouterr().err
    assert "'git rev-parse --verify HEAD' exited" in message
    assert "running every job group" in message


# The application image deliberately has no git, hence the skip; validate
# runs this on the host with --require-no-skips, where git is always present.
@pytest.mark.skipif(shutil.which("git") is None, reason="git is not installed")
def test_real_git_merge_commit_diff(tmp_path):
    """End to end against real git: the merge diff, then a single-parent HEAD."""
    git(tmp_path, "init", "-q", "-b", "main")
    commit(tmp_path, "base.py", "base\n")
    git(tmp_path, "checkout", "-q", "-b", "topic")
    commit(tmp_path, "docs/one.md", "one\n")
    commit(tmp_path, "docs/two.md", "two\n")
    # On the topic head itself (single parent) the last commit alone would
    # look like the whole change; the classifier must refuse to skip.
    assert paths.changed_paths(tmp_path) is None
    git(tmp_path, "checkout", "-q", "main")
    commit(tmp_path, "other.py", "other\n")
    git(tmp_path, "merge", "-q", "--no-ff", "-m", "test merge", "topic")
    assert paths.changed_paths(tmp_path) == ["docs/one.md", "docs/two.md"]
    # This throwaway tree has no Compose file, so compose-core must run.
    assert paths.decide("pull_request", tmp_path) == COMPOSE


@pytest.mark.skipif(shutil.which("git") is None, reason="git is not installed")
def test_git_show_text_is_returned_unaltered(tmp_path):
    """base_workflow compares a file's text, so lines=False keeps git's
    output whole: the final newline and characters that splitlines() treats
    as line breaks (#2975)."""
    git(tmp_path, "init", "-q")
    text = "a: 1\nb: 'x\x0cy'\n"
    commit(tmp_path, "f.yml", text)
    assert paths.run_git(tmp_path, "show", "HEAD:f.yml", lines=False) == text
    assert paths.run_git(tmp_path, "show", "HEAD:f.yml") == text.splitlines()


@pytest.mark.skipif(shutil.which("git") is None, reason="git is not installed")
def test_real_git_affected_dispatch(tmp_path):
    """A branch diffs from its merge base; a commit on main runs everything.

    A commit that is already on main when the run starts has an empty diff,
    so even an "affected" dispatch of it runs every group. That says nothing
    about a run made before the commit reached main, which is why release.yml
    and release.sh also refuse any run named "CI (jobs: affected)".
    """
    git(tmp_path, "init", "-q", "-b", "main")
    commit(tmp_path, "base.py", "base\n")
    git(tmp_path, "checkout", "-q", "-b", "topic")
    commit(tmp_path, "docs/one.md", "one\n")
    git(tmp_path, "checkout", "-q", "main")
    commit(tmp_path, "other.py", "other\n")
    git(tmp_path, "update-ref", "refs/remotes/origin/main", "main")
    git(tmp_path, "checkout", "-q", "topic")
    assert paths.branch_paths(tmp_path) == ["docs/one.md"]
    assert paths.decide("workflow_dispatch", tmp_path, "affected") == COMPOSE
    assert paths.decide("workflow_dispatch", tmp_path, "all") == ALL
    git(tmp_path, "checkout", "-q", "main")
    assert paths.branch_paths(tmp_path) == []
    assert paths.decide("workflow_dispatch", tmp_path, "affected") == ALL


# A page, a style sheet, a script, an icon, a help topic, documents and test
# files: a pull request of these alone runs two operational scenarios (#4127)
# and leaves out compose-core's two long steps (#4271).
FEWER = (
    "src/parishkit/stewardship/accounts/templates/stewardship/x.html",
    "src/parishkit/ui/static/ui/x.css",
    "src/parishkit/stewardship/accounts/static/stewardship/x.js",
    "src/parishkit/stewardship/accounts/static/stewardship/x.svg",
    "src/parishkit/stewardship/help/en/users.md",
    "docs/guides/x.md",
    "CLAUDE.md",
    "tests/stewardship/test_quality_paths.py",
    "tests/stewardship/database/__init__.py",
    "tests/test_ci_affected.py",
)


def test_pages_help_documents_and_tests_run_two_scenarios():
    """Each kind alone, and all of them together."""
    for changed in (*([path] for path in FEWER), FEWER):
        assert paths.scenario_choice(changed, ROOT)[0] == "two", changed


@pytest.mark.parametrize(
    "path",
    [
        # Application Python, templates' neighbours included.
        "src/parishkit/stewardship/accounts/views.py",
        "src/parishkit/stewardship/accounts/templates/stewardship/x.py",
        "src/parishkit/stewardship/accounts/static/stewardship/x.py",
        "docs/specs/stewardship/ui/x.py",
        "tools/x.py",
        # Settings, schema, migrations, CI, image inputs, scripts.
        "src/parishkit/stewardship/settings/base.py",
        "src/parishkit/stewardship/schema/functions.sql",
        "src/parishkit/stewardship/accounts/migrations/0009_x.py",
        "src/parishkit/stewardship/quality_paths.py",
        ".github/workflows/ci.yml",
        "deploy/stewardship/Dockerfile",
        "requirements/stewardship.txt",
        "pyproject.toml",
        "README.md",
        "tools/stewardship-upgrade-host.sh",
        "scripts/x/run.py",
        # Test data, other files beside pages, and a kind nobody listed.
        "tests/stewardship/fixtures/x.json",
        "src/parishkit/stewardship/accounts/templates/stewardship/x.txt",
        "newdir/x",
        # A name git quotes matches no pattern.
        '"docs/caf\\303\\251.md"',
        # A deleted test file: a scenario may have loaded it.
        "tests/stewardship/test_gone.py",
        # What the scenarios load: the test, a conftest, a helper imported
        # inside a function, one imported by its bare name, and a probe it
        # reads by name.
        "tests/stewardship/test_operational_compose.py",
        "tests/conftest.py",
        "tests/stewardship/conftest.py",
        "tests/stewardship/runtime_backup_restore.py",
        "tests/parishsoft_samples.py",
        "tests/stewardship/runtime_setup_probe.py",
        # What compose-core's two long steps load (#4271): their tests, a
        # helper one imports, a probe and a test module one reads by name, and
        # a guide.
        "tests/stewardship/test_whole_update.py",
        "tests/stewardship/test_database_layout.py",
        "tests/stewardship/test_release_fingerprint_container.py",
        "tests/stewardship/bootstrap_factory.py",
        "tests/stewardship/runtime_broker_probe.py",
        "tests/stewardship/test_upgrade_script.py",
        "docs/guides/stewardship-backup-runbook.md",
    ],
)
def test_any_other_path_runs_all_eight_scenarios(path):
    """One such path beside qualifying ones is enough, and is named."""
    scenarios, reason = paths.scenario_choice([*FEWER, path], ROOT)
    assert scenarios == "all"
    assert path in reason


def test_no_known_change_runs_all_eight_scenarios(monkeypatch):
    """An empty or unreadable list, and an unknown set of loaded files."""
    for changed in (None, [], [""]):
        assert paths.scenario_choice(changed, ROOT)[0] == "all"
    for loaded in ("scenario_files", "long_step_files"):
        with monkeypatch.context() as patch:
            patch.setattr(paths, loaded, lambda root: None)
            assert paths.scenario_choice(FEWER, ROOT)[0] == "all"
    assert paths.scenario_choice(FEWER, ROOT)[0] == "two"


def test_only_a_pull_request_may_run_two_scenarios(monkeypatch):
    """Every other event runs all eight, without asking git (#4127)."""
    monkeypatch.setattr(paths, "changed_paths", lambda root, git: FEWER)
    assert paths.operational_scenarios("pull_request", ROOT)[0] == "two"
    monkeypatch.setattr(paths, "changed_paths", None)
    for event in ("workflow_dispatch", "push", "schedule", "", None):
        assert paths.operational_scenarios(event, ROOT)[0] == "all"
    # A pull request whose diff git cannot give.
    monkeypatch.setattr(paths, "changed_paths", lambda root, git: None)
    assert paths.operational_scenarios("pull_request", ROOT)[0] == "all"


def test_scenario_files_hold_every_test_module_pytest_loads():
    """Collecting the scenarios loads no test module the derived set misses."""
    script = (
        "import sys, pytest\n"
        "status = pytest.main(sys.argv[1:])\n"
        "for module in list(sys.modules.values()):\n"
        "    print('LOADED', getattr(module, '__file__', None))\n"
        "sys.exit(status)\n"
    )
    options = ["--collect-only", "-q", "-p", "no:cacheprovider"]
    done = subprocess.run(
        [sys.executable, "-c", script, str(paths.SCENARIO_TEST), *options],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert done.returncode == 0, done.stdout + done.stderr
    prefix = f"LOADED {ROOT / 'tests'}/"
    loaded = {
        f"tests/{line.removeprefix(prefix)}"
        for line in done.stdout.splitlines()
        if line.startswith(prefix)
    }
    assert str(paths.SCENARIO_TEST) in loaded
    assert loaded <= paths.scenario_files(ROOT)


def unseen_loads(source):
    """The lines of ``source`` that may load a file ``scenario_files`` misses.

    A path must be a literal, and a module loaded by a call or by
    ``pytest_plugins`` a literal full name (``tests.`` or ``parishkit.``):
    the closure follows no other string.
    """

    def followed(node):
        """Whether the closure follows this module name."""
        return isinstance(node, ast.Constant) and str(node.value).startswith(
            ("tests.", "parishkit.")
        )

    lines = []
    for node in ast.walk(ast.parse(source)):
        seen = True
        if isinstance(node, ast.Call):
            name = getattr(node.func, "attr", getattr(node.func, "id", ""))
            first = node.args[0] if node.args else None
            if name in ("with_name", "run_path"):
                seen = isinstance(first, ast.Constant)
            elif name in ("import_module", "__import__", "importorskip", "run_module"):
                seen = followed(first)
        elif isinstance(node, ast.Assign | ast.AnnAssign):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            if any(getattr(item, "id", "") == "pytest_plugins" for item in targets):
                # tests/conftest.py chooses its plugins with a condition.
                named = [n for n in ast.walk(node.value) if isinstance(n, ast.Constant)]
                seen = bool(named) and all(map(followed, named))
        if not seen:
            lines.append(node.lineno)
    return lines


@pytest.mark.parametrize(
    ("source", "seen"),
    [
        ('HERE.with_name("x.py")', True),
        ("HERE.with_name(name)", False),
        ('HERE.with_name(f"{name}.py")', False),
        ("run_path(path)", False),
        ('importlib.import_module("tests.stewardship.x")', True),
        ('import_module("shared_ui.x")', False),
        ('import_module(".x", __package__)', False),
        ("__import__(name)", False),
        ('pytest.importorskip("shared_ui.x")', False),
        ('pytest_plugins = ("tests.x", "parishkit.x")', True),
        ('pytest_plugins = ("tests.x", "shared_ui.x")', False),
        ('pytest_plugins = () if sync() else ("parishkit.x",)', True),
        ('pytest_plugins = "shared_ui.x"', False),
        ("pytest_plugins: list = names", False),
    ],
)
def test_unseen_loads_finds_each_form(source, seen):
    """The check below recognises what the closure cannot follow."""
    assert unseen_loads(source) == ([] if seen else [1])


# The one load by a computed name (#4271): the names stand beside it as
# "test_upgrade_script.py" and "test_prune_images_script.py", which the
# closure finds as files.
COMPUTED = {
    "tests/stewardship/test_whole_update.py": [
        'importlib.import_module(f".{Path(name).stem}", __package__)'
    ]
}


def test_scenario_helpers_load_nothing_the_closure_misses():
    """Else a later change of the loaded file would run two scenarios (#4127)
    and leave out compose-core's two long steps (#4271)."""
    scenarios, long_steps = paths.scenario_files(ROOT), paths.long_step_files(ROOT)
    assert "tests/stewardship/runtime_setup_probe.py" in scenarios
    for name in ("test_upgrade_script", "test_prune_images_script"):
        assert f"tests/stewardship/{name}.py" in long_steps
    # A named script or document (pk-restore, #4246) loads no Python, and a
    # change to Python outside tests/ runs everything.
    for name in scenarios | long_steps:
        if name.startswith("tests/") and name.endswith(".py"):
            text = (ROOT / name).read_text()
            lines = [text.splitlines()[n - 1].strip() for n in unseen_loads(text)]
            assert lines == COMPUTED.get(name, []), name


LONG_TEST = "tests/stewardship/test_long.py"


def write_long_step(root, text="", condition=paths.LONG_STEP):
    """Give ``root`` a compose-core job whose one long step runs a test."""
    workflow = root / paths.WORKFLOW
    workflow.parent.mkdir(parents=True, exist_ok=True)
    step = {"if": f"needs.decide.{condition} != 'two'", "run": f"pytest {LONG_TEST}"}
    jobs = {paths.COMPOSE_JOB: {"steps": [step]}}
    workflow.write_text(yaml.safe_dump({"jobs": jobs}))
    test = root / LONG_TEST
    test.parent.mkdir(parents=True, exist_ok=True)
    test.write_text(text)


def test_long_step_files_are_what_the_two_steps_load():
    """The two steps' own files, and the helpers of their tests (#4271)."""
    files = paths.long_step_files(ROOT)
    named = paths.compose_job_files(ROOT, paths.LONG_STEP)
    assert named == {
        "tools/ci/whole-update-test.sh",
        *(
            f"tests/stewardship/test_{name}.py"
            for name in (
                "whole_update",
                "database_provisioning_container",
                "database_layout",
                "runtime_provisioning_container",
                "runtime_ingress_container",
                "broker_valkey_container",
                "release_fingerprint_container",
            )
        ),
    }
    assert named <= files
    # A test of another step, which one of these takes a fixture from.
    assert "tests/stewardship/test_container_isolation.py" in files - named
    # Nothing that holds every page.
    assert "src/parishkit" not in files


def test_long_step_files_follow_the_steps(tmp_path):
    """A helper joins by being used; the whole package does not. No step
    that names the decision, or an unreadable test, is a doubt."""
    page = "src/parishkit/templates/x.html"
    for name in (page, "tests/stewardship/helper.py", "tests/stewardship/other.py"):
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text("")
    (tmp_path / paths.SCENARIO_TEST).write_text("")
    write_long_step(tmp_path, "from .helper import x\nSOURCE = 'src/parishkit'\n")
    helper = "tests/stewardship/helper.py"
    assert paths.long_step_files(tmp_path) == {LONG_TEST, helper}
    assert paths.scenario_choice([page], tmp_path)[0] == "two"
    assert paths.scenario_choice(["tests/stewardship/other.py"], tmp_path)[0] == "two"
    assert paths.scenario_choice([helper], tmp_path) == (
        "all",
        f"the container tests load {helper}",
    )
    write_long_step(tmp_path, "def (\n")
    assert paths.long_step_files(tmp_path) is None
    write_long_step(tmp_path, condition="outputs.compose")
    assert paths.long_step_files(tmp_path) is None
    assert paths.scenario_choice([page], tmp_path)[0] == "all"


def test_a_deleted_page_a_scenario_file_names_runs_all_eight(tmp_path):
    """Another deleted page or document does not (#4127)."""
    write_long_step(tmp_path)
    test = tmp_path / paths.SCENARIO_TEST
    test.write_text('A = ROOT / "docs" / "a.md"\nB = "src/p/templates/b.html"\n')
    for path in ("docs/a.md", "src/p/templates/b.html"):
        assert paths.scenario_choice([path], tmp_path) == (
            "all",
            f"the container tests load {path}",
        )
    gone = ["docs/c.md", "src/p/templates/c.html"]
    assert paths.scenario_choice(gone, tmp_path)[0] == "two"


def test_a_new_scenario_helper_joins_by_being_used(tmp_path):
    """Imports in functions, scripts read by name and what those import are
    followed; a conftest's path lists are not, unless it loads by path. A
    file that cannot be parsed or placed leaves the set unknown."""
    write_long_step(tmp_path)
    folder = tmp_path / "tests" / "stewardship"
    (folder / "__init__.py").write_text("")
    (folder / "other.py").write_text("")
    (folder / "deep.py").write_text("")
    (folder / "probe.py").write_text("from .deep import x\n")
    (folder / "helper.py").write_text('P = HERE.with_name("probe.py")\n')
    (tmp_path / paths.SCENARIO_TEST).write_text(
        "def test_x():\n    from .helper import P\n"
    )
    conftest = tmp_path / "tests" / "conftest.py"
    conftest.write_text('LISTED = "tests/stewardship/other.py"\n')
    expected = {"tests/conftest.py", str(paths.SCENARIO_TEST)} | {
        f"tests/stewardship/{name}.py"
        for name in ("__init__", "deep", "helper", "probe")
    }
    assert paths.scenario_files(tmp_path) == expected
    page = "tests/stewardship/other.py"
    assert paths.scenario_choice([page], tmp_path)[0] == "two"
    conftest.write_text(conftest.read_text() + "spec_from_file_location(LISTED)\n")
    assert paths.scenario_choice([page], tmp_path)[0] == "all"
    for broken in ("import test_gone\n", "def (\n"):
        (folder / "deep.py").write_text(broken)
        assert paths.scenario_files(tmp_path) is None


def test_main_writes_step_outputs(tmp_path, monkeypatch, capsys):
    """Every group is written as a lowercase boolean output line."""
    output = tmp_path / "github-output"
    output.write_text("existing=1\n")
    monkeypatch.chdir(tmp_path)
    assert paths.main(["--event", "workflow_dispatch", "--output", str(output)]) == 0
    expected = [f"{group}=true" for group in paths.GROUPS]
    assert output.read_text().splitlines() == ["existing=1", *expected]
    assert capsys.readouterr().out.splitlines() == expected
    assert paths.main(["--event", "push"]) == 0
    assert paths.main(["--event", "pull_request", "--jobs", ""]) == 0
    with pytest.raises(SystemExit):
        paths.main(["--event", "workflow_dispatch", "--jobs", "some"])


# A small workflow shaped like ci.yml (#2975): validate, two Sync jobs and
# the Sync aggregate, and a database shard job that shares an anchored step
# with a Sync job.
WORKFLOW_BASE = """\
name: CI
on:
  pull_request:
env:
  PYTHON: "3.12"
permissions:
  contents: read
concurrency:
  group: ci-${{ github.ref }}
jobs:
  validate:
    runs-on: ubuntu-latest
    steps:
      - run: python tools/ci/affected.py
  sync-tests:
    needs: validate
    steps:
      - &install
        run: pip install -r requirements.txt
      - run: pytest tests/sync
  sync-image:
    needs: validate
    steps:
      - run: docker build deploy/sync
  sync:
    needs: [validate, sync-tests, sync-image]
    steps:
      - run: echo gate
  stewardship-postgresql-shard:
    needs: validate
    timeout-minutes: 40
    strategy:
      fail-fast: false
      matrix:
        job: [1, 2]
    env:
      KEEP: yes
    steps:
      - *install
      - run: pytest tests/stewardship/database
"""


def edited(old, new):
    """WORKFLOW_BASE with one unique piece of text replaced."""
    assert WORKFLOW_BASE.count(old) == 1, old
    return WORKFLOW_BASE.replace(old, new)


@pytest.mark.parametrize(
    "new,sync_only",
    [
        # Nothing parsed changed (a comment): nothing a shard runs changed.
        (WORKFLOW_BASE + "# a comment\n", True),
        # Sync's jobs and its aggregate, edited, added or removed.
        (edited("pytest tests/sync", "pytest -x tests/sync"), True),
        (edited("docker build deploy/sync", "docker build --pull deploy/sync"), True),
        (edited("echo gate", "echo all sync jobs passed"), True),
        (
            WORKFLOW_BASE.replace(
                "  sync:\n", "  sync-podman:\n    needs: validate\n  sync:\n"
            ),
            True,
        ),
        (
            edited(
                "  sync-image:\n    needs: validate\n    steps:\n"
                "      - run: docker build deploy/sync\n",
                "",
            ).replace("sync-tests, sync-image]", "sync-tests]"),
            True,
        ),
        # Anything else: a shared step, the top level or another job.
        (
            edited("python tools/ci/affected.py", "python tools/ci/affected.py -v"),
            False,
        ),
        (edited("pytest tests/stewardship/database", "pytest -x tests/x"), False),
        (edited('PYTHON: "3.12"', 'PYTHON: "3.13"'), False),
        # Text PyYAML's YAML 1.1 types would make equal in Python, and a
        # quoting change that keeps the text but changes the type.
        (edited("job: [1, 2]", "job: [true, 2]"), False),
        (edited("job: [1, 2]", "job: [1.0, 2]"), False),
        (edited("KEEP: yes", "KEEP: on"), False),
        (edited("fail-fast: false", "fail-fast: 0"), False),
        (edited("timeout-minutes: 40", "timeout-minutes: 40.0"), False),
        (edited('PYTHON: "3.12"', "PYTHON: 3.12"), False),
        (edited("  pull_request:\n", "  pull_request:\n  push:\n"), False),
        (edited("contents: read", "contents: write"), False),
        (edited("group: ci-", "group: other-"), False),
        (edited("name: CI\n", "name: CI\nrun-name: x\n"), False),
        # The anchored step a Sync job defines also feeds the shard job.
        (edited("run: pip install -r", "run: pip install -U -r"), False),
        # A new job outside Sync's names, even one that starts with "sync".
        (WORKFLOW_BASE + "  syncer:\n    needs: validate\n", False),
        (WORKFLOW_BASE + "  stewardship-new:\n    needs: validate\n", False),
        # A Sync job renamed out of Sync's names.
        (edited("  sync-image:\n", "  image:\n"), False),
        # Unparsable, or not a workflow.
        ("jobs: [unclosed\n", False),
        ("- a list\n", False),
        ("name: CI\n", False),
        ("jobs: [a, b]\n", False),
        (
            WORKFLOW_BASE.split("  stewardship-postgresql-shard:\n")[0]
            + "  stewardship-postgresql-shard: not a job\n",
            False,
        ),
    ],
)
def test_sync_only_workflow_changes_are_exact(new, sync_only):
    """Only a change confined to Sync's jobs counts as Sync-only (#2975)."""
    assert paths.sync_only_workflow(WORKFLOW_BASE, new) is sync_only
    # The comparison is symmetric: undoing the change is judged the same.
    assert paths.sync_only_workflow(new, WORKFLOW_BASE) is sync_only


def test_a_job_that_needs_a_sync_job_keeps_every_group():
    """A non-Sync job that needs a Sync job could read its outputs, so no
    Sync job change counts as Sync-only while one does."""
    needing = edited(
        "  stewardship-postgresql-shard:\n    needs: validate\n",
        "  stewardship-postgresql-shard:\n    needs: [validate, sync-tests]\n",
    )
    changed = needing.replace("pytest tests/sync", "pytest -x tests/sync")
    assert paths.sync_only_workflow(needing, needing) is False
    assert paths.sync_only_workflow(needing, changed) is False
    single = needing.replace("needs: [validate, sync-tests]", "needs: sync-tests")
    assert paths.sync_only_workflow(single, single) is False


def test_both_sides_unparsable_is_never_sync_only():
    """Two unreadable documents are not "equal apart from Sync"."""
    assert paths.sync_only_workflow("- a\n", "- a\n") is False
    assert paths.sync_only_workflow("jobs: [x\n", "jobs: [x\n") is False


def test_the_real_workflow_separates_syncs_jobs():
    """ci.yml's own shape passes the checks: no other job needs a Sync job,
    and renaming one Sync job is a Sync-only change. A failure here means a
    Sync-only ci.yml change runs the shards again; decide whether that is
    intended (#2975)."""
    current = (ROOT / paths.WORKFLOW).read_text()
    jobs = yaml.safe_load(current)["jobs"]
    assert {"sync", "sync-tests", "stewardship-postgresql-shard"} <= set(jobs)
    assert paths.sync_only_workflow(current, current) is True
    renamed = current.replace("\n  sync-podman:\n", "\n  sync-podman-old:\n")
    assert renamed != current
    assert paths.sync_only_workflow(renamed, current) is True


def real_workflow(old, new):
    """ci.yml's text with one unique piece of text replaced (a fake base)."""
    current = (ROOT / paths.WORKFLOW).read_text()
    assert current.count(old) == 1, old
    return current.replace(old, new)


def test_a_pull_requests_sync_only_ci_yml_change_skips_the_shards():
    """The base is the test merge commit's first parent, as for the diff,
    so only the pull request's own ci.yml edit is compared (#2975)."""
    workflow = paths.WORKFLOW.as_posix()
    base = real_workflow("\n  sync-podman:\n", "\n  sync-podman-old:\n")
    git = fake_git(["merge parent head"], [workflow], show=base)
    assert paths.decide("pull_request", ROOT, git=git) == {**ALL, "postgresql": False}
    assert git.calls[-1] == ("show", f"parent:{workflow}")
    # The same with documentation beside it; anything else still adds its own.
    git = fake_git(["m parent h"], [workflow, "docs/a.md"], show=base)
    assert paths.decide("pull_request", ROOT, git=git) == {**ALL, "postgresql": False}
    git = fake_git(
        ["m parent h"], [workflow, "tests/stewardship/database/a.py"], show=base
    )
    assert paths.decide("pull_request", ROOT, git=git) == ALL


@pytest.mark.parametrize(
    "show",
    [
        # validate is not Sync's: every group.
        real_workflow("\n  validate:\n", "\n  validate-old:\n"),
        # The file is new (git show fails), or its base is not a workflow.
        None,
        "- not\n- a workflow\n",
    ],
)
def test_any_other_ci_yml_change_runs_every_group(show):
    """Only a parsed, Sync-only difference may skip the shards."""
    git = fake_git(["m parent h"], [paths.WORKFLOW.as_posix()], show=show)
    assert paths.decide("pull_request", ROOT, git=git) == ALL


def test_base_workflow_reads_the_diffs_base():
    """A dispatch reads its main merge base; git is asked only for ci.yml."""
    workflow = paths.WORKFLOW.as_posix()
    git = fake_git(None, None, ["abc123"], "name: CI\n")
    assert paths.base_workflow(
        "workflow_dispatch", ROOT, "affected", [workflow], git
    ) == ("name: CI\n")
    assert git.calls == [
        ("merge-base", "origin/main", "HEAD"),
        ("show", f"abc123:{workflow}"),
    ]
    git = fake_git(["m b h"], None, ["abc123"], "name: CI\n")
    assert paths.base_workflow("pull_request", ROOT, "", ["docs/a.md"], git) is None
    assert paths.base_workflow("push", ROOT, "", [workflow], git) is None
    assert (
        paths.base_workflow("workflow_dispatch", ROOT, "all", [workflow], git) is None
    )
    assert git.calls == []
    for base in (None, [], ["a", "b"]):
        git = fake_git(None, None, base, "name: CI\n")
        assert (
            paths.base_workflow("workflow_dispatch", ROOT, "affected", [workflow], git)
            is None
        )
    git = fake_git(["single"], None, None, "name: CI\n")
    assert paths.base_workflow("pull_request", ROOT, "", [workflow], git) is None


def test_classify_drops_only_the_shards_for_database_free_paths():
    """database_free removes the PostgreSQL group for its own paths only."""
    helper = "tests/shared_ui/toggletip.py"
    workflow = paths.WORKFLOW.as_posix()
    free = frozenset({helper, workflow})
    assert paths.classify([helper], None, None, spared=free) == {
        **ALL,
        "postgresql": False,
    }
    assert paths.classify([workflow], None, None, spared=free) == {
        **ALL,
        "postgresql": False,
    }
    assert (
        paths.classify([helper, "docs/a.md"], None, None, spared=free)["postgresql"]
        is False
    )
    assert paths.classify([helper, "src/x.sql"], None, None, spared=free) == ALL
    assert paths.classify([helper], None, None) == ALL


# A synthetic test tree: a database test, the conftests above it, a helper
# the database test imports, and a non-database test that imports the shared
# UI helpers (which must not count).
DATABASE_TREE = {
    "tests/conftest.py": "",
    "tests/stewardship/__init__.py": "",
    "tests/stewardship/conftest.py": "",
    "tests/stewardship/database/__init__.py": "",
    "tests/stewardship/database/test_a_postgresql.py": "from ..helper import thing\n",
    "tests/stewardship/helper.py": "import json\n",
    "tests/stewardship/test_page.py": "from shared_ui.toggletip import check\n",
    "tests/helpers.py": "",
    "tests/shared_ui/__init__.py": "",
    "tests/shared_ui/toggletip.py": "def check():\n    pass\n",
}


@pytest.mark.parametrize(
    "changes,reaches",
    [
        ({}, False),
        # The helper the database test imports reaches shared_ui, by a bare
        # name pytest resolves from tests/, by tests.…, or by a path string.
        ({"tests/stewardship/helper.py": "from shared_ui import toggletip\n"}, True),
        ({"tests/stewardship/helper.py": "import tests.shared_ui.toggletip\n"}, True),
        ({"tests/stewardship/helper.py": "PAGE = 'tests/shared_ui/x.html'\n"}, True),
        # Through a chain: a bare top-level helper, a tests.… module.
        (
            {
                "tests/stewardship/helper.py": "import helpers\n",
                "tests/helpers.py": "from shared_ui.toggletip import check\n",
            },
            True,
        ),
        (
            {
                "tests/stewardship/helper.py": "from tests.stewardship import more\n",
                "tests/stewardship/more.py": "import shared_ui\n",
            },
            True,
        ),
        (
            {
                "tests/stewardship/helper.py": "from stewardship import more\n",
                "tests/stewardship/more.py": "import shared_ui\n",
            },
            True,
        ),
        # A conftest pytest loads for the database tests.
        ({"tests/stewardship/conftest.py": "import shared_ui\n"}, True),
        ({"tests/stewardship/database/conftest.py": "import shared_ui\n"}, True),
        # A module in a package nested under the database tree.
        (
            {
                "tests/stewardship/database/sub/__init__.py": "",
                "tests/stewardship/database/sub/x.py": "import shared_ui\n",
            },
            True,
        ),
        # A database test that cannot be parsed is a doubt.
        ({"tests/stewardship/database/test_b_postgresql.py": "def broken(:\n"}, True),
        # A module outside the closure may import shared_ui freely.
        ({"tests/stewardship/unused.py": "import shared_ui\n"}, False),
    ],
)
def test_database_reach_of_shared_ui(tmp_path, changes, reaches):
    """The database tests' closure decides whether shared_ui runs the shards."""
    write_tree(tmp_path, {**DATABASE_TREE, **changes})
    assert paths.database_reaches_shared_ui(tmp_path) is reaches
    helper = "tests/shared_ui/toggletip.py"
    assert (helper in paths.database_free([helper], tmp_path)) is not reaches


def test_no_database_tests_count_as_reaching_shared_ui(tmp_path):
    """A tree with no database test roots cannot prove anything."""
    assert paths.database_reaches_shared_ui(tmp_path) is True


def test_shared_ui_reach_uses_the_callers_closure(tmp_path):
    """A caller's cached closure is read, not recomputed, and an unknown
    closure or an unreadable file in it counts as reaching (#2975)."""
    write_tree(tmp_path, {**DATABASE_TREE, "tests/named.py": "import shared_ui\n"})
    reach = paths.database_reaches_shared_ui
    assert reach(tmp_path) is False
    assert reach(tmp_path, lambda: frozenset({"tests/named.py"})) is True
    assert reach(tmp_path, lambda: frozenset({"tests/helpers.py"})) is False
    assert reach(tmp_path, lambda: None) is True
    assert reach(tmp_path, lambda: frozenset({"tests/missing.py"})) is True


def test_shared_ui_changes_skip_the_shards_in_this_checkout():
    """No database test reaches tests/shared_ui today, so its helpers and
    pages skip only the PostgreSQL group. A failure here means a database
    test now imports or names shared_ui, which correctly runs the shards
    again for every shared_ui change; update this pin if that is intended
    (#2975)."""
    helper = "tests/shared_ui/toggletip.py"
    page = "tests/shared_ui/toggletip.html"
    assert paths.database_free([helper, page, "docs/a.md"], ROOT) == {helper, page}
