"""Isolated CI partitions must account for every test and combine real coverage."""

import contextlib
import hashlib
import io
import itertools
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from functools import partial
from pathlib import Path
from unittest.mock import Mock

import pytest
from coverage import Coverage, CoverageData

from parishkit.stewardship import quality_ci as ci
from parishkit.stewardship import quality_pytest as qp
from parishkit.stewardship import quality_sharding as sharding
from parishkit.stewardship.quality_pytest import baseline_receipt
from parishkit.stewardship.quality_sharding import (
    baseline_partition,
    nodes_digest,
    partition,
    tree_digest,
)

ROOT = Path(__file__).resolve().parents[2]
# A stand-in non-database baseline, as combine's own collection finds it.
BASELINE = sorted(f"tests/test_b.py::test_{n}" for n in range(30))


def write_baseline(directory, nodes=BASELINE):
    """Write every baseline part's receipt for ``nodes``, as the parts would."""
    for part in range(1, ci.BASELINE_PARTS + 1):
        share = baseline_partition(nodes, part, ci.BASELINE_PARTS)
        ci.baseline_evidence(directory, part).write_text(
            json.dumps(baseline_receipt(part, ci.BASELINE_PARTS, nodes, share, share))
        )


def baseline_digests(directory):
    """The shard receipt's digests of the baseline parts' receipts."""
    return [
        hashlib.sha256(ci.baseline_evidence(directory, part).read_bytes()).hexdigest()
        for part in range(1, ci.BASELINE_PARTS + 1)
    ]


def workflow_partitions(job, count):
    """Every partition the packed shard matrix runs, in matrix order."""
    return [
        index
        for number in job["strategy"]["matrix"]["job"]
        for index in ci.job_partitions(number, count)
    ]


def test_workflow_partition_count_matches_required_combiner():
    """The real matrix and strict coverage receipt count cannot silently drift."""
    import yaml

    jobs = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())["jobs"]
    shard = jobs["stewardship-postgresql-shard"]
    combine = jobs["stewardship-postgresql"]
    command = next(
        step["run"]
        for step in combine["steps"]
        if "quality_ci combine " in step.get("run", "")
    )
    count = int(command.split("--count ", 1)[1].split()[0])
    assert 1 <= count <= 32
    # The matrix is exactly the jobs PARTITIONS_PER_JOB implies, and together
    # they run every partition the combiner requires, each once.
    jobs_needed = ci.job_count(count)
    assert shard["strategy"]["matrix"]["job"] == list(range(1, jobs_needed + 1)), (
        f"PARTITIONS_PER_JOB={ci.PARTITIONS_PER_JOB} needs {jobs_needed} jobs"
    )
    assert workflow_partitions(shard, count) == list(range(1, count + 1))
    # Job one also runs every baseline part beside its partitions (#1205).
    # Its single, half-share partition needs one cluster rather than three and
    # ends long before the parts, so its runner may hold two pytest processes
    # more than the others (#2065, #2508), never three.
    assert ci.job_partitions(1, count) == [1]
    assert len(ci.job_partitions(1, count)) + ci.BASELINE_PARTS <= (
        ci.PARTITIONS_PER_JOB + 2
    ), "job one would run more pytest processes than its runner can hold"
    run = next(
        step["run"]
        for step in shard["steps"]
        if "quality_ci job " in step.get("run", "")
    )
    assert f"--count {count} " in run


@pytest.mark.parametrize("count", [1, 2, 3, 4, 8, 14, 16, 22, 32])
@pytest.mark.parametrize("per_job", [1, 2, 3, 4])
def test_packed_jobs_cover_every_partition_once(count, per_job):
    """Packing never drops or repeats a partition, and partition one, which
    also runs the non-database baseline, shares a runner with the fewest."""
    jobs = ci.job_count(count, per_job)
    packed = [ci.job_partitions(job, count, per_job) for job in range(1, jobs + 1)]
    assert [index for group in packed for index in group] == list(range(1, count + 1))
    assert all(1 <= len(group) <= per_job for group in packed)
    assert len(packed[0]) == min(len(group) for group in packed)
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


