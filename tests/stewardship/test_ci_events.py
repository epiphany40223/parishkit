"""What ci.yml runs, and what its gates say, for each kind of event (#3334).

The other CI tests pin ci.yml's parts. These follow a whole run: they judge
every job's real ``if`` from its needs' results, as GitHub does, and run each
gate's real script on what came of them. Only GitHub itself can prove that a
cancel stops a run's jobs and lets its gates finish.
"""

import functools
import itertools
import json
import os
import re
import shlex
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

from parishkit.stewardship import quality_ci, quality_paths, quality_select
from parishkit.stewardship.quality_pytest import baseline_receipt
from parishkit.stewardship.quality_sharding import (
    BASELINE_CARRIERS,
    DATABASE_PARTITIONS,
    baseline_partition,
    carriers,
    database_plan,
    node_summary,
)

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
# The first carrier's half of the non-database suite, where no shard runs it
# and validate runs the other (#3573).
HALF = "stewardship-baseline"
STEWARDSHIP_OUTPUTS = (*quality_paths.GROUPS, "stewardship", "baseline")
SYNC_OUTPUTS = ("sync", "sync_browser", "sync_image")
# Statements' one output, which runs a validate step (#3413).
STATEMENTS_OUTPUTS = ("statements",)
EVERY = {*STEWARDSHIP_OUTPUTS, *SYNC_OUTPUTS, *STATEMENTS_OUTPUTS}
ENGINES = "chromium firefox webkit"
MAIN = "refs/heads/main"
# A reference to a context, such as needs.sync-tests.result.
REFERENCE = re.compile(r"\b(?:github|inputs|needs|steps)\.[\w.-]+")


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
            # Set only by a gate whose jobs were skipped on purpose.
            "steps.gate.outputs.intentional": None,
        }
        self.outputs = {name: str(name in on).lower() for name in EVERY}
        planned = "chromium" if event == "pull_request" else ENGINES
        self.outputs |= {"browser_engines": planned, "sync_browser_engines": planned}
        count, shards = database_plan(event)
        self.outputs["database_partitions"] = str(count)
        self.outputs["database_jobs"] = json.dumps(shards)
        self.outputs |= context.get("outputs", {})
        # What stewardship-operational says it ran (#4127).
        self.scenarios = context.get("scenarios", "all")
        # How compose-core says its two long steps ended (#4271).
        self.long_steps = context.get("long_steps", "success success")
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
        elif self.stopped and name in {*HEAVY, HALF}:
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
            if (job, output) == ("stewardship-operational", "scenarios"):
                return self.scenarios if self.results[job] == "success" else ""
            if (job, output) == ("stewardship-compose-core", "long_steps"):
                return self.long_steps if self.results[job] == "success" else ""
            assert job == "decide", f"{reference}: no such output is known here"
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
        (READY, {"stewardship", "baseline"}, set(), set()),
        # A release pull request's change alone.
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
    halved = on >= {"stewardship", "baseline"} and "postgresql" not in on
    assert run.results[HALF] == ("success" if halved else "skipped")
    assert run.ran() == ran
    assert run.red() == red, run.said
    assert run.results["stop-heavy-jobs"] == "skipped"
    pull_request = event["event"] == "pull_request"
    assert run.results["commits"] == ("success" if pull_request else "skipped")
    assert run.results["main-tree-evidence"] == "skipped"


@pytest.mark.parametrize(
    ("event", "red"),
    [
        (READY, set()),
        (dispatch(), {"stewardship-compose"}),
        (dispatch(product="stewardship"), {"stewardship-compose"}),
        (dispatch("affected", ref="refs/heads/x"), {"stewardship-compose"}),
    ],
)
def test_two_scenarios_pass_only_a_pull_requests_gate(event, red):
    """Every other run needs all eight operational scenarios (#4127)."""
    assert Run(**event, scenarios="two").red() == red
    assert Run(**event).red() == set()


