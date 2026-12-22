"""The shared install run up to the confirmation, on the fake host with a
made-up product (tier L, #3656): HT-R-005, HT-R-013, HT-R-018, HT-R-033,
HT-R-036 and HT-R-039. Every run here, however it ends, may change nothing
but the install log and the lock files (``ran`` checks it)."""

import dataclasses
import io
import json
import signal
from pathlib import PurePosixPath

import pytest

from parishkit.hosttools import (
    install,
    releases,
    resolve,
    selfupdate,
    timer,
    updater,
)
from parishkit.hosttools.hooks import HookFailed
from parishkit.hosttools.layout import (
    OS_RELEASE_FALLBACK,
    SELINUX_ENFORCE,
    SERVER_LOCK,
    SSH,
    UNIT_DIR,
)
from parishkit.hosttools.locks import COMMAND_WAIT, SERVER_WAIT
from parishkit.hosttools.platforms import UBUNTU_2404, Needs, calls
from parishkit.hosttools.questions import Checked, Question, Refused, Wrong
from parishkit.hosttools.supervise import (
    Call,
    NoTerminal,
    Supervisor,
    Unfinished,
    Unwatched,
)

from . import test_cosign, test_resolve
from .fakefs import Clock
from .fakehost import FakeHost
from .fakeproduct import DIGEST, FILES, LAUNCHER, SYSLOG, TARGET, Machine
from .neutral import EXAMPLE
from .test_platforms import PLAIN, TOOL, URL, supported
from .test_supervise import Fake

OLDER, OWN, NEWER = "example-v1.9.0", "example-v1.10.0", "example-v1.11.0"
LAYOUT = dataclasses.replace(
    EXAMPLE,
    log=PurePosixPath("/var/log/parishkit/example-install.log"),
    log_label="install log",
    work_dir=PurePosixPath("/run/parishkit-example-install"),
)
PINNED = dataclasses.replace(
    test_cosign.PINNED,
    layout=LAYOUT,
    home=LAYOUT.work_dir / "home",
    rerun="the installer",
)
SOURCE = resolve.Source(
    releases.Product("example", test_cosign.SIGNER, "example_image", ("proxy_image",)),
    PINNED,
    "https://example.org/report",
)
UNITS = timer.units("example", 60)
FILE = PurePosixPath("/root/example-install.pyz")
GIVEN = PurePosixPath("/root/answers.json")
LOCKS = (SERVER_LOCK, EXAMPLE.locks.intent, EXAMPLE.locks.deployment)
# After Ubuntu 24.04's end, 2029-05-31.
ENDED = 1_900_000_000
MARK = {"id": "an id", "began": OWN, "release": OWN}
STATE = {"release": OWN, "version": "1.10.0", "example_image": DIGEST}
ANSWERS = {"public_name": "old.example.org"}
SAVED = {"format": 1, "answers": ANSWERS}
MARKED = {**SAVED, "install": MARK}
CHANGE = {
    **{"run": "run-1", "time": "2026-12-22T00:00:00Z", "stage": "change"},
    **{"from_release": OLDER, "from_version": "1.9.0", "from_image": DIGEST},
    **{"to_release": OWN, "to_version": "1.10.0", "to_image": DIGEST},
    **{"writers_stopped": True, "migrations": "partial", "background": False},
    "failed": False,
}
# What the updater leaves on a server, the two records of HT-R-013 aside.
UPDATER = selfupdate.installed_path("example")
TRACES = [
    *(FILES.policy, FILES.status, FILES.notice, UPDATER),
    *(UNIT_DIR / name for name in timer.units("example", 60)),
]
# What a confirmed run says here, where its other half is left out: that
# half has its own tests (``test_install_steps.py``).
CONFIRMED = "The steps that change the server begin. Nothing was changed."


@pytest.fixture(autouse=True)
def first_half(monkeypatch):
    """Every run here ends where the first change would be made."""

    def begin(steps):
        steps.run.supervisor.check()
        raise Refused(CONFIRMED)

    monkeypatch.setattr(install.Steps, "perform", begin)


class Host(FakeHost):
    """A fake host that calls ``during`` before each answer it gives."""

    during = None

    def answer(self, what, *arguments, **options):
        if self.during is not None:
            self.during(what)
        return super().answer(what, *arguments, **options)


# The made-up product's lookup of its name, through the run (ssh answers).
LOOKUP = Call("looking up the name", (str(SSH), "-Q", "kex"), 60, 5.0, env=())
# Its own refusal of saved answers without the name, which may not change:
# more than a message shows of an untrusted value, what to do last.
LACKS = (
    f"Example is installed on this server, but the saved answers in {FILES.answers} "
    "do not hold its public name, which cannot be changed here because the links "
    "that were already sent use it. Nothing was changed. Put the name back in that "
    "file, then run this again."
)


