"""``tools/calendar_first_look.py`` (#2223): it reads, counts and names nobody.

It runs as it will be run, in a process of its own, with a made-up Google on
this computer. Any other address is refused by the process itself.
"""

import json
import os
import subprocess
import sys
import threading
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

ROOT = Path(__file__).resolve().parents[1]
# Runs the command with the made-up Google in the real one's place.
START = """
import os, runpy, sys
import django
os.environ["DJANGO_SETTINGS_MODULE"] = "parishkit.sync.settings.test"
django.setup()
from parishkit.sync.modules import bounded, google_calendar
address = sys.argv.pop(1)
bounded.SCHEMES = ("https", "http")
google_calendar.TOKEN = address + "/token"
google_calendar.API = address + "/calendar"
# Today's tool logs who booked, if it is given a log: here it always does.
import logging
from parishkit import pk_validate_gcalendar_reservations as tool
logging.basicConfig(level=logging.DEBUG, force=True)
decisions = tool.reservation_decisions
def told(events, *more):
    logging.error("%s", events)
    return decisions(events, *more)
tool.reservation_decisions = told
sys.path.insert(0, "tools")
runpy.run_module("calendar_first_look", run_name="__main__")
"""
CONFIG = """
google: {service_account_file: account.json, delegated_subject: pat@example.org}
calendars:
  acceptable_domains: [example.org]
  timezone: America/New_York
  calendars:
    - {name: Parish Hall, calendar_id: hall@example.org}
    - {name: Choir, calendar_id: choir@example.org, check_conflicts: false}
"""
NOW = datetime.now(UTC).replace(microsecond=0)
SECRETS = (
    "Youth night",
    "pat@",
    "kim@",
    "guest@",
    "hall@",
    "choir@",
    "Parish Hall",
    "ev-",
)


def event(name, days, status="needsAction", booker="pat@example.org", **more):
    """One in the hall, so many days from now."""
    start = NOW + timedelta(days=days)
    return {
        "id": f"ev-{name}",
        "etag": '"1"',
        "summary": "Youth night",
        "created": f"2026-01-01T00:00:{len(name):02}Z",
        "creator": {"email": booker},
        "start": {"dateTime": start.isoformat()},
        "end": {"dateTime": (start + timedelta(hours=1)).isoformat()},
        "attendees": [
            {"email": "guest@example.org", "responseStatus": "accepted"},
            {"email": "hall@example.org", "responseStatus": status},
        ],
        **more,
    }


class Google(BaseHTTPRequestHandler):
    """The made-up one. ``server.seen`` has each request's method."""

    def answer(self):
        """A token, the names, or events without guests if so asked."""
        server = self.server
        server.seen.append(self.command)
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        parts = urlsplit(self.path)
        name = unquote(parts.path)
        if name == "/token":
            found = {"access_token": "made-up", "expires_in": 3600}
        elif name.endswith("calendarList"):
            one = {"id": "hall@example.org", "summary": "Parish Hall"}
            found = {"items": [one, one | {"id": "choir@example.org"}]}
        else:
            items = server.events if "hall@" in name else []
            few = parse_qs(parts.query).get("maxAttendees") == ["1"]
            if few and not server.keeps_all:
                keep = slice(1, 2) if server.keeps_own else slice(0, 1)
                items = [e | {"attendees": e["attendees"][keep]} for e in items]
            found = {"accessRole": server.role, "items": items}
        data = json.dumps(found).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    do_GET = do_POST = do_PATCH = do_PUT = do_DELETE = answer

    def log_message(self, *_):
        """Say nothing."""


@pytest.fixture
def look(tmp_path):
    """Run the command against these events; its exit code and its words."""
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    private = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode()
    (tmp_path / "account.json").write_text(
        json.dumps(
            {
                "client_email": "sync@example.iam.gserviceaccount.com",
                "private_key": private,
                "private_key_id": "1",
            }
        )
    )
    config = tmp_path / "calendars.yaml"
    (tmp_path / "damaged.json").write_text("{")
    (tmp_path / "list.json").write_text("[]")

    def run(
        *events,
        keeps_own=True,
        keeps_all=False,
        role="writer",
        change=(),
        say="--yes",
    ):
        """One whole run. ``change`` puts one text of the configuration in
        another's place; ``say`` is the option or what the person types."""
        config.write_text(CONFIG.replace(*change) if change else CONFIG)
        option = [say] if say == "--yes" else []
        with ThreadingHTTPServer(("127.0.0.1", 0), Google) as server:
            server.events, server.keeps_own = events, keeps_own
            server.keeps_all = keeps_all  # Google may send more than asked for
            server.role, server.seen = role, []
            thread = threading.Thread(target=server.serve_forever, args=(0.01,))
            thread.start()
            address = f"http://127.0.0.1:{server.server_address[1]}"
            done = subprocess.run(
                [sys.executable, "-c", START, address, str(config), *option],
                cwd=ROOT,
                input="" if option else say,
                env={
                    **os.environ,
                    "PYTHONPATH": str(ROOT / "src"),
                    "NO_PROXY": "127.0.0.1",
                },
                capture_output=True,
                text=True,
                timeout=120,
            )
            server.shutdown()
            thread.join(5)
        assert set(server.seen) <= {"GET", "POST"}  # a POST is for a token
        run.asked = len(server.seen)
        said = done.stdout + done.stderr
        assert "Traceback" not in said and str(tmp_path) not in said, said
        assert not [secret for secret in SECRETS if secret in said], said
        return done.returncode, said

    return run


