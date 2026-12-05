"""TERM, grace, KILL and reap for the offline restore commands' children.

PS-R-013 (stopping escalates) and PS-R-015 (wait for and reap every
child), proposed in #2638, also through the restore commands that use
them. Every case drives fake processes: no real process is started or
signalled (PS-R-017, stubbed).
"""

import io
import json
import logging
import signal
import subprocess

import pytest

from parishkit.stewardship import (
    child_stop,
    observability,
    restore_check,
    restore_compare,
)


class FakeProcess:
    """A Popen stand-in that records signals and ends as scripted.

    ``ends_on`` is the signal that ends it ("term", "kill" or None for one
    stuck in the kernel). Like Popen, it sends nothing once reaped.
    """

    def __init__(self, ends_on="term", *, timeout_first=False):
        self.ends_on = ends_on
        self.timeout_first = timeout_first
        self.returncode = None
        self.sent = []
        self.waits = []
        self.closed = []
        self.stdin = self.stdout = self.stderr = None

    def _send(self, name):
        """Record one signal unless reaped; end if it is the one that ends it."""
        if self.returncode is not None:
            return
        self.sent.append(name)
        if name == self.ends_on or (name == "kill" and self.ends_on == "term"):
            self.ended = name

    def terminate(self):
        """TERM."""
        self._send("term")

    def kill(self):
        """KILL."""
        self._send("kill")

    def wait(self, timeout=None):
        """Reap once a signal has ended it; otherwise time out."""
        self.waits.append(timeout)
        if getattr(self, "ended", None):
            self.returncode = -15 if self.ended == "term" else -9
            return self.returncode
        raise subprocess.TimeoutExpired("fake", timeout)

    def communicate(self, timeout=None):
        """Time out (the limit) or finish with output, as scripted."""
        if self.timeout_first:
            raise subprocess.TimeoutExpired("fake", timeout)
        self.returncode = 0
        return b"out", None


def test_a_child_that_ends_on_term_gets_no_kill():
    """TERM, then it is reaped within the grace."""
    process = FakeProcess("term")
    assert child_stop.stop_children([process], grace=3) is True
    assert process.sent == ["term"] and process.returncode == -15


def test_a_child_that_ignores_term_gets_kill_after_the_grace():
    """TERM, the full grace, then KILL and a bounded reap."""
    process = FakeProcess("kill")
    assert child_stop.stop_children([process], grace=3) is True
    assert process.sent == ["term", "kill"] and process.returncode == -9
    assert process.waits[0] == pytest.approx(3, abs=0.5)
    assert process.waits[-1] == pytest.approx(child_stop.KILL_WAIT_SECONDS, abs=0.5)


def test_only_the_children_still_running_get_kill():
    """Two children (a pipeline): the one that ended on TERM is not signalled again."""
    ended, stubborn = FakeProcess("term"), FakeProcess("kill")
    assert child_stop.stop_children([ended, stubborn], grace=0) is True
    assert ended.sent == ["term"] and stubborn.sent == ["term", "kill"]


def test_a_child_stuck_after_kill_is_left_unreaped_and_reported():
    """PS-R-015's exception: no further signal, no unbounded wait, False."""
    process = FakeProcess(None)
    assert child_stop.stop_children([process], grace=0) is False
    assert process.sent == ["term", "kill"] and process.returncode is None
    assert all(wait is not None for wait in process.waits)


def never(*args):
    """A timeout record that must not be written."""
    raise AssertionError("no timeout record expected")


def test_run_limited_stops_a_child_past_its_limit(monkeypatch):
    """The limit writes one record with the elapsed time, then raises
    LimitReached with the elapsed time and the outcome."""
    process = FakeProcess("term", timeout_first=True)
    monkeypatch.setattr(child_stop.subprocess, "Popen", lambda *a, **k: process)
    records = []
    with pytest.raises(child_stop.LimitReached) as stopped:
        child_stop.run_limited(
            ["pg_restore"], seconds=1, grace=0, record=records.append
        )
    assert stopped.value.ended is True and stopped.value.elapsed >= 0
    assert process.sent == ["term"]
    assert len(records) == 1 and 0 <= records[0] <= stopped.value.elapsed


def test_run_limited_stops_the_child_on_an_interrupt_too(monkeypatch):
    """A Ctrl-C while waiting stops the child the same way, then propagates."""
    process = FakeProcess("term")

    def interrupted(timeout=None):
        """Ctrl-C arrives while waiting for the child."""
        raise KeyboardInterrupt

    process.communicate = interrupted
    monkeypatch.setattr(child_stop.subprocess, "Popen", lambda *a, **k: process)
    with pytest.raises(KeyboardInterrupt):
        child_stop.run_limited(["pg_restore"], seconds=1, grace=0, record=never)
    assert process.sent == ["term"]


