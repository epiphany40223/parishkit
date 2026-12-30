"""quality_database_hints refits the database and baseline hints (#3400).

Also covers quality_hint_logs, the log fetching and runner-speed code it
shares with quality_browser_hints.
"""

import json
import random
from fractions import Fraction
from pathlib import Path

import pytest

from parishkit.retry import RetryError
from parishkit.stewardship import quality_database_hints as hints
from parishkit.stewardship import quality_hint_logs as logs
from parishkit.stewardship import quality_sharding as sharding

FIXTURES = Path(__file__).parent / "fixtures"
DATABASE = "tests/stewardship/database/"


def fixture(name):
    """A saved log excerpt's lines."""
    return (FIXTURES / name).read_text(encoding="utf-8").splitlines()


def test_shard_seconds_reads_each_partitions_tests_but_its_first():
    """Each partition's first test pays the schema, so it is set apart."""
    seconds, firsts = hints.shard_seconds(fixture("database-hints-shard-log.txt"))
    assert firsts == {
        f"{DATABASE}test_campaign_review_guards_postgresql.py"
        "::test_invalid_coverage_is_rejected_by_python_and_sql[manifest3]",
        f"{DATABASE}test_audit_context_postgresql.py"
        "::test_sql_member_source_diagnostic_privacy[context11-False]",
    }
    # Node IDs may hold spaces.
    spaced = (
        f"{DATABASE}test_report_pipeline_postgresql.py"
        "::test_the_next_send_matches_the_evaluator[a wholly skipped day, daily]"
    )
    assert seconds[spaced] == 0.025
    assert seconds[
        f"{DATABASE}test_definer_operators_postgresql.py"
        "::test_0179_changes_only_the_operators_of_each_earlier_body"
    ] == pytest.approx(1.068)
    assert len(seconds) == 5


def test_baseline_seconds_reads_each_parts_files_from_progress_lines():
    """A line's tests took the time since its part's previous line."""
    files, counts, cases = hints.baseline_seconds(
        fixture("database-hints-carrier-log.txt")
    )
    guards = f"{DATABASE}test_campaign_review_guards_postgresql.py"
    # Two lines: 14:16:19.761 (the blank line after collecting) to 20.944.
    assert files[guards] == pytest.approx(20.9444054 - 19.7613584)
    assert counts[guards] == 32
    # Part 3's lines run beside part 1's without mixing.
    bundle = f"{DATABASE}test_branding_bundle_mode_postgresql.py"
    assert files[bundle] == pytest.approx(22.1775787 - 20.9294407)
    assert counts[f"{DATABASE}test_retire_digests_postgresql.py"] == 15
    # The excerpt skips lines before test_ui_toggletip.py, whose line takes
    # that gap; test_upload.py's line is whole.
    assert files["tests/test_upload.py"] == pytest.approx(15.8835271 - 14.1263118)
    assert counts["tests/test_upload.py"] == 22
    assert cases == {
        "tests/test_child_start.py"
        "::test_package_code_starts_children_only_through_start_child": 22.18,
        "tests/stewardship/test_upgrade_script.py"
        "::test_local_mode_renders_the_mail_redirect": 8.87,
    }
    # The carrier's own database partition is read by shard_seconds alone.
    assert not any("boundary_audit" in path for path in files)
    seconds, _ = hints.shard_seconds(fixture("database-hints-carrier-log.txt"))
    assert list(seconds) == [
        f"{DATABASE}test_campaign_review_guards_postgresql.py"
        "::test_invalid_coverage_is_rejected_by_python_and_sql[manifest10]"
    ]


def test_baseline_seconds_sums_a_cases_setup_call_and_teardown():
    """The slowest list can name one case for each of its phases."""
    prefix = "2026-12-18T14:30:15.9Z [partition 2] [baseline 2/6] "
    node = "tests/test_a.py::test_x[1]"
    lines = [
        f"{prefix}{'=' * 10} slowest 20 durations {'=' * 10}",
        f"{prefix}5.00s setup    {node}",
        f"{prefix}20.50s call     {node}",
        f"{prefix}0.25s teardown {node}",
        f"{prefix}{'=' * 10} short test summary info {'=' * 10}",
        f"{prefix}9.00s call     tests/test_a.py::after_the_list",
    ]
    assert hints.baseline_seconds(lines)[2] == {node: 25.75}


