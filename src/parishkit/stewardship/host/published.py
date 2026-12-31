"""Stewardship's published releases, as its updater finds, verifies and
fetches them (#3549).

``downloads`` gives what each of the updater's runs that asks GitHub makes
first: its working directory and its pinned cosign, open. ``Releases`` is
what the shared engine asks (``engine.Update``'s ``releases``): the
release that runs, the one to install, and that one's images with the
upgrade's host half, and the updater it names (#3582), taken out of its
own. The walk over the releases is
the shared one (``resolve``). Everything here happens with the site up,
and any failure refuses the run.
"""

import re

from parishkit.hosttools import hooks, releases, resolve
from parishkit.hosttools.output import error_words, shown
from parishkit.hosttools.supervise import Interrupted, Unfinished

from . import before, paths, release, schema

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
# How many of a schema's differences are named, a message each (HT-R-042).
NAMED = 50
# What to do about a difference: only one that nobody at the site made is a
# release's to accept or repair. The runbook has the detail. It is also kept
# in the status file, where no lines are above it.
REPORT_IT = (
    "If somebody here changed the database by hand, have them undo exactly that; "
    "if a guide's step was left half done, finish it; change nothing else in it "
    "(the deployment runbook, When the database differs from its release). Report "
    f"what nobody here made at {release.REPORT}. That page is public: look first, "
    "and leave out any name that a person at your parish made."
)
# The record's list of accepted differences, as ``Record.unread`` names it.
ACCEPTED = "upgrade.accepted_schema_differences"


class Refused(Exception):
    """The release cannot be named, verified or used: the message says
    why."""


def downloads(refused):
    """One run's working directory and cosign (``resolve.Downloads``), with
    Stewardship's values; ``refused`` is the class of the working
    directory's refusals."""
    return resolve.Downloads(SOURCE, release.pin, "updater", refused)


class Releases:
    """The engine's ``releases``, for one run (``run``, from ``begin``)."""

    def __init__(self):
        self.downloads = downloads(Refused)
        self.run = None

    def begin(self, run):
        """Make ready for the run (``downloads``)."""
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
        marked on this host (it failed, or a person went back from it),
        which only its name tries again (HT-R-032). With none of those
        left the run has nothing to install, which is no refusal: the
        updater waits as it should, and the log says for what, with the
        command that tries the marked one again only while it is published
        (*Proposed, #3646*). A mark no newer than the running release
        changes and says nothing."""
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
            said = f"{failed} is not installed by itself on this server and "
            said += "nothing newer than it is published. "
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
        (``before.fetch``). An earlier run's reports go here: the host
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
        self.run.store.remove(paths.BACK_PROGRESS)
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

    def compared(self, release_of, live, entries=(), accepted=None):
        """The database's schema (``live``, what ``change.Change.schema_read``
        returned) against the fingerprint that ``release_of`` published,
        verified for that release: how many objects it has and a sentence
        for each difference, as ``(count, differences)``; or, in words, why
        they were not compared. Those that ``entries`` accept go to the list
        ``accepted`` (``schema.differences``). Only a signal is raised, and a
        call that could not be stopped."""
        if isinstance(live, str):
            return live
        tag, version = release_of.tag, release_of.version
        try:
            resolver = self.downloads.resolver(self.run, version)
            expected = schema.document(resolver.fingerprint(tag, version), version)
            found = schema.differences(expected, live, entries, accepted)
            return schema.count(expected), found
        except (Interrupted, Unfinished):
            raise
        except ValueError as error:
            return f"{releases.FINGERPRINT} of {tag} cannot be used: {error}"
        except resolve.Refused as error:  # whole sentences, which a cut would lose
            return str(error)
        except Exception as error:
            return f"{releases.FINGERPRINT} of {tag} was not read: {error_words(error)}"

    def check_schema(self, release_of, live):
        """The comparison in an update, before and after its change: what
        the engine logs of it. Differences are named, then raised
        (``hooks.Differs``), and the engine judges them; before the change,
        those that the target's record accepts are only logged (HT-R-042).
        A comparison that could not be made never ends the run (#3591), but
        for a call that could not be stopped (``compared``)."""
        target, entries, accepted = self.run.target, [], []
        if not self.run.changed:
            listed = target.record.accepted
            entries = [each for each in listed if each["release"] == release_of.tag]
            if ACCEPTED in target.record.unread:
                self.run.say(
                    f"{target.tag}'s list of accepted differences is not in a form "
                    "this updater knows, so it accepts none."
                )
        found = self.compared(release_of, live, entries, accepted)
        if isinstance(found, str):
            why = found.rstrip(".")
            return f"not compared: {why}. This does not stop an update"
        count, differences = found
        name_differences(self.run.say, accepted)
        if differences:
            name_differences(self.run.say, differences)
            said = f"{counted(differences)}, named in the update log. {REPORT_IT}"
            raise hooks.Differs(said)
        but = f", but for {counted(accepted)} that {target.tag} accepts"
        return f"it matches ({count} objects{but if accepted else ''})"


def counted(differences):
    """How many there are, in words."""
    return f"{len(differences)} difference{'' if len(differences) == 1 else 's'}"


def name_differences(say, differences):
    """Say the first ``NAMED`` differences, a message each, and how many
    more there are."""
    for line in differences[:NAMED]:
        say(line)
    if (more := len(differences) - NAMED) > 0:
        say(f"And {more} more, not named here.")


def found(tag, version, record):
    """A verified release, as the engine and the hooks use it."""
    return hooks.Release(tag, version, record.image, record.paired, record)
