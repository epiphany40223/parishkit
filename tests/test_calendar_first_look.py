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
sys.path.insert(0, "tools")
runpy.run_module("calendar_first_look", run_name="__main__")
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
            if parse_qs(parts.query).get("maxAttendees") == ["1"]:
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
    config.write_text(
        """
google: {service_account_file: account.json, delegated_subject: pat@example.org}
calendars:
  acceptable_domains: [example.org]
  timezone: America/New_York
  calendars:
    - {name: Parish Hall, calendar_id: hall@example.org}
    - {name: Choir, calendar_id: choir@example.org, check_conflicts: false}
"""
    )

    def run(*events, keeps_own=True, role="writer"):
        """One whole run."""
        with ThreadingHTTPServer(("127.0.0.1", 0), Google) as server:
            server.events, server.keeps_own = events, keeps_own
            server.role, server.seen = role, []
            thread = threading.Thread(target=server.serve_forever, args=(0.01,))
            thread.start()
            address = f"http://127.0.0.1:{server.server_address[1]}"
            done = subprocess.run(
                [sys.executable, "-c", START, address, str(config)],
                cwd=ROOT,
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
        said = done.stdout + done.stderr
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
    ):
        assert line in lines, said
    assert "Names, for the picker: 2 of 2 found." in said
    assert said.rstrip().endswith("As planned.") and "NOT" not in said


def test_it_finds_a_difference_that_isnt_written_down(look):
    """Google sending a cancelled event, which today's tool would answer."""
    code, said = look(event("gone", 3, status="needsAction") | {"status": "cancelled"})
    assert code == 1 and "unexplained: 1" in said


def test_it_says_when_the_rooms_own_answer_is_missing(look):
    """Google then named another guest instead: the plan must change."""
    code, said = look(event("open", 3), keeps_own=False)
    assert code == 1 and "own answer differs without guests: 1" in said
    assert "NOT as planned" in said


def test_it_says_when_a_calendar_cant_be_used(look):
    code, said = look(role="reader")
    assert code == 1 and "Give it the right to make changes to events." in said
