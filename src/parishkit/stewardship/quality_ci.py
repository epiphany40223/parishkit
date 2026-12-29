"""Parallel CI coverage with complete, same-source execution evidence.

Each shard runs against its own PostgreSQL cluster and Valkey, on separate
CI runners or isolated local disposable services. Never run shards
concurrently against a shared cluster: SQL roles and schemas are cluster-wide
test fixtures. A CI job packs several shards onto one runner (`run_job`), each
with its own Valkey service and its own PostgreSQL cluster, which the job
starts itself (`quality_template`), on its own ports. The ordinary quality
command remains the serial, all-in-one developer gate.
"""

import hashlib
import json
import os
import re
import signal
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed, wait
from pathlib import Path

from coverage import Coverage, CoverageData
from coverage.exceptions import CoverageException

from parishkit.child_start import start_child

from . import quality_process
from . import quality_template as template
from .arguments import StewardshipArgumentParser
from .quality import FLOOR, coverage_percentages, load_scope
from .quality_pytest import STACK_DUMP_SIGNAL
from .quality_select import SNAPSHOT_USE, TEMPLATE_USE, build_map, file_contexts
from .quality_sharding import (
    PARTITIONS_PER_JOB,
    carriers,
    job_count,
    partition,
    split_baseline,
    tree_digest,
)

DATABASE_TESTS = "tests/stewardship/database"
# The credential-free baseline: the whole suite under the test settings,
# which skip the database tests.
BASELINE_TESTS = "tests"
# Parts the baseline is split into, run at once beside the database tests
# of the carrier partitions (quality_sharding.carriers), each part with its
# own SHARD_TIMEOUT (#1205). Three beside a database run fill a carrier's
# four CPUs: a fourth there made none of them shorter (#2707). So when a part
# nears its deadline, refit the hints, then add a carrier and its parts, as
# #3856 did when one of six was stopped. combine requires every part's
# evidence. docs/guides/stewardship-test-efficiency.md ("PostgreSQL partition
# packing") has the measurements behind this and SHARD_TIMEOUT.
BASELINE_PARTS = 9
# Collecting the whole baseline took about 35 s locally for 27,677 tests,
# and about 53 s for 48,893 from a fresh checkout in December 2026. In CI,
# 73 to 112 s for about 65,400 in fourteen runs of 2026-12-16 and 17, and
# 82 to 147 s for about 81,000 in twelve runs of 2026-12-24.
BASELINE_COLLECTION_SECONDS = 5 * 60
# What a carrier collects in processes of their own, beside one for the rest
# of the baseline (carrier_collection, #3856). Collecting is nearly all
# compiling and importing test files, on one CPU while a carrier's other
# three are almost idle.
BASELINE_APART = (DATABASE_TESTS, "tests/stewardship/browser")
# The split a carrier computes for itself when not given one (#2789).
BASELINE_SPLIT = "baseline-split.json"
# Each pytest child's deadline: a partition's database run, and each
# baseline part beside a carrier's. It absorbs slow runners, not a slower
# suite: when report_margins' warnings become regular, add partitions
# (quality_sharding.DATABASE_PARTITIONS), as #1529, #2065, #3365 and #4209
# did; for a baseline part see BASELINE_PARTS. With #4209's sixteen jobs the
# slowest ordinary partition of a full run takes about 1,000 s on a median
# runner, so one about 1.7 times slower reaches this; under 1% of runners
# took over 1.6 times as long. Sixteen of the twenty runners is as far as the
# count goes: next, make tests cheaper. Pull requests have more room
# (PULL_REQUEST_PARTITIONS).
SHARD_TIMEOUT = 30 * 60
# The CI jobs that share the baseline when no shard runs it (alone_parts,
# #3573): stewardship-baseline and validate.
ALONE_JOBS = 2
# Each baseline part's deadline when validate and stewardship-baseline run
# them in place of the carriers, because the database group is skipped
# (run_baseline, #2860). All of them on validate's four CPUs, beside its fast
# contracts, came to 97% of this, so two jobs share them (#3573): in a run of
# 2026-12-24 they took 281 to 664 s. Both jobs' 35-minute limits leave room
# for the steps around the parts. Like SHARD_TIMEOUT it absorbs slow runners:
# when report_margins warns, add a job (ALONE_JOBS) to ci.yml, which the
# stewardship-postgresql gate's list of halves must then name too. More parts
# (BASELINE_PARTS) alone would put more processes on each of the two jobs.
ALONE_TIMEOUT = 26 * 60
# The share of SHARD_TIMEOUT at which a child that still passed is flagged:
# the job log gets a `::warning::` annotation and its summary a margin table,
# but the job never fails for it. The deadline was retuned five times after a
# child was killed at it (#1200, #1529, #2065, #2508, #2707); a baseline part
# took 1,790 s in a green run before the one that failed. A warning at 80%
# (1,440 s) leaves room to retune before the next slow runner turns the
# warning into a failure (docs/guides/stewardship-test-efficiency.md). Since
# #4088 only full runs measure coverage and come near the limit: read theirs.
MARGIN_WARNING_FRACTION = 0.8
# Each shard's per-child elapsed times, in its output directory, for the job
# to report (report_margins).
TIMINGS_FILE = "timings.json"
# CI's Valkey services and job-started PostgreSQL clusters publish host
# ports below Linux's ephemeral range (32768-60999). Inside it, any outbound
# connection open on the host (for example during the image pulls) can hold
# the port at the moment
# Docker binds it, and the job fails before any step (#2085). The local
# defaults (55432 and 56379 in the test settings) stay as they are: `job` is
# CI-only and always sets both ports. Valkey port 56380 stays unused: the
# unavailable-service tests rely on nothing listening there.
POSTGRES_PORT = 25432
VALKEY_PORT = 26379
RESERVED_VALKEY_PORT = 56380
# The per-test stack dump only diagnoses a hang; SHARD_TIMEOUT is what fails
# one. Keep it well above the longest legitimate case and well below the shard
# deadline, or it can never fire first. The contract test derives that lower
# bound from the measured hints in quality_sharding, so a slower hint forces
# this value to be reconsidered. The one that read every Admin page took 179
# to 414 s until it was split (#3367), so that a five-minute dump fired during
# it on slow runners (#3365). The 5,000-Family reference-load test has
# completed in 77 to 120.1 seconds depending on the hosted runner. Twice the
# former 120-second dump fired during it: the traceback was cut off mid-line
# and the child died from SIGSEGV with every test passing. Both were killed at
# that mark, so "over 120 seconds" is only a lower bound on the slowest run.
# That dump was pytest's faulthandler_timeout, which reads running threads'
# frames without the GIL and crashed again in #2675. The children now take
# quality_pytest.StackDump's dump instead, which holds the GIL (#2688).
STACK_DUMP_SECONDS = 10 * 60


def environment():
    """Exclude ambient pytest/coverage selection while flushing child output."""
    result = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("PYTEST_", "COVERAGE_", "COV_CORE_"))
    }
    result["PYTHONUNBUFFERED"] = "1"
    return result


def outside(root, path):
    """Require external artifacts so generated measurements cannot be committed."""
    result = path.resolve()
    if result.is_relative_to(root):
        raise ValueError("CI artifacts must be outside the repository")
    return result


