"""No job outlives Sync, in the built image as the unit runs it (jobs spec, How
a step dies with its supervisor, What happens when; #2214 task 6.6).

The container has the unit's hardening and stop timeout, and gunicorn is its
first process. A made-up module is mounted into it, with the production
settings and one line more that installs it. Every signal is sent inside the
container, by a program of the test's own there, or by the runtime to the
container. Each container and volume has a name of this run's alone, and goes
at the end.
"""

import contextlib
import json
import os
import subprocess
import time
from pathlib import Path

import pytest

from .test_built_image import ROOT, image, run, runtime  # noqa: F401

SITE = "/usr/local/lib/python3.12/site-packages"
SETTINGS = "parishkit/sync/settings/production.py"
HARDENED = (
    *("--network", "none", "--cap-drop", "ALL", "--read-only", "--tmpfs", "/tmp"),
    *("--security-opt", "no-new-privileges", "--stop-timeout=30"),
)
# Seconds for what takes a moment, such as a start; generous, as it only fails.
LIMIT = 90
# gunicorn's ``graceful_timeout`` and Podman's ``--stop-timeout``.
GUNICORN, PODMAN = 20, 30

MODULE = '''
"""Jobs that are hard to stop."""
import os, signal, subprocess, sys, time
from pathlib import Path

from parishkit.sync.modules.manifest import Job, Manifest
from parishkit.sync.modules.schema import ConfigModel

PLACE = Path("/parishkit/sync/lifetime")
TICKS = """
import signal, sys, time
signal.signal(signal.SIGTERM, signal.SIG_IGN)
while True:
    with open(sys.argv[1], "a") as file:
        file.write(".")
    time.sleep(0.1)
"""


class Config(ConfigModel):
    """Nothing to set."""


def deaf(ctx):
    """Ignore TERM, with a grandchild in a session of its own that does too."""
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    PLACE.mkdir(exist_ok=True)
    subprocess.Popen(
        [sys.executable, "-c", TICKS, str(PLACE / "ticks")], start_new_session=True
    )
    while True:
        ctx.heartbeat()
        time.sleep(1)


def killed(ctx):
    """End as if the kernel had taken it for its memory."""
    PLACE.mkdir(exist_ok=True)
    score = Path("/proc/self/oom_score_adj").read_text().strip()
    (PLACE / "score").write_text(score)
    os.kill(os.getpid(), signal.SIGKILL)


LIFETIME = Manifest(
    name="lifetime",
    title="Lifetime",
    version="0.1.0",
    description="Jobs that are hard to stop (made up).",
    config_model=Config,
    jobs=tuple(
        Job(name, name.title(), "weekly sun 03:00", 600, 120, f"sync_lifetime.{name}")
        for name in ("deaf", "killed")
    ),
)
'''

# What a test asks of Sync's database, with Django as the portal has it.
ASK = """
import json, os, sys
os.environ["DJANGO_SETTINGS_MODULE"] = "parishkit.sync.settings.production"
from parishkit.sync import runtime
runtime.install(runtime.load())
import django
django.setup()
from django.utils import timezone
from parishkit.sync.jobs import queue
from parishkit.sync.jobs.graph import JobKey
from parishkit.sync.jobs.models import Run
from parishkit.sync.modules.models import ModuleState
if sys.argv[1] == "run":
    ModuleState.objects.update_or_create(
        module="lifetime", defaults={"enabled": True}
    )
    run = queue.run_now(JobKey("lifetime", sys.argv[2]), "pat@example.org",
                        timezone.now())
    print(json.dumps(run.pk))
else:
    step = Run.objects.get(pk=sys.argv[2]).steps.get()
    print(json.dumps([step.state, step.reason, step.ended_at is not None]))
"""
# Every process of the container: its number, its parent's and its arguments.
PROCESSES = """
import json, os
from pathlib import Path
found = []
for each in Path("/proc").iterdir():
    try:
        if each.name.isdigit() and int(each.name) != os.getpid():
            stat = (each / "stat").read_text()
            parent = int(stat[stat.rindex(")") + 2:].split()[1])
            words = (each / "cmdline").read_text().split(chr(0))[:-1]
            found.append([int(each.name), parent, words])
    except OSError:
        pass
print(json.dumps(found))
"""
SIGNAL = "import os, sys; os.kill(int(sys.argv[1]), int(sys.argv[2]))"
# Holds the database's lock until the container ends.
HOLD = """
import sqlite3, time
held = sqlite3.connect("/parishkit/sync/sync.sqlite3", isolation_level=None)
held.execute("PRAGMA busy_timeout = 20000")
held.execute("BEGIN IMMEDIATE")
open("/tmp/held", "w").close()
time.sleep(600)
"""
# A request that never comes to its end.
HANG = """
import socket, time
asked = socket.create_connection(("127.0.0.1", 8000))
asked.sendall(b"GET /health HTTP/1.1\\r\\nHost: sync.lifetime.test")
open("/tmp/hanging", "w").close()
time.sleep(600)
"""
KILL, USR2 = 9, 12


