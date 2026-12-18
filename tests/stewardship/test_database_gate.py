"""Regression probes for a database CI gate that cannot pass by skipping work."""

import os
import shlex
import shutil
import subprocess
import sys
from ipaddress import ip_network
from pathlib import Path

import pytest
import yaml

from parishkit.stewardship import quality_ci
from parishkit.stewardship.quality_sharding import DATABASE_PARTITIONS
from parishkit.stewardship.runtime_network import RuntimeNetwork

from .test_operational_compose import NETWORKS_VARIABLE

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize(
    "profile,body,code,message,option",
    [
        ("test", "pass", 4, "not configured", "--require-postgresql-tests"),
        (
            "database_test",
            'pytest.skip("synthetic")',
            1,
            "verification was skipped",
            "--require-postgresql-tests",
        ),
        ("database_test", "pass", 0, "1 passed", "--require-postgresql-tests"),
        (
            "test",
            'pytest.skip("synthetic")',
            1,
            "verification was skipped",
            "--require-no-skips",
        ),
        ("test", "pass", 0, "1 passed", "--require-no-skips"),
    ],
)
def test_database_requirement_cannot_pass_without_execution(
    tmp_path, profile, body, code, message, option
):
    """Use actual pytest hooks in a disposable tree, without opening a database."""
    shutil.copyfile(ROOT / "tests/conftest.py", tmp_path / "conftest.py")
    directory = tmp_path / "stewardship/database"
    directory.mkdir(parents=True)
    (directory / "test_probe.py").write_text(
        f"import pytest\ndef test_probe():\n    {body}\n", encoding="utf-8"
    )
    (tmp_path / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
    environment = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("PYTEST_", "COV_CORE_", "COVERAGE_"))
        and key != "DJANGO_SETTINGS_MODULE"
    }
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "stewardship/database",
            "-q",
            f"--ds=parishkit.stewardship.settings.{profile}",
            option,
        ],
        cwd=tmp_path,
        env=environment,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == code, result.stdout + result.stderr
    assert message in result.stdout + result.stderr


def test_ci_explicitly_requires_postgresql_verification():
    """A job-level environment edit must not silently remove the SQL test gate."""
    workflow = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())
    commands = "\n".join(
        step.get("run", "")
        for step in workflow["jobs"]["stewardship-postgresql"]["steps"]
    )
    shards = workflow["jobs"]["stewardship-postgresql-shard"]
    gate = workflow["jobs"]["stewardship-postgresql"]
    # Packed jobs together run every partition exactly once (#625, #2065, #2707).
    indexes = [
        index
        for job in shards["strategy"]["matrix"]["job"]
        for index in quality_ci.job_partitions(job, DATABASE_PARTITIONS)
    ]
    count = len(indexes)
    assert count == DATABASE_PARTITIONS and indexes == list(range(1, count + 1))
    assert f"parishkit.stewardship.quality_ci combine --count {count} " in commands
    assert shards["strategy"]["fail-fast"] is False
    # A push to main skips decide, so no shard runs there; main's tree is
    # covered by a full run's evidence instead (main-tree-evidence, #158).
    assert shards["needs"] == "decide"
    assert workflow["jobs"]["decide"]["if"] == "${{ github.event_name != 'push' }}"
    assert gate["needs"] == ["decide", "validate", "stewardship-postgresql-shard"]
    assert gate["if"] == "${{ always() && github.event_name != 'push' }}"
    assert gate["steps"][0]["env"] == {
        "SHARD_RESULT": "${{ needs.stewardship-postgresql-shard.result }}",
        "DECIDE_RESULT": "${{ needs.decide.result }}",
        "VALIDATE_RESULT": "${{ needs.validate.result }}",
        "PATH_RUN": "${{ needs.decide.outputs.postgresql }}",
        "EVENT": "${{ github.event_name }}",
        "DRAFT": "${{ github.event.pull_request.draft }}",
        "JOBS": "${{ inputs.jobs }}",
        "PRODUCT": "${{ inputs.product }}",
        "REF": "${{ github.ref }}",
        # Shard jobs a ready pull request's applied selection left out
        # (#2844), which only that selection may do, and only exactly those
        # its partition count does not need.
        "SKIP_JOBS": "${{ needs.decide.outputs.database_skip_jobs }}",
        "SELECTION": "${{ needs.decide.outputs.database_selection }}",
        "COUNT": "${{ needs.decide.outputs.database_count }}",
    }
    # The behavioral gate test also executes failure/cancelled/skipped results;
    # explanatory output is not part of the protection contract.
    assert gate["steps"][0]["run"].strip().endswith('test "$SHARD_RESULT" = success')
    # The job limit covers setup, the wait for its partitions and the upload.
    assert shards["timeout-minutes"] == 45
    assert shards["timeout-minutes"] >= quality_ci.JOB_WAIT_SECONDS // 60 + 5
    assert gate["timeout-minutes"] == 10
    # The full count, unless a pull request's applied selection planned
    # fewer partitions (#2844), which its shard jobs then run.
    measure = next(
        step
        for step in shards["steps"]
        if "quality_ci job --index ${{ matrix.job }} " in step.get("run", "")
    )
    assert measure["env"]["COUNT"] == (
        "${{ needs.decide.outputs.database_count || '" + str(count) + "' }}"
    )
    assert '--count "$COUNT" ' in measure["run"]
    download = next(
        step
        for step in gate["steps"]
        if step.get("with", {}).get("pattern") == "stewardship-coverage-*"
    )
    # Each job's artifact holds partition-N directories; the combiner needs
    # them merged side by side, not nested under per-artifact directories.
    assert download["with"]["merge-multiple"] is True
    # The job's own clusters (quality_template, #2534) keep rejected
    # statements out of their logs, as the services did.
    assert quality_ci.template.ENVIRONMENT["POSTGRES_INITDB_ARGS"] == (
        "--set=log_min_error_statement=panic"
    )


