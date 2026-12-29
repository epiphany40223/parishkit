"""Run a browser CI partition only when pytest proves actual completion."""

import argparse
import json
import os
import re
import signal
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor, wait
from pathlib import Path

from parishkit.child_start import start_child

from . import quality_process
from .quality_ci import RELAY_DRAIN_SECONDS, environment, relay, terminated
from .quality_pytest import failures_path, progress_path, running_path
from .quality_sharding import (
    BROWSER_ENGINES,
    browser_job_engines,
    browser_jobs,
    browser_label,
    parse_browser_runs,
    side_by_side,
)

# 50 minutes for a job's partitions, together if they run in turn. Side by
# side, as today in every job of more than one (#4090, #4231, #4235), each may
# use all of it. The longest took 29 minutes in two full runs, a Firefox eighth
# beside another; a WebKit eighth, alone in its job, takes 19 to 25. When a
# partition's tests near 30, as its job runs them, split the engines further
# (quality_sharding.BROWSER_JOBS or BROWSER_PR_JOBS) rather than raising
# this. Setup usually takes 1 to 2 minutes, so this leaves 10 minutes of the 60-minute
# job limit for setup and post-job steps, and this bounded timeout, not the job cancel,
# reports a hang. (One 2026-09-30 mirror outage spent 17 minutes installing;
# only a long hang in that same run would now reach the job cancel.) Raised
# from 38 minutes when slow runners ran a partition 60% over its estimate
# (#1112).
JOB_SECONDS = 3000
# The browser job's timeout-minutes in ci.yml, counted from the job's start.
# A slow package mirror can spend 25 to 42 minutes on setup (#2050), after
# which a full JOB_SECONDS budget would outlast the job and GitHub would cancel
# it mid-test with no CI_BROWSER_* line. So run_job also stops RESERVE_SECONDS
# before this limit, leaving time to kill the partition, log the kill and
# write the job summary.
JOB_LIMIT_SECONDS = 3600
RESERVE_SECONDS = 180
# The workflow's first step stores the job's start (Unix seconds) here.
JOB_STARTED_ENV = "BROWSER_JOB_STARTED"
# A directory the workflow uploads as an artifact on failure; each partition
# copies its progress log there (#2355). Unset outside CI, so nothing is kept.
PROGRESS_DIR_ENV = "BROWSER_PROGRESS_DIR"
# How many of the latest completed tests a kill report lists.
RECENT_TESTS = 10
# A browser test still running after this many seconds (setup, call and
# teardown together) gets quality_pytest.StackDump's safe stack dump in the
# log. It only diagnoses a hang; the partition budget is what fails one. It
# was faulthandler_timeout=120 until #2697; that watchdog-thread dump can
# itself crash (#2675, #2688). The headroom test in test_browser_ci.py keeps
# it well above the slowest per-test hint and below any partition's share.
STACK_DUMP_SECONDS = 120
# How often a partition running beside another looks whether the job is being
# stopped. With quality_process.GRACE_SECONDS after it, the stop still ends
# before a cancelled job's own KILL.
CANCEL_POLL_SECONDS = 0.2
# How long a cancelled partition's last lines may take to be printed.
CANCEL_DRAIN_SECONDS = 1
# How often a job with partitions side by side reads the machine's memory.
MEMORY_POLL_SECONDS = 5
# Held for each line, or block of lines, that the job prints: partitions side
# by side print from threads of their own.
OUTPUT = threading.Lock()


def say(text):
    """Print TEXT whole, never inside another partition's line."""
    with OUTPUT:
        print(text, flush=True)


class Cancelled(Exception):
    """The job is being stopped, so a partition beside another stops too."""


