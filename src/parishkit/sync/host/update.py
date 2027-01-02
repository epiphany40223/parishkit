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
    statefiles,
    updater,
)
from parishkit.hosttools.locks import program
from parishkit.hosttools.output import error_words, shown

from . import (
    before,
    calls,
    needs,
    oneoff,
    paths,
    preflight,
    published,
    release,
    snapshot,
    state,
)

CHECK_HELP = (
    "say which release's updater an update would hand over to, verified, or why "
    "to none; it changes nothing but the updater's own copy of cosign and its log"
)
CHECK_HOST_HELP = (
    "check that this server has what Sync's updates need, say what to do about each "
    "thing that it lacks, and print the update policy; it changes nothing, and cannot "
    "check the hosts that Docker Hub sends image downloads from, which change. So "
    "far this updater can only hand over: it refuses --record-running, and --resume "
    "and --despite-schema do their work only once a newer updater has the run"
)
ONLY_HANDS_OVER = (
    "So far this updater can only hand a run over to the updater of a newer release, "
    "which then makes checks of its own."
)
# The update policy's file, which Sync's Settings will write (the deployment spec,
# Updater): root's, or the account's that the portal runs as.
POLICY = policy.place("sync", (0, paths.ACCOUNT_ID))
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
            units=needs.UNITS,
            # What the tables are after a change is only reported: the change has
            # passed its own checks by then, and nothing would go back for it.
            schema_only_reported=True,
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
    return CheckHost(paths.UPDATE_LAYOUT, host, supervisor, (), *needed).perform()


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


class CheckHost(platforms.CheckHost):
    """The shared check of the server, which then says what this updater can do."""

    def policy_lines(self):
        return [*super().policy_lines(), ONLY_HANDS_OVER]


class Check(flow.Run):
    """One run of ``--check``: it finds and verifies a release as an update by hand
    does (``published``), and asks the release's record what the engine asks it
    (``selfupdate.chosen``). The release that runs is the one of ``state.json``: after
    a hand-over whose update was then refused, it is older than this updater."""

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
        self.own = f"{state.TAG}{version}"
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
        running = self.recorded()
        said = f"{paths.STATE} says that {running.tag} runs, which this check goes by."
        if running.tag != self.own:
            said += f" This updater is the one of another release, {self.own}."
        self.say(said)
        self.fits()
        self.releases.begin(self)
        target = self.releases.resolve(None, running)
        if target is running:
            self.say(f"No Sync release newer than {running.tag} is published.")
            return 0
        if selfupdate.chosen(self.own, target, self.sha256) is None:
            raise release.Refused(
                f"An update would be refused: {target.tag} is the release to install, "
                f"and its updater is no newer than this one ({self.own}), which can "
                f"only hand over. Ask for help: {state.HELP}"
            )
        self.releases.check_image(target)
        self.say(
            f"An update would hand over to the updater of {target.tag}, which then "
            "checks this server for itself. Its release record and its image "
            f"{target.image} are verified as signed by its release workflow. This "
            "check does not look at everything that an update does: whether Sync runs "
            "or is held stopped, whether an earlier change is unfinished, whether the "
            "update policy puts updates off or has them turned off, and whether this "
            "release failed here before."
        )
        return 0

    def fits(self):
        """Refuse a database that an update could not copy, before anything else: no
        release helps until it is smaller."""
        try:
            found = snapshot.too_large(preflight.database_size(self.store))
        except preflight.Refused as refused:
            found = (refused.reason, f"Ask for help: {state.HELP}")
        if found:
            raise release.Refused(f"An update would be refused: {'. '.join(found)}")

    def recorded(self):
        """The release that ``state.json`` names. An update is refused without it."""
        try:
            tag = statefiles.read_state(self.store, paths.FILES)["release"]
        except FileNotFoundError:
            why = "is missing"
        except (OSError, ValueError) as error:
            why = f"cannot be used: {error_words(error)}"
        else:
            version = releases.version_of(tag, release.PRODUCT)
            if version is not None:
                return hooks.Release(tag, version, None)
            why = f"names {shown(tag)}, which is no release of Sync's"
        raise release.Refused(
            f"An update would be refused: {paths.STATE} {why.rstrip('.')}. "
            f"Ask for help: {state.HELP}"
        )

    def sha256(self):
        """That of the file this run started from."""
        path = selfupdate.running_file((posixpath.realpath(sys.argv[0]),))
        return selfupdate.identity(self.store, self.own, path)["sha256"]

    def cleanup_steps(self):
        """The working directory removed, and then the locks let go."""
        downloads = self.releases.downloads
        return [lambda: downloads.close(self), *super().cleanup_steps()]

    def note(self, ending):
        """What a check that did not end well changed: cosign, if it was fetched."""
        did = self.releases.downloads.did
        return f"Before this, the updater {'; and '.join(did)}." if did else ""
