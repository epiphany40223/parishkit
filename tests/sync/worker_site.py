"""An installation of Sync for tests that run real steps in processes of their
own: a database file with a running step of each of the made-up ``PROBE``
module's jobs, and a directory where they leave files for the test to read.

Nothing here signals anything.
"""

import dataclasses
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from parishkit.sync import runtime, worker
from parishkit.sync.secrets import keyring

TESTS = Path(__file__).resolve().parents[1]
API_KEY = "ps-api-key-0123456789abcdef"
# Longer than any step here takes, shorter than ``working.wait`` waits.
LIMIT = 45
# Kept, as a test may put ``environment`` in its place.
WORKERS_OWN = worker.environment
# Fills a new database with a running step of each of PROBE's jobs.
PREPARE = f"""
import json, sys
from parishkit.sync import runtime, worker
paths = worker.bootstrap(worker.parse(sys.argv[2:]))
runtime.initialize_database(paths.database)
worker.start_django(paths)
from django.core.management import call_command
call_command("migrate", verbosity=0)
from django.utils import timezone
from parishkit.sync.jobs.models import Run, Step
from parishkit.sync.modules import storage
from parishkit.sync.modules.models import ModuleState
from parishkit.sync.secrets import credentials, slots
ModuleState.objects.create(module="probe", enabled=True)
name, _ = credentials.save("api_key", {{"key": "{API_KEY}"}}, label="k", actor="a")
slots.bind("probe", "lists", name, actor="a")
storage.save("probe", {{"place": sys.argv[1]}}, actor="a", base=1)
number = storage.newest("probe").number
steps = {{}}
for job in ("surroundings", "wait", "store", "crash", "chatty", "flood"):
    run = Run.objects.create(kind="manual", queued_at=timezone.now())
    steps[job] = Step.objects.create(
        run=run, position=1, module="probe", job=job, asked=True, preview=False,
        state="running", config_revision=number,
    ).pk
print(json.dumps(steps))
"""


def environment():
    """The worker's own, and where this checkout and the made-up module are."""
    source = Path(worker.__file__).parents[2]
    return {
        **WORKERS_OWN(),
        "DJANGO_SETTINGS_MODULE": "sync.worker_settings",
        "PYTHONPATH": f"{source}:{TESTS}",
    }


@dataclasses.dataclass
class Site:
    """An installation: its files, its steps and where the jobs write."""

    paths: runtime.Bootstrap
    steps: dict[str, int]
    place: Path

    def command(self, job, pipe, parent=None):
        """What starts a job's step."""
        parent = os.getpid() if parent is None else parent
        return worker.command(self.steps[job], self.paths, parent=parent, pipe=pipe)


@pytest.fixture(scope="module")
def installed(tmp_path_factory):
    """One database for the module's tests: no step changes its own row."""
    root = tmp_path_factory.mktemp("site")
    place = root / "place"
    place.mkdir()
    data = root / "data"
    paths = runtime.load(
        overrides={"data_dir": data, "keyring_dir": root / "keys"},
        environ={"PARISHKIT_ROOT": str(root)},
    )
    keyring.create(paths.keyring_dir)
    command = worker.command(0, paths, parent=0, pipe=0)
    made = subprocess.run(
        [sys.executable, "-c", PREPARE, str(place), *command[4:]],
        env=environment(),
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert made.returncode == 0, made.stderr
    return Site(paths, json.loads(made.stdout), place)


@pytest.fixture
def site(installed):
    """The installation, with nothing left of an earlier test's job."""
    for path in installed.place.iterdir():
        path.unlink()
    return installed


def until_it_waits(site):
    """Wait for the job to say that it has come that far."""
    end = time.monotonic() + LIMIT
    while not (site.place / "waiting").exists():
        assert time.monotonic() < end, "the job never waited"
        time.sleep(0.05)