class BudgetExhausted(ValueError):
    """A partition was killed because its time budget ran out.

    FAILURES lists the test phases that had failed before the kill, RUNNING
    names the test that was running (None if none had started), and ELAPSED
    and LIMIT are the seconds it ran and its budget (#2001).
    """

    def __init__(self, message, failures=(), running=None, elapsed=0, limit=0):
        """Keep the kill's details for the job's log marker and summary."""
        super().__init__(message)
        self.failures = list(failures)
        self.running = running
        self.elapsed = elapsed
        self.limit = limit


def sidecar_lines(path):
    """The lines of a receipt sidecar the child pytest wrote, if it wrote one."""
    if not path.exists():
        return []
    # errors="replace": a line cut mid-character by a kill must still read.
    return path.read_text(encoding="utf-8", errors="replace").splitlines()


def partition_limit(remaining, later, count, budget=JOB_SECONDS):
    """Seconds a partition may run: REMAINING job time less later reserves.

    Each of a job's COUNT partitions reserves an equal share of BUDGET,
    and LATER partitions still to run keep theirs, so a slow partition cannot
    starve the ones after it; time an earlier partition left unused rolls
    forward to the next. Shares are equal, not proportional to need: a
    Chromium partition needs well under its share and its WebKit partner
    about twice as long (#3334; 1.6 times in #1151). So a job of both
    runs WebKit last, where it gets its own share plus whatever Chromium
    left unused. A one-partition job gets the whole budget, and so does each
    partition of a job that runs them side by side (``run_job``).
    """
    return max(1, remaining - later * budget / count)


def job_budget(started, now):
    """Seconds the job's partitions may share, and the seconds setup used.

    STARTED is the job's start in Unix seconds (None outside CI) and NOW the
    current Unix time. The budget is JOB_SECONDS, cut to what is left before
    the job limit less RESERVE_SECONDS when setup was slow (#2050); never
    below zero, so partitions then get partition_limit's 1 s floor and are
    reported as budget kills instead of being cancelled by GitHub.
    """
    if started is None:
        return JOB_SECONDS, 0
    setup = max(0, now - started)
    left = JOB_LIMIT_SECONDS - RESERVE_SECONDS - setup
    return max(0, min(JOB_SECONDS, left)), setup


def job_started():
    """The job's start time from the workflow, or None when unset or invalid."""
    try:
        return int(os.environ[JOB_STARTED_ENV])
    except (KeyError, ValueError):
        return None


def progress_state(lines):
    """Split progress sidecar LINES into the running tests and the completed ones.

    Return (running, done): RUNNING lists the node ids started but not ended,
    oldest first, and DONE the (node id, seconds text) pairs ended, in order.
    """
    running, done = {}, []
    for line in lines:
        kind, _, rest = line.partition(" ")
        if kind == "START" and rest:
            running[rest] = None
        elif kind == "END":
            node, found, seconds = rest.rpartition(" elapsed=")
            # A line cut off by the kill has no node or no elapsed time: skip.
            if found and node:
                running.pop(node, None)
                done.append((node, seconds))
    return list(running), done


def kill_report(label, what, limit, elapsed, lines):
    """Text naming what was killed, the limit and elapsed time, and the tests.

    WHAT says why the partition was stopped; LINES are its progress lines.
    The report lists the tests running at that moment and the last
    RECENT_TESTS completed with their seconds (#2355).
    """
    running, done = progress_state(lines)
    report = [
        f"CI_BROWSER_KILL_REPORT {label}: {what}; killed pytest and its process "
        f"group after {elapsed:,.0f} s (limit {limit:,.0f} s); "
        f"{len(done):,} test(s) had completed"
    ]
    report += [f"  running: {node}" for node in running] or ["  running: none"]
    report.append(f"  last {min(len(done), RECENT_TESTS)} completed:")
    report += [f"    {node} {seconds}" for node, seconds in done[-RECENT_TESTS:]]
    return "\n".join(report)


def keep_progress_log(label, lines):
    """Copy a partition's progress LINES into the artifact directory, if set."""
    if directory := os.environ.get(PROGRESS_DIR_ENV):
        Path(directory).mkdir(parents=True, exist_ok=True)
        name = re.sub(r"[^A-Za-z0-9._-]+", "-", label)
        Path(directory, f"{name}.progress.log").write_text(
            "".join(f"{line}\n" for line in lines), encoding="utf-8"
        )


