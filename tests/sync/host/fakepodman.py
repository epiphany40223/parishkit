"""The fake Podman: what ``SyncHost.run`` answers a Podman call with.

The host-tooling spec's Testing (The host boundary): a fake program is a
Python object with state, answering as the real program does, its
"absent" statuses and its failures included. This one keeps containers
(their names, images and whether they run) and the images there are, and
answers the calls the tools make, as Podman 4.9 does:

- ``version --format {{.Client.Version}}``: 0 and ``version``;
- ``container exists NAME``: 0 if it exists, 1 if not;
- ``volume exists NAME``: 0 if the volume exists, 1 if not;
- ``image exists IMAGE``: 0 if the image is there, 1 if not;
- ``pull --quiet IMAGE``: 0 once the image, one of ``registry``, is there;
  125 for a digest that the registry does not know;
- ``image inspect IMAGE``: a JSON array of the one object, with what
  ``registry`` says of it; 125 if it is not there;
- ``network inspect NAME``: a JSON array of the one network, with its
  ``subnets``; 125 if it is not there;
- ``create`` with the options the tools use: a container that never runs;
- ``cp NAME:SOURCE TARGET``: what ``ships`` says the image has at ``SOURCE``, a
  file, or, for a source that ends in ``/.``, every file in that directory,
  put below ``TARGET`` in the fake host's ``/run``; 125 for a source that is not
  there. What it puts there is on the disk at once: a working directory is the
  next run's to remove, whatever a power cut left of it;
- ``ps --all --filter name=REGEX --format {{.Names}}``: each name the
  pattern finds (a search, as Podman's), one a line;
- ``ps --sync --filter name=REGEX --format {{.Image}}``: the image of each
  container that runs and that the pattern finds, one a line, as its unit
  names it, but without a tag that stands beside a digest;
- ``ps --all --sync --filter name=REGEX --format {{.State}} {{.Image}}``: of each
  container that the pattern finds, running or not, its state and its image;
- ``image ls --format json``: a JSON array of an object for each image, with its
  ``Names``, a digest's without a tag beside it, and one that has no name;
- ``image rm IMAGE``: 0 once the image is gone, with a "Deleted" line, or for one
  with another name only this name, without it; 1 for one that is not there, 2 for
  one that a container uses;
- ``info --format json``: of all that Podman tells, its ``store``: where it keeps
  images, as configured, no link followed, and where it stages a pull;
- ``container inspect --format {{.State.ConmonPid}} NAME``: the process that
  minds the container (``minder``), 0 for one that does not run; 125 if it is
  not there;
- ``container inspect --format {{.State.Health.Status}} NAME...``: the health of
  each, a line each; 125 if one is not there;
- ``network exists NAME``: 0 if it exists, 1 if not;
- ``rm --force NAME``: 0 once removed, running or not; 1, "no such
  container", for a name that is not there;
- ``exec NAME ...``, if the container runs, else 125: for a command whose last word
  ``answers`` has, that answer; Sync's ``maintenance on`` and ``off``, which keep
  ``flag``, the reason of the maintenance flag on the data volume (None while it is
  down), and ``head`` of its file; and the health check's ``--json``, by ``healthy``
  and the flag;
- bash's wait for Sync's running job (``oneoff.DRAIN``): the flag raised if it is told
  a reason; then the time that it waits, which ``passes`` is told and which a test
  lets its job run on in; then ``--json``'s answer;
- ``run`` with the options the tools use (a volume that is not there is made): 125
  if the name is taken (in
  Podman's words for that) or the image is not there (``--pull=never``);
  otherwise the next ``Outcome``
  (``outcomes``), the container removed at its end with ``--rm``, unless
  the outcome says its client ended and left it (killed, say).

``scripted`` makes the next call of a command answer an ``Outcome`` of
the test's instead (a failure, a timeout, an exception its call raises).
Anything else (another command, an option the tools never pass) fails the
test: the fake answers only what it models, so a test cannot pass on an
answer the real Podman would not give.

This module is part of the fake host's harness: the structural tests hold
it to the package's rules, so it reaches nothing of the real machine,
and the guard holds every test that uses it to starting nothing.
"""

import json
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import PurePosixPath

from hosttools.fakeprogram import Outcome as Ending
from hosttools.fakeprogram import ended