def test_a_ctrl_c_just_after_the_limit_still_stops_the_child(monkeypatch):
    """A Ctrl-C that lands after the limit is caught but before the stop
    holds it is raised in the timeout handler; the child is still stopped
    and reaped (with no record), and the interrupt propagates."""
    process = FakeProcess("term", timeout_first=True)
    monkeypatch.setattr(child_stop.subprocess, "Popen", lambda *a, **k: process)
    real_stop = child_stop.stop_children
    calls = []

    def stop(processes, **options):
        """The first stop is cut off by Ctrl-C before it holds anything."""
        calls.append(options)
        if len(calls) == 1:
            raise KeyboardInterrupt
        return real_stop(processes, **options)

    monkeypatch.setattr(child_stop, "stop_children", stop)
    with pytest.raises(KeyboardInterrupt):
        child_stop.run_limited(["pg_restore"], seconds=1, grace=0, record=never)
    assert len(calls) == 2 and "then" not in calls[1]
    assert process.sent == ["term"] and process.returncode == -15


def test_signals_held_holds_nothing_off_the_main_thread():
    """Python sets handlers only in the main thread: elsewhere the block
    runs with the handlers untouched and an empty list."""
    import threading

    before = signal.getsignal(signal.SIGINT)
    seen = []

    def body():
        """Enter the hold in a worker thread."""
        with child_stop.signals_held() as caught:
            seen.append((signal.getsignal(signal.SIGINT), caught))

    worker = threading.Thread(target=body)
    worker.start()
    worker.join()
    assert seen == [(before, [])]
    assert signal.getsignal(signal.SIGINT) is before


def test_nested_holds_put_back_the_outer_handler():
    """An inner hold puts back the outer hold's handler, which still counts
    into the outer list; the outer one then puts back the original."""
    before = signal.getsignal(signal.SIGINT)
    with child_stop.signals_held() as outer:
        outer_handler = signal.getsignal(signal.SIGINT)
        with child_stop.signals_held() as inner:
            signal.getsignal(signal.SIGINT)(signal.SIGINT, None)
        assert signal.getsignal(signal.SIGINT) is outer_handler
        outer_handler(signal.SIGINT, None)
    assert (inner, outer) == ([signal.SIGINT], [signal.SIGINT])
    assert signal.getsignal(signal.SIGINT) is before


def test_run_limited_returns_what_a_finished_child_wrote(monkeypatch):
    """A child that ends in time is never signalled."""
    process = FakeProcess("term")
    monkeypatch.setattr(child_stop.subprocess, "Popen", lambda *a, **k: process)
    completed = child_stop.run_limited(["pg_restore"], seconds=1, record=never)
    assert (completed.returncode, completed.stdout) == (0, b"out")
    assert process.sent == []


def test_a_second_ctrl_c_during_the_stop_still_gets_kill_reap_and_record():
    """PS-R-016: a Ctrl-C while children are stopped, or while the record
    is written, is held, so the KILL, the bounded reap and the record still
    happen and the handler is put back.

    The handler is called directly, as the signal would call it: no real
    signal is sent.
    """
    before = signal.getsignal(signal.SIGINT)
    process = FakeProcess("kill")
    wait = process.wait

    def interrupted(timeout=None):
        """Ctrl-C arrives during the first wait (the grace)."""
        if not process.waits:
            signal.getsignal(signal.SIGINT)(signal.SIGINT, None)
        return wait(timeout)

    def record():
        """Ctrl-C arrives again while the record is written."""
        signal.getsignal(signal.SIGINT)(signal.SIGINT, None)
        records.append(process.returncode)

    records = []
    process.wait = interrupted
    assert child_stop.stop_children([process], grace=0, then=record) is True
    assert process.sent == ["term", "kill"] and process.returncode == -9
    assert records == [-9]
    assert signal.getsignal(signal.SIGINT) is before


def _stuck(monkeypatch, *processes):
    """Popen hands out ``processes`` in turn; every tool is "installed"."""
    started = iter(processes)
    monkeypatch.setattr(child_stop.subprocess, "Popen", lambda *a, **k: next(started))
    for module in (restore_check, restore_compare):
        monkeypatch.setattr(module.shutil, "which", lambda name: f"/fake/{name}")