def report_progress(label, what, limit, elapsed, receipt):
    """Print the kill report and keep the progress log; never raise.

    This runs while a BudgetExhausted or an interrupt is being handled, so a
    failure here (an unreadable or unwritable file) is logged as a one-line
    warning and must not replace the exception being handled.
    """
    try:
        progress = sidecar_lines(progress_path(receipt))
        say(kill_report(label, what, limit, elapsed, progress))
        keep_progress_log(label, progress)
    except Exception as error:
        say(f"CI_BROWSER_KILL_REPORT {label}: unavailable ({error!r})")


def timeout_message(limit, elapsed, failures):
    """Say which budget ran out, the elapsed time and whether any test failed."""
    budget = (
        f"killed after {elapsed:,.0f} s when its {limit:,.0f} s partition budget "
        "(its share of the job budget) ran out"
    )
    if not failures:
        return f"{budget}; no test had failed, so rerun the job"
    return f"{budget}; {len(failures):,} test phase(s) had already failed: " + (
        ", ".join(failures)
    )


def validate_receipt(path, engine, index=1, count=1):
    """A fresh receipt must bind the requested job to all executed cases."""
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        if type(value) is not dict or set(value) != {
            "engine",
            "partition",
            "selected",
            "executed",
        }:
            raise ValueError("Invalid receipt fields")
        selected = value["selected"]
        if (
            value["engine"] != engine
            or value["partition"] != [index, count]
            or type(selected) is not list
            or not selected
            or not all(type(node) is str and node for node in selected)
            or sorted(set(selected)) != selected
            or selected != value["executed"]
        ):
            raise ValueError("Incomplete receipt")
    except (OSError, ValueError) as error:
        raise ValueError(
            "Browser partition did not produce valid completion evidence"
        ) from error
    return len(selected)


def stop_group(process):
    """Stop PROCESS's whole process group: TERM, a grace, KILL, then reap.

    PROCESS leads a session of its own (``run_engine``), so its group holds
    the Playwright driver and browsers too (PS-R-004, PS-R-013, #2671 I3).
    The grace (quality_process.GRACE_SECONDS) ends before a job cancel's own
    KILL, and well inside RESERVE_SECONDS before the job limit.
    """
    quality_process.stop_groups([process])


def wait_child(process, timeout, cancel=None):
    """Wait for PROCESS to exit, as ``Popen.wait`` does; return its status.

    With CANCEL, an event, raise Cancelled soon after it is set. The thread
    that waits for a child is then also the one that stops it, so no other
    thread can reap it before its whole group is stopped (PS-R-009).
    """
    if cancel is None:
        return process.wait(timeout=timeout)
    deadline = time.monotonic() + timeout
    while True:
        left = deadline - time.monotonic()
        try:
            return process.wait(timeout=max(0, min(CANCEL_POLL_SECONDS, left)))
        except subprocess.TimeoutExpired:
            if cancel.is_set():
                raise Cancelled("The job is being stopped") from None
            if left <= CANCEL_POLL_SECONDS:
                raise