FAST_STEP = "Fast contracts beside the non-database suite or its split"


def fast_contracts_step():
    """validate's step that runs the fast contracts (#3334)."""
    jobs = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())["jobs"]
    (step,) = [s for s in jobs["validate"]["steps"] if s.get("name") == FAST_STEP]
    return step


def test_ci_does_not_duplicate_the_coverage_baseline_in_lint_job():
    """Preflight runs explicit fast modules, never a third complete baseline.

    validate's only complete non-database run replaces the carriers'
    baseline when path classification skips the shards (#2860), so it never
    runs alongside that baseline. It runs beside the fast modules (#3334);
    when the shards run, only the baseline's collection, to split it into
    its parts (#2789), runs there instead. A release pull request alone runs
    neither, but the few tests that read its files, which
    tests/test_ci_affected.py pins (#3334).
    """
    workflow = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())
    steps = [
        step
        for step in workflow["jobs"]["validate"]["steps"]
        if (
            "pytest" in step.get("run", "")
            or "quality_ci baseline" in step.get("run", "")
        )
        and step.get("name") != "Tests that read the release files"
    ]
    assert steps == [fast_contracts_step()]
    step = steps[0]
    assert step["env"] == {"POSTGRESQL": "${{ needs.decide.outputs.postgresql }}"}
    script = step["run"].replace("\\\n", " ")
    assert script.count("python -m ") == 3
    # The suite only when decide skips the shards; the split otherwise.
    assert (
        'if test "$POSTGRESQL" = false; then\n'
        "  nice -n 10 python -m parishkit.stewardship.quality_ci baseline "
        '--output "$RUNNER_TEMP/baseline" &\n'
        "else\n"
        "  python -m parishkit.stewardship.quality_ci baseline-split "
    ) in script
    assert script.count("python -m pytest") == 1
    tail = script.split("python -m pytest", 1)[1].split(" 2>&1 | ", 1)[0]
    command = ["python", "-m", "pytest", *shlex.split(tail)]
    assert command[-2:] == ["--require-no-skips", "-q"]
    paths = command[3:-2]
    assert 1 <= len(paths) <= 12
    assert all(
        path.startswith("tests/stewardship/test_") and path.endswith(".py")
        for path in paths
    )
    assert "tests/stewardship/test_database_gate.py" in paths


