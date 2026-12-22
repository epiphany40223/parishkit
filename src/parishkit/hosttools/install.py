"""The shared install run (host-tooling spec, The install sequence): steps 1
to 5, up to the confirmation (#3656), what a product's installer supplies,
and the tool's entry point. ``install_steps`` has the steps that change the
server (#3659).

This module knows no product: ``main`` is given an ``Install``, what a
product's installer supplies (Stewardship's ``installer``, #3685), and the
release that installer installs. ``Installer.changed`` is set just before the
first change: until then every ending that is no success says that nothing
was changed, and from then on none does.

**The mark.** A first install's answers are saved, before its first change,
with an ``install`` field, ``{"id": ..., "began": ..., "release": ...}``: the
install ID, the release that began it and the one that goes on with it. It
is taken out once ``state.json`` is written, and a repair never writes it.
So ``install`` without ``state.json`` is a first install that did not
finish; with ``state.json`` the product is installed, whatever the field
says.

**Held calls.** A call that changes the server runs under a lock holder,
which keeps the deployment and server-wide locks if this run is killed.
``accepts`` says which calls those are, and the holder mode runs no other.

**Hooks.** ``HOOKS`` is the installer's own table, apart from
``hooks.HOOKS``: a row there would make every product's update module
faulty until it had an install hook. The spec's Hooks section is their
contract. Each is called with a ``hooks.Context``, whose ``record`` holds
two tags, ``began`` and ``release`` (this installer's); ``kind`` is ``NEW``,
``UNFINISHED`` or ``REPAIR``. After the context come:

- ``host_checks(context, kind)``: a list of reasons to refuse, as
  ``health``'s is: each a text, or a ``HookFailed`` with its own ``advice``;
- ``questions(context, kind, saved)``: a pair, the ``questions.Question``s,
  and None or a function that makes the summary of the ``Answer``s by id;
- ``running_release(context)``: the running image by digest, or None;
- ``runtime(context, answers, platform, layer)``, with the platform's
  ``platforms.Release`` and a ``distro.Layer``;
- ``fetch(context, answers, references)``: where it put the updater;
- ``setup(context, answers)``: the product's fields for ``state.json``;
- ``first_start(context, answers)``;
- ``health(context, answers)``: a list of reasons it is not healthy;
- ``page(context, answers)``: the address of a page of the site that answers
  200 whenever the site is well (HT-R-027);
- ``handoff(context, answers)``: a list of lines to say at the end.
"""

import math
import posixpath
from dataclasses import dataclass, field, replace

from . import (
    cosign,
    distro,
    entry,
    flow,
    locks,
    platforms,
    questions,
    records,
    releases,
    resolve,
    selfupdate,
    statefiles,
)
from .durable import Untrusted
from .hooks import (
    FAILED,
    LOGGED,
    REFUSED,
    SHORT,
    Context,
    Hook,
    HookFailed,
    copied,
    held_problems,
    hook_problems,
)
from .hooks import accepts as holds_call
from .install_steps import (
    AGAIN,
    ALWAYS,
    MARK,
    NEW,
    REPAIR,
    UNFINISHED,
    UNPLACED,
    Steps,
)
from .layout import ROOT, SERVER_LOCK, UNIT_DIR
from .locks import SERVER_WAIT
from .output import Events, Output, error_words, shown
from .questions import UNCHANGED
from .releases import tag_parts
from .supervise import Interrupted, Unfinished, Unwatched

# A usage mistake's status, the update tool's (EX_USAGE).
USAGE_STATUS = 64
# The status of a run that stopped after its first change.
STOPPED_STATUS = 2
HELP = ("-h", "--help")
# The most characters of a hook's own reason, which ends with what to do.
REASON = 1000
# What a failure of each product function means, for whoever reads it.
MEANS = {
    "host_checks": "This server could not be checked",
    "questions": "The questions could not be prepared",
    "running_release": "What runs on this server could not be found out",
    "summary": "The summary could not be made",
    "runtime": "The container runtime could not be made ready",
    "fetch": "The release's images could not be fetched",
    "setup": "The product could not be set up",
    "first_start": "The product could not be started",
    "health": "Whether the product is healthy could not be found out",
    "page": "The address of the site's page could not be found out",
    "handoff": "What comes next could not be said",
}

