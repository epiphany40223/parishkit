"""The fake systemctl: what ``SyncHost.run`` answers a systemctl call with.

The host-tooling spec's Testing (The host boundary). It keeps systemd's
jobs, each ``(number, unit, type, state)``, and the units that are
active, and answers the calls the installer makes so far, as systemd
255's systemctl does:

- ``daemon-reload``: no output and status 0, counted in ``reloads``; the
  quadlet generator then makes the services of the units that are installed.
- ``--no-block restart SERVICE`` of Sync's network, which makes the network if
  Podman has none, and fails the test while a container of Sync's runs, which
  the real one would restart;
- ``show --property=LoadState,ActiveState,UnitFileState UNIT`` and ``--no-block
  disable --now UNIT`` of a unit that is not Sync's, by ``others``, each unit's
  three values; one that is not there is "not-found", with status 0;
- ``show --property=ActiveState SERVICE`` of a service of Sync's: "active",
  "activating" for one that waits to be restarted (``looping``), or "inactive";
- ``show --property=TimeoutStopUSec --property=KillMode SERVICE`` of the updater's
  service, by ``limits``.

Bash's part (``through_bash``): systemctl's ``start`` and ``stop`` of several
services, which services are not active, and each of the waits
(``oneoff.WAITS``), answered at once as the loop would end, from what the
services are: a wait that could only go on ends at its limit. The process tests
run the loops themselves. A service is ``active`` or not; one that starts runs
its container, unless a path of its unit's ``ConditionPathExists=!`` is there,
when systemd skips it. ``stubborn`` ones do not stop, ``broken`` ones do not stay
up, and ``health`` is what Podman says of a container, if not "healthy". One that
``fits`` refuses, as Sync does on a database that is not its release's, ends at
once, and systemd tries it again and again.
``started`` lists each start that ran something.

``boot`` does what a boot does: the generator runs, and every container unit and
the network are started, each held by its condition.

``scripted`` makes the
next call of a command answer an ``Outcome`` of the test's instead (a
failure, a timeout, output of another form). Anything else (another
command, other options) fails the test: each later task adds the calls
its flow makes. Part of the fake host's harness, held to the structural
rules.
"""

from collections.abc import Callable
from dataclasses import dataclass, field

from hosttools.fakeprogram import Outcome, ended

from parishkit.sync.host import oneoff, paths

# The subnet of a network that Podman makes here.
NEW_SUBNET = "10.89.9.0/24"
CONDITION = "ConditionPathExists=!"
# What the updater asks of the service it may live in, and that service.
LIMITS = ("show", "--property=TimeoutStopUSec", "--property=KillMode")
UPDATER = "parishkit-sync-update.service"