def run_engine(root, engine, index=1, count=1, timeout=JOB_SECONDS, cancel=None):
    """Keep stdout live; reject early zero exits that never load pytest hooks.

    INDEX/COUNT names one partition of the engine's cases (see BROWSER_JOBS);
    the default 1/1 runs the engine's whole share of the suite.

    CANCEL, an event, is given to a partition that runs beside another
    (``run_beside``): setting it stops this one. Its output is then relayed
    line by line, each tagged ``[ENGINE INDEX/COUNT] `` as quality_ci does
    for database partitions, and it gets a pytest temporary root of its own
    and no pytest cache, so that they share no files.
    """
    if engine not in BROWSER_ENGINES:
        raise ValueError("Unsupported browser engine")
    # Each invocation owns a new private directory outside the checkout; no
    # prior run's receipt can satisfy a --version/--help or other early exit.
    with tempfile.TemporaryDirectory(prefix="parishkit-browser-ci-") as directory:
        receipt = Path(directory) / "completion.json"
        arguments, options = [], {}
        if cancel is not None:
            arguments = [f"--basetemp={directory}/pytest", "-p", "no:cacheprovider"]
            options = {
                "stdin": subprocess.DEVNULL,
                "stdout": subprocess.PIPE,
                "stderr": subprocess.STDOUT,
            }
        started = time.monotonic()
        # A new session makes pytest the leader of its own process group, so
        # a budget stop also reaches the Playwright driver and browsers it
        # started; orphans would otherwise slow the next partition.
        # start_child gives it default signal state (PS-R-003).
        process = start_child(
            [
                sys.executable,
                "-m",
                "pytest",
                "tests/stewardship/browser",
                f"--ci-browser-engine={engine}",
                f"--ci-browser-evidence={receipt}",
                f"--ci-browser-partition={index}/{count}",
                "--require-no-skips",
                "--ci-progress",
                "--collection-manifest",
                f"--ci-stack-dump={STACK_DUMP_SECONDS}",
                "--durations=10",
                "-q",
                *arguments,
            ],
            cwd=root,
            env=environment() | {"PARISHKIT_RUN_BROWSER_TESTS": "1"},
            start_new_session=True,
            **options,
        )
        label = browser_label(engine, index, count)
        relaying = None
        if cancel is not None:
            # A daemon, so a process that still holds the pipe never keeps
            # the job from ending.
            relaying = threading.Thread(
                target=relay, args=(process.stdout, f"[{label}] ", OUTPUT), daemon=True
            )

        def drain(seconds=RELAY_DRAIN_SECONDS):
            """Let the relay print the child's last lines, such as its summary."""
            if relaying is not None and relaying.is_alive():
                relaying.join(timeout=seconds)

        try:
            if relaying is not None:
                relaying.start()
            returncode = wait_child(process, timeout, cancel)
            drain()
        except subprocess.TimeoutExpired as error:
            stop_group(process)
            drain()
            elapsed = time.monotonic() - started
            report_progress(
                label, "partition budget ran out", timeout, elapsed, receipt
            )
            failures = sidecar_lines(failures_path(receipt))
            running = next(iter(sidecar_lines(running_path(receipt))), None)
            raise BudgetExhausted(
                timeout_message(timeout, elapsed, failures),
                failures,
                running,
                elapsed,
                timeout,
            ) from error
        except BaseException:
            # The new session no longer gets the job's interrupt signals, so
            # a cancel or interrupt here must not leave pytest running.
            stop_group(process)
            drain(CANCEL_DRAIN_SECONDS)
            report_progress(
                label,
                "interrupted or cancelled",
                timeout,
                time.monotonic() - started,
                receipt,
            )
            raise
        # Kept on any exit, so a failed partition's log is uploaded too.
        keep_progress_log(label, sidecar_lines(progress_path(receipt)))
        if returncode:
            error = subprocess.CalledProcessError(returncode, process.args)
            # The failed node ids, for the job summary (#2001).
            error.failures = sidecar_lines(failures_path(receipt))
            raise error
        cases = validate_receipt(receipt, engine, index, count)
        say(f"CI_BROWSER_COMPLETE {label}: {cases:,} executed cases")


def budget_kill(label, error):
    """Describe a budget kill with no failed test, naming the running test."""
    running = error.running or "no test yet"
    return (
        f"{label}: running {running} after {error.elapsed:,.0f} s "
        f"(budget {error.limit:,.0f} s)"
    )


