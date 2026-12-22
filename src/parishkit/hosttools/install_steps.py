"""The install run's steps that change the server (host-tooling spec, The
install sequence, steps 6 to 15; #3659), which ``install.Installer`` runs
once a person has confirmed.

``Steps.perform`` runs them in order. Each is safe to repeat, and nothing
records how far a run got, so the next run goes through them all again.

``Steps.note`` is what every ending after the first change adds: what is
finished, the step it stopped at, and what to do.
"""

import uuid
from pathlib import PurePosixPath

from . import (
    distro,
    flow,
    https,
    platforms,
    questions,
    releases,
    resolve,
    selfupdate,
    statefiles,
)
from .hooks import Release
from .layout import SYSTEMCTL
from .output import shown
from .releases import tag_parts
from .supervise import Call, Interrupted, Unfinished, Unwatched, program_answer

# What is on the server. Here, since only an entry point imports ``install``.
NEW, UNFINISHED, REPAIR = "new", "unfinished", "repair"
# The saved answers' field that says a first install has begun.
MARK = "install"
# The one that lists the questions whose file was given and may not be in
# place yet (``Installer.again``).
UNPLACED = "unplaced"
AGAIN = "Then run the installer again."
# The numbers of the first and the last step, in the spec's list.
FIRST, LAST = 6, 15
# The site's check through HTTPS (HT-R-027), in seconds: how long it goes on
# trying, since a new site's first certificate may take minutes; how far
# apart; and how often it says that it still waits.
SITE_WAIT, SITE_GAP, SITE_SAID = 300.0, 10.0, 60.0
# What every product needs beside its own packages: the time zones that the
# update window is read in (P-6).
ALWAYS = "tzdata"
# ``state.json``'s fields that the core writes, beside the images'.
CORE = frozenset(("release", "version", "install_id", "updater", "failed", "turn_used"))


def timer_calls(product):
    """The two calls of systemd about ``product``'s update timer, by whole
    argument list: whether it is on, asked; and it turned on."""
    unit = f"parishkit-{product}-update.timer"
    asked = ("show", "--property=UnitFileState", "--property=ActiveState", unit)
    return (str(SYSTEMCTL), *asked), (str(SYSTEMCTL), "enable", "--now", unit)


def systemd_calls(product):
    """Every call of systemd that these steps make themselves, which a
    product's check of every call allows as they are."""
    return frozenset({*timer_calls(product), selfupdate.RELOAD})


