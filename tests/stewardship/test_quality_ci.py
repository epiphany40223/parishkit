"""Isolated CI partitions must account for every test and combine real coverage.

Some tests here let a real deadline signal a real child (its stack dump, its
stop), so the whole module runs only isolated (tests/conftest.py, PS-R-018).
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

import ast
import contextlib
import hashlib
import io
import itertools
import json
import re
import shlex
import shutil
import subprocess
import threading
import time
from functools import partial
from itertools import product
from pathlib import Path
from unittest.mock import Mock

import pytest
from coverage import Coverage, CoverageData

from parishkit.stewardship import quality_ci as ci
from parishkit.stewardship import quality_pytest as qp
from parishkit.stewardship import quality_sharding as sharding
from parishkit.stewardship.quality_pytest import baseline_receipt
from parishkit.stewardship.quality_select import (
    SNAPSHOT_USE,
    TEMPLATE_SANITY,
    TEMPLATE_USE,
)
from parishkit.stewardship.quality_sharding import (
    baseline_partition,
    node_summary,
    nodes_digest,
    partition,
    split_baseline,
    tree_digest,
)

pytestmark = pytest.mark.container_only

ROOT = Path(__file__).resolve().parents[2]
# A stand-in non-database baseline, as combine's own collection finds it:
# ten files, so every one of the parts, which hold whole files, has one.
BASELINE = sorted(f"tests/test_b{n % 10}.py::test_{n}" for n in range(30))
WHOLE = node_summary(BASELINE)
# The real collector, for the tests that run it; the rest get BASELINE.
REAL_BASELINE_COLLECTION = ci.baseline_collection


@pytest.fixture(autouse=True)
def fake_baseline_collection(monkeypatch):
    """A carrier given no split collects the baseline itself; here it finds
    BASELINE instead of running pytest on the stand-in checkout.
    (test_carrier_collection.py tests a carrier's own collection.)"""
    monkeypatch.setattr(ci, "baseline_collection", lambda root: list(BASELINE))
    monkeypatch.setattr(ci, "carrier_collection", lambda root: list(BASELINE))


def write_baseline(directory, nodes=BASELINE, parts=None):
    """Write the receipts of ``parts`` (by default every baseline part) for
    ``nodes``, as the parts would."""
    for part in parts or range(1, ci.BASELINE_PARTS + 1):
        share = baseline_partition(nodes, part, ci.BASELINE_PARTS)
        ci.baseline_evidence(directory, part).write_text(
            json.dumps(
                baseline_receipt(
                    part, ci.BASELINE_PARTS, node_summary(nodes), share, share
                )
            )
        )


def baseline_digests(directory, parts=None):
    """The shard receipt's digests of ``parts``' receipts (by default every
    baseline part's)."""
    return [
        hashlib.sha256(ci.baseline_evidence(directory, part).read_bytes()).hexdigest()
        for part in parts or range(1, ci.BASELINE_PARTS + 1)
    ]


def workflow_partitions(jobs, count):
    """Every partition the planned shard jobs run, in matrix order."""
    return [index for job in jobs for index in ci.job_partitions(job, count)]


@pytest.mark.parametrize(
    ("event", "command", "most"),
    [("workflow_dispatch", "combine", 16), ("pull_request", "account", 13)],
)
def test_workflow_partition_count_matches_required_combiner(event, command, most):
    """The planned matrix of each kind of run and the receipts its gate
    requires cannot silently drift (#4209)."""
    import yaml

    jobs = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())["jobs"]
    shard = jobs["stewardship-postgresql-shard"]
    count, planned = sharding.database_plan(event)
    run = workflow_step(command)["run"]
    assert int(run.split("--count ", 1)[1].split()[0]) == count
    # The matrix is exactly the jobs PARTITIONS_PER_JOB implies, and together
    # they run every partition the combiner requires, each once.
    jobs_needed = ci.job_count(count)
    assert planned == list(range(1, jobs_needed + 1))
    assert shard["strategy"]["matrix"]["job"] == (
        "${{ fromJSON(needs.decide.outputs.database_jobs) }}"
    )
    assert workflow_partitions(planned, count) == list(range(1, count + 1))
    # Of the account's twenty concurrent job slots the PostgreSQL group
    # leaves four to the other jobs of a full run that is alone, and under two
    # thirds go to a pull request's (#2065, #2707, #3365, #4209).
    assert jobs_needed <= most, "the PostgreSQL group would crowd out other jobs"
    # Each carrier job runs its baseline parts beside its one partition
    # (#1205). That lighter partition needs one cluster rather than three,
    # so its runner may hold one pytest process more than the others, never
    # two: four parts beside partition one saturated job one's 4 vCPUs
    # (#2508, #2707). Every part runs on exactly one carrier.
    light = ci.carriers(count)
    for job in range(1, light + 1):
        assert ci.job_partitions(job, count) == [job]
        assert 1 + len(ci.baseline_parts(job, count)) <= (ci.PARTITIONS_PER_JOB + 1), (
            f"carrier job {job} would run more pytest processes than its runner holds"
        )
    assert sorted(
        part
        for index in range(1, count + 1)
        for part in ci.baseline_parts(index, count)
    ) == list(range(1, ci.BASELINE_PARTS + 1))
    step = next(
        step for step in shard["steps"] if "quality_ci job " in step.get("run", "")
    )
    # A pull request's applied selection may plan fewer (#2844).
    assert '--count "$COUNT" ' in step["run"]
    assert step["env"]["COUNT"] == (
        "${{ needs.decide.outputs.database_count || "
        "needs.decide.outputs.database_partitions }}"
    )


def test_the_carriers_do_not_wait_for_validates_baseline_split():
    """validate collects the baseline beside its contract tests: when the
    database shards skip, as the first thing its half of the non-database
    suite does (#2860, #3573), and otherwise alone, for the coverage gate. The
    shards run beside validate (#3334), so ``quality_ci job`` is given no
    split and each carrier makes its own."""
    import yaml

    jobs = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())["jobs"]
    validate = {step.get("name"): step for step in jobs["validate"]["steps"]}
    fast = validate["Fast contracts beside the non-database suite or its split"]
    # Either way it checks the collection early, in a draft above all.
    assert fast["run"].startswith(
        "set -o pipefail\n"
        'if test "$POSTGRESQL" = false; then\n'
        "  nice -n 10 python -m parishkit.stewardship.quality_ci baseline "
        '--index 2 --output "$RUNNER_TEMP/baseline" &\n'
        "else\n"
        "  python -m parishkit.stewardship.quality_ci baseline-split "
        '--output "$RUNNER_TEMP/baseline-split.json" &\n'
        "fi\n"
        "beside=$!\n"
    )
    # Given none, the suite makes its own split (quality_ci.run_baseline).
    assert "--baseline-split" not in fast["run"]
    assert 'wait "$beside" || status=1' in fast["run"]
    # Without it the step would pass on the last command's status.
    assert fast["run"].rstrip().endswith('exit "$status"')
    # No shard step waits for, or fetches, anything of validate's: every
    # artifact a shard downloads is one decide uploads.
    uploads = {
        step["with"]["name"]
        for step in jobs["decide"]["steps"]
        if step.get("uses", "").startswith("actions/upload-artifact@")
    }
    steps = jobs["stewardship-postgresql-shard"]["steps"]
    downloads = {
        step["with"]["name"]
        for step in steps
        if step.get("uses", "").startswith("actions/download-artifact@")
    }
    assert downloads and downloads <= uploads
    assert not any("baseline-split" in step.get("run", "") for step in steps)


@pytest.mark.parametrize("count", [1, 2, 3, 4, 8, 14, 16, 22, 29, 33, 35, 42])
@pytest.mark.parametrize("per_job", [1, 2, 3, 4])
def test_packed_jobs_cover_every_partition_once(count, per_job):
    """Packing never drops or repeats a partition, and each carrier, which
    also runs non-database baseline parts, has a runner to itself."""
    jobs = ci.job_count(count, per_job)
    packed = [ci.job_partitions(job, count, per_job) for job in range(1, jobs + 1)]
    assert [index for group in packed for index in group] == list(range(1, count + 1))
    assert all(1 <= len(group) <= per_job for group in packed)
    light = ci.carriers(count)
    assert packed[:light] == [[index] for index in range(1, light + 1)]
    # Every part runs once, on a carrier, each carrier taking its turn.
    parts = [ci.baseline_parts(index, count) for index in range(1, count + 1)]
    assert sorted(sum(parts, [])) == list(range(1, ci.BASELINE_PARTS + 1))
    assert all(parts[:light]) and not any(parts[light:])
    for job in (0, jobs + 1, "1", True):
        with pytest.raises(ValueError):
            ci.job_partitions(job, count, per_job)


def test_slot_ports_are_distinct_unprivileged_and_below_the_ephemeral_range():
    """Every slot's ports are distinct, unprivileged and below Linux's
    ephemeral range (32768-60999), where a transient outbound connection can
    hold a port when Docker binds it (#2085); no slot may claim 56380, which
    the unavailable-service tests require to stay closed."""
    slots = [ci.slot_ports(slot) for slot in range(8)]
    assert slots[0] == {
        "PARISHKIT_TEST_POSTGRES_PORT": "25432",
        "PARISHKIT_TEST_VALKEY_PORT": "26379",
    }
    for name in ("PARISHKIT_TEST_POSTGRES_PORT", "PARISHKIT_TEST_VALKEY_PORT"):
        assert len({slot[name] for slot in slots}) == len(slots)
        assert all(1024 <= int(slot[name]) < 32768 for slot in slots)
    assert "56380" not in {slot["PARISHKIT_TEST_VALKEY_PORT"] for slot in slots}


def test_workflow_services_match_the_packed_slots():
    """One identical Valkey service per packed slot, on its port; no
    PostgreSQL service, since the job starts one cluster per partition
    itself (quality_template, #2534).

    Changing PARTITIONS_PER_JOB fails here until the workflow declares the
    matching services, so two partitions can never share a Valkey.
    """
    import yaml

    jobs = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())["jobs"]
    services = jobs["stewardship-postgresql-shard"]["services"]
    slots = range(1, ci.PARTITIONS_PER_JOB + 1)
    assert set(services) == {f"valkey-{slot}" for slot in slots}, (
        f"declare one valkey-N service per slot 1..{ci.PARTITIONS_PER_JOB}"
    )
    for slot in slots:
        ports = ci.slot_ports(slot - 1)
        valkey = services[f"valkey-{slot}"]
        assert valkey["ports"] == [f"{ports['PARISHKIT_TEST_VALKEY_PORT']}:6379"]
        assert {**valkey, "ports": None} == {**services["valkey-1"], "ports": None}


def test_fast_feedback_runs_beside_the_full_candidate_suites():
    """Draft skips cannot become full-suite evidence when readiness changes,
    nor can heavy jobs that passed beside a failed validate (#3334)."""
    import yaml

    from .test_quality_paths import (
        EXTRA,
        GATES,
        HEAVY,
        assert_gate_truth_table,
        heavy_condition,
    )

    jobs = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())["jobs"]
    fast = jobs["validate"]
    # A push to main runs only the tree-evidence check (#158).
    assert jobs["decide"]["if"] == "${{ github.event_name != 'push' }}"
    assert fast["if"] == "${{ !cancelled() && github.event_name != 'push' }}"
    assert fast["needs"] == "decide"
    smoke = next(
        step
        for step in fast["steps"]
        if step.get("name")
        == "Fast contracts beside the non-database suite or its split"
    )
    assert "test_build.py" in smoke["run"]
    assert "test_runtime_grants.py" in smoke["run"]
    assert "--require-no-skips" in smoke["run"]
    for name, group in HEAVY.items():
        assert jobs[name]["needs"] == "decide"
        assert jobs[name]["if"] == heavy_condition(group)
    for name in ("stewardship-compose", "stewardship-postgresql"):
        gate = jobs[name]
        assert gate["if"] == "${{ always() && github.event_name != 'push' }}"
        # A draft, failed, cancelled or unexpected skip still fails the gate;
        # only an intentional path skip (in a ready PR or an explicitly
        # "affected" dispatch) may pass without success.
        assert_gate_truth_table(gate["steps"][0], GATES[name], EXTRA.get(name))


@pytest.mark.parametrize("count", [1, 2, 8, 12, 29, 35, 48])
def test_complete_disjoint_stable_partition(count):
    """Every newly collected test is assigned exactly once, without a file list."""
    nodes = [f"tests/stewardship/database/test_a.py::test_{n}" for n in range(1000)]
    groups = [partition(nodes, index, count) for index in range(1, count + 1)]
    assert sorted(node for group in groups for node in group) == sorted(nodes)
    assert groups == [partition(nodes[::-1], i, count) for i in range(1, count + 1)]


@pytest.mark.parametrize("index,count", [(0, 8), (9, 8), (1, 0), (1, 49), (True, 8)])
def test_invalid_partition(index, count):
    """Invalid bounds never silently select a successful empty shard."""
    with pytest.raises(ValueError):
        partition([], index, count)


def test_duplicate_collection_rejected():
    """Duplicate IDs are not silently deduplicated."""
    with pytest.raises(ValueError):
        partition(["same", "same"], 1, 2)


def test_cost_balancing_keeps_slow_cases_separate(monkeypatch):
    """Real lease waits can be balanced without mocking clocks or omitting tests."""
    monkeypatch.setattr(sharding, "SLOW_TEST_SECONDS", {"slow": 60})
    nodes = [f"test_a.py::slow[{n}]" for n in range(8)]
    nodes += [f"test_new.py::unknown[{n}]" for n in range(80)]
    groups = [partition(nodes, index, 8) for index in range(1, 9)]
    assert all(sum("::slow[" in node for node in group) == 1 for group in groups)
    assert sorted(node for group in groups for node in group) == sorted(nodes)


@pytest.mark.parametrize("size", [8000, 2000, 150])
def test_carriers_take_three_quarters_of_a_share(monkeypatch, size):
    """The carriers' runners also run the CPU-heavy baseline parts (#2065,
    #2707, #3856), so each carrier gets about three quarters of the
    database work of any other shard."""
    monkeypatch.setattr(sharding, "SLOW_TEST_SECONDS", {})
    monkeypatch.setattr(sharding, "MODULE_SECONDS", {})
    nodes = [f"test_a.py::case[{n}]" for n in range(size)]
    groups = [partition(nodes, index, 8) for index in range(1, 9)]
    assert sharding.carriers(8) == 3
    share = size / 7.25
    assert all(abs(len(group) - share * 0.75) <= 1 for group in groups[:3])
    assert all(abs(len(group) - share) <= 1 for group in groups[3:])
    assert sorted(node for group in groups for node in group) == sorted(nodes)


def test_equal_first_share_and_baseline_split_stay_even(monkeypatch):
    """``first_share=1`` keeps the old equal split, which the baseline uses."""
    monkeypatch.setattr(sharding, "SLOW_TEST_SECONDS", {})
    monkeypatch.setattr(sharding, "MODULE_SECONDS", {})
    nodes = [f"test_{n % 8}.py::case[{n}]" for n in range(2000)]
    groups = [partition(nodes, index, 8, first_share=1) for index in range(1, 9)]
    assert {len(group) for group in groups} == {250}
    # The baseline deals whole files: eight equal files, two to each part.
    parts = [baseline_partition(nodes, part, 4) for part in range(1, 5)]
    assert {len(part) for part in parts} == {500}
    for share in (0, -1, 2):
        with pytest.raises(ValueError):
            partition(nodes, 1, 8, first_share=share)


def test_parameter_cost_override_preserves_all_cases(monkeypatch):
    """Different fixture waits change scheduling, never collection membership."""
    monkeypatch.setattr(sharding, "SLOW_TEST_SECONDS", {"case": 100})
    monkeypatch.setattr(sharding, "CASE_SECONDS", {"case[False]": 10})
    nodes = ["a.py::case[False]", "a.py::case[True]", "a.py::new"]
    default = sharding.DEFAULT_SECONDS
    assert [sharding.estimated_seconds(node) for node in nodes] == [10, 100, default]
    groups = [partition(nodes, index, 2) for index in (1, 2)]
    assert sorted(node for group in groups for node in group) == sorted(nodes)
    assert groups == [partition(nodes[::-1], index, 2) for index in (1, 2)]


def test_module_fixture_cost_is_used_unless_exact_case_is_known(monkeypatch):
    """Setup-heavy new cases inherit measured module cost, not the default."""
    monkeypatch.setattr(sharding, "MODULE_SECONDS", {"test_slow.py": 20})
    monkeypatch.setattr(sharding, "SLOW_TEST_SECONDS", {"long": 100})
    monkeypatch.setattr(sharding, "CASE_SECONDS", {"long[short]": 5})
    nodes = [
        "a/test_slow.py::new",
        "a/test_slow.py::long[normal]",
        "a/test_slow.py::long[short]",
        "a/test_unknown.py::new",
    ]
    default = sharding.DEFAULT_SECONDS
    assert [sharding.estimated_seconds(node) for node in nodes] == [20, 100, 5, default]
    assert sorted(partition(nodes, 1, 2) + partition(nodes, 2, 2)) == sorted(nodes)


@pytest.fixture
def repository(tmp_path):
    """Build two branch-bearing source files and the actual coverage manifest."""
    root = tmp_path / "checkout"
    package = root / "src/parishkit/stewardship"
    package.mkdir(parents=True)
    code = "if value:\n    answer = 1\nelse:\n    answer = 2\n"
    (package / "__init__.py").write_text(code)
    (root / "src/parishkit/shared.py").write_text(code)
    (root / "pyproject.toml").write_text("[tool.pytest.ini_options]\n")
    (root / "coverage-stewardship.toml").write_text(
        'schema_version = 1\nshared_modules = ["src/parishkit/shared.py"]\n'
    )
    return root


def artifacts(
    root,
    tmp_path,
    monkeypatch,
    *,
    nodes=None,
    contexts=False,
    count=2,
    measured=True,
):
    """Produce genuine raw coverage for opposite branches in separate jobs.

    With ``contexts``, job N's execution is recorded as test ``nodes[N]``.
    Each carrier partition of ``count`` holds its own baseline parts. Without
    ``measured`` the jobs are a pull request's, with no coverage (#4088).
    """
    directory = tmp_path / "artifacts"
    if nodes is None:
        nodes = [f"tests/stewardship/database/test_a.py::test_{n}" for n in range(20)]
    monkeypatch.setattr(ci, "database_collection", lambda root: sorted(nodes))
    monkeypatch.setattr(ci, "baseline_collection", lambda root: list(BASELINE))
    for index in range(1, count + 1):
        output = directory / str(index)
        output.mkdir(parents=True)
        parts = ci.baseline_parts(index, count)
        if parts:
            write_baseline(output, parts=parts)
        data = output / "coverage.data"
        if measured:
            cov = Coverage(data_file=str(data), branch=True, config_file=False)
            cov.start()
            if contexts:
                cov.switch_context(f"{nodes[index]}|run")
            for path in sorted((root / "src").rglob("*.py")):
                code = compile(path.read_text(), str(path), "exec")
                exec(code, {"value": index == 1})
            cov.stop()
            cov.save()
        selected = partition(nodes, index, count)
        # As run_shard leaves it for a partition that used no snapshot.
        (output / SNAPSHOT_USE).touch()
        tests = output / "tests.json"
        tests.write_text(
            json.dumps(
                {
                    "universe": sorted(nodes),
                    "selected": selected,
                    "completed": selected,
                }
            )
        )
        (output / "receipt.json").write_text(
            json.dumps(
                {
                    "schema": 2,
                    "index": index,
                    "count": count,
                    "baseline": bool(parts),
                    "baseline_sha256": baseline_digests(output, parts) if parts else [],
                    "coverage": measured,
                    "root": str(root),
                    "tree": tree_digest(root),
                    "data_sha256": (
                        hashlib.sha256(data.read_bytes()).hexdigest()
                        if measured
                        else None
                    ),
                    "tests_sha256": hashlib.sha256(tests.read_bytes()).hexdigest(),
                    "snapshot_use_sha256": hashlib.sha256(b"").hexdigest(),
                }
            )
        )
    return directory


# The gate's completeness checks are the same for a full run, which goes on
# to combine coverage, and for a pull request, which measures none (#4088).
BOTH_GATES = pytest.mark.parametrize(
    "measured", [True, False], ids=["full-run", "pull-request"]
)


def gate(root, directory, report, count, measured):
    """Check evidence as the gate of a full run or of a pull request does."""
    if measured:
        ci.combine(root, directory, report, count)
    else:
        ci.account(root, directory, count, coverage=False)


