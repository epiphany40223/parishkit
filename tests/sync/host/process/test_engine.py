"""The shared updater's engine as a process, against real locks (tier P).

Each test starts the updater's entry point (``updater.main``) as a real
process, over a fake product (``ENGINE``, below: not Sync or
Stewardship) whose state directory, locks and update log are in a
scratch directory in ``/``, and which takes the real server-wide lock
in ``/run``. Its hooks change nothing on the host but a file of the
scratch directory that stands for the running release, and the one
the test names stops there, sleeping, or runs a held call that waits
for the test, so the test can act while the engine is in that step:

- two engines at once, of the same product or of two: the second, a
  timer run (``--timer``), defers at once at the server-wide lock
  (HT-R-018, P-14), well inside the hand-run's wait, and that lock's
  file is root's 0600;
- an engine killed outright (SIGKILL) at each stage: its log names the
  step it was in (HT-R-030), and the next run goes on when it was
  killed before the ``changing`` record was written, or before the
  change began (the record undone first, #3577), and refuses, holding
  the site, once it began (HT-R-046); then ``--resume`` goes on with it
  and ``--record-running`` records the release that runs; a timer run
  does the same with checking for releases off, and then installs
  nothing (#3574);
- an engine killed during a held call: the held program has neither
  lock's descriptor, its lock holder keeps the deployment and
  server-wide locks until the call ends, so a hand-run of the same
  product waits briefly and refuses, and the next run finds the record,
  undoes it and goes on (HT-R-018, Proposed; R-LCK-8).

Contention with a Sync host command or installer on the same
deployment lock is left for the slice in which a product's tools share
the server-wide lock: Sync's do not take it yet, and Sync is paused.

The tool and its holders run the harness first, so their own signals
are held to it; the test signals only the engine it started.
"""

from ..tiers import require

require("PARISHKIT_RUN_SYNC_PROCESS_TESTS")

import json  # noqa: E402
import os  # noqa: E402
import signal  # noqa: E402
import stat  # noqa: E402
import tempfile  # noqa: E402
import time  # noqa: E402
from dataclasses import dataclass  # noqa: E402
from pathlib import Path, PurePosixPath  # noqa: E402

import pytest  # noqa: E402

from parishkit.hosttools import durable, engine, policy, statefiles  # noqa: E402
from parishkit.hosttools.host import Disk  # noqa: E402
from parishkit.hosttools.layout import SERVER_LOCK, StateFiles  # noqa: E402
from parishkit.hosttools.supervise import Child  # noqa: E402

from .test_locks import conflicts, eventually  # noqa: E402
from .test_syscalls import SOURCE, tool, wait_for_end  # noqa: E402

# The fake product's update tool, run after the harness with its spec's
# file (a JSON object) as its first argument and its own arguments after
# it. The file stands for the zipapp too: a launcher's last argument is the
# file the run was started from, which must stay there (#3636).
# Started again as its lock holder, it gets the holder's arguments there
# instead, as Locks.held writes them after its launcher.
ENGINE = """
import json, os, re, sys, time
from pathlib import PurePosixPath
from parishkit.hosttools import hooks, https, layout, policy, updater
from parishkit.hosttools.supervise import Call

# The product has no site for HT-R-027's check to ask (#3661).
https.check = lambda *arguments: None
with open(sys.argv[1]) as given:
    spec = json.load(given)
root = PurePosixPath(spec["root"])
LAYOUT = layout.Layout(
    spec["name"],
    PurePosixPath(spec["log"]),
    "update log",
    layout.LockFiles(
        root / "deployment.lock", root / "intent.lock", root / "command.lock"
    ),
    root / "work",
    root / "lib",
    root / "lib" / "cosign",
    layout.Secrets(re.compile("example-[0-9a-f]{20}"), "[secret removed]"),
)
IMAGE = "ghcr.io/example/example@sha256:"
RUNNING = hooks.Release("example-v1.0.0", "1.0.0", IMAGE + "a" * 64)
TARGET = hooks.Release("example-v1.1.0", "1.1.0", IMAGE + "b" * 64)
RUNS = root / "runs"
# The held call a stopped step runs: it says it started, then waits for
# the test's release.
HELD = ("/bin/sh", "-c", spec["held"])
ANSWERS = {
    "images": [TARGET.image], "preflight": [], "disk_needs": {}, "busy": [],
    "health": [], "schema_read": "fingerprint", "backup": "the copy",
    "change": "the report", "serving": [],
}
seen = set()


def hook(name):
    def run(context, *inputs):
        first = name not in seen
        seen.add(name)
        if name == spec["stop"] and first:
            if spec["hold"]:
                env = (("PYTHONPATH", spec["path"]),)
                context.run(Call(name, HELD, 60.0, 1.0, env))
            else:
                with open(root / ("at-" + name), "w"):
                    pass
                time.sleep(120)
        # The next run's (#3577): the change began once it wrote RUNS.
        if name == "undo" and os.path.exists(RUNS):
            raise hooks.HookFailed("the change began", hooks.FAILED)
        if name == "running_release":
            try:
                with open(RUNS) as runs:
                    return runs.read()
            except FileNotFoundError:
                return RUNNING.image
        if name in ("change", "rollback"):
            with open(RUNS, "w") as runs:
                runs.write(TARGET.image if name == "change" else RUNNING.image)
        return ANSWERS.get(name)
    return run


class Releases:
    def begin(self, run):
        pass

    def end(self):
        pass

    def identify(self, digest):
        return {RUNNING.image: RUNNING, TARGET.image: TARGET}[digest]

    def named(self, digest):
        return self.identify(digest)

    def fetch(self, target, digests):
        pass

    def check_schema(self, release, fingerprint):
        pass

    def resolve(self, tag, running):
        return TARGET


limits = {name: 600.0 for name, row in hooks.HOOKS.items() if row.changes}
module = hooks.Module(
    spec["name"],
    LAYOUT,
    layout.StateFiles(root / "state"),
    {name: hook(name) for name in hooks.HOOKS},
    "example_image",
    limits,
    programs=("/bin/sh",),
    holds=lambda argv, store: tuple(argv) == HELD,
)
parts = updater.Parts(
    module,
    Releases(),
    {"release": TARGET.tag, "sha256": "c" * 64},
    lambda call: None,
    policy=policy.Place(root / "policy" / policy.NAME, (0,), False),
)
launcher = (sys.executable, "-c", sys.orig_argv[2], sys.argv[1])
sys.exit(updater.main(parts, sys.argv[2:], launcher))
"""