@pytest.mark.parametrize(
    ("event", "red"),
    [
        (READY, set()),
        (dispatch(), {"stewardship-compose"}),
        (dispatch(product="stewardship"), {"stewardship-compose"}),
        (dispatch("affected", ref="refs/heads/x"), {"stewardship-compose"}),
    ],
)
def test_the_long_steps_may_be_missing_only_where_decide_said_two(event, red):
    """compose-core without them passes a ready pull request's gate, and
    that only with the decision (#4271)."""
    short = {"long_steps": "skipped skipped"}
    two = {"outputs": {"operational_scenarios": "two"}}
    assert Run(**event, **short, **two).red() == red
    for outputs in ({}, {"operational_scenarios": "all"}):
        assert Run(**event, **short, outputs=outputs).red() == {"stewardship-compose"}
    # The decision alone takes nothing from a run that had both.
    assert Run(**event, **two).red() == set()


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


@pytest.mark.parametrize("event", [READY, dispatch("affected", ref="refs/heads/x")])
def test_the_database_gate_needs_the_suites_other_half(event):
    """Where no shard runs the non-database suite, the half outside validate
    must pass (#3573): a failed or cancelled one fails the database gate
    alone, and a failed validate stops it like the heavy jobs."""
    on = {"stewardship", "baseline"}
    assert Run(**event, on=on).red() == set()
    for result in ("failure", "cancelled"):
        run = Run(**event, on=on, forced={HALF: result})
        assert run.results[HALF] == result
        assert run.red() == {"stewardship-postgresql"}
        assert f"ended '{result}'" in run.said["stewardship-postgresql"]
    # The model cancels it in a stopped run (Run.finish), so its result there
    # proves nothing; that GitHub cancels it too is the check after these.
    run = Run(**event, on=on, stopped=True, forced={"validate": "failure"})
    # Sync's browser gate is skipped: nothing of Sync's changed.
    assert run.red() == GATES - {"sync-browser"}
    # A cancel of the run reaches it: always() and !cancelled() survive one,
    # and its condition has no status function at all.
    assert "()" not in jobs()[HALF]["if"]


def named_steps(job):
    """A job's named steps."""
    return {step["name"]: step for step in jobs()[job]["steps"] if "name" in step}


def run_step(step, **env):
    """Run a step's script as GitHub does, with ``env``."""
    return subprocess.run(
        ["bash", "-e", "-c", step["run"]],
        env={"PATH": os.environ["PATH"], **env},
        capture_output=True,
        text=True,
        timeout=30,
    )


def test_the_database_gate_wants_the_other_half_exactly_when_validate_has_one(
    tmp_path,
):
    """The gate's step for the halves, for every result and decision
    (#3573): the other half passed where the suite runs without the shards,
    and was skipped everywhere else; a decision that is neither true nor
    false passes nothing. Only the first asks for the receipts."""
    step = named_steps("stewardship-postgresql")[
        "Require both halves of the non-database suite"
    ]
    assert step["id"] == "suite" and "if" not in step
    assert "continue-on-error" not in step
    assert step["env"] == {
        "HALF_RESULT": f"${{{{ needs.{HALF}.result }}}}",
        "SHARDS": "${{ needs.decide.outputs.postgresql }}",
        "STEWARDSHIP": "${{ needs.decide.outputs.stewardship }}",
        "BASELINE": "${{ needs.decide.outputs.baseline }}",
    }
    decided = ("true", "false", "")
    results = ("success", "failure", "cancelled", "skipped", "")
    output = tmp_path / "output"
    for values in itertools.product(results, decided, decided, decided):
        output.write_text("")
        done = run_step(
            step,
            GITHUB_OUTPUT=str(output),
            **dict(zip(step["env"], values, strict=True)),
        )
        result, *decision = values
        halved = decision == ["false", "true", "true"]
        passes = "" not in decision and result == ("success" if halved else "skipped")
        assert (done.returncode == 0) is passes, values
        assert output.read_text() == ("ran=true\n" if passes and halved else "")


SUITE = [f"tests/test_{n}.py::test_{n}[{case}]" for n in range(12) for case in "abc"]


