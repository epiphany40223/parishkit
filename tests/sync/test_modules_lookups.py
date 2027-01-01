"""Check now: a page asks a service what the entities that config refers to
are called (#2217; modules spec, "Lookups").

Nothing here asks a real service, and no thread is started but where a test
says so: ``asked`` holds each lookup until the test lets it run, and
``reader`` answers it.
"""

import ast
import dataclasses
import json
import logging
import re
import subprocess
import sys
import threading
import time
import traceback
import types
from pathlib import Path

import pytest
from django.contrib.auth.models import AnonymousUser
from django.urls import reverse

from parishkit.sync.modules import lookups, names, references, registry, schema, storage
from parishkit.sync.modules.lookups import Answer, Failed, Refused
from parishkit.sync.modules.manifest import ManifestError, check
from parishkit.sync.modules.names import Found
from parishkit.sync.modules.references import Use
from parishkit.sync.secrets import credentials, slots

from .fake_module.planned import CALENDARS, DOWNLOAD, GROUPS, PATHS
from .leaks import leaked
from .test_modules_hooks import add
from .test_modules_table import SCRIPT, body, words
from .test_slots import SERVICE_ACCOUNT

MODULE = "calendars"
ADMIN = "admin@example.org"
PAGE = f"/modules/{MODULE}/"
CHECK = f"{PAGE}calendars/check/"
REGION = {**SCRIPT, "X-ParishKit-Region": "ct-check-calendars"}
POLL = {**SCRIPT, "X-ParishKit-Region": "ct-checking-calendars"}
ROOM = Use("calendar", "room-1@example.org")
HALL = Use("calendar", "hall@example.org")
CHECKING = "Checking Google Calendar…"
PRIVATE = "Jane Doe's hospital visits"

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def planned(settings):
    """Install the planned modules, with no lookup remembered."""
    settings.SYNC_MODULES = PATHS
    lookups.reset()
    yield
    lookups.reset()


@pytest.fixture
def asked(monkeypatch):
    """Each lookup begun, as the arguments of its ``run``, not yet run."""
    begun = []
    monkeypatch.setattr(lookups, "begin", lambda *args: begun.append(args))
    monkeypatch.setattr(lookups, "_threads", 0)
    return begun


@pytest.fixture
def reader(monkeypatch):
    """What the calendars' reader answers, or raises; and what it was asked."""

    class Reader:
        answer = Answer({ROOM.id: Found("Room 1")})
        calls = []

    def read(credential, ids, ends):
        """Answer as the test says."""
        Reader.calls.append((credential, ids, ends))
        if isinstance(Reader.answer, Exception):
            raise Reader.answer
        return Reader.answer

    Reader.calls = []
    monkeypatch.setattr(sys.modules[__name__], "fake_read", read, raising=False)
    monkeypatch.setitem(lookups.READERS, "calendar", f"{__name__}.fake_read")
    return Reader


@pytest.fixture
def clock(monkeypatch):
    """A clock the test moves on, in seconds."""
    now = [1000.0]
    fake = types.SimpleNamespace(monotonic=lambda: now[0])
    monkeypatch.setattr(lookups, "time", fake)
    return now


def connect():
    """Choose a (made-up) Google credential for the module."""
    name, errors = credentials.save(
        "google_service_account",
        {"key_json": json.dumps(SERVICE_ACCOUNT), "subject": ADMIN},
        label="Google",
        actor=ADMIN,
    )
    assert errors == {}
    slots.bind(MODULE, "google", name, actor=ADMIN)


def begin(kind="calendar", module=MODULE):
    """Start a lookup of one calendar."""
    return lookups.start(module, kind, [ROOM.id], "credential")


def press(client, **extra):
    """Press Check now."""
    return client.post(CHECK, headers={**REGION, **extra})


def told(response):
    """How the check stands, as an answer says it: its state and words."""
    found = re.search(r'data-ct-check="(\w+)">([^<]*)<', body(response))
    return found.groups() if found else None