@pytest.mark.parametrize("count", [2, 3, 4])
def test_real_coverage_union(repository, tmp_path, monkeypatch, capsys, count):
    """Opposite partial branches combine to 100%, rather than being averaged,
    with the baseline on one carrier or split between two (#2707) or three
    (#3856)."""
    directory = artifacts(repository, tmp_path, monkeypatch, count=count)
    assert ci.combine(repository, directory, tmp_path / "combined.json", count) == 0
    printed = capsys.readouterr().out
    assert "lines 100.00%; branches 100.00%" in printed
    assert (
        f"All 30 baseline tests accounted for across {ci.BASELINE_PARTS} parts"
        in printed
    )
    assert (directory / "1/coverage.data").is_file()


@pytest.mark.parametrize("count", [2, 3, 4])
def test_complete_unmeasured_evidence_is_accounted_for(
    repository, tmp_path, monkeypatch, capsys, count
):
    """The evidence that the refusal tests below spoil passes as it is, also
    when the gate splits the baseline itself (#4088)."""
    directory = artifacts(
        repository, tmp_path, monkeypatch, count=count, measured=False
    )
    ci.account(repository, directory, count, coverage=False)
    printed = capsys.readouterr().out
    assert f"All 20 database tests accounted for across {count} shards" in printed
    assert "All 30 baseline tests accounted for" in printed


def workflow_step(command):
    """The one step of the database gate that runs this quality_ci command."""
    import yaml

    jobs = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())["jobs"]
    steps = jobs["stewardship-postgresql"]["steps"]
    (step,) = [s for s in steps if f"quality_ci {command} " in s.get("run", "")]
    return step


def test_a_pull_requests_gate_accounts_for_every_test_without_coverage(
    repository, tmp_path, monkeypatch, capsys
):
    """The workflow's own command passes on complete unmeasured evidence of
    a pull request's partition count, says so, and writes nothing (#4088);
    with one partition's artifact gone it fails."""
    nodes = [f"tests/stewardship/database/test_a.py::test_{n}" for n in range(99)]
    count = sharding.PULL_REQUEST_PARTITIONS
    made = artifacts(
        repository, tmp_path, monkeypatch, nodes=nodes, count=count, measured=False
    )
    split = tmp_path / "baseline-splits/stewardship-baseline-split-validate"
    split.mkdir(parents=True)
    ci.write_baseline_split(repository, split / ci.BASELINE_SPLIT)
    made.rename(tmp_path / "stewardship-shards")
    command = workflow_step("account")["run"].replace("$RUNNER_TEMP", str(tmp_path))
    words = shlex.split(command)
    assert words[:3] == ["python", "-m", "parishkit.stewardship.quality_ci"]
    assert int(words[words.index("--count") + 1]) == count
    monkeypatch.chdir(repository)
    before = sorted(tmp_path.rglob("*"))
    assert ci.main(words[3:]) == 0
    printed = capsys.readouterr().out
    assert f"All 99 database tests accounted for across {count} shards" in printed
    assert "All 30 baseline tests accounted for" in printed
    assert "Coverage was not measured" in printed and "%" not in printed
    assert sorted(tmp_path.rglob("*")) == before
    (tmp_path / "stewardship-shards/17/receipt.json").unlink()
    assert ci.main(words[3:]) == 2
    assert "accounted for" not in capsys.readouterr().out


def test_a_full_runs_gate_refuses_one_missing_partition(
    repository, tmp_path, monkeypatch, capsys
):
    """The workflow's own combine command needs every one of a full run's
    partitions, the ones a pull request does not have included (#4209)."""
    nodes = [f"tests/stewardship/database/test_a.py::test_{n}" for n in range(99)]
    count = sharding.DATABASE_PARTITIONS
    made = artifacts(repository, tmp_path, monkeypatch, nodes=nodes, count=count)
    split = tmp_path / "baseline-splits/stewardship-baseline-split-validate"
    split.mkdir(parents=True)
    ci.write_baseline_split(repository, split / ci.BASELINE_SPLIT)
    shards = made.rename(tmp_path / "stewardship-shards")
    command = workflow_step("combine")["run"].replace("$RUNNER_TEMP", str(tmp_path))
    words = shlex.split(command)
    monkeypatch.chdir(repository)
    (shards / str(count)).rename(tmp_path / "gone")
    assert ci.main(words[3:]) == 2
    assert "accounted for" not in capsys.readouterr().out
    (tmp_path / "gone").rename(shards / str(count))
    assert ci.main(words[3:]) == 0
    printed = capsys.readouterr().out
    assert f"All 99 database tests accounted for across {count} shards" in printed


@pytest.mark.parametrize(
    "extra", [["--report", "r"], ["--map", "m"], ["--no-coverage"], ["--index", "1"]]
)
def test_account_takes_no_option_of_another_command(tmp_path, extra):
    """account neither measures nor reports, so it refuses such options."""
    with pytest.raises(SystemExit):
        ci.main(["account", "--count", "2", "--input", str(tmp_path), *extra])


@pytest.mark.parametrize("measured", [True, False])
def test_a_gate_refuses_one_partition_of_the_other_kind(
    repository, tmp_path, monkeypatch, measured
):
    """A run measures every partition or none: one receipt that says
    otherwise, or that does not say, is another run's (#4088). A receipt
    without the field counts as measured."""
    directory = artifacts(repository, tmp_path, monkeypatch, measured=measured)
    path = directory / "2/receipt.json"
    receipt = json.loads(path.read_text())
    path.write_text(json.dumps({**receipt, "coverage": not measured}))
    with pytest.raises(ValueError, match="incompatible"):
        gate(repository, directory, tmp_path / "combined.json", 2, measured)
    if not measured:
        del receipt["coverage"]
        path.write_text(json.dumps(receipt))
        with pytest.raises(ValueError, match="incompatible"):
            gate(repository, directory, tmp_path / "combined.json", 2, measured)


@BOTH_GATES
@pytest.mark.parametrize(
    "problem",
    ["missing", "digest", "share", "overlap", "unrun", "parts", "receipt_count"],
)
def test_incomplete_baseline_evidence_fails(
    repository, tmp_path, monkeypatch, problem, measured
):
    """Either gate proves the baseline parts ran every collected test exactly
    once (#1205): a missing, altered, partial or overlapping part, a test
    no part ran, or a different split all fail, even with matching digests."""
    directory = artifacts(repository, tmp_path, monkeypatch, measured=measured)
    path = directory / "1/receipt.json"
    receipt = json.loads(path.read_text())
    first = ci.baseline_evidence(directory / "1", 1)
    if problem == "missing":
        ci.baseline_evidence(directory / "1", ci.BASELINE_PARTS).unlink()
    elif problem == "digest":
        first.write_text(first.read_text() + " ")
    elif problem in {"share", "overlap"}:
        # A self-consistent part that ran less, or more, than its share.
        share = baseline_partition(BASELINE, 1, ci.BASELINE_PARTS)
        share = share[1:] if problem == "share" else share + [BASELINE[-1]]
        first.write_text(
            json.dumps(baseline_receipt(1, ci.BASELINE_PARTS, WHOLE, share, share))
        )
        receipt["baseline_sha256"] = baseline_digests(directory / "1")
    elif problem == "unrun":
        # The gate's own collection holds a test that no part collected.
        extra = BASELINE + ["tests/test_b.py::test_unrun"]
        monkeypatch.setattr(ci, "baseline_collection", lambda root: sorted(extra))
    elif problem == "parts":
        # Every part's receipt split the suite differently.
        for part in range(1, ci.BASELINE_PARTS + 1):
            ci.baseline_evidence(directory / "1", part).write_text(
                json.dumps(
                    baseline_receipt(
                        part, ci.BASELINE_PARTS + 1, WHOLE, BASELINE, BASELINE
                    )
                )
            )
        receipt["baseline_sha256"] = baseline_digests(directory / "1")
    elif problem == "receipt_count":
        receipt["baseline_sha256"].pop()
    path.write_text(json.dumps(receipt))
    with pytest.raises((ValueError, OSError)):
        gate(repository, directory, tmp_path / "combined.json", 2, measured)


def test_combine_checks_the_parts_against_a_given_split(
    repository, tmp_path, monkeypatch, capsys
):
    """CI gives combine validate's split (#3334): it then collects no
    baseline itself, and still refuses parts that ran another suite, and a
    split of another tree."""
    directory = artifacts(repository, tmp_path, monkeypatch, count=3)
    split = tmp_path / "split.json"
    ci.write_baseline_split(repository, split)
    monkeypatch.setattr(
        ci, "baseline_collection", Mock(side_effect=AssertionError("collected"))
    )

    def combine(split, name):
        """Run the command as the workflow does."""
        return ci.main(
            [
                *("combine", "--root", str(repository), "--count", "3"),
                *("--input", str(directory), "--baseline-split", str(split)),
                *("--report", str(tmp_path / name)),
            ]
        )

    assert combine(split, "good.json") == 0
    assert "All 30 baseline tests accounted for" in capsys.readouterr().out
    document = json.loads(split.read_text())
    # One more test in the suite, which no carrier saw.
    other = split_baseline(
        [*BASELINE, "tests/test_b0.py::test_unrun"], ci.BASELINE_PARTS
    )
    for name, changed in (
        ("unrun", other),
        ("tree", {"tree": "0" * 64}),
        ("parts", {"parts": ci.BASELINE_PARTS + 1}),
        # Too few parts, which once ended in a traceback (#3367).
        ("short", {"split": document["split"][:-1]}),
    ):
        bad = tmp_path / f"split-{name}.json"
        bad.write_text(json.dumps({**document, **changed}))
        assert combine(bad, f"{name}.json") == 2
        assert not (tmp_path / f"{name}.json").exists()
    assert combine(tmp_path / "absent.json", "absent.json") == 2


@pytest.mark.parametrize("problem", [None, "part", "repeated", "file", "count"])
def test_the_baseline_parts_must_cover_the_split_exactly_once(problem):
    """Every part once, no file in two parts, and as many tests as the
    suite: anything else is not the whole baseline."""
    split = split_baseline(BASELINE, ci.BASELINE_PARTS)
    parts = [*ci.alone_parts(1), *ci.alone_parts(2)]
    if problem == "part":
        parts.remove(4)
    elif problem == "repeated":
        parts.append(4)
    elif problem == "file":
        split["split"][0]["files"].append(split["split"][1]["files"][0])
    elif problem == "count":
        split["universe"]["count"] += 1
    if problem is None:
        ci.verify_baseline_split(parts, split)
        return
    with pytest.raises(ValueError, match="exactly once"):
        ci.verify_baseline_split(parts, split)


@pytest.mark.parametrize(
    "code,says",
    [
        # Branches 4 of 6, lines 47 of 50.
        (
            "a = 1\n" * 40 + "def f(x):\n    if x:\n        x = 2\n    return x\n",
            "lines 94.00%; branches 66.67%",
        ),
        # Lines 7 of 47, every branch.
        ("def f(x):\n" + "    x = 1\n" * 40, "lines 14.89%; branches 100.00%"),
    ],
)
def test_either_coverage_floor_fails_the_gate(
    repository, tmp_path, monkeypatch, capsys, code, says
):
    """Complete evidence below one floor fails, whichever floor it is."""
    (repository / "src/parishkit/stewardship/cold.py").write_text(code)
    directory = artifacts(repository, tmp_path, monkeypatch)
    assert ci.combine(repository, directory, tmp_path / "combined.json", 2) == 1
    assert says in capsys.readouterr().out


