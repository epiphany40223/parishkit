"""The fake apt: what ``SyncHost.run`` answers apt-get and dpkg-query with.

The host-tooling spec's Testing (The host boundary). It keeps dpkg's
packages, each name with dpkg's word for its status (a name not there
is one dpkg does not know), and answers the calls the installer makes
(task 7.2b), as apt 2.7 and dpkg 1.22 do:

- ``dpkg-query --show --showformat=FORMAT NAME...``: dpkg-query's line
  for each name it does not know first (its standard error, unbuffered),
  then ``NAME STATUS`` for each it knows; status 1 if any was not known,
  else 0;
- apt-get's ``update``, ``install`` and ``clean``, exactly as
  ``packages.apt_call`` writes them: status 0, and each package
  ``install`` names is then installed; but while ``locked`` holds lines,
  each call answers the next with status 100, as apt does for a lock it
  could not get.

``during``, if set, is called with each call first: a test's way to let
time pass on its fake clock. ``scripted`` makes the next call of a
command (``show``, ``update``, ``install``, ``clean``) answer an
``Outcome`` of the test's instead. Anything else fails the test. Part of
the fake host's harness, held to the structural rules.
"""

from collections.abc import Callable
from dataclasses import dataclass, field

from hosttools.fakeprogram import Outcome, ended

from parishkit.sync.host import packages, paths

# apt's line for a lock another process holds (apt 2.7's words), and
# for one whose open failed.
FRONTEND = paths.ROOT / "var/lib/dpkg/lock-frontend"
LISTS = paths.ROOT / "var/lib/apt/lists/lock"
HELD = f"{packages.LOCK_LINE}{FRONTEND}. It is held by process 4242 (unattended-upgr)"
UNOPENED = f"{packages.LOCK_LINE}{LISTS} - open (11: Resource temporarily unavailable)"


def every(status):
    """Every package Sync needs, each with ``status``."""
    return dict.fromkeys(packages.PACKAGES, status)


@dataclass
class FakeApt:
    """dpkg's packages, and the calls made of apt-get and dpkg-query."""

    installed: dict = field(default_factory=lambda: every(packages.INSTALLED))
    locked: list = field(default_factory=list)
    during: Callable | None = None
    scripted: dict = field(default_factory=dict)
    calls: list = field(default_factory=list)

    def __call__(self, argv, call):
        """Answer one call of dpkg-query or apt-get."""
        argv = tuple(argv)
        self.calls.append(argv)
        if self.during is not None:
            self.during(call)
        if argv[0] == str(paths.DPKG_QUERY) and argv[1:3] == packages.SHOW:
            return self._show(argv[3:], call)
        if argv[0] != str(paths.APT_GET) or not packages.holds(argv):
            raise AssertionError(f"the fake apt does not model: {argv}")
        command = argv[3]
        if self.scripted.get(command):
            return ended(self.scripted[command].pop(0), call)
        if self.locked:
            line = f"{self.locked.pop(0)}\n"
            return ended(Outcome(packages.LOCKED, line.encode()), call)
        if command == "install":
            for name in argv[3 + len(packages.COMMANDS[command]) :]:
                self.installed[name] = packages.INSTALLED
        return ended(Outcome(0, b"Reading package lists...\n"), call)

    def _show(self, names, call):
        """dpkg-query's answer for ``names``."""
        if self.scripted.get("show"):
            return ended(self.scripted["show"].pop(0), call)
        unknown = [name for name in names if name not in self.installed]
        lines = [f"{packages.NOT_FOUND}{name}" for name in unknown]
        lines += [
            f"{name} {self.installed[name]}" for name in names if name not in unknown
        ]
        text = "".join(f"{line}\n" for line in lines)
        return ended(
            Outcome(packages.NONE_FOUND if unknown else 0, text.encode()), call
        )