from parishkit.sync.host import oneoff, paths


@dataclass
class Outcome(Ending):
    """How a Podman call ends: the shared fake programs' ``Outcome``, and
    for ``run`` two parts of Podman's own. ``leaves`` keeps the container
    after its client ends (the client was killed, and conmon keeps the
    container running), and ``acts``, given the container's options and
    command, does what the container does to the host before it ends
    (writes a backup into a mounted directory), through the fake host's
    harness, as another program would."""

    leaves: bool = False
    acts: Callable[[dict, tuple], None] | None = None


# Podman's statuses: a container that is not there (container exists,
# rm), and Podman's own failure.
ABSENT = 1
FAILED = 125

# What Sync's ``/health`` answers while all is well and no job runs.
WELL = {"status": "ok", "database": True, "storage": "ok", "config_upgrades": "ok"}
WELL |= {"steps_running": 0, "steps_stuck": 0, "steps_unsure": 0, "drain_limit": 3600}

# The options of ``podman run`` the tools pass: those that take a value,
# and those that do not.
VALUED = frozenset(
    {"--name", "--log-driver", "--cap-drop", "--security-opt", "--tmpfs"}
    | {"--network", "--volume"}
)
SWITCHES = frozenset({"--rm", "--pull=never", "--read-only", "--interactive", "--tty"})


@dataclass
class Container:
    """A container: its image, whether it still runs, its conmon, and what its health
    check says."""

    image: str
    running: bool = True
    minder: int = 0
    health: str = "healthy"
    # What Podman calls the state of one that does not run.
    ended: str = "exited"

    @property
    def state(self):
        """Its state, as Podman lists it."""
        return "running" if self.running else self.ended


def idle_status(said):
    """What ``healthcheck --idle`` ends with when ``--json`` would say ``said``, by
    the image's own rules: 1 if nobody can tell, 3 if a step runs, and 0."""
    if said.status:
        return 1
    found = json.loads(said.output)
    unsure = found.get("steps_unsure", 0) >= 600
    if found.get("database") is not True or found.get("steps_stuck") or unsure:
        return 1
    return 3 if found.get("steps_running") else 0


def untagged(image):
    """An image's name as Podman keeps it: a digest's, without a tag beside it."""
    return re.sub(r":[\w.-]+@", "@", image)


