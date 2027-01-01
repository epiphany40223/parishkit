"""Sync's updater, ``parishkit-sync-update`` (the host-tooling spec, The updater).

``main`` gives the shared entry point (``updater.main``) Sync's parts. The arguments,
the help, the real machine and the holder mode are its. What this first updater does:

- ``--timer``, which its systemd unit starts, and ``--now``: the shared engine's run,
  with the hooks of ``before`` and the releases of ``published``. It hands the run over
  to the updater of a newer release, or refuses. It installs nothing of Sync's itself.
- ``--check``: which release's updater that would be (``Check``).
- ``--check-host``: the shared checks of this server, with what Sync needs of it
  (``needs``), which change nothing at all.

Each of the two checks is under a check of every call of its own, so that neither can
make a call that only an update may.
"""

import posixpath
import sys

from parishkit.hosttools import (
    flow,
    hooks,
    output,
    platforms,
    policy,
    releases,
    resolve,
    selfupdate,
    timer,
    updater,
)
from parishkit.hosttools.locks import program

from . import before, calls, needs, oneoff, paths, published, release, state

CHECK_HELP = (
    "say which release's updater would get an update, verified, or why none; it "
    "changes nothing but the updater's own copy of cosign and its log"
)
CHECK_HOST_HELP = (
    "check that this server has what Sync's updates need, say what to do about each "
    "thing that it lacks, and print the update policy; it changes nothing, and cannot "
    "check the hosts that Docker Hub sends image downloads from, which change"
)
# The update policy's file, which Sync's Settings will write (the deployment spec,
# Updater): root's, or the account's that the portal runs as.
POLICY = policy.place("sync", (0, paths.ACCOUNT_ID))
# How long systemd waits for a run that it stops, in seconds, before it kills it. The
# run first ends the call it makes, which has ten seconds for that, and then undoes a
# hand-over that it has not finished. An updater that needs longer brings a unit that
# says so, and its first run by the timer only puts that in.
STOP_LIMIT = 900
UNITS = timer.units("sync", STOP_LIMIT)
# The programs of ``--check``, and every call of ``--check-host``, which asks for the
# server's zone if the update policy is the default.
LOOKS = (str(paths.CURL), str(paths.COSIGN))
HOST_CHECKS = platforms.calls(needs.NEEDS) | {platforms.ZONE_CALL}


def main(version):
    """The zipapp's entry point; return the exit status. The arguments that start this
    zipapp again, as a lock holder, name the file that this run started from."""
    launcher = (str(paths.PYTHON), "-IS", posixpath.realpath(sys.argv[0]))
    return updater.main(parts(version), sys.argv[1:], launcher)


def parts(version):
    """What the shared entry point is given, for the updater of release ``version``."""
    source = published.Releases()
    return updater.Parts(
        module=hooks.Module(
            "sync",
            paths.UPDATE_LAYOUT,
            paths.FILES,
            before.HOOKS,
            release.PRODUCT.image_field,
            limits=before.LIMITS,
            # The portal will show the status file, which has no secret.
            status_gid=paths.ACCOUNT_ID,
            programs=calls.PROGRAMS,
            holds=calls.holds,
            units=UNITS,
        ),
        releases=source,
        updater={"release": f"{state.TAG}{version}"},
        check=oneoff.check,
        modes={
            "--check": updater.Mode(
                lambda *machine: Check(*machine, version).perform(),
                CHECK_HELP,
                only_looks,
            ),
            "--check-host": updater.Mode(run_check_host, CHECK_HOST_HELP, checks_host),
        },
        pinned=release.UPDATE_PINNED,
        pin=release.pin,
        # Podman has no service that a question could start, so there is no ``runtime``.
        policy=POLICY,
    )


def run_check_host(host, supervisor):
    """``--check-host``, which makes no held call."""
    needed = (needs.NEEDS, (POLICY, paths.FILES))
    return platforms.CheckHost(
        paths.UPDATE_LAYOUT, host, supervisor, (), *needed
    ).perform()


def only_looks(call):
    """``--check``'s check of every call: curl and cosign alone."""
    oneoff.check(call)
    if program(call)[0] not in LOOKS:
        raise oneoff.Unsafe(f"{call.what}: this check runs only {', '.join(LOOKS)}")


def checks_host(call):
    """``--check-host``'s: exactly one of ``HOST_CHECKS``, and given nothing."""
    given = call.env or call.locks or call.program_fd is not None
    if given or call.argv not in HOST_CHECKS:
        raise oneoff.Unsafe(f"{call.what}: not a call that the check of a server makes")


class Check(flow.Run):
    """One run of ``--check``: it finds and verifies a release as an update by hand
    does (``published``), and asks the release's record what the engine asks it
    (``selfupdate.chosen``). It takes the release that runs to be this updater's own:
    the installer and an update put both in."""

    REFUSALS = (
        release.Refused,
        releases.Refused,
        resolve.Refused,
        hooks.NoneEligible,
        selfupdate.Failed,
        *flow.Run.REFUSALS,
    )
    # What ``published`` asks of a run: one by hand, with no mark of a failed release.
    now, timing, state = True, None, {}

    def __init__(self, host, supervisor, version):
        super().__init__(paths.UPDATE_LAYOUT, host, supervisor, ())
        self.running = hooks.Release(f"{state.TAG}{version}", version, None)
        self.releases = published.Releases()

    def output(self):
        """The update log's JSON events, as an update's are, and plain lines at the
        terminal."""
        return output.Events(
            self.host.now,
            self.log,
            {"product": "sync", "run": self.host.token()},
            terminal=self.terminal,
            errors=self.errors,
            log_name=self.layout.log_name,
            secrets=self.layout.secrets,
        )

    def go(self):
        """Look, and say what was found; return the exit status."""
        self.step = "taking the locks"
        self.held = self.locks.for_installer()
        self.rotate()
        self.releases.begin(self)
        own = self.running.tag
        self.say(
            f"This check assumes that {own} runs, which is this updater's own release."
        )
        target = self.releases.resolve(None, self.running)
        if target is self.running:
            self.say(f"No Sync release newer than {own} is published.")
            return 0
        selfupdate.chosen(own, target, None)
        self.releases.check_image(target)
        self.say(
            f"An update would hand over to the updater of {target.tag}, which then "
            "checks this server for itself. Its release record and its image "
            f"{target.image} are verified as signed by its release workflow. This "
            "check does not apply the update policy's deferral, nor pass over a "
            "release that failed on this server, which an update does."
        )
        return 0

    def cleanup_steps(self):
        """The working directory removed, and then the locks let go."""
        downloads = self.releases.downloads
        return [lambda: downloads.close(self), *super().cleanup_steps()]

    def note(self, ending):
        """What a check that did not end well changed: cosign, if it was fetched."""
        did = self.releases.downloads.did
        return f"Before this, the updater {'; and '.join(did)}." if did else ""