def test_fast_feedback_precedes_full_candidate_suites():
    """Draft skips cannot become full-suite evidence when readiness changes."""
    import yaml

    from .test_quality_paths import (
        GATES,
        HEAVY,
        assert_gate_truth_table,
        heavy_condition,
    )

    jobs = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())["jobs"]
    fast = jobs["validate"]
    # A push to main runs only the tree-evidence check (#158).
    assert fast["if"] == "${{ github.event_name != 'push' }}"
    assert "needs" not in fast
    smoke = next(
        step
        for step in fast["steps"]
        if step.get("name") == "Fast application and CI contracts"
    )
    assert "test_build.py" in smoke["run"]
    assert "test_runtime_grants.py" in smoke["run"]
    assert "--require-no-skips" in smoke["run"]
    for name, group in HEAVY.items():
        assert jobs[name]["needs"] == "validate"
        assert jobs[name]["if"] == heavy_condition(group)
    for name in ("stewardship-compose", "stewardship-postgresql"):
        gate = jobs[name]
        assert gate["if"] == "${{ always() && github.event_name != 'push' }}"
        # A draft, failed, cancelled or unexpected skip still fails the gate;
        # only an intentional path skip (in a ready PR or an explicitly
        # "affected" dispatch) may pass without success.
        assert_gate_truth_table(gate["steps"][0], GATES[name])


@pytest.mark.parametrize("count", [1, 2, 8, 12, 32])
def test_complete_disjoint_stable_partition(count):
    """Every newly collected test is assigned exactly once, without a file list."""
    nodes = [f"tests/stewardship/database/test_a.py::test_{n}" for n in range(1000)]
    groups = [partition(nodes, index, count) for index in range(1, count + 1)]
    assert sorted(node for group in groups for node in group) == sorted(nodes)
    assert groups == [partition(nodes[::-1], i, count) for i in range(1, count + 1)]


@pytest.mark.parametrize("index,count", [(0, 8), (9, 8), (1, 0), (1, 33), (True, 8)])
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
def test_shard_one_takes_half_a_share(monkeypatch, size):
    """Shard one's runner also runs the CPU-heavy baseline parts (#2065), so
    shard one gets about half the database work of any other shard."""
    monkeypatch.setattr(sharding, "SLOW_TEST_SECONDS", {})
    monkeypatch.setattr(sharding, "MODULE_SECONDS", {})
    nodes = [f"test_a.py::case[{n}]" for n in range(size)]
    groups = [partition(nodes, index, 8) for index in range(1, 9)]
    share = size / 7.5
    assert abs(len(groups[0]) - share / 2) <= 1
    assert all(abs(len(group) - share) <= 1 for group in groups[1:])
    assert sorted(node for group in groups for node in group) == sorted(nodes)


def test_equal_first_share_and_baseline_split_stay_even(monkeypatch):
    """``first_share=1`` keeps the old equal split, which the baseline uses."""
    monkeypatch.setattr(sharding, "SLOW_TEST_SECONDS", {})
    monkeypatch.setattr(sharding, "MODULE_SECONDS", {})
    nodes = [f"test_a.py::case[{n}]" for n in range(2000)]
    groups = [partition(nodes, index, 8, first_share=1) for index in range(1, 9)]
    assert {len(group) for group in groups} == {250}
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
    assert [sharding.estimated_seconds(node) for node in nodes] == [10, 100, 1]
    groups = [partition(nodes, index, 2) for index in (1, 2)]
    assert sorted(node for group in groups for node in group) == sorted(nodes)
    assert groups == [partition(nodes[::-1], index, 2) for index in (1, 2)]