def test_runner_factors_divide_out_each_runners_speed():
    """A runner twice as slow as another sees its seconds halved back."""
    samples = {
        "slow": {"a": 2.0, "b": 4.0, "tiny": 0.2},
        "fast": {"a": 1.0, "b": 2.0, "tiny": 0.0},
        "alone": {"c": 7.0},
    }
    factors = logs.runner_factors(samples)
    # Only keys of half a second or more that another job measured count.
    assert factors == pytest.approx({"slow": 4 / 3, "fast": 2 / 3, "alone": 1})
    assert logs.normalized_medians(samples, factors) == pytest.approx(
        {"a": 1.5, "b": 3.0, "tiny": 0.075, "c": 7.0}
    )


def test_runner_factors_hold_with_few_runs():
    """Three runs of four jobs, each dealing the same tests anew: the speeds
    come out as they were, not nearer to each other (#4411)."""
    deal = random.Random(4411)
    seconds = {f"test_{n}": deal.uniform(1, 9) for n in range(400)}
    speeds, samples = {}, {}
    for run in range(3):
        tests = list(seconds)
        deal.shuffle(tests)
        for job, speed in enumerate((0.7, 1.0, 1.0, 1.4)):
            speeds[(run, job)] = speed
            samples[(run, job)] = {t: seconds[t] * speed for t in tests[job::4]}
    assert logs.runner_factors(samples) == pytest.approx(speeds, rel=0.01)


def test_a_carriers_files_take_the_speed_of_its_database_tests():
    """A baseline file that met a slow runner in every run is not itself
    slow: the carrier's database tests, which other runners measured too,
    show that the runner was (#4411)."""
    stamp = "2026-12-30T10:00:{:02d}.0Z [partition {}]"
    logged = []
    # In each of two runs, carrier 1 is twice as slow as the two other jobs.
    # The partitions swap tests between the runs, but not their files.
    for run, swap in (("11", False), ("22", True)):
        for job, slow in ((1, 2), (2, 1), (4, 1)):
            own = {1: 2, 2: 1}.get(job, job) if swap else job
            lines = [
                f"{stamp.format(0, job)} .CI_PROGRESS x END "
                f"{DATABASE}test_j_postgresql.py::test_t{own}[{n}] elapsed={slow * 3}s"
                for n in range(4)
            ]
            if job <= 2:
                part = f"[baseline {job}/9]"
                lines += [
                    f"{stamp.format(0, job)} {part} collected 40 items",
                    f"{stamp.format(slow * 10, job)} {part}"
                    f" tests/test_c{job}.py .......... [ 50%]",
                ]
            logged.append((run, job, lines))
    _, files, _ = hints.Measurements(logged).measured()
    assert files["tests/test_c1.py"] == pytest.approx(files["tests/test_c2.py"])


def test_off_is_2739s_rule():
    """Off by more than 30% of the weight, or by more than 15 s."""
    assert hints.off(13.1, 10) and not hints.off(12.9, 10)
    assert hints.off(115.5, 100) and not hints.off(114, 100)
    assert hints.off(84, 100) and not hints.off(86, 100)


def test_rate_keeps_two_digits():
    """Rates are recorded as BASELINE_FILE_CASE_SECONDS writes them."""
    assert hints.rate(0.08333) == Fraction("0.083")
    assert hints.rate(6.54) == Fraction("6.5")
    assert hints.rate(12.4) == 12
    assert hints.rate(0) == Fraction("0.01")


def with_hints(**overrides):
    """The present hints with OVERRIDES, as fit_* take them."""
    return hints.current_hints() | overrides


def database_tests(module, count, seconds, function="test_t"):
    """COUNT measured tests of MODULE, each SECONDS."""
    return {f"{DATABASE}{module}::{function}[{n}]": seconds for n in range(count)}