def until(check, what, seconds=LIMIT):
    """Wait for something in a container; return it."""
    end = time.monotonic() + seconds
    while not (found := check()):
        assert time.monotonic() < end, f"{what}: not within {seconds} s"
        time.sleep(0.5)
    return found


class Sync:
    """One installation in volumes of its own, and its containers."""

    def __init__(self, image, work):  # noqa: F811 (the image's name)
        self.image = image
        self.name = f"pk-sync-lifetime-{os.getpid()}-{time.time_ns()}"
        self.made = []
        (work / "module.py").write_text(MODULE)
        (work / "settings.py").write_text(
            (ROOT / "src" / SETTINGS).read_text()
            + 'SYNC_MODULES = ["sync_lifetime.LIFETIME"]\n'
        )
        (work / "sync.yaml").write_text("allowed_hosts: [sync.lifetime.test]\n")
        for path in work.iterdir():
            path.chmod(0o644)
        self.mounts = [
            *("-v", f"{self.name}-data:/parishkit/sync"),
            *("-v", f"{self.name}-keys:/parishkit/credentials/sync-keys"),
            *("-v", f"{work}/module.py:{SITE}/sync_lifetime.py:ro"),
            *("-v", f"{work}/settings.py:{SITE}/{SETTINGS}:ro"),
            *("-v", f"{work}/sync.yaml:/parishkit/config/sync.yaml:ro"),
        ]

    def one_off(self, *words, options=()):
        """Run a command of the image's in a container that goes at its end."""
        return run(
            *("run", "--rm", *HARDENED, *self.mounts, *options, self.image, *words)
        )

    def begin(self, number=1):
        """Start a container that serves; return its name."""
        name = f"{self.name}-{number}"
        self.made.append(name)
        run("run", "--detach", "--name", name, *HARDENED, *self.mounts, self.image)
        return name

    def python(self, name, code, *words, detach=False):
        """Run some code in a container."""
        options = ["--detach"] if detach else []
        return run("exec", *options, name, "python", "-c", code, *map(str, words))

    def health(self, name):
        """What /health answers, or None while it doesn't."""
        with contextlib.suppress(AssertionError):
            check = ("python", "-m", "parishkit.sync.healthcheck", "--json")
            return json.loads(run("exec", name, *check))
        return None

    def ready(self, name):
        """Wait until the portal answers."""
        until(lambda: self.health(name), "the portal")

    def counts(self, name):
        """How many steps run and how many are stuck."""
        found = self.health(name)
        return found["steps_running"], found["steps_stuck"]

    def idle(self, name):
        """Wait until no step counts. Each pass counts one for a moment."""
        until(lambda: self.counts(name) == (0, 0), "no step", seconds=15)

    def says(self, name, words):
        """Wait for some words in a container's log, which may come late."""

        def log():
            """Both of its streams."""
            asked = [runtime(), "logs", name]
            ran = subprocess.run(asked, capture_output=True, text=True, timeout=60)
            return ran.stdout + ran.stderr

        until(lambda: words in log(), words, seconds=15)

    def run_deaf(self, name):
        """Run the job ``deaf`` now, and wait until it and its grandchild
        ignore TERM; return the run."""
        number = json.loads(self.python(name, ASK, "run", "deaf"))
        self.appears(name, "/parishkit/sync/lifetime/ticks")
        return number

    def appears(self, name, path):
        """Wait for a file in a container."""
        look = "import os, sys; print(os.path.exists(sys.argv[1]))"
        until(lambda: "True" in self.python(name, look, path), path)

    def step(self, name, number):
        """The step of a run: its state, its reason and whether it ended."""
        return json.loads(self.python(name, ASK, "step", number))

    def left(self, number):
        """The same, while no container serves."""
        entry = ("--entrypoint", "python")
        return json.loads(self.one_off("-c", ASK, "step", str(number), options=entry))

    def processes(self, name):
        """What runs in a container, without the program that looks."""
        return {
            number: (parent, words)
            for number, parent, words in json.loads(self.python(name, PROCESSES))
        }

    def worker(self, name):
        """The number of gunicorn's one worker."""
        found = self.processes(name)
        # A fork of the first process, so it has the same arguments.
        (worker,) = [
            number
            for number, (parent, words) in found.items()
            if parent == 1 and words == found[1][1]
        ]
        return worker

    def ticks(self):
        """How much the grandchild has written."""
        look = "import os; print(os.stat('/parishkit/sync/lifetime/ticks').st_size)"
        return int(self.one_off("-c", look, options=("--entrypoint", "python")))

    def exit(self, name, seconds):
        """Wait for a container to end by itself; return its status."""
        return int(run("wait", name, timeout=seconds))

    def stop(self, name, *how):
        """Stop a container; return how long that took."""
        began = time.monotonic()
        run(*(how or ("stop",)), name)
        return time.monotonic() - began

    def status(self, name):
        """The exit status of a container that has ended."""
        return int(run("inspect", "--format", "{{.State.ExitCode}}", name))

    def remove(self):
        """Remove every container and volume that this made, by name."""
        names = [("rm", "--force", name) for name in self.made]
        names += [("volume", "rm", f"{self.name}-{each}") for each in ("data", "keys")]
        for words in names:
            subprocess.run([runtime(), *words], capture_output=True, timeout=60)


