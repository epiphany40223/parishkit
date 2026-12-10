"""The fake host: what the flows get in tests instead of ``host.Host``.

The host-tooling spec's Testing (The host boundary). ``FakeHost`` is the
fake filesystem with its power-cut model (``fakefs``), so ``durable`` is
given the host itself, as it is the real ``Host`` (which subclasses the
real adapter), plus a fake of every other effect ``Host`` has, answering
the same way and deterministically: a monotonic clock, a wall clock,
counted tokens, a process and a user ID, its machine, the kernel's
tables of TCP sockets and of the swap in use, and its programs.
Fake programs arrive with the flows that first run them (Podman,
``fakepodman``, with the host command; getent and systemctl,
``fakegetent`` and ``fakesystemctl``, with the installer; apt-get and
dpkg-query, ``fakeapt``, with its packages; curl, ``fakecurl``, with
downloads; cosign, ``fakecosign``, with its checks); a call of a
program with no fake fails the test, so the fakes are the only programs
a tier L test reaches. ``run`` checks each call as the real host does
(``oneoff.check``) before answering it. A test checks that it has every
public name ``Host`` has, and that it has no other but the harness's own
(``HARNESS_ONLY``), so a flow cannot come to rely on one the real host
lacks without a test failing.

This module, ``fakefs`` and the fake programs are the fake host's
harness: the structural tests hold them to the package's rules
(``structure.HARNESS``), so the fake reaches nothing of the real machine.
"""

from parishkit.sync.host import oneoff, paths
from parishkit.sync.host.durable import Durable
from parishkit.sync.host.supervise import PROMPT_LIMIT, question

from .fakeapt import FakeApt
from .fakecosign import FakeCosign
from .fakecurl import FakeCurl
from .fakefs import Clock, FakeFilesystem, Tokens
from .fakegetent import FakeGetent
from .fakepodman import Container, FakePodman
from .fakesystemctl import FakeSystemctl

# The wall clock's start: 2023-11-14T22:13:20Z, a fixed, plain moment.
EPOCH = 1_700_000_000.0
# The fake process's ID.
PID = 4321
# The kernel's tables of TCP sockets (Linux 6.8's): each family's
# heading, and the width of an address in it.
HEADINGS = {
    "tcp": "  sl  local_address rem_address   st tx_queue rx_queue tr "
    "tm->when retrnsmt   uid  timeout inode",
    "tcp6": "  sl  local_address                         remote_address"
    "                        st tx_queue rx_queue tr tm->when retrnsmt"
    "   uid  timeout inode",
}
WIDTHS = {"tcp": 8, "tcp6": 32}
# The kernel's table of the swap in use (Linux 6.8's): its heading.
SWAPS_HEADING = "Filename\t\t\t\tType\t\tSize\t\tUsed\t\tPriority"


def swap_line(name, kind, size, used, priority):
    """One swap's line of the kernel's table, as ``swap_show`` writes
    it: the name padded to 40 columns, ``file`` with a tab of its own,
    and the size and what is used, in KiB, each with a second tab when
    under 8 digits."""
    kind = "file\t" if kind == "file" else kind
    size, used = (f"{n}\t" if n < 10_000_000 else f"{n}" for n in (size, used))
    return f"{name}{' ' * max(40 - len(name), 1)}{kind}\t{size}\t{used}\t{priority}"


def socket_line(family, port, state="0A", at=0):
    """One socket's line of the kernel's table of ``family``: bound to
    every address at ``port``, in ``state`` (``0A`` listens)."""
    zeros = "0" * WIDTHS[family]
    return (
        f"{at:4d}: {zeros}:{port:04X} {zeros}:0000 {state} 00000000:00000000 "
        f"00:00000000 00000000     0        0 {4000 + at} 1 0000000000000000 "
        "100 0 0 10 0"
    )