class Site:
    """A server, and the made-up product's installer. ``said`` is what the
    last run said on standard output, ``wrong`` on standard error, and
    ``called`` the hooks it called, with their inputs. ``Host`` is the
    class of its host."""

    Host = Host

    def __init__(self, state=None, saved=None, changing=None, handoff=None):
        self.host = host = supported(self.Host(), {}, ())
        for directory in ("/run", "/var", "/var/lib", FILE.parent):
            host.plant_dir(directory)
        host.plant_dir("/var/log", mode=0o775, gid=SYSLOG)
        host.plant_dir(FILES.directory, mode=0o700)
        host.plant(FILE, b"PK the installer", mode=0o600)
        records = {FILES.state: state, FILES.answers: saved}
        records |= {FILES.changing: changing, FILES.handoff: handoff}
        for path, fields in records.items():
            if fields is not None:
                self.put(path, fields)
        self.fake = Fake()
        self.called, self.contexts, self.held = [], {}, {}
        self.does, self.summary = {}, None
        # Whether every ending must say that nothing was changed.
        self.unchanged = True
        self.changes = {}
        self.file = str(FILE)
        # How many locks another run holds.
        self.theirs = 0

    def put(self, path, fields, **meta):
        """Plant a JSON file, as the tools write one, or bytes as they are."""
        data = fields if isinstance(fields, bytes) else json.dumps(fields).encode()
        self.host.plant(path, data + b"\n", **{"mode": 0o600, **meta})

    def hook(self, name):
        """The hook ``name``: what ``does`` has for it, a value or a function
        of its arguments; else an answer that lets the run go on."""

        def questions(context, kind, saved):
            default = (saved or {"answers": {}})["answers"].get("public_name")
            if kind == "repair" and default is None:
                raise Refused(LACKS)

            def found(given):
                if "." not in given:
                    raise Wrong("it has no dot")
                context.run(LOOKUP)
                return Checked(given, given)

            asked = Question(
                "public_name", "the public name", "Public name", found, default
            )
            return [asked], self.summary

        usual = {"questions": questions, "running_release": DIGEST, "host_checks": []}

        def hook(context, *inputs):
            self.called.append((name, *inputs))
            self.contexts[name] = context
            # To look would make the lock files, which --check-host may not.
            self.held[name] = [] if self.untouched() else self.locked()
            does = self.does.get(name, usual.get(name))
            return does(context, *inputs) if callable(does) else does

        return hook

    def locked(self):
        """The lock files another run cannot take now, even shared."""
        store, found = self.host.durable(), []
        for path in LOCKS:
            fd = store.open_lock(path)
            try:
                store.lock(fd, False)
            except OSError:
                found.append(path)
            store.release_lock(fd)
        return found

    def product(self):
        """The product's ``Install``."""
        given = {name: self.hook(name) for name in install.HOOKS}
        limits = {n: 600 for n, row in install.HOOKS.items() if row.changes}
        fields = {
            "name": "example",
            "layout": LAYOUT,
            "files": FILES,
            # Its programs and endpoint are the updater's too: the installer
            # must ask neither.
            "needs": Needs("example", "docker", (UBUNTU_2404,), (TOOL, PLAIN), (URL,)),
            "image_field": "example_image",
            "packages": {"debian": ("examplejq",)},
            "hooks": given,
            "source": SOURCE,
            "pin": lambda machine: test_cosign.PIN,
            "units": UNITS,
            "limits": limits,
        }
        return install.Install(**{**fields, **self.changes})

    def run(self, *arguments, release=OWN):
        """Run the installer; return its exit status. Nothing but the log
        and the lock files may differ after it, no lock may be held, and an
        ending that is no success must say that nothing was changed."""
        before = self.tree()
        self.supervisor = Supervisor(self.fake, None, held=())
        out, errors = io.StringIO(), io.StringIO()
        status = install.run(
            self.product(),
            release,
            list(arguments),
            ("/usr/bin/python3", "-IS", self.file),
            self.host,
            self.supervisor,
            terminal=out,
            errors=errors,
        )
        self.said, self.wrong = out.getvalue(), errors.getvalue()
        assert self.tree() == before
        assert sum(map(len, self.host.locks.values())) == self.theirs
        if self.unchanged and status not in (0, 64):
            assert self.said.lower().count("nothing was changed.") >= 1
        return status

    def tree(self):
        """The whole server but for the log's directory and the locks, by
        path; a file without its number, which those would move."""
        found, mine = {}, {LAYOUT.log.parent, *LOCKS}

        def walk(path, shape):
            if path in mine:
                return
            if shape[0] != "dir":
                found[path] = shape[:-1] if shape[0] == "file" else shape
                return
            *found[path], inside = shape
            for name, below in inside:
                walk(path / name, below)

        walk(PurePosixPath("/"), self.host.snapshot())
        return found

    def names(self):
        """The hooks called, in order."""
        return [name for name, *_ in self.called]

    def untouched(self):
        """Whether there is neither a log nor a lock file."""
        paths = (LAYOUT.log, LAYOUT.log.parent, *LOCKS)
        return all(self.host._lookup(path) is None for path in paths)

    def log(self):
        """The install log's events."""
        return [json.loads(line) for line in self.host.read(LAYOUT.log).splitlines()]


def asked(site):
    """What the run asked at the terminal, in order."""
    return [what for what, _, _ in site.host.asked]


# The three kinds of server that a run goes on from.


def test_a_new_server_is_asked_and_goes_on():
    site = Site()
    site.host.answers = ["new.example.org", "y"]
    assert site.run() == 1
    assert site.called == [("host_checks", "new"), ("questions", "new", None)]
    assert asked(site) == ["the public name", "the confirmation"]
    assert (
        "Example example-v1.10.0 will be installed on this server.\n"
        "- the public name: new.example.org\n"
    ) in site.said
    assert site.said.endswith(f"{CONFIRMED}\n")