def poll_address(response):
    """Where an answer says to ask again."""
    found = re.search(r'data-poll="([^"]+)"', body(response))
    return found[1].replace("&amp;", "&") if found else None


def message(response):
    """A refusal's words."""
    return response.json()["message"]


# ---- Manifests -------------------------------------------------------------


@pytest.mark.parametrize(
    "manifest, changes, wrong",
    [
        (CALENDARS, {"lookups": {}}, "must name the credential slot for calendar"),
        (CALENDARS, {"lookups": []}, "lookups must map"),
        (CALENDARS, {"lookups": {"calendar": "other"}}, "names no credential slot"),
        (CALENDARS, {"lookups": {"calendar": ["google"]}}, "names no credential slot"),
        (
            CALENDARS,
            {"lookups": {"calendar": "google", "cc_list": "google"}},
            "'cc_list', which",
        ),
        (
            CALENDARS,
            {"credentials": {"google": slots.Slot(("api_key",), "Key")}},
            "can't be used to look up 'calendar'",
        ),
        (
            GROUPS,
            {"lookups": {"google_group": "google", "ps_ministry": "google"}},
            "'ps_ministry', which",
        ),
    ],
)
def test_a_manifest_says_which_slot_looks_its_references_up(manifest, changes, wrong):
    """All of them, and no others: ParishSoft's go by Sync's own slot."""
    check(manifest)
    with pytest.raises(ManifestError, match=wrong):
        check(dataclasses.replace(manifest, **changes))


def test_only_kinds_with_a_reader_can_be_checked():
    """The other kinds come with their own readers."""
    node = schema.collections(registry.tree(MODULE))["calendars"].item
    assert lookups.kinds_for(CALENDARS, node) == [("calendar", MODULE, "google")]
    node = schema.collections(registry.tree(GROUPS.name))["rules"].item
    assert lookups.kinds_for(GROUPS, node) == []
    assert schema.collections(registry.tree(DOWNLOAD.name)) == {}


# ---- The credential --------------------------------------------------------


def test_a_lookup_gets_the_credential_of_a_module_that_is_off(
    signed_in, django_user_model
):
    """As a module is set up before it is turned on, but only for an
    administrator who is signed in; a job gets nothing then."""
    connect()
    administrator = django_user_model.objects.get()
    assert not storage.is_enabled(MODULE)
    value = slots.value_for_lookup(administrator, MODULE, "google")
    assert json.loads(value)["subject"] == ADMIN
    with pytest.raises(slots.SlotUnavailable):
        slots.value_for(MODULE, "google")
    other = django_user_model.objects.create(username="other")
    for user in (AnonymousUser(), other):
        with pytest.raises(PermissionError):
            slots.value_for_lookup(user, MODULE, "google")
    with pytest.raises(slots.UnknownSlot):
        slots.value_for_lookup(administrator, MODULE, "nothing")


def test_only_the_pages_use_value_for_lookup():
    """So no job can read a credential of a module that is off."""
    source = Path(slots.__file__).parents[1]
    users = {
        str(path.relative_to(source))
        for path in source.rglob("*.py")
        for node in ast.walk(ast.parse(path.read_text()))
        if "value_for_lookup" in (getattr(node, "attr", ""), getattr(node, "name", ""))
    }
    assert users == {"modules/views.py", "secrets/slots.py"}


def test_no_client_library_is_loaded_until_a_lookup_needs_it():
    """The portal's pages load neither google-auth nor the reader."""
    script = (
        "import django, sys; django.setup();"
        "import parishkit.sync.modules.urls;"
        "print([m for m in sys.modules if m.startswith('google.')"
        " or m.endswith('google_calendar')])"
    )
    done = subprocess.run(
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        check=True,
        env={
            "DJANGO_SETTINGS_MODULE": "parishkit.sync.settings.test",
            "PYTHONPATH": str(Path(slots.__file__).parents[3]),
        },
    )
    assert done.stdout.strip() == "[]"


