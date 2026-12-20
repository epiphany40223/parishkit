"""Stewardship's updater, ``parishkit-stewardship-update`` (#3216, #3526).

The shared host-tooling spec (docs/specs/host-tooling/spec.md). For now
it has one mode, ``--check``, which finds the release the updater would
install, verifies it, and says what it would do, changing nothing but
the updater's pinned cosign (Order of work, slice 6). The update run
itself, ``--now`` and the rest, comes with the engine (#3528); the
platform checks, ``--check-host``, with #3527.

``--check``, as one ``flow.Run`` under the update log:

1. The intent and deployment locks (``Locks.for_installer``), so no
   other run of the updater uses the working directory or cosign at the
   same time.
2. The working directory in ``/run`` (``workdir``), made fresh.
3. cosign: kept if it hashes to this machine's pin, else downloaded
   (``cosign.install``); then opened, and every check runs through that
   descriptor (``cosign.kept``).
4. The shared resolution (``resolve``) with Stewardship's values
   (``SOURCE``): its releases newer than the running one, each verified
   oldest first, the newest that fits chosen, and its image verified.
5. What it would install, or why nothing.

This module holds only what is Stewardship's: its values, its words and
the mode. The walk is the shared one, which the engine will call too.

The running release is this updater's own: the updater is installed
from the release that runs, and replaces itself first with a newer one
(HT-R-049). That can differ from the release the host runs (an update
the new updater then refused), so ``--check`` says it assumes it.
Reading it from the host's ``state.json`` and the runtime comes with the
engine (#3528), as do the update policy's deferral and the releases
marked failed on this host (HT-R-015, HT-R-032): with neither on the
host yet, ``--check`` applies neither, and says so.

Exit status: 0 when it would install a release, or none newer is
published; 1 when it would not (a newer release cannot be verified, or
none newer can be installed over the running one) or anything else
stops it; 2 for a usage mistake.
"""

import sys

from parishkit.hosttools import cosign, flow, output, releases, resolve, workdir
from parishkit.hosttools.host import Host, standard_descriptors
from parishkit.hosttools.supervise import Supervisor
from parishkit.hosttools.syscalls import Syscalls

from . import paths, programs, release

TOOL = "parishkit-stewardship-update"
HELP = (["-h"], ["--help"])
MODES = (["--check"],)
# Stewardship's releases, as the shared resolution reads them.
SOURCE = resolve.Source(
    product=release.PRODUCT, pinned=release.PINNED, report=release.REPORT
)
# What the check does not do yet, said with what it would install.
NOT_YET = (
    "This check does not yet apply the update policy's deferral or the "
    "releases marked failed on this host, which an update will."
)


class Refusal(Exception):
    """The check cannot go on: the message says why."""


def usage(version):
    """The usage, naming the release this updater is."""
    return (
        f"usage: sudo {TOOL} --check\n"
        "Finds the newest Stewardship release this host would update to, "
        "verifies it and its image, and says what an update would install, "
        "or why nothing; it changes nothing but the updater's own copy of "
        "cosign. It takes the running release to be this updater's own.\n"
        "  --check     find and verify the release an update would install\n"
        "  -h, --help  show this help\n"
        f"({TOOL} {version})"
    )


def main(version):
    """The zipapp's entry point; return the exit status.

    Standard input, output and error are made sure of first, before
    anything opens a file. The updater makes no held call yet, so it has
    no holder mode: ``locks.HOLD`` is a usage mistake like any other.
    """
    standard_descriptors()
    # The one program a call may run through a held descriptor (cosign),
    # and the updater's check of every call, reach the host and the
    # supervisor here.
    supervisor = Supervisor(Syscalls(), None, held=paths.LAYOUT.held_programs)
    return run(sys.argv[1:], Host(programs.check, supervisor), supervisor, version)


def run(arguments, host, supervisor, version, terminal=None, errors=None):
    """Run the updater over ``host`` and a supervisor not yet prepared;
    return the exit status. ``terminal`` and ``errors`` are standard
    output and error unless a test gives others."""
    out = output.Output(host.now, terminal=terminal, errors=errors)
    if arguments in HELP:
        out.say(usage(version))
        return 0
    if arguments not in MODES:
        given = output.shown(" ".join(arguments)) or "nothing"
        out.say(f"{TOOL} takes --check, not {given}.\n{usage(version)}")
        return flow.USAGE_STATUS
    return Updater(host, supervisor, version, terminal, errors).perform()