HOOKS = {
    hook.name: hook
    for hook in (
        Hook("host_checks", False, REFUSED, False),
        Hook("questions", False, REFUSED, False),
        Hook("running_release", False, REFUSED, False),
        Hook("runtime", True, FAILED, True),
        Hook("fetch", True, FAILED, False),
        Hook("setup", True, FAILED, False),
        Hook("first_start", True, FAILED, False),
        Hook("health", False, FAILED, False),
        Hook("page", False, FAILED, False),
        Hook("handoff", False, LOGGED, True),
    )
}


@dataclass(frozen=True)
class Install:
    """A product's part of its installer: ``name``, its machine name
    (HT-R-018's ``PRODUCT``); the installer's ``layout``, with the install
    log; its state ``files``; its ``needs`` (``platforms.Needs``), of which
    only the platform's are checked before the packages are there, and
    ``needs_here``, if what it needs depends on the server: given the store
    once the packages are there, it returns the needs whose programs are
    then checked;
    ``image_field``, the ``state.json`` field naming its own image; the
    ``packages`` it needs, by distribution family, and those that its
    ``runtime`` hook installs from an ``own_source``; its ``hooks`` by name;
    its releases (``source``, a ``resolve.Source`` over the installer's own
    working directory) and ``pin``, which gives a machine's cosign
    (``resolve.Downloads``); its updater's ``units`` (``timer.units``); the
    limit in seconds of each hook that changes the server; what those
    hooks run held, the package layer's calls aside: ``programs`` and
    ``holds``, as a ``hooks.Module``'s; and ``page_advice``, whole sentences
    on what to look at when the site's certificate does not come."""

    name: str
    layout: object
    files: object
    needs: object
    image_field: str
    packages: dict
    hooks: dict
    source: object
    pin: object
    units: dict
    limits: dict = field(default_factory=dict)
    programs: tuple = ()
    holds: object = None
    own_source: tuple = ()
    page_advice: str = ""
    needs_here: object = None

    @property
    def tool(self):
        """The installer's name."""
        return f"parishkit-{self.name}-install"

    @property
    def updater(self):
        """The command that runs the product's updater."""
        return f"sudo parishkit-{self.name}-update"

    @property
    def platform(self):
        """The needs without the product's programs, which the installer
        installs, and its endpoints: so the checks contact no server. They
        still check the clock, which certificates and signatures need."""
        return replace(self.needs, programs=(), endpoints=())


def defects(install):
    """What is wrong with a product's ``Install`` (HT-R-039), sorted: its
    hooks and limits (``hooks.hook_problems``), needs of another product, or
    packages missing for a family it supports. An installer checks its own as
    it starts, and each product's CI is to check its registered one."""
    found = hook_problems(HOOKS, install.hooks, install.limits)
    found += held_problems(install)
    if install.needs.product != install.name:
        found.append(f"its needs are {install.needs.product}'s")
    if install.source.product.name != install.name:
        found.append(f"its releases are {install.source.product.name}'s")
    if install.source.pinned.layout != install.layout:
        found.append("its cosign is not in the installer's own layout")
    if set(install.units) != set(unit_names(install.name)):
        found.append("its units are not its updater's two")
    if not isinstance(install.page_advice, str):
        found.append("its page_advice is not text")
    families = {release.family for release in install.needs.releases}
    named = {f"for the {each} family": install.packages.get(each) for each in families}
    if install.own_source:
        named["from its own source"] = install.own_source
    for which, names in named.items():
        try:
            distro.packages(names or ())
        except ValueError as error:
            found.append(f"its packages {which}: {error}")
    return sorted(found)


def unit_names(product):
    """The file names of ``product``'s updater's two units."""
    name = selfupdate.installed_path(product).name
    return tuple(f"{name}.{kind}" for kind in ("service", "timer"))


