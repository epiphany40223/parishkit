"""Stewardship's updater, ``parishkit-stewardship-update`` (#3216, #3526).

The shared host-tooling spec (docs/specs/host-tooling/spec.md). ``main``
gives the shared entry point (``updater.main``) Stewardship's parts
(``parts``). The arguments, the help, a usage mistake, the real machine
and the holder mode are all its, as every product's are. What it does:

- ``--now`` (#3549), run by a person on the server, updates Stewardship:
  the shared engine (``engine.Update``) with Stewardship's hooks
  (``before``, then ``change``, and ``notice`` for a run that left the
  site in trouble) and its releases (``published``). With
  ``--to`` it is to that release, else to the newest that fits. Only a
  server with the updater's ``state.json`` gets one. It skips the update
  policy, and logs what it skips.
- ``--timer`` (#3574) is the same run when the update policy says
  (``timer.Timing``, its file ``POLICY``); the timer's unit starts it.
- ``--resume [--to TAG]`` (#3577), run by a person, goes on with a change
  marked failed, to its target or the newer ``TAG``, running the host
  half again whole; ``--record-running`` records the release that runs
  (``published.Releases.named``) and, once ``before.Before.serving``
  finds the site serving as it, removes a failed change's record. Either
  first settles a change cut short that is not marked failed, as every
  run does, the timer's included (``change.Change.undo``).
- ``--check`` finds the release the updater would install, verifies it,
  and says what it would do, changing nothing but the updater's pinned
  cosign and its log ("What an update would install").
- ``--check-host`` (HT-R-036) runs every platform check on this server,
  with what Stewardship needs of it (``needs.on``), and says each
  result, changing nothing at all. It is the shared
  ``platforms.CheckHost``, under ``programs.check_host``, so it makes no
  other call. It takes no lock and writes no log, and needs nothing of
  Stewardship's own, so it works where the updater was never set up and
  where the site is stopped; a stopped Docker is refused, never asked,
  since asking would start it. Then it prints the update policy the
  timer would use (``POLICY``, #3639), which never changes its status.

- ``--check-schema`` (HT-R-042, #3591) compares the database's schema with
  the fingerprint of the release that runs, and names each difference. It
  changes nothing but what ``--check`` does, under a check of its own
  (``docker.reading``).

``--check``, as one ``flow.Run`` whose messages the update log takes as
JSON events, as an update run's (HT-R-030):

1. The intent and deployment locks (``Locks.for_installer``), so no
   other run of the updater uses the working directory or cosign at the
   same time; then the update log rotated if it is full
   (``flow.Run.rotate``, HT-R-030), as an update run does.
2. The working directory in ``/run``, made fresh, and cosign, kept if it
   hashes to this machine's pin, else downloaded; every check runs
   through its one descriptor (``published.downloads``).
3. The shared resolution (``resolve``) with Stewardship's values
   (``published.SOURCE``): its releases newer than the running one, each
   verified oldest first, the newest that fits chosen, and its image
   verified.
4. What it would install, or why nothing.

The running release is, for ``--check``, this updater's own: the updater
is installed from the release that runs, and will replace itself first
with a newer one (HT-R-049). That can differ from the release the host
runs, so ``--check`` says it assumes it. Nor does it apply the update
policy's deferral or the releases marked failed on this host (HT-R-015,
HT-R-032), and it says so.

``--check``'s exit status: 0 when it would install a release, or none
newer is published; 1 when it would not (a newer release cannot be
verified, or none newer can be installed over the running one) or
anything else stops it. ``--check-host``'s: 0 when no check refuses
(a warning does not), 1 when one does or an error stops it.
``--check-schema``'s: 0 when the two match, ``DIFFERS`` (3) when they
differ, 1 when they were not compared, whatever the reason. An update
run's are the engine's (``engine.STATUS``). Each is 128 plus the signal
when a signal ends it, and a usage mistake's the shared entry point's
(``updater.USAGE_STATUS``, 64).
"""

import posixpath
import sys

from parishkit.hosttools import (
    cosign,
    flow,
    hooks,
    output,
    platforms,
    policy,
    records,
    releases,
    resolve,
    statefiles,
    updater,
)

from . import (
    before,
    change,
    docker,
    needs,
    notice,
    paths,
    programs,
    published,
    release,
)