# Stands in for `python`, `nice` and `kill` in the fast contracts step: each
# records its call, one line in $RECORD/calls. The pytest stand-in prints a
# line on each stream and returns CONTRACTS. The process beside it records
# its own PID, the PID $! gives the step (the background subshell; its
# child's parent, as macOS's bash 3.2 has no $BASHPID), and returns BESIDE,
# or ends by its own SIGTERM (raised in itself: no PID is ever signalled)
# when BESIDE is "signal". ORDER says which ends
# first: the other waits for the first one's "ended" mark, then a moment for
# it to be gone, so a step that did not wait for the beside process would
# end first, and a "suite" order sends its TERM to, and waits on, a process
# that has already ended and been reaped. `kill` only records: no signal is
# ever sent.
FAST_STUB = r"""
after() {
  for _ in $(seq 200); do
    test -e "$RECORD/$1.ended" && break
    sleep 0.05
  done
  sleep 0.3
}
python() {
  case "$*" in
    "-m pytest "*)
      test "$ORDER" = contracts || after beside
      echo "contracts ran"
      echo "contracts said" >&2
      touch "$RECORD/contracts.ended"
      return "$CONTRACTS" ;;
  esac
  "$REAL_PYTHON" -I -c 'import os; print("pid", os.getppid())' >> "$RECORD/calls"
  echo "beside: $*" >> "$RECORD/calls"
  test "$ORDER" = suite || after contracts
  touch "$RECORD/beside.ended"
  if test "$BESIDE" = signal; then
    exec "$REAL_PYTHON" -I -c 'import signal; signal.raise_signal(signal.SIGTERM)'
  fi
  return "$BESIDE"
}
nice() {
  echo "nice $1 $2" >> "$RECORD/calls"
  shift 2
  "$@"
}
kill() {
  echo "kill $*" >> "$RECORD/calls"
}
"""


@pytest.mark.parametrize("order", ["contracts", "suite"])
@pytest.mark.parametrize("postgresql", ["true", "false"])
@pytest.mark.parametrize("contracts", [0, 2])
@pytest.mark.parametrize("beside", ["0", "1", "signal"])
def test_the_fast_contracts_fail_the_step_and_stop_the_suite(
    tmp_path, postgresql, contracts, beside, order
):
    """The fast contracts and whatever runs beside them must both pass
    (#3334). When the shards skip, the complete non-database suite runs
    beside them at a lower priority, and their failure stops it (TERM to
    the PID $! gave), saying so; the split beside them is only ever waited
    for. The step waits for what runs beside the contracts in every case,
    whichever ends first, however it ends (a failure, or a signal), and
    also when the contracts fail after it has ended; their own status (not
    their output filter's) is the step's when they fail."""
    step = fast_contracts_step()
    record = tmp_path / "record"
    record.mkdir()
    env = {
        "PATH": os.environ["PATH"],
        "RUNNER_TEMP": str(tmp_path),
        "RECORD": str(record),
        "POSTGRESQL": postgresql,
        "CONTRACTS": str(contracts),
        "BESIDE": beside,
        "ORDER": order,
        "REAL_PYTHON": sys.executable,
    }
    log = tmp_path / "step.log"
    with log.open("w") as output:
        # bash -e, as GitHub runs a step that names no shell.
        result = subprocess.run(
            ["bash", "-e", "-c", FAST_STUB + step["run"]],
            env=env,
            stdout=output,
            stderr=subprocess.STDOUT,
            timeout=60,
            check=False,
        )
    text = log.read_text()
    # The contracts' own status, unless what ran beside them failed too.
    assert result.returncode == (1 if beside != "0" else contracts), text
    # Both of the contracts' streams, each line marked as theirs.
    assert "[contracts] contracts ran\n" in text
    assert "[contracts] contracts said\n" in text
    calls = (record / "calls").read_text().splitlines()
    pids = [call.split()[1] for call in calls if call.startswith("pid ")]
    killed = [call for call in calls if call.startswith("kill ")]
    module = "beside: -m parishkit.stewardship.quality_ci"
    if postgresql == "false":
        expected = {"nice -n 10", f"{module} baseline --output {tmp_path}/baseline"}
    else:
        split = f"{tmp_path}/baseline-split.json"
        expected = {f"{module} baseline-split --output {split}"}
    stopped = bool(contracts) and postgresql == "false"
    assert len(pids) == 1 and pids[0].isdigit()
    assert set(calls) - set(killed) - {f"pid {pids[0]}"} == expected
    assert killed == ([f"kill -TERM {pids[0]}"] if stopped else [])
    if stopped:
        assert (
            f"::notice::The fast contracts failed (status {contracts}), so the "
            "complete non-database suite beside them is being stopped after "
        ) in text
    else:
        assert "::notice::" not in text