def accepts(install, argv, store):
    """Whether ``argv`` is a call that the product's installer runs held: a
    change of the package layer (``distro.change``) that installs only the
    product's packages, any of them, and the core's, or one the product's
    own ``holds`` accepts. The run asks before each held call, and its holder again."""
    added = distro.change(argv) if argv else None
    if added is not None:
        ours = {ALWAYS}.union(*install.packages.values(), install.own_source)
        if ours.issuperset(added):
            return True
    return holds_call(install, argv, store)


def holder_mode(install):
    """The installer's holder mode (``entry.holding``)."""
    return entry.holding(
        install.tool,
        install.layout,
        lambda *call: accepts(install, *call),
        (*distro.PROGRAMS, *install.programs),
        USAGE_STATUS,
    )


def main(install, release, arguments, launcher, check):
    """The installer of ``release`` over the real machine, with
    ``arguments`` (its own, after its name); return the exit status.
    ``launcher`` is the argument list that starts it again, as its lock
    holder, and ``check`` the product's check of every call."""
    entry.start()
    if arguments[:1] == [locks.HOLD]:
        return entry.holder(arguments, holder_mode(install), check)
    host, supervisor = entry.machine(check, install.layout.held_programs)
    return run(install, release, arguments, launcher, host, supervisor)


def usage(install, release):
    """The installer's usage, naming the release it installs."""
    name = install.tool
    return "\n".join(
        [
            f"usage: {name} [--yes] [--answers FILE]",
            f"       {name} --check-host",
            f"       {name} -h | --help",
            f"Installs {install.layout.product} {release} on this server, or "
            "repairs it. It asks what it needs, and changes nothing before you "
            "confirm.",
            "  --yes           go on without asking anything",
            "  --answers FILE  take answers from FILE, given by its whole path",
            "  --check-host    only check that this server can be used, and "
            "change nothing",
            "  -h, --help      show this help",
        ]
    )


def options(arguments):
    """Read the arguments (help aside): ``(check_host, yes, answers)``, the
    last the path ``--answers`` gives or None. Anything else is a
    ``ValueError`` saying which."""
    if arguments == ["--check-host"]:
        return True, False, None
    yes, answers, rest = False, None, list(arguments)
    while rest:
        argument = rest.pop(0)
        if argument == "--check-host":
            raise ValueError("--check-host takes no other argument")
        if argument == "--yes" and not yes:
            yes = True
        elif argument == "--answers" and answers is None:
            if not rest or not rest[0] or rest[0].startswith("-"):
                raise ValueError("--answers needs a file after it")
            answers = rest.pop(0)
        else:
            raise ValueError(f"{shown(argument)} is not an argument it takes here")
    return False, yes, answers


def trusted(store, file):
    """The whole path of the installer's own ``file``, as Python was given
    it, and the file open, once it is proved one that only root can change
    (``Durable.open_trusted_file``: no link at it or on the way);
    ``Untrusted`` or ``OSError`` otherwise. A ``..`` is refused, since a link
    before one leads elsewhere than its text says."""
    if not file or ".." in file.split(str(ROOT)):
        raise Untrusted(file, file, "is not a plain path to a file")
    path = ROOT / posixpath.abspath(file)
    if path == ROOT:
        raise Untrusted(path, path, "is not a file")
    return path, store.open_trusted_file(path)