def job_summary(tests, kills, others):
    """Markdown for the GitHub job summary, most actionable section first.

    TESTS holds (label, node id) pairs for failed test phases, KILLS the
    budget_kill lines of partitions killed with no failed test, and OTHERS
    the remaining failed partitions' "label: error" lines. A reader sees
    real test failures first and can tell a slow runner apart (#2001).
    """
    sections = [
        ("Failed browser tests", [f"`{node}` ({label})" for label, node in tests]),
        (
            "Browser partitions killed by their time budget with no failed "
            "test (likely a slow runner)",
            kills,
        ),
        ("Other failed browser partitions", others),
    ]
    return "".join(
        f"### {title}\n\n" + "".join(f"- {line}\n" for line in lines) + "\n"
        for title, lines in sections
        if lines
    )


def machine_memory():
    """The machine's (available, total) memory in GB, or None if not Linux.

    Shared memory in use counts as unavailable, so this covers /dev/shm too.
    """
    try:
        text = Path("/proc/meminfo").read_text(encoding="utf-8")
        sizes = dict(re.findall(r"^(\w+):\s+(\d+) kB$", text, re.MULTILINE))
        return tuple(int(sizes[k]) / 1024**2 for k in ("MemAvailable", "MemTotal"))
    except (OSError, KeyError):
        return None


def run_beside(runs, attempt):
    """Run a job's partitions side by side, ``attempt(run, cancel)`` for each.

    Each has a thread, which starts, waits for and stops its own child, so
    one that fails or runs out of its budget leaves the others running. An
    interrupt or SIGTERM here sets ``cancel`` and is raised again once every
    thread has stopped its child, so none is left behind. Afterwards the log
    says how little memory the machine had left (#4090).
    """
    cancel = threading.Event()
    lowest = machine_memory()
    previous = signal.signal(signal.SIGTERM, terminated)
    try:
        # Leaving the pool waits for its threads.
        with ThreadPoolExecutor(max_workers=len(runs)) as pool:
            try:
                futures = [pool.submit(attempt, run, cancel) for run in runs]
                while wait(futures, timeout=MEMORY_POLL_SECONDS).not_done:
                    if lowest:
                        lowest = min(lowest, machine_memory() or lowest)
            except BaseException:
                cancel.set()
                raise
    finally:
        signal.signal(signal.SIGTERM, previous)
        if lowest:
            say(
                f"CI_BROWSER_MEMORY lowest available {lowest[0]:.1f} GB "
                f"of {lowest[1]:.1f} GB"
            )
    # An error that attempt does not expect must still fail the job. Name
    # the partition of each, since only the first is raised.
    for run, future in zip(runs, futures, strict=True):
        if error := future.exception():
            say(f"CI_BROWSER_FAILED {browser_label(*run)}: {error!r}")
    for future in futures:
        future.result()