def collection(root, target, *options, timeout, apart=(), on_start=None):
    """Independently collect ``target``'s node IDs without starting services.

    ``options`` are extra pytest options, such as ``--require-no-skips``.
    The IDs come back sorted, and a duplicate or empty collection fails.
    So does one that left out a ``container_only`` file under ``target``
    which the manifest names (``missing_container_only``). ``apart`` names
    directories under ``target`` to leave out, because the caller collects
    them separately, and ``on_start`` gets the collector's ``Popen``
    (``carrier_collection``).
    """
    started = time.monotonic()
    try:
        # quality_process.run, not subprocess.run, whose timeout KILLs the
        # pytest process alone: the collector gets a session of its own, and
        # past its limit its group gets TERM, a grace, then KILL (PS-R-004,
        # PS-R-013, #2671).
        result = quality_process.run(
            [
                sys.executable,
                "-m",
                "pytest",
                "--ds=parishkit.stewardship.settings.test",
                "--collect-only",
                *options,
                *(f"--ignore={directory}" for directory in apart),
                "--collection-manifest",
                "-q",
                target,
            ],
            cwd=root,
            env=environment(),
            capture_output=True,
            text=True,
            timeout=timeout,
            on_start=on_start,
        )
    except subprocess.TimeoutExpired as error:
        # Say what was stopped, its limit and how long it ran, with the end
        # of whatever it printed (quality_process.run has already stopped
        # its group).
        output = "".join(
            text.decode("utf-8", "replace") if isinstance(text, bytes) else text
            for text in (error.stdout, error.stderr)
            if text
        )
        print(output[-12000:], file=sys.stderr)
        print(
            f"ERROR: stopped collecting {target} after "
            f"{time.monotonic() - started:.0f}s (limit {timeout:.0f}s)",
            file=sys.stderr,
            flush=True,
        )
        raise
    if result.returncode:
        # This is the credential-free test collector, not runtime/provider I/O.
        # Keep its import/collection failure visible without dumping full logs.
        print((result.stdout + result.stderr)[-12000:], file=sys.stderr)
        # A carrier runs three at once; those it then stops end here as well.
        print(
            f"ERROR: collecting {target} ended with status {result.returncode}",
            file=sys.stderr,
            flush=True,
        )
        result.check_returncode()
    prefix = "PARISHKIT_TEST_NODEIDS="
    manifests = [
        line[len(prefix) :]
        for line in result.stdout.splitlines()
        if line.startswith(prefix)
    ]
    if len(manifests) != 1:
        raise ValueError("Missing unique collection manifest")
    nodes = json.loads(manifests[0])
    if (
        not isinstance(nodes, list)
        or not nodes
        or any(not isinstance(node, str) for node in nodes)
    ):
        raise ValueError("Invalid test collection")
    partition(nodes, 1, 1)
    if missing := missing_container_only(result.stdout, target, nodes, apart):
        raise ValueError(
            "The collection left out container_only test files, or held "
            "none of their tests: "
            + ", ".join(missing)
            + " (lost PARISHKIT_CONTAINER_TESTS=1 on Linux, or a module-level "
            "skip such as importorskip)"
        )
    return sorted(nodes)


def missing_container_only(output, target, nodes, apart=()):
    """The listed ``container_only`` files under ``target`` that a
    collection's ``nodes`` hold no test of (PS-R-018, #2890), but for those
    under ``apart``, whose own collection answers for them.

    tests/conftest.py's ``--collection-manifest`` prints the listed files
    of the run's product as one ``PARISHKIT_CONTAINER_ONLY_FILES=`` line.
    Outside a test container its gate leaves those files out before import,
    so a CI collection that lost the gate's variable would silently hold
    none of them; a missing or malformed line fails too. (A rootdir that
    does not hold the listed files makes the collector itself fail, rather
    than print an empty list.)
    """
    prefix = "PARISHKIT_CONTAINER_ONLY_FILES="
    lines = [
        line[len(prefix) :] for line in output.splitlines() if line.startswith(prefix)
    ]
    if len(lines) != 1:
        raise ValueError("Missing unique container_only file list")
    files = json.loads(lines[0])
    if not isinstance(files, list) or any(not isinstance(f, str) for f in files):
        raise ValueError("Invalid container_only file list")
    held = {node.split("::", 1)[0] for node in nodes}
    return [
        name
        for name in files
        if (name == target or name.startswith(target.rstrip("/") + "/"))
        and not any(name.startswith(directory + "/") for directory in apart)
        and name not in held
    ]


def database_collection(root):
    """Independently collect the full database universe without starting services."""
    nodes = collection(root, DATABASE_TESTS, "--require-no-skips", timeout=120)
    if any(not node.startswith(DATABASE_TESTS + "/") for node in nodes):
        raise ValueError("Invalid database collection")
    return nodes


def baseline_collection(root):
    """Independently collect the whole unsplit non-database baseline (#1205)."""
    return collection(root, BASELINE_TESTS, timeout=BASELINE_COLLECTION_SECONDS)


def carrier_collection(root):
    """The node IDs of ``baseline_collection``, collected side by side.

    One pytest process each for the BASELINE_APART directories, and one for
    everything else: that one collects the same whole suite and is told to
    ignore exactly those directories, so no test file is in none of them.
    One in two would be a duplicate, which ``split_baseline`` refuses. Each
    has the whole collection's limit. An interrupt, or the first collector
    to fail, stops those still running.

    Only carriers use it. The split they make is compared with validate's,
    from one collection of the unsplit suite (the stewardship-postgresql
    gate, and ``combine``), so a difference between the two ways of
    collecting fails the run rather than leaving a test out.
    """
    apart = [name for name in BASELINE_APART if (root / name).is_dir()]
    running, cancel, guard = [], threading.Event(), threading.Lock()

    def started(process):
        """Record a collector; stop it at once if already cancelled."""
        with guard:
            running.append(process)
            late = cancel.is_set()
        if late:
            quality_process.stop_groups([process])

    with ThreadPoolExecutor(max_workers=1 + len(apart)) as pool:
        try:
            futures = [
                pool.submit(
                    collection,
                    root,
                    target,
                    timeout=BASELINE_COLLECTION_SECONDS,
                    apart=left,
                    on_start=started,
                )
                for target, left in [(BASELINE_TESTS, apart), *((n, ()) for n in apart)]
            ]
            return sorted(n for done in as_completed(futures) for n in done.result())
        except BaseException:
            with guard:
                cancel.set()
                late = list(running)
            quality_process.stop_groups(late)
            raise


def collect_baseline_split(root, *, carrier=False):
    """Collect the whole baseline once and return its part split.

    ``quality_sharding.split_baseline``'s document, bound to this tree's
    digest. A ``carrier`` collects it side by side (``carrier_collection``),
    every other caller in one process, as the reference for the carriers'.
    """
    digest = tree_digest(root)
    nodes = carrier_collection(root) if carrier else baseline_collection(root)
    split = {"tree": digest, **split_baseline(nodes, BASELINE_PARTS)}
    if tree_digest(root) != digest:
        raise ValueError("Repository changed during the baseline split")
    return split


def write_baseline_split(root, path, *, carrier=False):
    """Write ``collect_baseline_split``'s document to ``path``.

    With the new file ``path`` (outside the checkout) each baseline part
    collects only its own files (#2789). CI's validate job writes it for
    ``combine``; a carrier or ``run_baseline`` not given one, as in CI
    (#3334), writes its own. Return the number of tests split.
    """
    path = outside(root, path)
    split = collect_baseline_split(root, carrier=carrier)
    with path.open("x", encoding="utf-8") as stream:
        json.dump(split, stream)
    return split["universe"]["count"]


def check_baseline_split(root, path, digest):
    """Require ``path`` to be this tree's split into BASELINE_PARTS parts.

    Each part checks its own files and tests against the split; this only
    turns a split for another tree or part count into a clear error before
    any part starts. Return the split file's resolved path.
    """
    path = outside(root, path)
    split = json.loads(path.read_text(encoding="utf-8"))
    if (
        split["tree"] != digest
        or split["parts"] != BASELINE_PARTS
        or len(split["split"]) != BASELINE_PARTS
    ):
        raise ValueError("The baseline split is not for this tree and part count")
    return path


def baseline_evidence(directory, part):
    """Where baseline part ``part`` writes its execution receipt."""
    return directory / f"baseline-{part}.json"


def baseline_label(part):
    """Name a baseline part in log prefixes and timeout messages."""
    return f"baseline {part}/{BASELINE_PARTS}"


def dealt_parts(index, holders):
    """Return the baseline parts holder ``index`` of ``holders`` runs.

    They are dealt out in turn, so the heaviest parts, which
    ``baseline_partition`` fills first, land on different runners (#2707).
    An index that is no holder's runs none.
    """
    return [
        part
        for part in range(1, BASELINE_PARTS + 1)
        if (part - 1) % holders == index - 1
    ]


def baseline_parts(index, count):
    """Return the baseline parts partition ``index`` of ``count`` runs: a
    carrier's (``quality_sharding.carriers``) share, or none."""
    return dealt_parts(index, carriers(count))


def alone_parts(index):
    """Return the baseline parts job ``index`` of ALONE_JOBS runs when no
    shard runs any. Fewer jobs than carriers share them: without coverage
    or a database run beside them the parts take little over half as long."""
    return dealt_parts(index, ALONE_JOBS)