def test_ci_requires_every_operational_container_module():
    """Runtime coverage cannot silently disappear from the required pipeline."""
    workflow = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())
    step = next(
        item
        for item in workflow["jobs"]["stewardship-compose-core"]["steps"]
        if item.get("name") == "Validate operational runtime and provisioning"
    )
    assert step["env"]["PARISHKIT_RUN_RUNTIME_TESTS"] == "1"
    assert "--require-no-skips" in step["run"]
    for module in (
        "test_database_provisioning_container",
        "test_runtime_provisioning_container",
        "test_runtime_ingress_container",
        "test_database_layout",
    ):
        assert f"tests/stewardship/{module}.py" in step["run"]


OPERATIONAL_TEST = (
    "tests/stewardship/test_operational_compose.py::"
    "test_complete_foundation_bootstrap_and_online_exclusion"
)
OPERATIONAL_LANES = ("LANE_1", "LANE_2")
# Docker's default address pools, from which it gives networks with no
# subnet of their own (application-egress, ingress, a restore's scratch
# network), 172.17-172.31 and 192.168: a lane's own subnets must stay out
# of them.
DOCKER_DEFAULT_POOLS = ("172.16.0.0/12", "192.168.0.0/16")


def operational_step(jobs):
    """The operational job's scenario step, which runs its lanes (#2845)."""
    (step,) = (
        item
        for item in jobs["stewardship-operational"]["steps"]
        if item.get("name") == "Validate isolated development and production scenarios"
    )
    return step


def test_compose_matrix_and_required_gate_cover_all_scenarios():
    """One shared-build runner retains all eight isolated runtime scenarios."""
    workflow = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())
    jobs = workflow["jobs"]
    operational = jobs["stewardship-operational"]
    # A plain job, not a matrix: one runner slot, and a check name with no
    # suffix (#627, #2845).
    assert "strategy" not in operational
    step = operational_step(jobs)
    assert step["env"].keys() == {
        "PARISHKIT_RUN_RUNTIME_TESTS",
        *OPERATIONAL_LANES,
        "LANE_2_NETWORKS",
    }
    assert step["env"]["PARISHKIT_RUN_RUNTIME_TESTS"] == "1"
    # Each lane names pytest's case ids; no case is in both lanes.
    lanes = [step["env"][lane].split() for lane in OPERATIONAL_LANES]
    assert all(lanes)
    cases = [case for lane in lanes for case in lane]
    assert len(cases) == len(set(cases))
    # Lane 1 keeps the default subnets; lane 2's are valid runtime networks
    # that overlap neither those nor a network Docker allocates itself.
    backend, proxy, offline = step["env"]["LANE_2_NETWORKS"].split()
    own = RuntimeNetwork(backend=backend, proxy=proxy, offline=offline)
    default = RuntimeNetwork()
    for mine in (own.backend, own.proxy, own.offline):
        for other in (
            default.backend,
            default.proxy,
            default.offline,
            *DOCKER_DEFAULT_POOLS,
        ):
            assert not ip_network(mine).overlaps(ip_network(other)), (mine, other)
    for fragment in (
        f"test_id={OPERATIONAL_TEST}\n",
        f"{NETWORKS_VARIABLE}=$3 python -m pytest",
        "--require-no-skips --ci-progress --durations=10 -q 2>&1 |",
        'lane lane-1 "$LANE_1" "" &',
        'lane lane-2 "$LANE_2" "$LANE_2_NETWORKS" &',
    ):
        assert fragment in step["run"]
    assert operational["timeout-minutes"] == 35
    assert (
        sum("docker build" in item.get("run", "") for item in operational["steps"]) == 1
    )
    # Compare against pytest itself, not another copy of today's parameters.
    # A new parameter or second test must not silently disappear from PR CI.
    collected = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "tests/stewardship/test_operational_compose.py",
            "--collect-only",
            "-q",
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    )
    actual = {
        line
        for line in collected.stdout.splitlines()
        if line.startswith("tests/stewardship/test_operational_compose.py::")
    }
    expected = {f"{OPERATIONAL_TEST}[{case}]" for case in cases}
    assert actual == expected, collected.stdout + collected.stderr
    gate = jobs["stewardship-compose"]
    assert gate["needs"] == [
        "decide",
        "validate",
        "stewardship-compose-core",
        "stewardship-operational",
    ]
    assert gate["if"] == "${{ always() && github.event_name != 'push' }}"
    (step,) = gate["steps"]
    assert step["name"] == "Require all container scenarios"
    assert step["env"] == {
        "CORE_RESULT": "${{ needs.stewardship-compose-core.result }}",
        "OPERATIONAL_RESULT": "${{ needs.stewardship-operational.result }}",
        "DECIDE_RESULT": "${{ needs.decide.result }}",
        "VALIDATE_RESULT": "${{ needs.validate.result }}",
        "CORE_RUN": "${{ needs.decide.outputs.compose }}",
        "OPERATIONAL_RUN": "${{ needs.decide.outputs.operational }}",
        "EVENT": "${{ github.event_name }}",
        "DRAFT": "${{ github.event.pull_request.draft }}",
        "JOBS": "${{ inputs.jobs }}",
        "PRODUCT": "${{ inputs.product }}",
        "REF": "${{ github.ref }}",
    }
    assert (
        step["run"]
        .strip()
        .endswith('test "$CORE_RESULT" = success\ntest "$OPERATIONAL_RESULT" = success')
    )