def test_a_server_without_the_state_directory_is_new():
    site = Site()
    site.host.durable().fs.fs_rmdir_at(
        site.host.durable().open_trusted(FILES.directory.parent), FILES.directory.name
    )
    assert site.run("--yes") == 1
    assert site.called[0] == ("host_checks", "new")
    assert "The public name: no answer was given." in site.said


@pytest.mark.parametrize("release", [OLDER, OWN])
def test_an_unfinished_install_goes_on_with_the_same_or_a_newer_installer(release):
    saved = {**MARKED, "install": {**MARK, "began": OLDER, "release": release}}
    site = Site(saved=saved)
    # The updater and its units are there before state.json is, and an
    # updater run by hand then leaves its own files.
    for trace in TRACES:
        site.put(trace, {})
    assert site.run("--yes") == 1
    assert site.called == [
        ("host_checks", "unfinished"),
        ("questions", "unfinished", saved),
    ]
    # A product that cannot go on over an older release's work can tell.
    assert site.contexts["host_checks"].record == {"began": OLDER, "release": OWN}
    assert "going on from an installation that did not finish.\n" in site.said
    assert "- the public name: old.example.org\n" in site.said
    assert site.said.endswith(f"{CONFIRMED}\n")


@pytest.mark.parametrize(
    "saved",
    [
        SAVED,
        MARKED,
        {**SAVED, "install": {**MARK, "release": NEWER}},
        {**SAVED, "install": True},
    ],
)
def test_the_same_release_is_repaired_with_its_saved_answers(saved):
    # Whatever the mark says: its removal, after state.json, may be cut short.
    site = Site(STATE, saved)
    assert site.run("--yes") == 1
    assert site.called == [
        ("running_release",),
        ("host_checks", "repair"),
        ("questions", "repair", saved),
    ]
    assert site.contexts["running_release"].state == STATE
    assert "will be repaired. Its data is kept.\n" in site.said
    assert site.said.endswith(f"{CONFIRMED}\n")


# The servers that are refused (HT-R-013, HT-R-033).

NOW = "sudo parishkit-example-update --now"
HANDOFF = {"handoff": 1}
LOST = "state.json is missing, but what only an installed server has is here: "


@pytest.mark.parametrize(
    ("records", "words"),
    [
        (
            {"state": {**STATE, "release": OLDER}, "saved": SAVED},
            f"{OLDER} is installed, and this installer's {OWN} is newer. Nothing "
            f"was changed. Update with: {NOW} --to {OWN}. Then run this "
            "installer again.",
        ),
        (
            {"state": {**STATE, "release": NEWER}, "saved": SAVED},
            f"{NEWER} is installed, and this installer's {OWN} is older",
        ),
        (
            {"state": {**STATE, "release": "other-v1.10.0"}, "saved": SAVED},
            "state.json cannot be used: it names other-v1.10.0, which is no release",
        ),
        (
            {"state": {**STATE, "release": "rehearsal"}, "saved": SAVED},
            "state.json cannot be used: it names rehearsal, which is no release",
        ),
        # Moved to the updater by hand (P-12).
        (
            {"state": STATE},
            "answers.json is not there. Either this installer did not make the "
            "installation, or the file was moved or lost. Nothing was changed. If "
            "there is a copy, put it back, then run the installer again. Otherwise "
            "this installer cannot repair this server; the site and its updates go "
            "on as before.",
        ),
        (
            {"saved": {**SAVED, "install": {**MARK, "release": NEWER}}},
            f"An installation of {NEWER} did not finish here, and this "
            f"installer's {OWN} is older",
        ),
        (
            {"saved": {**SAVED, "install": {**MARK, "release": "x"}}},
            "answers.json cannot be used: it names x, which is no release of",
        ),
        # The updater's own unfinished work, whatever else is there.
        (
            {"state": STATE, "saved": SAVED, "changing": CHANGE},
            "changing records an update that was cut short. Nothing was changed. "
            f"The updater settles it, or says what to do: {NOW} --to {OWN}.",
        ),
        (
            {"state": STATE, "changing": {**CHANGE, "failed": True}},
            "failed. Nothing was changed. Go on with it: sudo "
            "parishkit-example-update --resume. Or, once a person has put the site "
            "right by other means: sudo parishkit-example-update --record-running.",
        ),
        (
            {"state": STATE, "saved": SAVED, "handoff": HANDOFF},
            "handoff records an update that was cut short. Nothing was changed. "
            f"The updater settles it, or says what to do: {NOW} --to {OWN}.",
        ),
        # A lost state.json is never a new server.
        ({"saved": SAVED}, f"{LOST}{FILES.answers}. Nothing was changed. Do not"),
        ({"changing": CHANGE}, f"{LOST}{FILES.changing}."),
        ({"handoff": HANDOFF}, f"{LOST}{FILES.handoff}."),
        ({"saved": MARKED, "changing": CHANGE}, f"{LOST}{FILES.changing}."),
        ({"saved": MARKED, "handoff": HANDOFF}, f"{LOST}{FILES.handoff}."),
        ({"saved": SAVED, "handoff": HANDOFF}, f"{FILES.handoff}, {FILES.answers}."),
        # A damaged file is never read as missing.
        ({"state": b"{", "saved": SAVED}, "state.json cannot be used: "),
        ({"state": STATE, "saved": b"{"}, "answers.json cannot be used: "),
        ({"state": STATE, "changing": b"{"}, "changing cannot be used: "),
        (
            {"saved": {**SAVED, "install": True}},
            "answers.json cannot be used: its install does not hold",
        ),
        (
            {"saved": {**SAVED, "install": {**MARK, "id": ""}}},
            "answers.json cannot be used: its install does not hold",
        ),
    ],
)
def test_a_server_that_must_not_be_installed_over_is_refused(records, words):
    site = Site(**records)
    assert site.run("--yes") == 1
    assert words in site.said
    # Refused before the product was asked anything.
    assert site.called == [] and asked(site) == []