def child_status(result):
    """Return a shell-safe status, naming a fatal signal instead of hiding it.

    A negative return code passed to SystemExit surfaces as an unexplained
    value such as 245. Say what killed the child, and that a traceback cut off
    just above is the known stack-dump hazard rather than a test failure.
    """
    if result.returncode < 0:
        try:
            name = signal.Signals(-result.returncode).name
        except ValueError:
            name = f"signal {-result.returncode}"
        print(
            f"CI shard child was killed by {name}. A stack dump cut off above "
            "this line means the hang diagnostic itself crashed the interpreter.",
            file=sys.stderr,
            flush=True,
        )
        return 1
    return result.returncode


# After a timed-out child is sent STACK_DUMP_SIGNAL, how long it has to write
# every thread's stack before it is sent SIGABRT. A child that dumped keeps
# running, so this is always waited out in full.
STACK_DUMP_GRACE_SECONDS = 5
# After a timed-out child is sent SIGABRT, how long its faulthandler may take
# to write every thread's stack before the child is killed outright.
ABORT_GRACE_SECONDS = 10


def stop_late_child(process):
    """Have a child past its deadline dump its stacks safely, then end it.

    ``process`` is the runner's own ``Popen``, started in a session of its
    own (``run_child``). STACK_DUMP_SIGNAL asks for quality_pytest.StackDump's
    dump, which holds the GIL, so it cannot crash on a frame another thread
    is changing (#2688). SIGABRT then ends the child; if that handler never
    ran (its main thread stuck in C), faulthandler's own fatal-signal dump is
    the fallback. Once the child has exited, or ABORT_GRACE_SECONDS after
    SIGABRT, its whole group gets KILL, so servers its tests started end
    too, and the child is reaped (quality_process).

    A recorded departure from PS-R-013 (process-safety spec): the first
    signals are SIGUSR1 then SIGABRT, not TERM, and they go to the child
    alone, not its group (PS-R-004), because both ask the pytest child
    itself for a dump; sent to a group they would reach every server a
    test started (gunicorn reopens its logs on SIGUSR1, and SIGABRT would
    core-dump them). Only the final KILL goes to the group (#2671, I1).
    They are sent with ``os.kill`` rather than ``Popen.send_signal``, which
    polls first and so could reap the child before its group is killed
    (PS-R-009).
    """
    for number, grace in (
        (STACK_DUMP_SIGNAL, STACK_DUMP_GRACE_SECONDS),
        (signal.SIGABRT, ABORT_GRACE_SECONDS),
    ):
        quality_process.signal_leader(process, number)
        if quality_process.leader_exited(process, grace):
            break
    quality_process.kill_and_reap([process])


def run_child(
    arguments,
    *,
    phase,
    timeout,
    prefix=None,
    lock=None,
    on_start=None,
    timings=None,
    **options,
):
    """Run one shard pytest child; at its deadline, dump its stacks and say so.

    ``subprocess.run(timeout=...)`` SIGKILLs a late child, so no stack dump
    runs and the job log showed only "incomplete or invalid" (#961). This
    has the child, a pytest run with ``--ci-stack-dump``, write every
    thread's stack to the job log first, then ends it (``stop_late_child``).
    Before re-raising ``TimeoutExpired``, it prints which ``phase`` was
    stopped, its limit and the elapsed time. Any other interruption stops
    the child's group with TERM, a grace and KILL (quality_process).

    The child runs in a session of its own, so its group, which holds any
    server a test started, can be stopped with it (PS-R-004, #2671 I1).

    With a ``prefix`` (and the ``lock`` its sibling children share), the
    child's output, stack dump included, is relayed whole line by line with
    that prefix, so children running at once never splice their partial
    progress lines together (#1200). ``on_start``, if given, is called with
    the started ``Popen``, so a sibling can stop this child early.
    ``timings``, if given, maps ``phase`` to the child's elapsed seconds
    once it exits on its own (not when stopped), for ``report_margins``.
    """
    started = time.monotonic()
    if prefix is not None:
        options |= {"stdout": subprocess.PIPE, "stderr": subprocess.STDOUT}
    # start_child: default signal state and an empty mask (PS-R-003).
    process = start_child(arguments, start_new_session=True, **options)
    if on_start is not None:
        on_start(process)
    thread = None
    if prefix is not None:
        thread = threading.Thread(
            target=relay, args=(process.stdout, prefix, lock), daemon=True
        )
        thread.start()

    def drained():
        """Let the relay finish the child's last lines, such as its stack dump."""
        if thread is not None:
            thread.join(timeout=RELAY_DRAIN_SECONDS)

    try:
        code = process.wait(timeout=timeout)
        if timings is not None:
            timings[phase] = time.monotonic() - started
        drained()
        return subprocess.CompletedProcess(arguments, code)
    except subprocess.TimeoutExpired:
        stop_late_child(process)
        drained()
        print(
            f"ERROR: CI shard timeout: stopped the {phase} pytest run after "
            f"{time.monotonic() - started:.0f}s (limit {timeout:.0f}s). Its "
            "thread stacks are dumped above; in the database run, the last CI_PROGRESS "
            "START without an END also names the test that was running.",
            file=sys.stderr,
            flush=True,
        )
        raise
    except BaseException:
        quality_process.stop_groups([process])
        raise


def coverage_arguments(scope):
    """Branch coverage of the scope, with per-test contexts for the test map."""
    return [
        "--cov-branch",
        *(f"--cov={module}" for module in scope.modules),
        "--cov-report=",
        "--cov-context=test",
    ]


