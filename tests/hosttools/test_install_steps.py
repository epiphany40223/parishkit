"""The install run's steps that change the server, on the fake host with a
made-up product (tier L, #3659): HT-R-012, HT-R-013, HT-R-014, HT-R-017,
HT-R-018, HT-R-028 and HT-R-048's Never older. Every program is a fake: no
package, firewall, container or unit of a real machine is touched."""

import errno
import hashlib
import io
import itertools
import json
import os
import signal
from pathlib import PurePosixPath

import pytest

from parishkit.hosttools import (
    cosign,
    distro,
    entry,
    https,
    install,
    install_steps,
    locks,
    platforms,
    records,
    releases,
    selfupdate,
)
from parishkit.hosttools.durable import leftover_of
from parishkit.hosttools.hooks import HookFailed
from parishkit.hosttools.layout import (
    APT_GET,
    CURL,
    DPKG_QUERY,
    SERVER_LOCK,
    SYSTEMCTL,
    UFW,
    UNIT_DIR,
)
from parishkit.hosttools.questions import Checked, Question, Refused
from parishkit.hosttools.supervise import Call, Supervisor, Unwatched

from . import fakecosign, test_cosign
from .fakecurl import scripted
from .fakefs import PowerCut
from .fakeproduct import FILES
from .fakeprogram import Outcome, ended
from .neutral import EXAMPLE
from .test_install import (
    GIVEN,
    LAYOUT,
    LOCKS,
    MARK,
    MARKED,
    NEWER,
    OLDER,
    OWN,
    SAVED,
    UNITS,
    UPDATER,
    Host,
    Site,
)
from .test_platforms import PLAIN, TOOL
from .test_supervise import Fake
from .test_updater import Holding

# The page of the made-up product's site, and the site down.
PAGE = "https://new.example.org/sign-in"
DOWN = scripted(code=b"503")
TIMER = "parishkit-example-update.timer"
PIN = ("amd64", hashlib.sha256(fakecosign.BINARY).hexdigest())
ZIPAPP = b"PK this release's updater"
SHA256 = hashlib.sha256(ZIPAPP).hexdigest()
IMAGE = f"ghcr.io/epiphany40223/parishkit/example@sha256:{'b' * 64}"
PROXY = f"ghcr.io/example/proxy@sha256:{'2' * 64}"
RECORD = {
    **{"product": "example", "version": "1.10.0", "example_image": IMAGE},
    "proxy_image": PROXY,
    "upgrade": {"min_from_version": "1.0.0", "manual_prerequisites": []},
    "updater": {
        **{"path": "/usr/share/example/update.pyz", "sha256": SHA256},
        **{"release": OWN, "handoffs": [1]},
    },
}
# What the made-up product keeps: its data, made once; the file it was
# given; the unit of its own service.
DATA = PurePosixPath("/srv/example/data")
KEY = PurePosixPath("/srv/example/key")
RUNS = PurePosixPath("/srv/example/runs")
# The source of packages that its ``runtime`` adds, and what comes from it.
ORIGIN = PurePosixPath("/srv/example.sources")
RUNTIME = ("example-engine", "example-engine-cli")
FROM, SECRET = PurePosixPath("/root/key"), b"made-up-secret"
TAKEN = LAYOUT.work_dir / "updater"
LAST = install_steps.LAST
# How every ending after the first change ends.
LOG = f" The whole run, for whoever helps you, is in {LAYOUT.log}.\n"
# The steps that only write files, so a signal is met as the next begins.
FILES_ONLY = (6, 13)
# Every held call the product makes itself, by its arguments.
OURS = ("pull", "load", "up")


def holds(argv, store):
    """The made-up product's own held calls."""
    return argv[0] == str(TOOL.path) and argv[1] in OURS


class Server(Host):
    """A fake host that calls ``watch`` before each file it creates, and is
    killed at the call ``killed_at`` names: its number, and whether what it
    ran had ended."""

    watch = killed_at = None

    def run(self, call):
        number = len(self.calls)
        for ran in (False, True):
            result = super().run(call) if ran else None
            if self.killed_at == (number, ran):
                self.cut = True
                raise PowerCut("killed")
        return result

    def _operation(self, name, *arguments):
        if self.watch is not None and name == "fs_create":
            self.watch(str(arguments[0]))
        super()._operation(name, *arguments)