@pytest.mark.parametrize("trace", TRACES)
def test_what_the_updater_left_is_never_a_new_server(trace):
    """A server moved to the updater by hand has no answers.json, so a lost
    state.json leaves these alone to tell."""
    site = Site()
    site.put(trace, {})
    assert site.run("--yes") == 1
    assert f"{LOST}{trace}. Nothing was changed. Do not remove it" in site.said
    assert f"Put {FILES.state} back from a copy, or ask for help." in site.said
    assert site.called == []


def test_a_damaged_answers_file_is_never_to_be_moved_aside():
    # Without it this server could never be repaired.
    site = Site(STATE, b"{")
    assert site.run("--yes") == 1
    assert "Do not remove the file or move it aside" in site.said
    assert "put it back from a copy" in site.said


@pytest.mark.parametrize("path", [FILES.state, FILES.answers, FILES.changing])
def test_a_file_that_others_may_change_is_refused(path):
    site = Site(STATE, SAVED)
    fields = {FILES.state: STATE, FILES.answers: SAVED, FILES.changing: CHANGE}
    site.host.durable().remove(path)
    site.put(path, fields[path], mode=0o666)
    assert site.run("--yes") == 1
    assert f"{path} cannot be used: users other than root may change it" in site.said
    assert site.called == []


def test_a_state_directory_that_others_may_change_is_refused_unread():
    site = Site()
    site.host.plant_dir("/var/lib").mode = 0o777
    assert site.run("--yes") == 1
    assert f"The state directory {FILES.directory} cannot be used" in site.said
    assert site.called == []


def test_a_state_json_that_goes_away_before_the_locks_are_held_is_refused():
    # The platform was judged as an installed server's.
    site = Site(STATE)
    kex = site.host.programs[str(SSH)]

    def and_remove(argv, call):
        site.host.durable().remove(FILES.state)
        return kex(argv, call)

    site.host.programs[str(SSH)] = and_remove
    before = site.tree
    site.tree = lambda: None  # the test itself changes the server
    assert site.run("--yes") == 1
    site.tree = before
    assert "state.json went away while this run waited" in site.said
    assert site.called == []


def test_a_repair_is_refused_while_another_image_runs():
    site = Site(STATE, SAVED)
    site.does["running_release"] = TARGET.image
    assert site.run("--yes") == 1
    assert f"names {DIGEST}, but {TARGET.image} runs." in site.said
    assert "sudo parishkit-example-update --record-running" in site.said
    assert site.names() == ["running_release"]


def test_a_repair_with_nothing_running_goes_on():
    site = Site(STATE, SAVED)
    site.does["running_release"] = None
    assert site.run("--yes") == 1
    assert site.said.endswith(f"{CONFIRMED}\n")


def test_a_running_image_is_refused_when_state_json_names_none():
    site = Site({"release": OWN}, SAVED)
    assert site.run("--yes") == 1
    assert "state.json names no image, but" in site.said


def test_a_products_own_refusal_is_said_whole():
    site = Site(STATE, {**SAVED, "answers": {}})
    assert site.run("--yes") == 1
    assert site.said.endswith(f"\n{LACKS}\n")


# The order.


def test_no_hook_is_called_before_every_lock_is_held():
    site = Site(STATE, SAVED)
    site.run("--yes")
    names = ["running_release", "host_checks", "questions"]
    assert site.held == dict.fromkeys(names, list(LOCKS))


def test_the_locks_are_held_while_a_question_waits():
    site, held = Site(), []
    site.host.during = lambda what: held.append(site.locked())
    site.host.answers = ["new.example.org", "n"]
    assert site.run() == 1
    assert held == [list(LOCKS)] * 2
    assert "Not confirmed" in site.said


def test_a_refused_platform_takes_no_lock_and_says_every_check():
    site = Site()
    site.host.plant(SELINUX_ENFORCE, b"1", mode=0o644)
    site.host.architecture = "aarch64"
    assert site.run("--yes") == 1
    assert "refused: Machine:" in site.said and "refused: SELinux:" in site.said
    assert "2 of 9 checks refused this host" in site.said
    assert site.called == []
    assert not any(site.host._lookup(path) for path in LOCKS)