def run_shard(
    root,
    output,
    index,
    count,
    basetemp=None,
    *,
    coverage=True,
    select=None,
    split=None,
):
    """Run one partition and, on a carrier, its baseline parts; require success.

    ``basetemp``, when given, is pytest's private temporary root, so packed
    partitions on one runner never share or prune each other's directories.
    ``coverage=False`` (a pull request, #4088, or an "affected" run) skips
    measurement, and ``select`` (a ``quality_select`` file, which implies no
    coverage) partitions only the selected tests. Either way the receipt says
    so, and ``combine``, which full runs and release evidence need, refuses
    it; ``account`` accepts an unmeasured partition, never a selected one,
    where a pull request's gate asks for it. ``split`` is the
    baseline split file (``write_baseline_split``) a carrier's parts
    collect from; a carrier given none collects the baseline once itself
    first, into ``output``. Other partitions ignore it.
    """
    partition([], index, count)
    coverage = coverage and select is None
    if select is not None:
        planned = json.loads(Path(select).read_text(encoding="utf-8")).get("count")
        if planned is not None and planned != count:
            # A pull request's applied selection names the partition count
            # its shard jobs were planned for (#2844); any other count would
            # deal its tests to partitions no job runs.
            raise ValueError(
                f"The selection is planned for {planned} partitions, not {count}"
            )
    scope = load_scope(root)
    digest = tree_digest(root)
    output = outside(root, output)
    output.mkdir(mode=0o700, parents=True, exist_ok=False)
    # The database run appends its snapshot use here (#2742). Created first,
    # so the receipt's digest attests the record even when it stays empty.
    (output / SNAPSHOT_USE).touch(exist_ok=False)
    # Likewise its template renders (#2844), but only when measured: only a
    # full run's evidence builds a map, and the database conftest records
    # only when this file exists.
    if coverage:
        (output / TEMPLATE_USE).touch(exist_ok=False)
    data = output / "coverage.data"
    env = environment()
    if coverage:
        env["COVERAGE_FILE"] = str(data)
        # Per-test contexts feed the test map; coverage's sys.monitoring core
        # (the default from Python 3.14) records them incompletely.
        env["COVERAGE_CORE"] = "ctrace"
    arguments = [
        sys.executable,
        "-m",
        "pytest",
        *(coverage_arguments(scope) if coverage else []),
        "-p",
        "no:cacheprovider",
        "--durations=20",
        f"--ci-stack-dump={STACK_DUMP_SECONDS}",
    ]
    basetemp = outside(root, basetemp) if basetemp else None
    database = [
        *arguments,
        *([f"--basetemp={basetemp}"] if basetemp else []),
        "--ds=parishkit.stewardship.settings.database_test",
        "--require-postgresql-tests",
        "--require-no-skips",
        f"--ci-shard={index}/{count}",
        f"--ci-evidence={output / 'tests.json'}",
        *([f"--ci-select={Path(select).resolve()}"] if select else []),
        DATABASE_TESTS,
    ]
    parts = baseline_parts(index, count)
    if parts:
        if split is None:
            # In CI (#3334) and locally: one whole-suite collection here,
            # before the children start, instead of one in each part.
            split = output / BASELINE_SPLIT
            begun = time.monotonic()
            total = write_baseline_split(root, split, carrier=True)
            print(
                f"Split {total:,} baseline tests into {BASELINE_PARTS} parts in "
                f"{time.monotonic() - begun:.0f}s "
                f"(limit {BASELINE_COLLECTION_SECONDS}s)",
                flush=True,
            )
        split = check_baseline_split(root, split, digest)
    # pytest empties its temporary root when it starts, so each baseline
    # part, running beside the others and the database tests, needs one of
    # its own.
    baselines = {
        part: [
            *arguments,
            *([f"--basetemp={basetemp}-baseline-{part}"] if basetemp else []),
            "--ds=parishkit.stewardship.settings.test",
            f"--ci-baseline={part}/{BASELINE_PARTS}",
            f"--ci-baseline-split={split}",
            f"--ci-evidence={baseline_evidence(output, part)}",
            BASELINE_TESTS,
        ]
        for part in parts
    }
    timings = {}
    # The timings are written even when a child times out, so the margins
    # of its siblings, which matter most then, still reach run_job's report.
    try:
        if baselines:
            status = run_with_baseline(
                root, env, database, baselines, data, coverage, timings=timings
            )
        else:
            status = child_status(
                run_child(
                    database,
                    phase="database",
                    cwd=root,
                    env=env,
                    timeout=SHARD_TIMEOUT,
                    timings=timings,
                )
            )
    finally:
        write_timings(output, index, timings)
    if status:
        return status
    if tree_digest(root) != digest:
        raise ValueError("Repository changed during CI measurement")
    evidence = json.loads((output / "tests.json").read_text())
    universe = evidence["universe"]
    pool = evidence["subset"] if select else universe
    expected = partition(pool, index, count)
    if (
        not (expected or select)
        or not set(pool) <= set(universe)
        or evidence["selected"] != expected
        or evidence["completed"] != expected
    ):
        raise ValueError("Incomplete CI partition")
    baseline_tests = check_baseline(output, parts) if parts else 0
    receipt = {
        "schema": 2,
        "index": index,
        "count": count,
        "baseline": bool(parts),
        # Each baseline part's receipt, by digest; combine checks them all.
        "baseline_sha256": [
            hashlib.sha256(baseline_evidence(output, part).read_bytes()).hexdigest()
            for part in parts
        ],
        "coverage": coverage,
        "root": str(root),
        "tree": digest,
        "data_sha256": (
            hashlib.sha256(data.read_bytes()).hexdigest() if coverage else None
        ),
        "tests_sha256": hashlib.sha256(
            (output / "tests.json").read_bytes()
        ).hexdigest(),
        "snapshot_use_sha256": hashlib.sha256(
            (output / SNAPSHOT_USE).read_bytes()
        ).hexdigest(),
        "template_use_sha256": (
            hashlib.sha256((output / TEMPLATE_USE).read_bytes()).hexdigest()
            if coverage
            else None
        ),
    }
    with (output / "receipt.json").open("x", encoding="utf-8") as stream:
        json.dump(receipt, stream)
    message = f"CI shard {index}/{count}: {len(expected):,} database tests passed"
    if baseline_tests:
        named = ", ".join(map(str, parts))
        message += (
            f"; baseline parts {named} of {BASELINE_PARTS} ran {baseline_tests:,} tests"
        )
    if select:
        message += (
            f"; the selection runs {len(pool):,} of {len(universe):,} "
            f"and skips {len(universe) - len(pool):,}"
        )
        summarize(message)
    print(message, flush=True)
    return 0


def run_with_baseline(root, env, database, baselines, data, coverage, timings=None):
    """Run a carrier's database tests and its baseline parts at once.

    Return 0 or a failing status. The non-database baseline once ran first,
    sharing one SHARD_TIMEOUT with partition one's database tests. As both
    grew, that partition reached the deadline (#961, #1200), so each child
    now has its own SHARD_TIMEOUT and its own timeout message; then the
    baseline itself neared its deadline, so it is split into parts (#1205);
    ``baselines`` maps each of this carrier's parts to its command. Each part
    measures into a separate coverage file, merged into ``data`` only when
    every child passes, so the receipt still hashes one complete coverage
    file. Each child's output is relayed whole, line by line, a part's
    tagged ``[baseline N/K]``. A timeout in any child is raised once all
    have stopped. Any other failure of the database side (an interrupt, a
    child that cannot start) stops the baseline parts at once rather than
    leaving them to run out their deadlines. ``timings`` collects each
    child's elapsed seconds (``run_child``).
    """
    extras = {part: data.with_name(f"baseline-{part}.coverage") for part in baselines}
    lock = threading.Lock()
    # The baseline parts' Popens, once started. If the database side fails
    # first, ``cancel`` makes a part stop as soon as it starts.
    processes = []
    cancel = threading.Event()
    # The parts' threads append and the database side's failure path reads.
    guard = threading.Lock()

    def started(process):
        """Record a baseline child; stop it at once if already cancelled."""
        with guard:
            processes.append(process)
            if cancel.is_set():
                quality_process.signal_group(process, signal.SIGKILL)

    with ThreadPoolExecutor(max_workers=len(baselines)) as pool:
        later = []
        for part, extra in extras.items():
            part_env = dict(env)
            if coverage:
                part_env["COVERAGE_FILE"] = str(extra)
            later.append(
                pool.submit(
                    run_child,
                    baselines[part],
                    phase=baseline_label(part),
                    cwd=root,
                    env=part_env,
                    timeout=SHARD_TIMEOUT,
                    prefix=f"[{baseline_label(part)}] ",
                    lock=lock,
                    on_start=started,
                    timings=timings,
                )
            )
        try:
            result = run_child(
                database,
                phase="database",
                cwd=root,
                env=env,
                timeout=SHARD_TIMEOUT,
                prefix="",
                lock=lock,
                timings=timings,
            )
        except subprocess.TimeoutExpired:
            # Already logged; the baseline parts finish or time out on their own.
            raise
        except BaseException:
            with guard:
                cancel.set()
                for process in processes:
                    # Its own thread's run_child then reaps it.
                    quality_process.signal_group(process, signal.SIGKILL)
            print(
                "Stopping the baseline: the database run did not finish.",
                file=sys.stderr,
                flush=True,
            )
            raise
        # Name every failure (a signal, say) before returning any status.
        status = [child_status(future.result()) for future in later]
        status.append(child_status(result))
    if any(status):
        return next(code for code in status if code)
    if coverage:
        for extra in extras.values():
            merge_coverage(data, extra)
    return 0


def check_baseline(output, parts):
    """Require each of ``parts``' receipts in ``output``; return their test count.

    Each part's pytest run wrote its receipt only after completing exactly
    its share of the suite it collected (``quality_pytest``). Here, before
    the shard's own receipt, this carrier's parts must agree on that suite,
    and their shares must fit inside it; other carriers run the rest.
    ``combine`` later proves every carrier's shares are the exact, disjoint
    split of an independent collection.
    """
    receipts = {
        part: json.loads(baseline_evidence(output, part).read_text()) for part in parts
    }
    universe = receipts[parts[0]]["universe"]
    total = sum(receipt["selected"]["count"] for receipt in receipts.values())
    if (
        any(
            receipt["part"] != part
            or receipt["parts"] != BASELINE_PARTS
            or receipt["universe"] != universe
            or receipt["completed"] != receipt["selected"]
            or not receipt["selected"]["count"]
            for part, receipt in receipts.items()
        )
        or total > universe["count"]
        or (len(parts) == BASELINE_PARTS and total != universe["count"])
    ):
        raise ValueError("Incomplete CI baseline")
    return total


