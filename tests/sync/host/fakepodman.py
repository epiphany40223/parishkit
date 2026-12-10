"""The fake Podman: what ``FakeHost.run`` answers a Podman call with.

The host-tooling spec's Testing (The host boundary): a fake program is a
Python object with state, answering as the real program does, its
"absent" statuses and its failures included. This one keeps containers
(their names, images and whether they run) and the images there are, and
answers the calls the tools make, as Podman 4.9 does:

- ``container exists NAME``: 0 if it exists, 1 if not;
- ``volume exists NAME``: 0 if the volume exists, 1 if not;
- ``image exists IMAGE``: 0 if the image is there, 1 if not;
- ``ps --all --filter name=REGEX --format {{.Names}}``: each name the
  pattern finds (a search, as Podman's), one a line;
- ``rm --force NAME``: 0 once removed, running or not; 1, "no such
  container", for a name that is not there;
- ``run`` with the options the tools use: 125 if the name is taken (in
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

import re
from collections.abc import Callable
from dataclasses import dataclass, field

from parishkit.sync.host.supervise import Ended, Result

# Podman's statuses: a container that is not there (container exists,
# rm), and Podman's own failure.
ABSENT = 1
FAILED = 125

# The options of ``podman run`` the tools pass: those that take a value,
# and those that do not.
VALUED = frozenset(
    {"--name", "--log-driver", "--cap-drop", "--security-opt", "--tmpfs"}
    | {"--network", "--volume"}
)
SWITCHES = frozenset({"--rm", "--pull=never", "--read-only", "--interactive", "--tty"})


@dataclass
class Container:
    """A container: its image, and whether it still runs."""

    image: str
    running: bool = True


@dataclass
class Outcome:
    """How a call ends: its status and output, or ``timed_out`` (stopped
    at its limit) or ``overflowed`` (stopped for writing more than
    ``supervise.OUTPUT_LIMIT``), or ``raises`` (what its call raises instead of ending:
    an interrupt, a call that could not be watched). For ``run``,
    ``leaves`` keeps the container after its client ends (the client was
    killed, and conmon keeps the container running), and ``acts``, given
    the container's options and command, does what the container does to
    the host before it ends (writes a backup into a mounted directory),
    through the fake host's harness, as another program would."""

    status: int = 0
    output: bytes = b""
    timed_out: bool = False
    overflowed: bool = False
    raises: BaseException | None = None
    leaves: bool = False
    acts: Callable[[dict, tuple], None] | None = None


@dataclass
class FakePodman:
    """Podman's containers, images and volumes, and the calls made of it."""

    containers: dict = field(default_factory=dict)
    images: set = field(default_factory=set)
    volumes: set = field(default_factory=set)
    outcomes: list = field(default_factory=list)
    scripted: dict = field(default_factory=dict)
    calls: list = field(default_factory=list)
    started: list = field(default_factory=list)

    def __call__(self, argv, call):
        """Answer one call: ``argv`` is Podman's own argument list,
        ``call`` the ``supervise.Call`` that runs it (held or not)."""
        arguments = tuple(argv[1:])
        self.calls.append(arguments)
        command = arguments[0] if arguments else ""
        if self.scripted.get(command):
            return ended(self.scripted[command].pop(0), call)
        if arguments[:2] == ("container", "exists") and len(arguments) == 3:
            found = arguments[2] in self.containers
            return ended(Outcome(0 if found else ABSENT), call)
        if arguments[:2] == ("volume", "exists") and len(arguments) == 3:
            found = arguments[2] in self.volumes
            return ended(Outcome(0 if found else ABSENT), call)
        if arguments[:2] == ("image", "exists") and len(arguments) == 3:
            found = arguments[2] in self.images
            return ended(Outcome(0 if found else ABSENT), call)
        if command == "ps":
            return self._ps(arguments, call)
        if command == "rm" and arguments[1:2] == ("--force",) and len(arguments) == 3:
            return self._rm(arguments[2], call)
        if command == "run":
            return self._run(arguments[1:], call)
        raise AssertionError(f"the fake Podman does not model: podman {arguments}")

    def _ps(self, arguments, call):
        """List every container whose name the filter's pattern finds."""
        prefix = ("ps", "--all", "--filter")
        if arguments[:3] != prefix or arguments[4:] != ("--format", "{{.Names}}"):
            raise AssertionError(f"the fake Podman does not model: podman {arguments}")
        kind, _, pattern = arguments[3].partition("=")
        if kind != "name":
            raise AssertionError(f"the fake Podman does not model: {arguments[3]}")
        names = [name for name in self.containers if re.search(pattern, name)]
        listed = "".join(f"{name}\n" for name in sorted(names))
        return ended(Outcome(0, listed.encode()), call)

    def _rm(self, name, call):
        """Remove a container by its exact name, running or not."""
        if self.containers.pop(name, None) is None:
            said = (
                f'Error: no container with name or ID "{name}" found: '
                "no such container\n"
            )
            return ended(Outcome(ABSENT, said.encode()), call)
        return ended(Outcome(0, f"{name}\n".encode()), call)

    def _run(self, arguments, call):
        """Run a container: its options, then its image and command."""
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
        self.started.append((name, image, options, command, call.terminal))
        self.containers[name] = Container(image)
        outcome = self.outcomes.pop(0) if self.outcomes else Outcome()
        if outcome.acts is not None:
            outcome.acts(options, command)
        if outcome.raises is None and not outcome.leaves:
            if options.get("--rm"):
                del self.containers[name]
            else:
                self.containers[name].running = False
        return ended(outcome, call)


def ended(outcome, call):
    """The ``Result`` of a call that ends as ``outcome`` says, or what it
    raises. A terminal call's output went to the terminal: it has none."""
    if outcome.raises is not None:
        raise outcome.raises
    status = outcome.status
    end = Ended(status, 0.0, timed_out=outcome.timed_out, overflowed=outcome.overflowed)
    return Result(end, None if call.terminal else outcome.output)