RUNNING_TAG, TARGET_TAG = "example-v1.0.0", "example-v1.1.0"
# Every hook a whole run calls before the record is written, then from
# barrier_on on; a kill in the first list leaves nothing for the next run.
# The kill stops at a hook's first call, so the one at ``busy`` now lands
# on stage 2's cheap check (#3616); stage 4's first ``busy`` would leave
# what a kill at ``link_needs`` does.
BEFORE_RECORD = (
    *("running_release", "busy", "preflight", "prune", "disk_needs"),
    *("images", "schema_read", "link_needs"),
)
AFTER_RECORD = (
    *("barrier_on", "quiesce", "backup", "change", "start", "health"),
    "resume",
)
# Of those, the ones a kill in leaves the change begun: ``change`` stops
# before it writes the running release, so the next run undoes it too.
BEGUN = ("start", "health", "resume")
# The products' update policy: checking off, so a timer run settles what
# an earlier run left and then, at any time of day, has nothing to do.
POLICY = {
    "format": 1,
    "check": False,
    "install": True,
    "cadence": "daily",
    "window": {"start": "02:00", "end": "05:00", "time_zone": "UTC"},
    "deferral_days": 2,
}
# How long a whole run may take: a few seconds when it works.
RUN_LIMIT = 60


@dataclass
class Product:
    """One fake product's directories: its root (state directory and
    locks), its update log, and its name."""

    name: str
    root: PurePosixPath
    log: PurePosixPath

    @property
    def files(self):
        """Its state files."""
        return StateFiles(self.root / "state")

    @property
    def deployment(self):
        """Its deployment lock's file."""
        return self.root / "deployment.lock"

    def spec(self, stop=None, hold=False):
        """The file of the tool's spec, one for each choice: stop at
        ``stop`` (sleeping, or with ``hold`` running a held call that waits
        for ``release``). Written again it stays the same file. The held call
        first writes which of descriptors 3 and 4 (the holder's locks)
        it has to ``fds``, checking its own (``$$``) links in ``/proc``
        before any redirection could open one, then says it started."""
        held = (
            'fds=""; for n in 3 4; do '
            '[ -L /proc/$$/fd/$n ] && fds="$fds $n"; done; '
            f'echo "[$fds]" > {self.root}/fds; '
            f"echo started > {self.root}/at-held; "
            f"while [ ! -e {self.root}/release ]; do /bin/sleep 0.05; done"
        )
        fields = {
            "name": self.name,
            "root": str(self.root),
            "log": str(self.log),
            "stop": stop,
            "hold": hold,
            "held": held,
            "path": SOURCE,
        }
        file = Path(self.root / f"spec-{stop}-{hold}.json")
        file.write_text(json.dumps(fields))
        return str(file)

    def events(self):
        """The update log's events, in order."""
        text = Path(self.log).read_text()
        return [json.loads(line) for line in text.splitlines()]

    def state(self):
        """``state.json``."""
        return json.loads(Path(self.files.state).read_text())

    def status(self):
        """The status file."""
        return json.loads(Path(self.files.status).read_text())

    def record(self):
        """Whether a ``changing`` record is there."""
        return os.path.lexists(self.files.changing)