def test_every_reason_of_host_checks_is_said_before_any_question():
    site = Site()
    # What to do comes last, so a reason is not cut short; nor is it a line
    # of its own making.
    long = f"port 80 is in use{', and that matters' * 20}. Stop it with: sudo x"
    site.does["host_checks"] = [long, "too little\nmemory"]
    assert site.run() == 1
    assert f"- {long}\n- too little\\x0amemory\nNothing was changed. Put" in site.said
    assert site.names() == ["host_checks"] and asked(site) == []


# The hooks' contract.


def late(site, seconds):
    """A hook that takes ``seconds`` and finds nothing."""

    def hook(context, *inputs):
        site.fake.clock += seconds
        return []

    return hook


# A reason whose end, what to do, is past what an untrusted value shows.
WHY = f"the disk cannot be read{', so its space is unknown' * 10}: check its cable"


def refuses(context, *inputs):
    """A hook that gives its own reason."""
    raise HookFailed(f"{WHY}.")


def breaks(context, *inputs):
    """A hook with a defect."""
    raise KeyError("memory")


@pytest.mark.parametrize(
    ("does", "words"),
    [
        (refuses, f"checked: {WHY}. Nothing was changed. Put that right. Then"),
        (breaks, "checked: host_checks failed unexpectedly ('memory'). Nothing was"),
        (True, "This installer is faulty (host_checks gave no list of reasons)."),
        ("late", "checked: host_checks took more than its limit of 300 s."),
    ],
)
def test_a_hook_that_fails_is_a_refusal(does, words):
    site = Site()
    site.does["host_checks"] = late(site, 301) if does == "late" else does
    assert site.run("--yes") == 1
    assert words in site.said
    assert site.names() == ["host_checks"]


@pytest.mark.parametrize("listed", [False, True])
def test_a_refusal_with_its_own_advice_says_no_other(listed):
    """A listed one says it in its place, also beside one without (#3686)."""
    site, own = Site(), HookFailed("A site is here.", advice="Ask for help.")

    def checks(context, kind):
        if listed:
            return ["Port 80 is in use.", own]
        raise own

    site.does["host_checks"] = checks
    ending = "checked: A site is here. Nothing was changed. Ask for help.\n"
    if listed:
        ending = (
            "it is:\n- Port 80 is in use.\n- A site is here. Ask for help.\n"
            "Nothing was changed. Do only what this list says.\n"
        )
    assert site.run("--yes") == 1
    assert site.said.endswith(ending) and "Put that right" not in site.said


@pytest.mark.parametrize(
    "given", [None, [], (["public_name"], None), (None, None), ([], "a summary")]
)
def test_questions_that_are_no_questions_are_a_refusal(given):
    site = Site()
    site.does["questions"] = lambda context, kind, saved: given
    assert site.run() == 1
    assert "faulty (questions gave no questions with their summary)." in site.said


def test_a_person_may_take_longer_than_a_lookup():
    """The check of an answer looks it up with a limit of its own, however
    long ago the ``questions`` hook ended."""
    site = Site()

    def wait(what):
        site.fake.clock += 599

    site.host.during = wait
    site.host.answers = ["plain", "new.example.org", "y"]
    assert site.run() == 1
    assert site.said.endswith(f"{CONFIRMED}\n")
    limits = [call.limit for call in site.host.calls if call.what == LOOKUP.what]
    assert limits == [60]


def test_a_questions_lookup_has_the_short_limit_at_most():
    site = Site()

    def looks(context, kind, saved):
        for _ in range(2):
            context.run(dataclasses.replace(LOOKUP, limit=900))
            site.fake.clock += 290
        return [], None

    site.does["questions"] = looks
    assert site.run("--yes") == 1
    assert site.said.endswith(f"{CONFIRMED}\n")
    limits = [call.limit for call in site.host.calls if call.what == LOOKUP.what]
    assert limits == [300, 300]


def test_the_products_own_summary_is_shown_before_the_confirmation():
    site = Site(saved=MARKED)
    site.summary = lambda answers: (
        f"Name: {answers['public_name'].shown}\nWarning: it is not the client's."
    )
    site.host.answers = ["", "n"]
    assert site.run() == 1
    assert (
        "did not finish.\nName: old.example.org\nWarning: it is not the client's.\n"
        "Not confirmed"
    ) in site.said


@pytest.mark.parametrize(
    ("summary", "words"),
    [
        (breaks, "The summary could not be made: summary failed unexpectedly ('mem"),
        (lambda answers: None, "This installer is faulty (its summary is no text)."),
    ],
)
def test_a_summary_that_fails_is_a_refusal(summary, words):
    site = Site(saved=MARKED)
    site.summary = summary
    assert site.run("--yes") == 1
    assert words in site.said


def test_a_hooks_lookup_has_what_is_left_of_its_limit():
    site = Site()

    def looks(context, kind):
        context.run(LOOKUP)
        site.fake.clock += 290
        context.run(LOOKUP)
        site.fake.clock += 10
        context.run(LOOKUP)

    site.does["host_checks"] = looks
    assert site.run("--yes") == 1
    limits = [call.limit for call in site.host.calls if call.what == LOOKUP.what]
    assert limits == [60, 10]
    assert "checked: its time limit of 300 s has run out." in site.said


@pytest.fixture
def runs(monkeypatch):
    """Each ``Installer`` that a test's runs make."""
    made, begin = [], install.Installer.__init__

    def noted(run, *arguments, **options):
        made.append(run)
        begin(run, *arguments, **options)

    monkeypatch.setattr(install.Installer, "__init__", noted)
    return made