def test_the_combined_report_is_coverages_own(repository, tmp_path, monkeypatch):
    """combine reads only each file's arcs, without their tests (#3334); its
    report equals the one of coverage's own merge of the same files, a
    measured file with no arc and one that no shard measured included."""
    (repository / "src/parishkit/empty.py").write_text("")
    (repository / "src/parishkit/unmeasured.py").write_text("def f():\n    pass\n")
    nodes = [f"tests/stewardship/database/test_a.py::test_{n}" for n in range(20)]
    directory = artifacts(repository, tmp_path, monkeypatch, nodes=nodes, contexts=True)
    for index, name in ((1, "empty"), (2, "shared")):
        path = directory / str(index) / "coverage.data"
        data = CoverageData(basename=str(path))
        data.read()
        data.purge_files([str(repository / "src/parishkit/unmeasured.py")])
        data.touch_files([str(repository / f"src/parishkit/{name}.py")])
        receipt = json.loads((directory / str(index) / "receipt.json").read_text())
        receipt["data_sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
        (directory / str(index) / "receipt.json").write_text(json.dumps(receipt))
    ci.combine(repository, directory, tmp_path / "combined.json", 2)
    merged = Coverage(
        data_file=str(tmp_path / "merged.data"),
        branch=True,
        source=[str(repository / "src")],
        config_file=False,
    )
    for index in (1, 2):
        data = CoverageData(basename=str(directory / str(index) / "coverage.data"))
        data.read()
        merged.get_data().update(data)
    merged.save()
    merged.json_report(outfile=str(tmp_path / "merged.json"))
    ours, coverages = (
        json.loads((tmp_path / name).read_text())
        for name in ("combined.json", "merged.json")
    )
    assert ours["meta"].pop("timestamp") and coverages["meta"].pop("timestamp")
    assert ours == coverages
    assert len(ours["files"]) == 4


@BOTH_GATES
@pytest.mark.parametrize("count", [3, 4])
@pytest.mark.parametrize("problem", ["missing", "moved", "short"])
def test_the_carriers_must_together_run_every_part(
    repository, tmp_path, monkeypatch, problem, count, measured
):
    """With two carriers or three, each must bring exactly its own parts'
    evidence: a last carrier without them, one of its parts moved to the
    first, or a self-consistent part that ran less than its share all fail
    (#2707, #3856)."""
    directory = artifacts(
        repository, tmp_path, monkeypatch, count=count, measured=measured
    )
    carrier = ci.carriers(count)
    assert carrier == count - 1
    path = directory / f"{carrier}/receipt.json"
    receipt = json.loads(path.read_text())
    if problem == "missing":
        receipt["baseline_sha256"] = []
    elif problem == "moved":
        # Partition one also claims the last carrier's first part.
        moved = ci.baseline_parts(carrier, count)[0]
        write_baseline(directory / "1", parts=[moved])
        path = directory / "1/receipt.json"
        receipt = json.loads(path.read_text())
        receipt["baseline_sha256"] = baseline_digests(
            directory / "1", ci.baseline_parts(1, count) + [moved]
        )
    else:
        last = ci.baseline_parts(carrier, count)[-1]
        share = baseline_partition(BASELINE, last, ci.BASELINE_PARTS)[1:]
        ci.baseline_evidence(directory / str(carrier), last).write_text(
            json.dumps(baseline_receipt(last, ci.BASELINE_PARTS, WHOLE, share, share))
        )
        receipt["baseline_sha256"] = baseline_digests(
            directory / str(carrier), ci.baseline_parts(carrier, count)
        )
    path.write_text(json.dumps(receipt))
    with pytest.raises(ValueError):
        gate(repository, directory, tmp_path / "combined.json", count, measured)


def test_partition_two_cannot_claim_baseline_evidence(
    repository, tmp_path, monkeypatch
):
    """A partition that is no carrier runs no baseline parts."""
    directory = artifacts(repository, tmp_path, monkeypatch)
    path = directory / "2/receipt.json"
    receipt = json.loads(path.read_text())
    receipt["baseline_sha256"] = ["0" * 64] * ci.BASELINE_PARTS
    path.write_text(json.dumps(receipt))
    with pytest.raises(ValueError):
        ci.combine(repository, directory, tmp_path / "combined.json", 2)


def file_of(node):
    """A node ID's test file."""
    return node.split("::", 1)[0]


@pytest.mark.parametrize("parts", [1, 2, 3, 5])
def test_baseline_parts_split_every_test_once_and_evenly(parts):
    """Baseline parts are disjoint, cover the suite, hold whole files (so
    each collects only its own, #2789), are independent of collection order
    and differ by at most one file's estimate, whatever the database hints
    say about tests the baseline only skips."""
    nodes = [f"tests/test_{n % 21}.py::test_{n}" for n in range(101)]
    nodes += [
        "tests/stewardship/database/test_upgrade_parity_postgresql.py::test_slow",
        "tests/stewardship/database/test_x.py::"
        "test_closure_functions_list_every_granted_routine_the_swap_closure_adds",
    ]
    shares = [baseline_partition(nodes, part, parts) for part in range(1, parts + 1)]
    assert sorted(node for share in shares for node in share) == sorted(nodes)
    files = [{file_of(node) for node in share} for share in shares]
    assert sum(map(len, files)) == len(set().union(*files))
    loads = [sum(map(sharding.baseline_seconds, share)) for share in shares]
    heaviest = max(
        sum(sharding.baseline_seconds(node) for node in nodes if file_of(node) == path)
        for path in set().union(*files)
    )
    assert max(loads) - min(loads) <= heaviest
    assert shares == [
        baseline_partition(nodes[::-1], part, parts) for part in range(1, parts + 1)
    ]
    with pytest.raises(ValueError):
        baseline_partition(nodes + nodes[:1], 1, parts)


@pytest.mark.parametrize("parts", [1, 4, 6])
def test_split_baseline_names_each_parts_files_and_tests(parts):
    """The precomputed split gives each part exactly its share's files and
    the summary of its share's tests, and the whole suite's summary; the
    parts' files are disjoint and cover every file once (#2789)."""
    split = split_baseline(BASELINE[::-1], parts)
    assert split["parts"] == parts and split["universe"] == WHOLE
    assert len(split["split"]) == parts
    for index, entry in enumerate(split["split"], 1):
        share = baseline_partition(BASELINE, index, parts)
        assert entry == {
            "files": sorted({file_of(node) for node in share}),
            **node_summary(share),
        }
    files = [name for entry in split["split"] for name in entry["files"]]
    assert sorted(files) == sorted({file_of(node) for node in BASELINE})
    assert split == split_baseline(BASELINE, parts)


@pytest.mark.parametrize("grown", [-60, 0, 60, 120])
def test_baseline_parts_weigh_files_of_slow_cases_by_their_size(grown):
    """Files of many slow cases count at their own rate (#3133), so by the
    seconds measured in #4411's runs of 2026-12-29 and 30 (each file's median
    over its cases, the other files' average) no part takes much more than
    its share or the heaviest file, also after a heavy file grows or shrinks
    by dozens of cases; every test still runs in exactly one part."""
    stewardship = "tests/stewardship/test_"
    measured = {
        # file: (cases, measured seconds per case)
        f"{stewardship}upgrade_script.py": (573 + grown, 1.13),
        f"{stewardship}quality_paths.py": (400, 1.29),
        f"{stewardship}upgrade_host_progress.py": (393, 1.25),
        f"{stewardship}pk_restore.py": (374, 0.9),
        f"{stewardship}runtime_retarget.py": (54, 5.75),
        f"{stewardship}backup.py": (97, 3.18),
        f"{stewardship}ops_scripts.py": (203, 1.45),
        "tests/test_ci_affected.py": (492, 0.23),
    }
    nodes = [
        f"{path}::test_{n}" for path, (size, _) in measured.items() for n in range(size)
    ]
    nodes += [f"tests/test_{n % 1200}.py::test_{n}" for n in range(48000)]
    heaviest = max(size * seconds for size, seconds in measured.values())
    for parts in (3, ci.BASELINE_PARTS):
        shares = [
            baseline_partition(nodes, part, parts) for part in range(1, parts + 1)
        ]
        assert sorted(node for share in shares for node in share) == sorted(nodes)
        loads = [
            sum(measured.get(file_of(node), (0, 0.022))[1] for node in share)
            for share in shares
        ]
        # No part can take less than the file it holds.
        assert max(loads) <= 1.1 * max(heaviest, sum(loads) / parts)


def test_a_baseline_file_rate_yields_to_a_case_hint(monkeypatch):
    """A node costs its own case hint, else its file's rate, else the
    default (#3133)."""
    monkeypatch.setattr(sharding, "BASELINE_CASE_SECONDS", {"test_x[a]": 7})
    monkeypatch.setattr(sharding, "BASELINE_FILE_CASE_SECONDS", {"tests/test_y.py": 2})
    assert sharding.baseline_seconds("tests/test_y.py::test_x[b]") == 2
    assert (
        sharding.baseline_seconds("tests/test_z.py::test_y")
        == sharding.BASELINE_DEFAULT_SECONDS
    )
    assert sharding.baseline_seconds("tests/test_y.py::test_x[a]") == 7


def test_every_baseline_file_rate_names_a_real_test_file():
    """A stale ``BASELINE_FILE_CASE_SECONDS`` path (a renamed or deleted
    file) would silently weigh that file as an ordinary one again (#3133).
    A file split off under a new name is not caught here. A rate near the
    default would be noise, so each is at least twice it."""
    for path, seconds in sharding.BASELINE_FILE_CASE_SECONDS.items():
        assert (ROOT / path).is_file(), path
        assert seconds >= 2 * sharding.BASELINE_DEFAULT_SECONDS, path


def test_split_baseline_refuses_an_empty_part():
    """Fewer files than parts would leave a part with nothing to collect;
    pytest given no files would collect the whole tree, so refuse."""
    nodes = [f"tests/test_{n % 3}.py::test_{n}" for n in range(30)]
    with pytest.raises(ValueError, match="no tests"):
        split_baseline(nodes, 4)
    with pytest.raises(ValueError):
        split_baseline(nodes + nodes[:1], 2)


def test_every_baseline_hint_names_a_real_test():
    """A stale ``BASELINE_CASE_SECONDS`` key (renamed or reparametrized test)
    silently stops balancing, so each key must still name a test function
    and, where it gives one, a parametrize id somewhere in the tests tree.
    """
    sources = [
        path.read_text(encoding="utf-8") for path in (ROOT / "tests").rglob("test_*.py")
    ]
    for key in sharding.BASELINE_CASE_SECONDS:
        name, _, rest = key.partition("[")
        defined = [text for text in sources if f"def {name}(" in text]
        assert defined, f"{key}: no test function named {name}"
        if rest:
            case = rest.rstrip("]")
            assert any(case in text for text in defined), f"{key}: no id {case}"


def parametrize_ids(decorator):
    """The ids one ``@pytest.mark.parametrize`` DECORATOR gives its cases.

    Its literal ``ids=`` list, or else pytest's default id of each literal
    value (a tuple's items joined with "-", a ``pytest.param``'s ``id=``).
    None when the decorator is no parametrize or its ids are not literal,
    such as values built at import time or an ``ids`` callable.
    """
    if not (
        isinstance(decorator, ast.Call)
        and isinstance(decorator.func, ast.Attribute)
        and decorator.func.attr == "parametrize"
    ):
        return None
    keywords = {keyword.arg: keyword.value for keyword in decorator.keywords}
    try:
        if "ids" in keywords:
            return {str(name) for name in ast.literal_eval(keywords["ids"])}
        values = (decorator.args[1:] or [keywords["argvalues"]])[0]
        ids = set()
        for value in values.elts:
            if isinstance(value, ast.Call):  # pytest.param(..., id=...)
                named = {keyword.arg: keyword.value for keyword in value.keywords}
                parts = [named["id"]] if "id" in named else value.args
                ids.add("-".join(str(ast.literal_eval(part)) for part in parts))
            else:
                item = ast.literal_eval(value)
                ids.add("-".join(map(str, item if type(item) is tuple else [item])))
        return ids
    except (AttributeError, IndexError, KeyError, TypeError, ValueError):
        return None


def case_ids(text, name):
    """The case ids of TEXT's test function NAME, or None if unknowable.

    Stacked parametrize decorators join their ids nearest-the-def first, as
    pytest does. An absent function has none. A function with no visible
    parametrize decorator (its cases may come from fixture params or a mark
    kept in a variable) or one with non-literal ids (see parametrize_ids)
    gives None.
    """
    for node in ast.walk(ast.parse(text)):
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and (
            node.name == name
        ):
            marks = [d for d in node.decorator_list if "parametrize" in ast.unparse(d)]
            ids = None
            for found in map(parametrize_ids, reversed(marks)):
                if found is None:
                    return None
                ids = (
                    found if ids is None else {"-".join(i) for i in product(ids, found)}
                )
            return ids
    return set()


CASE_SOURCE = """\
@pytest.mark.parametrize("a", [False, True])
@pytest.mark.parametrize("b", ["x", -1, None])
def test_stack(a, b): pass

@pytest.mark.parametrize("a,b", [(1, "q"), pytest.param(2, "r", id="named")])
def test_tuple(a, b): pass

@pytest.mark.parametrize("a", [False, True], ids=["off", "on"])
def test_ids(a): pass

@pytest.mark.parametrize("a", VALUES)
def test_variable(a): pass

def test_plain(): pass
"""


@pytest.mark.parametrize(
    "name, ids",
    [
        ("test_stack", {f"{b}-{a}" for b in ("x", -1, None) for a in (False, True)}),
        ("test_tuple", {"1-q", "named"}),
        ("test_ids", {"off", "on"}),
        ("test_variable", None),
        ("test_plain", None),
        ("test_gone", set()),
    ],
)
def test_case_ids_match_pytest_collection(name, ids):
    """case_ids gives the ids pytest collects for literal parametrizations
    (as checked against a real collection of CASE_SOURCE), None when they
    cannot be read statically, and none for an absent function (#2837)."""
    assert case_ids(CASE_SOURCE, name) == ids


def test_every_database_hint_names_a_real_test():
    """A stale ``SLOW_TEST_SECONDS``, ``CASE_SECONDS`` or ``MODULE_SECONDS``
    key (a renamed, removed or reparametrized test or module) silently drops
    its test to DEFAULT_SECONDS and unbalances the partitions (#2837).

    A static scan of the database tests, with no collection or PostgreSQL,
    checks that each test key names a test function there, each module key
    a test module there that still has a test, and each case key an id of a
    parametrized function there. A regular expression finds the same test
    functions as an ast walk of these files, in a twentieth of the time;
    only the few modules defining a case key's function are parsed. A case
    key needs its "[id]": an unparametrized test's hint belongs in
    SLOW_TEST_SECONDS. A function whose ids case_ids cannot read statically
    passes when the id appears in its module.
    """
    tests = {}
    for path in (ROOT / ci.DATABASE_TESTS).rglob("test_*.py"):
        text = path.read_text(encoding="utf-8")
        functions = re.findall(r"^\s*(?:async\s+)?def\s+(test\w*)", text, re.M)
        tests[path] = (text, set(functions))
    modules = {path.name for path, (_, functions) in tests.items() if functions}
    names = set().union(*(functions for _, functions in tests.values()))
    stale = [("MODULE", key) for key in sharding.MODULE_SECONDS if key not in modules]
    stale += [("SLOW", key) for key in sharding.SLOW_TEST_SECONDS if key not in names]
    for key in sharding.CASE_SECONDS:
        name, _, rest = key.partition("[")
        case = rest.removesuffix("]")
        found = False
        for text, functions in tests.values():
            if case and name in functions:
                ids = case_ids(text, name)
                found = found or (case in text if ids is None else case in ids)
        if not found:
            stale.append(("CASE", key))
    assert stale == []


def affinity_load(share):
    """A part's estimated seconds: its nodes' hints plus, once, the shared
    setup of each BASELINE_AFFINITY group it holds a node of."""
    names = {
        sharding.affinity_group(node, sharding.BASELINE_AFFINITY) for node in share
    } - {None}
    return sum(map(sharding.baseline_seconds, share)) + sum(
        sharding.BASELINE_AFFINITY[name][0] for name in names
    )


def test_baseline_parts_balance_the_slow_baseline_cases():
    """The files of the slowest baseline cases land in different parts, each
    affinity group's tests share one part, and the ordinary files fill the
    others up to the same estimated seconds, within one ordinary file
    (#2508, #2789, #2801)."""
    slow = [
        "tests/stewardship/test_quality_select.py::"
        "test_real_suite_import_graph_traces_shared_test_helpers",
        "tests/test_import_boundary.py::"
        "test_no_product_imports_another_and_shared_code_imports_neither",
    ]
    build = "tests/stewardship/test_build.py::"
    scan = [f"{build}test_reach_check_refuses_injected_uses[overlay{n}]" for n in "01"]
    scan.append(f"{build}test_image_lock_covers_every_import_of_the_shipped_package")
    sources = [f"tests/stewardship/test_task_creators.py::test_{n}" for n in "ab"]
    ordinary = [f"tests/test_{n % 400}.py::test_{n}" for n in range(8000)]
    ordinary.append(f"{build}test_ci_runs_real_broker_acl_tests")
    nodes = slow + scan + sources + ordinary
    shares = [baseline_partition(nodes, part, 4) for part in range(1, 5)]
    assert sorted(node for share in shares for node in share) == sorted(nodes)
    placed = sorted(sum(node in share for node in slow) for share in shares)
    assert placed == [0, 0, 1, 1]
    for group in (scan, sources):
        assert sum(set(group) <= set(share) for share in shares) == 1
    # Another test_build.py test shares no scan, so it is no group's member
    # (though, as parts hold whole files, it lands in the scan's part).
    assert sharding.affinity_group(ordinary[-1], sharding.BASELINE_AFFINITY) is None
    loads = [affinity_load(share) for share in shares]
    assert max(loads) - min(loads) <= 20 * sharding.BASELINE_DEFAULT_SECONDS
    assert len(shares[0]) < len(shares[1]) < len(shares[2])


@pytest.mark.parametrize("parts", [2, 3, 4, 5])
def test_baseline_affinity_groups_stay_together_and_balanced(monkeypatch, parts):
    """A group's tests (whole modules, or every parametrization of one
    function) land in one part, weighed with their setup once, even when
    the group spans files; parts still hold whole files (#2789), so a
    function's sibling tests land with it but are no group's members; the
    split still covers every node once, independent of collection order,
    and balances to within one ordinary file (#2801)."""
    monkeypatch.setattr(sharding, "BASELINE_CASE_SECONDS", {"test_heavy": 7})
    monkeypatch.setattr(
        sharding,
        "BASELINE_AFFINITY",
        {
            "modules": (20, ("tests/test_mod.py", "tests/test_mod2.py")),
            "function": (30, ("tests/test_fn.py::test_scan",)),
        },
    )
    module = [f"tests/test_mod.py::test_{n}" for n in range(40)]
    module.append("tests/test_mod.py::test_heavy")
    module += [f"tests/test_mod2.py::test_{n}" for n in range(10)]
    function = [f"tests/test_fn.py::test_scan[{n}]" for n in range(25)]
    function.append("tests/test_fn.py::test_scan")
    siblings = [f"tests/test_fn.py::test_scanner_{n}" for n in range(40)]
    ordinary = [f"tests/test_{n % 600}.py::test_{n}" for n in range(6000)]
    nodes = module + function + siblings + ordinary
    shares = [baseline_partition(nodes, part, parts) for part in range(1, parts + 1)]
    assert sorted(node for share in shares for node in share) == sorted(nodes)
    for group in (module, function + siblings):
        assert sum(set(group) <= set(share) for share in shares) == 1
    assert {
        sharding.affinity_group(node, sharding.BASELINE_AFFINITY) for node in siblings
    } == {None}
    loads = [affinity_load(share) for share in shares]
    assert max(loads) - min(loads) <= 10 * sharding.BASELINE_DEFAULT_SECONDS
    assert shares == [
        baseline_partition(nodes[::-1], part, parts) for part in range(1, parts + 1)
    ]


def test_baseline_affinity_ignores_members_that_match_nothing(monkeypatch):
    """A member that names no collected test is ignored, and a group with no
    collected member adds no setup, so the split is the plain one; a group
    with only some members collected still keeps those together."""
    nodes = [f"tests/test_{n % 7}.py::test_{n}" for n in range(500)]
    nodes += [f"tests/test_real.py::test_{n}" for n in range(30)]
    monkeypatch.setattr(sharding, "BASELINE_AFFINITY", {})
    plain = [baseline_partition(nodes, part, 4) for part in range(1, 5)]
    monkeypatch.setattr(
        sharding,
        "BASELINE_AFFINITY",
        {"gone": (500, ("tests/test_gone.py", "tests/test_0.py::test_gone"))},
    )
    assert [baseline_partition(nodes, part, 4) for part in range(1, 5)] == plain
    monkeypatch.setattr(
        sharding,
        "BASELINE_AFFINITY",
        {"partly": (5, ("tests/test_gone.py", "tests/test_real.py"))},
    )
    shares = [baseline_partition(nodes, part, 4) for part in range(1, 5)]
    assert sorted(node for share in shares for node in share) == sorted(nodes)
    real = {node for node in nodes if node.startswith("tests/test_real.py::")}
    assert sum(real <= set(share) for share in shares) == 1
    with pytest.raises(ValueError):
        baseline_partition([*nodes, "tests/test_real.py::test_0"], 1, 4)
    # Parts hold whole files, so two groups cannot share one (#2789).
    monkeypatch.setattr(
        sharding,
        "BASELINE_AFFINITY",
        {
            "a": (5, ("tests/test_real.py::test_1",)),
            "b": (5, ("tests/test_real.py::test_2",)),
        },
    )
    with pytest.raises(ValueError, match="share a test file"):
        baseline_partition(nodes, 1, 4)


def test_every_baseline_affinity_member_names_a_real_test():
    """A stale BASELINE_AFFINITY member (a moved module or renamed test)
    would silently stop keeping its group together, so each must name a
    test module, and where it gives one, a module-level test function in
    that module. No test may sit in two groups, where the first would
    silently win: no member repeats, and no function's module is a member.
    Parts hold whole files (#2789), so no test file may serve two groups."""
    members = [
        member for _, names in sharding.BASELINE_AFFINITY.values() for member in names
    ]
    assert members and len(members) == len(set(members))
    files = [
        {member.split("::", 1)[0] for member in names}
        for _, names in sharding.BASELINE_AFFINITY.values()
    ]
    assert sum(map(len, files)) == len(set().union(*files))
    for member in members:
        path, _, function = member.partition("::")
        assert path.startswith("tests/") and (ROOT / path).is_file(), member
        if function:
            assert path not in members, member
            lines = (ROOT / path).read_text(encoding="utf-8").splitlines()
            assert any(
                line.startswith((f"def {function}(", f"async def {function}("))
                for line in lines
            ), member


@pytest.mark.parametrize("count", [2, 8, 29, 35])
def test_snapshot_groups_stay_together_and_balanced(monkeypatch, count):
    """Each SNAPSHOT_AFFINITY group's collected tests (whole modules, or
    every parametrization of one function) land in one partition, so its
    snapshot builds there once; a function member wins over another group's
    module, and does not catch a sibling whose name it prefixes; the split
    still covers every node once, independent of collection order, and
    balances to within the heaviest unit, its build counted once (#2742)."""
    monkeypatch.setattr(sharding, "SLOW_TEST_SECONDS", {})
    monkeypatch.setattr(sharding, "MODULE_SECONDS", {"test_mod.py": 4})
    database = "tests/stewardship/database/"
    modules = (f"{database}test_mod.py", f"{database}test_mod2.py")
    monkeypatch.setattr(
        sharding,
        "SNAPSHOT_AFFINITY",
        {
            "modules": (30, (*modules, f"{database}test_fn.py")),
            "function": (20, (f"{database}test_fn.py::test_scan",)),
        },
    )
    module = [f"{database}test_mod.py::test_{n}" for n in range(40)]
    module += [f"{database}test_mod2.py::test_{n}" for n in range(10)]
    module += [f"{database}test_fn.py::test_scanner_{n}" for n in range(40)]
    function = [f"{database}test_fn.py::test_scan[{n}]" for n in range(25)]
    ordinary = [f"{database}test_{n % 300}.py::test_{n}" for n in range(3000)]
    nodes = module + function + ordinary
    shares = [partition(nodes, index, count) for index in range(1, count + 1)]
    assert sorted(node for share in shares for node in share) == sorted(nodes)
    for group, name in ((module, "modules"), (function, "function")):
        assert sum(set(group) <= set(share) for share in shares) == 1
        assert {
            sharding.affinity_group(n, sharding.SNAPSHOT_AFFINITY) for n in group
        } == {name}

    def load(share):
        """A partition's estimate: its nodes, and each group's build once."""
        names = {sharding.affinity_group(n, sharding.SNAPSHOT_AFFINITY) for n in share}
        return sum(map(sharding.estimated_seconds, share)) + sum(
            sharding.SNAPSHOT_AFFINITY[name][0] for name in names - {None}
        )

    loads = [load(share) for share in shares]
    light = sharding.carriers(count)
    heaviest = 30 + 4 * 40 + 3 * 10 + 3 * 40
    assert max(loads[light:]) - min(loads[light:]) <= heaviest
    assert shares == [partition(nodes[::-1], i, count) for i in range(1, count + 1)]
    # With no groups the same nodes deal out one by one, as before #2742.
    plain = [partition(nodes, i, count, affinity={}) for i in range(1, count + 1)]
    assert sum(set(module) <= set(share) for share in plain) == 0


def test_snapshot_groups_leave_the_baseline_split_alone(monkeypatch):
    """The baseline collects the database tests only to skip them, and
    deals whole files, so SNAPSHOT_AFFINITY must not group its files."""
    members = [
        member for _, names in sharding.SNAPSHOT_AFFINITY.values() for member in names
    ]
    nodes = [f"{member}::test_{n}" for member in members for n in range(3)]
    nodes += [f"tests/test_{n % 40}.py::test_{n}" for n in range(400)]
    real = [baseline_partition(nodes, part, 6) for part in range(1, 7)]
    monkeypatch.setattr(sharding, "SNAPSHOT_AFFINITY", {})
    assert real == [baseline_partition(nodes, part, 6) for part in range(1, 7)]


# Database modules that use db_snapshots but never restore a chain's
# snapshot, so SNAPSHOT_AFFINITY leaves them out (#2742).
NEVER_RESTORE = {
    # Patches the go-live preview's pages before ready_cleanup.
    "test_admin_generic_guard_postgresql.py",
    # Its confirmed campaign starts two days ago, which is not snapshotted.
    "test_confirmation_load_postgresql.py",
    # delivery_scheduled patches the chain's pinned inputs.
    "test_delivery_workgroup_recovery_postgresql.py",
}


def test_every_snapshot_affinity_member_names_a_real_snapshot_user():
    """A stale SNAPSHOT_AFFINITY member (a moved or renamed module or test,
    or one that no longer uses a chain) would silently stop keeping its
    group together, so each must name a database test module that uses
    ``db_snapshots`` and one of the chain's fixtures and, where it gives
    one, a module-level test function in it. No member repeats, and no
    group names both a module and a function in it. And a module
    that starts using ``db_snapshots`` must join a group or NEVER_RESTORE,
    or its snapshot would build in every partition again (#2742)."""
    groups = sharding.SNAPSHOT_AFFINITY.values()
    members = [member for _, names in groups for member in names]
    assert members and len(members) == len(set(members))
    for _, names in groups:
        modules = {name for name in names if "::" not in name}
        functions = {name.split("::")[0] for name in names if "::" in name}
        assert not functions & modules, names
    for member in members:
        path, _, function = member.partition("::")
        assert path.startswith(f"{ci.DATABASE_TESTS}/test_"), member
        assert (ROOT / path).is_file(), member
        text = (ROOT / path).read_text(encoding="utf-8")
        assert "db_snapshots" in text, member
        chain = ("ready_cleanup", "ready_links", "scheduled", "confirmed(")
        assert any(word in text for word in chain), member
        if function:
            assert re.search(rf"^(async )?def {function}\(", text, re.M), member
    grouped = {member.split("::")[0].rsplit("/", 1)[-1] for member in members}
    users = {
        path.name
        for path in (ROOT / ci.DATABASE_TESTS).glob("test_*.py")
        if "db_snapshots" in path.read_text(encoding="utf-8")
    }
    assert users - grouped == NEVER_RESTORE
    assert not grouped & NEVER_RESTORE


def test_nodes_digest_is_order_free_and_unambiguous():
    """The digest names a set of node IDs, however long or ordered."""
    long = "tests/a.py::test[" + "x" * 1_000_000 + "]"
    assert nodes_digest(["b", long]) == nodes_digest([long, "b"])
    assert nodes_digest(["ab", "c"]) != nodes_digest(["a", "bc"])
    assert nodes_digest([]) != nodes_digest([""])


@pytest.mark.parametrize(
    "problem",
    [
        "missing",
        "duplicate",
        "stale",
        "data",
        "tests",
        "selection",
        "universe",
        "count",
        "schema",
        "outside",
        "report_exists",
        "baseline",
        "extra",
        "unfinished",
        "subset",
    ],
)
def test_incomplete_evidence_fails(repository, tmp_path, monkeypatch, problem):
    """Reject incomplete/mismatched execution, source or raw coverage artifacts."""
    refuse_evidence(repository, tmp_path, monkeypatch, problem, measured=True)


@pytest.mark.parametrize(
    "problem",
    [
        "missing",
        "duplicate",
        "stale",
        "data",
        "tests",
        "selection",
        "universe",
        "count",
        "schema",
        "baseline",
        "extra",
        "unfinished",
        "subset",
    ],
)
def test_a_pull_requests_incomplete_evidence_fails(
    repository, tmp_path, monkeypatch, problem
):
    """The same without coverage (#4088), but for what only coverage records:
    the paths of the measured sources ("outside") and its report."""
    refuse_evidence(repository, tmp_path, monkeypatch, problem, measured=False)


def refuse_evidence(repository, tmp_path, monkeypatch, problem, measured):
    """Spoil complete evidence in one way and require the gate to refuse it."""
    directory = artifacts(repository, tmp_path, monkeypatch, measured=measured)
    path = directory / "2/receipt.json"
    receipt = json.loads(path.read_text())
    report = tmp_path / "combined.json"
    if problem == "missing":
        path.unlink()
    elif problem == "duplicate":
        receipt["index"] = 1
    elif problem == "stale":
        (repository / "src/parishkit/shared.py").write_text("answer = 3\n")
    elif problem == "data" and measured:
        (directory / "2/coverage.data").write_bytes(b"invalid")
    elif problem == "data":
        # An unmeasured partition that names coverage data contradicts itself.
        receipt["data_sha256"] = "0" * 64
    elif problem == "extra":
        # One partition's evidence twice, under another name.
        shutil.copytree(directory / "2", directory / "3")
    elif problem == "tests":
        (directory / "2/tests.json").write_text("{}")
    elif problem in {"selection", "universe", "unfinished", "subset"}:
        tests = directory / "2/tests.json"
        evidence = json.loads(tests.read_text())
        if problem == "subset":
            evidence["subset"] = evidence["universe"]
        else:
            kind = {"selection": "selected", "unfinished": "completed"}
            evidence[kind.get(problem, problem)].pop()
        tests.write_text(json.dumps(evidence))
        receipt["tests_sha256"] = hashlib.sha256(tests.read_bytes()).hexdigest()
    elif problem in {"count", "schema"}:
        receipt[problem] = 99
    elif problem == "outside":
        receipt["root"] = str(repository / "wrong")
    elif problem == "report_exists":
        report.write_text("old report")
    elif problem == "baseline":
        receipt["baseline"] = True
    if problem != "missing":
        path.write_text(json.dumps(receipt))
    with pytest.raises(ValueError):
        gate(repository, directory, report, 2, measured)


# Shard one of eight's baseline parts and their run_child phases, such as
# "baseline 1/9"; the other carriers, shards two and three, run the rest.
ONE_OF_EIGHT = ci.baseline_parts(1, 8)
PARTS = [ci.baseline_label(part) for part in ONE_OF_EIGHT]


def child_call(run, phase):
    """The one stand-in ``run_child`` call for ``phase`` (a baseline part or
    database).

    Shard one starts all its children at once, so call order is not fixed.
    """
    (call,) = [call for call in run.call_args_list if call.kwargs["phase"] == phase]
    return call


@pytest.mark.parametrize(
    "baseline,database", [(1, 0), (0, 1), (0, 5), (-11, 0), (0, -11)]
)
def test_failed_shard_never_publishes_receipt(
    repository, tmp_path, monkeypatch, capsys, baseline, database
):
    """A passing baseline cannot mask failed, empty or crashed database
    execution, nor the reverse, though both always run, each to its own
    deadline (#1200)."""
    # Only the shard's last baseline part fails; the others pass.
    last = PARTS[-1]
    run = Mock(
        side_effect=lambda command, **kwargs: subprocess.CompletedProcess(
            command,
            database
            if kwargs["phase"] == "database"
            else baseline
            if kwargs["phase"] == last
            else 0,
        )
    )
    monkeypatch.setattr(ci, "run_child", run)
    output = tmp_path / "shard"
    failed = baseline or database
    # A signalled child is a named, shell-safe failure at both call sites.
    assert ci.run_shard(repository, output, 1, 8) == (1 if failed < 0 else failed)
    assert ("SIGSEGV" in capsys.readouterr().err) is (failed < 0)
    assert not (output / "receipt.json").exists()
    # Counted from call_args_list: shard one calls run_child from several
    # threads, and Python 3.12's Mock.call_count += 1 can lose an update.
    assert len(run.call_args_list) == 1 + len(PARTS)
    command = child_call(run, "database").args[0]
    assert "--require-postgresql-tests" in command
    assert "--ci-shard=1/8" in command
    assert "--require-no-skips" in command
    for phase in ("database", *PARTS):
        call = child_call(run, phase)
        assert not any(argument == "--cov-append" for argument in call.args[0])
        # The safe per-test dump, never faulthandler's watchdog (#2688).
        assert f"--ci-stack-dump={ci.STACK_DUMP_SECONDS}" in call.args[0]
        assert not any("faulthandler_timeout" in arg for arg in call.args[0])
        assert call.kwargs["timeout"] == ci.SHARD_TIMEOUT


def test_stack_dump_keeps_headroom_from_slow_tests_and_the_deadline():
    """A dump near a slow legitimate test kills passing shards; one near the
    deadline rarely fires before it. Every hint map counts, because an exact
    case hint overrides its test's, and so do the baseline parts' hints: their
    children share the threshold, and a 155 s baseline case crossed it on a
    loaded runner (#2675). Hints come from completed runs, so this is a floor
    on real durations, not a measured ceiling."""
    slowest = max(
        *sharding.SLOW_TEST_SECONDS.values(),
        *sharding.CASE_SECONDS.values(),
        *sharding.MODULE_SECONDS.values(),
        *sharding.BASELINE_CASE_SECONDS.values(),
        *sharding.BASELINE_FILE_CASE_SECONDS.values(),
    )
    assert 2 * slowest <= ci.STACK_DUMP_SECONDS <= ci.SHARD_TIMEOUT // 2, (
        f"slowest hint {slowest}s needs STACK_DUMP_SECONDS reconsidered"
    )