# ---- One lookup at a time, and not too often -------------------------------


def test_a_second_person_joins_the_lookup_that_is_out(asked, clock):
    """One is asked of each module's kind at a time."""
    first = begin()
    assert begin() is first and lookups.out(MODULE, "calendar") is first
    assert begin(module="rosters") is not first
    assert len(asked) == 2


def test_a_service_is_not_asked_again_at_once(asked, reader, clock):
    """However the last lookup ended."""
    first = begin()
    lookups.run(*asked[0])
    assert first.state == lookups.DONE
    clock[0] += 10.5
    with pytest.raises(Refused, match=r"asked a moment ago\. Try again in 20 seconds"):
        begin()
    clock[0] += 19.5
    assert begin() is not first


def test_a_hung_lookup_ends_for_the_person(asked, reader, clock):
    """Its late answer is dropped, and doesn't touch the next one."""
    first = begin()
    clock[0] += lookups.SECONDS
    assert lookups.out(MODULE, "calendar") is None
    assert first.state == lookups.FAILED
    assert first.words == (
        "Google Calendar didn't answer within 30 seconds. Nothing was changed."
    )
    second = begin()
    names.register({ROOM})
    lookups.run(*asked[0])
    assert second.state == lookups.RUNNING and first.state == lookups.FAILED
    assert references.broken({ROOM}) is None


def test_hung_threads_are_never_more_than_a_few(asked, reader, clock):
    """The next lookup waits for one to end."""
    for _ in range(lookups.THREADS):
        begin()
        clock[0] += lookups.SECONDS
    with pytest.raises(Refused, match="still waiting for earlier checks"):
        begin()
    lookups.run(*asked[0])
    assert begin().state == lookups.RUNNING


def test_few_lookups_are_remembered(asked, clock, monkeypatch):
    """The oldest are forgotten."""
    monkeypatch.setattr(lookups, "THREADS", 1000)
    first = begin()
    for _ in range(lookups.KEPT):
        clock[0] += lookups.SECONDS
        begin()
    assert len(lookups._lookups) == lookups.KEPT
    assert lookups.find(MODULE, first.id) is None


def test_a_lookup_that_cant_start_is_over(monkeypatch):
    """And leaves no thread counted."""

    def fail(*args):
        """No thread can be had."""
        raise RuntimeError("can't start new thread")

    monkeypatch.setattr(lookups, "begin", fail)
    monkeypatch.setattr(lookups, "_threads", 0)
    lookup = begin()
    assert (lookup.state, lookup.words) == (lookups.FAILED, lookups.BROKEN)
    assert lookups._threads == 0


def test_an_answer_is_stored_in_a_thread_of_its_own(monkeypatch, reader):
    """Which is a daemon, so that a hung one never holds up a stop."""
    seen = []
    done = threading.Event()

    def attempt(lookup, ids, credential):
        """Note the thread."""
        seen.append(threading.current_thread())
        done.set()
        return "done"

    monkeypatch.setattr(lookups, "attempt", attempt)
    begin()
    assert done.wait(10)
    seen[0].join(10)
    assert seen[0].daemon and seen[0] is not threading.main_thread()
    assert lookups._threads == 0


# ---- What is stored and said -----------------------------------------------


def test_an_answer_names_what_config_refers_to(asked, reader, caplog):
    """Never as the whole list: a calendar it doesn't mention stays as it
    was."""
    names.register({ROOM, HALL})
    reader.answer = Answer({ROOM.id: Found("Room 1")}, unsure=1)
    with caplog.at_level(logging.INFO, logger="parishkit.sync"):
        lookup = begin()
        lookups.run(*asked[0])
    assert references.name(ROOM) == "Room 1"
    found = references.broken({ROOM, HALL})
    assert found.missing == set() and found.unchecked == {HALL}
    assert lookup.words == (
        "Checked. Google Calendar gave no clear answer about 1 calendar."
    )
    (record,) = [r for r in caplog.records if r.name == lookups.__name__]
    assert "calendar names in Google Calendar: 1 found, 0 not found" in (
        record.getMessage()
    )