def test_a_hook_cannot_change_what_the_run_read(runs):
    # Nor is a field lost that the saved file must keep.
    saved = {**SAVED, "later": 1}
    site = Site(STATE, saved)

    def spoil(context, kind, *given):
        context.state["release"] = NEWER
        for fields in given:
            fields.clear()
        return ([], None) if given else []

    site.does = {"host_checks": spoil, "questions": spoil}
    site.run("--yes")
    assert (runs[0].state, runs[0].saved) == (STATE, saved)


@pytest.mark.parametrize("ending", [Unfinished("a lookup"), Unwatched("a lookup")])
def test_a_lookup_that_cannot_be_stopped_ends_the_run_saying_nothing_changed(ending):
    site = Site()

    def looks(context, kind):
        raise ending

    site.does["host_checks"] = looks
    assert site.run("--yes") == 1
    assert site.said.endswith("\nNothing was changed.\n")


# An Install that is not whole (HT-R-039).


def test_a_whole_install_has_no_defect():
    assert install.defects(Site().product()) == []


@pytest.mark.parametrize(
    ("changes", "words"),
    [
        (lambda p: p["hooks"].pop("host_checks"), "the required hook host_checks is"),
        (lambda p: p["hooks"].pop("health"), "the required hook health is missing"),
        (lambda p: p["hooks"].pop("page"), "the required hook page is missing"),
        (lambda p: p["hooks"].update(host_check=print), "host_check is no hook"),
        # An update's hook is none of the installer's.
        (lambda p: p["hooks"].update(change=print), "change is no hook"),
        (lambda p: p["hooks"].update(handoff="lines"), "handoff is not a function"),
        (lambda p: p["limits"].pop("setup"), "setup declares no limit"),
        (lambda p: p["limits"].pop("runtime"), "runtime declares no limit"),
        (lambda p: p["limits"].update(set_up=1), "a limit names set_up, which is no"),
        (lambda p: p["limits"].update(health=1), "health changes nothing, so it takes"),
        (lambda p: p["limits"].update(page=1), "page changes nothing, so it takes"),
        (lambda p: p["limits"].update(setup=0), "setup's limit is not a number"),
        (lambda p: p["limits"].update(setup=True), "setup's limit is not a number"),
        (lambda p: p["limits"].update(setup=float("nan")), "setup's limit is not a n"),
        (lambda p: p["packages"].clear(), "its packages for the debian family:"),
        (lambda p: p.update(own_source=("-y",)), "its packages from its own source:"),
        (lambda p: p["hooks"].pop("fetch"), "the required hook fetch is missing"),
        (lambda p: p.update(programs=("/bin/x",)), "its held calls' programs and"),
        (lambda p: p.update(units={}), "its units are not its updater's two"),
        (lambda p: p.update(page_advice=None), "its page_advice is not text"),
        (
            lambda p: p.update(source=test_resolve.SOURCE),
            "its cosign is not in the installer's own layout",
        ),
        (
            lambda p: p.update(needs=dataclasses.replace(p["needs"], product="other")),
            "its needs are other's",
        ),
        (
            lambda p: p.update(
                source=dataclasses.replace(
                    SOURCE, product=dataclasses.replace(SOURCE.product, name="other")
                )
            ),
            "its releases are other's",
        ),
    ],
)
def test_a_faulty_install_is_refused_before_any_check_or_lock(changes, words):
    site = Site()
    fields = {
        f.name: getattr(site.product(), f.name)
        for f in dataclasses.fields(install.Install)
    }
    changes(fields)
    site.changes = fields
    (found,) = install.defects(site.product())
    assert found.startswith(words)
    assert site.run("--yes") == 1
    assert "This installer is faulty (" in site.said and words in site.said
    assert site.called == [] and site.host.calls == []
    assert not any(site.host._lookup(path) for path in LOCKS)


@pytest.mark.parametrize("release", ["dev", "other-v1.10.0", "example-v1.10"])
def test_an_installer_of_no_release_blames_itself(release):
    site = Site(STATE, SAVED)
    assert site.run("--yes", release=release) == 1
    assert f"faulty ({release} is no release of example's)." in site.said
    assert site.called == []


# --check-host (HT-R-036) and an ended release (HT-R-005).


@pytest.mark.parametrize("records", [{}, {"saved": MARKED}, {"state": STATE}])
def test_check_host_takes_no_lock_writes_no_log_and_contacts_no_server(records):
    site = Site(**records)
    assert site.run("--check-host") == 0
    assert "Every check of the system passed. Nothing was changed.\n" in site.said
    assert site.untouched() and site.host.curl.calls == []
    # The product's own checks are for a server that has no record of it.
    assert site.called == ([] if records else [("host_checks", "new")])
    last = "What Example itself needs of this server was not" if records else "This ser"
    assert site.said.splitlines()[-1].startswith(last)
    # Nor is a program of the product's asked, which is not installed yet.
    platform = site.product().platform
    assert {call.argv for call in site.host.calls} == calls(platform)
    assert not any(name in site.said for name in ("exampled", "examplejq"))