class Whole(Site):
    """A server whose programs are all there, and what each did (``did``).
    ``stops`` is where and how the next run is stopped: a step's number,
    and ``refused``, ``signal`` or ``killed``."""

    Host = Server

    def __init__(self, state=None, saved=None, stops=None, **records):
        super().__init__(state, saved, **records)
        for directory in ("/usr/local/lib", UPDATER.parent, UNIT_DIR, "/srv"):
            self.host.plant_dir(directory)
        self.stops, self.did = stops, []
        # What the machine keeps beside its files.
        self.packages, self.on = set(), {"enabled": False, "active": False}
        # The release: its record, the bytes its bundle attests if not the
        # record's, and the image that is signed.
        self.record, self.bundled, self.image = dict(RECORD), None, IMAGE
        self.unchanged = False
        given = {"public_name": "new.example.org", "key": {"file": str(FROM)}}
        self.put(GIVEN, {"format": 1, "answers": given})
        self.host.plant(FROM, SECRET, mode=0o600)
        self.boot(self.host)

    def boot(self, found):
        """Give the host ``found`` its programs, as the next run meets
        them."""
        host = self.host
        found.programs |= {
            path: fake for path, fake in host.programs.items() if "curl" not in path
        }
        self.host = found
        found.wall = host.wall
        fakes = {APT_GET: self.apt, DPKG_QUERY: self.dpkg, SYSTEMCTL: self.systemctl}
        fakes |= {TOOL.path: self.example, UFW: self.ufw}
        found.programs |= {str(path): fake for path, fake in fakes.items()}
        checks = fakecosign.FakeCosign(
            found.stat, found.place, found.place_dir, found.executed, found.read
        )
        who = test_cosign.SIGNER.identity("1.10.0")
        kinds = (fakecosign.SIGNATURE, *fakecosign.TYPES)
        checks.signed[self.image] = {(kind, who, cosign.OIDC_ISSUER) for kind in kinds}
        self.checks = checks
        found.programs[str(LAYOUT.cosign)] = self.cosign
        data, tag = json.dumps(self.record).encode(), OWN
        found.curl.defaults = {
            PAGE: scripted(),
            test_cosign.URL: scripted(body=fakecosign.BINARY),
            releases.asset_url(tag, releases.RECORD): scripted(body=data),
            releases.asset_url(tag, releases.BUNDLE): scripted(
                body=fakecosign.bundle(self.bundled or data, who)
            ),
        }
        found.watch = self.created

    def product(self):
        """Its ``Install``, all its hooks real enough to change the server."""
        self.changes = {
            "pin": lambda machine: PIN,
            "packages": {"debian": ("exampled-ce", "examplejq")},
            "own_source": RUNTIME,
            "programs": (TOOL.path,),
            "holds": holds,
            **self.changes,
        }
        return super().product()

    def hook(self, name):
        """``Site.hook``, with the changing hooks' work as the default."""
        usual = {
            **{"questions": self.asks, "runtime": self.runtime},
            **{"fetch": self.fetches},
            **{"setup": self.sets_up, "first_start": self.starts},
            **{"health": self.is_healthy, "page": self.page},
            **{"handoff": self.hands_off},
            **{"host_checks": [], "running_release": None},
        }
        self.does = {**usual, **self.does}
        return super().hook(name)

    def point(self, step):
        """The point in ``step`` where a run may be stopped: whether it is
        to be refused there."""
        if self.stops is None or self.stops[0] != step:
            return False
        how, self.stops = self.stops[1], None
        if how == "killed":
            self.host.cut = True
            raise PowerCut("killed")
        if how == "signal":
            self.fake.handler(signal.SIGINT)
            # It stops a call at once, but no write of a file.
            if step not in FILES_ONLY:
                self.supervisor.check()
        return how == "refused"

    def created(self, path):
        """A file about to be created: steps 6 and 13 write only files."""
        for step, file in ((6, FILES.answers), (13, FILES.state)):
            if f".{file.name}." in path and self.point(step):
                raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))

    def answer(self, call, status=0, said=""):
        """A program's end, its call kept."""
        return ended(Outcome(status, said.encode()), call)

    # The programs.

    def dpkg(self, argv, call):
        names = argv[3:]
        lines = [
            f"{name} installed"
            if name in self.packages
            else f"dpkg-query: no packages found matching {name}"
            for name in names
        ]
        return self.answer(
            call, int(not self.packages.issuperset(names)), "\n".join(lines)
        )

    def apt(self, argv, call):
        self.did.append(argv[3])
        if argv[3] == "install":
            wanted = set(distro.change(argv))
            # Inside ``runtime``, once the core's own packages are there.
            if wanted & {*RUNTIME} and self.point(7):
                return self.answer(call, 100, "E: Unable to fetch some archives\n")
            self.packages |= wanted
            for program in (TOOL.path, PLAIN.path):
                self.host.plant(program, b"\x7fELF", mode=0o755)
        return self.answer(call)

    def ufw(self, argv, call):
        self.did.append(f"ufw {argv[1]}")
        return self.answer(call, said="Status: active\n")

    def cosign(self, argv, call):
        self.did.append(f"cosign {argv[1]}")
        if argv[1] == "verify" and self.point(8):
            return self.answer(call, 1, "Error: no matching signatures\n")
        return self.checks(argv, call)

    def example(self, argv, call):
        if argv[1] == "version":
            return self.answer(call, said="26.0.0\n")
        self.did.append(" ".join(argv[1:]))
        if argv[1] == "up":
            self.host.plant(RUNS, b"")
        return self.answer(call)

    def systemctl(self, argv, call):
        if argv[1:] == ("is-active", "exampled.service"):
            return self.answer(call, said="active\n")
        self.did.append(argv[1])
        if argv[1] == "daemon-reload" and self.point(12):
            return self.answer(call, 1, "Failed to reload\n")
        if argv[1] == "show":
            enabled = "enabled" if self.on["enabled"] else "disabled"
            active = "active" if self.on["active"] else "inactive"
            said = f"UnitFileState={enabled}\nActiveState={active}\n"
            return self.answer(call, said=said)
        if argv[1] == "enable":
            if self.point(14):
                return self.answer(call, 1, "Failed to enable unit\n")
            assert argv[2:] == ("--now", TIMER)
            self.on = {"enabled": True, "active": True}
        return self.answer(call)

    # The product's hooks.

    def asks(self, context, kind, saved):
        def named(given):
            return Checked(given, given)

        def key(given):
            return Checked(given, "a key", hide=(SECRET.decode(),))

        there = "the one in place" if self.host.read(KEY) else None
        default = (saved or SAVED)["answers"]["public_name"]
        return [
            Question("public_name", "the public name", "Name", named, default),
            Question(
                *("key", "the key", "Key file", key),
                file=True,
                secret=True,
                in_place=there,
                destination=KEY,
                missing="Make one.",
            ),
        ], None

    def call(self, context, *arguments):
        """One held call of the product's."""
        call = Call(arguments[0], (str(TOOL.path), *arguments), 60, 5.0)
        return context.run(call)

    def runtime(self, context, answers, platform, layer):
        """Its packages, from a source of its own."""
        context.store.write(ORIGIN, b"a source")
        layer.install(RUNTIME)

    def fetches(self, context, answers, references):
        for reference in references:
            self.call(context, "pull", reference)
        context.store.write(TAKEN, ZIPAPP)
        return TAKEN

    def sets_up(self, context, answers):
        """Its data, made once and kept; then the file it was given."""
        store = context.store
        for directory in (DATA.parent.parent, DATA.parent):
            if self.host.stat(directory) is None:
                store.make_dir(directory)
        if self.host.read(DATA) is None:
            store.write(DATA, context.state["install_id"].encode())
        if self.point(9):
            raise HookFailed("the disk is full")
        if answers["key"].sha256 is not None:
            store.write(KEY, answers["key"].value)
        self.call(context, "load")
        return {"project": "example"}

    def starts(self, context, answers):
        self.call(context, "up")
        if self.point(10):
            raise HookFailed("a container ended at once")

    def is_healthy(self, context, answers):
        return ["the site does not answer"] if self.point(11) else []

    def page(self, context, answers):
        return f"https://{answers['public_name'].value}/sign-in"

    def hands_off(self, context, answers):
        if self.point(15):
            raise HookFailed("the name cannot be read")
        return [f"Sign in at https://{answers['public_name'].value}/"]

    # Running it.

    def run(self, *arguments, release=OWN):
        """Run the installer over what is there now, unasked; return its
        exit status, ``killed`` for a run that was."""
        self.called = []
        self.supervisor = Supervisor(self.fake, None, held=())
        out, errors = io.StringIO(), io.StringIO()
        status = "killed"
        try:
            status = install.run(
                self.product(),
                release,
                list(arguments or ("--yes", "--answers", str(GIVEN))),
                ("/usr/bin/python3", "-IS", self.file),
                self.host,
                self.supervisor,
                terminal=out,
                errors=errors,
            )
        except PowerCut:
            self.boot(self.host.killed())
        self.said, self.wrong = out.getvalue(), errors.getvalue()
        assert sum(map(len, self.host.locks.values())) == 0
        assert not self.host._handles
        return status

    def json(self, path):
        """A JSON file of the server's, or None."""
        found = self.host.read(path)
        return None if found is None else json.loads(found)

    def settled(self):
        """All a finished install leaves, by path, the random install ID
        named alike. What an atomic write cut short left beside its file is
        no part of it, since no reader reads one; but the updater's, a whole
        zipapp, is removed (R-DUR-26)."""
        found = {}
        for path, shape in self.tree().items():
            if leftover_of(path.name) in (None, UPDATER.name):
                found[str(path)] = repr(shape)
        kept = self.json(FILES.state)["install_id"]
        found = {path: shape.replace(kept, "ID") for path, shape in found.items()}
        return found, self.packages, self.on

    def changes_made(self):
        """The programs the calls ran under a lock holder, in order."""
        return [locks.program(call) for call in self.host.calls if call.locks]


