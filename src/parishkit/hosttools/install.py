"""The shared install run, up to the confirmation (host-tooling spec, The
install sequence, steps 1 to 5; #3656).

This module knows no product: ``run`` is given an ``Install``, what a
product's installer supplies, and the release that installer installs. No
product calls it yet. The steps that change the server are not built, so a
confirmed run says so and ends: only the log and the lock files have
changed, and every ending that is no success says that nothing was
(``Installer.changed``).

**The mark.** The later piece saves a first install's answers with an
``install`` field, ``{"id": ..., "release": ...}``, before its first change,
and takes it out once ``state.json`` is written. A repair never writes it.
So ``install`` without ``state.json`` is a first install that did not
finish; with ``state.json`` the product is installed, whatever the field
says.

**Hooks.** ``HOOKS`` is the installer's own table, apart from
``hooks.HOOKS``: a row there would make every product's update module
faulty until it had an install hook. Each is called with a
``hooks.Context``, whose ``run`` makes a lookup, unheld, whose ``state`` is
a copy of ``state.json`` (empty without one), and which names no release and
takes no report. ``kind`` is what is on the server. After the context come:

- ``host_checks(context, kind)``: a list of reasons to refuse, each saying
  what to do, empty for none. For a ``NEW`` server it must name any sign of
  an installation, and for an ``UNFINISHED`` one a site already in use;
- ``questions(context, kind, saved)``, given all that ``questions.load``
  returned: a pair, the ``questions.Question``s to ask, and None or a
  function that makes the summary of the ``Answer``s by id. It may raise
  ``questions.Refused``. Each of its lookups, and of the questions' checks
  while a person answers, has a limit of its own;
- ``running_release(context)``, asked on a repair only: the running image
  by digest, or None when nothing runs, also because the container runtime
  is stopped or missing, which a repair is to put right.

``runtime``, ``setup``, ``first_start``, ``health`` and ``handoff`` are the
later piece's; ``defects`` already asks for them.
"""

import math
import posixpath
from dataclasses import dataclass, field, replace

from . import distro, flow, platforms, questions, records, selfupdate, statefiles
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
    hook_problems,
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
# What is on the server.
NEW, UNFINISHED, REPAIR = "new", "unfinished", "repair"
# The saved answers' field that says a first install has begun.
MARK = "install"
AGAIN = "Then run the installer again."
REPEATED = (
    "Run the installer again. If the same happens, report it: it is a fault of "
    "the installer."
)
# The most characters of a hook's own reason, which ends with what to do.
REASON = 1000
# What a failure of each product function means, for whoever reads it.
MEANS = {
    "host_checks": "This server could not be checked",
    "questions": "The questions could not be prepared",
    "running_release": "What runs on this server could not be found out",
    "summary": "The summary could not be made",
}

HOOKS = {
    hook.name: hook
    for hook in (
        Hook("host_checks", False, REFUSED, False),
        Hook("questions", False, REFUSED, False),
        Hook("running_release", False, REFUSED, False),
        Hook("runtime", True, FAILED, True),
        Hook("setup", True, FAILED, False),
        Hook("first_start", True, FAILED, False),
        Hook("health", False, FAILED, False),
        Hook("handoff", False, LOGGED, True),
    )
}