def test_an_install_contacts_no_server_before_it_is_confirmed():
    site = Site(STATE, SAVED)
    site.run("--yes")
    assert site.host.curl.calls == []


def test_check_host_is_refused_as_an_install_would_be():
    site = Site()
    site.host.architecture = "aarch64"
    assert site.run("--check-host") == 1
    assert "1 of 9 checks refused this host" in site.said
    assert site.untouched() and site.called == []
    # And for what the product itself finds.
    site = Site()
    site.does["host_checks"] = ["Port 80 is taken."]
    assert site.run("--check-host") == 1
    assert site.said.endswith(
        "This server cannot be used as it is:\n- Port 80 is taken.\nNothing was "
        "changed. Put that right. Then run the installer again.\n"
    )
    assert site.untouched()


def test_a_signal_during_check_host_says_that_nothing_was_changed():
    site = Site()
    kex = site.host.programs[str(SSH)]

    def interrupted(argv, call):
        site.fake.handler(signal.SIGINT)
        site.supervisor.check()
        return kex(argv, call)

    site.host.programs[str(SSH)] = interrupted
    assert site.run("--check-host") == 130
    assert "Stopped by signal 2; cleaning up. Nothing was changed." in site.said


@pytest.mark.parametrize(
    ("records", "verdict"),
    [({}, "refused"), ({"saved": MARKED}, "refused"), ({"state": STATE}, "warning")],
)
@pytest.mark.parametrize("arguments", [("--check-host",), ("--yes",)])
def test_an_ended_release_is_refused_unless_the_product_is_installed(
    records, verdict, arguments
):
    if "state" in records:
        records = {**records, "saved": SAVED}
    site = Site(**records)
    site.host.wall = Clock(ENDED)
    refused = verdict == "refused"
    status = site.run(*arguments)
    assert f"{verdict}: End of support: Ubuntu 24.04's free support" in site.said
    assert "ended on 2029-05-31" in site.said
    if arguments == ("--check-host",):
        assert status == int(refused)
    else:
        assert (site.called == []) is refused


# The locks, and signals.


def hold(site, path):
    """Hold a lock as another run would."""
    store = site.host.durable()
    store.lock(store.open_lock(path), True)
    site.theirs = 1


@pytest.mark.parametrize(
    ("path", "words", "waits"),
    [
        (SERVER_LOCK, "Wait until it has finished, then run the", SERVER_WAIT),
        (EXAMPLE.locks.intent, "Another installer or update is running", 5),
        (EXAMPLE.locks.deployment, "is still running, so nothing was", COMMAND_WAIT),
    ],
)
def test_a_lock_that_another_run_holds_refuses_after_its_wait(path, words, waits):
    site = Site()
    hold(site, path)
    begun = site.fake.clock
    assert site.run("--yes") == 1
    assert words in site.said and f"sudo fuser -v {path}" in site.said
    assert site.fake.clock - begun == pytest.approx(waits)
    assert site.called == []


def test_the_records_are_read_only_once_the_locks_are_held():
    # Another run may be writing them until then.
    site = Site(b"{", SAVED)
    hold(site, SERVER_LOCK)
    assert site.run("--yes") == 1
    assert "is changing this server" in site.said
    assert "cannot be used" not in site.said


def test_a_usage_mistake_has_the_update_tools_status():
    assert install.USAGE_STATUS == updater.USAGE_STATUS


def test_a_signal_while_a_lock_is_waited_for_ends_the_run():
    site = Site()
    hold(site, SERVER_LOCK)
    site.fake.signals_at = [(site.fake.clock + 1, signal.SIGHUP)]
    assert site.run("--yes") == 129
    assert "Stopped by signal 1; cleaning up. Nothing was changed." in site.said


@pytest.mark.parametrize("now", [False, True])
def test_an_update_does_not_run_while_a_question_waits(now):
    site, statuses = Site(STATE, SAVED), []

    def update(what):
        _, status = Machine(site.host, Fake()).update(now=now)
        statuses.append(status)

    site.host.plant(LAUNCHER[-1], b"PK a copy", mode=0o755)
    site.host.during = update
    site.host.answers = ["", "n"]
    assert site.run() == 1
    # A timer's run is put off, and a person's refused.
    assert statuses == [1 if now else 75] * 2


@pytest.mark.parametrize("when", ["the public name", "the confirmation"])
@pytest.mark.parametrize("signum", [signal.SIGINT, signal.SIGHUP])
def test_a_signal_at_a_question_ends_the_run(when, signum):
    # Just after the answer: one before it ends the wait the same way.
    site = Site()

    def interrupt(what):
        if what == when:
            site.fake.handler(signum)

    site.host.during = interrupt
    site.host.answers = ["new.example.org", "y"]
    assert site.run() == 128 + signum
    assert f"Stopped by signal {signum:d}; cleaning up. Nothing was" in site.said
    assert CONFIRMED not in site.said


def test_a_signal_with_nothing_to_ask_ends_the_run_too():
    site = Site(STATE, SAVED)

    def interrupted(context, kind, saved):
        site.fake.handler(signal.SIGTERM)
        return [], None

    site.does["questions"] = interrupted
    assert site.run("--yes") == 128 + signal.SIGTERM
    assert CONFIRMED not in site.said


