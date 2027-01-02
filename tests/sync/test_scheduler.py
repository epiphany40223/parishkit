"""The scheduler's life in the web worker (jobs spec, How a step dies with its
supervisor, Never twice at once; #2214 tasks 6.1 and 6.2). The same in a real
container: ``image/test_job_lifetime.py``."""

import fcntl
import os
import sys
import threading
from datetime import timedelta
from types import SimpleNamespace

import pytest
from gunicorn.errors import HaltServer

from parishkit.sync import gunicorn_conf, logbook, maintenance, runtime, scheduler
from parishkit.sync.core.models import CoreSettings
from parishkit.sync.jobs import loop, queue
from parishkit.sync.jobs.models import Run, State, Step

from .planned_jobs import CALENDARS, EVERY, NOW, planted, setting, turn_on
from .test_jobs_scheduler import PAT, Stage, failing, nothing_real  # noqa: F401

# As the kernel writes them.
ONE, ANOTHER = (
    f"{part * 8}-{part * 4}-4{part * 3}-a{part * 3}-{part * 12}" for part in "1b"
)


class Loop:
    """In place of the real one: what the scheduler does with it."""

    made: list = []
    owes = False

    def __init__(self, paths, *, alive, after_a_crash, rebooted, settled):
        self.paths, self.alive, self.calls = paths, alive, []
        self.after_a_crash, self.rebooted = after_a_crash, rebooted
        self.settled = settled
        Loop.made.append(self)

    def start(self):
        """Note it."""
        self.calls.append("start")

    def wake(self):
        """Note it."""
        self.calls.append("wake")

    def join(self, timeout):
        """Note it."""
        self.calls.append(timeout)

    def steps(self):
        """Some numbers."""
        return 2, 1

    def owes_a_crash(self):
        """A test says so."""
        return self.owes


@pytest.fixture
def container(monkeypatch, tmp_path):
    """As if in Sync's container, with a loop that does nothing. Gives the
    web worker."""
    monkeypatch.setattr(sys, "platform", "linux")
    boot = runtime.load(overrides={"data_dir": tmp_path}, environ={})
    monkeypatch.setattr(runtime, "_current", boot)
    monkeypatch.setattr(loop, "Loop", Loop)
    monkeypatch.setattr(Loop, "made", [])
    monkeypatch.setattr(scheduler, "_loop", None)
    monkeypatch.setattr(scheduler, "_lock", None)
    monkeypatch.setattr(scheduler, "BOOT_ID", tmp_path / "boot_id")
    (tmp_path / "boot_id").write_text(f"{ONE}\n")
    monkeypatch.setattr(scheduler, "_ending", threading.Event())
    yield SimpleNamespace(ppid=1, alive=True)
    if scheduler._lock is not None:
        os.close(scheduler._lock)


# ---- The start ---------------------------------------------------------------


@pytest.mark.parametrize(("platform", "parent"), [("darwin", 1), ("linux", 4321)])
def test_outside_the_container_no_scheduler_runs(
    container, monkeypatch, caplog, tmp_path, platform, parent
):
    """Nor does it take the lock, which would stop the real one. The portal
    goes on, and the log says so."""
    monkeypatch.setattr(sys, "platform", platform)
    container.ppid = parent
    scheduler.start(container)
    assert Loop.made == [] and scheduler.steps() == (0, 0)
    assert not (tmp_path / scheduler.LOCK_FILE).exists()
    assert "only in Sync's own container" in caplog.text
    scheduler.stop(normal=True)


def test_in_the_container_it_runs_with_the_volumes_lock(container, tmp_path):
    """Which nobody can share, and no program that the worker starts inherits."""
    scheduler.start(container)
    (made,) = Loop.made
    assert made.calls == ["start"] and made.paths.data_dir == tmp_path
    assert scheduler.steps() == (2, 1)
    assert not os.get_inheritable(scheduler._lock)
    path = tmp_path / scheduler.LOCK_FILE
    assert path.stat().st_mode & 0o777 == 0o600
    with path.open() as other, pytest.raises(BlockingIOError):
        fcntl.flock(other, fcntl.LOCK_SH | fcntl.LOCK_NB)


def test_without_the_lock_the_worker_does_not_start(
    container, monkeypatch, tmp_path, caplog
):
    """A second container on the volume says so, and gunicorn ends with it, as
    its status is the one for a worker that can't start."""
    from gunicorn.arbiter import Arbiter

    kept = []

    def flush(seconds):
        """Note what had been said by then."""
        kept.append((seconds, caplog.text))

    monkeypatch.setattr(logbook, "flush", flush)
    with (tmp_path / scheduler.LOCK_FILE).open("w") as other:
        fcntl.flock(other, fcntl.LOCK_EX)
        with pytest.raises(SystemExit) as ended:
            scheduler.start(container)
    assert ended.value.code == Arbiter.WORKER_BOOT_ERROR
    assert Loop.made == [] and scheduler.steps() == (0, 0)
    # The log is written by a thread, which ends with the worker.
    ((seconds, said),) = kept
    assert seconds == scheduler.LAST_WORDS
    assert "another Sync runs on this data volume" in said


