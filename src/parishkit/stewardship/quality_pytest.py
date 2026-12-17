"""Opt-in CI progress and exact execution evidence; never a runtime plugin."""

import faulthandler
import fnmatch
import json
import os
import signal
import threading
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from .quality_select import chosen, load_selection
from .quality_sharding import (
    BROWSER_ENGINES,
    browser_estimate,
    browser_label,
    browser_partition,
    node_summary,
    parse_browser_partition,
    partition,
)

# Pin discovery semantics through pytest's public getini API. Changing these
# defaults is an explicit suite-ownership change, not an implicit CI override.
BROWSER_DISCOVERY = {
    "python_files": ["test_*.py", "*_test.py"],
    "python_classes": ["Test"],
    "python_functions": ["test"],
    "norecursedirs": [
        "*.egg",
        ".*",
        "_darcs",
        "build",
        "CVS",
        "dist",
        "node_modules",
        "venv",
        "{arch}",
    ],
}


# The signal the shard runner (quality_ci.run_child) sends a child at its
# deadline, before SIGABRT, asking for StackDump's safe dump.
STACK_DUMP_SIGNAL = signal.SIGUSR1


def pytest_addoption(parser):
    """Keep ordinary developer tests unchanged unless CI explicitly opts in."""
    parser.addoption("--ci-shard", help="Required PostgreSQL partition INDEX/COUNT")
    parser.addoption(
        "--ci-baseline",
        help="Required non-database baseline part PART/COUNT (#1205)",
    )
    parser.addoption(
        "--ci-baseline-split",
        help="The baseline split a part collects its own files from (#2789)",
    )
    parser.addoption("--ci-evidence", help="New outside-repository execution receipt")
    parser.addoption(
        "--ci-select",
        help="Partition only the database tests this selection file chooses",
    )
    parser.addoption(
        "--ci-progress", action="store_true", help="Timestamp test progress"
    )
    parser.addoption(
        "--ci-browser-engine",
        choices=BROWSER_ENGINES,
        help="Run one engine from the complete required browser suite",
    )
    parser.addoption(
        "--ci-browser-evidence", help="New external browser completion receipt"
    )
    parser.addoption(
        "--ci-browser-partition",
        help="Run job INDEX/COUNT of the selected engine's cases (default 1/1)",
    )
    parser.addoption(
        "--ci-stack-dump",
        type=float,
        metavar="SECONDS",
        help="Dump every thread's stack, safely, when a test runs this long, "
        f"and on {STACK_DUMP_SIGNAL.name} (#2688)",
    )


def pytest_configure(config):
    """Register state per pytest invocation, not across nested test sessions."""
    config.addinivalue_line(
        "markers",
        "sql_rules: asserts only that the database refuses something (a trigger, "
        "guard or grant); affected CI runs skip it unless the grants or its "
        "own file change",
    )
    if config.getoption("--ci-select") and not config.getoption("--ci-shard"):
        raise pytest.UsageError("A database test selection requires a shard")
    if config.getoption("--ci-shard") and config.getoption("--ci-baseline"):
        raise pytest.UsageError("A CI run is a database shard or a baseline part")
    if bool(config.getoption("--ci-baseline")) is not bool(
        config.getoption("--ci-baseline-split")
    ):
        raise pytest.UsageError("A baseline part and its split go together")
    if config.getoption("--ci-evidence") and not (
        config.getoption("--ci-shard") or config.getoption("--ci-baseline")
    ):
        raise pytest.UsageError("CI evidence requires a shard or a baseline part")
    if config.getoption("--ci-browser-evidence") and not config.getoption(
        "--ci-browser-engine"
    ):
        raise pytest.UsageError("Browser evidence requires an engine partition")
    if config.getoption("--ci-browser-partition") and not config.getoption(
        "--ci-browser-engine"
    ):
        raise pytest.UsageError("A browser partition requires an engine")
    if any(
        config.getoption(option)
        for option in ("--ci-shard", "--ci-baseline", "--ci-progress")
    ):
        config.pluginmanager.register(Progress(config), "stewardship-ci-progress")
    if config.getoption("--ci-browser-engine"):
        config.pluginmanager.register(
            BrowserSelection(config), "stewardship-browser-selection"
        )
    if (seconds := config.getoption("--ci-stack-dump")) is not None:
        if not seconds > 0:
            raise pytest.UsageError("--ci-stack-dump needs a positive number")
        config.pluginmanager.register(StackDump(seconds), "stewardship-stack-dump")