def test_module_fixture_cost_is_used_unless_exact_case_is_known(monkeypatch):
    """Setup-heavy new cases inherit measured module cost, not one second."""
    monkeypatch.setattr(sharding, "MODULE_SECONDS", {"test_slow.py": 20})
    monkeypatch.setattr(sharding, "SLOW_TEST_SECONDS", {"long": 100})
    monkeypatch.setattr(sharding, "CASE_SECONDS", {"long[short]": 5})
    nodes = [
        "a/test_slow.py::new",
        "a/test_slow.py::long[normal]",
        "a/test_slow.py::long[short]",
        "a/test_unknown.py::new",
    ]
    assert [sharding.estimated_seconds(node) for node in nodes] == [20, 100, 5, 1]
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


def artifacts(root, tmp_path, monkeypatch, *, nodes=None, contexts=False):
    """Produce genuine raw coverage for opposite branches in two separate jobs.

    With ``contexts``, job N's execution is recorded as test ``nodes[N]``.
    """
    directory = tmp_path / "artifacts"
    if nodes is None:
        nodes = [f"tests/stewardship/database/test_a.py::test_{n}" for n in range(20)]
    monkeypatch.setattr(ci, "database_collection", lambda root: sorted(nodes))
    monkeypatch.setattr(ci, "baseline_collection", lambda root: list(BASELINE))
    for index in (1, 2):
        output = directory / str(index)
        output.mkdir(parents=True)
        if index == 1:
            write_baseline(output)
        data = output / "coverage.data"
        cov = Coverage(data_file=str(data), branch=True, config_file=False)
        cov.start()
        if contexts:
            cov.switch_context(f"{nodes[index]}|run")
        for path in sorted((root / "src").rglob("*.py")):
            exec(compile(path.read_text(), str(path), "exec"), {"value": index == 1})
        cov.stop()
        cov.save()
        selected = partition(nodes, index, 2)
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
                    "count": 2,
                    "baseline": index == 1,
                    "baseline_sha256": baseline_digests(output) if index == 1 else [],
                    "root": str(root),
                    "tree": tree_digest(root),
                    "data_sha256": hashlib.sha256(data.read_bytes()).hexdigest(),
                    "tests_sha256": hashlib.sha256(tests.read_bytes()).hexdigest(),
                }
            )
        )
    return directory


def test_real_coverage_union(repository, tmp_path, monkeypatch, capsys):
    """Opposite partial branches combine to 100%, rather than being averaged."""
    directory = artifacts(repository, tmp_path, monkeypatch)
    assert ci.combine(repository, directory, tmp_path / "combined.json", 2) == 0
    printed = capsys.readouterr().out
    assert "lines 100.00%; branches 100.00%" in printed
    assert (
        f"All 30 baseline tests accounted for across {ci.BASELINE_PARTS} parts"
        in printed
    )
    assert (directory / "1/coverage.data").is_file()


@pytest.mark.parametrize(
    "problem",
    ["missing", "digest", "share", "overlap", "unrun", "parts", "receipt_count"],
)
def test_incomplete_baseline_evidence_fails(repository, tmp_path, monkeypatch, problem):
    """combine proves the baseline parts ran every collected test exactly
    once (#1205): a missing, altered, partial or overlapping part, a test
    no part ran, or a different split all fail, even with matching digests."""
    directory = artifacts(repository, tmp_path, monkeypatch)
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
            json.dumps(baseline_receipt(1, ci.BASELINE_PARTS, BASELINE, share, share))
        )
        receipt["baseline_sha256"] = baseline_digests(directory / "1")
    elif problem == "unrun":
        # combine's own collection holds a test that no part collected.
        extra = BASELINE + ["tests/test_b.py::test_unrun"]
        monkeypatch.setattr(ci, "baseline_collection", lambda root: sorted(extra))
    elif problem == "parts":
        # Every part's receipt split the suite differently.
        for part in range(1, ci.BASELINE_PARTS + 1):
            ci.baseline_evidence(directory / "1", part).write_text(
                json.dumps(
                    baseline_receipt(
                        part, ci.BASELINE_PARTS + 1, BASELINE, BASELINE, BASELINE
                    )
                )
            )
        receipt["baseline_sha256"] = baseline_digests(directory / "1")
    elif problem == "receipt_count":
        receipt["baseline_sha256"].pop()
    path.write_text(json.dumps(receipt))
    with pytest.raises((ValueError, OSError)):
        ci.combine(repository, directory, tmp_path / "combined.json", 2)