def test_fit_database_applies_the_rule_to_each_kind_of_hint():
    """Cases, functions and modules refit when off, and nothing else moves."""
    old = with_hints(
        CASE_SECONDS={"test_case[a]": 10, "test_unmeasured[b]": 5},
        SLOW_TEST_SECONDS={"test_slow": 100, "test_close": 50},
        MODULE_SECONDS={"test_m_postgresql.py": 9, "test_same_postgresql.py": 2},
        DEFAULT_SECONDS=2,
    )
    tests = {
        f"{DATABASE}test_x_postgresql.py::test_case[a]": 20,
        f"{DATABASE}test_x_postgresql.py::test_slow[1]": 130,
        f"{DATABASE}test_x_postgresql.py::test_slow[2]": 131,
        f"{DATABASE}test_x_postgresql.py::test_close": 55,
        f"{DATABASE}test_x_postgresql.py::test_new_slow": 20.2,
        f"{DATABASE}test_plain_postgresql.py::test_new_but_quick": 14,
    }
    tests |= database_tests("test_m_postgresql.py", 10, 3)
    tests |= database_tests("test_many_postgresql.py", 40, 3)
    tests |= database_tests("test_same_postgresql.py", 5, 2)
    tests |= database_tests("test_plain_postgresql.py", 50, 2)
    new, notes = hints.fit_database(tests, old)
    assert new["CASE_SECONDS"] == {"test_case[a]": 20, "test_unmeasured[b]": 5}
    assert new["SLOW_TEST_SECONDS"] == {
        "test_slow": 131,
        "test_close": 50,
        "test_new_slow": 21,
    }
    # test_m is off by 60 s in all, test_many by 40 s; test_same equals the
    # default, and test_plain is 12 s over it.
    assert new["MODULE_SECONDS"] == {
        "test_m_postgresql.py": 3,
        "test_many_postgresql.py": 3,
    }
    assert new["DEFAULT_SECONDS"] == 2
    assert notes[("SLOW_TEST_SECONDS", "test_slow")] == "2 test(s), mean 130.5 s"
    # The present hints are left as they were.
    assert old["SLOW_TEST_SECONDS"] == {"test_slow": 100, "test_close": 50}


def test_fit_database_moves_the_default_and_refits_against_it():
    """Many modules a little over the default move the default instead."""
    old = with_hints(CASE_SECONDS={}, SLOW_TEST_SECONDS={}, MODULE_SECONDS={})
    tests = {}
    for n in range(10):
        tests |= database_tests(f"test_{n}_postgresql.py", 10, 2.6)
    new, _ = hints.fit_database(tests, old | {"DEFAULT_SECONDS": 2})
    assert new["DEFAULT_SECONDS"] == 3
    assert new["MODULE_SECONDS"] == {}


def test_fit_database_charges_a_snapshot_group_its_build(monkeypatch):
    """A SNAPSHOT_AFFINITY module's share of the build is not its tests'."""
    monkeypatch.setattr(
        sharding,
        "SNAPSHOT_AFFINITY",
        {"group": (60, (f"{DATABASE}test_g_postgresql.py",))},
    )
    old = with_hints(CASE_SECONDS={}, SLOW_TEST_SECONDS={}, MODULE_SECONDS={})
    tests = database_tests("test_g_postgresql.py", 10, 8)
    new, _ = hints.fit_database(tests, old | {"DEFAULT_SECONDS": 2})
    # 80 s less the 60 s build is 20 s, as weighed: no entry.
    assert new["MODULE_SECONDS"] == {}


def test_fit_baseline_applies_the_rule_to_cases_files_and_groups():
    """Case hints and rates refit when off; the default is the rest's mean."""
    old = {
        "BASELINE_CASE_SECONDS": {"test_hinted": 100},
        "BASELINE_FILE_CASE_SECONDS": {"tests/a/test_rate.py": Fraction(1)},
        "BASELINE_DEFAULT_SECONDS": Fraction(1, 44),
        "BASELINE_AFFINITY": {"group": (10, ("tests/a/test_group.py",))},
    }
    files = {
        "tests/a/test_rate.py": 20,
        "tests/a/test_new.py": 40,
        "tests/a/test_slowcase.py": 40,
        "tests/a/test_quick.py": 70,
        "tests/a/test_group.py": 40,
        "tests/a/test_edge.py": 18,
    }
    counts = {
        "tests/a/test_rate.py": 10,
        "tests/a/test_new.py": 100,
        "tests/a/test_slowcase.py": 5,
        "tests/a/test_quick.py": 1000,
        "tests/a/test_group.py": 10,
        "tests/a/test_edge.py": 10,
    }
    cases = {
        "tests/a/test_slowcase.py::test_big": 30,
        "tests/a/test_quick.py::test_hinted": 50,
        "tests/a/test_rate.py::test_ratepaid": 16,
    }
    new, notes = hints.fit_baseline(files, counts, cases, old)
    # A case in a file with a rate gets no hint of its own.
    assert new["BASELINE_CASE_SECONDS"] == {"test_hinted": 50, "test_big": 30}
    # A file without a rate gets one when off by 15 s or more: test_edge.py
    # is about 17.7 s over its ten cases' weight.
    assert new["BASELINE_FILE_CASE_SECONDS"] == {
        "tests/a/test_edge.py": Fraction("1.8"),
        "tests/a/test_new.py": Fraction("0.4"),
        "tests/a/test_rate.py": Fraction(2),
    }
    # What is left: test_slowcase.py's other four cases (10 s) and
    # test_quick.py's other 999 (20 s), 1,003 cases in 30 s.
    assert new["BASELINE_DEFAULT_SECONDS"] == Fraction(1, 33)
    # test_group.py's ten cases weigh 10/33 s; the rest of its 40 s is setup.
    assert new["BASELINE_AFFINITY"]["group"] == (40, ("tests/a/test_group.py",))
    assert "test_group.py" not in str(new["BASELINE_FILE_CASE_SECONDS"])
    assert notes[("BASELINE_FILE_CASE_SECONDS", "tests/a/test_new.py")] == (
        "100 case(s), 40.0 s"
    )


