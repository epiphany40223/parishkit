"""The fake programs that change the server itself: what ``SyncHost.run`` answers
groupadd, useradd, fallocate, mkswap, swapon and lsattr with.

The host-tooling spec's Testing (The host boundary). They take the calls that the
installer makes and no others, and do to the fake host what shadow's and
util-linux's do to a real one:

- groupadd and useradd add to the fake getent's groups and accounts; each ends with
  9 if the name or the number is taken, and useradd with 6 if the group is not
  there;
- fallocate fills an empty file, here with ``ZEROS``, a word for the 1 GiB; mkswap
  adds its header, ``HEADER``; and swapon takes only a file that has both and that
  only root may read, and adds it to the kernel's table. In each, a file that is
  not there is an error, as it is for the last two: fallocate alone would make one,
  with the mode of the day.

``refuses`` has the programs that say, as on a filesystem that cannot hold a
swapfile, "Invalid argument". lsattr only looks: ``marked`` has a path's mark of
``chattr``. ``scripted`` makes the next call of one, by its name,
answer an ``Outcome`` of the test's. Part of the fake host's harness, held to the
structural rules.
"""

from dataclasses import dataclass, field
from pathlib import PurePosixPath

from hosttools.fakeprogram import Outcome, ended

from parishkit.sync.host import install_server, paths

ZEROS, HEADER = b"<1 GiB of zeros>", b"<SWAPSPACE2>"
HEADING = b"Filename\t\t\t\tType\t\tSize\t\tUsed\t\tPriority\n"


@dataclass
class FakeServer:
    """The programs, over the fake ``host`` that they change."""

    host: object
    refuses: set = field(default_factory=set)
    scripted: dict = field(default_factory=dict)
    marked: dict = field(default_factory=dict)

    def __call__(self, argv, call):
        """Answer one call, which must be one of the installer's."""
        if not install_server.holds(argv):
            raise AssertionError(f"the fake server does not model: {argv}")
        program = PurePosixPath(argv[0]).name
        if self.scripted.get(program):
            return ended(self.scripted[program].pop(0), call)
        if program in self.refuses:
            said = f"{program}: {argv[-1]}: Invalid argument\n"
            return ended(Outcome(1, said.encode()), call)
        answers = {
            "groupadd": self.groupadd,
            "useradd": self.useradd,
            "fallocate": self.fallocate,
            "mkswap": self.mkswap,
            "swapon": self.swapon,
            "lsattr": self.lsattr,
        }
        return ended(answers[program](argv[-1]), call)

    def groupadd(self, name):
        """The group, with Sync's number."""
        groups = self.host.getent.groups
        if name in groups or paths.ACCOUNT_ID in groups.values():
            return Outcome(9, b"groupadd: it exists\n")
        groups[name] = paths.ACCOUNT_ID
        return Outcome(0)

    def useradd(self, name):
        """The account, with Sync's two numbers."""
        getent = self.host.getent
        if paths.ACCOUNT_ID not in getent.groups.values():
            return Outcome(6, b"useradd: group '10001' does not exist\n")
        if name in getent.accounts:
            return Outcome(9, b"useradd: it exists\n")
        getent.accounts[name] = (paths.ACCOUNT_ID, paths.ACCOUNT_ID)
        return Outcome(0)

    def fallocate(self, path):
        """Fill the file, which is there and empty."""
        if self.host.read(path) != b"":
            return Outcome(1, b"fallocate: it is not an empty file\n")
        self.host.grow(path, ZEROS)
        return Outcome(0)

    def mkswap(self, path):
        """Write the header of a swap into the file."""
        if self.host.read(path) != ZEROS:
            return Outcome(1, b"mkswap: it is not a whole file\n")
        self.host.grow(path, HEADER)
        return Outcome(0, b"Setting up swapspace version 1\n")

    def swapon(self, path):
        """Have the kernel use the file."""
        whole = self.host.read(path) == ZEROS + HEADER
        if not whole or self.host.stat(path)[1:] != (0o600, 0, 0):
            return Outcome(255, b"swapon: read swap header failed\n")
        self.in_use(path)
        return Outcome(0)

    def lsattr(self, path):
        """The marks of the file and its directory; one that is not there is an
        error, after the other's line."""
        said, status = "", 0
        for each in (PurePosixPath(path).parent, path):
            if self.host.stat(each) is None:
                said += f"lsattr: No such file or directory while trying to stat {each}"
                status = 1
            else:
                mark = self.marked.get(str(each), "-")
                said += f"----{mark}---------e------- {each}\n"
        return Outcome(status, said.encode())

    def in_use(self, *names):
        """Make ``names`` what the kernel's table of swap in use has."""
        rest = "file\t\t1048572\t\t0\t\t-2\n"
        lines = [f"{str(name):<40}{rest}".encode() for name in names]
        self.host.plant(paths.SWAPS, HEADING + b"".join(lines), mode=0o444)