def test_partition_two_cannot_claim_baseline_evidence(
    repository, tmp_path, monkeypatch
):
    """Only partition one runs the baseline; any other carries no parts."""
    directory = artifacts(repository, tmp_path, monkeypatch)
    path = directory / "2/receipt.json"
    receipt = json.loads(path.read_text())
    receipt["baseline_sha256"] = ["0" * 64] * ci.BASELINE_PARTS
    path.write_text(json.dumps(receipt))
    with pytest.raises(ValueError):
        ci.combine(repository, directory, tmp_path / "combined.json", 2)


@pytest.mark.parametrize("parts", [1, 2, 3, 5])
def test_baseline_parts_split_every_test_once_and_evenly(parts):
    """Baseline parts are disjoint, cover the suite, are independent of
    collection order and differ in size by at most one test, whatever the
    database hints say about tests the baseline only skips."""
    nodes = [f"tests/test_{n % 7}.py::test_{n}" for n in range(101)]
    nodes += [
        "tests/stewardship/database/test_upgrade_parity_postgresql.py::test_slow",
        "tests/stewardship/database/test_x.py::"
        "test_closure_functions_list_every_granted_routine_the_swap_closure_adds",
    ]
    shares = [baseline_partition(nodes, part, parts) for part in range(1, parts + 1)]
    assert sorted(node for share in shares for node in share) == sorted(nodes)
    assert max(map(len, shares)) - min(map(len, shares)) <= 1
    assert shares == [
        baseline_partition(nodes[::-1], part, parts) for part in range(1, parts + 1)
    ]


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


def test_baseline_parts_balance_the_slow_baseline_cases():
    """The slowest baseline cases land in different parts, and the ordinary
    cases fill the others up to the same estimated seconds (#2508)."""
    slow = [
        "tests/stewardship/test_task_creators.py::"
        "test_each_site_lists_exactly_its_importers",
        "tests/stewardship/test_participation_rendering.py::"
        "test_annual_and_multi_year_documents_render_all_observations[3653]",
    ]
    nodes = slow + [f"tests/test_{n % 7}.py::test_{n}" for n in range(8000)]
    shares = [baseline_partition(nodes, part, 4) for part in range(1, 5)]
    assert sorted(node for share in shares for node in share) == sorted(nodes)
    assert [sum(node in share for node in slow) for share in shares] == [1, 1, 0, 0]
    loads = [sum(map(sharding.baseline_seconds, share)) for share in shares]
    assert max(loads) - min(loads) <= sharding.BASELINE_DEFAULT_SECONDS
    assert len(shares[0]) < len(shares[1]) < len(shares[2])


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
    ],
)
def test_incomplete_evidence_fails(repository, tmp_path, monkeypatch, problem):
    """Reject incomplete/mismatched execution, source or raw coverage artifacts."""
    directory = artifacts(repository, tmp_path, monkeypatch)
    path = directory / "2/receipt.json"
    receipt = json.loads(path.read_text())
    report = tmp_path / "combined.json"
    if problem == "missing":
        path.unlink()
    elif problem == "duplicate":
        receipt["index"] = 1
    elif problem == "stale":
        (repository / "src/parishkit/shared.py").write_text("answer = 3\n")
    elif problem == "data":
        (directory / "2/coverage.data").write_bytes(b"invalid")
    elif problem == "tests":
        (directory / "2/tests.json").write_text("{}")
    elif problem in {"selection", "universe"}:
        tests = directory / "2/tests.json"
        evidence = json.loads(tests.read_text())
        evidence["selected" if problem == "selection" else "universe"].pop()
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
        ci.combine(repository, directory, report, 2)