@pytest.fixture
def halves(tmp_path, monkeypatch):
    """What validate and the other half leave for the gate (#3573): each
    job's own ``quality_ci baseline`` command run here, with a stand-in for
    each part's pytest that completes its share, and its artifact."""
    root, kept, commands = tmp_path / "root", tmp_path / "baseline-parts", []
    root.mkdir()
    monkeypatch.setattr(quality_ci, "tree_digest", lambda root: "tree")
    monkeypatch.setattr(quality_ci, "baseline_collection", lambda root: sorted(SUITE))

    def part(command, **kwargs):
        """Complete one part as its pytest does, by its options."""
        options = dict(arg.split("=", 1) for arg in command if arg.startswith("--ci-"))
        number, count = map(int, options["--ci-baseline"].split("/"))
        share = baseline_partition(SUITE, number, count)
        receipt = baseline_receipt(number, count, node_summary(SUITE), share, share)
        Path(options["--ci-evidence"]).write_text(json.dumps(receipt))
        kwargs["timings"][kwargs["phase"]] = 1.0
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(quality_ci, "run_child", part)
    for job in ("validate", HALF):
        (text,) = [s["run"] for s in jobs()[job]["steps"] if "--index" in str(s)]
        (line,) = [line for line in text.splitlines() if "--index" in line]
        line = line.split("parishkit.stewardship.quality_ci ", 1)[1].removesuffix(" &")
        output = tmp_path / job
        command = line.replace('"$RUNNER_TEMP/baseline"', str(output)).split()
        commands.append(command)
        assert quality_ci.main([*command, "--root", str(root)]) == 0
        keep = named_steps(job)["Retain this job's baseline receipts"]["with"]
        directory, pattern = keep["path"].rsplit("/", 1)
        assert directory == "${{ runner.temp }}/baseline"
        (kept / keep["name"]).mkdir(parents=True)
        for path in output.glob(pattern):
            shutil.copy(path, kept / keep["name"])
    assert sorted(command[:3] for command in commands) == [
        ["baseline", "--index", "1"],
        ["baseline", "--index", "2"],
    ]
    return kept


def check_halves(kept):
    """Run the gate's check of both halves' receipts under ``kept``."""
    step = named_steps("stewardship-postgresql")[
        "Require every part of the non-database suite once"
    ]
    assert step["if"] == "${{ steps.suite.outputs.ran == 'true' }}"
    return run_step(step, RUNNER_TEMP=str(kept.parent))


def test_the_two_halves_run_every_part_once(halves):
    """validate's command and the other half's run every part of the suite
    between them, each once, and the gate says so (#3573)."""
    found = sorted(path.name for path in halves.glob("*/baseline-[0-9]*.json"))
    parts = range(1, quality_ci.BASELINE_PARTS + 1)
    assert found == [f"baseline-{part}.json" for part in parts]
    done = check_halves(halves)
    assert done.returncode == 0, done.stdout + done.stderr
    assert "ran all 36 non-database tests, in 9 parts, each once" in done.stdout
    # Dealt in turn; validate, which runs its contracts too, has one fewer.
    assert quality_ci.alone_parts(1) == [1, 3, 5, 7, 9]
    assert quality_ci.alone_parts(2) == [2, 4, 6, 8]