class Steps:
    """The steps for one ``run`` (``install.Installer``), which found
    ``kind`` on the server, whose platform is ``platform``
    (``platforms.Release``), and which has the ``answers`` to ``asked``."""

    def __init__(self, run, kind, platform, asked, answers):
        self.run, self.kind, self.platform = run, kind, platform
        self.asked, self.answers = asked, answers
        self.number, self.words = None, None
        # Whether ``setup`` has placed the files that were given, and
        # whether ``state.json`` names this release now.
        self.placed = self.recorded = False
        self.downloads = resolve.Downloads(
            run.install.source, run.install.pin, "installer", questions.Refused
        )
        # The new updater taken out of the image, and the installed one's
        # identity; the saved answers without the core's two fields, and the
        # mark; and the questions that a file was given for.
        self.taken = self.updater = None
        ours = (MARK, UNPLACED)
        self.saved = {k: v for k, v in (run.saved or {}).items() if k not in ours}
        self.marked = {}
        self.given = [q for q in asked if q.file and answers[q.id].sha256 is not None]

    def perform(self):
        """Run every step; return the exit status."""
        run, product = self.run, self.run.layout.product
        steps = (
            ("saving the answers", self.save),
            ("installing the packages", self.packages),
            ("fetching the release", self.fetch),
            (f"setting {product} up", self.setup),
            (f"starting {product}", self.start),
            (f"checking {product}", self.health),
            ("installing the updater", self.install_updater),
            ("recording the installation", self.record),
            ("turning updates on", self.timer),
            ("saying what comes next", self.handoff),
        )
        run.say(
            "The checks and the questions, steps 1 to 5, are done. "
            "This can take a while, and for minutes at a time nothing new may appear "
            "here. Leave this window open until it says that it is done."
        )
        for number, (words, step) in enumerate(steps, start=FIRST):
            self.number, self.words = number, words
            run.supervisor.check()
            run.say(f"Step {number} of {LAST}: {words}.")
            step()
        return 0

    def note(self, ending):
        """What the ``ending`` of a run that changed the server adds: how far
        the installation is, the step that stopped, and what to do unless
        its own words say so; last, where the log is."""
        run, said = self.run, str(ending).lower()
        cut = isinstance(ending, (Interrupted, Unfinished, Unwatched))
        own = isinstance(ending, questions.Refused) and ending.advised
        at = f"this run stopped at step {self.number} of {LAST}, {self.words}"
        if self.recorded:
            words = [f"{run.layout.product} {run.tag} is installed, but {at}."]
            if self.number < LAST:
                words.append("Until that is done, updates may not install.")
        elif self.kind == REPAIR:
            words = [f"The repair is not finished: {at}. The data is kept."]
            if self.number > FIRST:
                words.append("The site may not work until a repair finishes.")
        else:
            words = [f"The installation is not finished: {at}."]
            words.append("Do not delete anything it has made.")
        if self.given and not self.placed:
            what = ", ".join(each.what for each in self.given)
            words.append(
                f"Keep each file you gave ({what}), and give it again in the next run."
            )
        if cut and run.half:
            words.append(run.half)
        elif cut:
            words.append("Run the installer again to finish.")
        elif not isinstance(ending, run.REFUSALS):
            words.append(run.repeated())
        elif own or "run the installer again" in said:
            pass
        elif isinstance(ending, resolve.Refused):
            words.append(
                "A network fault can look the same, so run the installer again before "
                "you report it."
            )
        elif "report it" not in said:
            words.append("Put the cause right, then run the installer again.")
        if not isinstance(run.log, flow.Unopened):
            log = run.layout.log
            words.append(f"The whole run, for whoever helps you, is in {log}.")
        return " ".join(words)

    # Steps 6 to 8.

    def save(self):
        """The first change: the answers saved, with the questions whose
        file ``setup`` is still to place. A first install's have its mark
        too: its ``id``, made once and kept from then on (HT-R-014), the
        ``release`` that goes on with it now, and the one that ``began`` it,
        which a newer installer keeps."""
        run = self.run
        if self.kind != REPAIR:
            old = run.mark() or {}
            install_id = old.get("id") or str(
                uuid.UUID(hex=run.host.token() + run.host.token(), version=4)
            )
            self.marked = {MARK: {**old, "id": install_id, **run.tags}}
            # What every hook is given from here on, as a repair's have it.
            run.state = {"install_id": install_id}
        unplaced = {UNPLACED: [each.id for each in self.given]} if self.given else {}
        run.changed = True
        try:
            self.write({**self.saved, **self.marked, **unplaced})
        except questions.Refused:
            run.changed = False  # it is raised only before anything is written
            raise

    def write(self, saved):
        """Write the saved answers' file: these answers, and ``saved``'s
        other fields."""
        run = self.run
        questions.save(run, run.install.files, self.asked, self.answers, saved)

    def packages(self):
        """The product's packages and the core's, the firewall (P-20), then
        ``runtime``, given the platform's release and the package layer; and
        a look whether each program that the product needs is there now."""
        run, install = self.run, self.run.install
        layer = distro.layer(
            self.platform, self.layer_call, run.store, run.supervisor, run.say
        )
        names = (*install.packages[self.platform.family], ALWAYS)
        if added := layer.install(dict.fromkeys(names)):
            run.say(f"Installed {', '.join(added)}.")
        layer.open_web()
        run.hook("runtime", self.answers, self.platform, layer)
        # Only now: a package may have brought what ``needs_here`` looks for.
        here = install.needs_here
        needs = here(run.store) if here else install.needs
        for needed in needs.programs:
            found = platforms.installed(run.store, run.plain_run, needed)
            if found.verdict == platforms.REFUSE:
                raise run.refused(f"{found.check}: {found.text}", AGAIN)

    def layer_call(self, call):
        """A call of the package layer: held if it changes the server, and
        within the limit of the hook that made it, if one did."""
        run = self.run
        if distro.change(call.argv) is not None:
            return run.held_call(call)
        return run.plain_run(run.within(call))

    def fetch(self):
        """This installer's own release: its record, then its image,
        verified (HT-R-017); then what it names fetched by digest by the
        product, and the updater taken out of the image proved to be the
        one the record names."""
        run, source = self.run, self.run.install.source
        report = f"Report it at {source.report}: this release cannot be installed."
        self.downloads.make(run)
        version = releases.version_of(run.tag, source.product)
        resolver = self.downloads.resolver(run, None)
        try:
            record = resolver.verified(run.tag, version)
        except releases.Refused as error:  # verified, but not usable
            raise run.refused(f"{error}.", report) from None
        missing = [name for name in source.product.paired if name not in record.paired]
        if record.updater is None:
            missing.append("updater")
        if missing:
            raise run.refused(
                f"The release record of {run.tag} does not name its "
                f"{' or '.join(missing)}.",
                report,
            )
        resolver.check_image(run.tag, version, record)
        run.target = Release(run.tag, version, record.image, record.paired, record)
        self.taken = run.hook(
            "fetch", self.answers, (record.image, *record.paired.values())
        )
        if not isinstance(self.taken, PurePosixPath):
            raise run.faulty("fetch gave no path of the updater")
        found = selfupdate.identity(run.store, run.tag, self.taken)["sha256"]
        if found != record.updater["sha256"]:
            raise run.refused(
                f"The updater in {run.tag}'s image is not the one that its release "
                f"record names (its sha256 is {found}).",
                report,
            )

    # Steps 9 to 11.

    def setup(self):
        """``setup``, whose fields go into ``state.json`` beside the core's.
        Then each file that was given is in place, and need not be given
        again."""
        run = self.run
        fields = run.hook("setup", self.answers)
        core = CORE | {run.install.image_field, *run.target.paired}
        if not isinstance(fields, dict) or core & fields.keys():
            raise run.faulty("setup gave no fields of its own for state.json")
        run.state = {**run.state, **fields}
        if self.given:
            self.write({**self.saved, **self.marked})
        self.placed = True

    def start(self):
        """``first_start``."""
        self.run.hook("first_start", self.answers)

    def health(self):
        """``health``, then the site's page: any trouble stops the run before
        the product counts as installed. The page comes second, since a
        product that is down should cost no minutes of waiting for it."""
        run = self.run
        what = f"{run.layout.product} runs, but is not healthy"
        run.refuse_for("health", run.hook("health", self.answers), what)
        self.site()
        run.record(
            "Not checked, since this installer cannot yet: the database against the "
            "release's."
        )

    def site(self):
        """The page that ``page`` names, asked for through HTTPS as the updater
        asks (``https.check``), but for longer. It only asks: a web server
        started again would ask for its certificate again, and certificate
        authorities limit how often one may.

        What it waits for, and for how long, is said first; then why it
        still waits, once a minute and not at each try."""
        run = self.run
        url = run.hook("page", self.answers)
        try:
            https.page_call("the address that page gave", url)
        except ValueError as error:
            raise run.faulty(error) from None
        run.say(
            f"Trying to open {url} from this server, for about {SITE_WAIT / 60:g} "
            "minutes at most. A new site's certificate can take minutes to come. "
            "About once a minute this says why it still waits."
        )
        now = run.supervisor.syscalls.now
        due = now()

        def waiting(why):
            nonlocal due
            if now() >= due:
                due = now() + SITE_SAID
                run.say(why)

        asked = (run.plain_run, run.supervisor, url, SITE_WAIT, SITE_GAP)
        if why := https.check(*asked, waiting):
            remedy = run.repeated()
            if https.WORDS[60] in why:  # only a certificate may still come by itself
                advice = f"{run.install.page_advice} ".lstrip()
                remedy = "A new certificate can take longer: wait ten minutes. "
                remedy += f"{advice}{AGAIN}"
            what = f"{run.layout.product} runs, but its site did not open from here."
            raise run.refused(f"{what} {why}", remedy)
        run.say(f"The site answers through HTTPS on this server: {url}.")

    # Steps 12 to 15.

    def install_updater(self):
        """The updater and its units (HT-R-028). One newer than this release
        stays, with its own units (HT-R-048, Never older), and the very same
        one is not written again."""
        run, store, offered = self.run, self.run.store, self.run.target.record.updater
        run.step = "installing the updater"
        where = selfupdate.installed_path(run.install.name)
        own = {name: offered[name] for name in ("release", "sha256")}
        named = [run.state.get("updater") or {}]
        there = selfupdate.installed_release(store, where, own, named)
        found = there and selfupdate.identity(store, there, where)
        newer = (tag_parts(there or "") or ()) > (tag_parts(own["release"]) or ())
        if newer:
            self.updater = found
            run.say(f"The updater of {there} is installed, a newer one: it stays.")
        else:
            self.updater = own
            selfupdate.sweep(store, where)
            if found != own or store.lstat(where).st_mode & 0o7777 != selfupdate.MODE:
                check = run.supervisor.check
                selfupdate.install(store, where, self.taken, own["sha256"], check)
            selfupdate.install_units(store, run.install.units)
        # Always: a run cut short may have written the units and no more.
        self.systemd("telling systemd to read the units again", selfupdate.RELOAD)

    def record(self):
        """``state.json``, by which the product is installed (HT-R-013);
        only then is the mark taken out of the saved answers."""
        run, install = self.run, self.run.install
        run.step = f"writing {install.files.state}"
        fields, _ = statefiles.succeeded(run.state, run.target, install.image_field)
        fields["updater"] = self.updater
        statefiles.write_state(run.store, install.files, fields)
        self.recorded = True
        self.write(self.saved)

    def timer(self):
        """The update timer turned on. A repair says so when it was off: a
        person who wants no updates turns them off in the update settings
        (HT-R-013)."""
        asked, on = timer_calls(self.run.install.name)
        off = False
        if self.kind == REPAIR:
            said = self.systemd("asking whether the update timer is on", asked)
            off = not {"UnitFileState=enabled", "ActiveState=active"} <= {*said.split()}
        self.systemd("turning the update timer on", on)
        if off:
            self.run.say(
                "The update timer was off, and this repair turned it on. To stop "
                "updates, turn them off in the update settings, not by the timer."
            )

    def systemd(self, what, argv):
        """Run one of ``systemd_calls``, unheld as the updater runs its own;
        return what it wrote."""
        run = self.run
        call = Call(what, argv, selfupdate.ASK, selfupdate.ASK_GRACE, env=())
        result = run.plain_run(call)
        code, words = program_answer(result, "systemctl")
        if code != 0:
            why = f"{what[0].upper()}{what[1:]} failed: {words}."
            raise run.refused(why, f"Put that right. {AGAIN}")
        return (result.output or b"").decode("utf-8", "replace")

    def handoff(self):
        """That it is done, then the product's own lines. Their failure is
        only logged, since the product is installed and runs."""
        run = self.run
        done = "repaired" if self.kind == REPAIR else "installed"
        run.say(f"{run.layout.product} {run.tag} is {done}.")
        try:
            lines = run.hook("handoff", self.answers) or ()
            if not isinstance(lines, list | tuple):
                raise TypeError("it gave no list of lines")
            for line in lines:
                run.say(shown(line, 1000))
        except (Interrupted, Unfinished, Unwatched):
            raise
        except Exception as error:
            run.say("What to do next could not be shown: see the install guide.")
            run.record(f"handoff's lines are not whole: {error}")
