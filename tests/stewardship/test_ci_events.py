"""What ci.yml runs, and what its gates say, for each kind of event (#3334).

The other CI tests pin ci.yml's parts. These follow a whole run: they judge
every job's real ``if`` from its needs' results, as GitHub does, and run each
gate's real script on what came of them. Only GitHub itself can prove that a
cancel stops a run's jobs and lets its gates finish.
"""

import functools
import json
import os
import re
import subprocess
from pathlib import Path

import pytest
import yaml

from parishkit.stewardship import quality_ci, quality_paths
from parishkit.stewardship.quality_sharding import carriers

ROOT = Path(__file__).resolve().parents[2]
STEWARDSHIP_GATES = {
    "stewardship-compose",
    "stewardship-browser",
    "stewardship-postgresql",
}
GATES = STEWARDSHIP_GATES | {"sync-browser", "sync"}
# The jobs that take runners for long, and the output each one follows.
HEAVY = {
    "stewardship-compose-core": "compose",
    "stewardship-operational": "operational",
    "stewardship-browser-engine": "browser",
    "stewardship-postgresql-shard": "postgresql",
    "sync-tests": "sync",
    "sync-process": "sync",
    "sync-podman": "sync",
    "sync-browser-engine": "sync_browser",
    "sync-image": "sync_image",
}
STEWARDSHIP_OUTPUTS = (*quality_paths.GROUPS, "stewardship")
SYNC_OUTPUTS = ("sync", "sync_browser", "sync_image")
# Statements' one output, which runs a validate step (#3413).
STATEMENTS_OUTPUTS = ("statements",)
EVERY = {*STEWARDSHIP_OUTPUTS, *SYNC_OUTPUTS, *STATEMENTS_OUTPUTS}
ENGINES = "chromium firefox webkit"
MAIN = "refs/heads/main"
# A reference to a context, such as needs.sync-tests.result.
REFERENCE = re.compile(r"\b(?:github|inputs|needs)\.[\w.-]+")


@functools.cache
def jobs():
    """ci.yml's jobs."""
    text = (ROOT / ".github/workflows/ci.yml").read_text()
    return yaml.safe_load(text)["jobs"]


def needs_of(name):
    """The jobs a job needs, as a list."""
    needs = jobs()[name].get("needs", [])
    return [needs] if isinstance(needs, str) else needs


def ancestors(name):
    """Every job a job needs, directly or not."""
    return {a for need in needs_of(name) for a in (need, *ancestors(need))}