# Each baseline part's run_child phase, such as "baseline 1/2".
PARTS = [ci.baseline_label(part) for part in range(1, ci.BASELINE_PARTS + 1)]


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
    # Only the last baseline part fails; the others pass.
    last = ci.baseline_label(ci.BASELINE_PARTS)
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
    assert len(run.call_args_list) == 1 + ci.BASELINE_PARTS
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
    case hint overrides its test's. Hints come from completed runs, so this is
    a floor on real durations, not a measured ceiling."""
    slowest = max(
        *sharding.SLOW_TEST_SECONDS.values(),
        *sharding.CASE_SECONDS.values(),
        *sharding.MODULE_SECONDS.values(),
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


@pytest.mark.parametrize("failing", [None, 3, 4, 5])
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
    assert ci.run_job(repository, output, 2, 14) == (1 if failing else 0)
    assert output.is_dir()
    assert [child.index for child in launched] == ci.job_partitions(2, 14)
    for slot, child in enumerate(launched):
        command, index = child.command, child.index
        assert command[3] == "shard"
        assert command[command.index("--count") + 1] == "14"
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
        assert (f"CI partition {child.index}/14 failed (status 2)" in printed) is (
            child.index == failing
        )
    assert ("partitions [3, 4, 5] passed" in printed) is (failing is None)
    # Each partition has its own cluster on its slot's port; only a failed
    # partition's cluster log is printed (#2534).
    slots = [
        (f"pk-ci-postgres-run-2-{slot + 1}", int(ports["PARISHKIT_TEST_POSTGRES_PORT"]))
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
    assert ci.run_job(repository, tmp_path / "job", 2, 14, clusters=clusters) == 0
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
    assert ci.run_job(repository, tmp_path / "job", 2, 14, clusters=clusters) == 1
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
    with pytest.raises(OSError):
        ci.run_job(repository, tmp_path / "job", 2, 14, clusters=clusters)
    assert [child.terminated for child in launched] == [True]
    # No cluster was started, but any leftover is still cleaned up.
    assert clusters.provided is None and clusters.finished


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
    assert "CI partition 3/14 still running after " in err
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
    for part, phase in enumerate(PARTS, start=1):
        baseline = child_call(run, phase).args[0]
        assert f"--basetemp={tmp_path / f'temporary-baseline-{part}'}" in baseline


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
    if index == 1:
        assert receipt["baseline_sha256"] == baseline_digests(output)
        for part, phase in enumerate(PARTS, start=1):
            baseline = child_call(run, phase)
            assert baseline.kwargs["timeout"] == ci.SHARD_TIMEOUT
            assert baseline.kwargs["prefix"] == f"[{phase}] "
            assert baseline.kwargs["lock"] is database.kwargs["lock"]
            evidence = ci.baseline_evidence(output, part)
            assert baseline.args[0][-4:] == [
                "--ds=parishkit.stewardship.settings.test",
                f"--ci-baseline={part}/{ci.BASELINE_PARTS}",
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
    writes no receipt (#1205)."""
    output = tmp_path / "shard"
    nodes = [f"tests/stewardship/database/test_a.py::test_{n}" for n in range(20)]

    def execute(command, **kwargs):
        """Children all pass; the baseline parts' receipts are then spoiled."""
        if kwargs["phase"] == "database":
            selected = partition(nodes, 1, 8)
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
                        baseline_receipt(1, ci.BASELINE_PARTS, BASELINE, share, share)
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
                            BASELINE,
                            share[1:],
                            share[1:],
                        )
                    )
                )
            else:
                last.write_text(
                    json.dumps(
                        baseline_receipt(
                            ci.BASELINE_PARTS, ci.BASELINE_PARTS, BASELINE, [], []
                        )
                    )
                )
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(ci, "run_child", Mock(side_effect=execute))
    monkeypatch.setattr(ci, "merge_coverage", Mock())
    with pytest.raises((ValueError, OSError)):
        ci.run_shard(repository, output, 1, 8)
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
    assert len(run.call_args_list) == 1 + ci.BASELINE_PARTS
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
    monkeypatch.setattr(ci.subprocess, "run", run)
    with pytest.raises(subprocess.CalledProcessError):
        ci.database_collection(repository)
    assert "missing test dependency" in capsys.readouterr().err
    assert "--require-no-skips" in run.call_args.args[0]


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


