"""Stewardship's updater, ``parishkit-stewardship-update`` (#3216, #3526).

The shared host-tooling spec (docs/specs/host-tooling/spec.md). For now
it has two modes of Stewardship's own:

- ``--check`` finds the release the updater would install, verifies it,
  and says what it would do, changing nothing but the updater's pinned
  cosign and its log ("What an update would install").
- ``--check-host`` (HT-R-036) runs every platform check on this server,
  with what Stewardship needs of it (``needs.NEEDS``), and says each
  result, changing nothing at all. It is the shared
  ``platforms.CheckHost``, under ``programs.check_host``, so it makes no
  other call. It takes no lock and writes no log, and reads nothing of
  Stewardship's own, so it works where the updater was never set up and
  where the site is stopped; a stopped Docker is refused, never asked,
  since asking would start it. It does not yet print the update policy
  (HT-R-036), which has no file or reader before the update run has.

``main`` gives the shared entry point (``updater.main``) Stewardship's
parts (``parts``). The arguments, the help, a usage mistake, the real
machine and the holder mode are all its, as every product's are; only
the two modes are Stewardship's own. Stewardship's hooks and its
``releases`` come with slice 9 of #3216. Until then its module has no
hooks, so the engine refuses any update run, a timer's or ``--now``, as
a defect of the release, before it takes a lock: logged, status 1.

``--check``, as one ``flow.Run`` whose messages the update log takes as
JSON events, as an update run's (HT-R-030):

1. The intent and deployment locks (``Locks.for_installer``), so no
   other run of the updater uses the working directory or cosign at the
   same time; then the update log rotated if it is full
   (``flow.Run.rotate``, HT-R-030), as an update run does.
2. The working directory in ``/run`` (``workdir``), made fresh.
3. cosign: kept if it hashes to this machine's pin, else downloaded
   (``cosign.install``); then opened, and every check runs through that
   descriptor (``cosign.kept``).
4. The shared resolution (``resolve``) with Stewardship's values
   (``SOURCE``): its releases newer than the running one, each verified
   oldest first, the newest that fits chosen, and its image verified.
5. What it would install, or why nothing.

This module holds only what is Stewardship's: its values, its words and
the modes. The walk is the shared one, which Stewardship's ``releases``
will call too (slice 9 of #3216).

The running release is this updater's own: the updater is installed
from the release that runs, and replaces itself first with a newer one
(HT-R-049). That can differ from the release the host runs (an update
the new updater then refused), so ``--check`` says it assumes it.
Reading it from the host's ``state.json`` and the runtime comes with
Stewardship's hooks (slice 9 of #3216), as do the update policy's
deferral and the releases marked failed on this host (HT-R-015,
HT-R-032): with neither on the host yet, ``--check`` applies neither,
and says so.

``--check``'s exit status: 0 when it would install a release, or none
newer is published; 1 when it would not (a newer release cannot be
verified, or none newer can be installed over the running one) or
anything else stops it. ``--check-host``'s: 0 when no check refuses
(a warning does not), 1 when one does or an error stops it. Either's is
128 plus the signal when a signal ends it, and a usage mistake's the
shared entry point's (``updater.USAGE_STATUS``, 64).
"""

import sys

from parishkit.hosttools import (
    cosign,
    flow,
    hooks,
    output,
    platforms,
    releases,
    resolve,
    updater,
    workdir,
)

from . import needs, paths, programs, release

# ``--check``'s line in the usage.
CHECK_HELP = (
    "say what an update would install over this updater's own release, "
    "verified, or why nothing; it changes nothing but the updater's own "
    "copy of cosign and its log"
)
# ``--check-host``'s.
CHECK_HOST_HELP = (
    "check that this server has what Stewardship's updates need, and say "
    "what to do about each thing it lacks; it changes nothing, and cannot "
    "check the hosts Docker Hub sends image downloads from, which change"
)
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


def main(version):
    """The zipapp's entry point; return the exit status: the shared one
    (``updater.main``) given Stewardship's parts. The updater makes no
    held call until it has hooks (slice 9 of #3216), so it gives no
    launcher for a lock holder, and its holder mode refuses every call."""
    return updater.main(parts(version), sys.argv[1:], ())


def parts(version):
    """Stewardship's parts of the shared entry point, for the updater of
    release ``version``: its module, with no hooks, and no ``releases``,
    until slice 9 of #3216 gives it both (the engine refuses an update
    run before it would use either); its check of every call; its two
    modes, ``--check-host`` under a check of its own; and its cosign, for
    the self-test an installed updater asks of it (HT-R-049). The
    identity's sha256 comes with the hand-off (slice 11 of #3216)."""

    def run_check(host, supervisor):
        """``--check``, over the real machine the entry point built."""
        return Updater(host, supervisor, version).perform()

    def run_check_host(host, supervisor):
        """``--check-host``, over the same; it makes no held call, so it
        is given no launcher."""
        return platforms.CheckHost(
            paths.LAYOUT, host, supervisor, (), needs.NEEDS
        ).perform()

    product = release.PRODUCT
    return updater.Parts(
        module=hooks.Module(
            product.name,
            paths.LAYOUT,
            paths.FILES,
            {},
            product.image_field,
            status_gid=paths.STATUS_GID,
        ),
        releases=None,
        updater={"release": f"{release.TAG}{version}"},
        check=programs.check,
        modes={
            "--check": updater.Mode(run_check, CHECK_HELP),
            "--check-host": updater.Mode(
                run_check_host, CHECK_HOST_HELP, programs.check_host
            ),
        },
        pinned=release.PINNED,
        pin=release.pin,
    )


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

    def __init__(self, host, supervisor, version):
        """A run of the updater over Stewardship's layout; it makes no held
        call, so it needs no launcher."""
        super().__init__(paths.LAYOUT, host, supervisor, ())
        self.running = version
        self.workdir = workdir.WorkDir(paths.LAYOUT, "updater", Refusal)
        self.cosign_fd = None
        self.did = []

    def output(self):
        """The update log's JSON events, as the engine's, which writes the
        same log (HT-R-030): the product and a run ID of this check's own.
        The terminal gets each plain message."""
        return output.Events(
            self.host.now,
            self.log,
            {"product": release.PRODUCT.name, "run": self.host.token()},
            terminal=self.terminal,
            errors=self.errors,
            log_name=self.layout.log_name,
        )

    def go(self):
        """``--check``: the module's steps 1 to 5; return the exit status."""
        self.step = "taking the locks"
        self.held = self.locks.for_installer()
        self.rotate()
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