# ``--check``'s line in the usage.
CHECK_HELP = (
    "say what an update would install over this updater's own release, "
    "verified, or why nothing; it changes nothing but the updater's own "
    "copy of cosign and its log"
)
# ``--check-host``'s.
CHECK_HOST_HELP = (
    "check that this server has what Stewardship's updates need, say what "
    "to do about each thing it lacks, and print the update policy; it "
    "changes nothing, and cannot check the hosts Docker Hub sends image "
    "downloads from, which change"
)
# ``--check-schema``'s, and its status when the two differ: the image's own
# command's (``schema_read.DIFFERENT``), which no other end of the tool gives.
CHECK_SCHEMA_HELP = (
    "compare the database's schema with what the release that runs says it "
    "should be, and name each difference; it changes nothing but the "
    "updater's own copy of cosign and its log"
)
DIFFERS = 3
# What a difference means for the next update, after what to do about it
# (``published.REPORT_IT``); and what to do after one that did not finish.
WILL_REFUSE = (
    "While they differ, an update is refused with the site up, unless the release "
    "it installs accepts this; its last line says how to make it all the same."
)
UNFINISHED = (
    "Do not change the database yourself. Finish that update first (the "
    "deployment runbook, On a server with the updater), then run this again."
)
# Stewardship's update policy file (P-9), with its campaign hold (P-17).
# Its directory and it are root's or the account's the portal runs as, each
# whichever the other is (``policy.Place``, #3214).
POLICY = policy.place(release.PRODUCT.name, (0, paths.ACCOUNT_UID), campaigns=True)
# The timer's two units (``docker.UNITS``).
UNITS = docker.UNITS
# What the check does not do yet, said with what it would install.
NOT_YET = (
    "This check does not yet apply the update policy's deferral or the "
    "releases marked failed on this host, which an update will. Nor does it "
    "compare the database with its release, which may refuse the update: "
    "--check-schema does."
)


class Refusal(Exception):
    """The check cannot go on: the message says why."""


def main(version):
    """The zipapp's entry point; return the exit status: the shared one
    (``updater.main``) given Stewardship's parts, and the arguments that
    start this zipapp again as a lock holder: the host's own Python,
    isolated, and the file this run started from, by its one path with no
    link in it."""
    launcher = (str(paths.PYTHON), "-IS", posixpath.realpath(sys.argv[0]))
    return updater.main(parts(version), sys.argv[1:], launcher)


def module(source):
    """Stewardship's hooks, for one run, whose releases are ``source``
    (``published.Releases``)."""
    product, changes = release.PRODUCT, change.Change(source)
    asked = changes.asked(before.Before().hooks())
    return hooks.Module(
        product.name,
        paths.LAYOUT,
        paths.FILES,
        asked | changes.hooks() | changes.ending(notice.HOOKS),
        product.image_field,
        limits=before.LIMITS | change.LIMITS,
        covers={"change": change.COVERS},
        status_gid=paths.STATUS_GID,
        programs=docker.PROGRAMS,
        holds=docker.holds,
        units=UNITS,
        schema_only_reported=True,
    )


def parts(version):
    """Stewardship's parts of the shared entry point, for the updater of
    release ``version``: its hooks and its releases, for one run; its
    check of every call; its three modes, each under a check of its own that
    lets it make no update's call; and its cosign, for the self-test an
    installed updater asks of it (HT-R-049). The identity's sha256 is read
    from the zipapp that runs when a run needs it (``engine.Update``'s
    ``identity``, #3584)."""

    def run_check(host, supervisor):
        """``--check``, over the real machine the entry point built."""
        return Updater(host, supervisor, version).perform()

    def run_check_schema(host, supervisor):
        """``--check-schema``, over the same."""
        return CheckSchema(host, supervisor, version).perform()

    def run_check_host(host, supervisor):
        """``--check-host``, over the same; it makes no held call, so it
        is given no launcher."""
        updates = (POLICY, paths.FILES)
        return CheckHost(
            paths.LAYOUT, host, supervisor, (), needs.NEEDS, updates
        ).perform()

    source = published.Releases()
    return updater.Parts(
        module=module(source),
        releases=source,
        updater={"release": f"{release.TAG}{version}"},
        check=docker.check,
        modes={
            "--check": updater.Mode(run_check, CHECK_HELP, programs.check),
            "--check-host": updater.Mode(
                run_check_host, CHECK_HOST_HELP, programs.check_host
            ),
            "--check-schema": updater.Mode(
                run_check_schema, CHECK_SCHEMA_HELP, docker.reading
            ),
        },
        pinned=release.PINNED,
        pin=release.pin,
        policy=POLICY,
        runtime=needs.DOCKER,
    )