@pytest.mark.parametrize(
    ("code", "status", "named"),
    [(-11, 1, "SIGSEGV"), (-9, 1, "SIGKILL"), (-250, 1, "signal 250"), (2, 2, "")],
)
def test_fatal_child_signal_is_named_not_an_opaque_status(capsys, code, status, named):
    """A crashed stack dump must read as a crash, not as unexplained exit 245."""
    assert ci.child_status(subprocess.CompletedProcess([], code)) == status
    message = capsys.readouterr().err
    assert (named in message and "hang diagnostic" in message) if named else not message


# Stand-in children by fake PID, for the ``stops`` fixture's stubbed signals.
FAKES = {}
# Fake PIDs lie far above any system's PID limit, so a signal that somehow
# escaped the stubs could reach no process.
PIDS = itertools.count(999_000_000)


@pytest.fixture
def stops(monkeypatch):
    """Stub every signal and grace in quality_process (PS-R-017).

    ``os.kill`` and ``os.killpg`` deliver to the stand-in child with that PID
    (its ``deliver``) instead of the kernel; any other PID fails the test. A
    grace returns at once, saying whether the stand-in has exited.
    """
    FAKES.clear()

    def sender(kind):
        """Deliver a leader (``kill``) or group (``killpg``) signal."""

        def send(pid, number):
            assert pid in FAKES, f"signalled a PID no stand-in child has: {pid}"
            FAKES[pid].deliver(kind, number)

        return send

    def exited(process, seconds):
        """Record the grace in whole seconds; end it at once."""
        process.graces.append(round(seconds))
        return process.exited

    monkeypatch.setattr(ci.quality_process.os, "kill", sender("leader"))
    monkeypatch.setattr(ci.quality_process.os, "killpg", sender("group"))
    monkeypatch.setattr(ci.quality_process, "leader_exited", exited)
    yield FAKES
    FAKES.clear()


class FakeChild:
    """A stand-in ``Popen`` that the ``stops`` fixture can signal.

    ``signals`` lists each ``(kind, number)`` delivered, kind "leader" or
    "group"; KILL or a signal in ``ends_on`` makes it exit, unreaped until
    waited for.
    """

    ends_on = ()

    def __init__(self):
        self.pid = next(PIDS)
        FAKES[self.pid] = self
        self.returncode = None
        self.signals, self.graces = [], []
        self.exited = False

    def deliver(self, kind, number):
        """Record a signal; exit on KILL or on one in ``ends_on``."""
        self.signals.append((kind, number))
        if number == ci.signal.SIGKILL or number in self.ends_on:
            self.exited = True


class HungChild(FakeChild):
    """Stand in for a shard child that outlives its deadline.

    Every wait times out until the child gets one of the signals in
    ``ends_on``: by default SIGABRT, as a pytest child that has dumped its
    stacks on STACK_DUMP_SIGNAL and then aborts. KILL always ends it.
    """

    def __init__(self, command, *, ends_on=(ci.signal.SIGABRT,), **options):
        super().__init__()
        self.command, self.ends_on, self.options = command, ends_on, options
        self.waits = []
        # A relayed child's output pipe; this one has nothing to say.
        self.stdout = io.BytesIO()

    def wait(self, timeout=None):
        """Time out until a signal that ends the child arrives; then reap."""
        self.waits.append(timeout)
        if not self.exited:
            raise subprocess.TimeoutExpired(self.command, timeout)
        self.returncode = -6
        return -6


LEADER, GROUP = "leader", "group"


@pytest.mark.parametrize(
    ("ends_on", "expected", "graces"),
    [
        # The usual case: the safe dump, then SIGABRT ends the child.
        (
            (ci.signal.SIGABRT,),
            [(LEADER, ci.STACK_DUMP_SIGNAL), (LEADER, ci.signal.SIGABRT)],
            [ci.STACK_DUMP_GRACE_SECONDS, ci.ABORT_GRACE_SECONDS],
        ),
        # A child that ends on the dump signal itself is not signalled again.
        (
            (ci.STACK_DUMP_SIGNAL,),
            [(LEADER, ci.STACK_DUMP_SIGNAL)],
            [ci.STACK_DUMP_GRACE_SECONDS],
        ),
        # A child that survives both is killed outright.
        (
            (),
            [(LEADER, ci.STACK_DUMP_SIGNAL), (LEADER, ci.signal.SIGABRT)],
            [ci.STACK_DUMP_GRACE_SECONDS, ci.ABORT_GRACE_SECONDS],
        ),
    ],
)
def test_timed_out_child_dumps_stacks_then_says_what_was_stopped(
    monkeypatch, capsys, stops, ends_on, expected, graces
):
    """A late child, in a session of its own, gets STACK_DUMP_SIGNAL (the safe
    dump, #2688), then after its grace SIGABRT, both to it alone; then, once
    it has exited or that grace is over, KILL to its whole group while it is
    still unreaped, so servers its tests started end too (#2671 I1); then it
    is reaped. The log names the phase, the limit and the elapsed time
    (#961)."""
    children = []

    def launch(command, **options):
        """Create one hung child."""
        children.append(HungChild(command, ends_on=ends_on, **options))
        return children[-1]

    monkeypatch.setattr(ci.subprocess, "Popen", launch)
    with pytest.raises(subprocess.TimeoutExpired):
        ci.run_child(["pytest"], phase="database", timeout=600)
    assert len(children) == 1
    child = children[0]
    assert child.options["start_new_session"] is True
    assert child.signals == [*expected, (GROUP, ci.signal.SIGKILL)]
    assert child.graces == graces
    assert child.waits == [600, ci.quality_process.KILL_WAIT_SECONDS]
    assert child.returncode is not None
    message = capsys.readouterr().err
    assert "CI shard timeout" in message and "database pytest run" in message
    assert "limit 600s" in message and "after " in message


class InterruptedChild(HungChild):
    """A shard child whose first wait is interrupted, as by Ctrl-C."""

    def wait(self, timeout=None):
        """Raise KeyboardInterrupt while waiting out the deadline."""
        if not self.waits:
            self.waits.append(timeout)
            raise KeyboardInterrupt
        return super().wait(timeout)


@pytest.mark.parametrize("ends_on", [(ci.signal.SIGTERM,), ()])
def test_interrupted_child_is_stopped_as_a_group(monkeypatch, stops, ends_on):
    """An interrupt while waiting stops the child's whole group: TERM, a
    grace, KILL while it is unreaped, then a bounded reap (PS-R-013)."""
    children = []

    def launch(command, **options):
        """Create one child whose wait is interrupted."""
        children.append(InterruptedChild(command, ends_on=ends_on, **options))
        return children[-1]

    monkeypatch.setattr(ci.subprocess, "Popen", launch)
    with pytest.raises(KeyboardInterrupt):
        ci.run_child(["pytest"], phase="database", timeout=600)
    child = children[0]
    assert child.signals == [(GROUP, ci.signal.SIGTERM), (GROUP, ci.signal.SIGKILL)]
    assert child.graces == [ci.quality_process.GRACE_SECONDS]
    assert child.returncode is not None


# A late child whose safe dump never runs: it ignores STACK_DUMP_SIGNAL, as a
# main thread stuck in C would never run the handler. faulthandler's SIGABRT
# dump is then the fallback.
STUCK_CHILD = (
    "import signal, time\n"
    "signal.signal(signal.SIGUSR1, signal.SIG_IGN)\n"
    "def stuck_here():\n"
    "    time.sleep(60)\n"
    "stuck_here()"
)


def test_timed_out_child_writes_its_stacks(tmp_path, monkeypatch):
    """A real late interpreter with faulthandler enabled, as pytest enables it,
    whose safe dump never ran, still writes the stack of the code it was stuck
    in before it dies. Signals a real child: container or Linux CI only."""
    monkeypatch.setattr(ci, "STACK_DUMP_GRACE_SECONDS", 0.5)
    log = tmp_path / "child.log"
    with log.open("wb") as stream, pytest.raises(subprocess.TimeoutExpired):
        ci.run_child(
            [sys.executable, "-X", "faulthandler", "-c", STUCK_CHILD],
            phase="baseline",
            timeout=1,
            stdout=stream,
            stderr=subprocess.STDOUT,
        )
    dump = log.read_text()
    assert "Fatal Python error: Aborted" in dump and "stuck_here" in dump


def test_relayed_child_lines_are_whole_and_tagged(capsys):
    """Children running at once are relayed whole line by line, so a partial
    progress line from one is never spliced into another's (#1200)."""
    result = ci.run_child(
        [
            sys.executable,
            "-c",
            "import sys, time\n"
            "sys.stdout.write('tests/a.py ..'); sys.stdout.flush(); time.sleep(0.2)\n"
            "print('.. [100%]', flush=True); print('error line', file=sys.stderr)",
        ],
        phase="baseline",
        timeout=60,
        prefix="[baseline] ",
        lock=ci.threading.Lock(),
    )
    assert result.returncode == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines == ["[baseline] tests/a.py .... [100%]", "[baseline] error line"]


def test_relayed_timed_out_child_still_shows_its_stacks(capsys, monkeypatch):
    """A relayed late child's stack dump reaches the log before the timeout
    message names the phase, the limit and the elapsed time. Signals a real
    child: container or Linux CI only."""
    monkeypatch.setattr(ci, "STACK_DUMP_GRACE_SECONDS", 0.5)
    with pytest.raises(subprocess.TimeoutExpired):
        ci.run_child(
            [sys.executable, "-X", "faulthandler", "-c", STUCK_CHILD],
            phase="baseline",
            timeout=1,
            prefix="[baseline] ",
            lock=ci.threading.Lock(),
        )
    captured = capsys.readouterr()
    assert "[baseline] Fatal Python error: Aborted" in captured.out
    assert "stuck_here" in captured.out
    assert "stopped the baseline pytest run" in captured.err
    assert "limit 1s" in captured.err


class PluginConfig:
    """Stand in for the pytest config ``quality_pytest.pytest_configure`` reads.

    ``options`` maps option names (``--ci-stack-dump``) to values; every
    other option is unset. Registered plugins land in ``registered``.
    """

    def __init__(self, **options):
        self.options, self.registered = options, {}
        self.pluginmanager = self

    def addinivalue_line(self, name, line):
        """Accept the marker registration."""

    def getoption(self, name):
        """Return an option's value, or None when it was not given."""
        return self.options.get(name)

    def register(self, plugin, name):
        """Record a plugin the configure hook registers."""
        self.registered[name] = plugin


def stub_signal(monkeypatch):
    """Record ``signal.signal`` calls instead of installing real handlers."""
    calls = []

    def install(number, handler):
        """Record the call; the previous handler is a marker."""
        calls.append((number, handler))
        return "previous"

    monkeypatch.setattr(qp.signal, "signal", install)
    return calls


def test_stack_dump_option_installs_the_safe_handler(monkeypatch):
    """``--ci-stack-dump`` registers StackDump, which installs a Python-level
    STACK_DUMP_SIGNAL handler (not faulthandler.register's C one) and puts
    the previous handler back when the session ends (#2688)."""
    calls = stub_signal(monkeypatch)
    config = PluginConfig(**{"--ci-stack-dump": 300.0})
    qp.pytest_configure(config)
    plugin = config.registered["stewardship-stack-dump"]
    assert isinstance(plugin, qp.StackDump) and plugin.seconds == 300
    assert calls == [(qp.signal.SIGUSR1, plugin.on_signal)]
    plugin.pytest_unconfigure(config)
    assert calls[-1] == (qp.signal.SIGUSR1, "previous")
    # Without the option nothing is installed; a non-positive limit is refused.
    qp.pytest_configure(PluginConfig())
    assert len(calls) == 2
    for seconds in (0.0, -1.0):
        with pytest.raises(pytest.UsageError):
            qp.pytest_configure(PluginConfig(**{"--ci-stack-dump": seconds}))
    assert len(calls) == 2


class Timer:
    """Stand in for ``threading.Timer``: record arming and cancelling."""

    made = []

    def __init__(self, interval, function, args):
        self.interval, self.function, self.args = interval, function, args
        self.daemon = self.started = self.cancelled = self.joined = False
        Timer.made.append(self)

    def start(self):
        """Record the start, and whether the thread was a daemon by then."""
        self.started = self.daemon

    def cancel(self):
        """Record the cancel."""
        self.cancelled = True

    def join(self):
        """Record the join; it must come after the cancel."""
        self.joined = self.cancelled


@pytest.mark.parametrize("fails", [False, True])
def test_stack_dump_timer_spans_each_test(monkeypatch, fails):
    """Each test's protocol (setup, call and teardown) runs under a daemon
    timer that would dump, naming the test, after the limit; it is
    cancelled when the test ends, pass or fail."""
    stub_signal(monkeypatch)
    monkeypatch.setattr(qp.threading, "Timer", Timer)
    monkeypatch.setattr(Timer, "made", [])
    plugin = qp.StackDump(300)
    try:
        item = Mock(nodeid="tests/a.py::test_slow")
        protocol = plugin.pytest_runtest_protocol(item)
        next(protocol)
        (timer,) = Timer.made
        assert timer.started and not timer.cancelled
        assert timer.interval == 300 and timer.function == plugin.dump
        assert "Timeout (0:05:00)! tests/a.py::test_slow" in timer.args[0]
        with pytest.raises(RuntimeError if fails else StopIteration):
            if fails:
                protocol.throw(RuntimeError("test failed"))
            protocol.send(True)
        assert timer.cancelled and timer.joined
    finally:
        plugin.pytest_unconfigure(None)


def parked(event):
    """Wait in a recognizable frame until ``event`` is set."""
    event.wait(timeout=60)


def test_stack_dump_writes_every_thread(monkeypatch, tmp_path):
    """The dump, called from Python with the GIL held, writes its header and
    every thread's stack: the caller's and a parked thread's."""
    stub_signal(monkeypatch)
    plugin = qp.StackDump(300)
    os.close(plugin.fd)
    log = tmp_path / "dump.log"
    release = threading.Event()
    thread = threading.Thread(target=parked, args=(release,), daemon=True)
    with log.open("wb") as stream:
        plugin.fd = stream.fileno()
        thread.start()
        try:
            plugin.dump("HEADER LINE")
        finally:
            release.set()
            thread.join()
    text = log.read_text()
    assert text.startswith("HEADER LINE\n")
    assert "test_stack_dump_writes_every_thread" in text and "parked" in text


def test_stack_dump_signal_dumps_then_lets_abort_end_the_child(monkeypatch):
    """At the runner's deadline the handler dumps, then turns faulthandler's
    fatal-signal dump off, so the SIGABRT that follows ends the child
    without a second, unsafe dump."""
    stub_signal(monkeypatch)
    events = []
    monkeypatch.setattr(qp.faulthandler, "disable", lambda: events.append("off"))
    plugin = qp.StackDump(300)
    try:
        monkeypatch.setattr(plugin, "dump", lambda header: events.append(header))
        plugin.on_signal(qp.signal.SIGUSR1, None)
    finally:
        plugin.pytest_unconfigure(None)
    assert len(events) == 2 and events[1] == "off"
    assert "CI shard deadline" in events[0] and "SIGUSR1" in events[0]


