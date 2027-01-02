"""Sync's published releases, as its updater finds, verifies and fetches them: the
shared engine's ``releases`` (the host-tooling spec, The updater).

The walk over the releases is the shared one (``resolve``). All of this happens while
Sync runs, and a failure refuses the run.
"""

from parishkit.hosttools import hooks, releases, resolve
from parishkit.hosttools.output import shown

from . import before, hostfiles, paths, release, state

# The engine gives the resolution 300 s in all (``hooks.SHORT``): it stops itself
# first, so that its own words say why.
RESOLVE_LIMIT = 240


class Releases:
    """The engine's ``releases``, for one run (``run``, from ``begin``)."""

    def __init__(self):
        self.downloads = resolve.Downloads(
            release.SOURCE, release.pin, "updater", release.Refused
        )
        self.run = None

    def begin(self, run):
        """Make the run's working directory, and have its cosign."""
        self.run = run
        self.downloads.make(run)
        return "ready"

    def end(self):
        """Remove what ``begin`` made."""
        self.downloads.close(self.run)

    def _resolver(self, version, limit=None):
        """The shared resolution, for a server that runs ``version``."""
        return self.downloads.resolver(self.run, version, limit)

    def identify(self, image):
        """The release that runs. An image does not say which it is, so
        ``state.json`` names it, and that release's own verified record must name the
        image. With another image the answer is no release, which the engine refuses,
        naming both."""
        tag = self.run.state["release"]
        found = _found(tag, _version(tag), self.record(tag))
        if found.image == image:
            return found
        return hooks.Release(f"another image ({image})", "", image)

    def named(self, image):
        """The release that ``image``, which runs, is, for ``--record-running``: the
        image names its version, and that release's own verified record must name the
        image. An updater that installs nothing itself refuses, as nobody then needs
        it."""
        if not before.INSTALLS:
            raise release.Refused(
                "This updater cannot record a release by what runs. Nothing was "
                f"changed. Ask for help: {state.HELP}"
            )
        what = f"reading what {image} is"
        call = self.run.held_call
        data = hostfiles.answer(call, "inspect", what, pinned=image)
        try:
            labels = hostfiles.parsed(data, what)[0]["Config"]["Labels"]
            tag = f"{state.TAG}{labels[hostfiles.VERSION_LABEL]}"
        except (LookupError, TypeError):
            raise release.Refused(f"{image} does not say its version") from None
        found = _found(tag, _version(tag), self.record(tag))
        if found.image != image:
            raise release.Refused(
                f"Sync runs {image}, which says that it is {shown(tag)}, but that "
                f"release's record names {found.image}"
            )
        return found

    def resolve(self, tag, running):
        """The release to install over ``running``: ``tag``, or for None the newest
        that fits; ``running`` itself when none is newer, or none is newer than one
        that failed here. A timer's run walks only the releases that the update policy
        lets through by their age. ``hooks.NoneEligible`` when the newer releases were
        read and verified, but none may be installed."""
        timing = self.run.timing
        if not self.run.now and timing is None:
            raise release.Refused(
                "There is no update policy for a timer's run: give it --now"
            )
        if tag == running.tag:
            return running
        resolver = self._resolver(running.version, RESOLVE_LIMIT)
        newer = self._candidates(resolver.newer(), tag, running)
        if timing is not None:
            newer = timing.aged(self.run, resolver.listed, newer, running.tag)
        if not newer:
            return running
        walked = resolver.walk(newer)
        if walked.chosen is None or tag not in (None, walked.chosen[0]):
            last, why = walked.waits or walked.passed[-1]
            raise hooks.NoneEligible(
                f"{last} cannot be installed over {running.tag}: {why}"
            )
        for passed, why in walked.passed:
            self.run.say(f"Passed over {passed}: {why}.")
        return _found(*walked.chosen)

    def _candidates(self, newer, tag, running):
        """Those of ``newer`` (newest first) that the run may walk: up to ``tag``, if a
        person names one; else those newer than a release marked in ``state.json``
        (it failed here, or a person went back from it), which only its name tries
        again. With none left, the log says for what the updater waits."""
        if tag is not None:
            tags = [each for each, _ in newer]
            if tag not in tags:
                raise release.Refused(
                    f"{shown(tag)} is no published Sync release newer than "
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
            again = "It is no longer published itself, so it cannot be tried again."
            if (failed, version) in newer:
                # No full stop, which would be copied with the tag.
                again = f"To try it again once the cause is gone: {state.UPDATE} "
                again += f"--now --to {failed}"
            self.run.say(
                f"{failed} is not installed by itself on this server, and nothing "
                f"newer is published. {again}"
            )
        return kept

    def fetch(self, target, references, updater=None):
        """Verify the target's own image, and pull ``references``, each held to its
        record. For a run that hands over that is its own alone: then take out of it
        the ``updater`` that the record names, and answer where that is. A run that
        installs the release itself has Caddy's too, and no ``updater``. A cut leaves
        images alone, which the next run uses."""
        self.check_image(target)
        run = self.run.held_call
        hostfiles.pull(run, target, release.ARCHITECTURE, references)
        if updater is None:
            return None
        return hostfiles.take(
            run, self.run.store, paths.UPDATE_WORK_DIR, target, updater=updater
        ).updater

    def check_image(self, target):
        """Verify that the release workflow signed the target's own image."""
        self._resolver(target.version).check_image(
            target.tag, target.version, target.record
        )

    def record(self, tag):
        """The verified record of the release ``tag``."""
        version = _version(tag)
        return self._resolver(version).verified(tag, version)

    def check_schema(self, release_of, live):
        """Never: ``before`` reads no schema, and Sync's releases publish none."""
        raise release.Refused("This updater compares no database")


def _version(tag):
    """The version of Sync's release ``tag``."""
    version = releases.version_of(tag, release.PRODUCT)
    if version is None:
        raise release.Refused(f"{shown(tag)} is no release of Sync's")
    return version


def _found(tag, version, record):
    """A verified release, as the engine and the hooks use it."""
    return hooks.Release(tag, version, record.image, record.paired, record)