# The fake host's public names that only tests use: how they set up a
# tree, script the fake and look at it. ``Host`` has none of them, and no
# flow may call one.
HARNESS_ONLY = frozenset(
    {
        *("plant", "plant_dir", "plant_fifo", "plant_link", "grow", "place"),
        "place_dir",
        *("read", "names", "stat", "snapshot", "reboots", "root"),
        *("operations", "operation_names", "failures", "cut", "cut_at", "short"),
        *("locks", "uid", "wall"),
        *("process", "podman", "programs", "calls", "curl", "cosign"),
        *("architecture", "getent", "systemctl", "listeners", "tables", "swap"),
        "apt",
        *("mount", "space"),
        *("answers", "asked", "executed"),
    }
)


class FakeHost(FakeFilesystem):
    """A fake host: ``FakeFilesystem`` and the rest of ``Host``'s effects.

    ``clock`` and ``token`` are a fake ``Clock`` and ``Tokens``, which tests
    may move on or script; ``wall`` is the wall clock, ``uid`` the
    effective user ID ``euid`` answers, ``process`` the process ID
    ``pid`` answers, ``architecture`` what ``machine`` answers.
    ``listeners`` holds each listening socket as ``(family, port)``,
    which ``sockets`` writes as the kernel's table of that family;
    ``tables`` gives a family's answer instead: the table's bytes, None
    for a kernel without it, or an ``OSError`` to raise. ``swap`` holds
    each swap in use as ``(name, kind, size, used, priority)``, sizes
    in KiB, which ``swaps`` writes as the kernel's table of them;
    ``tables["swaps"]`` gives another answer the same way. ``answers``
    holds what each question at the terminal is answered with, in
    order: a line, None (the end of input) or what the real host
    raises; ``asked`` lists each question, its text and its limit.
    ``programs`` maps each program's path to its fake (``podman``,
    ``getent``, ``systemctl``, ``apt`` for apt-get and dpkg-query,
    every package Sync needs installed, ``curl`` and ``cosign``), and
    ``calls`` lists every call ``run`` was given. A call run through a
    descriptor it holds (``Call.program_fd``) must name the path that
    descriptor was opened by, and ``executed`` gives a fake the bytes
    it runs: the file open there, as the kernel runs it.

    A reboot (``reboots``) gives new FakeHosts with the same user ID and
    the wall clock's reading, as a real host's wall clock does not go
    back across a reboot; the monotonic clock, the tokens and the
    programs start again (accounts are not modelled across one: no flow
    makes any yet). Podman's containers, images and volumes are kept, as
    a real host keeps them in ``/var/lib/containers``: an image pulled
    stays pulled, and dpkg's packages stay installed; a container stays,
    even one whose ``--rm`` never ran (its client was killed), but none
    runs, as Podman marks each Exited at boot. So a flow that must refuse
    a leftover one-off after a crash still finds it.
    """

    def __init__(self, uid=0):
        super().__init__()
        self.clock = Clock()
        self.wall = Clock(EPOCH)
        self.token = Tokens()
        self.uid = uid
        self.process = PID
        self.architecture = "x86_64"
        self.listeners = []
        self.tables = {}
        self.swap = []
        self.answers = []
        self.asked = []
        self.podman = FakePodman()
        self.getent = FakeGetent()
        self.systemctl = FakeSystemctl()
        self.apt = FakeApt()
        self.curl = FakeCurl(self.place)
        self.cosign = FakeCosign(self.stat, self.place, self.place_dir, self.executed)
        self.programs = {
            str(paths.PODMAN): self.podman,
            str(paths.GETENT): self.getent,
            str(paths.SYSTEMCTL): self.systemctl,
            str(paths.APT_GET): self.apt,
            str(paths.DPKG_QUERY): self.apt,
            str(paths.CURL): self.curl,
            str(paths.COSIGN): self.cosign,
        }
        self.calls = []

    def _booted(self):
        """A reboot's fresh fake host: the same user ID, the wall clock
        going on from where it was, and Podman's images and containers,
        each a copy, none running, and dpkg's packages; the machine is
        the same one."""
        rebooted = type(self)(uid=self.uid)
        rebooted.architecture = self.architecture
        rebooted.wall = Clock(self.wall.now, self.wall.step)
        rebooted.podman.images = set(self.podman.images)
        rebooted.podman.volumes = set(self.podman.volumes)
        rebooted.apt.installed = dict(self.apt.installed)
        rebooted.podman.containers = {
            name: Container(container.image, running=False)
            for name, container in self.podman.containers.items()
        }
        return rebooted

    def now(self):
        """The fake wall clock's reading."""
        return self.wall()

    def euid(self):
        """The fake effective user ID."""
        return self.uid

    def pid(self):
        """The fake process ID."""
        return self.process

    def machine(self):
        """The fake machine's architecture."""
        return self.architecture

    def sockets(self, family, limit):
        """The fake kernel's table of ``family``'s TCP sockets, as the
        real host gives it: at most ``limit`` bytes and one more."""
        if family in self.tables:
            table = self.tables[family]
            if isinstance(table, OSError):
                raise table
            return table if table is None else table[: limit + 1]
        ports = [port for base, port in self.listeners if base == family]
        lines = [HEADINGS[family]]
        lines += [socket_line(family, port, at=at) for at, port in enumerate(ports)]
        return "".join(f"{line}\n" for line in lines).encode()[: limit + 1]

    def swaps(self, limit):
        """The fake kernel's table of the swap in use, as the real host
        gives it: at most ``limit`` bytes and one more."""
        lines = [SWAPS_HEADING, *(swap_line(*entry) for entry in self.swap)]
        table = "".join(f"{line}\n" for line in lines).encode()
        table = self.tables.get("swaps", table)
        if isinstance(table, OSError):
            raise table
        return table if table is None else table[: limit + 1]

    def answer(self, what, text, limit=PROMPT_LIMIT, record=None):
        """Answer a question with the next of ``answers``, its text
        held to a question's form first, as the real host holds it
        (``supervise.question``), and noted. A question with no answer
        scripted fails the test. Every question is taken at the first
        try, so ``record`` notes nothing."""
        question(what, text)
        self.asked.append((what, text, limit))
        if not self.answers:
            raise AssertionError(f"no answer is scripted for {what}")
        given = self.answers.pop(0)
        if isinstance(given, BaseException):
            raise given
        return given

    def run(self, call):
        """Answer a call with its program's fake, after the real host's
        check: a held call's program is the one after its holder's
        arguments. Its descriptors are looked at before the call is
        noted, as the real spawn takes them before anything runs: a held
        call's lock descriptors must be open lock files, and a held
        program's descriptor must be open (EBADF otherwise, as the spawn
        would fail). The fake models a held program only through a
        descriptor open for reading, of the path ``argv[0]`` names; any
        other (a directory's, one open for writing, another file's)
        fails the test, as does a program with no fake."""
        oneoff.check(call)
        for fd in call.locks:
            self._handle(fd, "lock")
        argv = oneoff.program(call)
        program = argv[0]
        if call.program_fd is not None:
            _, how, _, opened = self._handle(call.program_fd)
            if (how, opened) != ("read", program):
                raise AssertionError(
                    f"the fake host does not model {program} run through a "
                    f"descriptor of {opened} open for {how}"
                )
        self.calls.append(call)
        fake = self.programs.get(program)
        if fake is None:
            raise AssertionError(
                f"{program} has no fake: a tier L test runs no program"
            )
        return fake(argv, call)

    def executed(self, call):
        """The bytes ``call`` runs, for its fake: the file its held
        descriptor is open on, or the one its program's path names now
        (None if none is there)."""
        if call.program_fd is not None:
            return self._handle(call.program_fd, "read")[0].content
        found = self._lookup(oneoff.program(call)[0])
        return found.content if found is not None and found.kind == "file" else None

    def durable(self, stop=None):
        """``durable`` over this host, with its tokens and clock, and
        ``stop`` (the supervisor's ``check``) between a bounded copy's
        chunks."""
        return Durable(self, self.token, self.clock, stop)