def run(install, release, arguments, launcher, host, supervisor, **streams):
    """Run the installer of ``release`` (its tag) with ``arguments``, over
    ``host`` and a supervisor not yet prepared; return the exit status.
    ``launcher`` is the argument list that starts the installer again, its
    own file last. ``streams`` are a test's ``terminal`` and ``errors``."""
    out = Output(None, secrets=install.layout.secrets, **streams)
    if len(arguments) == 1 and arguments[0] in HELP:
        out.say(usage(install, release))
        return 0
    try:
        check_host, yes, answers = options(arguments)
    except ValueError as error:
        out.error(f"{install.tool}: {error}.\n{usage(install, release)}")
        return USAGE_STATUS
    store = host.durable()
    try:
        path, own = trusted(store, launcher[-1])
    except (Untrusted, OSError) as error:
        why = f"{shown(launcher[-1])} cannot be read ({error_words(error)})"
        if isinstance(error, Untrusted):
            why = f"{shown(error.component)} {error.why}"
        out.say(
            f"The installer refuses to run from {shown(launcher[-1])}: {why}. Root "
            "starts this file again while it runs, so only root may be able to "
            f"change it. {UNCHANGED} Put that right, or download the installer "
            "again into root's own directory, check it as the install guide says, "
            "and run that copy."
        )
        return 1
    launcher = (*launcher[:-1], str(path))
    if check_host:
        check = CheckHost(install, release, own, host, supervisor, launcher, **streams)
        return check.perform()
    installer = Installer(install, release, own, host, supervisor, launcher, **streams)
    return installer.perform(answers, yes)


def installed(store, files):
    """Whether the product seems installed, for the platform checks: they
    come before the locks and the state directory's proof, so this only
    picks what an ended release means (HT-R-005)."""
    return records.present(store, files.state)


def unchanged(ending):
    """What an ending that does not say so itself adds."""
    said = "nothing was changed." in str(ending).lower()
    return "" if said else UNCHANGED