class Updater(flow.Run):
    """One run of ``--check`` (``flow.Run``): the release that runs, the
    working directory, cosign's descriptor once open, and what the run
    changed (cosign's directory and file, as ``cosign.install`` says)."""

    REFUSALS = (
        Refusal,
        cosign.Refused,
        releases.Refused,
        resolve.Refused,
        *flow.Run.REFUSALS,
    )

    def __init__(self, host, supervisor, version, terminal=None, errors=None):
        """A run of the updater over Stewardship's layout; it makes no held
        call, so it needs no launcher."""
        super().__init__(paths.LAYOUT, host, supervisor, (), terminal, errors)
        self.running = version
        self.workdir = workdir.WorkDir(paths.LAYOUT, "updater", Refusal)
        self.cosign_fd = None
        self.did = []

    def go(self):
        """``--check``: the module's steps 1 to 5; return the exit status."""
        self.step = "taking the locks"
        self.held = self.locks.for_installer()
        self.step = "making the updater's working directory"
        self.workdir.make(self.store, self.record)
        self.cosign()
        self.say(
            f"This check assumes Stewardship {self.running} runs: it is this "
            "updater's own release, and the updater does not yet read the "
            "release the host runs."
        )
        resolver = resolve.Resolver(
            SOURCE, self, self.workdir.fd, self.cosign_fd, self.running
        )
        newer = resolver.newer()
        if not newer:
            self.say(
                f"No Stewardship release newer than {self.running} is "
                "published: an update would install nothing."
            )
            return 0
        found = resolver.walk(newer)
        for tag, why in found.passed:
            self.say(f"Passed over {tag}: {why}.")
        if found.chosen is None:
            raise Refusal(self.nothing(found.waits))
        tag, version, record = found.chosen
        resolver.check_image(tag, version, record)
        self.say(
            f"An update would install {tag} over Stewardship {self.running}: "
            f"its release record and its image {record.image} are verified "
            f"as signed by its release workflow for {tag}. {NOT_YET}"
        )
        if found.waits is not None:
            self.say(f"After it, {found.waits[0]} waits: {found.waits[1]}.")
        return 0

    def nothing(self, waits):
        """Why an update would install nothing though a newer release is
        published: the first that waits for a person, or every newer one
        too new to install over the running release."""
        if waits is not None:
            return f"An update would install nothing: {waits[0]} waits: {waits[1]}."
        return (
            "An update would install nothing: every newer release installs "
            f"only over a newer release than Stewardship {self.running}."
        )

    def cosign(self):
        """cosign for this machine (step 3): kept or downloaded, each change
        it makes noted (``did``), then opened for the checks, and its
        ``HOME`` made under the working directory, root's alone."""
        self.step = "checking cosign"
        pin = release.pin(self.host.machine())
        cosign.install(
            release.PINNED,
            pin,
            self.plain_run,
            self.store,
            self.say,
            self.record,
            self.did.append,
        )
        self.cosign_fd = cosign.kept(release.PINNED, self.store, pin[1])
        home = self.store.make_dir_at(
            self.workdir.fd, paths.COSIGN_HOME.name, 0o700, 0, 0
        )
        self.store.close(home)

    def cleanup_steps(self):
        """Cleanup's steps: cosign's descriptor closed, the working
        directory removed, then the locks (``flow.Run``'s)."""
        return [self.close_cosign, self.remove_work, *super().cleanup_steps()]

    def close_cosign(self):
        """Close cosign's descriptor, if it is open."""
        fd, self.cosign_fd = self.cosign_fd, None
        if fd is not None:
            self.store.close(fd)

    def remove_work(self):
        """Remove the working directory this run made, and nothing else
        (``workdir.WorkDir.remove``)."""
        self.workdir.remove(self.store, self.say)

    def note(self, ending):
        """What every failing ending adds once cosign was downloaded:
        that it was, the one change a check makes."""
        if not self.did:
            return ""
        return f"Before this, the updater {'; and '.join(self.did)}."