def installed():
    """A server that the whole first install was run on."""
    site = Whole()
    assert site.run() == 0, site.said
    site.did.clear()
    site.host.calls.clear()
    return site


# The whole run.

FETCHED = [
    *("cosign verify-blob-attestation", "cosign verify"),
    *("cosign verify-attestation", "cosign verify-attestation"),
    *(f"pull {IMAGE}", f"pull {PROXY}"),
]


def test_a_first_install_makes_every_change_in_order():
    site = Whole()
    assert site.run() == 0
    assert site.did == [
        *("update", "install", "update", "install", *FETCHED, "load", "up"),
        *("daemon-reload", "enable"),
    ]
    assert site.names() == ["host_checks", "questions", *list(install.HOOKS)[3:]]
    assert site.packages == {"exampled-ce", "examplejq", "tzdata", *RUNTIME}
    kept = site.json(FILES.state)["install_id"]
    assert site.json(FILES.state) == {
        **{"release": OWN, "version": "1.10.0", "example_image": IMAGE},
        **{"proxy_image": PROXY, "install_id": kept, "project": "example"},
        "updater": {"release": OWN, "sha256": SHA256},
    }
    # The install ID that the product was given is the one recorded.
    assert site.host.read(DATA).decode() == kept and len(kept) == 36
    sha256 = hashlib.sha256(SECRET).hexdigest()
    assert site.json(FILES.answers) == {
        "format": 1,
        "answers": {
            "public_name": "new.example.org",
            "key": {"file": str(KEY), "sha256": sha256},
        },
    }
    assert site.host.read(UPDATER) == ZIPAPP
    assert site.host.stat(UPDATER)[1] == selfupdate.MODE
    for name, text in UNITS.items():
        assert site.host.read(UNIT_DIR / name) == text.encode()
    assert site.host.stat(LAYOUT.work_dir) is None
    assert site.said.endswith(
        f"Example {OWN} is installed.\nSign in at https://new.example.org/\n"
    )
    assert [f"Step {n} of {LAST}: " in site.said for n in range(6, 16)] == [True] * 10
    # Said before the first step that can be silent for minutes.
    before, _, _ = site.said.partition("Step 6 of")
    assert "Leave this window open until it says that it is done.\n" in before
    (unchecked,) = [
        event["message"] for event in site.log() if "Not checked" in event["message"]
    ]
    assert "the database" in unchecked and "HTTPS" not in unchecked


def test_the_mark_comes_first_and_state_json_before_the_timer():
    site, seen = Whole(), []

    def noted(program):
        """``program``, noting what is saved as each change begins."""

        def fake(argv, call):
            begun = len(site.did)
            result = program(argv, call)
            saved = site.json(FILES.answers)
            now = ("install" in saved, site.json(FILES.state) is not None)
            seen.extend((did.split()[0], *now) for did in site.did[begun:])
            return result

        return fake

    for path in (APT_GET, TOOL.path, SYSTEMCTL):
        site.host.programs[str(path)] = noted(site.host.programs[str(path)])
    assert site.run() == 0
    before = ("update", "install") * 2 + ("pull", "pull", "load", "up", "daemon-reload")
    assert seen == [*((did, True, False) for did in before), ("enable", False, True)]


def test_a_repair_goes_through_every_step_and_keeps_the_data():
    site = installed()
    before, saved = site.settled(), site.json(FILES.answers)
    # What a repair is for: a unit changed, the updater's mode, and the
    # mark that a first install could not take out.
    site.put(FILES.answers, {**saved, "later": 1, "install": MARK})
    site.host.plant(UNIT_DIR / TIMER, b"[Timer]\n", mode=0o644)
    site.host.plant(UPDATER, ZIPAPP, mode=0o600)
    data = site.host.read(DATA)
    assert site.run() == 0
    assert site.did == [*FETCHED, "load", "up", "daemon-reload", "show", "enable"]
    assert site.host.read(DATA) == data
    assert site.json(FILES.answers) == {**saved, "later": 1}
    site.put(FILES.answers, saved)
    after = site.settled()
    del after[0][str(FILES.answers)], before[0][str(FILES.answers)]
    # The updater before it is kept as the previous copy.
    del after[0][f"{UPDATER}.previous"]
    assert after == before
    assert f"Example {OWN} is repaired.\n" in site.said
    assert "timer was off" not in site.said