@dataclass
class FakePodman:
    """Podman's containers, images and volumes, and the calls made of it."""

    containers: dict = field(default_factory=dict)
    images: set = field(default_factory=set)
    volumes: set = field(default_factory=set)
    # What a registry has: each image's architecture and labels.
    registry: dict = field(default_factory=dict)
    # What each image ships: by path, what ``plant`` is given for it.
    ships: dict = field(default_factory=dict)
    # Each network's subnets.
    networks: dict = field(default_factory=dict)
    # What an image's own command answers, by its first word, in place of
    # ``outcomes``: given its options and words, the ``Outcome``.
    answers: dict = field(default_factory=dict)
    # How a file is put on the fake host (its ``plant`` and ``plant_link``).
    plant: Callable | None = None
    plant_link: Callable | None = None
    outcomes: list = field(default_factory=list)
    scripted: dict = field(default_factory=dict)
    calls: list = field(default_factory=list)
    started: list = field(default_factory=list)
    version: str = "4.9.3"
    # Where it keeps images, and where a pull first puts what it downloads; and the
    # images, by digest, that have another name too.
    store: dict = field(
        default_factory=lambda: {
            "graphRoot": str(paths.STORAGE_DIR),
            "imageCopyTmpDir": str(paths.STAGING_DIR),
        }
    )
    also_named: set = field(default_factory=set)
    raised: str | None = None  # ``flag``'s own value.
    # Told each time that the flag changes: what keeps it as a file on the fake host.
    flagged: Callable | None = None
    healthy: dict = field(default_factory=lambda: dict(WELL))
    passes: Callable[[int, Callable[[], bool]], float] | None = None

    @property
    def flag(self):
        """Why Sync's maintenance flag is up, or None."""
        return self.raised

    @flag.setter
    def flag(self, reason):
        self.raised = reason
        if self.flagged:
            self.flagged(reason)

    def __call__(self, argv, call):
        """Answer one call: ``argv`` is Podman's own argument list,
        ``call`` the ``supervise.Call`` that runs it (held or not)."""
        arguments = tuple(argv[1:])
        self.calls.append(arguments)
        command = arguments[0] if arguments else ""
        if self.scripted.get(command):
            return ended(self.scripted[command].pop(0), call)
        if arguments == ("version", "--format", "{{.Client.Version}}"):
            return ended(Outcome(0, f"{self.version}\n".encode()), call)
        if arguments[:2] == ("container", "exists") and len(arguments) == 3:
            found = arguments[2] in self.containers
            return ended(Outcome(0 if found else ABSENT), call)
        minder = ("container", "inspect", "--format", "{{.State.ConmonPid}}")
        if arguments[:4] == minder and len(arguments) == 5:
            return ended(self._minder(arguments[4]), call)
        health = ("container", "inspect", "--format", "{{.State.Health.Status}}")
        if arguments[:4] == health and len(arguments) > 4:
            return ended(self._health(arguments[4:]), call)
        if arguments[:2] == ("network", "exists") and len(arguments) == 3:
            found = arguments[2] in self.networks
            return ended(Outcome(0 if found else ABSENT), call)
        if arguments[:2] == ("volume", "exists") and len(arguments) == 3:
            found = arguments[2] in self.volumes
            return ended(Outcome(0 if found else ABSENT), call)
        if arguments[:2] == ("image", "exists") and len(arguments) == 3:
            found = arguments[2] in self.images
            return ended(Outcome(0 if found else ABSENT), call)
        if arguments[:2] == ("pull", "--quiet") and len(arguments) == 3:
            return ended(self._pull(arguments[2]), call)
        if arguments[:2] == ("image", "inspect") and len(arguments) == 3:
            return ended(self._inspect(arguments[2]), call)
        if arguments == ("info", "--format", "json"):
            said = {"host": {}, "store": self.store, "version": {}}
            return ended(Outcome(0, json.dumps(said).encode()), call)
        if arguments == ("image", "ls", "--format", "json"):
            listed = [{"Names": [untagged(each)]} for each in sorted(self.images)]
            said = json.dumps([*listed, {"Id": "0" * 64}]).encode()
            return ended(Outcome(0, said), call)
        if arguments[:2] == ("image", "rm") and len(arguments) == 3:
            return ended(self._rmi(untagged(arguments[2])), call)
        if arguments[:2] == ("network", "inspect") and len(arguments) == 3:
            return ended(self._network(arguments[2]), call)
        if command == "create":
            return self._run(arguments[1:], call, starts=False)
        if command == "cp" and len(arguments) == 3:
            return ended(self._cp(*arguments[1:]), call)
        if command == "ps":
            return self._ps(arguments, call)
        if command == "rm" and arguments[1:2] == ("--force",) and len(arguments) == 3:
            return self._rm(arguments[2], call)
        if command == "run":
            return self._run(arguments[1:], call)
        if command == "exec":
            return ended(self._exec(arguments[1], arguments[2:]), call)
        raise AssertionError(f"the fake Podman does not model: podman {arguments}")

    def run_unit(self, name, lines):
        """Run the container of the service ``name``, whose unit has ``lines``."""
        (image,) = [line[6:] for line in lines if line.startswith("Image=")]
        self.containers[name] = Container(image)

    def _ps(self, arguments, call):
        """List every container, or every one that runs, whose name the
        filter's pattern finds."""
        every = (("ps", "--all"), ("--format", "{{.Names}}"))
        images = (("ps", "--sync"), ("--format", "{{.Image}}"))
        states = (("ps", "--all", "--sync"), ("--format", "{{.State}} {{.Image}}"))
        asked = (arguments[:-4], arguments[-2:])
        flag, named = arguments[-4:-2] if len(arguments) > 4 else ("", "")
        kind, _, pattern = named.partition("=")
        if asked not in (every, images, states) or (flag, kind) != ("--filter", "name"):
            raise AssertionError(f"the fake Podman does not model: podman {arguments}")
        found = {name: self.containers[name] for name in sorted(self.containers)}
        found = {name: each for name, each in found.items() if re.search(pattern, name)}
        if asked == images:
            found = [untagged(each.image) for each in found.values() if each.running]
        elif asked == states:
            found = [f"{each.state} {untagged(each.image)}" for each in found.values()]
        said = "".join(f"{each}\n" for each in found)
        return ended(Outcome(0, said.encode()), call)

    def _minder(self, name):
        """The process of the conmon that minds a container."""
        if name not in self.containers:
            said = f'[]\nError: no such container "{name}"\n'
            return Outcome(FAILED, said.encode())
        container = self.containers[name]
        pid = container.minder if container.running else 0
        return Outcome(0, f"{pid}\n".encode())

    def _health(self, names):
        """What the health checks of some containers say, a line each. One that is
        not there is an error, after the lines of the others."""
        there = [name for name in names if name in self.containers]
        said = "".join(f"{self.containers[name].health}\n" for name in there)
        if there == [*names]:
            return Outcome(0, said.encode())
        return Outcome(FAILED, f"{said}Error: no such container\n".encode())

    def _exec(self, name, words):
        """Run a command in a container that runs."""
        if name not in self.containers:
            return Outcome(FAILED, f'Error: no such container "{name}"\n'.encode())
        if not self.containers[name].running:
            said = "Error: can only create exec sessions on running containers\n"
            return Outcome(FAILED, said.encode())
        if words[-1] in self.answers:
            return self.answers[words[-1]]({}, words)
        if words[-1] == "--json":
            said = self.healthy | {"maintenance": self.flag is not None}
            return Outcome(0, json.dumps(said).encode() + b"\n")
        if words[:1] == ("head",) and words[-1] == str(paths.IMAGE_FLAG):
            if self.flag is None:
                return Outcome(1, b"head: cannot open it: No such file or directory\n")
            return Outcome(0, f"{self.flag}\n".encode())
        if words[:2] == ("parishkit-sync", "maintenance"):
            return self._maintenance(*words[2:])
        raise AssertionError(f"the fake Podman does not model: podman exec {words}")

    def _maintenance(self, action, *reason):
        """Sync's ``maintenance``, which leaves a flag that is up with ``--keep``."""
        keep = reason[:1] == ("--keep",)
        reason = reason[keep:]
        assert (action, len(reason)) in (("on", 1), ("off", 0))
        was = self.flag
        if not (keep and was is not None):
            self.flag = reason[0] if reason else None
        said = {
            "maintenance": bool(reason),
            "changed": (was is None) == (len(reason) == 1),
        }
        return Outcome(0, json.dumps({"format": 1, **said}).encode() + b"\n")

    def drain(self, argv, call):
        """Bash's wait for the running job, without its clock: it says how long it
        took, by ``passes``, or else by five seconds for each of its pauses."""
        assert tuple(argv[: len(oneoff.DRAINING)]) == oneoff.DRAINING, argv
        told, turn, *reason = argv[len(oneoff.DRAINING) :]
        wrote, took = b"", 0.0
        sync = oneoff.NETWORK  # Its container has the same name.
        if reason:
            raised = self._exec(sync, ("parishkit-sync", "maintenance", "on", *reason))
            if raised.status:
                return ended(raised, call)
            wrote = raised.output
        healthcheck = ("python3", "-m", "parishkit.sync.healthcheck", "--json")

        unsaid = False

        def more():
            """Whether the script pauses now, and does not end: for no answer; for a
            job that runs; and once after an ``--idle`` that cannot say, before it
            asks for the whole answer."""
            nonlocal unsaid
            said = self._exec(sync, healthcheck)
            if unsaid or told == oneoff.ASK_ONLY:
                unsaid = False
                return bool(said.status)
            idle = idle_status(said)
            unsaid = idle not in (0, 3)
            return idle != 0

        if int(turn) and self.passes:
            took = self.passes(int(turn), more)
        elif int(turn):
            while took < int(turn) and more():
                took += 5
        said = self._exec(sync, healthcheck)
        how = {"elapsed": float(took or 0)}
        return ended(Outcome(said.status, wrote + said.output, **how), call)

    def _rm(self, name, call):
        """Remove a container by its exact name, running or not."""
        if self.containers.pop(name, None) is None:
            said = (
                f'Error: no container with name or ID "{name}" found: '
                "no such container\n"
            )
            return ended(Outcome(ABSENT, said.encode()), call)
        return ended(Outcome(0, f"{name}\n".encode()), call)

    def _pull(self, image):
        """Have an image the registry knows by its digest."""
        if image not in self.registry:
            said = f"Error: initializing source docker://{image}: manifest unknown\n"
            return Outcome(FAILED, said.encode())
        self.images.add(image)
        return Outcome(0, b"0" * 64 + b"\n")

    def _inspect(self, image):
        """What an image that is there says of itself."""
        if image not in self.images:
            return Outcome(FAILED, f"[]\nError: {image}: image not known\n".encode())
        machine, labels = self.registry[image]
        said = {"Architecture": machine, "Config": {"Labels": labels}}
        return Outcome(0, json.dumps([said]).encode() + b"\n")

    def _rmi(self, image):
        """Remove an image that no container uses."""
        there = {each for each in self.images if untagged(each) == image}
        if not there:
            return Outcome(ABSENT, f"Error: {image}: image not known\n".encode())
        used = {untagged(each.image) for each in self.containers.values()}
        if image in used - self.also_named:
            return Outcome(2, b"Error: image used by 0123: image is in use by a co")
        self.images -= there
        gone = "" if image in self.also_named else f"Deleted: {'0' * 64}\n"
        return Outcome(0, f"Untagged: {image}\n{gone}".encode())

    def _network(self, name):
        """A network, as Podman describes it."""
        if name not in self.networks:
            said = f"[]\nError: network {name}: unable to find network: not found\n"
            return Outcome(FAILED, said.encode())
        subnets = [{"subnet": each} for each in self.networks[name]]
        return Outcome(0, json.dumps([{"name": name, "subnets": subnets}]).encode())

    def _cp(self, source, target):
        """Copy files out of a container to the fake host."""
        name, _, path = source.partition(":")
        shipped = self.ships.get(self.containers[name].image, {})
        whole = path == paths.IMAGE_HOST_CONTENTS
        directory = path.removesuffix(".")
        found = {
            at: made
            for at, made in shipped.items()
            if (at.startswith(directory) if whole else at == path)
        }
        if not found:
            said = f'Error: "{path}" could not be found on container {name}\n'
            return Outcome(FAILED, said.encode())
        for at, made in found.items():
            name = at.removeprefix(directory)
            where = PurePosixPath(target) / name if whole else target
            if isinstance(made, str):
                self.plant_link(where, made)
            else:
                self.plant(where, **{"mode": 0o644, **made})
        return Outcome(0)

    def _run(self, arguments, call, starts=True):
        """Run a container: its options, then its image and command; or only
        create it."""
        options = {}
        at = 0
        while at < len(arguments) and arguments[at].startswith("-"):
            option = arguments[at]
            if option in VALUED:
                options.setdefault(option, []).append(arguments[at + 1])
                at += 2
            elif option in SWITCHES:
                options[option] = True
                at += 1
            else:
                raise AssertionError(f"the fake Podman does not model: {option}")
        image, command = arguments[at], arguments[at + 1 :]
        (name,) = options.get("--name", [None])
        if name in self.containers:
            # Podman 4.9's words (libpod's, for a name in use).
            said = (
                f'Error: creating container storage: the container name "{name}" '
                f"is already in use by {'0' * 64}. You have to remove that "
                "container to be able to reuse that name: that name is already "
                "in use\n"
            )
            return ended(Outcome(FAILED, said.encode()), call)
        if image not in self.images:
            return ended(
                Outcome(FAILED, f"Error: {image}: image not known\n".encode()), call
            )
        self.containers[name] = Container(image, running=starts)
        mounted = [each.partition(":")[0] for each in options.get("--volume", ())]
        named = [each for each in mounted if not PurePosixPath(each).is_absolute()]
        self.volumes.update(named)
        if not starts:
            return ended(Outcome(0, b"0" * 64 + b"\n"), call)
        self.started.append((name, image, options, command, call.terminal))
        if command[:1] and command[0] in self.answers:
            outcome = self.answers[command[0]](options, command)
        elif command[:1] == ("maintenance",):
            outcome = self._maintenance(*command[1:])
        else:
            outcome = self.outcomes.pop(0) if self.outcomes else Outcome()
        if outcome.acts is not None:
            outcome.acts(options, command)
        if outcome.raises is None and not outcome.leaves:
            if options.get("--rm"):
                del self.containers[name]
            else:
                self.containers[name].running = False
        return ended(outcome, call)