# A test that keeps two threads creating and discarding generator frames, as
# ast.walk did when faulthandler's watchdog dump crashed (#2675).
BUSY_TEST = """\
import ast
import threading

TREE = ast.parse("value = [item for item in range(3)]\\n" * 200)


def churn():
    while True:
        for _ in ast.walk(TREE):
            pass


def test_spins():
    threading.Thread(target=churn, daemon=True).start()
    churn()
"""


def test_busy_child_dumps_safely_on_timer_and_deadline(tmp_path, monkeypatch):
    """A real pytest child spinning in CPU-bound, frame-churning code writes a
    complete stack dump when its test overruns, and again when the runner
    signals it at the deadline, without crashing; SIGABRT then ends it with
    no further dump (#2688). Signals a real child: container or Linux CI
    only."""
    monkeypatch.setattr(ci, "STACK_DUMP_GRACE_SECONDS", 1)
    (tmp_path / "pytest.ini").write_text("[pytest]\n")
    (tmp_path / "test_busy.py").write_text(BUSY_TEST)
    log = tmp_path / "child.log"
    env = ci.environment()
    env.pop("DJANGO_SETTINGS_MODULE", None)
    with log.open("wb") as stream:
        process = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "pytest",
                "-p",
                "parishkit.stewardship.quality_pytest",
                "-p",
                "no:django",
                "-p",
                "no:cacheprovider",
                "--ci-stack-dump=1",
                "-q",
                "test_busy.py",
            ],
            cwd=tmp_path,
            env=env,
            stdout=stream,
            stderr=subprocess.STDOUT,
            # As run_child starts it: stop_late_child's KILL goes to its group.
            start_new_session=True,
        )
        try:
            # The per-test dump shows the handler is installed and the test
            # running; only then is the deadline signal sent.
            deadline = time.monotonic() + 120
            while "Timeout (" not in log.read_text():
                assert process.poll() is None, log.read_text()
                assert time.monotonic() < deadline, log.read_text()
                with contextlib.suppress(subprocess.TimeoutExpired):
                    process.wait(timeout=0.1)
            ci.stop_late_child(process)
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()
    text = log.read_text()
    assert process.returncode == -ci.signal.SIGABRT, text
    assert text.count("Timeout (0:00:01)! test_busy.py::test_spins") == 1, text
    assert text.count("CI shard deadline") == 1, text
    # Both dumps show both threads in churn, and every frame is whole.
    assert text.count("in churn") >= 4, text
    assert "???" not in text and "Fatal Python error" not in text, text


def test_hung_child_fails_without_receipt(repository, tmp_path, monkeypatch, stops):
    """The finite subprocess deadline cannot create passing coverage evidence."""
    monkeypatch.setattr(ci.subprocess, "Popen", HungChild)
    output = tmp_path / "shard"
    assert (
        ci.main(
            [
                "shard",
                "--root",
                str(repository),
                "--index",
                "1",
                "--count",
                "8",
                "--output",
                str(output),
            ]
        )
        == 2
    )
    assert not (output / "receipt.json").exists()


class Child(FakeChild):
    """Stand in for one shard child that prints a line and exits.

    ``failing`` names the partition that exits with status 2; ``launched``
    collects every child so a test can check each was waited for or stopped.
    ``hung`` makes every timed wait time out, as a partition stuck outside
    its own deadline.
    """

    def __init__(self, command, launched, failing=None, hung=False, **kwargs):
        super().__init__()
        self.index = int(command[command.index("--index") + 1])
        self.command, self.kwargs, self.hung = command, kwargs, hung
        self.code = 2 if self.index == failing else 0
        self.stdout = io.BytesIO(f"progress {self.index}\n".encode())
        self.waited = False
        launched.append(self)

    @property
    def terminated(self):
        """Whether run_job sent TERM to this child's group."""
        return (GROUP, ci.signal.SIGTERM) in self.signals

    def wait(self, timeout=None):
        """Report this child's exit status, reaping it, unless it is hung."""
        if self.hung and not self.exited:
            raise subprocess.TimeoutExpired(self.command, timeout)
        self.waited = True
        self.returncode = self.code
        return self.code


class Clusters:
    """Stand in for quality_template.Clusters: record what run_job asked.

    ``fail`` makes ``provide`` raise as when no cluster can start;
    ``launched``, when given, is checked to hold every child already, since
    the children start (and collect) while the clusters are provided.
    """

    def __init__(self, fail=False, launched=None):
        self.fail, self.launched = fail, launched
        self.provided = self.finished = self.run = None

    def name(self, slot):
        """Name a slot's cluster, as the real one does, by this run."""
        return f"pk-ci-postgres-{self.run}-{slot}"

    def provide(self, slots, valkey_port, digest, check=None):
        """Record the request; every slot gets a template copy."""
        if self.launched is not None:
            assert all(not child.waited for child in self.launched)
        self.provided = (slots, valkey_port, digest)
        if self.fail:
            raise RuntimeError("PostgreSQL for port 25432 did not start")
        return {port: "template" for _, port in slots}

    def finish(self, slots, failed=()):
        """Record which clusters run_job reported as failed."""
        self.finished = (slots, set(failed))


@pytest.fixture(autouse=True)
def fake_clusters(monkeypatch):
    """Never start real PostgreSQL containers from these tests."""
    clusters = Clusters()

    def build(root, run):
        """Hand run_job the fake, recording the run id it named."""
        clusters.run = run
        return clusters

    monkeypatch.setattr(ci.template, "Clusters", build)
    monkeypatch.setattr(ci.template, "run_id", lambda job: f"run-{job}")
    monkeypatch.setattr(ci.template, "migration_digest", lambda: "d" * 64)
    return clusters


# The first job after the carriers', which holds three ordinary partitions,
# and a partition count that fills it whatever the number of carriers.
PACKED_COUNT = sharding.BASELINE_CARRIERS + 2 * ci.PARTITIONS_PER_JOB
PACKED_JOB = ci.carriers(PACKED_COUNT) + 1
PACKED = ci.job_partitions(PACKED_JOB, PACKED_COUNT)


@pytest.mark.parametrize("failing", [None, *PACKED])
def test_packed_job_runs_isolated_partitions_and_fails_on_any(
    repository, tmp_path, monkeypatch, capsys, failing, fake_clusters
):
    """Each packed partition is an ordinary shard child on its own service
    pair and temporary root; its output is relayed live, and one failure
    fails the whole job only after every partition has finished."""
    launched = []
    monkeypatch.setattr(
        ci.subprocess, "Popen", partial(Child, launched=launched, failing=failing)
    )
    output = tmp_path / "job"
    status = ci.run_job(repository, output, PACKED_JOB, PACKED_COUNT)
    assert status == (1 if failing else 0)
    assert output.is_dir()
    assert [child.index for child in launched] == PACKED
    for slot, child in enumerate(launched):
        command, index = child.command, child.index
        assert command[3] == "shard"
        assert command[command.index("--count") + 1] == str(PACKED_COUNT)
        assert command[command.index("--output") + 1] == str(
            output / f"partition-{index}"
        )
        assert command[command.index("--basetemp") + 1] == str(
            tmp_path / "job-tmp" / f"partition-{index}"
        )
        assert child.kwargs["env"].items() >= ci.slot_ports(slot).items()
        assert not any(name.startswith("PYTEST_") for name in child.kwargs["env"])
        # A group of its own, which stop_children can stop whole (#2671 I2).
        assert child.kwargs["start_new_session"] is True
        assert child.kwargs["stdin"] == subprocess.DEVNULL
        # Every partition finishes, even after an earlier one failed.
        assert child.waited and not child.terminated
    printed = capsys.readouterr().out
    for child in launched:
        assert f"[partition {child.index}] progress {child.index}" in printed
        failure = f"CI partition {child.index}/{PACKED_COUNT} failed (status 2)"
        assert (failure in printed) is (child.index == failing)
    assert (f"partitions {PACKED} passed" in printed) is (failing is None)
    # Each partition has its own cluster on its slot's port; only a failed
    # partition's cluster log is printed (#2534).
    slots = [
        (
            f"pk-ci-postgres-run-{PACKED_JOB}-{slot + 1}",
            int(ports["PARISHKIT_TEST_POSTGRES_PORT"]),
        )
        for slot, ports in enumerate(map(ci.slot_ports, range(3)))
    ]
    assert fake_clusters.provided == (slots, 26379, "d" * 64)
    failed_ports = {
        port for (_, port), child in zip(slots, launched, strict=True) if child.code
    }
    assert fake_clusters.finished == (slots, failed_ports)
    ready = tmp_path / "job-tmp" / "databases-ready"
    assert ready.read_text() == "ready\n"
    assert all(
        child.kwargs["env"][ci.template.READY_ENV] == str(ready) for child in launched
    )
    assert "PostgreSQL clusters ready" in printed and "port 25432: template" in printed


def test_packed_job_starts_children_before_its_clusters(
    repository, tmp_path, monkeypatch
):
    """Collection overlaps the template migrate; sessions wait for the file."""
    launched = []
    monkeypatch.setattr(ci.subprocess, "Popen", partial(Child, launched=launched))
    clusters = Clusters(launched=launched)
    job = (repository, tmp_path / "job", PACKED_JOB, PACKED_COUNT)
    assert ci.run_job(*job, clusters=clusters) == 0
    assert len(launched) == 3 and clusters.provided


def test_packed_job_stops_its_partitions_when_no_cluster_starts(
    repository, tmp_path, monkeypatch, capsys, stops
):
    """A cluster that cannot start even empty fails the job loudly and stops
    the waiting partitions' groups (TERM, a grace, KILL, a bounded reap);
    the sessions are never released."""
    launched = []
    monkeypatch.setattr(ci.subprocess, "Popen", partial(Child, launched=launched))
    clusters = Clusters(fail=True)
    job = (repository, tmp_path / "job", PACKED_JOB, PACKED_COUNT)
    assert ci.run_job(*job, clusters=clusters) == 1
    for child in launched:
        assert child.signals == [
            (GROUP, ci.signal.SIGTERM),
            (GROUP, ci.signal.SIGKILL),
        ]
        assert child.waited
    # One grace shared by the three partitions: the first waits it out.
    assert launched[0].graces == [ci.PARTITION_GRACE_SECONDS]
    assert not (tmp_path / "job-tmp" / "databases-ready").exists()
    assert clusters.finished[1] == {25432, 25433, 25434}
    assert "PostgreSQL for port 25432 did not start" in capsys.readouterr().out


def test_packed_job_stops_started_children_when_a_launch_fails(
    repository, tmp_path, monkeypatch, stops
):
    """A partition that cannot start must not leave its siblings orphaned."""
    launched = []

    def launch(command, **kwargs):
        """Start the first child, then fail to start the second."""
        if launched:
            raise OSError("no more processes")
        return Child(command, launched, **kwargs)

    monkeypatch.setattr(ci.subprocess, "Popen", launch)
    clusters = Clusters()
    job = (repository, tmp_path / "job", PACKED_JOB, PACKED_COUNT)
    with pytest.raises(OSError):
        ci.run_job(*job, clusters=clusters)
    assert [child.terminated for child in launched] == [True]
    # No cluster was started, but any leftover is still cleaned up.
    assert clusters.provided is None and clusters.finished


def timing(name, elapsed, limit=ci.SHARD_TIMEOUT):
    """One child's timing record, as ``write_timings`` stores it."""
    return {"name": name, "elapsed": elapsed, "limit": limit}


@pytest.mark.parametrize(
    ("elapsed", "warned"),
    # Just under 80%, exactly 80%, and the green 1,790 s run that preceded
    # a failure at the deadline.
    [(1439.9, False), (1440.0, True), (1790.0, True)],
)
def test_margin_warning_flags_children_at_or_over_the_threshold(elapsed, warned):
    """A child that passed but used most of its deadline is a GitHub warning
    naming the job, the child, its seconds, limit, share and runner."""
    assert ci.MARGIN_WARNING_FRACTION == 0.8
    warning = ci.margin_warning(2, timing("baseline 3/6", elapsed), "GitHub Actions 7")
    if not warned:
        assert warning is None
        return
    assert warning.startswith("::warning title=CI deadline margin::CI job 2: ")
    assert f"baseline 3/6 took {elapsed:,.0f}s of its 1,800s deadline" in warning
    # A bare % would start a workflow-command escape: it must be %25.
    used = f"{elapsed / 1800:.0%}".replace("%", "%25")
    assert f"({used}, warns at 80%25) on runner GitHub Actions 7." in warning
    assert "stewardship-test-efficiency.md#deadline-margin-warnings" in warning


def test_margin_warning_stays_one_escaped_line():
    """A runner name with a line break or percent sign cannot end the
    annotation early or forge an escape; an unknown runner is left out."""
    warning = ci.margin_warning(1, timing("partition 1", 1700), "odd\r\nname 5%")
    assert "\n" not in warning and "\r" not in warning
    assert "odd%0D%0Aname 5%25" in warning
    assert " on runner " not in ci.margin_warning(1, timing("partition 1", 1700), "")


def test_margin_table_lists_every_child_and_bolds_the_near_ones():
    """The job summary shows each child's margin, near ones in bold."""
    table = ci.margin_table(
        4, [timing("partition 9", 1001.4), timing("baseline 1/6", 1500)], ""
    )
    assert table.startswith("### CI job 4: deadline margin\n\nRunner: unknown.")
    assert "| partition 9 | 1,001 s | 1,800 s | 56% |\n" in table
    assert "| baseline 1/6 | 1,500 s | 1,800 s | **83%** |\n" in table
    assert table.endswith("|\n\n")


def test_margin_threshold_is_documented():
    """The guide names the constant and its value, so a retune of either is
    one place to look."""
    guide = (ROOT / "docs/guides/stewardship-test-efficiency.md").read_text()
    assert "### Deadline margin warnings" in guide
    assert "`MARGIN_WARNING_FRACTION`" in guide
    assert f"{ci.MARGIN_WARNING_FRACTION:.0%}" in guide


class DoneChild:
    """Stand in for a child that exits on its own at once, with status 0."""

    def __init__(self, command, **options):
        self.stdout = io.BytesIO()

    def wait(self, timeout=None):
        """The child has already exited."""
        return 0


def test_run_child_times_only_a_child_that_exits_on_its_own(monkeypatch, stops):
    """A finished child's seconds are recorded under its phase; one stopped
    at its deadline has already failed loudly and is not."""
    timings = {}
    monkeypatch.setattr(ci.subprocess, "Popen", DoneChild)
    ci.run_child(["pytest"], phase="baseline 2/6", timeout=600, timings=timings)
    assert list(timings) == ["baseline 2/6"] and timings["baseline 2/6"] >= 0
    monkeypatch.setattr(ci.subprocess, "Popen", HungChild)
    with pytest.raises(subprocess.TimeoutExpired):
        ci.run_child(["pytest"], phase="database", timeout=600, timings=timings)
    assert list(timings) == ["baseline 2/6"]


@pytest.mark.parametrize("status", [0, 1, "timeout"])
def test_shard_records_each_childs_timing(repository, tmp_path, monkeypatch, status):
    """A carrier shard writes its database run's and each baseline part's
    seconds against SHARD_TIMEOUT, database first, whether they pass, fail
    or one times out; a timed-out part has no row, its siblings do."""
    seconds = {
        "database": 900.04,
        **{phase: 1000.0 + n for n, phase in enumerate(PARTS)},
    }
    late = PARTS[-1] if status == "timeout" else None

    def run(command, **kwargs):
        """Finish at once, reporting this child's stand-in seconds."""
        if kwargs["phase"] == late:
            raise subprocess.TimeoutExpired(command, kwargs["timeout"])
        kwargs["timings"][kwargs["phase"]] = seconds[kwargs["phase"]]
        return subprocess.CompletedProcess(command, 1 if status == 1 else 0)

    monkeypatch.setattr(ci, "run_child", run)
    monkeypatch.setattr(ci, "merge_coverage", Mock())
    output = tmp_path / "shard"
    # A passing stand-in writes no evidence (tests.json), so the shard stops
    # short of its receipt either way; the timings are written first, as
    # the assertion below proves.
    with contextlib.suppress(FileNotFoundError, subprocess.TimeoutExpired):
        ci.run_shard(repository, output, 1, 8)
    assert json.loads((output / ci.TIMINGS_FILE).read_text()) == [
        timing("partition 1", 900.0),
        *(timing(phase, 1000.0 + n) for n, phase in enumerate(PARTS) if phase != late),
    ]


def test_timings_keep_one_order_whatever_order_the_parts_finish(tmp_path):
    """The baseline parts finish in any order, so write_timings sorts them:
    the database run first, then the parts by number (10 after 2)."""
    finished = {
        "baseline 10/12": 3.0,
        "baseline 2/12": 2.0,
        "database": 1.0,
        "baseline 1/12": 4.0,
    }
    ci.write_timings(tmp_path, 7, finished)
    assert json.loads((tmp_path / ci.TIMINGS_FILE).read_text()) == [
        timing("partition 7", 1.0),
        timing("baseline 1/12", 4.0),
        timing("baseline 2/12", 2.0),
        timing("baseline 10/12", 3.0),
    ]


def test_ordinary_shard_records_its_database_timing(repository, tmp_path, monkeypatch):
    """A partition without baseline parts records only its database run."""

    def run(command, **kwargs):
        """Fail at once after 1,234 s, so the shard stops before evidence."""
        kwargs["timings"][kwargs["phase"]] = 1234.0
        return subprocess.CompletedProcess(command, 1)

    monkeypatch.setattr(ci, "run_child", run)
    ordinary = ci.carriers(8) + 1
    assert ci.run_shard(repository, tmp_path / "shard", ordinary, 8) == 1
    assert json.loads((tmp_path / "shard" / ci.TIMINGS_FILE).read_text()) == [
        timing(f"partition {ordinary}", 1234.0)
    ]


def test_packed_job_reports_margins_and_never_fails_for_them(
    repository, tmp_path, monkeypatch, capsys
):
    """The job annotates each child near its deadline in its own unprefixed
    output, where GitHub reads workflow commands, adds a margin table to
    its summary, and still passes; an unreadable record changes nothing."""
    launched = []
    first, second, third = PACKED
    elapsed = {first: 700, second: 1600, third: None}

    def launch(command, **kwargs):
        """A passing partition that wrote its timings (the third's are unreadable)."""
        child = Child(command, launched, **kwargs)
        directory = Path(command[command.index("--output") + 1])
        directory.mkdir(parents=True)
        seconds = elapsed[child.index]
        (directory / ci.TIMINGS_FILE).write_text(
            "not json"
            if seconds is None
            else json.dumps([timing(f"partition {child.index}", seconds)])
        )
        return child

    summary = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    monkeypatch.setenv("RUNNER_NAME", "GitHub Actions 12")
    monkeypatch.setattr(ci.subprocess, "Popen", launch)
    assert ci.run_job(repository, tmp_path / "job", PACKED_JOB, PACKED_COUNT) == 0
    printed = capsys.readouterr().out
    assert (
        f"WARNING: CI job {PACKED_JOB}: deadline margins not reported (JSONDecodeError"
        in printed
    )
    assert not summary.exists()

    elapsed[third] = 1450
    launched.clear()
    assert ci.run_job(repository, tmp_path / "job2", PACKED_JOB, PACKED_COUNT) == 0
    lines = capsys.readouterr().out.splitlines()
    warnings = [line for line in lines if line.startswith("::warning ")]
    assert len(warnings) == 2
    assert f"partition {second} took 1,600s" in warnings[0]
    assert f"partition {third} took 1,450s" in warnings[1]
    assert "on runner GitHub Actions 12." in warnings[0]
    table = summary.read_text()
    assert "Runner: GitHub Actions 12." in table
    assert f"| partition {first} | 700 s | 1,800 s | 39% |" in table
    assert f"| partition {second} | 1,600 s | 1,800 s | **89%** |" in table


def test_workflow_shard_step_surfaces_the_margin_report():
    """The packed shard step runs ``quality_ci job`` with its output going
    straight to the log, so the margin annotations reach GitHub, with the
    runner's own job summary, and it may not swallow a real failure."""
    import yaml

    jobs = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())["jobs"]
    job = jobs["stewardship-postgresql-shard"]
    (step,) = [
        step
        for step in job["steps"]
        if "parishkit.stewardship.quality_ci job" in step.get("run", "")
    ]
    command = next(
        line for line in step["run"].splitlines() if "quality_ci job" in line
    )
    assert not any(token in command for token in ("|", ">", "2>&1", "tee"))
    assert "continue-on-error" not in step and "continue-on-error" not in job
    for scope in (job, step):
        assert "GITHUB_STEP_SUMMARY" not in scope.get("env", {})
        assert "RUNNER_NAME" not in scope.get("env", {})