@pytest.mark.parametrize(
    "on",
    [
        {"enabled": False, "active": False},
        {"enabled": True, "active": False},
        {"enabled": False, "active": True},
    ],
)
def test_a_repair_turns_the_timer_on_and_says_so(on):
    site = installed()
    site.on = on
    assert site.run() == 0
    assert site.on == {"enabled": True, "active": True}
    assert "The update timer was off, and this repair turned it on." in site.said
    assert "turn them off in the update settings" in site.said


# A run that stops anywhere is run again, and ends as one that did not.

# What each step's failure says; the last one's is only logged.
WHY = {
    6: "No space left on device",
    7: "/usr/bin/apt-get",
    8: "is not verified as signed by its release workflow",
    9: "The product could not be set up: the disk is full.",
    10: "The product could not be started: a container ended at once.",
    11: "Example runs, but is not healthy:\n- the site does not answer",
    12: "Telling systemd to read the units again failed: ",
    13: "No space left on device",
    14: "Turning the update timer on failed: ",
}
STEPS = range(install_steps.FIRST, LAST + 1)


@pytest.fixture(scope="module")
def whole():
    """What an uninterrupted first install leaves."""
    return installed().settled()


@pytest.mark.parametrize("how", ["refused", "signal", "killed"])
@pytest.mark.parametrize("repair", [False, True], ids=["install", "repair"])
@pytest.mark.parametrize("step", STEPS)
def test_a_run_stopped_at_any_step_is_finished_by_the_next(whole, step, repair, how):
    site = installed() if repair else Whole()
    if repair:
        site.packages -= {"tzdata", RUNTIME[1]}
        site.host.durable().remove(UNIT_DIR / TIMER)
    site.stops = (step, how)
    status = site.run()
    assert site.stops is None
    if how == "refused" and step == LAST:
        assert status == 0
        assert "the name cannot be read" in site.log()[-1]["message"]
        assert "could not be shown: see the install guide." in site.said
    elif how != "killed":
        assert status == (130 if how == "signal" else 2)
        ending = site.said[site.said.rindex("Step ") :]
        assert "othing was changed" not in ending
        assert (f"step {step} of" in ending) or step in FILES_ONLY
        assert "un the installer again" in ending
        if how == "refused":
            assert WHY[step] in ending
        # A signal does not cut a file's write short: step 13 is done then.
        done = step > 13 or (step == 13 and how == "signal")
        assert ("is not finished" in ending) is not done
        assert ("is installed, but" in ending) is done
        assert (site.json(FILES.state) is not None) is (done or repair)
    # The mark says that a first install began, until state.json is there.
    if not repair and site.json(FILES.state) is None and site.json(FILES.answers):
        assert site.json(FILES.answers)["install"]["release"] == OWN
    assert site.run() == 0, site.said
    assert site.settled() == whole


def test_a_run_killed_at_any_moment_is_finished_by_the_next(whole):
    """At every operation on a file and before and after every program, from
    ``host_checks`` to the end; and the install ID is never made a second
    time once it was saved."""
    site, first = Whole(), []

    def begins(context, kind):
        first.extend((len(site.host.operations), len(site.host.calls)))
        return []

    site.does["host_checks"] = begins
    assert site.run() == 0
    cuts = [("cut_at", at) for at in range(first[0], len(site.host.operations))]
    numbers = range(first[1], len(site.host.calls))
    cuts += [("killed_at", at) for at in itertools.product(numbers, (False, True))]
    assert len(cuts) > 200
    for cut in cuts:
        site = Whole()
        setattr(site.host, *cut)
        assert site.run() == "killed"
        saved = site.json(FILES.answers) or {}
        assert site.run() == 0, (cut, site.said)
        assert site.settled() == whole, cut
        if "install" in saved:
            assert site.json(FILES.state)["install_id"] == saved["install"]["id"], cut


# The endings.


def test_a_file_not_placed_yet_is_to_be_given_again():
    keep = "Keep each file you gave (the key), and give it again in the next run."
    for step, asked in ((8, True), (9, True), (10, False)):
        site = Whole(stops=(step, "refused"))
        assert site.run() == 2
        assert (keep in site.said) is asked
        assert "the key" in site.said and str(FROM) not in site.said


@pytest.mark.parametrize("how", ["refused", "signal", "killed"])
def test_a_repair_never_goes_on_with_the_old_file_after_it_was_given_a_new_one(how):
    """Its sha256 is saved and the old one still in use, so the next run asks
    for it again, whatever it is given in its place."""
    site, new = installed(), b"another-made-up-secret"
    site.host.plant(FROM, new, mode=0o600)
    site.stops = (8, how)
    site.run()
    assert site.json(FILES.answers)["unplaced"] == ["key"]
    before, nothing = site.tree(), PurePosixPath("/root/nothing.json")
    assert site.run("--yes") == 1
    assert "for the key may not be in place, so it must be given again." in site.said
    assert "- The key: Give the file again, or a copy of the one in" in site.said
    assert site.tree() == before and site.host.read(KEY) == SECRET
    # Nor does Enter keep the old one.
    site.put(nothing, {"format": 1, "answers": {}})
    site.host.answers = ["", ""]
    assert site.run("--answers", str(nothing)) == 1
    assert "Give the file again, or a copy of the one in place. Nothing" in site.said
    assert site.run() == 0 and site.host.read(KEY) == new
    # Once ``setup`` has placed one, it is kept, also after a later stop.
    site.host.plant(FROM, SECRET, mode=0o600)
    site.stops = (10, how)
    site.run()
    assert "unplaced" not in site.json(FILES.answers)
    assert site.run("--yes") == 0 and site.host.read(KEY) == SECRET


def test_the_whole_ending_of_a_first_install_and_of_a_repair():
    site = Whole(stops=(10, "refused"))
    site.run()
    assert site.said.endswith(
        "The product could not be started: a container ended at once. Put that "
        "right. Then run the installer again. The installation is not finished: "
        "this run stopped at step 10 of 15, starting Example. Do not delete "
        "anything it has made." + LOG
    )
    site = installed()
    site.stops = (10, "refused")
    site.run()
    assert site.said.endswith(
        "The repair is not finished: this run stopped at step 10 of 15, starting "
        "Example. The data is kept. The site may not work until a repair "
        "finishes." + LOG
    )
    # Nothing of the site was touched yet.
    site.stops = (6, "refused")
    site.run()
    assert "The data is kept." in site.said and "may not work" not in site.said