def test_baseline_collection_keeps_named_cases_and_affinity_functions():
    """Slow cases and grouped functions keep their IDs; the rest are numbered."""
    member = sharding.BASELINE_AFFINITY["test_build package scan"][1][0]
    build = member.split("::")[0]
    nodes = hints.baseline_collection(
        {"tests/test_a.py": 3, build: 400}, {"tests/test_a.py::test_slow": 20}
    )
    assert nodes[:3] == [
        "tests/test_a.py::test_slow",
        "tests/test_a.py::case-0",
        "tests/test_a.py::case-1",
    ]
    assert member in nodes and len(nodes) == 403 and len(set(nodes)) == 403


def test_replay_places_every_test_once_and_takes_each_jobs_longest():
    """Every database test lands in one partition and every file in one part."""
    tests = {}
    for n in range(40):
        tests |= database_tests(f"test_r{n}_postgresql.py", 5, 1 + n % 3)
    counts = {f"tests/test_b{n}.py": 10 + n for n in range(12)}
    files = {path: float(count) for path, count in counts.items()}
    nodes = sorted(tests)
    layout = hints.split(
        hints.current_hints(), nodes, hints.baseline_collection(counts, {})
    )
    placed = [node for share in layout[0].values() for node in share]
    assert sorted(placed) == nodes
    assert sorted(path for share in layout[1].values() for path in share) == sorted(
        counts
    )
    result = hints.replay(layout, tests, files, {})
    assert len(result) == sharding.job_count(sharding.DATABASE_PARTITIONS)
    pieces = [piece for _, _, job in result for piece in job]
    # A carrier's partition, like its parts, starts only after its split.
    split = {
        f"partition {n}": hints.BASELINE_SPLIT
        for n in range(1, sharding.BASELINE_CARRIERS + 1)
    }
    assert {
        name: pytest.approx(seconds - hints.PARTITION_FIXED - split.get(name, 0))
        for name, seconds in pieces
        if name.startswith("partition")
    } == {f"partition {n}": sum(map(tests.get, s)) for n, s in layout[0].items()}
    baseline = sum(
        s - hints.BASELINE_SPLIT - hints.PART_FIXED for n, s in pieces if n[0] == "b"
    )
    assert baseline == pytest.approx(sum(files.values()))
    label, seconds, job = result[0]
    assert label == "1 (carrier: partition 1, baseline parts 1, 4, 7)"
    assert seconds == max(s for _, s in job)
    assert result[3][0] == "4 (partitions 4 to 6)"