@pytest.mark.parametrize(
    ("spoil", "says"),
    [
        ("lost part", "Parts [1, 2, 3, 5, 6, 7, 8, 9] ran"),
        ("part run twice", "Parts [1, 1, 2, 3, 4, 5, 6, 7, 8, 9] ran"),
        ("part in another's place", "Parts [1, 2, 3, 3, 5, 6, 7, 8, 9] ran"),
        ("short part", "must complete its whole share once"),
        ("other split", "split the non-database tests differently"),
        ("short split", "must complete its whole share once"),
        # Each names the job, not only its artifact.
        (
            "no artifact",
            f"{HALF}'s receipts ({HALF}-parts-1) are missing or unreadable",
        ),
        ("no split", "validate's receipts (stewardship-baseline-parts-2) are missing"),
        ("cut receipt", "validate's receipts (stewardship-baseline-parts-2) are miss"),
    ],
)
def test_the_database_gate_refuses_incomplete_halves(halves, spoil, says):
    """Both jobs green is not enough: a part that is lost, repeated or short,
    or two splits that differ, fails the gate (#3573)."""
    first, second = (halves / f"stewardship-baseline-parts-{n}" for n in (1, 2))
    fourth = second / "baseline-4.json"
    splits = [half / quality_ci.BASELINE_SPLIT for half in (first, second)]
    if spoil == "lost part":
        fourth.unlink()
    elif spoil == "part run twice":
        shutil.copy(first / "baseline-1.json", second)
    elif spoil == "part in another's place":
        shutil.copy(first / "baseline-3.json", fourth)
    elif spoil == "short part":
        receipt = json.loads(fourth.read_text())
        receipt["completed"]["count"] -= 1
        fourth.write_text(json.dumps(receipt))
    elif spoil == "no artifact":
        shutil.rmtree(first)
    elif spoil == "no split":
        splits[1].unlink()
    elif spoil == "cut receipt":
        fourth.write_text(fourth.read_text()[:-9])
    else:
        split = json.loads(splits[1].read_text())
        split["universe"]["count"] += 1
        for path in splits if spoil == "short split" else splits[1:]:
            path.write_text(json.dumps(split))
        if spoil == "short split":
            for path in halves.glob("*/baseline-[0-9]*.json"):
                receipt = json.loads(path.read_text())
                receipt["universe"] = split["universe"]
                path.write_text(json.dumps(receipt))
    done = check_halves(halves)
    assert done.returncode == 1, done.stdout + done.stderr
    assert "::error::" in done.stdout and says in done.stdout
    assert "Re-run all jobs" in done.stdout


def test_both_halves_receipts_reach_the_gate():
    """Each job keeps its receipts whenever it ran parts, and the gate
    fetches both and checks them before its other steps, forgiving
    nothing (#3573)."""
    keep = [
        named_steps(job)["Retain this job's baseline receipts"]
        for job in (HALF, "validate")
    ]
    assert "if" not in keep[0]
    # In exactly the runs where the other half starts.
    other = jobs()[HALF]["if"].replace("github.event_name != 'push' && ", "")
    assert keep[1]["if"] == other
    for number, step in enumerate(keep, start=1):
        assert step["with"] == {
            "name": f"stewardship-baseline-parts-{number}",
            "path": "${{ runner.temp }}/baseline/baseline-*.json",
            "if-no-files-found": "error",
            "overwrite": True,
            "retention-days": 7,
        }
    gate = named_steps("stewardship-postgresql")
    fetch = gate["Download both halves' receipts"]
    check = gate["Require every part of the non-database suite once"]
    # In this order, and before anything is installed, as the carriers'
    # splits are checked.
    order = list(gate)
    at = [
        order.index(name)
        for name in (
            "Require all database shards",
            "Require both halves of the non-database suite",
            fetch["name"],
            check["name"],
            "Install dependencies",
        )
    ]
    assert at == sorted(at)
    assert fetch["with"] == {
        "pattern": "stewardship-baseline-parts-*",
        "path": "${{ runner.temp }}/baseline-parts",
    }
    assert fetch["if"] == check["if"] == "${{ steps.suite.outputs.ran == 'true' }}"
    for step in (*keep, fetch, check):
        assert "continue-on-error" not in step
    # The same checkout, setup and time as validate's half.
    half, validate = jobs()[HALF], jobs()["validate"]
    # Which would report a failed half as a success.
    assert "continue-on-error" not in half
    setup = ("Check out repository", "Set up Python", "Install dependencies")
    assert half["steps"][:3] == [named_steps("validate")[name] for name in setup]
    assert half["timeout-minutes"] == validate["timeout-minutes"]
    assert half["timeout-minutes"] * 60 >= (
        quality_ci.ALONE_TIMEOUT + quality_ci.BASELINE_COLLECTION_SECONDS + 4 * 60
    )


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
    ("carried", "validates", "says"),
    [
        ([SAME] * 3, SAME, None),
        ([SAME, SWAPPED, SAME], SAME, "jobs 1 and 2 split the non-database tests dif"),
        ([SAME, GREW, SAME], SAME, "jobs 1 and 2 split the non-database tests differ"),
        ([SAME, SAME, SWAPPED], SAME, "jobs 1 and 3 split the non-database tests dif"),
        ([SAME, SAME, GREW], SAME, "jobs 1 and 3 split the non-database tests differ"),
        ([SAME] * 3, SWAPPED, "validate and the shard jobs split the non-database"),
        ([SAME] * 3, GREW, "validate and the shard jobs split the non-database"),
        ([None, SAME, SAME], SAME, "job 1's split of the non-database tests is miss"),
        ([SAME, None, SAME], SAME, "job 2's split of the non-database tests is miss"),
        ([SAME, SAME, None], SAME, "job 3's split of the non-database tests is miss"),
        ([SAME] * 3, None, "::validate's split of the non-database tests is missing"),
        ([None] * 3, None, "job 1's split of the non-database tests is missing"),
        (
            [""] * 3,
            "",
            "job 1's split of the non-database tests is missing or unreadab",
        ),
        ([SAME, SAME[:-9], SAME], SAME, "job 2's split of the non-database tests is"),
        ([SAME] * 3, SAME[:-9], "::validate's split of the non-database tests is mis"),
    ],
)
def test_the_database_gate_requires_one_baseline_split(
    tmp_path, carried, validates, says
):
    """Each carrier splits the baseline itself (#3334): two splits that differ
    could leave a test file in no part, so a missing, unreadable or different
    one fails the gate, which says which and what to do. validate's, which the
    coverage step reads, is held to the same (#3367)."""
    assert len(carried) == BASELINE_CARRIERS
    for job, text in [*enumerate(carried, start=1), ("validate", validates)]:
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
    if SWAPPED in (*carried, validates):
        assert "tests/test_a.py" in done.stdout