def test_it_compares_and_names_nobody(look):
    """Each answer of both, and only the written differences between them."""
    code, said = look(
        event("held", 2, "accepted"),
        event("taken", 2),
        event("open", 3),
        event("stranger", 4, booker="kim@elsewhere.example"),
        event("unknown", 5, creator={}),
        event("over", -3),
    )
    assert code == 0, said
    hall = said.partition("Calendar 1:")[2].partition("Calendar 2:")[0]
    lines = [line.strip() for line in hall.splitlines()]
    for line in (
        "events: 6",
        "waiting: 5",
        "no booker: 1",
        "today's tool accepted: 2",
        "today's tool declined: 3",
        "sync accepted: 1",
        "sync declined: 2",
        "sync left for a person: 1",
        "over: 1",
        "unexplained: 0",
        "own answer differs without guests: 0",
        "own entry by mark and address: 0",
        "own entry by mark alone: 0",
        "own entry by address alone: 6",
        "own entry differs by mark and address: 0",
    ):
        assert line in lines, said
    assert "Names, for the picker: 2 of 2 found." in said
    assert said.rstrip().endswith("As planned.") and "NOT" not in said


def test_it_counts_how_the_calendars_own_entry_is_known(look):
    """By Google's mark or by its address. That today's tool knows only the
    second, and an event without either, are written differences."""
    hall = {"email": "hall@example.org", "responseStatus": "needsAction"}
    marked = {"self": True, "responseStatus": "needsAction"}
    other = marked | {"email": "pat@example.org"}
    guest = {"email": "guest@example.org", "responseStatus": "accepted"}
    code, said = look(
        event("a", 2, attendees=[guest, hall | marked]),
        event("bb", 3, attendees=[guest, other]),
        event("dddd", 5, attendees=[guest, guest]),
        event("eeeee", 5),
        keeps_all=True,
    )
    hall = said.partition("Calendar 1:")[2].partition("Calendar 2:")[0]
    for line in (
        "own entry by mark and address: 1",
        "own entry by mark alone: 1",
        "own entry by address alone: 1",
        "own entry differs by mark and address: 0",
        "own entry missing: 1",
        "sync accepted: 2",
        "sync left for a person: 1",
        "unexplained: 0",
    ):
        assert f"  {line}\n" in hall, said
    assert code == 0 and "A person should look before the first real answer" in said


def test_a_mark_and_an_address_on_two_entries_isnt_as_planned(look):
    """One of the two is somebody else's, and nothing says which."""
    hall = {"email": "hall@example.org", "responseStatus": "needsAction"}
    other = {"email": "pat@example.org", "responseStatus": "accepted", "self": True}
    code, said = look(event("a", 2, attendees=[other, hall]), keeps_all=True)
    in_all = said.partition("In all:")[2]  # where nothing that is 0 stands
    assert "own entry differs by mark and address: 1" in in_all
    assert "unexplained" not in in_all and "sync accepted" not in in_all
    assert code == 1 and "NOT as planned" in said
    assert "A person should look" not in said


def test_it_finds_a_difference_that_isnt_written_down(look):
    """Google sending a cancelled event, which today's tool would answer."""
    code, said = look(event("gone", 3, status="needsAction") | {"status": "cancelled"})
    assert code == 1 and "unexplained: 1" in said


def test_it_finds_two_different_answers(look):
    """Both tools answer, and not the same: a domain with other letters."""
    code, said = look(
        event("open", 3, booker="pat@xn--bcher-kva.example"),
        change=("[example.org]", "[bücher.example]"),
    )
    assert "sync accepted: 1" in said and "today's tool declined: 1" in said
    assert code == 1 and "unexplained: 1" in said


@pytest.mark.parametrize("typed", ["yes\n", "no\n", "\n", ""])
def test_it_says_what_it_will_do_and_waits_for_a_yes(look, typed):
    """Nothing is asked before. Without a person there, nothing at all."""
    code, said = look(event("open", 3), say=typed)
    assert said.startswith("This asks Google for the events of each calendar")
    assert "It changes nothing and answers nobody." in said
    if typed == "yes\n":
        assert code == 0 and look.asked
    else:
        assert code == 1 and look.asked == 0
        assert said.rstrip().endswith("Nothing was asked.")


@pytest.mark.parametrize(
    "change, words",
    [
        (("account.json", "gone.json"), "google.service_account_file names"),
        (("account.json", "damaged.json"), "google.service_account_file names"),
        (("account.json", "list.json"), "google.service_account_file names"),
        (("account.json", ""), "needs google.service_account_file"),
        (("google: {", "google: [1]\nother: {"), "google must be a section"),
        (("google: {", "common: [1]\ngoogle: {"), "common must be a section"),
        ((CONFIG, "calendars: [1]"), "look at calendars."),
        ((CONFIG, "{"), "configuration file is missing or can't be read"),
        (("hall@example.org", "[1]"), "look at calendars.calendars[0]."),
        (("America/New_York", "America/Nowhere"), "look at calendars.timezone."),
        (("America/New_York", "America"), "look at calendars.timezone."),
    ],
)
def test_a_fault_in_the_configuration_is_one_sentence(look, change, words):
    """By the setting's place: no traceback, no path, no calendar's name."""
    code, said = look(change=change)
    assert code == 1 and words in said and look.asked == 0


def test_it_says_when_the_rooms_own_answer_is_missing(look):
    """Google then named another guest instead: the plan must change."""
    code, said = look(event("open", 3), keeps_own=False)
    assert code == 1 and "own answer differs without guests: 1" in said
    assert "NOT as planned" in said


def test_it_says_when_a_calendar_cant_be_used(look):
    code, said = look(role="reader")
    assert code == 1 and "Give it the right to make changes to events." in said