class CheckHost(platforms.CheckHost):
    """``--check-host``, of the needs fitted to this server."""

    def go(self):
        """Fit the needs, once the store is there, and run every check."""
        self.needs = needs.on(self.store)
        return super().go()


class Updater(flow.Run):
    """One run of ``--check`` (``flow.Run``): the release that runs, and
    the working directory and cosign (``published.downloads``)."""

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
        self.downloads = published.downloads(Refusal)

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
            secrets=self.layout.secrets,
        )

    def go(self):
        """``--check``: the module's steps 1 to 4; return the exit status."""
        self.step = "taking the locks"
        self.held = self.locks.for_installer()
        self.rotate()
        self.downloads.make(self)
        self.say(
            f"This check assumes Stewardship {self.running} runs: it is this "
            "updater's own release, and the check does not read the release "
            "the host runs."
        )
        resolver = self.downloads.resolver(self, self.running)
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

    def cleanup_steps(self):
        """Cleanup's steps: cosign closed and the working directory
        removed, then the locks (``flow.Run``'s)."""
        return [lambda: self.downloads.close(self), *super().cleanup_steps()]

    def note(self, ending):
        """What every failing ending adds once cosign was downloaded:
        that it was, the one change a check makes."""
        if not (did := self.downloads.did):
            return ""
        return f"Before this, the updater {'; and '.join(did)}."


class CheckSchema(Updater):
    """One run of ``--check-schema`` (HT-R-042): the release that runs, as
    stage 3 of an update names it, then its comparison
    (``published.Releases.compared``). Its calls are not held, since they
    only read: a run killed outright leaves a one-off that PostgreSQL's own
    limit ends."""

    REFUSALS = (published.Refused, *Updater.REFUSALS)

    def __init__(self, host, supervisor, version):
        """The same as ``--check``, with the releases an update asks, whose
        working directory and cosign it then uses."""
        super().__init__(host, supervisor, version)
        self.releases = published.Releases()
        self.downloads = self.releases.downloads
        self.state = None

    def go(self):
        """Compare; return the exit status."""
        self.step = "taking the locks"
        self.held = self.locks.for_installer()
        self.rotate()
        self.state = self.recorded()
        # Asking a stopped Docker anything would start it.
        if why := platforms.stopped(self.plain_run, needs.DOCKER):
            raise Refusal(f"Not compared: {why}.")
        self.releases.begin(self)
        context = hooks.Context(
            *(self.host.token(), None, None, self.state, None, self.plain_run, None),
            *(self.say, self.store, self.host.now),
        )
        running = self.running_release(context)
        self.say(
            f"Comparing the database's schema with the one {running.tag}, which "
            "runs, says it should have. This changes nothing."
        )
        ending = f"{published.REPORT_IT} {WILL_REFUSE}"
        if records.present(self.store, paths.FILES.changing):
            self.say(
                "An update of this server did not finish, so a difference may be "
                "that update's."
            )
            ending = UNFINISHED
        live = change.Change(self.releases).schema_read(context, running)
        found = self.releases.compared(running, live)
        if isinstance(found, str):
            raise Refusal(f"Not compared: {found.rstrip('.')}.")
        count, differences = found
        if not differences:
            self.say(f"The database matches {running.tag}: all {count} objects.")
            return 0
        published.name_differences(self.say, differences)
        self.say(
            f"The database differs from {running.tag}: "
            f"{published.counted(differences)}, named above. This changed nothing. "
            f"{ending}"
        )
        return DIFFERS

    def running_release(self, context):
        """The release that runs: the one ``state.json`` names, whose
        verified record must name the image ``web`` runs (HT-R-033)."""
        try:
            image = before.Before().running_release(context)
            found = self.releases.identify(image)
        except (hooks.HookFailed, published.Refused, resolve.Refused) as error:
            raise Refusal(f"Not compared: {str(error).rstrip('.')}.") from None
        if found.version:
            return found
        raise Refusal(
            f"Not compared: web runs {found.tag}, not the one of "
            f"{self.state['release']}, which state.json names."
        )

    def recorded(self):
        """``state.json``, which names the site and its release."""
        try:
            return statefiles.read_state(self.store, paths.FILES)
        except FileNotFoundError:
            why = "is missing: this server is not set up for the updater"
        except (OSError, ValueError) as error:
            why = f"cannot be used: {output.error_words(error)}"
        raise Refusal(f"Not compared: {paths.FILES.state} {why}.")