def test_every_carrier_keeps_its_split_for_the_gate():
    """Each carrier job, whatever the partition count, uploads the split its
    parts ran from; the gate fetches and compares them before it installs
    anything, in every run whose shards ran, and no failure there is
    forgiven."""
    keep = named_steps("stewardship-postgresql-shard")[
        "Retain this carrier's baseline split"
    ]
    assert keep["if"] == f"${{{{ matrix.job <= {BASELINE_CARRIERS} }}}}"
    jobs = range(1, BASELINE_CARRIERS + 1)
    for count in range(BASELINE_CARRIERS + 1, DATABASE_PARTITIONS + 1):
        assert carriers(count) == BASELINE_CARRIERS
        assert [quality_ci.job_partitions(job, count) for job in jobs] == [
            [job] for job in jobs
        ]
    assert keep["with"] == {
        "name": "stewardship-baseline-split-${{ matrix.job }}",
        "path": "${{ runner.temp }}/stewardship-partitions/"
        f"partition-${{{{ matrix.job }}}}/{quality_ci.BASELINE_SPLIT}",
        "if-no-files-found": "error",
        # A carrier that "Re-run failed jobs" runs again replaces its own.
        "overwrite": True,
        "retention-days": 7,
    }
    gate = named_steps("stewardship-postgresql")
    fetch = gate["Download the carriers' baseline splits"]
    compare = gate["Require one baseline split"]
    # Fetched, then compared, before anything is installed.
    order = list(gate)
    at = [
        order.index(name)
        for name in (fetch["name"], compare["name"], "Install dependencies")
    ]
    assert at == sorted(at)
    assert fetch["with"] == {
        "pattern": "stewardship-baseline-split-*",
        "path": "${{ runner.temp }}/baseline-splits",
    }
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
    for step in (ACCOUNT, COMBINE):
        assert (
            '--baseline-split "$RUNNER_TEMP/baseline-splits/'
            'stewardship-baseline-split-validate/baseline-split.json"'
        ) in gate[step]["run"]


# The gate's step that checks a pull request's evidence, which holds no
# coverage (#4088), and the one that checks and combines any other run's.
ACCOUNT = "Require every database test once, without coverage"
COMBINE = "Scoped line and branch coverage"
REPORTS = {COMBINE, "Retain combined coverage", "Retain the database test map"}
EVIDENCE = {"Download this run's partition evidence", "Install dependencies"}


