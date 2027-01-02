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
import requests
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec

from parishkit.sync.modules import bounded, google_calendar, lookups
from parishkit.sync.modules.lookups import Failed, TimedOut

from .test_google_calendar import PRIVATE, ROOM, credential  # noqa: F401

SECONDS = 1.0
OK = b"HTTP/1.1 200 OK\r\n"
TOKEN = json.dumps({"access_token": "made-up", "expires_in": 3600}).encode()
NAME = "google.example.org"
LIMIT = 10  # seconds: the most that a test waits for what should be over


def timed_out(credential):  # noqa: F811
    """How long a read took that had ``SECONDS`` and ran out of them. In a
    thread of its own: where nothing ends it, the test fails soon."""
    ended = []

    def work():
        """Read, and note how it ended."""
        try:
            ended.append(google_calendar.read(credential, [ROOM], began + SECONDS))
        except Exception as error:
            ended.append(error)

    began = time.monotonic()
    thread = threading.Thread(target=work, daemon=True)
    thread.start()
    thread.join(SECONDS * 4)
    took = time.monotonic() - began
    assert not thread.is_alive(), "nothing ended the read"
    assert isinstance(ended[0], TimedOut), ended
    return took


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


@pytest.fixture(autouse=True)
def in_the_clear(monkeypatch):
    """A peer on this computer may do without TLS."""
    monkeypatch.setattr(bounded, "SCHEMES", ("https", "http"))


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
    assert SECONDS <= timed_out(credential) < SECONDS * 2


def test_a_peer_that_never_speaks_tls_is_left(peer, credential):  # noqa: F811
    """It takes the connection, and no more."""
    one = peer(silent)
    address = one.address.replace("http:", "https:")
    google_calendar.TOKEN = f"{address}/token"  # the fixture puts it back
    assert timed_out(credential) < SECONDS * 2


@pytest.fixture
def resolved(monkeypatch):
    """Give ``NAME`` addresses, and put it in Google's place."""
    real = socket.getaddrinfo
    monkeypatch.setattr(google_calendar, "TOKEN", f"http://{NAME}/token")
    monkeypatch.setattr(google_calendar, "API", f"http://{NAME}/calendar")
    monkeypatch.setenv("NO_PROXY", NAME)

    def give(*addresses):
        """The name's addresses from now on."""
        found = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", a) for a in addresses]

        def look(host, *args, **kwargs):
            """Any other name or number as ever."""
            return found if host == NAME else real(host, *args, **kwargs)

        monkeypatch.setattr(socket, "getaddrinfo", look)

    return give


def test_silent_addresses_share_the_time(
    resolved,
    credential,  # noqa: F811
    monkeypatch,
):
    """A name may have many, and each would get a whole timeout."""
    resolved(*[(f"192.0.2.{number}", 443) for number in range(8)])
    waits = []

    def connect(address, timeout, **_):
        """No answer, for as long as is waited."""
        waits.append(timeout)
        time.sleep(timeout)
        raise TimeoutError

    monkeypatch.setattr(bounded, "create_connection", connect)
    monkeypatch.setattr(bounded, "CONNECT", SECONDS * 0.4)
    assert SECONDS <= timed_out(credential) < SECONDS * 1.5
    assert len(waits) < 8 and sum(waits) <= SECONDS


def test_the_next_address_is_tried(
    resolved,
    peer,
    credential,  # noqa: F811
    monkeypatch,
):
    """Where the first one refuses; and a name without any is unreachable."""

    def answer(peer, connection):
        """A token."""
        connection.sendall(OK + b"Connection: close\r\n\r\n" + TOKEN)

    one = peer(answer)
    google_calendar.TOKEN = f"http://{NAME}/token"  # the fixtures put it back
    monkeypatch.setenv("NO_PROXY", NAME)
    nobody = ("127.0.0.1", 0)  # nothing can listen there
    resolved(nobody, one.listener.getsockname())
    with google_calendar.Session(time.monotonic() + LIMIT) as session:
        assert google_calendar.token(session, credential) == "made-up"
    for addresses in ([nobody], []):
        resolved(*addresses)
        with (
            google_calendar.Session(time.monotonic() + LIMIT) as session,
            pytest.raises(Failed, match="couldn't reach Google Calendar"),
        ):
            session.request("GET", google_calendar.TOKEN)


def test_a_connection_made_too_late_is_ended_at_once():
    """Its timer has been and gone."""
    here, there = socket.socketpair()
    with here, there, google_calendar.Session(time.monotonic() + LIMIT) as session:
        there.settimeout(LIMIT)
        session.ends = time.monotonic()
        session.watch(here)
        assert there.recv(1) == b""


def test_a_pool_keeps_one_class_of_connections():
    """Not one more around it with each request."""
    request = requests.Request("GET", google_calendar.TOKEN).prepare()
    with google_calendar.Session(time.monotonic() + LIMIT) as session:
        adapter = session.get_adapter(request.url)
        first, second = (
            adapter.get_connection_with_tls_context(request, True).ConnectionCls
            for _ in range(2)
        )
    assert first is second and issubclass(first, bounded.Watched)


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