def run_baseline(root, output, *, split=None, index=None):
    """Run baseline parts at once on one runner, without coverage.

    When the database group is skipped, two CI jobs run this in place of the
    database shards' carriers (#2860, #3573): ``index`` 1 or 2 runs that
    job's parts (``alone_parts``), and none runs every part.
    Each part has its own temporary root under ``output``
    and ALONE_TIMEOUT, its output relayed whole with its ``[baseline N/K]``
    prefix, as on a carrier. ``split`` is a split made beforehand
    (``write_baseline_split``); given none, as in CI, the baseline is
    collected here first, into ``output``. Return 0 only when every part
    passed and its receipt is its share of one collected baseline
    (``check_baseline``); that the two jobs' parts are together the whole
    baseline, each once, is for the stewardship-postgresql gate to check,
    from their splits and receipts. Every part's failure is named once all have
    stopped; then a late part's TimeoutExpired, already logged by
    run_child, is raised. Each part's elapsed time is reported against
    ALONE_TIMEOUT (``report_margins``), so a part creeping towards it warns
    before it fails. An interrupt or TERM stops every part's group (TERM, a
    grace, KILL: quality_process.stop_groups), after naming the parts still
    running, the time they had run and their limit, rather than leaving
    them to run out their deadlines.
    """
    parts = list(range(1, BASELINE_PARTS + 1))
    if index is not None:
        parts = alone_parts(index)
    if not parts:
        raise ValueError("No job of this index has baseline parts")
    digest = tree_digest(root)
    output = outside(root, output)
    output.mkdir(mode=0o700, parents=True, exist_ok=False)
    if split is None:
        split = output / BASELINE_SPLIT
        started = time.monotonic()
        total = write_baseline_split(root, split)
        # As baseline-split's line: the elapsed time tracks the margin to
        # BASELINE_COLLECTION_SECONDS, and the flush stamps the log line
        # when the split ends, not when the first part's output follows.
        print(
            f"Split {total:,} baseline tests into {BASELINE_PARTS} parts in "
            f"{time.monotonic() - started:.0f}s "
            f"(limit {BASELINE_COLLECTION_SECONDS}s)",
            flush=True,
        )
    split = check_baseline_split(root, split, digest)
    lock = threading.Lock()
    timings = {}
    # The parts' Popens, once started, and whether an interrupt has
    # cancelled them, so a part that starts after the interrupt stops too.
    processes = []
    cancel = threading.Event()
    guard = threading.Lock()

    def started(process):
        """Record a part's child; stop it at once if already cancelled."""
        with guard:
            processes.append(process)
            late = cancel.is_set()
        if late:
            quality_process.stop_groups([process])

    begun = time.monotonic()
    futures = {}
    pool = ThreadPoolExecutor(max_workers=len(parts))
    try:
        for part in parts:
            futures[part] = pool.submit(
                run_child,
                [
                    sys.executable,
                    "-m",
                    "pytest",
                    "-p",
                    "no:cacheprovider",
                    "--durations=20",
                    f"--ci-stack-dump={STACK_DUMP_SECONDS}",
                    f"--basetemp={output / f'basetemp-{part}'}",
                    "--ds=parishkit.stewardship.settings.test",
                    f"--ci-baseline={part}/{BASELINE_PARTS}",
                    f"--ci-baseline-split={split}",
                    f"--ci-evidence={baseline_evidence(output, part)}",
                    BASELINE_TESTS,
                ],
                phase=baseline_label(part),
                cwd=root,
                env=environment(),
                timeout=ALONE_TIMEOUT,
                prefix=f"[{baseline_label(part)}] ",
                lock=lock,
                on_start=started,
                timings=timings,
            )
        wait(futures.values())
    except BaseException:
        with guard:
            cancel.set()
            running = list(processes)
        unfinished = [
            baseline_label(part)
            for part, future in futures.items()
            if not future.done()
        ]
        print(
            f"Stopping the baseline parts still running ({', '.join(unfinished)}) "
            f"after {time.monotonic() - begun:.0f}s (limit {ALONE_TIMEOUT}s): "
            "the run was interrupted.",
            file=sys.stderr,
            flush=True,
        )
        quality_process.stop_groups(running)
        raise
    finally:
        pool.shutdown(wait=True)
        write_timings(output, 0, timings, limit=ALONE_TIMEOUT)
        # GitHub sets the job's id; this runs in two of them.
        report_margins(os.environ.get("GITHUB_JOB", "validate"), [output])
    # Name every part's failure (a signal, say) before returning or raising.
    status, late = [], None
    for future in futures.values():
        try:
            status.append(child_status(future.result()))
        except subprocess.TimeoutExpired as error:
            late = late or error
    if late is not None:
        raise late
    if any(status):
        return next(code for code in status if code)
    if tree_digest(root) != digest:
        raise ValueError("Repository changed during the baseline run")
    total = check_baseline(output, parts)
    print(f"Baseline: {len(parts)} parts ran {total:,} tests", flush=True)
    return 0


def merge_coverage(data, extra):
    """Merge the coverage file ``extra`` (with its test contexts) into ``data``."""
    merged = CoverageData(basename=str(data))
    merged.read()
    other = CoverageData(basename=str(extra))
    other.read()
    if not other.measured_files():
        raise ValueError("The baseline recorded no coverage")
    merged.update(other)
    merged.write()
    extra.unlink()


def append_summary(text):
    """Append markdown to the GitHub Actions job summary, when there is one."""
    if path := os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(path, "a", encoding="utf-8") as stream:
            stream.write(text)


def summarize(line):
    """Append one line to the GitHub Actions job summary, when there is one."""
    append_summary(f"- {line}\n")


def timing_order(item):
    """Sort key for ``write_timings``: the database run first, then the
    baseline parts by number ("baseline 2/6" before "baseline 10/12").

    The parts finish in any order (they run side by side), so sorting
    keeps the file the same from run to run.
    """
    phase = item[0]
    numbers = [int(part) for part in re.findall(r"\d+", phase)]
    return (phase != "database", numbers, phase)


def write_timings(output, index, timings, limit=SHARD_TIMEOUT):
    """Record a shard's children's elapsed seconds against their deadline.

    ``timings`` maps each ``run_child`` phase that exited on its own to its
    seconds; a timed-out child has already failed loudly and is absent. The
    database run is named for its partition, each baseline part by its
    label. Written beside the receipt whether the children passed, failed
    or timed out, so ``run_job`` can report the margins of every child that
    finished. Like the report, it is advice: a failed write is printed and
    never fails the shard (or hides the error it is unwinding from).
    ``limit`` is the children's deadline: SHARD_TIMEOUT on a shard,
    ALONE_TIMEOUT for the parts of ``run_baseline``.
    """
    records = [
        {
            "name": f"partition {index}" if phase == "database" else phase,
            "elapsed": round(seconds, 1),
            "limit": limit,
        }
        for phase, seconds in sorted(timings.items(), key=timing_order)
    ]
    try:
        (output / TIMINGS_FILE).write_text(json.dumps(records), encoding="utf-8")
    except OSError as error:
        print(f"WARNING: CI timings not written: {error}", flush=True)


def workflow_data(text):
    """Escape ``text`` as the data of a GitHub Actions workflow command.

    A bare ``%`` or line break would otherwise be read as an escape or end
    the annotation early.
    """
    return text.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")


def margin_used(record):
    """Return the share of its deadline a timing record used."""
    return record["elapsed"] / record["limit"]


def margin_warning(job, record, runner):
    """Return a `::warning::` annotation for a child near its deadline, or None.

    Only a child that used at least MARGIN_WARNING_FRACTION of its limit is
    named, with its elapsed seconds, limit, share and runner, so the deadline
    can be retuned before a slower runner turns it into a failure.
    """
    used = margin_used(record)
    if used < MARGIN_WARNING_FRACTION:
        return None
    on = f" on runner {runner}" if runner else ""
    message = (
        f"CI job {job}: {record['name']} took {record['elapsed']:,.0f}s of its "
        f"{record['limit']:,}s deadline ({used:.0%}, warns at "
        f"{MARGIN_WARNING_FRACTION:.0%}){on}. Retune before it fails; see "
        "docs/guides/stewardship-test-efficiency.md#deadline-margin-warnings."
    )
    return f"::warning title=CI deadline margin::{workflow_data(message)}"


def margin_table(job, records, runner):
    """Return the job summary's markdown table of each child's deadline use."""
    lines = [
        f"### CI job {job}: deadline margin",
        "",
        f"Runner: {runner or 'unknown'}. A share in bold is at or over "
        f"{MARGIN_WARNING_FRACTION:.0%} of the deadline; the job still passes.",
        "",
        "| Run | Elapsed | Deadline | Used |",
        "| --- | ---: | ---: | ---: |",
    ]
    for record in records:
        used = margin_used(record)
        share = f"{used:.0%}"
        if used >= MARGIN_WARNING_FRACTION:
            share = f"**{share}**"
        lines.append(
            f"| {record['name']} | {record['elapsed']:,.0f} s "
            f"| {record['limit']:,} s | {share} |"
        )
    return "\n".join(lines) + "\n\n"