@pytest.mark.parametrize(
    ("event", "selection", "measured", "checks"),
    [
        # A pull request, whatever its labels, measures nothing but checks
        # that every test ran.
        (READY, "all", False, EVIDENCE | {ACCOUNT}),
        (READY, "", False, EVIDENCE | {ACCOUNT}),
        # Its applied selection stops at the shards, as before (#2844).
        (READY, "subset", False, set()),
        # Every full run measures, on main (the nightly one, a release's) or
        # on a branch (a release train's).
        (dispatch(), "", True, EVIDENCE | REPORTS),
        (dispatch(product="stewardship"), "", True, EVIDENCE | REPORTS),
        (dispatch(ref="refs/heads/x"), "", True, EVIDENCE | REPORTS),
        (dispatch("affected", ref="refs/heads/x"), "", False, set()),
        (dispatch("affected", ref="refs/heads/x"), "subset", False, set()),
    ],
)
def test_only_a_full_run_measures_but_every_whole_run_is_accounted_for(
    tmp_path, event, selection, measured, checks
):
    """The shards measure exactly when the gate combines coverage, and a
    pull request that ran every database test still has each accounted for
    (#4088). The shard step's script says what it would run."""
    run = Run(**event, outputs={"database_selection": selection})
    assert run.results["stewardship-postgresql-shard"] == "success"
    python = tmp_path / "python"
    python.write_text("#!/bin/sh\nprintf '%s\\n' \"$@\"\n")
    python.chmod(0o755)
    step = named_steps("stewardship-postgresql-shard")[
        "Run isolated database partitions"
    ]
    assert step["env"]["EVENT"] == "${{ github.event_name }}"
    env = {key: run.text(run.value(text)) for key, text in step["env"].items()}
    env |= {
        "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}",
        "RUNNER_TEMP": str(tmp_path),
    }
    script = {"run": step["run"].replace("${{ matrix.job }}", "4")}
    done = run_step(script, **env)
    assert done.returncode == 0, done.stderr
    words = done.stdout.split()
    assert words[:3] == ["-m", "parishkit.stewardship.quality_ci", "job"]
    count = 33 if event["event"] == "pull_request" else 42
    assert words[words.index("--count") + 1] == str(count)
    assert ("--no-coverage" not in words) == measured
    assert ("--select" in words) == (selection == "subset")
    after = {
        name
        for name, later in named_steps("stewardship-postgresql").items()
        if name in {ACCOUNT, *REPORTS, *EVIDENCE} and run.value(later["if"])
    }
    assert after == checks
    # The evidence the gate then checks was kept.
    keep = named_steps("stewardship-postgresql-shard")[
        "Retain successful partition evidence"
    ]
    assert bool(run.value(keep["if"])) == bool(checks)


@pytest.mark.parametrize(
    ("event", "partitions", "shards"),
    [
        (READY, 33, 13),
        (DRAFT, 33, 13),
        # The nightly run and a release's are dispatches of main or a tag.
        (dispatch(), 42, 16),
        (dispatch(product="stewardship", ref="refs/tags/v"), 42, 16),
        (dispatch("affected", ref="refs/heads/x"), 42, 16),
        ({"event": "push", "ref": MAIN}, 42, 16),
    ],
)
def test_each_kind_of_run_plans_its_own_shards(tmp_path, event, partitions, shards):
    """decide's own command plans 33 partitions in 13 jobs for a pull request
    and 42 in 16 for any other run (#4209), the matrix is that plan, and the
    gate then passes it, but not with any one job missing."""
    step = named_steps("decide")["Choose the database jobs"]
    assert "if" not in step and "continue-on-error" not in step
    assert step["env"] == {"EVENT": "${{ github.event_name }}"}
    words = shlex.split(step["run"])
    assert words[:3] == ["python", "-m", "parishkit.stewardship.quality_select"]
    output = tmp_path / "output"
    values = {"$EVENT": event["event"], "$GITHUB_OUTPUT": str(output)}
    assert quality_select.main([values.get(word, word) for word in words[3:]]) == 0
    outputs = dict(line.split("=", 1) for line in output.read_text().splitlines())
    assert outputs["database_partitions"] == str(partitions)
    planned = json.loads(outputs["database_jobs"])
    assert planned == list(range(1, shards + 1))
    matrix = jobs()["stewardship-postgresql-shard"]["strategy"]["matrix"]
    assert matrix["job"] == "${{ fromJSON(needs.decide.outputs.database_jobs) }}"
    if event in (DRAFT, {"event": "push", "ref": MAIN}):
        return  # no shard starts
    assert Run(**event, outputs=outputs).red() == set()
    for gone in planned:
        short = {
            **outputs,
            "database_jobs": json.dumps([n for n in planned if n != gone]),
        }
        assert Run(**event, outputs=short).red() == {"stewardship-postgresql"}