@pytest.fixture
def products(trusted):
    """A maker of fake products, each installed running RUNNING_TAG: its
    state directory root's 0700 with its state.json, and its update
    policy (``POLICY``), which a hand-run skips, under the trusted
    scratch directory (conftest's ``trusted``, which removes it all), and
    its log in ``var/log`` there, in a directory the engine makes."""
    os.makedirs(trusted / "var" / "log", 0o755)
    store = durable.Durable(Disk(), lambda: "0" * 16, time.monotonic)

    def make(name):
        root = trusted / name
        os.mkdir(root, 0o755)
        os.mkdir(root / "state", 0o700)
        os.mkdir(root / "policy", 0o755)
        chosen = Path(root / "policy" / policy.NAME)
        chosen.write_text(json.dumps(POLICY))
        chosen.chmod(0o644)
        log = trusted / "var" / "log" / f"parishkit-{name}" / "update.log"
        found = Product(name, root, log)
        statefiles.write_state(store, found.files, {"release": RUNNING_TAG})
        return found

    return make


def run(machine, product, *arguments, stop=None):
    """Run the product's update tool to its end, with ``--now`` or the
    ``arguments`` given; return its exit status and what it said."""
    supervisor, _ = machine
    with tempfile.TemporaryFile() as output:
        call = tool(
            ENGINE,
            product.spec(stop),
            *(arguments or ("--now",)),
            limit=RUN_LIMIT,
            output=output.fileno(),
        )
        ended = supervisor.run(call)
        output.seek(0)
        return ended.status, output.read().decode()


class Started:
    """An engine started in the background, its output in a file, for a
    test to kill outright (``kill``) once it is in a step."""

    def __init__(self, machine, product, stop, hold=False):
        self.real = machine[0].syscalls
        self.output = tempfile.TemporaryFile()  # noqa: SIM115 -- closed in kill
        call = tool(
            ENGINE,
            product.spec(stop, hold),
            "--now",
            limit=RUN_LIMIT,
            output=self.output.fileno(),
        )
        pid, handle = self.real.spawn(call)
        self.child = Child(pid, handle, call, self.real.now())
        self.reaped = None

    def said(self):
        """What the engine has said so far."""
        self.output.seek(0)
        return self.output.read().decode()

    def at(self, marker):
        """Wait, bounded, for the file ``marker``; fail at once, saying
        what the engine said, if it ends first."""

        def there():
            if self.real.ended(self.child) is not None:
                raise AssertionError(f"the engine ended early:\n{self.said()}")
            return os.path.exists(marker)

        eventually(there, what=f"{marker}")

    def kill(self):
        """Kill the engine's group outright (it was started here, and is
        unreaped) and reap it; its status."""
        if self.reaped is None:
            self.real.killpg(self.child.pid, signal.SIGKILL)
            wait_for_end(self.real, self.child)
            self.reaped = self.real.reap(self.child)
            self.output.close()
        return self.reaped


@pytest.mark.parametrize("other", [False, True], ids=["same", "another"])
def test_a_second_engine_defers_while_one_changes_the_server(machine, products, other):
    first = products("example")
    second = products("other") if other else first
    started = Started(machine, first, "backup")
    try:
        started.at(first.root / "at-backup")
        assert conflicts(SERVER_LOCK) and conflicts(first.deployment)
        # The server-wide lock's file is root's alone, a regular file
        # (review A4 b).
        found = os.lstat(SERVER_LOCK)
        assert stat.S_ISREG(found.st_mode)
        assert (found.st_uid, stat.S_IMODE(found.st_mode)) == (0, 0o600)
        # A timer run defers at once, never waiting the hand-run's
        # SERVER_WAIT (review A4 c): a whole tool's run, its start
        # included, well inside it.
        before = time.monotonic()
        status, said = run(machine, second, "--timer")
        assert time.monotonic() - before < engine.SERVER_WAIT
        assert status == 75, said
        assert "one runs at a time" in said and str(SERVER_LOCK) in said
        end = [event for event in second.events() if event["event"] == "end"][-1]
        assert end["outcome"] == "deferred"
        # The second changed nothing of its own.
        assert second.state()["release"] == RUNNING_TAG
    finally:
        killed = started.kill()
    assert killed == -signal.SIGKILL