class Installer(flow.Run):
    """One run of an installer (``flow.Run``); ``own`` is its own file,
    held open."""

    REFUSALS = (*flow.Run.REFUSALS, questions.Refused, distro.Refused)
    REFUSALS += (cosign.Refused, releases.Refused, resolve.Refused, selfupdate.Failed)

    def __init__(self, install, release, own, *machine, **streams):
        super().__init__(install.layout, *machine, **streams)
        # Not ``release``, which is ``flow.Run``'s: it lets the locks go.
        self.install, self.tag, self.own = install, release, own
        self.run_id = self.host.token()
        # ``state.json``'s fields and the whole saved answers, once read
        # (None without the file), and whether the server was changed.
        self.state, self.saved, self.changed = None, None, False
        # The releases that began this installation and go on with it now;
        # the verified one; and the steps that change the server.
        self.tags = {"began": release, "release": release}
        self.target = self.steps = None
        # The limit of the hook that runs, and when it ends; and what to do
        # if the package call that runs is stopped.
        self.limit, self.ends, self.half = SHORT, math.inf, ""

    def perform(self, *arguments):
        """``flow.Run.perform``; a run stopped after its first change ends
        with a status of its own, but a signal's stays."""
        status = super().perform(*arguments)
        return STOPPED_STATUS if status == 1 and self.changed else status

    def output(self):
        """The install log's JSON events (HT-R-030)."""
        return Events(
            self.host.now,
            self.log,
            {"product": self.install.name, "run": self.run_id, "to": self.tag},
            terminal=self.terminal,
            errors=self.errors,
            log_name=self.layout.log_name,
            secrets=self.layout.secrets,
        )

    def note(self, ending):
        """That nothing was changed, while that is so; then how far the run
        got and what to do (``Steps.note``)."""
        return self.steps.note(ending) if self.changed else unchanged(ending)

    def failed(self, text, ending):
        """``flow.Run.failed``; a shared module's or a product's refusal may
        say that nothing was changed, which is taken out once something was."""
        if self.changed:
            text = text.replace(f"{UNCHANGED} ", "").replace(UNCHANGED, "").strip()
        super().failed(text, ending)

    def holder_keeps(self):
        """A held call's holder keeps the deployment and server-wide locks,
        as the updater's does: never the intent lock."""
        server, _, deployment = self.held
        return deployment, server

    def cleanup_steps(self):
        """Its own file closed, the working directory removed, then the
        locks."""
        steps = [lambda: self.store.close(self.own)]
        if self.steps is not None:
            steps.append(lambda: self.steps.downloads.close(self))
        return [*steps, *super().cleanup_steps()]

    def refused(self, why, remedy, gap=" "):
        """A refusal: why, that nothing was changed while that is so, and
        what to do."""
        kept = "" if self.changed else f"{UNCHANGED} "
        return questions.Refused(f"{why}{gap}{kept}{remedy}")

    def advised(self, why, advice, gap=" "):
        """The refusal of a product's own reason: with its own ``advice``, if
        it gave any, else to put that right and run the installer again.
        ``Steps.note`` adds no advice to a product's own."""
        refusal = self.refused(why, advice or f"Put that right. {AGAIN}", gap)
        refusal.advised = bool(advice)
        return refusal

    def faulty(self, why):
        """The refusal of an installer that is itself wrong."""
        remedy = "Report it: nothing on this server can put it right."
        return self.refused(f"This installer is faulty ({why}).", remedy)

    def repeated(self):
        """What to do about a failure nobody foresaw."""
        return (
            "If you can see the cause (a full disk, for example), put it right. "
            f"{AGAIN} If the same happens, report it at {self.install.source.report}."
        )

    def go(self, answers_file, yes):
        """The spec's steps 2 to 5, then the rest (``Steps``); return the
        exit status."""
        wrong = defects(self.install)
        if self.version(self.tag) is None:
            wrong.append(f"{shown(self.tag)} is no release of {self.install.name}'s")
        if wrong:
            raise self.faulty("; ".join(wrong))
        before = installed(self.store, self.install.files)
        if not self.platform(before):
            return 1
        self.take_locks()
        self.rotate()
        kind = self.look()
        if before and self.state is None:
            # The platform was judged as an installed server's.
            raise self.refused(
                f"{self.install.files.state} went away while this run waited.",
                f"Find out what removed it. {AGAIN}",
            )
        if kind == REPAIR:
            self.check_running()
        self.check_server(kind)
        asked, summary = self.asked(kind)
        supplied = None
        if answers_file is not None:
            supplied = questions.given(self.store, answers_file, asked)
        answers = questions.collect(self, asked, supplied, not yes)
        said = self.summary(kind, asked, answers, summary)
        questions.confirm(self, said, "Go on?", yes)
        file = selfupdate.running_file(self.launcher)
        if not selfupdate.still_there(self.store, self.own, file):
            # Each held call would start whatever is there now.
            raise self.refused(
                f"{file} is no longer the file this run was started from.",
                "Run the installer again.",
            )
        needs = self.install.needs
        _, platform = platforms.distribution(self.store, needs.releases)
        self.steps = Steps(self, kind, platform, asked, answers)
        return self.steps.perform()

    def platform(self, here):
        """Make the platform's checks and say each result; return whether
        every one passed. ``here`` is whether the product is installed."""
        self.step = "checking the platform"
        needs, host = self.install.platform, self.host
        found = platforms.findings(
            self.store, self.plain_run, host.now(), host.machine(), needs, here
        )
        lines, status = platforms.report(found, needs.releases, "check of the system")
        for line in lines:
            self.say(line)
        return status == 0

    def take_locks(self):
        """Take the server-wide lock, waiting briefly, then the product's
        (``Locks.for_installer``), all for the whole run (HT-R-018)."""
        self.step = "taking the locks"
        server = self.locks.take_within(SERVER_LOCK, True, SERVER_WAIT)
        if server is None:
            raise self.refused(
                "Another install, update or recovery tool is changing this "
                "server; one runs at a time.",
                "Wait until it has finished, then run the installer again. To see "
                f"what it is: sudo fuser -v {SERVER_LOCK}",
            )
        self.held = (server,)
        self.held += self.locks.for_installer()

    def look(self):
        """What is on the server, from the product's state directory
        (HT-R-013): the kind, with ``self.state`` and ``self.saved`` read; or
        a refusal of anything this installer may not go on from. The
        directory is proved root's alone first (``questions.load``), and a
        file that cannot be used is never read as missing."""
        self.step = "reading what is installed"
        files, updater = self.install.files, self.install.updater
        self.saved = questions.load(self.store, files)
        self.state = self.load(statefiles.read_state, files.state)
        changing = self.load(statefiles.read_changing, files.changing)
        if self.state is None:
            return self.unrecorded()
        release = self.state["release"]
        if changing is not None and changing["failed"]:
            raise self.refused(
                f"{files.changing} records a change to "
                f"{shown(changing['to_release'])} that failed.",
                f"Go on with it: {updater} --resume. Or, once a person has put the "
                f"site right by other means: {updater} --record-running. {AGAIN}",
            )
        if changing is not None or records.present(self.store, files.handoff):
            path = files.changing if changing is not None else files.handoff
            # ``--to`` the installed release: ``--now`` alone would go on to
            # a newer one, which this installer could not repair.
            raise self.refused(
                f"{path} records an update that was cut short.",
                "The updater settles it, or says what to do: "
                f"{updater} --now --to {shown(release)}. {AGAIN}",
            )
        if self.saved is None:
            raise self.refused(
                f"{files.state} says that {self.layout.product} is installed, but "
                f"{files.answers} is not there. Either this installer did not make "
                "the installation, or the file was moved or lost.",
                "If there is a copy, put it back, then run the installer again. "
                "Otherwise this installer cannot repair this server; the site and "
                "its updates go on as before.",
            )
        newer = self.newer_than(release, files.state)
        if newer > 0:
            raise self.refused(
                f"{release} is installed, and this installer's {self.tag} is newer.",
                # A run that stopped may have left the update timer off, which
                # a repair turns on.
                f"Update with: {updater} --now --to {self.tag}. Then run this "
                "installer again.",
            )
        if newer < 0:
            raise self.refused(
                f"{release} is installed, and this installer's {self.tag} is "
                "older: it cannot run on what the newer one left.",
                f"To repair this server, run the installer of {release}.",
            )
        return REPAIR

    def unrecorded(self):
        """``NEW`` or ``UNFINISHED``, there being no ``state.json``; a
        refusal if that was lost. The updater's own two records say so
        always. Its other files, and saved answers, do only without the
        mark: a first install puts them there before ``state.json``."""
        files, mark = self.install.files, self.mark()
        traces = [files.changing, files.handoff]
        if mark is None:
            program = selfupdate.installed_path(self.install.name)
            units = (UNIT_DIR / name for name in unit_names(self.install.name))
            traces += [files.answers, files.policy, files.status, files.notice]
            traces += [program, *units]
        if left := [str(path) for path in traces if records.present(self.store, path)]:
            raise self.refused(
                f"{files.state} is missing, but what only an installed server has "
                f"is here: {', '.join(left)}.",
                "Do not remove it, unless the installation here was removed on "
                f"purpose. Put {files.state} back from a copy, or ask for help. "
                f"{AGAIN}",
            )
        if mark is None:
            return NEW
        if self.newer_than(mark["release"], files.answers) < 0:
            raise self.refused(
                f"An installation of {mark['release']} did not finish here, and "
                f"this installer's {self.tag} is older.",
                f"Run the installer of {mark['release']} or of a newer release.",
            )
        self.tags["began"] = mark["began"]
        return UNFINISHED

    def load(self, reader, path):
        """A state file as ``reader`` reads it, or None if it is missing."""
        try:
            return reader(self.store, self.install.files)
        except FileNotFoundError:
            return None
        except ValueError as error:
            raise self.unusable(path, error) from None

    def unusable(self, path, why):
        """The refusal of a record that is there but cannot be used."""
        return self.refused(
            f"{path} cannot be used: {why}.",
            "It says what is on this server, so do not remove it: put it right, or "
            f"put it back from a copy. {AGAIN}",
        )

    def mark(self):
        """The saved answers' mark that a first install began, or None."""
        if self.saved is None or MARK not in self.saved:
            return None
        mark = self.saved[MARK]
        if not isinstance(mark, dict) or not all(
            isinstance(mark.get(name), str) and mark[name]
            for name in ("id", "began", "release")
        ):
            why = f"its {MARK} does not hold an id and the two releases"
            raise self.unusable(self.install.files.answers, why)
        return mark

    def version(self, tag):
        """The version in a release ``tag`` of this product's, as numbers;
        None for any other text."""
        parts = tag_parts(tag)
        whole = parts and f"{self.install.name}-v{'.'.join(map(str, parts))}"
        return parts if tag == whole else None

    def newer_than(self, tag, path):
        """1 if this installer's release is newer than ``tag``, -1 if it is
        older, 0 if they are the same. Refused for a ``tag``, which ``path``
        names, that is no release of this product's."""
        ours, theirs = self.version(self.tag), self.version(tag)
        if theirs is None:
            why = f"it names {shown(tag)}, which is no release of {self.install.name}'s"
            raise self.unusable(path, why)
        return (ours > theirs) - (ours < theirs)

    def check_running(self):
        """Refuse a repair while another image runs than ``state.json``
        names (HT-R-033); one with nothing running goes on."""
        image = self.hook("running_release")
        named = self.state.get(self.install.image_field)
        if image is not None and image != named:
            raise self.refused(
                f"{self.install.files.state} names {shown(named or 'no image')}, but "
                f"{shown(image)} runs.",
                "Record the one that runs: "
                f"{self.install.updater} --record-running. {AGAIN}",
            )

    def check_server(self, kind):
        """Refuse what the product's ``host_checks`` finds."""
        reasons = self.hook("host_checks", kind)
        self.refuse_for("host_checks", reasons, "This server cannot be used as it is")

    def refuse_for(self, name, reasons, what):
        """Refuse, saying ``what``, for all of the ``reasons`` that the hook
        ``name`` gave at once, if any; anything but a list of them is no
        answer. If one has its own advice, the last line only points to it."""
        if not isinstance(reasons, list | tuple):
            raise self.faulty(f"{name} gave no list of reasons")
        if reasons:
            listed = "\n".join(f"- {shown(each, REASON)}" for each in reasons)
            own = any(isinstance(each, HookFailed) and each.advice for each in reasons)
            advice = "Do only what this list says." if own else ""
            raise self.advised(f"{what}:\n{listed}", advice, gap="\n")

    def asked(self, kind):
        """The product's questions, given a copy of the saved answers, and
        its function that makes their summary, or None."""
        given = self.hook("questions", kind, copied(self.saved))
        if isinstance(given, tuple) and len(given) == 2:
            asked, summary = given
            if (
                isinstance(asked, list | tuple)
                and all(isinstance(each, questions.Question) for each in asked)
                and (summary is None or callable(summary))
            ):
                return [self.again(each) for each in asked], summary
        raise self.faulty("questions gave no questions with their summary")

    def again(self, question):
        """``question``; but without the file in place if an earlier run was
        given another (``UNPLACED``), which must then be given again: else
        this run would keep the old one and call the server repaired."""
        unplaced = question.id in (self.saved or {}).get(UNPLACED, ())
        if not unplaced or question.in_place is None or question.fixed is not None:
            return question
        self.say(
            f"The file that an earlier run was given for {question.what} may not be "
            "in place, so it must be given again. To keep the file that is there "
            "now, give a copy of it."
        )
        missing = "Give the file again, or a copy of the one in place."
        return replace(question, in_place=None, missing=missing)

    def summary(self, kind, asked, answers, product):
        """What the run will do, then each answer it will use: as the
        ``product``'s function says them, which may warn of two that do not
        fit together, or else each by its name."""
        what = f"{self.layout.product} {self.tag}"
        first = {
            NEW: f"{what} will be installed on this server.",
            UNFINISHED: f"{what} will be installed on this server, going on from "
            "an installation that did not finish.",
            REPAIR: f"{what} is installed on this server and will be repaired. "
            "Its data is kept.",
        }[kind]
        if product is None:
            lines = [f"- {each.what}: {answers[each.id].shown}" for each in asked]
            return "\n".join([first, *lines])
        said = self.called("summary", product, answers)
        if not isinstance(said, str):
            raise self.faulty("its summary is no text")
        return f"{first}\n{said}"

    def hook(self, name, *inputs):
        """What the hook ``name`` returns for ``inputs``, within its limit,
        the short one if it changes nothing; None if the product has none.
        ``questions`` has no limit for the whole: its lookups go on while a
        person answers."""
        if name not in self.install.hooks:
            return None
        self.record(f"{name} begins.")
        changes = HOOKS[name].changes
        self.limit = self.install.limits[name] if changes else SHORT
        self.ends = math.inf
        if name != "questions":
            self.ends = self.supervisor.syscalls.now() + self.limit
        context = Context(
            run_id=self.run_id,
            running=None,
            target=self.target,
            state=copied(self.state or {}),
            record=dict(self.tags),
            run=self.held_call if changes else self.lookup,
            report=None,
            note=self.say,
            store=self.store,
            clock=self.host.now,
            pause=self.pause,
        )
        try:
            return self.called(name, self.install.hooks[name], context, *inputs)
        finally:
            self.ends = math.inf

    def called(self, name, function, *inputs):
        """What the product's ``function`` returns for ``inputs``. Its own
        refusal, a shared module's and the run's endings, of a call it made,
        go on as they are; any other failure, or a return after the hook's
        limit, is a refusal."""
        self.step, means = name, MEANS[name]
        try:
            result = function(*inputs)
        except (Interrupted, Unfinished, Unwatched, *self.REFUSALS):
            raise
        except HookFailed as error:
            why = shown(str(error.reason).removesuffix("."), REASON)
            advice = shown(error.advice, REASON)
            raise self.advised(f"{means}: {why}.", advice) from None
        except Exception as error:
            why = f"{name} failed unexpectedly ({error_words(error)})"
            raise self.refused(f"{means}: {why}.", self.repeated()) from None
        if self.supervisor.syscalls.now() > self.ends:
            why = f"{name} took more than its limit of {self.limit:g} s"
            raise self.refused(f"{means}: {why}.", self.repeated())
        return result

    def pause(self, seconds):
        """Wait ``seconds``, or to the end of the limit of the hook that
        waits; return the seconds left of that limit. A signal ends it."""
        now = self.supervisor.syscalls.now
        self.supervisor.pause(min(now() + seconds, self.ends))
        return self.ends - now()

    def within(self, call):
        """``call``, stopped by the end of the hook that makes it, if one
        does."""
        left = self.ends - self.supervisor.syscalls.now()
        if left <= 0:
            raise HookFailed(f"its time limit of {self.limit:g} s has run out")
        return replace(call, limit=min(call.limit, left))

    def lookup(self, call):
        """Run a product's lookup, unheld, within the short limit."""
        call = self.within(call)
        return self.plain_run(replace(call, limit=min(call.limit, SHORT)))

    def held_call(self, call):
        """Run a call that changes the server under a lock holder, once it
        is one the holder accepts: any other fails here, nothing started,
        in every tier."""
        if not accepts(self.install, call.argv, self.store):
            named = shown(" ".join(map(str, call.argv)))
            raise self.faulty(f"{shown(call.what)} is no call it may make: {named}")
        call = self.within(call)
        self.half = distro.half_done(call.argv)
        result = self.held_run(call)
        self.half = ""
        return result


class CheckHost(Installer):
    """The installer's ``--check-host`` (HT-R-036): the platform's checks, then
    the product's ``host_checks`` on a server that has no record of it, as an
    install makes them. It only looks, so it takes no lock and writes no log."""

    output = flow.Run.output

    def open_log(self):
        """No log."""
        return flow.Unlogged()

    def go(self):
        """Make the checks; return the exit status."""
        files, product = self.install.files, self.layout.product
        here = installed(self.store, files)
        if not self.platform(here):
            return 1
        if here or records.present(self.store, files.answers):
            self.say(
                f"What {product} itself needs of this server was not checked, since "
                "its installation is here or has begun."
            )
            return 0
        self.check_server(NEW)
        self.say(
            f"This server can be used for {product}. Nothing was changed. Whether it "
            "can fetch what it needs, and your answers, are checked when you install."
        )
        return 0