def test_an_affected_dispatch_fits_the_full_runs_plan(tmp_path):
    """Its selection is made for, and run in, all 42 partitions of 16 jobs
    (#4209). It only narrows the tests: the selector is not told to apply a
    pull request's smaller plan, so it leaves no job out, and the gate, whose
    skip list knows a pull request's 13 jobs alone, refuses one. Neither
    account (33 partitions) nor combine judges the run, whether it narrowed
    or not."""
    event = dispatch("affected", ref="refs/heads/x")
    count, planned = database_plan(event["event"])
    assert (count, len(planned)) == (42, 16)
    python = tmp_path / "python"
    python.write_text("#!/bin/sh\nprintf '%s\\n' \"$@\"\n")
    python.chmod(0o755)
    path = f"{tmp_path}{os.pathsep}{os.environ['PATH']}"
    step = named_steps("decide")["Select database tests"]
    assert step["env"]["COUNT"] == "${{ steps.plan.outputs.database_partitions }}"
    assert step["env"]["SHADOW"] == "${{ github.event_name == 'pull_request' }}"
    done = run_step(step, PATH=path, COUNT=str(count), SHADOW="false")
    words = done.stdout.split()
    assert words[words.index("--count") + 1] == "42"
    assert not {"--shadow", "--apply"} & set(words)
    gate = named_steps("stewardship-postgresql")
    for selection in ("subset", "all", ""):
        run = Run(**event, outputs={"database_selection": selection})
        assert run.red() == set()
        for check in (ACCOUNT, COMBINE):
            assert not run.value(gate[check]["if"])
    # The jobs a pull request, and those a full run, would leave out.
    for last in (13, 16):
        skip = json.dumps([{"job": job} for job in range(4, last + 1)])
        narrowed = {"database_selection": "subset", "database_skip_jobs": skip}
        run = Run(**event, outputs=narrowed)
        assert run.red() == {"stewardship-postgresql"}
        said = run.said["stewardship-postgresql"]
        assert "outside a ready pull request's applied selection" in said


def test_the_accounting_can_fail_the_gate():
    """Neither the shards' evidence nor its check is ever forgiven."""
    shard = named_steps("stewardship-postgresql-shard")
    gate = named_steps("stewardship-postgresql")
    names = ("Run isolated database partitions",)
    names += ("Retain successful partition evidence",)
    for step in (*(shard[name] for name in names), *gate.values()):
        assert "continue-on-error" not in step, step["name"]


def test_a_merge_queue_would_pass_no_gate():
    """No workflow runs for a merge queue. If one were added without a
    decision on coverage, the gate would fail, not pass without tests."""
    text = (ROOT / ".github/workflows/ci.yml").read_text()
    assert "merge_group" not in yaml.safe_load(text)[True]
    run = Run("merge_group")
    assert run.results["stewardship-postgresql-shard"] == "skipped"
    assert run.results["stewardship-postgresql"] == "failure"


FAST = "Fast contracts beside the non-database suite or its split"
RETAIN = "Retain this job's baseline split"
RECEIPTS = "Retain this job's baseline receipts"
DRIFT = "Migration drift"


@pytest.mark.parametrize(
    ("on", "baseline", "ran"),
    [
        # A release pull request's change alone (baseline false, #3334):
        # the tests that read its files, never the complete non-database
        # suite, which would pass and so undo the saving unseen.
        ({"stewardship"}, "false", {"Tests that read the release files", DRIFT}),
        # Any other change without the database group: the contracts and
        # half the non-database suite beside them, whose receipts it keeps.
        ({"stewardship"}, "true", {FAST, RECEIPTS, DRIFT}),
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
        ({"stewardship", "statements"}, "true", {FAST, RECEIPTS, DRIFT}),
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
