"""The fake systemctl: what ``SyncHost.run`` answers a systemctl call with.

The host-tooling spec's Testing (The host boundary). It keeps systemd's
jobs, each ``(number, unit, type, state)``, and the units that are
active, and answers the calls the installer makes so far, as systemd
255's systemctl does:

- ``list-jobs --no-legend --no-pager``: status 0 and one line a job,
  ``JOB UNIT TYPE STATE`` in padded columns; with no job, no output at
  all (``--no-legend`` drops the "No jobs running." line with the
  heading and the count);
- ``is-active --quiet UNIT``: no output, and status 0 for a unit in
  ``active``, 3 for any other (inactive, failed, or one systemd does
  not know);
- ``daemon-reload``: no output and status 0, counted in ``reloads``.

``during``, if set, is called with each call before it is answered: a
test's way to have a lookup take time on its fake clock.
``finish_after`` ends every job once that many listings have shown them,
as a job that finishes while the installer waits. ``scripted`` makes the
next call of a command answer an ``Outcome`` of the test's instead (a
failure, a timeout, output of another form). Anything else (another
command, other options) fails the test: each later task adds the calls
its flow makes. Part of the fake host's harness, held to the structural
rules.
"""

from collections.abc import Callable
from dataclasses import dataclass, field

from hosttools.fakeprogram import Outcome, ended

LIST_JOBS = ("list-jobs", "--no-legend", "--no-pager")


@dataclass
class FakeSystemctl:
    """systemd's jobs, and the calls made of systemctl."""

    jobs: list = field(default_factory=list)
    active: set = field(default_factory=set)
    finish_after: int | None = None
    reloads: int = 0
    during: Callable | None = None
    scripted: dict = field(default_factory=dict)
    calls: list = field(default_factory=list)

    def __call__(self, argv, call):
        """Answer one call: ``argv`` is systemctl's own argument list."""
        arguments = tuple(argv[1:])
        self.calls.append(arguments)
        command = arguments[0] if arguments else ""
        if self.during is not None:
            self.during(call)
        if self.scripted.get(command):
            return ended(self.scripted[command].pop(0), call)
        if arguments[:2] == ("is-active", "--quiet") and len(arguments) == 3:
            return ended(Outcome(0 if arguments[2] in self.active else 3), call)
        if arguments == ("daemon-reload",):
            self.reloads += 1
            return ended(Outcome(0), call)
        if arguments != LIST_JOBS:
            raise AssertionError(f"the fake systemctl does not model: {arguments}")
        listed = "".join(
            f"{number:>6} {unit} {kind} {state}\n"
            for number, unit, kind, state in self.jobs
        )
        if self.jobs and self.finish_after is not None:
            self.finish_after -= 1
            if self.finish_after <= 0:
                self.jobs = []
        return ended(Outcome(0, listed.encode()), call)