def test_after_a_change_too_a_products_own_advice_is_the_only_one():
    site, own = Whole(), HookFailed("the data is odd", advice="Ask for help.")
    for name, does in (("first_start", raises(own)), ("health", lambda *given: [own])):
        site.does = {name: does}
        assert site.run() == 2
        assert "the data is odd. Ask for help." in site.said
        # After it comes only where the log is.
        assert "Do not delete anything it has made. The whole run, " in site.said
        assert "right" not in site.said and "installer again" not in site.said


def test_a_full_disk_is_no_fault_of_the_installer():
    """Also in a hook, whose own error it then is."""
    full = OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))
    whole = (
        "If you can see the cause (a full disk, for example), put it right. Then "
        "run the installer again. If the same happens, report it at "
        "https://example.org/report."
    )
    for stops, does in (((13, "refused"), {}), (None, {"setup": raises(full)})):
        site = Whole(stops=stops)
        site.does.update(does)
        assert site.run() == 2
        assert "No space left on device" in site.said and whole in site.said
        assert "fault" not in site.said


def test_a_network_fault_is_tried_again_before_it_is_reported():
    site = Whole(stops=(8, "refused"))
    site.run()
    assert site.said.endswith(
        "give it again in the next run. A network fault can look the same, so run "
        "the installer again before you report it." + LOG
    )


def test_a_log_that_could_not_be_opened_is_not_named():
    site = Whole(stops=(10, "refused"))
    site.host.plant_dir(LAYOUT.log.parent)
    site.host.plant_dir(LAYOUT.log)
    assert site.run() == 2
    assert "stopped at step 10" in site.said and LOG not in site.said


def test_answers_that_cannot_be_saved_leave_the_server_unchanged():
    # As large as the file may be, before the key's own entry.
    room = records.LIMIT - len(json.dumps({**MARKED, "later": ""})) - 1
    site = Whole(saved={**MARKED, "later": "x" * room})
    before = site.tree()
    assert site.run() == 1
    ending = site.said.splitlines()[-1]
    assert ending.startswith(f"The answers cannot be saved in {FILES.answers}: ")
    assert "Nothing was changed." in ending and site.tree() == before


def test_a_products_words_that_nothing_was_changed_are_not_repeated_after_a_change():
    site = Whole()
    site.does["setup"] = raises(Refused("The disk is odd. Nothing was changed. Ask."))
    assert site.run() == 2
    assert "\nThe disk is odd. Ask. The installation is not finished: " in site.said
    again = "Put the cause right, then run the installer again."
    assert site.said.endswith(again + LOG)


@pytest.mark.parametrize(("command", "said"), [("update", False), ("install", True)])
def test_a_signal_during_a_package_install_says_how_to_finish_dpkgs_work(command, said):
    site = Whole()
    apt = site.apt

    def stopped(argv, call):
        if argv[3] == command:
            site.fake.handler(signal.SIGHUP)
            site.supervisor.check()
        return apt(argv, call)

    site.host.programs[str(APT_GET)] = stopped
    assert site.run() == 129
    assert ("sudo dpkg --configure -a" in site.said) is said
    assert "step 7 of 15" in site.said
    # An install that ended well leaves nothing to finish.
    site = Whole(stops=(8, "signal"))
    assert site.run() == 130 and "dpkg" not in site.said


def test_a_failure_nobody_foresaw_says_what_to_do():
    site = Whole()

    def broken(*arguments):
        raise OSError(errno.EIO, os.strerror(errno.EIO))

    site.host.programs[str(SYSTEMCTL)] = broken
    assert site.run() == 2
    assert "If you can see the cause (a full disk, for" in site.said
    assert "Put that right. Then" not in site.said


def test_a_call_that_cannot_be_watched_ends_with_what_to_do():
    site = Whole()
    site.does["first_start"] = raises(Unwatched("up"))
    assert site.run() == 2
    again = "has made. Run the installer again to finish."
    assert site.said.endswith(again + LOG)


def raises(error):
    """A hook that raises ``error``."""

    def hook(context, *inputs):
        raise error

    return hook


# The site asked through HTTPS (HT-R-027, #3676): ``https.check``'s own tries
# and words are ``test_https``'s.


def asked(site):
    """How often the site's page was asked for, since ``answering``."""
    return [argv[-1] for argv in site.host.curl.calls].count(PAGE)


def answering(site, answer):
    """The site's page answers ``answer`` from now on."""
    site.host.curl.defaults[PAGE] = answer
    site.host.curl.calls.clear()


@pytest.mark.parametrize("repair", [False, True], ids=["install", "repair"])
def test_the_page_is_asked_once_after_health_and_before_the_updater(repair):
    site, seen = installed() if repair else Whole(), []
    answering(site, scripted())
    curl = site.host.programs[str(CURL)]

    def noted(argv, call):
        if argv[-1] == PAGE:
            seen.append((site.names()[-2:], list(site.did)))
            # As a product's check of every call may tell it.
            assert https.asks_page(argv) and not call.locks
        return curl(argv, call)

    site.host.programs[str(CURL)] = noted
    assert site.run() == 0
    (((*last,), did),) = seen
    assert last == ["health", "page"] and did[-1] == "up"
    assert asked(site) == 1
    waits = f"Trying to open {PAGE} from this server, for about 5 minutes at most. "
    assert waits in site.said
    assert f"The site answers through HTTPS on this server: {PAGE}.\n" in site.said


def test_a_product_that_is_not_healthy_is_not_asked_for_its_page():
    site = Whole(stops=(11, "refused"))
    assert site.run() == 2
    assert "page" not in site.names() and asked(site) == 0


CERTIFICATE = scripted(60, said=b"curl: (60) no certificate\n", code=b"000")


LATE = "A new certificate can take longer: wait ten minutes."
AGAIN = "Then run the installer again."
REPEATED = (
    f"If you can see the cause (a full disk, for example), put it right. {AGAIN} "
    "If the same happens, report it at https://example.org/report."
)
ADVICE, TLS = {"page_advice": "Look at port 80."}, https.WORDS[60]