@pytest.mark.parametrize("stop", BEFORE_RECORD + AFTER_RECORD)
def test_an_engine_killed_at_each_stage_leaves_what_the_next_run_needs(
    machine, products, stop
):
    product = products("example")
    started = Started(machine, product, stop)
    try:
        started.at(product.root / f"at-{stop}")
    finally:
        killed = started.kill()
    assert killed == -signal.SIGKILL
    # The log names the step the engine was killed in (HT-R-030), and the
    # kill freed its locks.
    last = product.events()[-1]
    assert (last["event"], last["step"]) == ("step", stop)
    assert not conflicts(SERVER_LOCK) and not conflicts(product.deployment)
    status, said = run(machine, product)
    if stop not in BEGUN:
        # Nothing stopped, or the record undone first (#3577).
        assert status == 0, said
        assert product.state()["release"] == TARGET_TAG
        assert not product.record()
        assert ("had not begun: undone" in said) is (stop in AFTER_RECORD)
    else:
        # The record, now marked failed, holds the site for a person
        # (HT-R-046), and nothing else runs: state.json still names the
        # release that ran.
        assert status == 1, said
        assert "did not finish" in said and "held for a person" in said
        assert "This run marked it so" in said and "--resume" in said
        assert product.record()
        assert product.state()["release"] == RUNNING_TAG
        assert product.status()["held_for_person"] is True


@pytest.mark.parametrize("stop", ["barrier_on", "backup", "change", "health"])
def test_a_timer_run_settles_a_killed_change_though_it_may_install_nothing(
    machine, products, stop
):
    # #3574 and #3577: checking is off (``POLICY``), so the run settles the
    # record (HT-R-046's next run) and then has nothing to do.
    product = products("example")
    started = Started(machine, product, stop)
    try:
        started.at(product.root / f"at-{stop}")
    finally:
        started.kill()
    status, said = run(machine, product, "--timer")
    assert product.state()["release"] == RUNNING_TAG
    if stop in BEGUN:
        assert status == 1 and "This run marked it so" in said, said
        assert product.record() and product.status()["held_for_person"] is True
    else:
        assert status == 0 and "had not begun: undone" in said, said
        assert "Nothing to do now" in said
        assert not product.record()
        assert product.status()["held_for_person"] is False


@pytest.mark.parametrize("then", ["--resume", "--record-running"])
def test_a_change_killed_past_the_point_of_no_return_is_taken_on_by_name(
    machine, products, then
):
    # #3577: after the refusal, a person goes on with the change, or
    # records the release that runs; either removes the record.
    product = products("example")
    started = Started(machine, product, "health")
    try:
        started.at(product.root / "at-health")
    finally:
        started.kill()
    assert run(machine, product)[0] == 1
    status, said = run(machine, product, then)
    assert status == 0, said
    assert not product.record()
    assert product.state()["release"] == TARGET_TAG
    assert product.status()["held_for_person"] is False
    # And the next run has nothing to do.
    assert run(machine, product, "--now")[0] == 0


def test_a_killed_engines_holder_keeps_both_locks_until_its_call_ends(
    machine, products
):
    product = products("example")
    started = Started(machine, product, "backup", hold=True)
    # Whatever fails, the held call is let end (review A3), so its holder
    # never keeps the server-wide lock past the test.
    try:
        try:
            # The held call has started: its holder proved the two locks
            # it inherited, the deployment lock and the server-wide lock.
            started.at(product.root / "at-held")
        finally:
            killed = started.kill()
        assert killed == -signal.SIGKILL
        # The held program got neither lock's descriptor (review A4 a).
        assert Path(product.root / "fds").read_text() == "[]\n"
        # The engine is gone; its holder keeps both locks while the call
        # may act, never the intent lock.
        assert conflicts(SERVER_LOCK) and conflicts(product.deployment)
        assert not conflicts(product.root / "intent.lock")
        # A hand-run waits briefly for the server, then refuses.
        before = time.monotonic()
        status, said = run(machine, product, "--now")
        assert status == 1, said
        assert time.monotonic() - before >= 4
        assert str(SERVER_LOCK) in said
    finally:
        Path(product.root / "release").touch()
    eventually(
        lambda: not conflicts(SERVER_LOCK) and not conflicts(product.deployment),
        what="the holder's release of the locks",
    )
    # The next run finds the killed run's record at the backup, undoes it
    # and goes on (#3577).
    status, said = run(machine, product)
    assert status == 0, said
    assert "cut short at backup had not begun: undone" in said
    assert not product.record() and product.status()["held_for_person"] is False