def test_proposal_prints_only_what_changes():
    """Each changed entry: the old line, then the new with its note."""
    old = {name: {} for name in hints.HINTS} | {
        "SLOW_TEST_SECONDS": {"test_kept": 20, "test_gone": 9},
        "DEFAULT_SECONDS": 2,
        "BASELINE_FILE_CASE_SECONDS": {"tests/test_a.py": Fraction(1)},
        "BASELINE_DEFAULT_SECONDS": Fraction(1, 44),
        "BASELINE_AFFINITY": {"scan": (34, ("tests/test_b.py",))},
    }
    new = old | {
        "SLOW_TEST_SECONDS": {"test_kept": 20, "test_added": 30},
        "DEFAULT_SECONDS": 3,
        "BASELINE_FILE_CASE_SECONDS": {"tests/test_a.py": Fraction("1.5")},
        "BASELINE_DEFAULT_SECONDS": Fraction(1, 50),
        "BASELINE_AFFINITY": {"scan": (40, ("tests/test_b.py",))},
    }
    notes = {("SLOW_TEST_SECONDS", "test_added"): "1 test(s), mean 29.5 s"}
    assert hints.proposal(old, new, notes) == [
        "# SLOW_TEST_SECONDS: 2 change(s)",
        '+    "test_added": 30,  # 1 test(s), mean 29.5 s',
        '-    "test_gone": 9,',
        "-DEFAULT_SECONDS = 2",
        "+DEFAULT_SECONDS = 3",
        "# BASELINE_FILE_CASE_SECONDS: 1 change(s)",
        '-    "test_a": "1",',
        '+    "test_a": "1.5",',
        "-BASELINE_DEFAULT_SECONDS = Fraction(1, 44)",
        "+BASELINE_DEFAULT_SECONDS = Fraction(1, 50)",
        "# BASELINE_AFFINITY: 1 change(s)",
        '-    "scan": (34, ...),',
        '+    "scan": (40, ...),',
    ]
    assert hints.proposal(old, old, notes) == []


def synthetic_logs(run, slow=1.0):
    """One full run's shard job logs: every job a database partition, and
    the carriers baseline parts. SLOW scales every second."""
    jobs = sharding.job_count(sharding.DATABASE_PARTITIONS)
    result = []
    for job in range(1, jobs + 1):
        stamp = "2026-12-18T10:00:00.0000000Z"
        lines = [
            f"{stamp} [partition {job}] .CI_PROGRESS x END "
            f"{DATABASE}test_schema_postgresql.py::test_first[{job}] elapsed=50s"
        ]
        for n in range(4):
            node = f"{DATABASE}test_j{job}_postgresql.py::test_t[{n}]"
            lines.append(
                f"{stamp} [partition {job}] .CI_PROGRESS x END {node}"
                f" elapsed={(n + 1) * slow}s"
            )
        if job <= sharding.BASELINE_CARRIERS:
            prefix = f"[partition {job}] [baseline {job}/9]"
            lines.append(f"2026-12-18T10:00:00.0Z {prefix} collected 40 items")
            for n in range(4):
                lines.append(
                    f"2026-12-18T10:00:{2 * (n + 1) * slow:04.1f}Z {prefix}"
                    f" tests/test_c{job}{n}.py .......... [ 50%]"
                )
        result.append((f"{run}-{job}", lines))
    return result


def test_main_fetches_full_runs_and_prints_the_proposal_and_replay(
    tmp_path, monkeypatch, capsys
):
    """The command fetches with gh, fits, replays, and leaves one run out."""
    fetched = []
    # A test only run 11 measured, which the fold leaving run 11 out must
    # not see.
    own = f"{DATABASE}test_own_postgresql.py::test_only_in_11"

    def fetch(runs, prefix, cache, successful, latest):
        assert prefix == "stewardship-postgresql-shard" and successful and latest
        fetched.extend(runs)
        result = []
        for run, slow in zip(runs, (1.0, 2.0), strict=True):
            for name, lines in synthetic_logs(run, slow):
                if name == "11-3":
                    lines.append(f"[partition 3] .CI_PROGRESS x END {own} elapsed=4s")
                path = tmp_path / f"{name}.log"
                path.write_text("\n".join(lines) + "\n", encoding="utf-8")
                result.append((run, {"id": name}, path))
        return result

    fitted = []
    real_fit = hints.fit

    def fit(tests, *args):
        fitted.append(set(tests))
        return real_fit(tests, *args)

    monkeypatch.setattr(hints, "fetch_logs", fetch)
    monkeypatch.setattr(hints, "fit", fit)
    hints.main(["11", "22", "--cache", str(tmp_path)])
    out = capsys.readouterr().out.splitlines()
    assert fetched == ["11", "22"]
    # The fit on every run, then the folds leaving out run 11, then 22.
    assert [own in tests for tests in fitted] == [True, False, True]
    # Each runner's speed is divided out: the tests took 1.5 to 6 s on the
    # median runner, 3.75 s on average, so only the default moves. The
    # partitions' first tests (50 s) are not measured.
    assert not any("test_j" in line or "test_first" in line for line in out)
    assert "+DEFAULT_SECONDS = 4" in out
    assert "+BASELINE_DEFAULT_SECONDS = Fraction(1, 3)" in out
    assert any(line.startswith("# The database estimates total") for line in out)
    assert "| Job | Before | After |" in out
    assert any(line.startswith("| 1 (carrier: partition 1,") for line in out)
    assert any(line.startswith("Ordinary partitions: ") for line in out)
    assert any(line.startswith("- run 11: ") for line in out)
    assert any(line.startswith("- run 22: ") for line in out)
    # No slowest-20 list names a case hint, so each may be stale.
    stale = next(iter(sharding.BASELINE_CASE_SECONDS))
    assert f"# {stale!r} is in no slowest-20 list: consider removing it" in out