def test_a_lock_file_that_can_not_be_opened_stops_it_too(container, tmp_path, caplog):
    """Nobody knows then whether another one runs."""
    (tmp_path / scheduler.LOCK_FILE).symlink_to("elsewhere")
    with pytest.raises(SystemExit):
        scheduler.start(container)
    assert Loop.made == [] and "can't be locked (" in caplog.text


# ---- The end -----------------------------------------------------------------


def test_it_sees_a_stop_of_sync_by_itself(container):
    """Before gunicorn's hook, which waits for the requests that still run."""
    scheduler.start(container)
    (made,) = Loop.made
    assert made.alive()
    container.alive = False
    assert not made.alive()


def test_the_end_of_the_worker_waits_for_it(container):
    """Also one that gunicorn didn't ask for, when the worker counts as alive."""
    scheduler.start(container)
    (made,) = Loop.made
    gunicorn_conf.worker_exit(None, container)
    assert container.alive and not made.alive()
    assert made.calls == ["start", "wake", scheduler.STOP_WAIT]


@pytest.mark.parametrize(
    ("how", "crashed"),
    [
        (SystemExit(0), False),  # As gunicorn ends a worker that was stopped,
        (SystemExit(1), True),  # one that hung,
        (SystemExit(-1), True),  # and one that failed.
        (None, True),  # Killed, without any hook.
    ],
)
def test_a_start_after_a_crash_says_so(container, caplog, how, crashed):
    """In the log and to the loop, and only then. The first start ever is none."""
    said = "did not end in the normal way"
    scheduler.start(container)
    assert said not in caplog.text
    if how is not None:
        try:
            raise how
        except SystemExit:
            gunicorn_conf.worker_exit(None, container)
    os.close(scheduler._lock)
    scheduler._lock = None
    scheduler.start(container)
    assert (said in caplog.text) is crashed
    assert [made.after_a_crash for made in Loop.made] == [False, crashed]


def test_a_crash_that_is_not_counted_yet_is_kept_for_the_next_start(
    container, monkeypatch, tmp_path
):
    """A normal stop forgets one only once what it left is settled. That a
    scheduler runs is on the disk before it starts anything."""
    synced = []

    def fsync(number):
        """Note what the file holds by then, and whether a loop was made."""
        synced.append((os.fstat(number).st_size, len(Loop.made)))

    monkeypatch.setattr(os, "fsync", fsync)
    scheduler.start(container)
    assert synced == [(len(ONE), 0)]
    path = tmp_path / scheduler.LOCK_FILE
    # The server restarts. Sync is killed, and then stopped, before it has settled
    # that: the next start still knows of the restart.
    monkeypatch.setattr(Loop, "owes", True)
    for end in (None, scheduler.stop, None):
        restart(tmp_path, ANOTHER)
        scheduler.start(container)
        assert Loop.made[-1].after_a_crash and Loop.made[-1].rebooted is True
        if end is not None:
            end(normal=True)
        assert path.read_text() == ONE
    Loop.made[-1].settled()
    assert path.read_text() == ANOTHER
    assert synced[1:] == [(len(ANOTHER), 4)]
    # From then on a crash is one of Sync's own.
    restart(tmp_path, ANOTHER)
    scheduler.start(container)
    assert Loop.made[-1].after_a_crash and Loop.made[-1].rebooted is False
    monkeypatch.setattr(Loop, "owes", False)
    scheduler.stop(normal=True)
    assert path.stat().st_size == 0


def restart(tmp_path, boot=None, *, first=False):
    """The container starts again, on a server whose kernel has this boot ID;
    None: it shows none. ``first``: nothing ran before."""
    if not first:
        os.close(scheduler._lock)
        scheduler._lock = None
    file = tmp_path / "boot_id"
    file.unlink(missing_ok=True)
    if boot is not None:
        file.write_text(f"{boot}\n")


@pytest.mark.parametrize(
    ("before", "after", "rebooted"),
    [
        (ONE, ONE, False),
        (ONE, ANOTHER, True),
        (ONE, None, None),
        (None, ONE, None),  # also the byte that an older version wrote
        (None, None, None),
        (ONE, "", None),
        # Half an ID, more than one, or something else says nothing.
        (ONE, ANOTHER[:20], None),
        (ONE[:20], ONE, None),
        (ONE, f"{ANOTHER}0", None),
        (ONE, ANOTHER.upper(), None),
    ],
)
def test_it_tells_a_restart_of_the_server_from_a_crash(
    container, tmp_path, before, after, rebooted
):
    """By the kernel's boot ID, or not at all where there is none to read."""
    restart(tmp_path, before, first=True)
    scheduler.start(container)
    restart(tmp_path, after)
    scheduler.start(container)
    first, second = Loop.made
    assert not first.after_a_crash and first.rebooted is None
    assert second.after_a_crash and second.rebooted is rebooted
    second.settled()
    told = (tmp_path / scheduler.LOCK_FILE).read_text()
    assert told == (after if after in (ONE, ANOTHER) else scheduler.NO_BOOT.decode())


