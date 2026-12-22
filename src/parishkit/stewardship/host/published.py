"""Stewardship's published releases, as its updater finds, verifies and
fetches them (#3549).

``Downloads`` is what each of the updater's runs that asks GitHub makes
first: its working directory and its pinned cosign, open. ``Releases`` is
what the shared engine asks (``engine.Update``'s ``releases``): the
release that runs, the one to install, and that one's images with the
upgrade's host half, and the updater it names (#3582), taken out of its
own. The walk over the releases is
the shared one (``resolve``). Everything here happens with the site up,
and any failure refuses the run.
"""

import re

from parishkit.hosttools import cosign, hooks, releases, resolve, workdir
from parishkit.hosttools.output import shown

from . import before, paths, release

# Stewardship's releases, as the shared resolution reads them.
SOURCE = resolve.Source(
    product=release.PRODUCT, pinned=release.PINNED, report=release.REPORT
)
# The engine gives the resolution 300 s in all (``hooks.SHORT``): it stops
# itself first, so that its own words say why.
RESOLVE_LIMIT = 240
# The line of the host half that numbers its contract with the updater
# (HT-R-047), the numbers this updater knows, and the most it reads of it.
CONTRACT = re.compile(rb"^progress_contract=(.*)$", re.MULTILINE)
KNOWN = ("1",)
SCRIPT_LIMIT = 4 << 20


class Refused(Exception):
    """The release cannot be named, verified or used: the message says
    why."""


class Downloads:
    """One run's working directory and cosign: ``did`` lists what fetching
    cosign changed (its directory and file, ``cosign.install``), and
    ``refused`` is the class of the working directory's refusals."""

    def __init__(self, refused):
        self.workdir = workdir.WorkDir(paths.LAYOUT, "updater", refused)
        self.cosign_fd = None
        self.did = []

    def make(self, run):
        """Make the working directory, then have cosign for this machine
        (kept, or downloaded), open it for the checks, and make its
        ``HOME`` in the working directory."""
        run.step = "making the updater's working directory"
        self.workdir.make(run.store, run.record)
        run.step = "checking cosign"
        pin = release.pin(run.host.machine())
        cosign.install(
            release.PINNED,
            pin,
            run.plain_run,
            run.store,
            run.say,
            run.record,
            self.did.append,
        )
        self.cosign_fd = cosign.kept(release.PINNED, run.store, pin[1])
        home = run.store.make_dir_at(
            self.workdir.fd, paths.COSIGN_HOME.name, 0o700, 0, 0
        )
        run.store.close(home)

    def resolver(self, run, running, limit=None):
        """The shared resolution, for a host that runs version
        ``running``."""
        return resolve.Resolver(
            SOURCE, run, self.workdir.fd, self.cosign_fd, running, limit
        )

    def close(self, run):
        """Close cosign, if it is open, and remove the working directory
        this run made, whether or not that worked."""
        fd, self.cosign_fd = self.cosign_fd, None
        try:
            if fd is not None:
                run.store.close(fd)
        finally:
            self.workdir.remove(run.store, run.say)