@pytest.fixture
def sync(image, tmp_path):  # noqa: F811 (the fixture)
    """An installation that is ready to serve."""
    made = Sync(image, tmp_path)
    try:
        made.one_off("create-key")
        made.one_off("migrate")
        made.one_off("collectstatic", "--noinput")
        yield made
    finally:
        made.remove()


def test_a_second_container_on_the_volume_does_not_start(sync):
    """It says so and ends, and the first goes on. Once that is killed, the
    lock is free (V5)."""
    first = sync.begin(1)
    sync.ready(first)
    second = sync.begin(2)
    assert sync.exit(second, LIMIT) != 0
    sync.says(second, "another Sync runs on this data volume")
    assert sync.health(first)["status"] == "ok"
    run("kill", first)
    third = sync.begin(3)
    sync.ready(third)


def test_every_process_ends_with_the_worker(sync):
    """USR2 changes nothing (V8). Killing the worker ends the container, with a
    grandchild in a session of its own, and the next start settles (V1)."""
    name = sync.begin()
    sync.ready(name)
    number = sync.run_deaf(name)
    assert sync.counts(name) == (1, 0)
    worker, before = sync.worker(name), set(sync.processes(name))
    sync.python(name, SIGNAL, 1, USR2)
    time.sleep(3)
    assert set(sync.processes(name)) == before and len(before) >= 4
    assert sync.worker(name) == worker and sync.counts(name) == (1, 0)
    sync.python(name, SIGNAL, worker, KILL)
    assert sync.exit(name, 15) != 0
    assert sync.left(number)[0] == "running"
    ticks = sync.ticks()
    assert ticks > 0 and sync.ticks() == ticks
    run("start", name)
    sync.ready(name)
    until(lambda: sync.step(name, number)[0] == "interrupted", "the settling")
    sync.says(name, "did not end in the normal way")
    sync.idle(name)


def test_a_stop_records_the_end_while_a_request_hangs(sync):
    """It ends within gunicorn's limit, and the step's end is stored before
    that, though gunicorn waits for the request all the time (V3)."""
    name = sync.begin()
    sync.ready(name)
    number = sync.run_deaf(name)
    sync.python(name, HANG, detach=True)
    sync.appears(name, "/tmp/hanging")
    # As the unit's own stop does it. Docker's would kill at once.
    podman = Path(runtime()).name == "podman"
    took = sync.stop(name, *(("rm", "--force") if podman else ()))
    assert 10 <= took <= GUNICORN + 5 < PODMAN
    assert sync.left(number) == ["interrupted", "Sync was stopped.", True]


def test_a_stop_with_the_database_locked_ends_in_time(sync):
    """The step's end can't be stored. The next start settles it (V9)."""
    name = sync.begin()
    sync.ready(name)
    number = sync.run_deaf(name)
    sync.python(name, HOLD, detach=True)
    sync.appears(name, "/tmp/held")
    assert 14 <= sync.stop(name) <= GUNICORN + 5
    assert sync.status(name) != 128 + KILL
    assert sync.left(number)[0] == "running"
    run("start", name)
    sync.ready(name)
    until(lambda: sync.step(name, number)[0] == "interrupted", "the settling")


def test_a_step_killed_for_memory_leaves_the_portal(sync):
    """It may make itself the kernel's first choice, and only it ends (V4)."""
    name = sync.begin()
    sync.ready(name)
    worker = sync.worker(name)
    number = json.loads(sync.python(name, ASK, "run", "killed"))
    until(lambda: sync.step(name, number)[2], "the step's end")
    state, reason, _ = sync.step(name, number)
    assert state == "failed" and "was stopped by the server" in reason
    score = Path("/parishkit/sync/lifetime/score")
    look = f"print(open('{score}').read(), open('/proc/1/oom_score_adj').read())"
    its, portals = map(int, sync.python(name, look).split())
    assert its == min(portals + 500, 1000)
    assert sync.worker(name) == worker
    sync.idle(name)