# Stands in for `python` in the operational step: records its arguments
# and the lane's networks under the lane's name (the last part of
# --basetemp), then waits until both lanes have started (unless SOLO is
# set), so lanes run one after another fail the test. It fails for the
# lane FAILING names; the other lane then finishes a second later, so a
# step that stopped waiting at the first failure would exit before it.
# The `sed` stand-in fails, swallowing its input, for the lane SED_FAILING
# names.
OPERATIONAL_STUB = r"""
python() {
  local base="" previous="" argument tries=0
  for argument in "$@"; do
    test "$previous" = --basetemp && base=$argument
    previous=$argument
  done
  local name=${base##*/operational-}
  printf '%s\n' "$@" > "$RECORD/$name.args"
  printf '%s\n' "${PARISHKIT_OPERATIONAL_NETWORKS-unset}" > "$RECORD/$name.networks"
  : > "$RECORD/$name.started"
  until test -n "$SOLO" ||
    { test -e "$RECORD/lane-1.started" && test -e "$RECORD/lane-2.started"; }; do
    tries=$((tries + 1))
    test "$tries" -le 200 || { echo "$name ran alone"; return 3; }
    sleep 0.05
  done
  echo "stub ran"
  if test -n "$FAILING" && test "$name" != "$FAILING"; then sleep 1; fi
  test "$name" != "$FAILING"
}
sed() {
  case "$*" in
    *"[$SED_FAILING] "*) cat > /dev/null; return 2 ;;
  esac
  command sed "$@"
}
"""


def run_operational_step(tmp_path, failing="", solo="", sed_failing="", **lanes):
    """Run the operational step's script with OPERATIONAL_STUB's stand-ins.

    LANES replaces lane variables of the step's own environment. Output
    goes to a file, not a pipe, so the run ends when the step's shell
    exits, not when the last lane closes its output.
    """
    step = operational_step(
        yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())["jobs"]
    )
    record = tmp_path / "record"
    record.mkdir()
    env = {
        "PATH": os.environ["PATH"],
        "RUNNER_TEMP": str(tmp_path),
        "RECORD": str(record),
        "FAILING": failing,
        "SOLO": solo,
        "SED_FAILING": sed_failing,
        **step["env"],
        **lanes,
    }
    log = tmp_path / "step.log"
    with log.open("w") as output:
        result = subprocess.run(
            ["bash", "-e", "-c", OPERATIONAL_STUB + step["run"]],
            env=env,
            stdout=output,
            stderr=subprocess.STDOUT,
            timeout=60,
            check=False,
        )
    return step, record, result.returncode, log.read_text()