def test_main_refuses_a_run_that_is_not_full(tmp_path, monkeypatch, capsys):
    """A narrowed run's jobs measure only some tests, so it is refused."""
    path = tmp_path / "one.log"
    path.write_text("", encoding="utf-8")
    monkeypatch.setattr(
        hints, "fetch_logs", lambda *args, **kwargs: [("11", {"id": 1}, path)]
    )
    with pytest.raises(SystemExit) as raised:
        hints.main(["11"])
    assert raised.value.code == 1
    assert "Not full runs" in capsys.readouterr().err


@pytest.mark.parametrize("event", ["pull_request", "workflow_dispatch"])
def test_main_refuses_a_pull_requests_run(tmp_path, monkeypatch, capsys, event):
    """A pull request that ran every shard job still measured no coverage
    (#4088), so its seconds are no full run's. The event comes from the
    run's own record; the same jobs of a dispatched run reach the fit."""

    class Fitted(Exception):
        """The refit began."""

    def fit(*args):
        raise Fitted

    count = sharding.job_count(sharding.DATABASE_PARTITIONS)
    listed = [shard_job(n, n, "success", 1) for n in range(1, count + 1)]
    stub_gh(monkeypatch, {1: listed}, event)
    monkeypatch.setattr(hints, "fit", fit)
    refused = event == "pull_request"
    with pytest.raises(SystemExit if refused else Fitted) as raised:
        hints.main(["11", "--cache", str(tmp_path)])
    if refused:
        assert raised.value.code == 1
        error = capsys.readouterr().err
        assert "Pull request runs" in error and error.endswith("(jobs=all): 11\n")


def shard_job(job_id, shard, conclusion, started):
    """One job as the attempts' job list gives it."""
    return {
        "id": job_id,
        "name": f"stewardship-postgresql-shard ({shard})",
        "conclusion": conclusion,
        "started_at": f"2026-12-18T02:{started:02d}:00Z",
    }


def stub_gh(monkeypatch, jobs, event="workflow_dispatch"):
    """Answer gh as the API would for EVENT's run whose attempts list JOBS.

    Return the list of calls made.
    """
    calls = []

    def gh(*args):
        calls.append(args)
        if args[-1].endswith("/logs"):
            return f"log of {args[-1]}"
        if args[1] == "--paginate":
            attempt = int(args[2].split("/attempts/")[1].split("/")[0])
            return "".join(json.dumps(job) + "\n" for job in jobs[attempt])
        return json.dumps({"run_attempt": len(jobs), "event": event})

    monkeypatch.setattr(logs, "gh", gh)
    return calls


def test_fetch_logs_lists_every_attempt_and_reuses_saved_logs(tmp_path, monkeypatch):
    """Jobs come from each attempt; a saved log is not fetched again."""
    calls = stub_gh(
        monkeypatch,
        {
            1: [
                shard_job(10, 1, "failure", 1),
                {**shard_job(11, 1, "success", 1), "name": "validate"},
            ],
            2: [shard_job(20, 1, "success", 30)],
        },
    )
    (tmp_path / "7").mkdir()
    (tmp_path / "7" / "20.log").write_text("saved", encoding="utf-8")
    every = logs.fetch_logs([7], "stewardship-postgresql-shard", tmp_path)
    assert [(run, job["id"], job["attempt"]) for run, job, _ in every] == [
        ("7", 10, 1),
        ("7", 20, 2),
    ]
    assert every[1][2].read_text(encoding="utf-8") == "saved"
    fetched = [args[-1] for args in calls if args[-1].endswith("/logs")]
    assert fetched == ["repos/{owner}/{repo}/actions/jobs/10/logs"]
    successful = logs.fetch_logs([7], "stewardship-postgresql-shard", tmp_path, True)
    assert [job["id"] for _, job, _ in successful] == [20]