@dataclass(frozen=True)
class Install:
    """A product's part of its installer: ``name``, its machine name
    (HT-R-018's ``PRODUCT``); the installer's ``layout``, with the install
    log; its state ``files``; its ``needs`` (``platforms.Needs``), of which
    only the platform's are checked before the packages are there;
    ``image_field``, the ``state.json`` field naming its own image; the
    ``packages`` it needs, by distribution family; its ``hooks`` by name;
    and the limit in seconds of each hook that changes the server."""

    name: str
    layout: object
    files: object
    needs: object
    image_field: str
    packages: dict
    hooks: dict
    limits: dict = field(default_factory=dict)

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
    if install.needs.product != install.name:
        found.append(f"its needs are {install.needs.product}'s")
    for family in {release.family for release in install.needs.releases}:
        try:
            distro.packages(install.packages.get(family, ()))
        except ValueError as error:
            found.append(f"its packages for the {family} family: {error}")
    return sorted(found)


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
    it, once it is proved a file that only root can change
    (``Durable.open_trusted_file``: no link at it or on the way);
    ``Untrusted`` or ``OSError`` otherwise. A ``..`` is refused, since a link
    before one leads elsewhere than its text says."""
    if not file or ".." in file.split(str(ROOT)):
        raise Untrusted(file, file, "is not a plain path to a file")
    path = ROOT / posixpath.abspath(file)
    if path == ROOT:
        raise Untrusted(path, path, "is not a file")
    store.close(store.open_trusted_file(path))
    return path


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
    try:
        path = trusted(host.durable(), launcher[-1])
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
        return CheckHost(install, host, supervisor, launcher, **streams).perform()
    installer = Installer(install, release, host, supervisor, launcher, **streams)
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


class CheckHost(platforms.CheckHost):
    """The installer's ``--check-host``: the platform's checks alone."""

    def __init__(self, install, *machine, **streams):
        super().__init__(install.layout, *machine, install.platform, **streams)
        self.files = install.files

    def installed(self):
        """Whether an ended release is only warned of."""
        return installed(self.store, self.files)

    def note(self, ending):
        """That nothing was changed, as every ending says."""
        return unchanged(ending)


class Installer(flow.Run):
    """One run of an installer (``flow.Run``)."""

    REFUSALS = (*flow.Run.REFUSALS, questions.Refused)

    def __init__(self, install, release, *machine, **streams):
        super().__init__(install.layout, *machine, **streams)
        # Not ``release``, which is ``flow.Run``'s: it lets the locks go.
        self.install, self.tag = install, release
        self.run_id = self.host.token()
        # ``state.json``'s fields and the whole saved answers, once read
        # (None without the file), and whether the server was changed.
        self.state, self.saved, self.changed = None, None, False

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
        """That nothing was changed, while that is so."""
        return "" if self.changed else unchanged(ending)

    def refused(self, why, remedy, gap=" "):
        """A refusal: why, that nothing was changed while that is so, and
        what to do."""
        kept = "" if self.changed else f"{UNCHANGED} "
        return questions.Refused(f"{why}{gap}{kept}{remedy}")

    def faulty(self, why):
        """The refusal of an installer that is itself wrong."""
        remedy = "Report it: nothing on this server can put it right."
        return self.refused(f"This installer is faulty ({why}).", remedy)

    def go(self, answers_file, yes):
        """The spec's steps 2 to 5; return the exit status."""
        wrong = defects(self.install)
        if self.version(self.tag) is None:
            wrong.append(f"{shown(self.tag)} is no release of {self.install.name}'s")
        if wrong:
            raise self.faulty("; ".join(wrong))
        before = installed(self.store, self.install.files)
        if not self.platform(before):
            return 1
        self.take_locks()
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
        raise questions.Refused(
            "This installer cannot install yet: the steps that change the server "
            f"are not built. {UNCHANGED}"
        )

    def platform(self, here):
        """Make the platform's checks and say each result; return whether
        every one passed. ``here`` is whether the product is installed."""
        self.step = "checking the platform"
        needs, host = self.install.platform, self.host
        found = platforms.findings(
            self.store, self.plain_run, host.now(), host.machine(), needs, here
        )
        lines, status = platforms.report(found, needs.releases)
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
                f"Update with: {updater} --now --to {self.tag}",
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
            units = (
                UNIT_DIR / f"{program.name}.{kind}" for kind in ("service", "timer")
            )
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
            isinstance(mark.get(name), str) and mark[name] for name in ("id", "release")
        ):
            why = f"its {MARK} does not hold an id and a release"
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
        """Refuse what the product's ``host_checks`` finds, all of it at
        once; anything but a list of reasons is no answer."""
        reasons = self.hook("host_checks", kind)
        if not isinstance(reasons, list | tuple):
            raise self.faulty("host_checks gave no list of reasons")
        if reasons:
            listed = "\n".join(f"- {shown(each, REASON)}" for each in reasons)
            raise self.refused(
                f"This server cannot be used as it is:\n{listed}",
                f"Put that right. {AGAIN}",
                gap="\n",
            )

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
                return asked, summary
        raise self.faulty("questions gave no questions with their summary")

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
        said = self.called("summary", math.inf, product, answers)
        if not isinstance(said, str):
            raise self.faulty("its summary is no text")
        return f"{first}\n{said}"

    def hook(self, name, *inputs):
        """What the hook ``name``, which changes nothing, returns for
        ``inputs``, within the short limit. ``questions`` has none for the
        whole: its lookups go on while a person answers."""
        self.record(f"{name} begins.")
        ends = math.inf
        if name != "questions":
            ends = self.supervisor.syscalls.now() + SHORT
        context = Context(
            run_id=self.run_id,
            running=None,
            target=None,
            state=copied(self.state or {}),
            record=None,
            run=lambda call: self.lookup(ends, call),
            report=None,
            note=self.say,
            store=self.store,
            clock=self.host.now,
        )
        return self.called(name, ends, self.install.hooks[name], context, *inputs)

    def called(self, name, ends, function, *inputs):
        """What the product's ``function`` returns for ``inputs``. Its own
        refusal and the run's endings, of a call it made, go on as they are;
        any other failure, or a return after ``ends``, is a refusal."""
        self.step, means = name, MEANS[name]
        try:
            result = function(*inputs)
        except (Interrupted, Unfinished, Unwatched, questions.Refused):
            raise
        except HookFailed as error:
            why = shown(str(error).removesuffix("."), REASON)
            raise self.refused(f"{means}: {why}.", f"Put that right. {AGAIN}") from None
        except Exception as error:
            why = f"{name} failed unexpectedly ({error_words(error)})"
            raise self.refused(f"{means}: {why}.", REPEATED) from None
        if self.supervisor.syscalls.now() > ends:
            why = f"{name} took more than its limit of {SHORT:g} s"
            raise self.refused(f"{means}: {why}.", REPEATED)
        return result

    def lookup(self, ends, call):
        """Run a product's lookup, unheld, within the short limit and before
        ``ends``."""
        left = min(SHORT, ends - self.supervisor.syscalls.now())
        if left <= 0:
            raise HookFailed(f"its time limit of {SHORT:g} s has run out")
        return self.plain_run(replace(call, limit=min(call.limit, left)))