@dataclass
class FakeSystemctl:
    """systemd's jobs, and the calls made of systemctl."""

    jobs: list = field(default_factory=list)
    active: set = field(default_factory=set)
    reloads: int = 0
    scripted: dict = field(default_factory=dict)
    calls: list = field(default_factory=list)
    # The installed units' text, by service; whether a path is there; and Podman.
    generate: Callable | None = None
    there: Callable | None = None
    podman: object = None
    loaded: dict = field(default_factory=dict)
    stubborn: set = field(default_factory=set)
    broken: set = field(default_factory=set)
    health: dict = field(default_factory=dict)
    fits: Callable | None = None
    started: list = field(default_factory=list)
    # As systemd 255 counts restarts (service.c): ``restarts`` of each service;
    # those whose next start clears it (``stopped``), since they were stopped
    # while they ran; and those that wait to be restarted (``looping``), which a
    # stop ends with the count kept.
    restarts: dict = field(default_factory=dict)
    stopped: set = field(default_factory=set)
    looping: set = field(default_factory=set)
    others: dict = field(default_factory=dict)
    limits: str = "TimeoutStopUSec=15min\nKillMode=mixed\n"

    def __call__(self, argv, call):
        """Answer one call: ``argv`` is systemctl's own argument list."""
        arguments = tuple(argv[1:])
        self.calls.append(arguments)
        command = arguments[0] if arguments else ""
        if self.scripted.get(command):
            return ended(self.scripted[command].pop(0), call)
        if arguments == ("daemon-reload",):
            self.reloads += 1
            self.loaded = self.generate()
            return ended(Outcome(0), call)
        if arguments[:2] == ("--no-block", "restart") and len(arguments) == 3:
            return ended(self._restart(arguments[2]), call)
        if arguments[:2] == ("show", "--property=ActiveState"):
            (service,) = arguments[2:]
            up = "activating" if service in self.looping else "inactive"
            up = "active" if service in self.active else up
            return ended(Outcome(0, f"ActiveState={up}\n".encode()), call)
        if arguments == (*LIMITS, UPDATER):
            return ended(Outcome(0, self.limits.encode()), call)
        if arguments[:1] == ("show",) and len(arguments) == 3:
            unit = self.others.get(arguments[2], ("not-found", "inactive", ""))
            names = arguments[1].removeprefix("--property=").split(",")
            lines = map("{}={}\n".format, names, unit)
            return ended(Outcome(0, "".join(lines).encode()), call)
        if arguments[:3] == ("--no-block", "disable", "--now") and len(arguments) == 4:
            self.others[arguments[3]] = ("loaded", "inactive", "disabled")
            return ended(Outcome(0), call)
        raise AssertionError(f"the fake systemctl does not model: {arguments}")

    def _restart(self, service):
        """Restart Sync's network, which makes it if it is not there."""
        if service not in self.loaded:
            return Outcome(5, f"Unit {service} not found.\n".encode())
        up = [
            each for each in self.active if each.removesuffix(".service") in self.names
        ]
        if not service.endswith("-network.service") or up:
            raise AssertionError(f"restarting {service} would restart {up}")
        if service in self.broken:
            self.active.discard(service)
            return Outcome(0)
        name = service.removesuffix("-network.service")
        self.podman.networks.setdefault(name, [NEW_SUBNET])
        self.active.add(service)
        return Outcome(0)

    @property
    def names(self):
        """Each container of the services, as the services name them."""
        return [
            service.removesuffix(".service")
            for service, text in self.loaded.items()
            if "[Container]" in text
        ]

    def boot(self):
        """Start the host: nothing ran before this."""
        self.active, self.loaded = set(), self.generate()
        self.restarts, self.stopped, self.looping = {}, set(), set()
        for service in self.loaded:
            self._start(service)

    def _start(self, service):
        """Start one service; whether systemd knew it."""
        if service not in self.loaded:
            return False
        lines = self.loaded[service].splitlines()
        held = [line for line in lines if line.startswith(CONDITION)]
        # A start job for one that waits to be restarted only waits with it.
        if service in self.active | self.looping or any(
            self.there(line.removeprefix(CONDITION)) for line in held
        ):
            return True
        if service in self.stopped:
            self.restarts.pop(service, None)
            self.stopped.discard(service)
        self.started.append(service)
        name = service.removesuffix(".service")
        if self.fits and not self.fits(service, lines):
            self.restarts[service] = self.restarts.get(service, 0) + 1
            self.looping.add(service)
        elif service not in self.broken:
            self.active.add(service)
            if name in self.names:
                self.podman.run_unit(name, lines)
        return True

    def crash(self, service, comes_back=True):
        """Have a service that runs fail once. systemd restarts it, whatever its
        conditions say now; if it does not come back, it waits for the next try."""
        self.restarts[service] = self.restarts.get(service, 0) + 1
        if not comes_back:
            self.looping.add(service)
            self.active.discard(service)
            self.podman.containers.pop(service.removesuffix(".service"), None)

    def _reset_failed(self, service):
        """Forget a service's restarts; whether systemd knew it."""
        self.restarts.pop(service, None)
        self.stopped.discard(service)
        return service in self.loaded

    def _stop(self, service):
        """Stop one service, and its container with it. It cancels a job that
        starts the service."""
        self.jobs = [job for job in self.jobs if job[1] != service]
        if service not in self.stubborn:
            if service in self.active:
                self.stopped.add(service)
            self.looping.discard(service)
            self.active.discard(service)
            self.podman.containers.pop(service.removesuffix(".service"), None)
        return service in self.loaded

    def through_bash(self, argv, call):
        """Answer a call that bash makes of systemctl."""
        *known, services = argv
        known, services = tuple(known), services.split()
        verbs = {"start": self._start, "stop": self._stop}
        verbs["reset-failed"] = self._reset_failed
        for verb, act in verbs.items():
            if known == (*oneoff.SYSTEMCTL_ALL, verb):
                found = [act(service) for service in services]
                return ended(Outcome(0 if all(found) else 5), call)
        if known == oneoff.NOT_ACTIVE:
            down = [each for each in services if each not in self.active]
            said = "".join(f"{each}\n" for each in down)
            return ended(Outcome(0, said.encode()), call)
        waits = {"idle": self._idle, "down": self._down, "up": self._up}
        waits |= {"clear": self._clear, "healthy": self._healthy}
        for name in waits:
            if known == oneoff.WAITS[name]:
                return ended(waits[name](services), call)
        raise AssertionError(f"the fake systemctl does not model: {argv}")

    def _waited(self, left):
        """The end of a wait that still waits for the services ``left``, and in
        which a program it asked complained."""
        if not left:
            return Outcome(0)
        said = f"Waiting for {' '.join(left)}\nA warning.\n".encode()
        return Outcome(-15, said, timed_out=True)

    def _idle(self, services):
        """No job for them."""
        busy = {job[1] for job in self.jobs}
        return self._waited([each for each in services if each in busy])

    def _running(self):
        """The containers that have a process."""
        return {name for name, each in self.podman.containers.items() if each.running}

    def _clear(self, services):
        """No container of one that is down runs."""
        down = [each for each in services if each not in self.active | self.looping]
        names = {each: each.removesuffix(".service") for each in down}
        running = self._running()
        return self._waited(
            [f"{each}={name}" for each, name in names.items() if name in running]
        )

    def _down(self, services):
        """Not active, and no container of theirs runs."""
        running = self._running()
        left = []
        for each in services:
            name = each.removesuffix(".service")
            if each in self.active | self.looping:
                left.append(each)
            elif name in running:
                left.append(f"{each}={name}")
        return self._waited(left)

    def _up(self, services):
        """Active."""
        for each in services:
            if self.restarts.get(each) or each in self.looping:
                said = f"{each} stopped again after it was started\n"
                return Outcome(1, said.encode())
            if each not in self.active:
                return Outcome(1, f"{each} did not start\n".encode())
        return Outcome(0)

    def _healthy(self, services):
        """Active and healthy, with no hold."""
        up = self._up(services)
        if up.status:
            return up
        if self.there(paths.HOLD):
            return Outcome(1, f"{paths.HOLD} is there again\n".encode())
        said = {each: self.health.get(each, "healthy") for each in services}
        for each, health in said.items():
            if health not in ("healthy", "starting"):
                return Outcome(1, f"{each} is not healthy: {health}\n".encode())
        return self._waited([each for each in services if said[each] == "starting"])