class StackDump:
    """Dump every thread's stack without risking a crash (#2688).

    pytest's ``faulthandler_timeout`` dumps from faulthandler's C watchdog
    thread, which reads the other threads' frames without the GIL while they
    keep running. Twice a main thread busy creating frames was read
    mid-change and the dump itself died of SIGSEGV, losing the stack it was
    for (#2675; docs/guides/stewardship-shard-watchdog.md). A handler from
    ``faulthandler.register`` has the same flaw: it dumps inside the C signal
    handler, wherever the signal interrupted. Calling
    ``faulthandler.dump_traceback`` from Python instead holds the GIL. In
    CPython's GIL build only the GIL's holder changes frames, and every other
    thread let go of it at a safe point, so each stack is read whole.

    Both triggers call it from Python:

    - A per-test timer thread, after ``seconds`` of setup, call and teardown
      together, as ``faulthandler_timeout`` measured. It also dumps while the
      main thread waits in C with the GIL released (on PostgreSQL, say),
      which a main-thread signal handler would reach only once the C call
      returns.
    - STACK_DUMP_SIGNAL, which the shard runner sends at its deadline. Python
      runs its handler on the main thread between bytecodes. After dumping,
      the handler turns off faulthandler's fatal-signal dump, so the
      runner's SIGABRT next ends the child without a second, unsafe dump.

    If the main thread never comes back to Python, neither can run; the
    runner's SIGABRT then still gets faulthandler's own dump, as the last
    resort. That dump is safe only if the stuck thread holds the GIL; if
    it released it and another thread is still running Python, it can
    crash as before. Any test past the timer already has the safe dump.
    """

    def __init__(self, seconds):
        """Install the signal handler, writing to a private copy of stderr.

        pytest calls this from ``pytest_configure`` on the main thread,
        while output capture is suspended, so fd 2 is the real standard
        error. During a test fd 2 points at a capture file that a hung,
        killed test never shows, so the dump writes to a duplicate, as
        pytest's faulthandler plugin does.
        """
        self.seconds = seconds
        self.fd = os.dup(2)
        self.previous = signal.signal(STACK_DUMP_SIGNAL, self.on_signal)

    def dump(self, header):
        """Write ``header``, then every thread's stack, holding the GIL."""
        os.write(self.fd, f"{header}\n".encode())
        faulthandler.dump_traceback(file=self.fd, all_threads=True)

    def on_signal(self, signum, frame):
        """At the runner's deadline: dump, then let SIGABRT just end us."""
        self.dump(
            f"CI shard deadline: stack dump on {STACK_DUMP_SIGNAL.name} "
            "before the runner ends this run"
        )
        faulthandler.disable()

    @pytest.hookimpl(wrapper=True)
    def pytest_runtest_protocol(self, item):
        """Arm a timer for one test's setup, call and teardown."""
        timer = threading.Timer(
            self.seconds,
            self.dump,
            [
                f"Timeout ({timedelta(seconds=self.seconds)})! {item.nodeid} "
                "is still running; stack dump of every thread:"
            ],
        )
        timer.daemon = True
        timer.start()
        try:
            return (yield)
        finally:
            timer.cancel()
            # A dump already under way finishes before the next test starts,
            # so its output stays whole and the fd stays open while it writes.
            timer.join()

    def pytest_unconfigure(self, config):
        """Restore the previous signal handler and close the duplicate."""
        signal.signal(STACK_DUMP_SIGNAL, self.previous)
        os.close(self.fd)