def run_baseline_part(root, part, evidence, *options):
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


@pytest.mark.parametrize("body", ["pass", "assert False"])
def test_actual_plugin_baseline_parts(tmp_path, body):
    """Real pytest hooks split a baseline into parts whose receipts, checked
    against a real independent collection of the unsplit suite, prove every
    test ran exactly once, skipped ones included (#1205). A failing part
    writes no receipt."""
    root = tmp_path / "probe"
    (root / ci.DATABASE_TESTS).mkdir(parents=True)
    shutil.copyfile(ROOT / "tests/conftest.py", root / "tests/conftest.py")
    (root / "pytest.ini").write_text("[pytest]\n")
    (root / "tests/test_probe.py").write_text(
        "import pytest\n@pytest.mark.parametrize('n', range(20))\n"
        "def test_probe(n):\n    pass\n"
        "def test_failing():\n"
        f"    {body}\n"
    )
    (root / ci.DATABASE_TESTS / "test_db.py").write_text(
        "import pytest\n@pytest.mark.skip('needs PostgreSQL')\n"
        "@pytest.mark.parametrize('n', range(5))\n"
        "def test_db(n):\n    pass\n"
    )
    directory = tmp_path / "evidence"
    directory.mkdir()
    for part in range(1, ci.BASELINE_PARTS + 1):
        evidence = ci.baseline_evidence(directory, part)
        result = run_baseline_part(root, part, evidence)
        failing = body != "pass" and "test_failing" in result.stdout
        assert result.returncode == (1 if failing else 0), result.stdout
        assert evidence.exists() is not failing
        assert "CI_PROGRESS" not in result.stdout
    if body != "pass":
        return
    universe = ci.baseline_collection(root)
    assert len(universe) == 26
    ci.verify_baseline(directory, baseline_digests(directory), universe)
    with pytest.raises(ValueError, match="exactly once|complete share"):
        ci.verify_baseline(directory, baseline_digests(directory), universe[1:])


@pytest.mark.parametrize(
    "options",
    [
        ["--require-postgresql-tests"],
        ["--ci-shard=1/2"],
        ["--ci-baseline=0/2"],
    ],
)
def test_actual_plugin_refuses_a_mixed_baseline_part(tmp_path, options):
    """A baseline part is never a database gate or a database shard."""
    root = tmp_path / "probe"
    (root / "tests").mkdir(parents=True)
    shutil.copyfile(ROOT / "tests/conftest.py", root / "tests/conftest.py")
    (root / "pytest.ini").write_text("[pytest]\n")
    (root / "tests/test_probe.py").write_text("def test_probe():\n    pass\n")
    evidence = tmp_path / "baseline-1.json"
    result = run_baseline_part(root, 1, evidence, *options)
    assert result.returncode == pytest.ExitCode.USAGE_ERROR, result.stdout
    assert not evidence.exists()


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
        if kwargs["phase"] == PARTS[0]:
            write_baseline(output)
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
    line = "the selection runs 3 of 20 and skips 17"
    assert line in capsys.readouterr().out
    assert line in summary.read_text()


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
    with pytest.raises(ValueError, match="Incomplete"):
        selected_shard(repository, tmp_path, monkeypatch, 2, nodes, nodes[:1])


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