def test_packed_job_bounds_its_wait_for_partitions(
    repository, tmp_path, monkeypatch, capsys, stops
):
    """A partition stuck past JOB_WAIT_SECONDS (above its own deadline) is
    logged with the limit and the elapsed time, and every partition's group
    is stopped; the job fails (#2671 I2, PS-R-012, PS-R-014)."""
    launched = []
    monkeypatch.setattr(
        ci.subprocess, "Popen", partial(Child, launched=launched, hung=True)
    )
    assert ci.JOB_WAIT_SECONDS > ci.SHARD_TIMEOUT
    output = tmp_path / "job"
    arguments = ["job", "--root", str(repository), "--index", "2", "--count", "14"]
    assert ci.main([*arguments, "--output", str(output)]) == 2
    assert all(child.terminated and child.waited for child in launched)
    err = capsys.readouterr().err
    # The first of the job's partitions is the one the wait gives up on.
    first = ci.job_partitions(2, 14)[0]
    assert f"CI partition {first}/14 still running after " in err
    assert f"(limit {ci.JOB_WAIT_SECONDS}s)" in err


def test_shard_turns_term_into_an_exit(repository, tmp_path, monkeypatch):
    """A shard process exits on TERM through its own cleanup, so its pytest
    children, in sessions of their own, are stopped before it ends; the
    previous handler is restored afterwards (#2671 I2)."""
    handlers = []

    def run_shard(*args, **kwargs):
        """Record the TERM handler in force while the shard runs."""
        handlers.append(ci.signal.getsignal(ci.signal.SIGTERM))
        return 0

    monkeypatch.setattr(ci, "run_shard", run_shard)
    before = ci.signal.getsignal(ci.signal.SIGTERM)
    arguments = ["shard", "--root", str(repository), "--index", "1", "--count", "8"]
    assert ci.main([*arguments, "--output", str(tmp_path / "shard")]) == 0
    assert handlers == [ci.terminated]
    assert ci.signal.getsignal(ci.signal.SIGTERM) is before


def test_shard_passes_its_private_temporary_root(repository, tmp_path, monkeypatch):
    """The database run uses the temporary root the shard was given; the
    baseline beside it uses a sibling, since pytest empties its root."""
    run = Mock(return_value=subprocess.CompletedProcess([], 1))
    monkeypatch.setattr(ci, "run_child", run)
    ci.run_shard(repository, tmp_path / "shard", 1, 8, tmp_path / "temporary")
    database = child_call(run, "database").args[0]
    assert f"--basetemp={tmp_path / 'temporary'}" in database
    for part, phase in zip(ONE_OF_EIGHT, PARTS, strict=True):
        baseline = child_call(run, phase).args[0]
        assert f"--basetemp={tmp_path / f'temporary-baseline-{part}'}" in baseline


def test_carrier_uses_a_given_split_and_refuses_a_stale_one(
    repository, tmp_path, monkeypatch
):
    """A carrier given validate's split collects nothing itself and hands it
    to each of its parts; a split for another tree or part count fails
    before any child starts (#2789)."""
    split = tmp_path / "split.json"
    assert ci.write_baseline_split(repository, split) == len(BASELINE)
    for collect in ("baseline_collection", "carrier_collection"):
        monkeypatch.setattr(ci, collect, Mock(side_effect=AssertionError("collected")))
    run = Mock(return_value=subprocess.CompletedProcess([], 1))
    monkeypatch.setattr(ci, "run_child", run)
    assert ci.run_shard(repository, tmp_path / "shard", 1, 8, split=split) == 1
    for phase in PARTS:
        assert f"--ci-baseline-split={split}" in child_call(run, phase).args[0]
    assert not (tmp_path / "shard" / ci.BASELINE_SPLIT).exists()
    # A test file added after the split is in no part's files, so every
    # part would skip it; the tree digest refuses the split first.
    (repository / "tests").mkdir()
    (repository / "tests/test_new.py").write_text("def test_new():\n    pass\n")
    with pytest.raises(ValueError, match="not for this tree"):
        ci.run_shard(repository, tmp_path / "shard-new", 1, 8, split=split)
    (repository / "tests/test_new.py").unlink()
    good = json.loads(split.read_text())
    for key, value in (
        ("tree", "0" * 64),
        ("parts", ci.BASELINE_PARTS + 1),
        ("split", good["split"][:-1]),
    ):
        stale = tmp_path / f"stale-{key}.json"
        stale.write_text(json.dumps({**good, key: value}))
        run.reset_mock()
        with pytest.raises(ValueError, match="not for this tree"):
            ci.run_shard(repository, tmp_path / f"shard-{key}", 1, 8, split=stale)
        run.assert_not_called()


def test_baseline_split_command(repository, tmp_path, monkeypatch, capsys):
    """``baseline-split`` writes this tree's split once, outside the
    checkout, and takes no other option; the other operations still need
    their partition count (#2789)."""
    output = tmp_path / "split.json"
    command = ["baseline-split", "--root", str(repository), "--output", str(output)]
    assert ci.main(command) == 0
    assert json.loads(output.read_text()) == {
        "tree": tree_digest(repository),
        **split_baseline(BASELINE, ci.BASELINE_PARTS),
    }
    assert "Split 30 baseline tests into 9 parts" in capsys.readouterr().out
    # Never overwritten, and never written into the checkout.
    assert ci.main(command) == 2
    inside = ["--output", str(repository / "split.json")]
    assert ci.main([*command[:3], *inside]) == 2
    for extra in (
        ["--count", "2"],
        ["--count", "0"],
        ["--index", "1"],
        ["--baseline-split", "x"],
    ):
        with pytest.raises(SystemExit):
            ci.main([*command[:3], "--output", str(tmp_path / "x.json"), *extra])
    with pytest.raises(SystemExit):
        ci.main(["shard", "--root", str(repository), "--index", "1", "--output", "x"])

    def edit(root):
        """The tree changes while the baseline is being collected."""
        (repository / "src/parishkit/shared.py").write_text("answer = 3\n")
        return list(BASELINE)

    monkeypatch.setattr(ci, "baseline_collection", edit)
    with pytest.raises(ValueError, match="changed"):
        ci.write_baseline_split(repository, tmp_path / "late.json")
    assert not (tmp_path / "late.json").exists()


# Every baseline part's run_child phase.
ALL_PARTS = [ci.baseline_label(part) for part in range(1, ci.BASELINE_PARTS + 1)]


def test_every_baseline_part_runs_at_once(repository, tmp_path, monkeypatch):
    """Given no index, ``baseline`` runs all the parts at once (#2860), from
    its split, without coverage, each with its own deadline,
    temporary root and relayed prefix, and passes only when their receipts
    are the whole baseline."""
    # As on a developer's machine; in CI it names the job this runs in.
    monkeypatch.delenv("GITHUB_JOB", raising=False)
    split = tmp_path / "split.json"
    ci.write_baseline_split(repository, split)
    output = tmp_path / "baseline"
    # Run one after the other, the first part would wait here until it broke.
    together = ci.threading.Barrier(ci.BASELINE_PARTS, timeout=30)

    def execute(command, **kwargs):
        """Every part passes; the first writes all the parts' receipts."""
        together.wait()
        if kwargs["phase"] == ALL_PARTS[0]:
            write_baseline(output)
        kwargs["timings"][kwargs["phase"]] = 60.0
        return subprocess.CompletedProcess(command, 0)

    run = Mock(side_effect=execute)
    monkeypatch.setattr(ci, "run_child", run)
    report = Mock()
    monkeypatch.setattr(ci, "report_margins", report)
    assert ci.run_baseline(repository, output, split=split) == 0
    assert len(run.call_args_list) == ci.BASELINE_PARTS
    locks = set()
    for part, phase in enumerate(ALL_PARTS, start=1):
        call = child_call(run, phase)
        assert call.kwargs["timeout"] == ci.ALONE_TIMEOUT
        assert call.kwargs["prefix"] == f"[{phase}] "
        assert "COVERAGE_FILE" not in call.kwargs["env"]
        locks.add(id(call.kwargs["lock"]))
        command = call.args[0]
        assert not [arg for arg in command if arg.startswith("--cov")]
        # As the step it replaces ran: no cache, and skips allowed (the
        # database, browser and container tests skip on validate's host).
        assert command[3:5] == ["-p", "no:cacheprovider"]
        assert not {"--require-no-skips", "--require-postgresql-tests"} & set(command)
        assert f"--basetemp={output / f'basetemp-{part}'}" in command
        assert command[-5:] == [
            "--ds=parishkit.stewardship.settings.test",
            f"--ci-baseline={part}/{ci.BASELINE_PARTS}",
            f"--ci-baseline-split={split}",
            f"--ci-evidence={ci.baseline_evidence(output, part)}",
            "tests",
        ]
    # One lock: the parts' relayed lines never splice together.
    assert len(locks) == 1
    # Given validate's split, it collects nothing itself.
    assert not (output / ci.BASELINE_SPLIT).exists()
    # Each part's time is reported against its own deadline, as validate's.
    records = json.loads((output / ci.TIMINGS_FILE).read_text())
    assert [record["name"] for record in records] == ALL_PARTS
    assert {record["limit"] for record in records} == {ci.ALONE_TIMEOUT}
    report.assert_called_once_with("validate", [output])


@pytest.mark.parametrize(
    ("index", "job"), [(1, "stewardship-baseline"), (2, "validate")]
)
def test_an_index_runs_that_jobs_baseline_parts(
    repository, tmp_path, monkeypatch, index, job
):
    """validate and stewardship-baseline each run their own parts and no
    other, and name their own job in the margins (#3573). A missing receipt
    fails, and so does another part's receipt in its place."""
    parts = ci.alone_parts(index)
    written, stand_in = parts, False
    started = []

    def execute(command, *, phase, **kwargs):
        """Every part passes; the first writes the receipts and, when asked,
        its own again as the last part's."""
        started.append(phase)
        if phase == ci.baseline_label(parts[0]):
            write_baseline(output, parts=written)
            if stand_in:
                first = ci.baseline_evidence(output, parts[0]).read_text()
                ci.baseline_evidence(output, parts[-1]).write_text(first)
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setenv("GITHUB_JOB", job)
    monkeypatch.setattr(ci, "run_child", execute)
    report = Mock()
    monkeypatch.setattr(ci, "report_margins", report)
    output = tmp_path / "baseline"
    assert ci.run_baseline(repository, output, index=index) == 0
    assert sorted(started) == [ci.baseline_label(part) for part in parts]
    report.assert_called_once_with(job, [output])
    written, output = parts[:-1], tmp_path / "short"
    with pytest.raises(FileNotFoundError):
        ci.run_baseline(repository, output, index=index)
    stand_in, output = True, tmp_path / "stand-in"
    with pytest.raises(ValueError, match="Incomplete CI baseline"):
        ci.run_baseline(repository, output, index=index)
    started.clear()
    for other in (0, 3, sharding.DATABASE_PARTITIONS):
        with pytest.raises(ValueError, match="No job"):
            ci.run_baseline(repository, tmp_path / "none", index=other)
    assert started == []


@pytest.mark.parametrize("problem", ["failed", "missing", "short"])
def test_validates_baseline_needs_every_part_complete(
    repository, tmp_path, monkeypatch, capsys, problem
):
    """A failed part fails the run with its status; a part without its
    receipt, or receipts short of the whole baseline, raise (#2860)."""
    output = tmp_path / "baseline"

    def execute(command, **kwargs):
        """Every part passes but one spoils the evidence as ``problem`` says."""
        if kwargs["phase"] != ALL_PARTS[-1]:
            return subprocess.CompletedProcess(command, 0)
        write_baseline(output, parts=range(1, ci.BASELINE_PARTS))
        last = ci.baseline_evidence(output, ci.BASELINE_PARTS)
        if problem == "short":
            share = baseline_partition(BASELINE, ci.BASELINE_PARTS, ci.BASELINE_PARTS)
            last.write_text(
                json.dumps(
                    baseline_receipt(
                        ci.BASELINE_PARTS,
                        ci.BASELINE_PARTS,
                        WHOLE,
                        share[1:],
                        share[1:],
                    )
                )
            )
        return subprocess.CompletedProcess(command, 3 if problem == "failed" else 0)

    monkeypatch.setattr(ci, "run_child", Mock(side_effect=execute))
    if problem == "failed":
        assert ci.run_baseline(repository, output) == 3
    else:
        with pytest.raises((ValueError, OSError)):
            ci.run_baseline(repository, output)
    # Given no split, it collected the baseline once itself, saying how
    # long that took against its limit, as baseline-split does (#3334).
    assert (output / ci.BASELINE_SPLIT).exists()
    assert re.search(
        r"^Split 30 baseline tests into 9 parts in \d+s \(limit 300s\)$",
        capsys.readouterr().out,
        re.MULTILINE,
    )


def test_validates_baseline_timeout_waits_for_every_part(
    repository, tmp_path, monkeypatch, capsys, stops
):
    """A late part, already logged by run_child, is raised once every other
    part has finished on its own; nothing is killed, and a part that died of
    a signal is still named, though it ends before the late one in order."""
    child = StoppableChild()
    late = ci.threading.Event()
    finished = []

    def execute(command, *, phase, on_start=None, **kwargs):
        """The first part times out while the others still run; the last
        dies of SIGSEGV."""
        on_start(child)
        if phase == ALL_PARTS[0]:
            late.set()
            raise subprocess.TimeoutExpired(command, kwargs["timeout"])
        assert late.wait(30)
        finished.append(phase)
        return subprocess.CompletedProcess(
            command, -11 if phase == ALL_PARTS[-1] else 0
        )

    monkeypatch.setattr(ci, "run_child", Mock(side_effect=execute))
    with pytest.raises(subprocess.TimeoutExpired):
        ci.run_baseline(repository, tmp_path / "baseline")
    assert sorted(finished) == ALL_PARTS[1:] and not child.killed.is_set()
    assert "killed by SIGSEGV" in capsys.readouterr().err


@pytest.mark.parametrize("problem", [KeyboardInterrupt, SystemExit])
def test_an_interrupted_baseline_stops_every_part(
    repository, tmp_path, monkeypatch, capsys, stops, problem
):
    """An interrupt or a TERM (SystemExit, from ``terminated``) while the
    parts run names the parts still running, their time and limit, then
    stops each part's group, TERM before KILL, and re-raises; a part that
    starts only after the interrupt is stopped as it starts."""
    children = {phase: ReapableChild() for phase in ALL_PARTS}
    late = ALL_PARTS[-1]
    running = ci.threading.Barrier(ci.BASELINE_PARTS, timeout=30)
    interrupted = ci.threading.Event()

    def execute(command, *, phase, on_start=None, **kwargs):
        """Each part runs until killed; the last starts after the interrupt."""
        if phase == late:
            assert interrupted.wait(30)
        else:
            running.wait()
        on_start(children[phase])
        assert children[phase].killed.wait(30), "the part was never stopped"
        return subprocess.CompletedProcess(command, -9)

    def interrupt(futures):
        """The interrupt arrives once every part but the last is running."""
        running.wait()
        interrupted.set()
        raise problem()

    monkeypatch.setattr(ci, "run_child", Mock(side_effect=execute))
    monkeypatch.setattr(ci, "wait", interrupt)
    with pytest.raises(problem):
        ci.run_baseline(repository, tmp_path / "baseline")
    for child in children.values():
        assert child.signals[0] == (GROUP, ci.signal.SIGTERM)
        assert (GROUP, ci.signal.SIGKILL) in child.signals
    err = capsys.readouterr().err
    assert "Stopping the baseline parts still running (" in err
    assert f"(limit {ci.ALONE_TIMEOUT}s)" in err
    assert ALL_PARTS[0] in err


def test_baseline_command_options(repository, tmp_path, monkeypatch):
    """``baseline`` takes --output and optionally --index (#3573) and
    --baseline-split, nothing else, never writes into the checkout, and
    refuses a stale split."""
    handlers = []

    def run(*args, **kwargs):
        """Record the TERM handler the run is given."""
        handlers.append(ci.signal.getsignal(ci.signal.SIGTERM))
        return 0

    run = Mock(side_effect=run)
    monkeypatch.setattr(ci, "run_baseline", run)
    command = ["baseline", "--root", str(repository), "--output", str(tmp_path / "b")]
    before = ci.signal.getsignal(ci.signal.SIGTERM)
    assert ci.main(command) == 0
    # A TERM becomes SystemExit while the parts run, so they are stopped.
    assert handlers == [ci.terminated]
    assert ci.signal.getsignal(ci.signal.SIGTERM) is before
    assert ci.main([*command, "--baseline-split", str(tmp_path / "s.json")]) == 0
    assert run.call_args_list[-1].kwargs == {
        "split": tmp_path / "s.json",
        "index": None,
    }
    assert ci.main([*command, "--index", "2"]) == 0
    assert run.call_args_list[-1].kwargs == {"split": None, "index": 2}
    for extra in (["--count", "29"], ["--no-coverage"]):
        with pytest.raises(SystemExit):
            ci.main([*command, *extra])
    with pytest.raises(SystemExit):
        ci.main(["baseline", "--root", str(repository)])
    monkeypatch.setattr(ci, "run_baseline", REAL_RUN_BASELINE)
    child = Mock(side_effect=AssertionError("started a part"))
    monkeypatch.setattr(ci, "run_child", child)
    assert ci.main([*command[:3], "--output", str(repository / "b")]) == 2
    stale = tmp_path / "stale.json"
    ci.write_baseline_split(repository, stale)
    (repository / "src/parishkit/shared.py").write_text("answer = 4\n")
    assert (
        ci.main(
            [
                *command[:3],
                "--output",
                str(tmp_path / "c"),
                "--baseline-split",
                str(stale),
            ]
        )
        == 2
    )
    child.assert_not_called()


REAL_RUN_BASELINE = ci.run_baseline


def test_packed_job_gives_the_split_to_carriers_only(repository, tmp_path, monkeypatch):
    """Only a carrier runs baseline parts, so only it is given the split."""
    launched = []
    monkeypatch.setattr(ci.subprocess, "Popen", partial(Child, launched=launched))
    split = tmp_path / "split.json"
    for job, carrier in ((1, True), (2, True), (3, True), (4, False)):
        launched.clear()
        assert ci.run_job(repository, tmp_path / f"job{job}", job, 14, split=split) == 0
        for child in launched:
            given = child.command[-2:] == ["--baseline-split", str(split)]
            assert given is carrier
            assert given is bool(ci.baseline_parts(child.index, 14))


def test_packed_job_refuses_output_inside_the_checkout(repository, monkeypatch):
    """Packed evidence, like a single shard's, can never land in the tree."""
    monkeypatch.setattr(ci.subprocess, "Popen", Mock())
    assert (
        ci.main(
            [
                "job",
                "--root",
                str(repository),
                "--index",
                "1",
                "--count",
                "14",
                "--output",
                str(repository / "evidence"),
            ]
        )
        == 2
    )
    assert not ci.subprocess.Popen.called


@pytest.mark.parametrize(
    "relative",
    [
        "src/parishkit/initial.sql",
        "src/parishkit/page.html",
        "tests/schema.json",
        "deploy/stewardship/Dockerfile",
        "deploy/stewardship/Dockerfile.dockerignore",
        "deploy/stewardship/compose.yaml",
        "deploy/stewardship/Caddyfile",
        ".dockerignore",
        "scripts/example/run.py",
        "tools/example.py",
        "install.py",
        "README.md",
        "docs/development/stewardship-acceptance.yaml",
    ],
)
def test_digest_tracks_non_python_inputs(repository, relative):
    """Changed SQL, templates or schema fixtures invalidate prior evidence."""
    first = tree_digest(repository)
    path = repository / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("changed")
    assert first != tree_digest(repository)


def test_digest_rejects_symlinked_parent(repository, tmp_path):
    """A source directory alias cannot hide outside-checkout measurement inputs."""
    external = tmp_path / "external"
    external.mkdir()
    (external / "hidden.py").write_text("answer = 1")
    (repository / "src/alias").symlink_to(external, target_is_directory=True)
    # Path.rglob does not traverse directory symlinks on every supported Python;
    # explicitly including a required input below an alias must still fail.
    original = repository / "pyproject.toml"
    original.unlink()
    original.symlink_to(external / "hidden.py")
    with pytest.raises(ValueError, match="real repository inputs"):
        tree_digest(repository)