def failures_path(receipt):
    """The sidecar beside a browser or database receipt listing failed phases."""
    return receipt.with_name(f"{receipt.name}.failed")


def running_path(receipt):
    """The sidecar beside a browser receipt naming the test that last started."""
    return receipt.with_name(f"{receipt.name}.running")


def progress_path(receipt):
    """The sidecar beside a browser receipt logging each test's start and end."""
    return receipt.with_name(f"{receipt.name}.progress")


class BrowserSelection:
    """A CI-only complete-suite partition; normal developer selection is unchanged."""

    def __init__(self, config):
        """Reject partial selectors and mixed profiles before collecting the suite."""
        self.config = config
        self.engine = config.getoption("--ci-browser-engine")
        try:
            self.partition = parse_browser_partition(
                config.getoption("--ci-browser-partition") or "1/1"
            )
        except ValueError as error:
            raise pytest.UsageError(str(error)) from error
        self.directory = config.rootpath.resolve() / "tests/stewardship/browser"
        self.selected = []
        self.executed = []
        self.seconds = {}
        self.evidence = None
        self.started = None
        if value := config.getoption("--ci-browser-evidence"):
            self.evidence = Path(value).resolve()
            if self.evidence.exists() or self.evidence.is_relative_to(
                config.rootpath.resolve()
            ):
                raise pytest.UsageError("Browser evidence must be a new external path")
        if (
            not config.getoption("--require-no-skips")
            or os.environ.get("PARISHKIT_RUN_BROWSER_TESTS") != "1"
            or config.getoption("--ci-shard")
            or config.getoption("--ci-evidence")
            or config.getoption("--require-postgresql-tests")
            or len(config.args) != 1
            or Path(config.args[0]).resolve() != self.directory
            or any(
                config.getoption(option, default=False)
                for option in (
                    "keyword",
                    "markexpr",
                    "deselect",
                    "lf",
                    "stepwise",
                    "stepwise_skip",
                    "stepwise_reset",
                    "ignore",
                    "ignore_glob",
                    "collectonly",
                    "setuponly",
                    "setupplan",
                    "inifilename",
                    "markers",
                )
            )
            # No -o overrides at all: the stack dump is --ci-stack-dump now,
            # not faulthandler_timeout (#2697).
            or config.getoption("override_ini", default=None)
            or any(
                config.getini(name) != expected
                for name, expected in BROWSER_DISCOVERY.items()
            )
        ):
            raise pytest.UsageError(
                "CI browser selection requires the complete opted-in browser suite "
                "with --require-no-skips and no other selection/profile options"
            )

    @pytest.hookimpl(trylast=True)
    def pytest_collection_modifyitems(self, items):
        """Fail on unknown ownership, then retain exactly this engine's cases."""
        if any(
            not item.path.resolve().is_relative_to(self.directory) for item in items
        ):
            raise pytest.UsageError("CI browser selection admits only browser tests")
        cases = [
            (
                item.nodeid,
                getattr(getattr(item, "callspec", None), "params", {}).get(
                    "browser_engine"
                ),
            )
            for item in items
        ]
        try:
            selected = set(browser_partition(cases, self.engine, *self.partition))
        except ValueError as error:
            raise pytest.UsageError(str(error)) from error
        self.selected = sorted(selected)
        removed = [item for item in items if item.nodeid not in selected]
        items[:] = [item for item in items if item.nodeid in selected]
        self.config.hook.pytest_deselected(items=removed)
        reporter = self.config.pluginmanager.get_plugin("terminalreporter")
        reporter.write_line(
            f"CI_BROWSER_PARTITION {browser_label(self.engine, *self.partition)}: "
            f"{len(selected):,} out of "
            f"{len(cases):,} ({len(selected) / len(cases):.1%}) cases, "
            f"estimated {browser_estimate(self.selected, self.engine):,.0f} s"
        )
        # Timed from here, so the actual figure is execution, like the estimate.
        self.started = time.monotonic()

    def pytest_runtest_logstart(self, nodeid, location):
        """Name the test now starting in the receipt's running sidecar.

        Overwritten for each test, so a parent that kills this run for its
        time budget can say which test was running (#2001).
        """
        if self.evidence:
            self.log_progress(f"START {nodeid}")
            # Temp file plus os.replace, so a kill never leaves it empty.
            path = running_path(self.evidence)
            temp = path.with_name(path.name + ".tmp")
            temp.write_text(f"{nodeid}\n", encoding="utf-8")
            os.replace(temp, path)

    def log_progress(self, line):
        """Append LINE to the progress sidecar, closing it so a kill loses nothing.

        The parent prints the running and last completed tests from this
        file when it kills a partition at its budget (#2355).
        """
        with progress_path(self.evidence).open("a", encoding="utf-8") as stream:
            stream.write(f"{line}\n")

    def pytest_runtest_logreport(self, report):
        """Count actual assertion-body execution, not collection or fixture setup.

        Also append each failed phase's node ID to the receipt's failure
        sidecar as it happens, so a parent that kills this run for exceeding
        its time budget can still say whether any test had failed (#1112).
        """
        if report.when == "call" and report.passed:
            self.executed.append(report.nodeid)
        if self.evidence:
            # A test's seconds are its setup, call and teardown together.
            seconds = self.seconds[report.nodeid] = (
                self.seconds.get(report.nodeid, 0) + report.duration
            )
            if report.when == "teardown":
                self.log_progress(f"END {report.nodeid} elapsed={seconds:.3f}s")
        if report.failed and self.evidence:
            with failures_path(self.evidence).open("a", encoding="utf-8") as stream:
                stream.write(f"{report.nodeid}\n")

    def pytest_sessionfinish(self, session, exitstatus):
        """A successful early exit must not turn incomplete execution green.

        Also log estimated against actual seconds, pass or fail, so drifting
        browser cost hints (quality_sharding) show up in ordinary job logs.
        """
        if self.started is not None:
            self.config.pluginmanager.get_plugin("terminalreporter").write_line(
                f"CI_BROWSER_TIMING {browser_label(self.engine, *self.partition)}: "
                f"estimated {browser_estimate(self.selected, self.engine):,.0f} s, "
                f"actual {time.monotonic() - self.started:,.0f} s"
            )
        if exitstatus != 0:
            return
        if not self.selected or sorted(self.executed) != self.selected:
            session.exitstatus = pytest.ExitCode.TESTS_FAILED
            self.config.pluginmanager.get_plugin("terminalreporter").write_line(
                "CI browser partition did not execute every selected assertion body"
            )
            return
        if self.evidence:
            with self.evidence.open("x", encoding="utf-8") as stream:
                json.dump(
                    {
                        "engine": self.engine,
                        "partition": list(self.partition),
                        "selected": self.selected,
                        "executed": sorted(self.executed),
                    },
                    stream,
                )