def test_fetch_logs_skips_a_reruns_copies_of_succeeded_jobs(tmp_path, monkeypatch):
    """After "Re-run failed jobs", attempt 2 lists the jobs that had already
    succeeded again, under new IDs with the same start time (run
    50206536283). Each job is kept once; the latest attempt alone lists
    every job of the run."""
    calls = stub_gh(
        monkeypatch,
        {
            1: [shard_job(10, 1, "success", 1), shard_job(11, 2, "failure", 1)],
            2: [shard_job(20, 1, "success", 1), shard_job(21, 2, "success", 40)],
        },
    )
    every = logs.fetch_logs([7], "stewardship-postgresql-shard", tmp_path)
    assert [job["id"] for _, job, _ in every] == [10, 11, 21]
    calls.clear()
    latest = logs.fetch_logs(
        [7], "stewardship-postgresql-shard", tmp_path, successful=True, latest=True
    )
    assert [(job["id"], job["attempt"]) for _, job, _ in latest] == [(20, 2), (21, 2)]
    # Only the latest attempt's job list is read.
    listed = [args[2] for args in calls if args[1] == "--paginate"]
    assert listed == ["repos/{owner}/{repo}/actions/runs/7/attempts/2/jobs"]


def test_unfindable_follows_the_baseline_hint_guard(tmp_path, monkeypatch):
    """A new case hint needs ``def NAME(`` in a test file and its id in a
    file defining NAME, as test_every_baseline_hint_names_a_real_test
    checks; a present hint is not checked again."""
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_x.py").write_text(
        'IDS = ["alpha"]\n\ndef test_real_longer(x):\n    pass\n', encoding="utf-8"
    )
    (tmp_path / "tests" / "test_y.py").write_text(
        'OTHER = "beta"\n\ndef test_real_longer2():\n    pass\n', encoding="utf-8"
    )
    monkeypatch.setattr(hints, "ROOT", tmp_path)
    present = next(iter(sharding.BASELINE_CASE_SECONDS))
    new = {
        present: 1,
        "test_real_longer[alpha]": 20,
        "test_real_longer[beta]": 20,
        "test_real_longer[case-7]": 20,
        "test_real": 20,
    }
    assert hints.unfindable({"BASELINE_CASE_SECONDS": new}) == [
        "test_real",
        "test_real_longer[beta]",
        "test_real_longer[case-7]",
    ]
    assert hints.unfindable(hints.current_hints()) == []


def test_stale_case_hints_names_hints_no_slowest_list_measured():
    """A hinted case that became fast drops out of the slowest-20 lists."""
    old = {"BASELINE_CASE_SECONDS": {"test_slow[a]": 30, "test_fast": 40}}
    cases = {"tests/test_a.py::test_slow[a]": 31.0}
    assert hints.stale_case_hints(old, cases) == ["test_fast"]


def test_gh_retries_a_failed_call(monkeypatch):
    """The API sometimes answers 502; gh tries again. No process starts."""
    answers = [(1, "", "HTTP 502"), (0, "ok", "")]
    started = []

    class Child:
        """A finished gh, as start_child would return it."""

        def __init__(self, command, **options):
            started.append((command, options["text"]))
            self.returncode, self.output, self.error = answers.pop(0)

        def communicate(self):
            return self.output, self.error

    monkeypatch.setattr(logs, "start_child", Child)
    monkeypatch.setattr(logs, "GH_POLICY", logs.RetryPolicy(initial_delay=0))
    assert logs.gh("api", "x") == "ok"
    assert started == [(["gh", "api", "x"], True)] * 2
    # Out of tries, the last failure is the cause.
    answers[:] = [(1, "", "HTTP 502")] * 3
    with pytest.raises(RetryError) as raised:
        logs.gh("api", "x")
    assert raised.value.last_exception.stderr == "HTTP 502"