@pytest.mark.parametrize(
    ("answer", "repair", "changes", "why", "remedy"),
    [
        (DOWN, False, ADVICE, "it answered HTTP 503, not 200 (a", REPEATED),
        (CERTIFICATE, False, {}, TLS, f"{LATE} {AGAIN}"),
        (CERTIFICATE, True, ADVICE, TLS, f"{LATE} Look at port 80. {AGAIN}"),
    ],
    ids=["503", "certificate", "certificate, with advice, in a repair"],
)
def test_a_page_that_never_answers_stops_the_run_before_it_is_recorded(
    whole, answer, repair, changes, why, remedy
):
    site = installed() if repair else Whole()
    site.changes.update(changes)
    before, begun = site.json(FILES.state), site.fake.clock
    answering(site, answer)
    assert site.run() == 2
    # Five minutes of tries, ten seconds apart; said once a minute.
    assert site.fake.clock - begun == 300 and asked(site) == 31
    assert site.said.count("is not ready yet: ") == 5
    assert "is not ready yet: " in site.said.partition(" at most. ")[2]
    logged = [e for e in site.log() if "is not ready yet: " in e["message"]]
    assert len(logged) == 5
    what = "Example runs, but its site did not open from here. "
    ending = site.said[site.said.rindex(what) :]
    assert ending.startswith(f"{what}{PAGE} failed the check: {why}")
    assert f" Tries: 31, in 300 s. {remedy} The " in ending
    assert "step 11 of 15" in ending
    # Nothing is recorded, no updater is there, and nothing was started again.
    assert site.json(FILES.state) == before
    assert (site.host.read(UPDATER) is None) is not repair
    assert site.did[-1] == "up" and site.did.count("up") == 1
    # The next run asks again, and finishes.
    answering(site, scripted())
    assert site.run() == 0 and asked(site) == 1
    assert site.settled() == whole


def test_a_certificate_that_comes_while_the_run_waits_is_enough(whole):
    site = Whole()
    curl, tries = site.host.programs[str(CURL)], []

    def later(argv, call):
        if argv[-1] == PAGE:
            tries.append(site.fake.clock)
            answer = CERTIFICATE if len(tries) < 20 else scripted()
            site.host.curl.defaults[PAGE] = answer
        return curl(argv, call)

    site.host.programs[str(CURL)] = later
    assert site.run() == 0
    assert tries[-1] - tries[0] == 190
    assert site.said.count("is not ready yet: ") == 4
    assert site.settled() == whole


def test_a_signal_while_it_waits_ends_the_run_at_once_with_nothing_recorded(whole):
    site = Whole()
    answering(site, DOWN)
    begun = site.fake.clock
    site.fake.signals_at.append((begun + 127, signal.SIGTERM))
    assert site.run() == 143
    assert site.fake.clock == begun + 127 and asked(site) == 13
    assert site.json(FILES.state) is None and site.host.read(UPDATER) is None
    ending = site.said[site.said.rindex("Stopped by signal") :]
    assert "step 11 of 15" in ending and "Run the installer again to finish." in ending
    answering(site, scripted())
    assert site.run() == 0
    assert site.settled() == whole


def test_an_address_that_is_no_page_is_the_installers_fault():
    site = Whole()
    site.does["page"] = "http://new.example.org/"
    assert site.run() == 2
    assert "This installer is faulty (the address that page gave: not a" in site.said
    assert "Report it" in site.said and "Trying to open" not in site.said
    assert asked(site) == 0 and site.json(FILES.state) is None


# What is verified before it is used (HT-R-017).


def test_nothing_of_the_release_is_used_before_it_is_verified():
    site = Whole()
    site.run()
    assert site.contexts["runtime"].target is None
    first = site.did.index(f"pull {IMAGE}")
    assert site.did[:first][-4:] == FETCHED[:4]
    for name in ("fetch", "setup", "first_start", "health", "page", "handoff"):
        target = site.contexts[name].target
        assert (target.tag, target.image) == (OWN, IMAGE)
        assert target.paired == {"proxy_image": PROXY}
    ((_, _, references),) = [c for c in site.called if c[0] == "fetch"]
    assert references == (IMAGE, PROXY)


def other_updater(site):
    """The image holds an updater that the record does not name."""

    def hook(context, answers, references):
        context.store.write(TAKEN, b"PK another")
        return TAKEN

    site.does["fetch"] = hook


@pytest.mark.parametrize(
    ("spoil", "words"),
    [
        (lambda site: setattr(site, "image", PROXY), "is not verified as signed"),
        (lambda site: setattr(site, "bundled", b"x"), "is not verified as signed"),
        (lambda site: site.record.pop("updater"), "does not name its updater."),
        (lambda site: site.record.pop("proxy_image"), "not name its proxy_image."),
        (lambda site: site.record.update(version="1.9.0"), "for version 1.9.0"),
        (
            lambda site: site.does.update(
                fetch=raises(HookFailed("the image is not the one of its digest"))
            ),
            "could not be fetched: the image is not the one of its digest.",
        ),
        (other_updater, "is not the one that its release record names"),
        (lambda site: site.does.update(fetch=None), "faulty (fetch gave no path"),
    ],
)
def test_a_release_that_does_not_verify_stops_before_setup(spoil, words):
    site = Whole()
    spoil(site)
    site.boot(site.host)
    assert site.run() == 2
    assert words in site.said and "step 8 of 15" in site.said
    assert "setup" not in site.names() and site.json(FILES.state) is None
    assert site.host.read(DATA) is None and site.host.read(UPDATER) is None
    # Nobody can put a wrong release right on this server.
    assert ("Put that right" in site.said) is ("could not be fetched" in words)
    assert "eport it" in site.said or "Put that right" in site.said


# The mark, and a newer installer.


def test_a_newer_installer_goes_on_and_says_so_in_the_mark_first():
    site = Whole(
        saved={**MARKED, "install": {**MARK, "began": OLDER, "release": OLDER}}
    )
    site.stops = (7, "refused")
    assert site.run() == 2
    assert site.json(FILES.answers)["install"] == {
        **{"id": "an id", "began": OLDER, "release": OWN}
    }
    # The hooks see both, on every later run too.
    assert site.run() == 0
    for name in ("host_checks", "runtime", "setup", "first_start"):
        assert site.contexts[name].record == {"began": OLDER, "release": OWN}
    assert site.json(FILES.state)["install_id"] == "an id"