class Releases:
    """The engine's ``releases``, for one run (``run``, from ``begin``)."""

    def __init__(self):
        self.downloads = Downloads(Refused)
        self.run = None

    def begin(self, run):
        """Make ready for the run: ``Downloads``."""
        self.run = run
        self.downloads.make(run)
        return "ready"

    def end(self):
        """Remove what ``begin`` made."""
        self.downloads.close(self.run)

    def identify(self, image):
        """The release that runs. An image does not say which release it
        is, so ``state.json`` names it, and that release's own verified
        record must name the image. With another image there the answer is
        no release, which the engine refuses naming both (HT-R-033)."""
        tag = self.run.state["release"]
        version = releases.version_of(tag, release.PRODUCT)
        if version is None:
            raise Refused(f"state.json names {shown(tag)}, no release of Stewardship's")
        record = self.downloads.resolver(self.run, version).verified(tag, version)
        if record.image != image:
            return hooks.Release(f"another image ({image})", "", image)
        return found(tag, version, record)

    def named(self, image):
        """The release that runs, for ``--record-running`` (HT-R-033,
        *Proposed, #3577*), named by what its image says it is, since
        ``state.json`` may name another (after the scripted rollback, say):
        that release's own verified record must name the image, and the
        image's signature and attestations must verify (HT-R-017), so only
        a genuine release is recorded."""
        version = before.version_of(self.run.held_call, image)
        tag = f"{release.TAG}{version}"
        resolver = self.downloads.resolver(self.run, version)
        record = resolver.verified(tag, version)
        if record.image != image:
            raise Refused(
                f"the running image says it is {tag}, whose verified record names "
                f"another image ({shown(record.image)})"
            )
        resolver.check_image(tag, version, record)
        return found(tag, version, record)

    def resolve(self, tag, running):
        """The release to install over ``running``: ``tag``, or for None
        the newest that fits; ``running`` itself when nothing is newer,
        or nothing newer than one that failed here (``candidates``). A
        run with the update policy (``timer.Timing``) walks only the
        releases old enough (``aged``, P-4), the timer's deferred when
        none is; one without it is a person's alone, since nothing would
        say when the timer's may. ``hooks.NoneEligible`` (*Proposed,
        #3642*) when GitHub's list was read, and every record the walk
        needed was verified, but none may be installed; ``Refused`` for a
        tag that is not in the list."""
        timing = self.run.timing
        if not self.run.now and timing is None:
            raise Refused("there is no update policy for a timer's run: give it --now")
        if tag == running.tag:
            return running
        resolver = self.downloads.resolver(self.run, running.version, RESOLVE_LIMIT)
        newer = self.candidates(resolver.newer(), tag, running)
        if timing is not None:
            newer = timing.aged(self.run, resolver.listed, newer, running.tag)
        if not newer:
            return running
        walked = resolver.walk(newer)
        if walked.chosen is None or tag not in (None, walked.chosen[0]):
            waits = [walked.waits] if walked.waits else []
            last, why = (waits or walked.passed)[-1]
            raise hooks.NoneEligible(
                f"{last} cannot be installed over {running.tag}: {why}"
            )
        for passed, why in walked.passed:
            self.run.say(f"Passed over {passed}: {why}.")
        return found(*walked.chosen)

    def candidates(self, newer, tag, running):
        """Those of ``newer`` (newest first) the run may walk: up to
        ``tag`` when a person names one; else those newer than a release
        that failed on this host, which only its name tries again
        (HT-R-032). With none of those left the run has nothing to
        install, which is no refusal: the updater waits as it should, and
        the log says for what, with the command that tries the failed one
        again only while it is published (*Proposed, #3646*). A mark no
        newer than the running release changes and says nothing."""
        if tag is not None:
            tags = [each for each, _ in newer]
            if tag not in tags:
                raise Refused(
                    f"{shown(tag)} is no published Stewardship release newer than "
                    f"{running.tag}"
                )
            return newer[tags.index(tag) :]
        failed = self.run.state.get("failed", {}).get("release", "")
        version = releases.version_of(failed, release.PRODUCT)
        if version is None:
            return newer
        last = releases.parts(version)
        kept = [each for each in newer if releases.parts(each[1]) > last]
        if not kept and last > releases.parts(running.version):
            said = f"{failed} failed on this server and nothing newer than it is "
            said += "published. "
            if (failed, version) in newer:
                # No full stop: it would be copied with the tag.
                said += "To try it again once the cause is gone: sudo "
                said += f"parishkit-stewardship-update --now --to {failed}"
            else:
                said += "It is no longer published itself, so it cannot be tried again."
            self.run.say(said)
        return kept

    def fetch(self, target, references, updater=None):
        """Verify the target's own image, pull it and the images its
        verified record names by digest, and take its host half out of
        it, which must speak a contract this updater knows (HT-R-047)
        (``before.fetch``). An earlier run's report goes here: the host
        half makes its own new. Given the ``updater`` the record names,
        for a run that updates itself first (HT-R-048, #3584), only that
        is taken out (``before.fetch_updater``), and where it is returned:
        the new updater fetches the rest itself."""
        self.downloads.resolver(self.run, target.version).check_image(
            target.tag, target.version, target.record
        )
        if updater is not None:
            return before.fetch_updater(self.run.held_call, target, references, updater)
        self.run.store.remove(paths.PROGRESS)
        script = before.fetch(self.run.held_call, target, references)
        numbers = CONTRACT.findall(self.run.store.read(script, SCRIPT_LIMIT))
        said = [number.decode("ascii", "replace") for number in numbers]
        if len(said) != 1 or said[0] not in KNOWN:
            named = f"contract {shown(', '.join(said))}" if said else "no contract"
            # A newer release's own updater runs it (HT-R-048), so only a
            # release no newer than this updater gets here: one published
            # wrongly. The engine shows at most 200 characters of it.
            raise Refused(
                f"{target.tag}'s host half speaks {named}, which this updater does "
                "not know: it needs a newer updater (the deployment runbook, On a "
                "server with the updater)"
            )
        return None

    def record(self, tag):
        """The verified record of Stewardship's release ``tag``, for
        ``--install-self`` (HT-R-052), which installs only the updater it
        names."""
        version = releases.version_of(tag, release.PRODUCT)
        if version is None:
            raise Refused(f"{shown(tag)} is no release of Stewardship's")
        return self.downloads.resolver(self.run, version).verified(tag, version)

    def check_schema(self, release_of, fingerprint):
        """No comparison yet (HT-R-042, HT-R-043): the log says so."""
        return "not compared, since this updater cannot yet"


def found(tag, version, record):
    """A verified release, as the engine and the hooks use it."""
    return hooks.Release(tag, version, record.image, record.paired, record)