def report_margins(job, directories):
    """Warn about children near their deadline and summarize every margin.

    ``directories`` are the job's partition output directories; each shard
    that got as far as its children's exit wrote its ``TIMINGS_FILE`` there.
    Annotations go to this job's own (unprefixed) output, where GitHub
    Actions reads workflow commands. This is advice only: any problem
    reading or writing it is printed and never fails the job.
    """
    try:
        records = [
            record
            for directory in directories
            if (directory / TIMINGS_FILE).is_file()
            for record in json.loads((directory / TIMINGS_FILE).read_text())
        ]
        runner = os.environ.get("RUNNER_NAME", "")
        for record in records:
            if warning := margin_warning(job, record, runner):
                print(warning, flush=True)
        if records:
            append_summary(margin_table(job, records, runner))
    except Exception as error:  # noqa: BLE001 - advice only, never a failure
        print(
            f"WARNING: CI job {job}: deadline margins not reported "
            f"({type(error).__name__}: {error})",
            flush=True,
        )


def job_partitions(job, count, per_job=PARTITIONS_PER_JOB):
    """Return the partition indexes one packed CI job runs, in order.

    Jobs are numbered from one. Each carrier partition, which runs CPU-heavy
    non-database baseline parts beside its database tests, has a job to
    itself (#2707). The rest are packed ``per_job`` to a job; when they do
    not divide evenly, the first of those jobs takes the short remainder.
    Every partition belongs to exactly one job.
    """
    partition([], 1, count)
    jobs = job_count(count, per_job)
    if type(job) is not int or not 1 <= job <= jobs:
        raise ValueError("Invalid CI job for this partition count")
    light = carriers(count)
    if job <= light:
        return [job]
    first = max(light + 1, count - (jobs - job + 1) * per_job + 1)
    return list(range(first, count - (jobs - job) * per_job + 1))


def slot_ports(slot):
    """Map a packed job's zero-based slot to its own PostgreSQL/Valkey ports."""
    valkey = VALKEY_PORT + slot
    if valkey >= RESERVED_VALKEY_PORT:
        valkey += 1
    return {
        "PARISHKIT_TEST_POSTGRES_PORT": str(POSTGRES_PORT + slot),
        "PARISHKIT_TEST_VALKEY_PORT": str(valkey),
    }


# After a child exits, how long its relay may keep reading. A grandchild that
# outlives the child and still holds the pipe must not stall the job until
# its time limit; the relay is a daemon thread, so it never blocks exit.
RELAY_DRAIN_SECONDS = 30


def relay(stream, prefix, lock):
    """Copy a child's output lines live, each tagged with its partition.

    Lines are relayed as they arrive rather than replayed at the end, so a
    job the runner kills at its time limit still shows each partition's last
    CI_PROGRESS record. The lock keeps concurrent lines whole.
    """
    for line in iter(stream.readline, b""):
        text = line.decode("utf-8", "replace").rstrip("\n")
        with lock:
            print(prefix + text, flush=True)


# How long a stopped partition has after TERM before its group gets KILL.
# A shard process turns TERM into an exit that first stops its own pytest
# children (quality_process.GRACE_SECONDS, then KILL), so this is longer.
PARTITION_GRACE_SECONDS = 15
# How long a packed job waits for all of its partitions, from their start.
# A carrier first collects the baseline to split it (#3334), which stops at
# BASELINE_COLLECTION_SECONDS; then each partition's pytest children stop at
# SHARD_TIMEOUT. The margin covers the receipt and coverage merges after them
# and their stop. Above it a partition is stuck outside its own deadlines
# (#2671 I2). ci.yml's timeout-minutes for the job is above it.
JOB_WAIT_SECONDS = BASELINE_COLLECTION_SECONDS + SHARD_TIMEOUT + 5 * 60


def stop_children(children):
    """Stop partitions still unreaped: TERM, a grace, KILL, a bounded reap.

    Each partition runs in a session of its own (``run_job``), so its whole
    group is stopped (quality_process.stop_groups; PS-R-004, PS-R-013).
    """
    for index, process, _ in children:
        if process.returncode is None:
            print(f"Stopping CI partition {index}", file=sys.stderr, flush=True)
    quality_process.stop_groups(
        [process for _, process, _ in children], grace=PARTITION_GRACE_SECONDS
    )


def terminated(signum, frame):
    """Turn SIGTERM into an exception so the runner can stop its children."""
    raise SystemExit(128 + signum)


def start_clusters(clusters, slots, ready, job):
    """Start a job's PostgreSQL clusters, then let its waiting sessions run.

    ``slots`` are the ``(container, port)`` pairs, one per partition. Once
    every cluster is up, template copy or not, the file ``ready`` is
    written; each partition's session waits for it (``quality_template``).
    Return False, after saying why, when a cluster cannot start at all.
    """
    started = time.monotonic()
    try:
        kinds = clusters.provide(
            slots,
            int(slot_ports(0)["PARISHKIT_TEST_VALKEY_PORT"]),
            template.migration_digest(),
        )
    except RuntimeError as error:
        print(f"ERROR: {error}; stopping this job's partitions", flush=True)
        return False
    described = ", ".join(f"port {port}: {kind}" for port, kind in kinds.items())
    print(
        f"CI job {job}: PostgreSQL clusters ready in "
        f"{time.monotonic() - started:.0f}s ({described})",
        flush=True,
    )
    ready.write_text("ready\n", encoding="utf-8")
    return True


