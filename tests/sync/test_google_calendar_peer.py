"""A peer that answers Google Calendar's reader slowly or badly (#2217;
modules spec, "Lookups"): a real one, on this computer's own address.

``requests`` starts its timeout anew with every byte, so each case sends one
now and then, for longer than the lookup may take.
"""

import contextlib
import ipaddress
import json
import logging
import socket
import ssl
import threading
import time
from datetime import UTC, datetime, timedelta

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec

from parishkit.sync.modules import google_calendar, lookups
from parishkit.sync.modules.lookups import Failed, TimedOut

from .test_google_calendar import PRIVATE, ROOM, credential  # noqa: F401

SECONDS = 1.0
OK = b"HTTP/1.1 200 OK\r\n"
TOKEN = json.dumps({"access_token": "made-up", "expires_in": 3600}).encode()


class Peer:
    """Listens on a port; ``answer(connection)`` answers each connection
    after its request came, one at a time."""

    def __init__(self, answer, context=None):
        self.answer, self.context = answer, context
        self.answered = False  # for an ``answer`` that differs the first time
        self.listener = socket.create_server(("127.0.0.1", 0))
        self.stopped = threading.Event()
        scheme = "https" if context else "http"
        self.address = f"{scheme}://127.0.0.1:{self.listener.getsockname()[1]}"
        self.thread = threading.Thread(target=self.serve, daemon=True)
        self.thread.start()

    def serve(self):
        """Answer until the test is over."""
        while not self.stopped.is_set():
            try:
                connection, _ = self.listener.accept()
            except OSError:
                return
            with contextlib.suppress(OSError), connection:
                if self.context:
                    connection = self.context.wrap_socket(connection, server_side=True)
                with connection:
                    self.hear(connection)
                    self.answer(self, connection)

    def hear(self, connection):
        """Read a whole request: closing with some unread is an error."""
        with connection.makefile("rb") as request:
            length = 0
            while (line := request.readline()) not in (b"\r\n", b""):
                name, _, value = line.partition(b":")
                if name.lower() == b"content-length":
                    length = int(value)
            request.read(length)

    def drip(self, connection, data):
        """Send ``data`` a byte at a time, each well before a timeout."""
        for byte in data:
            if self.stopped.wait(SECONDS / 5):
                return
            connection.sendall(bytes([byte]))

    def stop(self):
        """End it."""
        self.stopped.set()
        self.listener.close()
        self.thread.join(5)


@pytest.fixture
def peer(monkeypatch):
    """Start a peer in Google's place."""
    started = []
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")

    def start(answer, context=None):
        """Answer so from now on."""
        one = Peer(answer, context)
        started.append(one)
        monkeypatch.setattr(google_calendar, "TOKEN", f"{one.address}/token")
        monkeypatch.setattr(google_calendar, "API", f"{one.address}/calendar")
        return one

    yield start
    for one in started:
        one.stop()


@pytest.fixture
def certified(monkeypatch, tmp_path):
    """A TLS context for the peer, which ``requests`` trusts."""
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "peer")])
    now = datetime.now(UTC)
    address = x509.IPAddress(ipaddress.ip_address("127.0.0.1"))
    made = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(1)
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=1))
        .add_extension(x509.SubjectAlternativeName([address]), critical=False)
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(key, hashes.SHA256())
    )
    path = tmp_path / "peer.crt"
    path.write_bytes(
        made.public_bytes(serialization.Encoding.PEM)
        + key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    monkeypatch.setenv("REQUESTS_CA_BUNDLE", str(path))
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(path)
    return context


def slow_headers(peer, connection):
    """A header line that never ends."""
    connection.sendall(OK)
    peer.drip(connection, b"X-Slow: " + b"x" * 1000)


def slow_body(peer, connection):
    """A body that comes a byte at a time."""
    connection.sendall(OK + b"Content-Length: 1000\r\n\r\n")
    peer.drip(connection, b"x" * 1000)


def silent(peer, connection):
    """Nothing at all."""
    peer.stopped.wait(30)


def unended_body(peer, connection):
    """All of a token's answer, and then the connection stays open: cut
    off, it would look like an answer that ended."""
    connection.sendall(OK + b"Connection: close\r\n\r\n" + TOKEN)
    peer.stopped.wait(30)


def slow_after_the_token(peer, connection):
    """A token at once, and then a list whose headers never end."""
    if peer.answered:
        return slow_headers(peer, connection)
    peer.answered = True
    connection.sendall(
        OK + b"Connection: close\r\nContent-Length: %d\r\n\r\n" % len(TOKEN) + TOKEN
    )


@pytest.mark.parametrize(
    "answer", [slow_headers, slow_body, silent, unended_body, slow_after_the_token]
)
@pytest.mark.parametrize("tls", [False, True])
def test_no_peer_holds_a_lookup_longer_than_its_time(
    peer,
    credential,  # noqa: F811
    certified,
    answer,
    tls,
):
    """However it sends, and inside TLS too."""
    peer(answer, certified if tls else None)
    began = time.monotonic()
    with pytest.raises(TimedOut):
        google_calendar.read(credential, [ROOM], began + SECONDS)
    assert SECONDS <= time.monotonic() - began < SECONDS * 2


def test_a_peer_that_never_speaks_tls_is_left(peer, credential):  # noqa: F811
    """It takes the connection, and no more."""
    one = peer(silent)
    address = one.address.replace("http:", "https:")
    google_calendar.TOKEN = f"{address}/token"  # the fixture puts it back
    began = time.monotonic()
    with pytest.raises(TimedOut):
        google_calendar.read(credential, [ROOM], began + SECONDS)
    assert time.monotonic() - began < SECONDS * 2


def test_a_lookup_in_time_lets_everything_go(peer, credential):  # noqa: F811
    """Its timer and its connections."""

    def answer(peer, connection):
        """A token, and then what isn't a list."""
        connection.sendall(OK + b"Content-Length: %d\r\n\r\n" % len(TOKEN) + TOKEN)

    peer(answer)
    made = []
    with (
        pytest.raises(Failed),
        google_calendar.Session(time.monotonic() + 30) as session,
    ):
        made.append(session)
        google_calendar.token(session, credential)
        kept = list(session.connections)
        assert len(kept) == 1
        raise Failed("done")
    assert all(one.fileno() == -1 for one in kept)
    made[0].timer.join(5)
    assert not made[0].timer.is_alive()


def test_no_word_of_a_malformed_answer_is_logged(peer, credential, caplog):  # noqa: F811
    """urllib3 warns of a bad header line, with the address, what came and
    a traceback."""

    def answer(peer, connection):
        """A header line without a colon, naming someone."""
        connection.sendall(OK + PRIVATE.encode() + b"\r\nContent-Length: 2\r\n\r\n{}")

    peer(answer)
    session = google_calendar.Session(time.monotonic() + 30)
    with caplog.at_level(logging.DEBUG), session:
        with contextlib.suppress(Failed):
            session.request("GET", f"{google_calendar.API}/{ROOM}")
        assert any(r.name.startswith("urllib3") for r in caplog.records)
        caplog.clear()
        with lookups.quiet(), contextlib.suppress(Failed):
            google_calendar.read(credential, [ROOM], time.monotonic() + 30)
    assert caplog.records == []