def test_a_lock_file_with_half_an_id_says_nothing(container, tmp_path):
    """As a disk may leave it, or something else wrote it."""
    for held in (ONE[:20], f"{ANOTHER}x", "x" * 90):
        (tmp_path / scheduler.LOCK_FILE).write_text(held)
        scheduler.start(container)
        assert Loop.made[-1].after_a_crash and Loop.made[-1].rebooted is None
        restart(tmp_path, ONE)


def test_where_the_kernel_shows_its_boot_id():
    """Linux's own place, which a container doesn't get one of its own for."""
    assert str(scheduler.BOOT_ID) == "/proc/sys/kernel/random/boot_id"


def test_gunicorn_waits_longer_than_the_scheduler_needs():
    """The scheduler's own limit counts from when it sees the stop."""
    needs = loop.STOP_LIMIT + loop.LOCK_WAIT + loop.POLL
    assert needs < scheduler.STOP_WAIT < gunicorn_conf.graceful_timeout


# ---- One worker --------------------------------------------------------------


def test_gunicorn_forks_one_worker_ever():
    """Any other fork ends it, before there is a second scheduler."""
    gunicorn_conf.pre_fork(None, SimpleNamespace(age=1))
    with pytest.raises(HaltServer) as halted:
        gunicorn_conf.pre_fork(None, SimpleNamespace(age=2))
    assert halted.value.exit_status != 0


def test_a_second_gunicorn_ends_before_it_begins(monkeypatch):
    """The copy that USR2 makes."""
    ended = []
    monkeypatch.setattr(os, "_exit", ended.append)
    gunicorn_conf.pre_exec(None)
    assert ended == [0]


def test_gunicorn_has_the_hooks(monkeypatch, tmp_path):
    """Under the names it knows."""
    from parishkit.sync import server

    boot = runtime.load(overrides={"data_dir": tmp_path}, environ={})
    monkeypatch.setattr(runtime, "_current", boot)
    cfg = server.SyncApplication().cfg
    for name in ("pre_fork", "pre_exec", "worker_exit", "post_worker_init"):
        assert getattr(cfg, name) is getattr(gunicorn_conf, name)


# ---- What runs in production -------------------------------------------------


@pytest.mark.usefixtures("planned")
def test_without_a_module_no_job_can_start(settings):
    """Whatever the database holds: jobs that are on and due, a run that waits
    and one that was under way."""
    turn_on(*EVERY)
    for key in EVERY:
        setting(key, schedule="every 30m")
    queue.tick(NOW)
    queue.run_now(CALENDARS, PAT, NOW)
    planted(CALENDARS, State.RUNNING)
    before = Run.objects.count()
    settings.SYNC_MODULES = []
    play = Stage(limit=5)
    play.look()
    play.start = NOW + timedelta(hours=1)
    play.look_for(3600)
    assert play.threads == [] and play.given_up == []
    assert play.loop.steps() == (0, 0)
    assert Run.objects.count() == before
    assert not Step.objects.filter(state__in=["queued", "running"]).exists()


@pytest.mark.usefixtures("planned")
def test_health_counts_the_real_schedulers_steps(client, monkeypatch):
    """While a step runs, once it has ended, and while it is stuck."""
    turn_on(CALENDARS)
    play = Stage()
    monkeypatch.setattr(scheduler, "_loop", play.loop)

    def counts():
        """What the updater is told."""
        found = client.get("/health").json()
        return found["steps_running"], found["steps_stuck"]

    play.look()
    assert counts() == (0, 0)
    for stuck in (False, True):
        queue.run_now(CALENDARS, PAT, NOW)
        play.look(loop.EVERY)
        assert counts() == (1, 0)
        play.threads[-1].end(State.FAILED, reason="Why.", stuck=stuck)
        assert counts() == (1, 0)
        play.look(loop.POLL)
        assert counts() == (0, int(stuck))


@pytest.mark.usefixtures("planned")
def test_health_has_the_real_schedulers_drain(client, monkeypatch):
    """The limit that holds, not a setting changed since; and for how long the
    scheduler hasn't been able to say what runs."""
    play = Stage()
    monkeypatch.setattr(scheduler, "_loop", play.loop)

    def told():
        """What the updater is told."""
        found = client.get("/health").json()
        return found["steps_unsure"], found["drain_limit"]

    play.look()
    assert told() == (0, 3600)
    monkeypatch.setattr(maintenance, "active", lambda: True)
    play.look(loop.EVERY)
    CoreSettings.objects.update(drain_limit_minutes=20)
    assert told() == (0, 3600)
    failing(monkeypatch, queue, "start_next")
    play.look(loop.EVERY)
    play.seconds += 42
    assert told() == (42, 3600)