class Run:
    """One run of ci.yml: an event, decide's outputs and forced results.

    ``on`` names the outputs that are true. ``forced`` maps a job to the
    result it has if it runs at all. ``stopped`` says the run was cancelled
    once validate had ended: the jobs that then still ran are cancelled, and
    only always() jobs go on.
    """

    def __init__(self, event, on=EVERY, stopped=False, forced=None, **context):
        self.context = {
            "github.event_name": event,
            "github.ref": context.get("ref", "refs/pull/1/merge"),
            "github.event.pull_request.draft": context.get("draft"),
            "inputs.jobs": context.get("jobs"),
            "inputs.product": context.get("product"),
        }
        self.outputs = {name: str(name in on).lower() for name in EVERY}
        planned = "chromium" if event == "pull_request" else ENGINES
        self.outputs |= {"browser_engines": planned, "sync_browser_engines": planned}
        self.outputs |= context.get("outputs", {})
        self.forced = forced or {}
        self.stopped = stopped
        self.results = {}
        self.said = {}
        for name in jobs():
            self.finish(name)

    def finish(self, name):
        """Settle one job's result, its needs' first."""
        if name in self.results:
            return
        for need in needs_of(name):
            self.finish(need)
        if not self.starts(name):
            self.results[name] = "skipped"
        elif self.stopped and name in HEAVY:
            self.results[name] = "cancelled"
        elif name in GATES:
            self.results[name] = self.judge(name)
        else:
            self.results[name] = self.forced.get(name, "success")

    def starts(self, name):
        """Whether the job's ``if`` holds. Without a status function GitHub
        also wants every ancestor to have succeeded."""
        condition = jobs()[name]["if"]
        whatever = re.search(r"\b(?:always|cancelled|failure|success)\(\)", condition)
        passed = all(self.results[need] == "success" for need in ancestors(name))
        return bool((whatever or passed) and self.value(condition))

    def value(self, expression):
        """The value of a ``${{ }}`` expression of the kinds jobs use."""
        code = expression.removeprefix("${{").removesuffix("}}").strip()
        code = REFERENCE.sub(lambda match: f"look({match[0]!r})", code)
        code = code.replace("&&", " and ").replace("||", " or ")
        code = re.sub(r"!(?!=)", " not ", code)
        code = re.sub(r"\bfalse\b(?!')", "False", code)
        names = {
            "look": self.look,
            "always": lambda: True,
            "cancelled": lambda: False,
        }
        return eval(code, {"__builtins__": {}}, names)

    def look(self, reference):
        """A context reference's value, empty when GitHub has none."""
        if match := re.fullmatch(r"needs\.([\w-]+)\.(\w+)(?:\.(\w+))?", reference):
            job, kind, output = match.groups()
            if kind == "result":
                return self.results[job]
            assert job == "decide", f"{reference}: only decide has outputs"
            return self.outputs.get(output, "") if self.results[job] else ""
        return self.context[reference]

    def judge(self, name):
        """Run a gate's scripts, up to its first step that is no judgement."""
        for step in jobs()[name]["steps"]:
            if "run" not in step or "if" in step:
                break
            env = {key: self.value(text) for key, text in step["env"].items()}
            done = subprocess.run(
                ["bash", "-e", "-c", step["run"]],
                env={
                    "PATH": os.environ["PATH"],
                    **{key: self.text(value) for key, value in env.items()},
                },
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.said[name] = self.said.get(name, "") + done.stdout
            if done.returncode:
                return "failure"
        return "success"

    @staticmethod
    def text(value):
        """A value as GitHub writes it into a step's environment."""
        if value is None:
            return ""
        return str(value).lower() if isinstance(value, bool) else value

    def ran(self):
        """The heavy jobs that started."""
        return {name for name in HEAVY if self.results[name] != "skipped"}

    def red(self):
        """The gates that did not pass."""
        return {name for name in GATES if self.results[name] == "failure"}


READY = {"event": "pull_request", "draft": False}
DRAFT = {"event": "pull_request", "draft": True}


def dispatch(jobs="all", product="all", ref=MAIN, **more):
    """A dispatched run's event and inputs."""
    return {
        "event": "workflow_dispatch",
        "jobs": jobs,
        "product": product,
        "ref": ref,
        **more,
    }


def following(outputs):
    """The heavy jobs that follow one of these outputs."""
    return {name for name, output in HEAVY.items() if output in outputs}


SYNC_HEAVY = following(SYNC_OUTPUTS)


@pytest.mark.parametrize(
    ("event", "on", "ran", "red"),
    [
        (READY, EVERY, set(HEAVY), set()),
        # Documentation: no heavy job, and every gate passes.
        (READY, {"stewardship"}, set(), set()),
        # One product's change runs its own jobs alone.
        (READY, set(SYNC_OUTPUTS), SYNC_HEAVY, set()),
        (READY, {"postgresql"}, {"stewardship-postgresql-shard"}, set()),
        # A draft runs only Sync's jobs, and is no evidence for Stewardship.
        (DRAFT, EVERY, SYNC_HEAVY, STEWARDSHIP_GATES),
        (DRAFT, set(), set(), {*STEWARDSHIP_GATES, "sync"}),
        # Dispatches: everything, or what the branch can affect.
        (dispatch(), EVERY, set(HEAVY), set()),
        (dispatch(), {"stewardship"}, set(), {*STEWARDSHIP_GATES, "sync"}),
        (dispatch("affected", ref="refs/heads/x"), {"stewardship"}, set(), set()),
        # One product's, on main: the other's gates pass, as no evidence.
        (dispatch(product="sync"), set(SYNC_OUTPUTS), SYNC_HEAVY, set()),
        (
            dispatch(product="stewardship"),
            set(STEWARDSHIP_OUTPUTS),
            set(HEAVY) - SYNC_HEAVY,
            set(),
        ),
        # Elsewhere it fails the gate of the product it left out.
        (
            dispatch(product="stewardship", ref="refs/heads/x"),
            set(STEWARDSHIP_OUTPUTS),
            set(HEAVY) - SYNC_HEAVY,
            {"sync"},
        ),
    ],
)
def test_each_event_runs_what_decide_says(event, on, ran, red):
    """The heavy jobs follow decide, and the gates accept only the skips
    each event may make on purpose."""
    run = Run(**event, on=on)
    assert run.results["decide"] == run.results["validate"] == "success"
    assert run.ran() == ran
    assert run.red() == red, run.said
    assert run.results["stop-heavy-jobs"] == "skipped"
    pull_request = event["event"] == "pull_request"
    assert run.results["commits"] == ("success" if pull_request else "skipped")
    assert run.results["main-tree-evidence"] == "skipped"


def test_a_push_runs_only_the_evidence_check():
    """A push to main decides, validates and tests nothing."""
    run = Run("push", ref=MAIN)
    started = {name for name, result in run.results.items() if result != "skipped"}
    assert started == {"main-tree-evidence"}


@pytest.mark.parametrize("result", ["failure", "cancelled"])
@pytest.mark.parametrize("stopped", [False, True])
@pytest.mark.parametrize("event", [READY, DRAFT, dispatch()])
def test_a_failed_validate_fails_every_gate(event, stopped, result):
    """The heavy jobs started beside validate; whether they passed or were
    stopped, every gate fails and names validate. Only a pull request's run
    is stopped."""
    run = Run(**event, stopped=stopped, forced={"validate": result})
    assert run.ran() >= SYNC_HEAVY
    assert run.red() == GATES
    for gate in GATES:
        assert f"validate: {result}" in run.said[gate], gate
    stops = run.results["stop-heavy-jobs"] != "skipped"
    assert stops is (event["event"] == "pull_request")


@pytest.mark.parametrize("result", ["failure", "cancelled"])
@pytest.mark.parametrize("event", [READY, DRAFT, dispatch("affected")])
def test_a_failed_decide_starts_nothing_and_fails_every_gate(event, result):
    """No heavy job starts without a decision, and the outputs it may have
    written before it failed pass nothing. validate starts, to fail in its
    first step rather than be skipped."""
    for outputs in ({}, dict.fromkeys(EVERY, "")):
        # validate's result is its first step's, which another test runs.
        forced = {"decide": result, "validate": "failure"}
        run = Run(**event, on=set(), outputs=outputs, forced=forced)
        assert run.ran() == set()
        assert run.results["validate"] == "failure"
        # Skipped, as today, when decide did say there is nothing to browse.
        expected = GATES if outputs else GATES - {"sync-browser"}
        assert run.red() == expected
        assert run.results["stop-heavy-jobs"] == "skipped"


def test_an_empty_decision_passes_no_gate():
    """A decide that passed but wrote nothing runs everything, and still no
    gate takes that for a decision."""
    blank = dict.fromkeys((*EVERY, "browser_engines", "sync_browser_engines"), "")
    for event in (READY, dispatch(), dispatch("affected")):
        run = Run(**event, outputs=blank)
        assert run.ran() == set(HEAVY)
        assert run.red() == GATES


def test_one_failed_heavy_job_fails_its_gate_alone():
    """Each heavy job's failure reaches its gate, and no other product's."""
    for name in HEAVY:
        run = Run(**READY, forced={name: "failure"})
        own = {
            "stewardship-compose-core": {"stewardship-compose"},
            "stewardship-operational": {"stewardship-compose"},
            "stewardship-browser-engine": {"stewardship-browser"},
            "stewardship-postgresql-shard": {"stewardship-postgresql"},
            "sync-browser-engine": {"sync-browser", "sync"},
            "sync-podman": set(),
        }.get(name, {"sync"})
        assert run.red() == own, name


def named_steps(job):
    """A job's named steps."""
    return {step["name"]: step for step in jobs()[job]["steps"] if "name" in step}


SPLIT = {
    "tree": "t",
    "parts": 2,
    "universe": {"count": 3, "sha256": "u"},
    "split": [{"files": ["tests/test_a.py"]}, {"files": ["tests/test_b.py"]}],
}
SAME = json.dumps(SPLIT)
SWAPPED = json.dumps({**SPLIT, "split": SPLIT["split"][::-1]})
GREW = json.dumps({**SPLIT, "universe": {"count": 4, "sha256": "v"}})


@pytest.mark.parametrize(
    ("first", "second", "third", "says"),
    [
        (SAME, SAME, SAME, None),
        (SAME, SWAPPED, SAME, "jobs 1 and 2 split the non-database tests differently"),
        (SAME, GREW, SAME, "jobs 1 and 2 split the non-database tests differently"),
        (SAME, SAME, SWAPPED, "validate and the shard jobs split the non-database"),
        (SAME, SAME, GREW, "validate and the shard jobs split the non-database"),
        (None, SAME, SAME, "job 1's split of the non-database tests is missing"),
        (SAME, None, SAME, "job 2's split of the non-database tests is missing"),
        (SAME, SAME, None, "::validate's split of the non-database tests is missing"),
        (None, None, None, "job 1's split of the non-database tests is missing"),
        ("", "", "", "job 1's split of the non-database tests is missing or unreadab"),
        (SAME, SAME[:-9], SAME, "job 2's split of the non-database tests is missing"),
        (SAME, SAME, SAME[:-9], "::validate's split of the non-database tests is mis"),
    ],
)
def test_the_database_gate_requires_one_baseline_split(
    tmp_path, first, second, third, says
):
    """Each carrier splits the baseline itself (#3334): two splits that differ
    could leave a test file in no part, so a missing, unreadable or different
    one fails the gate, which says which and what to do. validate's, which the
    coverage step reads, is held to the same (#3367)."""
    for job, text in ((1, first), (2, second), ("validate", third)):
        if text is not None:
            directory = f"baseline-splits/stewardship-baseline-split-{job}"
            path = tmp_path / directory / quality_ci.BASELINE_SPLIT
            path.parent.mkdir(parents=True)
            path.write_text(text)
    done = subprocess.run(
        [
            "bash",
            "-e",
            "-c",
            named_steps("stewardship-postgresql")["Require one baseline split"]["run"],
        ],
        env={"PATH": os.environ["PATH"], "RUNNER_TEMP": str(tmp_path)},
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert done.returncode == (1 if says else 0), done.stdout + done.stderr
    assert (says or "one split of the non-database tests") in done.stdout
    assert ("Re-run all jobs" in done.stdout) == bool(says)
    if SWAPPED in (second, third):
        assert "tests/test_a.py" in done.stdout


def test_every_carrier_keeps_its_split_for_the_gate():
    """Each carrier job, whatever the partition count, uploads the split its
    parts ran from; the gate fetches and compares them right after its first
    step, in every run whose shards ran, and no failure there is forgiven."""
    keep = named_steps("stewardship-postgresql-shard")[
        "Retain this carrier's baseline split"
    ]
    assert keep["if"] == "${{ matrix.job <= 2 }}"
    for count in range(3, 30):
        assert carriers(count) == 2
        assert [quality_ci.job_partitions(job, count) for job in (1, 2)] == [[1], [2]]
    assert keep["with"] == {
        "name": "stewardship-baseline-split-${{ matrix.job }}",
        "path": "${{ runner.temp }}/stewardship-partitions/"
        f"partition-${{{{ matrix.job }}}}/{quality_ci.BASELINE_SPLIT}",
        "if-no-files-found": "error",
        # A carrier that "Re-run failed jobs" runs again replaces its own.
        "overwrite": True,
        "retention-days": 7,
    }
    _, fetch, compare = jobs()["stewardship-postgresql"]["steps"][:3]
    assert fetch["with"] == {
        "pattern": "stewardship-baseline-split-*",
        "path": "${{ runner.temp }}/baseline-splits",
    }
    assert compare["name"] == "Require one baseline split"
    for step in (fetch, compare):
        assert step["if"] == "${{ steps.gate.outputs.intentional != 'true' }}"
    for step in (keep, fetch, compare):
        assert "continue-on-error" not in step


def test_the_coverage_gate_checks_the_parts_against_validates_split():
    """combine does not collect the baseline after the last shard (#3334):
    it reads the split of validate, which is no carrier and has passed
    before the gate's first step. validate keeps it whenever the shards may
    run and the step that writes it ran (not on a release pull request's
    change alone, baseline), and the gate fetches it beside the
    carriers'."""
    validate = named_steps("validate")
    keep = validate["Retain this job's baseline split"]
    assert keep["if"] == (
        "${{ needs.decide.outputs.postgresql != 'false' && "
        "needs.decide.outputs.stewardship != 'false' && "
        "needs.decide.outputs.baseline != 'false' }}"
    )
    # The step that writes the split runs whenever this one does.
    fast = "Fast contracts beside the non-database suite or its split"
    assert validate[fast]["if"] == (
        "${{ needs.decide.outputs.stewardship != 'false' && "
        "needs.decide.outputs.baseline != 'false' }}"
    )
    assert "continue-on-error" not in keep
    path = "${{ runner.temp }}/baseline-split.json"
    assert keep["with"] == {
        "name": "stewardship-baseline-split-validate",
        "path": path,
        "if-no-files-found": "error",
        "overwrite": True,
        "retention-days": 7,
    }
    made = validate[fast]["run"]
    assert 'quality_ci baseline-split --output "$RUNNER_TEMP/baseline-split.json"' in (
        made
    )
    names = list(validate)
    assert names.index(fast) < names.index("Retain this job's baseline split")
    gate = named_steps("stewardship-postgresql")
    assert "validate" in jobs()["stewardship-postgresql"]["needs"]
    assert (
        '--baseline-split "$RUNNER_TEMP/baseline-splits/'
        'stewardship-baseline-split-validate/baseline-split.json" '
    ) in gate["Scoped line and branch coverage"]["run"]


FAST = "Fast contracts beside the non-database suite or its split"
RETAIN = "Retain this job's baseline split"
DRIFT = "Migration drift"


@pytest.mark.parametrize(
    ("on", "baseline", "ran"),
    [
        # A release pull request's change alone (baseline false, #3334):
        # the tests that read its files, never the complete non-database
        # suite, which would pass and so undo the saving unseen.
        ({"stewardship"}, "false", {"Tests that read the release files", DRIFT}),
        # Any other change without the database group: the contracts and
        # the complete non-database suite beside them.
        ({"stewardship"}, "true", {FAST, DRIFT}),
        # With it: the contracts and the split, which validate keeps.
        ({"stewardship", "postgresql"}, "true", {FAST, RETAIN, DRIFT}),
        # A Sync-only change: none of Stewardship's.
        (set(SYNC_OUTPUTS), "false", set()),
        # A Statements-only change, its release pull request's too: only the
        # shared tests that read its files.
        (
            set(STATEMENTS_OUTPUTS),
            "false",
            {"Shared tests that read Statements' files"},
        ),
        # Beside a Stewardship change, the suite runs those tests.
        ({"stewardship", "statements"}, "true", {FAST, DRIFT}),
        # Statements' release beside another product's: the release files'
        # tests, test_release_please.py among them.
        (
            {"stewardship", "statements"},
            "false",
            {"Tests that read the release files", DRIFT},
        ),
    ],
)
def test_validate_starts_the_non_database_suite_only_off_a_release(on, baseline, ran):
    """validate's conditional steps follow decide's ``baseline`` (#3334): a
    release pull request, whose change alone sets ``baseline`` false, starts
    neither the fast contracts nor the suite beside them."""
    run = Run(**READY, on=on, outputs={"baseline": baseline})
    steps = named_steps("validate")
    gated = {name for name, step in steps.items() if "if" in step}
    assert {name for name in gated if run.value(steps[name]["if"])} == ran


def test_every_reference_names_something_that_exists():
    """GitHub reads a wrong reference as empty, without an error. So every
    ``needs.X`` in a job names one of its own needs, every output one that X
    declares, and every ``steps.Z`` the id of an earlier step of the job (any
    step, for the job's outputs)."""
    read = 0
    for name, job in jobs().items():
        ids = set()
        pieces = []
        for step in job["steps"]:
            pieces.append((step, set(ids)))
            ids |= {step["id"]} if "id" in step else set()
        rest = {key: value for key, value in job.items() if key != "steps"}
        for piece, known in [*pieces, (rest, ids)]:
            text = json.dumps(piece)
            for need, rest_of in re.findall(r"\bneeds\.([\w-]+)\.([\w.-]+)", text):
                assert need in needs_of(name), (name, need)
                kind, _, output = rest_of.partition(".")
                assert kind in ("result", "outputs"), (name, rest_of)
                declared = jobs()[need].get("outputs", {})
                assert kind == "result" or output in declared, (name, need, output)
                read += 1
            for step in re.findall(r"\bsteps\.([\w-]+)\.(?:outputs|outcome)", text):
                assert step in known, (name, step)
                read += 1
    assert read > 100


def test_validate_lints_the_documentation():
    """Nothing else in a pull request's run does."""
    lint = named_steps("validate")["Markdown lint"]["run"]
    assert lint.startswith("python -m pymarkdown --config .pymarkdown.json scan ")