def run_job(
    root,
    output,
    job,
    count,
    *,
    coverage=True,
    select=None,
    split=None,
    clusters=None,
):
    """Run one CI job's partitions concurrently and require every one to pass.

    Each partition is an ordinary `shard` child with its own deadline,
    receipt and output directory (``partition-N`` under ``output``), pointed
    at its own Valkey service and PostgreSQL cluster by port and given its
    own pytest temporary root beside ``output``. The combiner later reads those
    directories exactly as it reads single-partition artifacts. ``coverage``
    and ``select`` pass through to every partition, and ``split`` to each
    carrier, the only partitions with baseline parts (see ``run_shard``). If
    starting a child fails, or the job is interrupted or terminated,
    children already started are stopped rather than orphaned. Each child
    runs in a session of its own, so its whole group is stopped, and the
    wait for them all ends after JOB_WAIT_SECONDS (#2671 I2).

    The job starts its own PostgreSQL clusters (``quality_template``, #2534;
    ``clusters`` replaces ``quality_template.Clusters`` in tests), named
    and labelled with this run's id so two runs on one host never touch
    each other's: it migrates one template and gives each partition a
    copy, or an empty cluster that migrates itself. The children start
    first, so collection overlaps that work; each session waits for the
    file named in ``READY_ENV`` after collection, before its first test.
    If a cluster cannot start at all, the children are stopped and the job
    fails. Once every partition has finished, ``report_margins`` flags any
    child near its deadline, without changing the job's status.
    """
    indexes = job_partitions(job, count)
    output = outside(root, output)
    output.mkdir(mode=0o700, parents=True, exist_ok=False)
    # Beside, not inside, output: the artifact uploads output in full.
    temporary = outside(root, output.with_name(output.name + "-tmp"))
    temporary.mkdir(mode=0o700, exist_ok=False)
    ready = temporary / "databases-ready"
    clusters = clusters or template.Clusters(root, template.run_id(job))
    slots = [
        (clusters.name(slot + 1), int(slot_ports(slot)["PARISHKIT_TEST_POSTGRES_PORT"]))
        for slot in range(len(indexes))
    ]
    failed = set()
    lock = threading.Lock()
    children = []
    previous = signal.signal(signal.SIGTERM, terminated)
    deadline = time.monotonic() + JOB_WAIT_SECONDS
    try:
        for slot, index in enumerate(indexes):
            env = environment()
            env.update(slot_ports(slot))
            env[template.READY_ENV] = str(ready)
            process = start_child(
                [
                    sys.executable,
                    "-m",
                    "parishkit.stewardship.quality_ci",
                    "shard",
                    "--root",
                    str(root),
                    "--index",
                    str(index),
                    "--count",
                    str(count),
                    "--output",
                    str(output / f"partition-{index}"),
                    "--basetemp",
                    str(temporary / f"partition-{index}"),
                    *([] if coverage else ["--no-coverage"]),
                    *(["--select", str(select)] if select else []),
                    *(
                        ["--baseline-split", str(split)]
                        if split and baseline_parts(index, count)
                        else []
                    ),
                ],
                cwd=root,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                # A group of its own, so stop_children reaches all of it.
                start_new_session=True,
            )
            thread = threading.Thread(
                target=relay,
                args=(process.stdout, f"[partition {index}] ", lock),
                daemon=True,
            )
            thread.start()
            children.append((index, process, thread))
        if not start_clusters(clusters, slots, ready, job):
            failed.update(port for _, port in slots)
            stop_children(children)
            return 1
        status = 0
        for (index, process, thread), (_, port) in zip(children, slots, strict=True):
            # Each child enforces its own partition deadline; this bounded
            # wait (and the job's timeout-minutes behind it) catches a child
            # stuck outside it. A timeout is logged, then stops them all.
            try:
                code = process.wait(timeout=max(0, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                print(
                    f"ERROR: CI partition {index}/{count} still running after "
                    f"{time.monotonic() - deadline + JOB_WAIT_SECONDS:.0f}s "
                    f"(limit {JOB_WAIT_SECONDS}s); stopping this job's partitions",
                    file=sys.stderr,
                    flush=True,
                )
                raise
            thread.join(timeout=RELAY_DRAIN_SECONDS)
            if code:
                status = 1
                failed.add(port)
                reason = f"signal {-code}" if code < 0 else f"status {code}"
                print(f"CI partition {index}/{count} failed ({reason})", flush=True)
    except BaseException:
        stop_children(children)
        failed.update(port for _, port in slots)
        raise
    finally:
        signal.signal(signal.SIGTERM, previous)
        clusters.finish(slots, failed)
    report_margins(job, [output / f"partition-{index}" for index in indexes])
    if not status:
        print(f"CI job {job}: partitions {indexes} passed", flush=True)
    return status


def remap(root, recorded_root, filename):
    """Rebase measured checkout files without admitting outside-source aliases."""
    original = Path(filename)
    origin = Path(recorded_root)
    relative = original.relative_to(origin) if original.is_absolute() else original
    if ".." in relative.parts:
        raise ValueError("Coverage path escapes its checkout")
    result = root / relative
    if not result.is_file() or result.resolve() != result:
        raise ValueError("Coverage references an absent or aliased source")
    return str(result)


def verify_baseline(directory, parts, digests, split):
    """Prove a carrier's baseline parts in ``directory`` ran their shares.

    ``split`` is ``combine``'s split of the whole baseline, from a collection
    that no carrier made, and ``digests`` the shard receipt's digests of the
    receipts of ``parts``, in the same order. Each part's receipt must be
    exactly the one that completing its share of ``split`` produces: the same
    suite, and the same tests selected and completed.
    """
    if len(digests) != len(parts):
        raise ValueError("CI baseline evidence digest mismatch")
    for part, digest in zip(parts, digests, strict=True):
        path = baseline_evidence(directory, part)
        if hashlib.sha256(path.read_bytes()).hexdigest() != digest:
            raise ValueError("CI baseline evidence digest mismatch")
        share = split["split"][part - 1]
        share = {"count": share["count"], "sha256": share["sha256"]}
        if json.loads(path.read_text()) != {
            "part": part,
            "parts": BASELINE_PARTS,
            "universe": split["universe"],
            "selected": share,
            "completed": share,
        }:
            raise ValueError("CI baseline part did not execute its complete share")


def verify_baseline_split(parts, split):
    """Require the carriers' ``parts`` to cover ``split``'s suite exactly once.

    Every part ran once; no test file is in two parts; and the parts hold as
    many tests as the suite. Each part holds whole files of that suite, so
    together they are all of it.
    """
    files = [name for share in split["split"] for name in share["files"]]
    if (
        sorted(parts) != list(range(1, BASELINE_PARTS + 1))
        or len(split["split"]) != BASELINE_PARTS
        or len(files) != len(set(files))
        or sum(share["count"] for share in split["split"]) != split["universe"]["count"]
    ):
        raise ValueError("CI baseline parts do not cover the suite exactly once")


def read_arcs(root, recorded_root, path, arcs):
    """Add the arcs in one partition's coverage file ``path`` to ``arcs``.

    ``arcs`` maps each measured checkout file to the set of arcs executed in
    it, whichever tests did: the floors need no per-test contexts, which are
    nearly all of the file (``quality_select.file_contexts`` reads them for
    the test map). A measured file with no arc is kept, empty.
    """
    data = CoverageData(basename=str(path))
    data.read()
    if not data.has_arcs() or not data.measured_files():
        raise ValueError("CI shard lacks branch coverage")
    for filename in data.measured_files():
        source = remap(root, recorded_root, filename)
        arcs.setdefault(source, set()).update(data.arcs(filename))


def account(root, directory, count, split=None, *, coverage):
    """Prove that every database and baseline test ran exactly once.

    The database tests are collected here, beside the reading of the
    partitions' evidence, and the partitions must together have run exactly
    those. The baseline parts must match ``split``, the split file of a job
    that is no carrier (CI's validate, #3334), made from this same tree;
    without one the baseline is collected and split here too.

    ``combine`` calls this for a full run with ``coverage`` true, and a pull
    request's gate runs it alone with ``coverage`` false (#4088), so both
    make the same checks. ``coverage`` says which evidence every partition
    must hold: a run measures all of them or none, so any other partition is
    refused. A selected partition is refused either way. Return the database
    tests and what ``read_partitions`` returns.
    """
    partition([], 1, count)
    digest = tree_digest(root)
    directory = outside(root, directory)
    receipts = sorted(directory.glob("*/receipt.json"))
    if len(receipts) != count:
        raise ValueError("Missing or extra CI shard artifacts")
    if split is not None:
        split = json.loads(check_baseline_split(root, split, digest).read_text())
    with ThreadPoolExecutor(max_workers=2) as pool:
        universe = pool.submit(database_collection, root)
        collected = split or pool.submit(collect_baseline_split, root)
        arcs, evidence, attested, templates = read_partitions(
            root, receipts, count, digest, coverage=coverage
        )
        universe = universe.result()
        split = split or collected.result()
    ran = []
    for path, receipt in evidence:
        expected = partition(universe, receipt["index"], count)
        tests = json.loads((path / "tests.json").read_text())
        if tests != {"universe": universe, "selected": expected, "completed": expected}:
            raise ValueError("CI shard did not execute its complete test partition")
        if parts := baseline_parts(receipt["index"], count):
            verify_baseline(path, parts, receipt["baseline_sha256"], split)
            ran += parts
    if tree_digest(root) != digest:
        raise ValueError("CI evidence is incomplete or source changed")
    verify_baseline_split(ran, split)
    print(f"All {len(universe):,} database tests accounted for across {count} shards")
    print(
        f"All {split['universe']['count']:,} baseline tests accounted for across "
        f"{BASELINE_PARTS} parts"
    )
    return universe, arcs, evidence, attested, templates


def combine(root, directory, report, count, test_map=None, split=None):
    """Require every exact partition before combining raw line/branch evidence.

    ``account`` makes the checks. Only complete, measured, unselected
    partitions combine, so the evidence of a pull request or an "affected"
    run can never pass. ``test_map``, when given, is a new file
    that receives the per-test source map (``quality_select.build_map``)
    that later "affected" runs select database tests from.
    """
    scope = load_scope(root)
    report = outside(root, report)
    if report.exists() or Path(str(report) + ".data").exists():
        raise ValueError("Coverage report must be new")
    universe, arcs, evidence, attested, templates = account(
        root, directory, count, split, coverage=True
    )
    combined = Coverage(branch=True, source=[str(root / "src")], config_file=False)
    combined.set_option("run:data_file", str(report) + ".data")
    combined.get_data().add_arcs(arcs)
    # add_arcs leaves out a measured file with no arc.
    combined.get_data().touch_files(sorted(arcs))
    combined.save()
    # Reserve the output exclusively, just like the serial quality runner.
    with report.open("x", encoding="utf-8"):
        pass
    combined.json_report(outfile=str(report))
    lines, branches = coverage_percentages(root, scope, report)
    if test_map is not None:
        write_map(
            root,
            test_map,
            universe,
            count,
            [(path, receipt["root"]) for path, receipt in evidence]
            if attested
            else None,
            templates=templates,
        )
    print(f"Stewardship scope: lines {lines:.2f}%; branches {branches:.2f}%")
    return 0 if lines >= FLOOR and branches >= FLOOR else 1


def read_partitions(root, receipts, count, digest, *, coverage):
    """Check every partition's receipt and artifacts, and read its arcs.

    Needs no collection, so ``account`` runs it beside its own. Return the
    executed arcs by checkout file (``read_arcs``; none without
    ``coverage``), each partition's directory and receipt, and whether every
    partition's snapshot-use and template-use records are attested. Every
    receipt must say it was measured exactly when ``coverage`` is true.
    """
    arcs, evidence, seen = {}, [], set()
    # Whether every partition's snapshot-use record matches its receipt. The
    # record only feeds the optional test map, so a doubt drops the map
    # (affected runs then run the whole group), never the combined coverage.
    # The template-use record (#2844) feeds only the map's optional
    # templates section, so its doubt drops only that section.
    attested = templates = True
    for path in receipts:
        receipt = json.loads(path.read_text())
        index = receipt["index"]
        if type(index) is not int or not 1 <= index <= count:
            raise ValueError("Duplicate, stale or incompatible CI shard")
        parts = baseline_parts(index, count)
        if (
            index in seen
            or receipt["schema"] != 2
            or receipt["count"] != count
            or receipt["baseline"] is not bool(parts)
            or type(receipt["baseline_sha256"]) is not list
            or len(receipt["baseline_sha256"]) != len(parts)
            or receipt.get("coverage", True) is not coverage
            or receipt["tree"] != digest
        ):
            raise ValueError("Duplicate, stale or incompatible CI shard")
        data_path = path.parent / "coverage.data"
        data = hashlib.sha256(data_path.read_bytes()).hexdigest() if coverage else None
        tests_path = path.parent / "tests.json"
        if (
            data != receipt["data_sha256"]
            or hashlib.sha256(tests_path.read_bytes()).hexdigest()
            != receipt["tests_sha256"]
        ):
            raise ValueError("CI shard artifact digest mismatch")
        use = path.parent / SNAPSHOT_USE
        attested = attested and (
            use.is_file()
            and receipt.get("snapshot_use_sha256")
            == hashlib.sha256(use.read_bytes()).hexdigest()
        )
        rendered = path.parent / TEMPLATE_USE
        templates = templates and (
            rendered.is_file()
            and receipt.get("template_use_sha256")
            == hashlib.sha256(rendered.read_bytes()).hexdigest()
        )
        if coverage:
            read_arcs(root, receipt["root"], data_path, arcs)
        evidence.append((path.parent, receipt))
        seen.add(index)
    if seen != set(range(1, count + 1)):
        raise ValueError("CI evidence is incomplete or source changed")
    return arcs, evidence, attested, templates


def write_map(root, path, universe, count, partitions, *, templates=False):
    """Write the database test map; a failure is logged, never fatal.

    The map only lets later "affected" runs skip tests, so it must never
    change a full run's (or release evidence's) outcome. Without a map,
    affected runs fall back to the whole database group, as they do when a
    partition directory's snapshot-use record (#2742) cannot be trusted:
    ``partitions``, each partition's directory and the checkout its coverage
    was recorded in, is None when one is missing or differs from its receipt.
    ``templates`` says every partition's template-use record (#2844) is
    attested; without it the map leaves out only its templates section.
    """
    try:
        if partitions is None:
            raise ValueError("a partition's snapshot-use record is not attested")
        if not templates:
            print(
                "quality_select: template map left out (a partition's "
                "template-use record is not attested); template changes keep "
                "running the whole group",
                file=sys.stderr,
            )
        executed = {}
        for directory, recorded_root in partitions:
            contexts = file_contexts(directory / "coverage.data")
            for filename, names in contexts.items():
                source = remap(root, recorded_root, filename)
                executed.setdefault(source, set()).update(names)
        document = build_map(
            executed,
            root,
            universe,
            count,
            [directory for directory, _ in partitions],
            templates=templates,
        )
        with outside(root, path).open("x", encoding="utf-8") as stream:
            json.dump(document, stream)
    except Exception as error:  # noqa: BLE001 - optional output only
        print(
            f"WARNING: database test map not written ({type(error).__name__}: "
            f"{error}); affected runs will run the whole database group",
            file=sys.stderr,
        )


def main(argv=None):
    """Run isolated CI shards, a packed job of them, the coverage gate, its
    completeness checks alone (account, #4088), the baseline's part split, or
    baseline parts without a database run (in place of skipped shards,
    #2860)."""
    parser = StewardshipArgumentParser(
        "python -m parishkit.stewardship.quality_ci",
        description="Run isolated test shards and verify their combined coverage.",
        error_hints={},
    )
    parser.add_argument(
        "operation",
        choices=("shard", "job", "combine", "account", "baseline-split", "baseline"),
    )
    parser.add_argument("--root", type=Path, default=Path.cwd())
    parser.add_argument("--count", type=int)
    parser.add_argument("--index", type=int)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--input", type=Path)
    parser.add_argument("--report", type=Path)
    parser.add_argument("--basetemp", type=Path)
    parser.add_argument("--no-coverage", action="store_true")
    parser.add_argument("--select", type=Path)
    parser.add_argument("--baseline-split", type=Path)
    parser.add_argument("--map", type=Path)
    args = parser.parse_args(argv)
    try:
        root = args.root.resolve(strict=True)
        if args.operation == "baseline-split":
            if args.output is None or any(
                value is not None and value is not False
                for name, value in vars(args).items()
                if name not in {"operation", "root", "output"}
            ):
                parser.usage_error("baseline-split requires --output only")
            started = time.monotonic()
            total = write_baseline_split(root, args.output)
            # The elapsed time tracks the margin to BASELINE_COLLECTION_SECONDS.
            print(
                f"Split {total:,} baseline tests into {BASELINE_PARTS} parts in "
                f"{time.monotonic() - started:.0f}s "
                f"(limit {BASELINE_COLLECTION_SECONDS}s)"
            )
            return 0
        if args.operation == "baseline":
            if args.output is None or any(
                value is not None and value is not False
                for name, value in vars(args).items()
                if name
                not in {"operation", "root", "output", "baseline_split", "index"}
            ):
                parser.usage_error(
                    "baseline takes --output, and optionally --index and "
                    "--baseline-split, nothing else"
                )
            # As for a shard: a TERM to this process becomes an exception, so
            # run_baseline stops its parts, which run in sessions of their own.
            previous = signal.signal(signal.SIGTERM, terminated)
            try:
                return run_baseline(
                    root, args.output, split=args.baseline_split, index=args.index
                )
            finally:
                signal.signal(signal.SIGTERM, previous)
        if args.count is None:
            parser.usage_error(f"{args.operation} requires --count")
        if args.operation == "shard":
            if (
                args.index is None
                or args.output is None
                or args.input
                or args.report
                or args.map
            ):
                parser.usage_error("shard requires --index/--output only")
            # The shard's pytest children run in sessions of their own, so a
            # TERM to the shard's group (run_job's stop_children) does not
            # reach them; as an exit, it makes run_child stop them first.
            previous = signal.signal(signal.SIGTERM, terminated)
            try:
                return run_shard(
                    root,
                    args.output,
                    args.index,
                    args.count,
                    args.basetemp,
                    coverage=not args.no_coverage,
                    select=args.select,
                    split=args.baseline_split,
                )
            finally:
                signal.signal(signal.SIGTERM, previous)
        if args.operation == "job":
            if (
                args.index is None
                or args.output is None
                or args.input
                or args.report
                or args.basetemp
                or args.map
            ):
                parser.usage_error("job requires --index/--output only")
            return run_job(
                root,
                args.output,
                args.index,
                args.count,
                coverage=not args.no_coverage,
                select=args.select,
                split=args.baseline_split,
            )
        if args.operation == "account":
            # Only what it reads, so that no caller takes it for combine. It
            # says itself that nothing was measured.
            if args.input is None or any(
                value is not None and value is not False
                for name, value in vars(args).items()
                if name not in {"operation", "root", "count", "input", "baseline_split"}
            ):
                parser.usage_error(
                    "account takes --count, --input and optionally "
                    "--baseline-split, nothing else"
                )
            account(root, args.input, args.count, args.baseline_split, coverage=False)
            print("Coverage was not measured: full runs check the floors (#4088)")
            return 0
        if (
            args.input is None
            or args.report is None
            or args.index
            or args.output
            or args.basetemp
            or args.no_coverage
            or args.select
        ):
            parser.usage_error(
                "combine requires --input/--report (and --map, --baseline-split) only"
            )
        return combine(
            root,
            args.input,
            args.report,
            args.count,
            args.map,
            split=args.baseline_split,
        )
    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        CoverageException,
        subprocess.SubprocessError,
    ) as error:
        # The error's type only: its message may carry paths or test data.
        print(
            f"ERROR: CI measurement incomplete or invalid ({type(error).__name__}); "
            "inspect test progress",
            file=sys.stderr,
        )
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