# What each hook may do.


@pytest.mark.parametrize("there", [(), RUNTIME[:1], RUNTIME])
def test_runtime_installs_what_is_missing_from_its_own_source(there):
    """Through the layer, some of it there from a run that stopped; its
    holder accepts the call without a word from the product's ``holds``."""
    site = Whole()
    site.packages |= {*there}

    def runtime(context, answers, platform, layer):
        assert answers["public_name"].value == "new.example.org"
        assert platform == platforms.UBUNTU_2404
        assert layer.install(RUNTIME) == RUNTIME[len(there) :]

    site.does["runtime"] = runtime
    assert site.run() == 0, site.said


def test_runtime_installs_no_package_the_product_does_not_name():
    site = Whole()
    site.does["runtime"] = lambda *given: given[-1].install(["telnetd"])
    assert site.run() == 2
    assert "This installer is faulty (apt-get install is no call it may" in site.said
    assert "telnetd" not in site.packages


def test_only_a_repairs_hooks_are_given_a_release_in_state():
    """How a changing hook tells the two apart."""
    site, seen = Whole(stops=(10, "refused")), []
    fetches = site.fetches

    def noted(context, *given):
        seen.append(context.state.get("release"))
        return fetches(context, *given)

    site.does["fetch"] = noted
    assert [site.run() for _ in range(3)] == [2, 0, 0]
    assert seen == [None, None, OWN]


def test_handoff_is_told_a_repair_from_a_first_install_too():
    """By then ``state.json`` is written, but the hook's state is not it."""
    site, seen = Whole(), []

    def noted(context, answers):
        seen.append((context.state.get("release"), context.target.tag))
        return []

    site.does["handoff"] = noted
    assert [site.run(), site.run()] == [0, 0]
    assert seen == [(None, OWN), (OWN, OWN)]


@pytest.mark.parametrize(("name", "limit"), [("health", 300), ("setup", 600)])
def test_a_hook_may_wait_within_its_limit(name, limit):
    site, seen = Whole(), []
    usual = getattr(site, {"health": "is_healthy", "setup": "sets_up"}[name])

    def waits(context, answers):
        begun = site.fake.clock
        seen.append(context.pause(10))
        assert site.fake.clock == begun + 10
        site.fake.clock += 40
        seen.append(context.pause(5))
        seen.append(context.pause(9999))
        assert site.fake.clock == begun + limit
        return usual(context, answers)

    # What it still calls, ``setup``'s, is refused, and nothing waits longer.
    site.does[name] = waits
    assert site.run() == (0 if name == "health" else 2)
    assert seen == [limit - 10, limit - 55, 0]


def test_a_signal_ends_a_hooks_wait_at_once():
    site = Whole()
    site.does["health"] = lambda context, answers: context.pause(100) and []
    site.fake.signals_at.append((site.fake.clock + 27, signal.SIGTERM))
    begun = site.fake.clock
    assert site.run() == 143
    assert site.fake.clock == begun + 27
    assert "step 11 of 15" in site.said and site.json(FILES.state) is None


def test_a_program_that_is_not_there_after_the_packages_stops_the_run():
    site = Whole()
    site.does["runtime"] = lambda context, *given: context.store.remove(PLAIN.path)
    assert site.run() == 2
    assert f"{PLAIN.path} is not" in site.said and "step 7 of 15" in site.said
    assert "fetch" not in site.names()


def test_a_changing_hook_has_its_own_limit_for_all_its_calls():
    site = Whole()

    def slow(context, answers):
        site.call(context, "load")
        site.fake.clock += 590
        site.call(context, "load")
        site.fake.clock += 20
        site.call(context, "load")

    site.does["setup"] = slow
    assert site.run() == 2
    assert "set up: its time limit of 600 s has run out." in site.said
    limits = [call.limit for call in site.host.calls if call.what == "load"]
    assert limits == [60, 10]


@pytest.mark.parametrize(
    "fields", [None, {"release": NEWER}, {"install_id": "x"}, {"proxy_image": "x"}]
)
def test_setup_may_not_write_the_cores_fields(fields):
    site = Whole()
    site.does["setup"] = lambda context, answers: fields
    assert site.run() == 2
    assert "faulty (setup gave no fields of its own for state.json)" in site.said
    assert site.json(FILES.state) is None


@pytest.mark.parametrize(
    "lines", ["one text", raises(KeyError("name")), raises(HookFailed("no"))]
)
def test_a_handoff_that_fails_is_only_logged(lines):
    site = Whole()
    site.does["handoff"] = lines
    assert site.run() == 0
    assert site.said.endswith(
        f"Example {OWN} is installed.\nWhat to do next could not be shown: see the "
        "install guide.\n"
    )
    assert site.log()[-1]["message"].startswith("handoff's lines are not whole: ")


# The updater (HT-R-028, HT-R-048).


def test_a_repair_keeps_a_newer_updater_with_its_units():
    site = installed()
    newer = b"PK a newer updater"
    identity = {"release": NEWER, "sha256": hashlib.sha256(newer).hexdigest()}
    site.host.plant(UPDATER, newer, mode=0o755)
    site.host.plant(UNIT_DIR / TIMER, b"[Timer]\n# newer\n", mode=0o644)
    site.put(FILES.state, {**site.json(FILES.state), "updater": identity})
    assert site.run() == 0
    assert site.host.read(UPDATER) == newer
    assert site.host.read(UNIT_DIR / TIMER) == b"[Timer]\n# newer\n"
    assert site.json(FILES.state)["updater"] == identity
    assert f"The updater of {NEWER} is installed, a newer one: it stays." in site.said


def test_a_repair_replaces_an_older_updater_and_keeps_it_as_the_previous_one():
    site = installed()
    older = b"PK an older updater"
    identity = {"release": OLDER, "sha256": hashlib.sha256(older).hexdigest()}
    site.host.plant(UPDATER, older, mode=0o755)
    site.put(FILES.state, {**site.json(FILES.state), "updater": identity})
    assert site.run() == 0
    assert site.host.read(UPDATER) == ZIPAPP
    assert site.host.read(selfupdate.previous_of(UPDATER)) == older
    assert site.json(FILES.state)["updater"]["release"] == OWN