@pytest.mark.parametrize("index", [1, 2])
def test_successful_shard_baseline_and_deadline(
    repository, tmp_path, monkeypatch, index
):
    """Only shard one measures the baseline. Its parts run beside the
    database tests, each child with its own deadline, temporary root and
    coverage file; every part's coverage is merged before the receipt,
    which records each part's evidence by digest (#1200, #1205)."""
    output = tmp_path / "shard"
    nodes = [f"tests/stewardship/database/test_a.py::test_{n}" for n in range(20)]
    # Shard one's children must all be running before any finishes; run one
    # after the other, the first would wait here until it broke.
    together = ci.threading.Barrier(
        1 + ci.BASELINE_PARTS if index == 1 else 1, timeout=30
    )

    def execute(command, **kwargs):
        """Stand in for successful children with complete execution artifacts."""
        together.wait()
        Path(kwargs["env"]["COVERAGE_FILE"]).write_bytes(b"raw data")
        if kwargs["phase"] == PARTS[0]:
            write_baseline(output)
        if kwargs["phase"] == "database":
            selected = partition(nodes, index, 2)
            (output / "tests.json").write_text(
                json.dumps(
                    {
                        "universe": nodes,
                        "selected": selected,
                        "completed": selected,
                    }
                )
            )
        return subprocess.CompletedProcess(command, 0)

    run = Mock(side_effect=execute)
    merge = Mock()
    monkeypatch.setattr(ci, "run_child", run)
    monkeypatch.setattr(ci, "merge_coverage", merge)
    assert ci.run_shard(repository, output, index, 2, tmp_path / "tmp") == 0
    # Counted from call_args_list: shard one calls run_child from several
    # threads, and Python 3.12's Mock.call_count += 1 can lose an update.
    assert len(run.call_args_list) == (1 + ci.BASELINE_PARTS if index == 1 else 1)
    database = child_call(run, "database")
    assert database.kwargs["timeout"] == ci.SHARD_TIMEOUT
    assert database.kwargs["env"]["COVERAGE_FILE"] == str(output / "coverage.data")
    assert f"--basetemp={tmp_path / 'tmp'}" in database.args[0]
    receipt = json.loads((output / "receipt.json").read_text())
    assert receipt["baseline"] is (index == 1)
    # Given no split, the carrier collected the baseline once and split it
    # for its parts; partition two needs none.
    split = output / ci.BASELINE_SPLIT
    assert split.exists() is (index == 1)
    # The snapshot-use record exists, empty here, and the receipt attests it.
    assert (output / SNAPSHOT_USE).read_bytes() == b""
    assert receipt["snapshot_use_sha256"] == hashlib.sha256(b"").hexdigest()
    # So does the template-use record of a measured run (#2844).
    assert (output / TEMPLATE_USE).read_bytes() == b""
    assert receipt["template_use_sha256"] == hashlib.sha256(b"").hexdigest()
    if index == 1:
        assert json.loads(split.read_text()) == {
            "tree": tree_digest(repository),
            **split_baseline(BASELINE, ci.BASELINE_PARTS),
        }
        assert receipt["baseline_sha256"] == baseline_digests(output)
        for part in range(1, ci.BASELINE_PARTS + 1):
            phase = ci.baseline_label(part)
            baseline = child_call(run, phase)
            assert baseline.kwargs["timeout"] == ci.SHARD_TIMEOUT
            assert baseline.kwargs["prefix"] == f"[{phase}] "
            assert baseline.kwargs["lock"] is database.kwargs["lock"]
            evidence = ci.baseline_evidence(output, part)
            assert baseline.args[0][-5:] == [
                "--ds=parishkit.stewardship.settings.test",
                f"--ci-baseline={part}/{ci.BASELINE_PARTS}",
                f"--ci-baseline-split={output / ci.BASELINE_SPLIT}",
                f"--ci-evidence={evidence}",
                "tests",
            ]
            assert f"--basetemp={tmp_path / f'tmp-baseline-{part}'}" in baseline.args[0]
            extra = output / f"baseline-{part}.coverage"
            assert baseline.kwargs["env"]["COVERAGE_FILE"] == str(extra)
        assert merge.call_args_list == [
            ((output / "coverage.data", output / f"baseline-{part}.coverage"),)
            for part in range(1, ci.BASELINE_PARTS + 1)
        ]
    else:
        assert receipt["baseline_sha256"] == []
        assert "prefix" not in database.kwargs
        merge.assert_not_called()


@pytest.mark.parametrize("problem", ["missing", "disagree", "short", "empty"])
def test_shard_one_refuses_incomplete_baseline_parts(
    repository, tmp_path, monkeypatch, problem
):
    """Every part must leave its receipt, the parts must have collected the
    same suite, and their shares must add up to it; otherwise shard one
    writes no receipt (#1205). A lone carrier (two partitions) runs every
    part."""
    output = tmp_path / "shard"
    nodes = [f"tests/stewardship/database/test_a.py::test_{n}" for n in range(20)]

    def execute(command, **kwargs):
        """Children all pass; the baseline parts' receipts are then spoiled."""
        if kwargs["phase"] == "database":
            selected = partition(nodes, 1, 2)
            (output / "tests.json").write_text(
                json.dumps(
                    {"universe": nodes, "selected": selected, "completed": selected}
                )
            )
            write_baseline(output)
            last = ci.baseline_evidence(output, ci.BASELINE_PARTS)
            if problem == "missing":
                last.unlink()
            elif problem == "disagree":
                write_baseline(output, BASELINE[1:])
                share = baseline_partition(BASELINE, 1, ci.BASELINE_PARTS)
                ci.baseline_evidence(output, 1).write_text(
                    json.dumps(
                        baseline_receipt(1, ci.BASELINE_PARTS, WHOLE, share, share)
                    )
                )
            elif problem == "short":
                share = baseline_partition(
                    BASELINE, ci.BASELINE_PARTS, ci.BASELINE_PARTS
                )
                last.write_text(
                    json.dumps(
                        baseline_receipt(
                            ci.BASELINE_PARTS,
                            ci.BASELINE_PARTS,
                            WHOLE,
                            share[1:],
                            share[1:],
                        )
                    )
                )
            else:
                last.write_text(
                    json.dumps(
                        baseline_receipt(
                            ci.BASELINE_PARTS, ci.BASELINE_PARTS, WHOLE, [], []
                        )
                    )
                )
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(ci, "run_child", Mock(side_effect=execute))
    monkeypatch.setattr(ci, "merge_coverage", Mock())
    with pytest.raises((ValueError, OSError)):
        ci.run_shard(repository, output, 1, 2)
    assert not (output / "receipt.json").exists()


def test_baseline_timeout_fails_shard_one(repository, tmp_path, monkeypatch):
    """A late baseline fails shard one even though its database tests passed;
    no receipt is written."""
    nodes = [f"tests/stewardship/database/test_a.py::test_{n}" for n in range(20)]
    output = tmp_path / "shard"

    def execute(command, **kwargs):
        """One baseline part times out; every other child passes completely."""
        if kwargs["phase"] == PARTS[-1]:
            raise subprocess.TimeoutExpired(command, kwargs["timeout"])
        if kwargs["phase"] == "database":
            selected = partition(nodes, 1, 8)
            (output / "tests.json").write_text(
                json.dumps(
                    {"universe": nodes, "selected": selected, "completed": selected}
                )
            )
        return subprocess.CompletedProcess(command, 0)

    run = Mock(side_effect=execute)
    monkeypatch.setattr(ci, "run_child", run)
    with pytest.raises(subprocess.TimeoutExpired):
        ci.run_shard(repository, output, 1, 8)
    # Counted from call_args_list: shard one calls run_child from several
    # threads, and Python 3.12's Mock.call_count += 1 can lose an update.
    assert len(run.call_args_list) == 1 + len(PARTS)
    assert not (output / "receipt.json").exists()


class StoppableChild(FakeChild):
    """Stand in for a started baseline ``Popen`` that records being killed.

    Only KILL to its whole group counts: the cancel must reach the servers
    a baseline part's tests started too (#2671 I1).
    """

    def __init__(self):
        super().__init__()
        self.killed = ci.threading.Event()

    def deliver(self, kind, number):
        """Record the signal; KILL to the group ends the stand-in's wait."""
        super().deliver(kind, number)
        if (kind, number) == (GROUP, ci.signal.SIGKILL):
            self.killed.set()


class ReapableChild(StoppableChild):
    """A stand-in part ``quality_process.stop_groups`` can reap: it ignores
    TERM, ends on KILL to its group, and is then waited for."""

    def wait(self, timeout=None):
        """Reap the stand-in once KILL ended it."""
        assert self.killed.is_set(), "reaped before KILL"
        self.returncode = -9
        return -9


@pytest.mark.parametrize("problem", [KeyboardInterrupt, OSError])
@pytest.mark.parametrize("baseline_first", [True, False])
def test_database_failure_stops_the_running_baseline(
    repository, tmp_path, monkeypatch, capsys, stops, problem, baseline_first
):
    """An interrupt or launch failure on the database side kills every
    baseline part whether it had already started or starts afterwards,
    instead of letting it run out its 30-minute deadline before the error
    surfaces."""
    children = {phase: StoppableChild() for phase in PARTS}
    baseline_started = ci.threading.Barrier(len(PARTS) + 1, timeout=30)
    database_failed = ci.threading.Event()

    def execute(command, *, phase, on_start=None, **kwargs):
        """The baseline parts run until killed; the database side fails."""
        if phase == "database":
            if baseline_first:
                baseline_started.wait()
            database_failed.set()
            raise problem("database side failed")
        if not baseline_first:
            assert database_failed.wait(30)
        on_start(children[phase])
        if baseline_first:
            baseline_started.wait()
        assert children[phase].killed.wait(30), "the baseline was never stopped"
        return subprocess.CompletedProcess(command, -9)

    monkeypatch.setattr(ci, "run_child", Mock(side_effect=execute))
    with pytest.raises(problem):
        ci.run_shard(repository, tmp_path / "shard", 1, 8)
    assert all(child.killed.is_set() for child in children.values())
    assert "Stopping the baseline" in capsys.readouterr().err
    assert not (tmp_path / "shard/receipt.json").exists()


def test_database_timeout_waits_for_the_baseline(
    repository, tmp_path, monkeypatch, stops
):
    """A database timeout, already logged by run_child, lets the still-running
    baseline parts finish on their own deadlines, then is raised; nothing is
    killed."""
    child = StoppableChild()
    database_failed = ci.threading.Event()
    finished = []

    def execute(command, *, phase, on_start=None, **kwargs):
        """The database side times out; the baseline is still running then."""
        if phase == "database":
            database_failed.set()
            raise subprocess.TimeoutExpired(command, kwargs["timeout"])
        on_start(child)
        assert database_failed.wait(30)
        finished.append(phase)
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(ci, "run_child", Mock(side_effect=execute))
    with pytest.raises(subprocess.TimeoutExpired):
        ci.run_shard(repository, tmp_path / "shard", 1, 8)
    assert sorted(finished) == PARTS and not child.killed.is_set()
    assert not (tmp_path / "shard/receipt.json").exists()


def test_baseline_coverage_merges_into_partition_data(
    repository, tmp_path, monkeypatch
):
    """The baseline's lines, branches and test contexts join the partition's
    coverage file, and its own file is removed; an empty one is refused."""
    # As in CI: Python 3.14's default sys.monitoring core drops contexts.
    monkeypatch.setenv("COVERAGE_CORE", "ctrace")
    source = repository / "src/parishkit/shared.py"
    files, arcs = {}, set()
    for name, value in (("coverage.data", True), ("baseline.coverage", False)):
        files[name] = tmp_path / name
        cov = Coverage(data_file=str(files[name]), branch=True, config_file=False)
        cov.start()
        cov.switch_context(f"tests/test_{name}.py::test_it|run")
        exec(compile(source.read_text(), str(source), "exec"), {"value": value})
        cov.stop()
        cov.save()
        arcs |= set(cov.get_data().arcs(str(source)))
    ci.merge_coverage(files["coverage.data"], files["baseline.coverage"])
    assert not files["baseline.coverage"].exists()
    merged = CoverageData(basename=str(files["coverage.data"]))
    merged.read()
    # Each run took one side of the branch; the merge holds both.
    assert set(merged.arcs(str(source))) == arcs
    assert {line for line in merged.lines(str(source))} >= {1, 2, 4}
    assert {
        "tests/test_coverage.data.py::test_it|run",
        "tests/test_baseline.coverage.py::test_it|run",
    } <= merged.measured_contexts()
    empty = tmp_path / "empty.coverage"
    CoverageData(basename=str(empty)).write()
    with pytest.raises(ValueError, match="no coverage"):
        ci.merge_coverage(files["coverage.data"], empty)


def test_collection_error_is_visible(repository, monkeypatch, capsys):
    """Import/collection diagnostics survive the subprocess failure boundary."""
    run = Mock(
        return_value=subprocess.CompletedProcess(
            [], 2, stdout="collection failed\n", stderr="missing test dependency\n"
        )
    )
    monkeypatch.setattr(ci.quality_process, "run", run)
    with pytest.raises(subprocess.CalledProcessError):
        ci.database_collection(repository)
    assert "missing test dependency" in capsys.readouterr().err
    assert "--require-no-skips" in run.call_args.args[0]


def test_collection_timeout_says_what_stopped(repository, monkeypatch, capsys):
    """A collection past its limit (validate's baseline split) names what was
    stopped, its limit and the elapsed time, and keeps the end of its output,
    and the command says what kind of error ended it."""
    error = ci.subprocess.TimeoutExpired(
        ["pytest"], 300, output="partial collection", stderr=b"slow import"
    )
    monkeypatch.setattr(ci.quality_process, "run", Mock(side_effect=error))
    monkeypatch.setattr(ci, "baseline_collection", REAL_BASELINE_COLLECTION)
    with pytest.raises(ci.subprocess.TimeoutExpired):
        ci.baseline_collection(repository)
    printed = capsys.readouterr().err
    assert "stopped collecting tests after" in printed
    assert "(limit 300s)" in printed
    assert "partial collection" in printed and "slow import" in printed
    output = repository.parent / "split.json"
    command = ["baseline-split", "--root", str(repository), "--output", str(output)]
    assert ci.main(command) == 2
    assert "(TimeoutExpired)" in capsys.readouterr().err
    assert not output.exists()


def test_collection_runs_under_the_shared_group_stop(repository, monkeypatch):
    """PS-R-004, PS-R-013 (#2671): the collector runs through
    quality_process.run (a session of its own; at its limit TERM to the
    group, a grace, then KILL), never subprocess.run, whose timeout KILLs
    the pytest process alone."""
    node = f"{ci.DATABASE_TESTS}/test_x.py::test_x"
    manifest = (
        f"PARISHKIT_TEST_NODEIDS={json.dumps([node])}\n"
        "PARISHKIT_CONTAINER_ONLY_FILES=[]\n"
    )
    run = Mock(return_value=subprocess.CompletedProcess([], 0, manifest, ""))
    monkeypatch.setattr(ci.quality_process, "run", run)
    monkeypatch.setattr(ci.subprocess, "run", Mock(side_effect=AssertionError))
    assert ci.database_collection(repository) == [node]
    assert run.call_args.kwargs["timeout"] == 120
    assert "check" not in run.call_args.kwargs


@pytest.mark.parametrize(
    "body,code",
    [
        ("pass", 0),
        ("assert False", 1),
        ('pytest.skip("synthetic")', 1),
    ],
)
def test_actual_plugin_execution_receipt(repository, tmp_path, monkeypatch, body, code):
    """Run real pytest hooks without needing database fixtures or credentials."""
    root = tmp_path / "probe"
    directory = root / "tests/stewardship/database"
    directory.mkdir(parents=True)
    shutil.copyfile(ROOT / "tests/conftest.py", root / "tests/conftest.py")
    (root / "pytest.ini").write_text("[pytest]\n")
    (directory / "test_probe.py").write_text(
        "import pytest\n@pytest.mark.parametrize('n', range(20))\n"
        f"def test_probe(n):\n    {body}\n"
    )
    evidence = tmp_path / "tests.json"
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "tests/stewardship/database",
            "-q",
            "--ds=parishkit.stewardship.settings.database_test",
            "--require-postgresql-tests",
            "--require-no-skips",
            "--ci-shard=1/2",
            f"--ci-evidence={evidence}",
        ],
        cwd=root,
        env=ci.environment(),
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == code, result.stdout + result.stderr
    assert "CI_PROGRESS" in result.stdout and "START" in result.stdout
    assert "END" in result.stdout and "elapsed=" in result.stdout
    assert evidence.exists() is (code == 0)
    # Failed tests are named beside the receipt for the shadow selection
    # check (#2844). A refused skip counts too: tests/conftest.py reports
    # it as failed, so it fails the shard like any other failure.
    failures = evidence.with_name("tests.json.failed")
    assert failures.exists() is (code != 0)
    if failures.exists():
        failed = set(failures.read_text().split())
        probe = "tests/stewardship/database/test_probe.py::"
        assert failed and all(node.startswith(probe) for node in failed)
    if code == 0:
        data = json.loads(evidence.read_text())
        assert len(data["universe"]) == 20
        assert (
            data["completed"] == data["selected"] == partition(data["universe"], 1, 2)
        )
        timings = json.loads(evidence.with_suffix(".timings.json").read_text())
        assert set(timings) == set(data["selected"])
        for phases in timings.values():
            assert set(phases) == {"setup", "call", "teardown"}
            assert all(
                isinstance(value, float) and value >= 0 for value in phases.values()
            )
        # Feed the real producer's bytes into the unchanged strict combiner,
        # rather than testing two separately invented compatible fixtures.
        directory = artifacts(repository, tmp_path, monkeypatch, nodes=data["universe"])
        delivered = directory / "1/tests.json"
        shutil.copyfile(evidence, delivered)
        receipt_path = directory / "1/receipt.json"
        receipt = json.loads(receipt_path.read_text())
        receipt["tests_sha256"] = hashlib.sha256(delivered.read_bytes()).hexdigest()
        receipt_path.write_text(json.dumps(receipt))
        assert ci.combine(repository, directory, tmp_path / "combined.json", 2) == 0


def run_baseline_part(root, part, evidence, split, *options):
    """Run one real baseline part of the probe suite under ``root``."""
    return subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "tests",
            "-q",
            "--ds=parishkit.stewardship.settings.test",
            f"--ci-baseline={part}/{ci.BASELINE_PARTS}",
            f"--ci-baseline-split={split}",
            f"--ci-evidence={evidence}",
            *options,
        ],
        cwd=root,
        env=ci.environment(),
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


def baseline_probe(tmp_path, body="pass"):
    """A stand-in checkout whose baseline has more files than parts: a
    parametrized file with ``body`` as one more test, a few small files,
    and database tests the baseline only skips."""
    root = tmp_path / "probe"
    (root / ci.DATABASE_TESTS).mkdir(parents=True)
    shutil.copyfile(ROOT / "tests/conftest.py", root / "tests/conftest.py")
    (root / "pytest.ini").write_text("[pytest]\n")
    # tree_digest, which binds the split to the checkout, requires these.
    (root / "pyproject.toml").write_text("")
    (root / "coverage-stewardship.toml").write_text("")
    (root / "tests/test_probe.py").write_text(
        "import pytest\n@pytest.mark.parametrize('n', range(20))\n"
        "def test_probe(n):\n    pass\n"
        "def test_failing():\n"
        f"    {body}\n"
    )
    for name in range(ci.BASELINE_PARTS):
        (root / f"tests/test_small_{name}.py").write_text(
            "def test_one():\n    pass\ndef test_two():\n    pass\n"
        )
    # A package whose conftest fixture its test needs, and a test-named
    # helper with no tests that the package's test imports: a part holding
    # the package's test still loads both, so its node ID is unchanged.
    (root / "tests/pkg").mkdir()
    (root / "tests/pkg/__init__.py").write_text("")
    (root / "tests/pkg/conftest.py").write_text(
        "import pytest\n@pytest.fixture\ndef shared():\n    return 1\n"
    )
    (root / "tests/pkg/test_helper.py").write_text("VALUE = 1\n")
    (root / "tests/pkg/test_uses.py").write_text(
        "from .test_helper import VALUE\n"
        "def test_uses(shared):\n    assert shared == VALUE\n"
    )
    (root / ci.DATABASE_TESTS / "test_db.py").write_text(
        "import pytest\n@pytest.mark.skip('needs PostgreSQL')\n"
        "@pytest.mark.parametrize('n', range(5))\n"
        "def test_db(n):\n    pass\n"
    )
    return root