@pytest.mark.parametrize("failing", ["", "lane-1", "lane-2"])
def test_operational_lanes_run_at_once_and_both_must_pass(tmp_path, failing):
    """Each lane is its own pytest; either failing fails the step (#2845).

    The step waits for both lanes even when one fails, each line of a
    lane's output carries the lane's name, and only lane 2 gets its own
    networks.
    """
    step, record, status, output = run_operational_step(tmp_path, failing)
    assert status == (1 if failing else 0), output
    networks = {"lane-1": "", "lane-2": step["env"]["LANE_2_NETWORKS"]}
    for number, lane in enumerate(OPERATIONAL_LANES, 1):
        name = f"lane-{number}"
        cases = [f"{OPERATIONAL_TEST}[{case}]" for case in step["env"][lane].split()]
        assert (record / f"{name}.networks").read_text() == networks[name] + "\n"
        assert (record / f"{name}.args").read_text().splitlines() == [
            "-m",
            "pytest",
            *cases,
            "-p",
            "no:cacheprovider",
            "--basetemp",
            f"{tmp_path}/operational-{name}",
            "--require-no-skips",
            "--ci-progress",
            "--durations=10",
            "-q",
        ]
        assert f"[{name}] START {step['env'][lane]}\n" in output
        assert f"[{name}] stub ran\n" in output
        code = 1 if name == failing else 0
        assert f"[{name}] END exit {code} after " in output


def test_a_failing_output_filter_fails_its_lane(tmp_path):
    """A lane whose pytest passes still fails if its output was lost."""
    _, _, status, output = run_operational_step(tmp_path, sed_failing="lane-2")
    assert status == 1, output
    assert "[lane-1] END exit 0 after " in output
    assert "[lane-2] END exit 2 after " in output


def test_an_empty_operational_lane_fails_without_running_pytest(tmp_path):
    """An empty lane fails: pytest given no ids would run the whole tree."""
    _, record, status, output = run_operational_step(tmp_path, solo="1", LANE_2=" ")
    assert status == 1, output
    assert not (record / "lane-2.args").exists()
    assert "[lane-2] no cases: refusing to run pytest\n" in output
    assert "[lane-2] START" not in output
    # The other lane still ran, and passed: the failure is the empty lane's.
    assert "[lane-1] END exit 0 after " in output


@pytest.mark.parametrize(
    "path,flag",
    [
        ("tests/stewardship/browser", "PARISHKIT_RUN_BROWSER_TESTS"),
        (
            "tests/stewardship/test_container_isolation.py",
            "PARISHKIT_RUN_ISOLATION_TESTS",
        ),
    ],
)
def test_ci_browser_and_isolation_cannot_pass_by_skipping(path, flag):
    """The required pipeline retains explicit opt-in and no-skip enforcement."""
    # Releases reuse main CI's run of the tagged commit, so CI is the one place.
    workflow = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())
    wrapped = path == "tests/stewardship/browser"
    needle = "parishkit.stewardship.quality_browser" if wrapped else f"pytest {path}"
    # decide's "quality_browser --plan" step only chooses the browser jobs
    # (#2788); it runs no test.
    steps = [
        step
        for job in workflow["jobs"].values()
        for step in job.get("steps", [])
        if needle in step.get("run", "")
        and f"{needle} --plan " not in step.get("run", "")
    ]
    assert steps
    for step in steps:
        assert step["env"][flag] == "1"
        command = next(line for line in step["run"].splitlines() if needle in line)
        if wrapped:
            # The runner's actual subprocess/skip tests own no-skips enforcement.
            assert (
                command == "python -m parishkit.stewardship.quality_browser "
                '--runs "$BROWSER_RUNS"'
            )
        else:
            assert "--require-no-skips" in command


@pytest.mark.parametrize(
    "empty", ["", 'import pytest\npytest.skip("synthetic", allow_module_level=True)\n']
)
def test_required_paths_cannot_disappear_during_collection(tmp_path, empty):
    """A passing sibling cannot conceal an empty or collection-skipped module."""
    shutil.copyfile(ROOT / "tests/conftest.py", tmp_path / "conftest.py")
    (tmp_path / "test_present.py").write_text("def test_present(): pass\n")
    (tmp_path / "test_empty.py").write_text(empty)
    (tmp_path / "pytest.ini").write_text("[pytest]\n")
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "test_present.py",
            "test_empty.py",
            "--require-no-skips",
            "-q",
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert result.returncode != 0
    assert (
        "Required verification path collected no tests" in result.stdout + result.stderr
        or "skipped during collection" in result.stdout + result.stderr
    )