# Held calls and the installer's own file.


def test_every_change_runs_under_a_holder_that_keeps_two_locks():
    site = Whole()
    kept = []

    def runs(argv, call):
        kept.append(len(call.locks))
        # Killed now, this run would leave its holder these two locks.
        assert site.locked() == list(LOCKS)
        return site.example(argv, call)

    site.host.programs[str(TOOL.path)] = runs
    # ufw, active, is opened too.
    site.host.plant(UFW, b"\x7fELF", mode=0o755)
    assert site.run() == 0, site.said
    made = site.changes_made()
    names = [argv[0].rpartition("/")[2] + " " + argv[1] for argv in made]
    assert names == [
        *("apt-get -o", "apt-get -o", "ufw allow", "apt-get -o", "apt-get -o"),
        *("exampled pull", "exampled pull", "exampled load", "exampled up"),
    ]
    for call in site.host.calls:
        if call.locks:
            assert len(call.locks) == 2
            assert call.argv[:3] == ("/usr/bin/python3", "-IS", str(site.file))
    assert set(kept) == {0, 2}  # its version is only asked


def test_a_hook_may_run_no_call_its_holder_would_refuse():
    site = Whole()
    site.does["setup"] = lambda context, answers: site.call(context, "rm", "-rf")
    assert site.run() == 2
    # Nobody on the server can put that right.
    assert "(rm is no call it may make: /usr/bin/exampled rm -rf). R" in site.said
    assert "Report it: nothing on" in site.said and "Put that" not in site.said
    assert "rm -rf" not in site.did


APT = ("/usr/bin/apt-get", "-o", "DPkg::Lock::Timeout=600")
INSTALL = distro.apt_call("install", 600).argv


@pytest.mark.parametrize(
    ("argv", "accepted"),
    [
        ((*APT, "update", "-q"), True),
        ((*INSTALL, "examplejq", "tzdata"), True),
        ((*INSTALL, *RUNTIME), True),
        ((*INSTALL, RUNTIME[1]), True),
        ((*INSTALL, RUNTIME[1], "telnetd"), False),
        ((*INSTALL, "examplejq", "telnetd"), False),
        ((*INSTALL,), False),
        ((*APT, "remove", "examplejq"), False),
        ((*INSTALL, "--allow-unauthenticated"), False),
        ((str(UFW), "allow", distro.UFW_PORTS), True),
        ((str(UFW), "disable"), False),
        ((str(TOOL.path), "up"), True),
        ((str(TOOL.path), "rm"), False),
        (("/bin/sh", "-c", "id"), False),
    ],
)
def test_the_holder_mode_runs_only_the_installers_own_calls(
    monkeypatch, argv, accepted
):
    """``main`` with a holder's arguments, over the fake machine: the two
    locks are proved, then the call."""
    site, given = Whole(), {}
    store = site.host.durable()
    for path in (EXAMPLE.locks.deployment, SERVER_LOCK):
        store.close(store.open_lock(path))
    fake = Holding()
    for fd, path in enumerate((EXAMPLE.locks.deployment, SERVER_LOCK), start=3):
        fake.inherited[fd] = (store.lstat(path), frozenset({"exclusive"}))
    ran, errors = [], io.StringIO()

    def holder(arguments, hold, check):
        given["check"] = check
        stream = io.StringIO
        return hold(arguments, fake, store, {}, stream, errors=errors)

    monkeypatch.setattr(entry, "start", lambda: None)
    monkeypatch.setattr(entry, "holder", holder)
    monkeypatch.setattr(
        locks.Holder, "run", lambda self, call: ran.append(call.argv) or 0
    )
    arguments = [locks.HOLD, "a step", "5.0", "1.0", *argv]
    status = install.main(site.product(), OWN, arguments, (), "the check")
    assert given["check"] == "the check"
    if accepted:
        assert (status, ran) == (0, [tuple(argv)])
    else:
        assert (status, ran) == (install.USAGE_STATUS, [])
        assert errors.getvalue().startswith("parishkit-example-install hold is for")
        assert errors.getvalue().endswith("Nothing was run.\n")


def test_main_runs_the_installer_over_the_real_machines_parts(monkeypatch):
    site, given = Whole(), []
    monkeypatch.setattr(entry, "start", lambda: given.append("start"))

    def machine(check, held):
        given.append((check, held))
        return site.host, Supervisor(Fake(), None, held=())

    monkeypatch.setattr(entry, "machine", machine)
    launcher = ("/usr/bin/python3", "-IS", site.file)
    arguments = ["--check-host"]
    assert install.main(site.product(), OWN, arguments, launcher, "check") == 0
    assert given == ["start", ("check", LAYOUT.held_programs)]


def test_an_installer_replaced_while_a_question_waited_changes_nothing():
    site = Whole()

    def replace(what):
        if what == "the confirmation":
            store = site.host.durable()
            store.write(PurePosixPath(site.file), b"PK another installer", mode=0o600)

    site.host.during = replace
    site.host.answers = ["y"]
    assert site.run("--answers", str(GIVEN)) == 1
    assert "is no longer the file this run was started from. Nothing" in site.said
    assert site.json(FILES.answers) is None and site.did == []


def test_the_log_is_rotated_once_the_locks_are_held(monkeypatch):
    site, held = Whole(), []
    monkeypatch.setattr(install.flow, "LOG_CAP", 1)
    rotate = install.flow.Run.rotate

    def noted(run):
        held.append(site.locked())
        rotate(run)

    monkeypatch.setattr(install.flow.Run, "rotate", noted)
    assert site.run() == 0
    assert held == [list(LOCKS)]
    assert "The install log was rotated" in site.said


def test_its_calls_of_systemd_are_the_ones_it_names():
    site = installed()
    site.run()
    asked = {c.argv for c in site.host.calls if c.argv[0] == str(SYSTEMCTL)}
    active = (str(SYSTEMCTL), "is-active", "exampled.service")
    assert asked - {active} == install_steps.systemd_calls("example")