@pytest.mark.parametrize("body", ["pass", "assert False"])
def test_actual_plugin_baseline_parts(tmp_path, monkeypatch, body):
    """A real collection's split, and real pytest hooks running each part
    on only its own files, give receipts that, checked against a real
    independent collection of the unsplit suite, prove every test ran
    exactly once, skipped ones included (#1205, #2789). A failing part
    writes no receipt."""
    monkeypatch.setattr(ci, "baseline_collection", REAL_BASELINE_COLLECTION)
    root = baseline_probe(tmp_path, body)
    split = tmp_path / "split.json"
    tests = 27 + 2 * ci.BASELINE_PARTS
    assert ci.write_baseline_split(root, split) == tests
    expected = json.loads(split.read_text())["split"]
    # The helper holds no tests, so it is in no part's files.
    assert "tests/pkg/test_uses.py" in {f for e in expected for f in e["files"]}
    assert "tests/pkg/test_helper.py" not in {f for e in expected for f in e["files"]}
    directory = tmp_path / "evidence"
    directory.mkdir()
    for part in range(1, ci.BASELINE_PARTS + 1):
        evidence = ci.baseline_evidence(directory, part)
        result = run_baseline_part(root, part, evidence, split)
        failing = body != "pass" and "test_failing" in result.stdout
        assert result.returncode == (1 if failing else 0), result.stdout
        assert evidence.exists() is not failing
        assert "CI_PROGRESS" not in result.stdout
        # Only its own files were collected: nothing was deselected.
        assert "deselected" not in result.stdout
        if not failing:
            receipt = json.loads(evidence.read_text())
            assert receipt["selected"]["count"] == expected[part - 1]["count"]
    if body != "pass":
        return
    independent = ci.collect_baseline_split(root)
    assert independent["universe"]["count"] == tests
    parts = list(range(1, ci.BASELINE_PARTS + 1))
    digests = baseline_digests(directory)
    ci.verify_baseline(directory, parts, digests, independent)
    ci.verify_baseline_split(parts, independent)
    fewer = split_baseline(ci.baseline_collection(root)[1:], ci.BASELINE_PARTS)
    with pytest.raises(ValueError, match="complete share"):
        ci.verify_baseline(directory, parts, digests, fewer)


@pytest.mark.parametrize(
    "options",
    [
        [],
        ["--require-postgresql-tests"],
        ["--ci-shard=1/2"],
        ["--ci-baseline=0/2"],
        # A part without its split, and a split that cannot be read.
        ["--ci-baseline-split="],
        ["--ci-baseline-split=missing.json"],
    ],
)
def test_actual_plugin_refuses_a_mixed_baseline_part(tmp_path, monkeypatch, options):
    """A baseline part is never a database gate or a database shard, and
    never runs without its split. With a valid split and nothing else, the
    same part runs, so each refusal is the option's own."""
    monkeypatch.setattr(ci, "baseline_collection", REAL_BASELINE_COLLECTION)
    root = baseline_probe(tmp_path)
    split = tmp_path / "split.json"
    ci.write_baseline_split(root, split)
    evidence = tmp_path / "baseline-1.json"
    result = run_baseline_part(root, 1, evidence, split, *options)
    if not options:
        assert result.returncode == 0, result.stdout
        assert evidence.exists()
        return
    assert result.returncode == pytest.ExitCode.USAGE_ERROR, result.stdout
    assert not evidence.exists()


@pytest.mark.parametrize("problem", ["added", "parts", "short", "alone"])
def test_actual_plugin_refuses_a_stale_split(tmp_path, monkeypatch, problem):
    """A part whose files no longer hold exactly the tests its split
    expects (a test added since the split), a split into another number of
    parts or with too few entries, or a split without a part, is refused as
    a usage error before any test runs, and no receipt is written (#2789)."""
    monkeypatch.setattr(ci, "baseline_collection", REAL_BASELINE_COLLECTION)
    root = baseline_probe(tmp_path)
    split = tmp_path / "split.json"
    ci.write_baseline_split(root, split)
    document = json.loads(split.read_text())
    name = document["split"][0]["files"][0]
    if problem == "added":
        with (root / name).open("a") as stream:
            stream.write("def test_added():\n    pass\n")
    elif problem == "parts":
        document["parts"] += 1
        split.write_text(json.dumps(document))
    elif problem == "short":
        document["split"] = []
        split.write_text(json.dumps(document))
    evidence = tmp_path / "baseline-1.json"
    command = [
        sys.executable,
        "-m",
        "pytest",
        "tests",
        "-q",
        "--ds=parishkit.stewardship.settings.test",
        *([] if problem == "alone" else [f"--ci-baseline=1/{ci.BASELINE_PARTS}"]),
        f"--ci-baseline-split={split}",
        f"--ci-evidence={evidence}",
    ]
    result = subprocess.run(
        command,
        cwd=root,
        env=ci.environment(),
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert result.returncode == pytest.ExitCode.USAGE_ERROR, result.stdout
    assert not evidence.exists()
    if problem == "added":
        assert "other tests than its split names" in result.stderr


@pytest.mark.parametrize("collect_only", [False, True])
def test_module_skip_rejected_with_surviving_tests(tmp_path, collect_only):
    """A whole skipped module cannot disappear from a passing shard/universe."""
    root = tmp_path / "probe"
    directory = root / ci.DATABASE_TESTS
    directory.mkdir(parents=True)
    shutil.copyfile(ROOT / "tests/conftest.py", root / "tests/conftest.py")
    (root / "pytest.ini").write_text("[pytest]\n")
    (directory / "test_skipped.py").write_text(
        'import pytest\npytest.skip("synthetic", allow_module_level=True)\n'
    )
    (directory / "test_surviving.py").write_text("def test_surviving():\n    pass\n")
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            ci.DATABASE_TESTS,
            "--ds=parishkit.stewardship.settings.test",
            "--require-no-skips",
            *(["--collect-only", "--collection-manifest"] if collect_only else []),
        ],
        cwd=root,
        env=ci.environment(),
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert result.returncode != 0, result.stdout + result.stderr


def selected_shard(repository, tmp_path, monkeypatch, index, nodes, subset, **options):
    """Run one stand-in shard whose child records a selection's evidence."""
    output = tmp_path / f"shard-{index}"

    def execute(command, **kwargs):
        """Stand in for successful children, each writing its evidence."""
        if kwargs["phase"].startswith("baseline "):
            part = int(kwargs["phase"].split()[1].split("/")[0])
            write_baseline(output, parts=[part])
        if ci.DATABASE_TESTS in command:
            selected = partition(subset, index, 14)
            (output / "tests.json").write_text(
                json.dumps(
                    {
                        "universe": nodes,
                        "selected": selected,
                        "completed": selected,
                        **({"subset": subset} if options.get("select") else {}),
                    }
                )
            )
        return subprocess.CompletedProcess(command, 0)

    run = Mock(side_effect=execute)
    monkeypatch.setattr(ci, "run_child", run)
    assert ci.run_shard(repository, output, index, 14, **options) == 0
    return run, output


@pytest.mark.parametrize("index", [1, 2, 14])
def test_selected_shard_skips_coverage_and_may_be_empty(
    repository, tmp_path, monkeypatch, capsys, index
):
    """A selection runs unmeasured, accepts an empty partition and says how
    many tests it ran and skipped, in the log and the job summary."""
    nodes = [f"tests/stewardship/database/test_a.py::test_{n}" for n in range(20)]
    subset = nodes[:3]
    summary = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    select = tmp_path / "selection.json"
    # A pull request's applied selection names its partition count (#2844).
    select.write_text(json.dumps({"count": 14}))
    run, output = selected_shard(
        repository, tmp_path, monkeypatch, index, nodes, subset, select=select
    )
    for call in run.call_args_list:
        command = call.args[0]
        assert not any(argument.startswith("--cov") for argument in command)
        assert "COVERAGE_FILE" not in call.kwargs["env"]
    assert f"--ci-select={select.resolve()}" in child_call(run, "database").args[0]
    receipt = json.loads((output / "receipt.json").read_text())
    assert receipt["coverage"] is False and receipt["data_sha256"] is None
    # An unmeasured run builds no map, so it records no template use.
    assert not (output / TEMPLATE_USE).exists()
    assert receipt["template_use_sha256"] is None
    line = "the selection runs 3 of 20 and skips 17"
    assert line in capsys.readouterr().out
    assert line in summary.read_text()


@pytest.mark.parametrize("planned", [5, 29, "14"])
def test_a_selection_runs_only_at_its_planned_count(
    repository, tmp_path, monkeypatch, planned
):
    """A selection planned for another partition count (#2844) is refused
    before any child starts: its tests would land in partitions no job
    runs."""
    nodes = [f"tests/stewardship/database/test_a.py::test_{n}" for n in range(20)]
    select = tmp_path / "selection.json"
    select.write_text(json.dumps({"count": planned}))
    with pytest.raises(ValueError, match="planned for"):
        selected_shard(
            repository, tmp_path, monkeypatch, 1, nodes, nodes[:3], select=select
        )


def test_affected_whole_group_shard_skips_coverage_only(
    repository, tmp_path, monkeypatch
):
    """Without a selection an unmeasured shard still runs its full partition."""
    nodes = [f"tests/stewardship/database/test_a.py::test_{n}" for n in range(20)]
    run, output = selected_shard(
        repository, tmp_path, monkeypatch, 1, nodes, nodes, coverage=False
    )
    for call in run.call_args_list:
        assert not any(argument.startswith("--cov") for argument in call.args[0])
        assert "COVERAGE_FILE" not in call.kwargs["env"]
    command = child_call(run, "database").args[0]
    assert not any(argument.startswith("--ci-select") for argument in command)
    assert json.loads((output / "receipt.json").read_text())["coverage"] is False


def test_unselected_shard_cannot_claim_an_empty_or_subset_partition(
    repository, tmp_path, monkeypatch
):
    """Only a selection may run fewer tests than its partition of the suite."""
    nodes = [f"tests/stewardship/database/test_a.py::test_{n}" for n in range(20)]
    ordinary = ci.carriers(14) + 1
    with pytest.raises(ValueError, match="Incomplete CI partition"):
        selected_shard(repository, tmp_path, monkeypatch, ordinary, nodes, nodes[:1])


def test_measured_shards_record_per_test_contexts(repository):
    """Full runs record which test executed each line, for the test map."""
    assert "--cov-context=test" in ci.coverage_arguments(ci.load_scope(repository))


@pytest.mark.parametrize("problem", ["unmeasured", "subset"])
def test_combine_refuses_affected_evidence(repository, tmp_path, monkeypatch, problem):
    """An unmeasured or selected partition can never become full-run evidence."""
    directory = artifacts(repository, tmp_path, monkeypatch)
    path = directory / "2/receipt.json"
    receipt = json.loads(path.read_text())
    if problem == "unmeasured":
        receipt["coverage"] = False
    else:
        tests = directory / "2/tests.json"
        evidence = json.loads(tests.read_text())
        tests.write_text(json.dumps({**evidence, "subset": evidence["universe"]}))
        receipt["tests_sha256"] = hashlib.sha256(tests.read_bytes()).hexdigest()
    path.write_text(json.dumps(receipt))
    with pytest.raises(ValueError):
        ci.combine(repository, directory, tmp_path / "combined.json", 2)


def test_combine_writes_the_test_map(repository, tmp_path, monkeypatch, capsys):
    """The combined contexts become a file-to-test map for affected runs."""
    monkeypatch.setenv("COVERAGE_CORE", "ctrace")
    nodes = [f"tests/stewardship/database/test_a.py::test_{n}" for n in range(20)]
    directory = artifacts(repository, tmp_path, monkeypatch, nodes=nodes, contexts=True)
    test_map = tmp_path / "map.json"
    report = tmp_path / "combined.json"
    assert ci.combine(repository, directory, report, 2, test_map) == 0
    written = json.loads(test_map.read_text())
    assert written["schema"] == 1 and written["count"] == 2
    assert written["tests"] == sorted(nodes)
    # Shard N's stand-in test ran every source file.
    expected = sorted(sorted(nodes).index(nodes[index]) for index in (1, 2))
    assert written["files"] == {
        "src/parishkit/shared.py": expected,
        "src/parishkit/stewardship/__init__.py": expected,
    }
    # The map is optional: failing to write it is logged, never fatal.
    assert ci.combine(repository, directory, tmp_path / "again.json", 2, test_map) == 0
    assert "database test map not written" in capsys.readouterr().err
    assert json.loads(test_map.read_text()) == written


def record_snapshot_use(directory, index, uses, *, attest=True):
    """Write partition ``index``'s snapshot-use record and, with ``attest``,
    its digest in the receipt, as a database run and run_shard would."""
    use = directory / str(index) / SNAPSHOT_USE
    use.write_text(
        "".join(
            json.dumps({"key": key, "context": context, "built": built}) + "\n"
            for key, context, built in uses
        )
    )
    if attest:
        path = directory / str(index) / "receipt.json"
        receipt = json.loads(path.read_text())
        receipt["snapshot_use_sha256"] = hashlib.sha256(use.read_bytes()).hexdigest()
        path.write_text(json.dumps(receipt))
    return use


def test_combine_credits_snapshot_users_in_the_test_map(
    repository, tmp_path, monkeypatch, capsys
):
    """A partition's snapshot-use record credits its builder's files (#2742).

    A record the map cannot trust leaves the map out, never the user.
    """
    monkeypatch.setenv("COVERAGE_CORE", "ctrace")
    nodes = [f"tests/stewardship/database/test_a.py::test_{n}" for n in range(20)]
    directory = artifacts(repository, tmp_path, monkeypatch, nodes=nodes, contexts=True)
    uses = [("ready", f"{nodes[1]}|run", True), ("ready", f"{nodes[5]}|setup", False)]
    record_snapshot_use(directory, 1, uses)
    test_map = tmp_path / "map.json"
    assert (
        ci.combine(repository, directory, tmp_path / "combined.json", 2, test_map) == 0
    )
    expected = sorted(sorted(nodes).index(nodes[index]) for index in (1, 2, 5))
    assert json.loads(test_map.read_text())["files"]["src/parishkit/shared.py"] == (
        expected
    )
    record_snapshot_use(directory, 1, uses[1:])
    again = tmp_path / "again.json"
    assert ci.combine(repository, directory, tmp_path / "combined2.json", 2, again) == 0
    assert "restored but never built" in capsys.readouterr().err
    assert not again.exists()


def record_template_use(directory, index, renders, *, attest=True):
    """Write partition ``index``'s template-use record as a measured database
    run would and, with ``attest``, its digest in the receipt (#2844)."""
    use = directory / str(index) / TEMPLATE_USE
    use.write_text(
        '{"started": true}\n'
        + "".join(
            json.dumps({"context": context, "template": template}) + "\n"
            for context, template in renders
        )
    )
    if attest:
        path = directory / str(index) / "receipt.json"
        receipt = json.loads(path.read_text())
        receipt["template_use_sha256"] = hashlib.sha256(use.read_bytes()).hexdigest()
        path.write_text(json.dumps(receipt))
    return use


@pytest.mark.parametrize("problem", [None, "altered", "missing", "unattested"])
def test_combine_adds_attested_template_use_to_the_map(
    repository, tmp_path, monkeypatch, capsys, problem
):
    """Attested template-use records become the map's templates section; a
    record that is altered, gone or unattested drops only that section."""
    monkeypatch.setenv("COVERAGE_CORE", "ctrace")
    template = TEMPLATE_SANITY[0]
    (repository / template).parent.mkdir(parents=True)
    (repository / template).write_text("{% block body %}{% endblock %}")
    git = partial(subprocess.run, cwd=repository, check=True, capture_output=True)
    git(["git", "init", "-q"])
    git(["git", "add", "-A"])
    nodes = [f"tests/stewardship/database/test_a.py::test_{n}" for n in range(20)]
    directory = artifacts(repository, tmp_path, monkeypatch, nodes=nodes, contexts=True)
    record_template_use(directory, 1, [(f"{nodes[3]}|run", template)])
    use = record_template_use(directory, 2, [])
    if problem == "altered":
        use.write_text(use.read_text() + '{"broken": "late"}\n')
    elif problem == "missing":
        use.unlink()
    elif problem == "unattested":
        path = directory / "2" / "receipt.json"
        receipt = json.loads(path.read_text())
        del receipt["template_use_sha256"]
        path.write_text(json.dumps(receipt))
    test_map = tmp_path / "map.json"
    assert (
        ci.combine(repository, directory, tmp_path / "combined.json", 2, test_map) == 0
    )
    written = json.loads(test_map.read_text())
    assert written["files"]["src/parishkit/shared.py"]
    err = capsys.readouterr().err
    if problem is None:
        assert written["templates"] == {
            "version": 1,
            "known": [template],
            "files": {template: [sorted(nodes).index(nodes[3])]},
            "unattributed": [],
            "edges": {},
        }
        assert "template map left out" not in err
    else:
        assert "templates" not in written
        assert "template-use record is not attested" in err


@pytest.mark.parametrize("problem", ["altered", "missing", "unattested"])
def test_combine_leaves_out_the_map_without_an_attested_record(
    repository, tmp_path, monkeypatch, capsys, problem
):
    """A snapshot-use record that differs from its receipt, or that is gone,
    drops only the map: the combined coverage still passes."""
    monkeypatch.setenv("COVERAGE_CORE", "ctrace")
    nodes = [f"tests/stewardship/database/test_a.py::test_{n}" for n in range(20)]
    directory = artifacts(repository, tmp_path, monkeypatch, nodes=nodes, contexts=True)
    use = record_snapshot_use(directory, 2, [])
    if problem == "altered":
        # A restore appended after the receipt was written.
        use.write_text(
            json.dumps({"key": "ready", "context": f"{nodes[5]}|setup", "built": False})
            + "\n"
        )
    elif problem == "missing":
        use.unlink()
    else:
        path = directory / "2" / "receipt.json"
        receipt = json.loads(path.read_text())
        del receipt["snapshot_use_sha256"]
        path.write_text(json.dumps(receipt))
    test_map = tmp_path / "map.json"
    assert (
        ci.combine(repository, directory, tmp_path / "combined.json", 2, test_map) == 0
    )
    assert "snapshot-use record is not attested" in capsys.readouterr().err
    assert not test_map.exists()


def test_packed_job_passes_affected_options(repository, tmp_path, monkeypatch):
    """Every partition child gets the job's coverage and selection options."""
    launched = []
    monkeypatch.setattr(ci.subprocess, "Popen", partial(Child, launched=launched))
    select = tmp_path / "selection.json"
    assert ci.run_job(repository, tmp_path / "job", 2, 14, coverage=False) == 0
    assert all(child.command[-1] == "--no-coverage" for child in launched)
    launched.clear()
    assert ci.run_job(repository, tmp_path / "job2", 2, 14, select=select) == 0
    assert all(child.command[-2:] == ["--select", str(select)] for child in launched)


def test_actual_plugin_selection(tmp_path):
    """Real pytest hooks partition a selection, skip unflagged sql_rules
    tests and accept an empty partition with complete evidence."""
    root = tmp_path / "probe"
    directory = root / "tests/stewardship/database"
    directory.mkdir(parents=True)
    shutil.copyfile(ROOT / "tests/conftest.py", root / "tests/conftest.py")
    (root / "pytest.ini").write_text("[pytest]\n")
    (directory / "test_probe.py").write_text(
        "import pytest\n"
        "def test_mapped():\n    pass\n"
        "def test_unmapped():\n    pass\n"
        "@pytest.mark.sql_rules\ndef test_rule():\n    pass\n"
    )
    probe = "tests/stewardship/database/test_probe.py"
    selection = tmp_path / "selection.json"
    selection.write_text(
        json.dumps(
            {
                "schema": 1,
                # test_rule is new to the map and sql_rules, so it skips.
                "tests": [f"{probe}::test_mapped"],
                "known": [f"{probe}::test_mapped", f"{probe}::test_unmapped"],
                "files": [],
                "sql_rules": False,
            }
        )
    )
    # One selected test goes to partition two of two: partition one's head
    # start (quality_sharding.FIRST_SHARE) leaves it the empty one.
    for shard in ("1/1", "1/2"):
        evidence = tmp_path / f"tests-{shard.replace('/', '-')}.json"
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "pytest",
                "tests/stewardship/database",
                "-q",
                "--ds=parishkit.stewardship.settings.database_test",
                "--require-postgresql-tests",
                "--require-no-skips",
                f"--ci-shard={shard}",
                f"--ci-evidence={evidence}",
                f"--ci-select={selection}",
            ],
            cwd=root,
            env=ci.environment(),
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        assert result.returncode == 0, result.stdout + result.stderr
        data = json.loads(evidence.read_text())
        assert data["subset"] == [f"{probe}::test_mapped"]
        assert len(data["universe"]) == 3
        expected = [f"{probe}::test_mapped"] if shard == "1/1" else []
        assert data["selected"] == data["completed"] == expected