def run_job(root, runs):
    """Run a job's partitions, each within its budget; fail if any failed.

    Partitions of one engine run side by side (``side_by_side``), each with
    the whole budget; those of several engines run in turn and share it. A
    failed partition does not stop the others, so one job's log shows every
    partition's result. A budget kill with no failed test logs
    CI_BROWSER_BUDGET_KILLED and anything else CI_BROWSER_FAILED; both fail
    the job. Failures also go to the GitHub job summary when one is
    available. Return the labels of the partitions that failed.
    """
    budget, setup = job_budget(job_started(), time.time())
    beside = side_by_side(runs)
    # One line per job, so a kill after a slow setup is attributable (#2050).
    say(
        f"CI_BROWSER_JOB_BUDGET {budget:,.0f} s for {len(runs):,} partition(s)"
        f"{' side by side, all of it for each' if beside else ''}; "
        f"setup used {setup:,.0f} s of the {JOB_LIMIT_SECONDS:,} s job limit"
    )
    deadline = time.monotonic() + budget
    failed = []
    tests, kills, others = [], [], []

    def attempt(run, limit, **options):
        """Run one partition; log and record its failure instead of raising."""
        try:
            run_engine(root, *run, limit, **options)
        # OSError: a missing interpreter or checkout still gets a clear line
        # and lets the job's other partitions run.
        except (ValueError, subprocess.SubprocessError, OSError) as error:
            label = browser_label(*run)
            failed.append(label)
            failures = getattr(error, "failures", [])
            # A phase can fail twice (call and teardown); list each test once.
            tests.extend((label, node) for node in dict.fromkeys(failures))
            if isinstance(error, BudgetExhausted) and not failures:
                line = budget_kill(label, error)
                kills.append(line)
                say(f"CI_BROWSER_BUDGET_KILLED {line}")
            else:
                line = f"{label}: {error}"
                others.append(line)
                say(f"CI_BROWSER_FAILED {line}")

    # try/finally: a job timeout or cancel (SIGINT -> KeyboardInterrupt) during
    # a later partition must not drop the earlier failures from the summary.
    try:
        if beside:
            # Nothing runs after them, so none reserves a share for another.
            limit = partition_limit(budget, 0, 1, budget)
            run_beside(runs, lambda run, cancel: attempt(run, limit, cancel=cancel))
        else:
            for position, run in enumerate(runs):
                limit = partition_limit(
                    deadline - time.monotonic(),
                    len(runs) - position - 1,
                    len(runs),
                    budget,
                )
                attempt(run, limit)
    finally:
        # Last in the log: beside another partition, a failure's own report can
        # stand a thousand lines above the end, and a saved log has no summary.
        for label, node in tests:
            say(f"CI_BROWSER_FAILED_TEST {label}: {node}")
        if failed and (summary := os.environ.get("GITHUB_STEP_SUMMARY")):
            with open(summary, "a", encoding="utf-8") as stream:
                stream.write(job_summary(tests, kills, others))
    return failed


def write_plan(event, all_engines, output):
    """Append a run's browser jobs and engines to OUTPUT, GitHub's step output.

    ci.yml's decide job calls this (#2788): ``browser_jobs`` is the JSON
    list stewardship-browser-engine's matrix expands, and
    ``browser_engines`` the space-separated engines those jobs test, which
    the stewardship-browser gate requires to be every engine outside a pull
    request. Return the jobs.
    """
    jobs = list(browser_jobs(event, all_engines))
    engines = " ".join(browser_job_engines(jobs))
    with open(output, "a", encoding="utf-8") as stream:
        stream.write(f"browser_jobs={json.dumps(jobs)}\n")
        stream.write(f"browser_engines={engines}\n")
    print(f"CI_BROWSER_PLAN {event}: {len(jobs)} job(s) testing {engines}")
    return jobs


def main():
    """Expose only complete partition runners, with no arbitrary pytest options.

    ``--plan EVENT`` instead writes the run's browser jobs (write_plan).
    """
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument(
        "--runs",
        help='Partitions to run: of several engines in turn ("chromium:1/9 '
        'webkit:1/9"), or of one engine side by side ("chromium:1/2 chromium:2/2")',
    )
    mode.add_argument(
        "--plan",
        metavar="EVENT",
        help="Write the browser jobs for a run of this GitHub event to --output",
    )
    parser.add_argument(
        "--all-engines",
        choices=("true", "false"),
        help="With --plan: whether a pull request asked for every engine",
    )
    parser.add_argument("--output", help="With --plan: GitHub's step output file")
    args = parser.parse_args()
    if args.plan is not None:
        if not args.output:
            parser.exit(2, "--plan requires --output\n")
        write_plan(args.plan, args.all_engines == "true", args.output)
        return
    if args.output or args.all_engines:
        parser.exit(2, "--all-engines and --output apply only to --plan\n")
    try:
        runs = parse_browser_runs(args.runs)
    except ValueError as error:
        parser.exit(2, f"{error}\n")
    if failed := run_job(Path.cwd(), runs):
        parser.exit(1, f"Browser partitions failed: {', '.join(failed)}\n")


if __name__ == "__main__":
    main()