def test_a_calendar_google_doesnt_have_is_missing(asked, reader):
    """Only when it says so of that one."""
    names.register({ROOM, HALL})
    time.sleep(0.001)
    reader.answer = Answer({HALL.id: Found("Hall")}, gone={ROOM.id})
    lookup = begin()
    lookups.run(*asked[0])
    assert references.broken({ROOM, HALL}).missing == {ROOM}
    assert lookup.words == "Checked with Google Calendar."


@pytest.mark.parametrize(
    "error, said",
    [
        (Failed("Google refused it."), "Google refused it."),
        (ValueError(PRIVATE), lookups.BROKEN),
    ],
)
def test_a_failure_says_nothing_of_the_answer(
    signed_in, asked, reader, caplog, error, said
):
    """Nor of the credential: not in the log, on the page or in a
    traceback."""
    connect()
    add(MODULE, "calendars", calendar=ROOM.id)
    error.__cause__ = ValueError(PRIVATE, SERVICE_ACCOUNT["private_key"])
    reader.answer = error
    with caplog.at_level(logging.DEBUG):
        started = press(signed_in)
        lookups.run(*asked[0])
        answer = signed_in.get(poll_address(started), headers=POLL)
    assert told(answer) == ("failed", said)
    page = body(signed_in.get(PAGE))
    seen = "\n".join(
        [
            page,
            body(answer),
            *(record.getMessage() for record in caplog.records),
            *(
                "".join(traceback.format_exception(*record.exc_info))
                for record in caplog.records
                if record.exc_info
            ),
        ]
    )
    for hidden in (PRIVATE, SERVICE_ACCOUNT["private_key"]):
        assert leaked(hidden.encode(), seen) == []
    assert references.broken({ROOM}) is None


def test_an_update_drops_the_answer(asked, reader, maintenance_flag):
    """The barrier came up while the service was asked."""
    names.register({ROOM})
    lookup = begin()
    maintenance_flag.touch()
    lookups.run(*asked[0])
    assert (lookup.state, lookup.words) == (lookups.FAILED, lookups.UPDATING)
    assert references.broken({ROOM}) is None


# ---- On the page -----------------------------------------------------------


def test_the_notice_says_before_the_first_check_that_nothing_was(signed_in):
    """Where the page can ask; with the credential to choose first."""
    add(MODULE, "calendars", calendar=ROOM.id)
    html = body(signed_in.get(PAGE))
    assert "1 calendar uses something that Sync hasn't checked yet." in html
    assert 'value="broken"' in html
    assert "Choose the Google Workspace credential first." in html
    button = re.search(r'<button[^>]*id="ct-check-now-calendars"[^>]*>', html)[0]
    assert 'data-unavailable="prerequisite"' in button
    link = slots.binding_url(MODULE, "google").replace("&", "&amp;")
    assert f'id="ct-check-slot-calendars-1" href="{link}"' in html
    assert poll_address(signed_in.get(PAGE)) is None


def test_a_credential_that_cant_be_used_says_so(signed_in, settings):
    """Rather than that none was chosen."""
    connect()
    settings.SYNC_KEYRING_DIR = None
    html = body(signed_in.get(PAGE))
    assert "The Google Workspace credential can't be used now." in html