class Progress:
    """Track collection, completed teardown and elapsed time without test locals.

    A database shard (``--ci-shard``) partitions the database tests and
    logs every test's start and end. A baseline part (``--ci-baseline``,
    #1205) runs its share of the whole non-database run instead, quietly,
    and its receipt records digests rather than node IDs (see
    ``baseline_receipt``). It collects only the files its precomputed split
    (``--ci-baseline-split``, ``quality_sharding.split_baseline``) names,
    and must collect exactly the tests the split expects there (#2789).
    """

    def __init__(self, config):
        """Validate explicit partition inputs before collecting any tests."""
        self.config = config
        self.baseline = bool(config.getoption("--ci-baseline"))
        # A baseline part's files, the summary of the tests they must
        # collect, and the whole suite's summary, from its split.
        self.files = None
        self.expected = None
        self.whole = None
        self.started = {}
        self.durations = {}
        self.completed = []
        self.universe = []
        self.selected = []
        self.subset = None
        self.shard = None
        self.evidence = None
        self.selection = None
        if value := config.getoption("--ci-shard") or config.getoption("--ci-baseline"):
            try:
                index, count = [int(part) for part in value.split("/")]
                partition([], index, count)
                self.shard = (index, count)
                if self.baseline is bool(
                    config.getoption("--require-postgresql-tests")
                ):
                    # Database shards need the database gate; the baseline,
                    # which runs without a database, must not have it.
                    raise ValueError("Database gate does not match the run")
                self.evidence = Path(config.getoption("--ci-evidence")).resolve()
                if (
                    self.evidence.is_relative_to(config.rootpath.resolve())
                    or self.evidence.exists()
                ):
                    raise ValueError("Evidence must be a new external path")
                if path := config.getoption("--ci-select"):
                    self.selection = load_selection(path)
                if self.baseline:
                    self.load_split(config.getoption("--ci-baseline-split"))
            except (TypeError, ValueError, KeyError, IndexError, OSError) as error:
                raise pytest.UsageError("Invalid CI shard/evidence options") from error

    def load_split(self, path):
        """Read this baseline part's files and expected tests from its split.

        Any shape but a split into exactly this run's count of parts, each
        naming at least one file and a test count, is refused.
        """
        index, count = self.shard
        split = json.loads(Path(path).read_text(encoding="utf-8"))
        entry = split["split"][index - 1]
        files = entry["files"]
        if (
            split["parts"] != count
            or len(split["split"]) != count
            or type(files) is not list
            or not files
            or any(type(name) is not str or not name for name in files)
            or type(entry["count"]) is not int
            or entry["count"] < 1
        ):
            raise ValueError("Invalid baseline split")
        self.files = set(files)
        self.expected = {"count": entry["count"], "sha256": entry["sha256"]}
        whole = split["universe"]
        self.whole = {"count": whole["count"], "sha256": whole["sha256"]}

    def pytest_ignore_collect(self, collection_path, config):
        """In a baseline part, skip collecting test files its split gave others.

        Only test modules are left out (``python_files``); directories,
        conftest and other support files load as in a whole-suite run, so
        each collected test keeps its node ID.
        """
        if self.files is None or not any(
            fnmatch.fnmatch(collection_path.name, pattern)
            for pattern in config.getini("python_files")
        ):
            return None
        try:
            name = collection_path.relative_to(config.rootpath).as_posix()
        except ValueError:
            return None
        return True if name not in self.files else None

    @pytest.hookimpl(trylast=True)
    def pytest_collection_modifyitems(self, items):
        """Partition the entire database suite, or an explicit selection of it.

        Without ``--ci-select`` an empty partition fails closed. A selection
        (an "affected" run only) may leave a partition empty: few tests can
        spread thinner than the fixed partition count.
        """
        if self.shard is None:
            return
        if self.baseline:
            # Its files' tests are its whole share: a missing, extra or
            # renamed test means the split is not this suite's.
            self.selected = sorted(item.nodeid for item in items)
            if not self.selected:
                raise pytest.UsageError("CI baseline part selected no tests")
            if node_summary(self.selected) != self.expected:
                raise pytest.UsageError(
                    "CI baseline part collected other tests than its split names"
                )
            return
        directory = self.config.rootpath / "tests/stewardship/database"
        if any(not item.path.is_relative_to(directory) for item in items):
            raise pytest.UsageError("CI shards must contain only database tests")
        self.universe = sorted(item.nodeid for item in items)
        pool = self.universe
        if self.selection is not None:
            self.subset = pool = sorted(
                item.nodeid
                for item in items
                if chosen(
                    item.nodeid,
                    item.get_closest_marker("sql_rules") is not None,
                    self.selection,
                )
            )
        self.selected = partition(pool, *self.shard)
        if not self.selected and self.selection is None:
            raise pytest.UsageError("CI partition selected no tests")
        selected = set(self.selected)
        removed = [item for item in items if item.nodeid not in selected]
        items[:] = [item for item in items if item.nodeid in selected]
        self.config.hook.pytest_deselected(items=removed)

    def emit(self, message):
        """Flush safe test identifiers/timing so a live log shows actual progress."""
        stamp = datetime.now(UTC).isoformat(timespec="seconds")
        reporter = self.config.pluginmanager.get_plugin("terminalreporter")
        reporter.write_line(f"CI_PROGRESS {stamp} {message}")
        reporter.flush()

    def pytest_runtest_logstart(self, nodeid, location):
        """Identify the active test before its fixtures can block.

        A baseline part stays quiet: a line per test would add tens of
        thousands of log lines, some of them megabytes long.
        """
        if self.baseline:
            return
        self.started[nodeid] = time.monotonic()
        self.emit(f"START {nodeid}")

    def pytest_runtest_logreport(self, report):
        """A test is complete only after teardown, not just its assertion body.

        A database shard also appends each failed phase's node ID to the
        failure sidecar beside its receipt as it happens, so the shadow
        selection check (``quality_select.report_misses``, #2844) can tell
        whether a selection would have run every failing test.
        """
        if report.when == "teardown":
            self.completed.append(report.nodeid)
        if self.baseline:
            return
        if report.failed and self.evidence:
            with failures_path(self.evidence).open("a", encoding="utf-8") as stream:
                stream.write(f"{report.nodeid}\n")
        self.durations.setdefault(report.nodeid, {})[report.when] = report.duration
        if report.when == "teardown":
            elapsed = time.monotonic() - self.started.pop(report.nodeid)
            self.emit(f"END {report.nodeid} elapsed={elapsed:.3f}s")

    def pytest_sessionfinish(self, session, exitstatus):
        """Emit a fresh success receipt only for a fully executed partition."""
        if (
            self.selection is not None
            and not self.selected
            and exitstatus == pytest.ExitCode.NO_TESTS_COLLECTED
        ):
            # A selection's empty partition ran nothing, which is complete.
            session.exitstatus = exitstatus = pytest.ExitCode.OK
        if self.shard is None or exitstatus != 0:
            return
        if sorted(self.completed) != self.selected:
            session.exitstatus = pytest.ExitCode.TESTS_FAILED
            return
        if self.baseline:
            with self.evidence.open("x", encoding="utf-8") as stream:
                json.dump(
                    baseline_receipt(
                        *self.shard, self.whole, self.selected, self.completed
                    ),
                    stream,
                )
            return
        with self.evidence.open("x", encoding="utf-8") as stream:
            evidence = {
                "universe": self.universe,
                "selected": self.selected,
                "completed": sorted(self.completed),
            }
            # Only a selection records its subset, so quality_ci.combine (full
            # runs and release evidence) rejects selected evidence outright.
            if self.subset is not None:
                evidence["subset"] = self.subset
            json.dump(evidence, stream)
        # Keep optional scheduling diagnostics outside the strictly validated
        # execution receipt consumed by quality_ci.combine.
        with self.evidence.with_suffix(".timings.json").open(
            "x", encoding="utf-8"
        ) as stream:
            json.dump(self.durations, stream)


def baseline_receipt(part, parts, universe, selected, completed):
    """The execution receipt one non-database baseline part writes (#1205).

    It holds each set's ``node_summary`` (count and digest) rather than node
    IDs, which can be megabytes long. ``universe`` is already the whole
    suite's summary, since a part collects only its own files (#2789).
    ``quality_ci.combine`` builds the same receipt for every part from a
    split that no carrier made (``quality_ci.verify_baseline``) and requires
    each to match, so the parts together ran every test once.
    """
    return {
        "part": part,
        "parts": parts,
        "universe": universe,
        "selected": node_summary(selected),
        "completed": node_summary(completed),
    }