def test_no_terminal_is_a_refusal_that_says_what_to_give():
    site = Site()
    site.host.answers = [NoTerminal("standard input is no terminal")]
    assert site.run() == 1
    assert "Nothing was changed. To answer without a terminal" in site.said


# The options.


def test_answers_from_a_file_are_used_and_the_rest_asked():
    site = Site()
    site.put(GIVEN, {"format": 1, "answers": {"public_name": "given.example.org"}})
    site.host.answers = ["y"]
    assert site.run("--answers", str(GIVEN)) == 1
    assert asked(site) == ["the confirmation"]
    assert "- the public name: given.example.org\n" in site.said


@pytest.mark.parametrize(
    ("answers", "words"),
    [
        ({}, "The public name: no answer was given."),
        ({"public_name": "plain"}, "The public name: it has no dot."),
        ({"other": "x"}, "it answers what is not asked: other"),
    ],
)
def test_with_yes_a_missing_or_wrong_answer_refuses_unasked(answers, words):
    site = Site()
    site.put(GIVEN, {"format": 1, "answers": answers})
    assert site.run("--yes", "--answers", str(GIVEN)) == 1
    assert words in site.said
    assert asked(site) == []


@pytest.mark.parametrize(
    ("arguments", "words"),
    [
        (["--yes", "--yes"], "--yes is not an argument it takes here"),
        (["--answers"], "--answers needs a file after it"),
        (["--answers", ""], "--answers needs a file after it"),
        (["--answers", "--yes"], "--answers needs a file after it"),
        (["--answers", "/a", "--answers", "/b"], "--answers is not an argument"),
        (["--check-host", "--yes"], "--check-host takes no other argument"),
        (["--yes", "--check-host"], "--check-host takes no other argument"),
        (["--help", "--yes"], "--help is not an argument it takes here"),
        (["--to", NEWER], "--to is not an argument it takes here"),
        # The lock holder's, which comes with the first held call.
        (["hold", "x", "1", "1", "/bin/true"], "hold is not an argument"),
        (["a\nb"], "a\\x0ab is not an argument"),
    ],
)
def test_a_usage_mistake_touches_nothing(arguments, words):
    site = Site()
    assert site.run(*arguments) == 64
    assert site.said == ""
    assert site.wrong.startswith(f"parishkit-example-install: {words}")
    assert "usage: parishkit-example-install [--yes] [--answers FILE]\n" in site.wrong
    assert site.untouched() and site.host.calls == []


@pytest.mark.parametrize("option", ["-h", "--help"])
def test_help_names_the_release_and_touches_nothing(option):
    site = Site()
    site.file = "/nowhere"
    assert site.run(option) == 0
    assert f"Installs Example {OWN} on this server" in site.said
    assert site.wrong == "" and site.untouched()


# The installer's own file.


def linked(host):
    """The file is a link."""
    host.durable().remove(FILE)
    host.plant("/root/other.pyz", b"PK")
    host.plant_link(FILE, "other.pyz")


def opened(host):
    """Anyone may write its directory."""
    host.plant_dir(FILE.parent).mode = 0o777


@pytest.mark.parametrize(
    ("spoil", "words"),
    [
        (linked, f"{FILE} is a link"),
        (lambda host: host.plant(FILE, b"PK", mode=0o620), "is writable by others"),
        (lambda host: host.plant(FILE, b"PK", uid=1000), "belongs to user 1000"),
        (opened, "/root is writable by"),
        (lambda host: host.durable().remove(FILE), f"{FILE} "),
    ],
)
@pytest.mark.parametrize("arguments", [("--yes",), ("--check-host",)])
def test_an_installer_that_others_may_change_does_not_run(spoil, words, arguments):
    site = Site()
    spoil(site.host)
    assert site.run(*arguments) == 1
    assert site.said.startswith(f"The installer refuses to run from {FILE}: ")
    assert words in site.said
    assert site.untouched() and site.host.calls == [] and site.called == []


@pytest.mark.parametrize("file", ["", "/root/x/../example-install.pyz", "/"])
def test_an_installer_named_by_no_plain_path_does_not_run(file):
    site = Site()
    site.file = file
    assert site.run("--yes") == 1
    assert site.said.startswith("The installer refuses to run from ")
    assert site.untouched()


def test_a_relative_path_is_taken_from_the_working_directory(monkeypatch, runs):
    site = Site()
    monkeypatch.chdir("/")
    site.file = "root/example-install.pyz"
    site.run("--yes")
    assert runs[0].launcher == ("/usr/bin/python3", "-IS", str(FILE))


# The log.


def test_the_log_has_the_run_as_json_events():
    """HT-R-030: the install log's form is the update log's."""
    site = Site()
    site.host.answers = ["new.example.org", "y"]
    site.run()
    events = site.log()
    assert {(e["product"], e["to"], len(e["run"])) for e in events} == {
        ("example", OWN, 16)
    }
    messages = [event["message"] for event in events]
    assert "host_checks begins." in messages and "questions begins." in messages
    assert messages[-1] == CONFIRMED
    assert "ok: Release: Ubuntu 24.04" in messages


def test_a_host_whose_release_file_is_gone_is_refused():
    site = Site()
    site.host.durable().remove(OS_RELEASE_FALLBACK)
    assert site.run("--yes") == 1
    assert "refused: Release:" in site.said and site.called == []