def test_a_check_runs_while_the_page_polls(signed_in, asked, reader):
    """Started by a person, for a module that is off; then the table says
    what Google calls the calendar."""
    connect()
    add(MODULE, "calendars", calendar=ROOM.id)
    assert "ct-check-now-calendars" in body(signed_in.get(PAGE))
    answer = press(signed_in)
    assert (answer.status_code, words(answer)) == (200, CHECKING)
    assert told(answer) == ("running", CHECKING)
    (begun,) = asked
    assert begun[1] == {ROOM.id}
    address = poll_address(answer)
    assert told(signed_in.get(address, headers=POLL)) == ("running", CHECKING)
    # Another tab finds the same check out, and joins it.
    assert poll_address(signed_in.get(PAGE)) == address
    assert poll_address(press(signed_in)) == address and len(asked) == 1
    lookups.run(*begun)
    assert told(signed_in.get(address, headers=POLL)) == (
        "done",
        "Checked with Google Calendar.",
    )
    html = body(signed_in.get(PAGE))
    assert ">Room 1</a>" in html and "As of" in html
    assert poll_address(signed_in.get(PAGE)) is None
    again = press(signed_in)
    assert again.status_code == 429
    assert message(again).startswith("Google Calendar was asked a moment ago.")


def test_a_poll_starts_nothing(signed_in, asked):
    """It only reads, and one for a check that this process doesn't know,
    as after a restart, or of another module, says that it was
    interrupted."""
    connect()
    add(MODULE, "calendars", calendar=ROOM.id)
    other = begin(module="rosters")
    asked.clear()
    for unknown in ("nothing", other.id):
        answer = signed_in.get(f"{CHECK}?id={unknown}", headers=POLL)
        assert told(answer) == ("failed", lookups.INTERRUPTED)
    assert signed_in.get(CHECK, headers=POLL).status_code == 302
    assert signed_in.get(f"{CHECK}?id=nothing").headers["Location"] == PAGE
    assert asked == []


def test_a_check_that_cant_start_says_why(signed_in, asked):
    """Each in its own words, and nothing is asked."""
    assert message(press(signed_in)) == "There is nothing to check yet."
    add(MODULE, "calendars", calendar=ROOM.id)
    refused = press(signed_in)
    assert refused.status_code == 409
    assert "credential can't be used" in message(refused)
    groups = reverse("sync:table-check", args=[GROUPS.name, "rules"])
    for address in (
        groups,
        f"{PAGE}nothing/check/",
        "/modules/nothing/calendars/check/",
    ):
        assert signed_in.post(address, headers=REGION).status_code == (
            400 if address == groups else 404
        )
    assert signed_in.get(f"{PAGE}nothing/check/?id=1").status_code == 404
    assert asked == []


def test_no_check_starts_during_an_update(signed_in, asked, maintenance_flag):
    """It is refused as a change is; one that is out can still be read."""
    connect()
    add(MODULE, "calendars", calendar=ROOM.id)
    address = poll_address(press(signed_in))
    maintenance_flag.touch()
    assert press(signed_in).status_code == 503
    assert told(signed_in.get(address, headers=POLL)) == ("running", CHECKING)
    assert len(asked) == 1


def test_only_an_administrator_can_check(client, signed_in, asked, client_factory):
    """A page without a session starts and tells nothing."""
    connect()
    add(MODULE, "calendars", calendar=ROOM.id)
    stranger = client_factory()
    assert press(stranger).status_code == 401
    assert asked == []


def test_it_works_without_script(signed_in, asked):
    """The page comes back, with the check out."""
    connect()
    add(MODULE, "calendars", calendar=ROOM.id)
    answer = signed_in.post(CHECK)
    assert (answer.status_code, answer.headers["Location"]) == (303, PAGE)
    assert len(asked) == 1


def test_a_tables_read_opens_no_credential(signed_in, monkeypatch):
    """Only the whole page shows Check now, so only it asks for the
    slots' states."""
    connect()
    add(MODULE, "calendars", calendar=ROOM.id)
    monkeypatch.setattr(slots, "status", None)
    read = {**SCRIPT, "X-ParishKit-Region": "ct-calendars"}
    answer = signed_in.get(PAGE, headers=read)
    assert "room-1@example.org" in body(answer)


@pytest.fixture
def client_factory():
    """A fresh client, with no session."""
    from django.test import Client

    return Client