def _timeout_lines(caplog):
    """The timeout records logged so far, as their ``extra`` fields."""
    lines = [
        json.loads(observability.SafeJsonFormatter().format(record))
        for record in caplog.records
    ]
    return [line["extra"] for line in lines if "timeout" in line.get("extra", {})]


def test_restore_check_says_when_pg_restore_survives_kill(monkeypatch, caplog):
    """PS-R-015's exception through its caller: the timeout is logged, then
    the refusal says the child did not end (not just "too long")."""
    caplog.set_level(logging.WARNING, logger="parishkit.stewardship")
    process = FakeProcess(None, timeout_first=True)
    _stuck(monkeypatch, process)
    with pytest.raises(restore_check.RestoreCheckRefused) as refused:
        restore_check.dump_migrations("dump", seconds=1)
    assert str(refused.value) == "pg_restore did not end after it was killed."
    assert str(refused.value) in restore_check.ADVICE
    assert process.sent == ["term", "kill"] and process.returncode is None
    [line] = _timeout_lines(caplog)
    assert (line["timeout"], line["limit_seconds"]) == (restore_check.DUMP_READ, 1)


def test_restore_compare_says_when_a_load_survives_kill(monkeypatch, caplog):
    """The same for restore-compare's load of the dump."""
    caplog.set_level(logging.WARNING, logger="parishkit.stewardship")
    process = FakeProcess(None, timeout_first=True)
    _stuck(monkeypatch, process)
    with pytest.raises(restore_compare.RestoreCompareRefused, match="did not end"):
        restore_compare.load_dump("dump", host="h", port=1, password="pw", seconds=1)
    [line] = _timeout_lines(caplog)
    assert (line["timeout"], line["limit_seconds"]) == (restore_compare.LOAD, 1)


def _pipeline(monkeypatch, producer, consumer):
    """Start copy_migrated with fake pg_dump and pg_restore processes."""
    producer.stdout = io.BytesIO()
    _stuck(monkeypatch, producer, consumer)
    restore_compare.copy_migrated(host="h", port=1, password="pw", seconds=1)


def test_a_copy_stuck_after_kill_is_logged_and_says_so(monkeypatch, caplog):
    """Both sides past the limit: TERM, KILL, then the "did not end" refusal."""
    caplog.set_level(logging.WARNING, logger="parishkit.stewardship")
    producer, consumer = FakeProcess(None), FakeProcess(None)
    with pytest.raises(restore_compare.RestoreCompareRefused, match="did not end"):
        _pipeline(monkeypatch, producer, consumer)
    assert producer.sent == consumer.sent == ["term", "kill"]
    assert producer.stdout.closed
    [line] = _timeout_lines(caplog)
    assert line["timeout"] == restore_compare.LOAD


def test_an_interrupt_during_the_copy_stops_both_sides(monkeypatch, caplog):
    """A Ctrl-C while waiting stops and reaps both, then propagates; it is
    not a timeout, so no timeout record is written."""
    caplog.set_level(logging.WARNING, logger="parishkit.stewardship")
    producer, consumer = FakeProcess("term"), FakeProcess("term")
    wait = consumer.wait

    def interrupted(timeout=None):
        """Ctrl-C arrives during the limited wait for pg_restore."""
        if not consumer.waits:
            consumer.waits.append(timeout)
            raise KeyboardInterrupt
        return wait(timeout)

    consumer.wait = interrupted
    with pytest.raises(KeyboardInterrupt):
        _pipeline(monkeypatch, producer, consumer)
    assert producer.sent == consumer.sent == ["term"]
    assert producer.returncode == consumer.returncode == -15
    assert producer.stdout.closed and not _timeout_lines(caplog)


def test_a_failed_pg_restore_start_stops_the_running_pg_dump(monkeypatch):
    """The second Popen fails: pg_dump, already running, is stopped and
    reaped, its pipe closed, and the error propagates."""
    producer = FakeProcess("term")
    producer.stdout = io.BytesIO()
    started = iter([producer])

    def popen(*args, **options):
        """pg_dump starts; pg_restore cannot."""
        for process in started:
            return process
        raise OSError("no pg_restore")

    monkeypatch.setattr(child_stop.subprocess, "Popen", popen)
    monkeypatch.setattr(restore_compare.shutil, "which", lambda name: f"/x/{name}")
    with pytest.raises(OSError, match="no pg_restore"):
        restore_compare.copy_migrated(host="h", port=1, password="pw", seconds=1)
    assert producer.sent == ["term"] and producer.returncode == -15
    assert producer.stdout.closed
