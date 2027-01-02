"""Gmail's API with permission to send only, against a made-up Google.

``Google`` is a real TLS server on this computer that answers for both of
Google's names. Names are looked up in a table (``lookup``) that knows those
two and nothing else, so no test here can reach another computer.
"""

import ast
import base64
import dataclasses
import datetime as dt
import http.server
import json
import logging
import select
import socket
import socketserver
import ssl
import threading
import time
import traceback
from email import message_from_bytes, policy
from email.errors import HeaderWriteError
from email.utils import getaddresses
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

from parishkit.config import ConfigError
from parishkit.email import gmail_api
from parishkit.email.base import Attachment, Email, provider_from_config
from parishkit.email.gmail_api import WORDS, GmailError, GmailProvider

ROOT = Path(__file__).resolve().parents[1]
MAILBOX = "no-reply@example.org"
TO = "pat@example.org"
TOKEN = "made-up-token"
SPOKEN = "WORDS-OF-GOOGLE"  # what no error may repeat
LIMIT = 3  # seconds, enough for a busy computer too
NAMES = ("oauth2.googleapis.com", "gmail.googleapis.com")
# What a test has the server do in place of an answer.
BREAK = "break the connection before any answer"
SILENT = "never answer"
DRIP = "send a byte now and then, without an end"
CUT = "say 200 and break off in the body"
STALL = "say 200 and hold the body back"


def pem(key):
    """A private key as Google's file writes it."""
    return key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )


@pytest.fixture(scope="module")
def made(tmp_path_factory):
    """A key, and a certificate for Google's names that it signs itself."""
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Made-up Google")])
    now = dt.datetime.now(dt.UTC)
    certificate = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(1)
        .not_valid_before(now - dt.timedelta(days=1))
        .not_valid_after(now + dt.timedelta(days=1))
        .add_extension(
            x509.SubjectAlternativeName([x509.DNSName(each) for each in NAMES]),
            critical=False,
        )
        .sign(key, hashes.SHA256())
    )
    place = tmp_path_factory.mktemp("made-up-google")
    (place / "key.pem").write_bytes(pem(key))
    (place / "cert.pem").write_bytes(
        certificate.public_bytes(serialization.Encoding.PEM)
    )
    return place


class Google(http.server.ThreadingHTTPServer):
    """The made-up server. ``tokens`` and ``answers`` hold what it does next,
    the last of each again and again; ``asked`` what it was sent."""

    daemon_threads = True
    block_on_close = False

    def __init__(self, made):
        super().__init__(("127.0.0.1", 0), Handler)
        self.tokens = [(200, {"access_token": TOKEN, "expires_in": 3600})]
        self.answers = [(200, {"id": "1"})]
        self.asked = []
        self.over = threading.Event()
        self.tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.tls.load_cert_chain(made / "cert.pem", made / "key.pem")

    def finish_request(self, request, address):
        """Speak TLS in the connection's own thread."""
        try:
            with self.tls.wrap_socket(request, server_side=True) as line:
                super().finish_request(line, address)
        except OSError:
            pass  # the other side went away, as some tests want it

    def sent(self):
        """The requests to send a message: (headers, body)."""
        return [(heads, body) for path, heads, body in self.asked if "send" in path]

    def messages(self):
        """The messages that came, read again."""
        return [
            message_from_bytes(
                base64.urlsafe_b64decode(json.loads(body)["raw"]), policy=policy.default
            )
            for _, body in self.sent()
        ]


class Handler(http.server.BaseHTTPRequestHandler):
    """One request to the made-up server."""

    def log_message(self, *args):
        """Say nothing."""

    def do_POST(self):
        """Do what the test wants next."""
        server = self.server
        body = self.rfile.read(int(self.headers["Content-Length"]))
        server.asked.append((self.path, dict(self.headers), body))
        plan = server.tokens if self.path == "/token" else server.answers
        does = plan.pop(0) if len(plan) > 1 else plan[0]
        if does == BREAK:
            return
        if does == SILENT:
            server.over.wait(20)
            return
        if does == DRIP:
            self.wfile.write(b"HTTP/1.1 200 OK\r\nX-Slow: ")
            until = time.monotonic() + 20  # or a broken time limit would hang us
            while time.monotonic() < until and not server.over.wait(0.05):
                self.wfile.write(b"x")
            return
        if does in (CUT, STALL):
            self.wfile.write(b'HTTP/1.1 200 OK\r\nContent-Length: 500\r\n\r\n{"id"')
            if does == STALL:
                server.over.wait(20)
            return
        status, content, *headers = does
        data = content if isinstance(content, bytes) else json.dumps(content).encode()
        self.send_response(status)
        for name, value in headers:
            self.send_header(name, value)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


@pytest.fixture
def lookup(monkeypatch):
    """Where Google's names lead: a list of ports on this computer. Any other
    name fails the test that asks for it."""
    ports = []
    real = socket.getaddrinfo
    for name in ("HTTPS_PROXY", "ALL_PROXY", "NO_PROXY"):
        monkeypatch.delenv(name, raising=False)
        monkeypatch.delenv(name.lower(), raising=False)

    def find(host, port, *args, **kwargs):
        """The made-up addresses."""
        if host == "127.0.0.1":
            return real(host, port, *args, **kwargs)
        if host not in NAMES or port != 443:
            pytest.fail(f"A test asked for {host}:{port}")
        kind = (socket.AF_INET, socket.SOCK_STREAM, 6, "")
        return [(*kind, ("127.0.0.1", each)) for each in ports]

    monkeypatch.setattr(socket, "getaddrinfo", find)
    return ports


@pytest.fixture
def google(made, lookup, monkeypatch):
    """The made-up Google, whose certificate is trusted."""
    monkeypatch.setenv("SSL_CERT_FILE", str(made / "cert.pem"))
    server = Google(made)
    thread = threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True)
    thread.start()
    lookup.append(server.server_address[1])
    yield server
    server.over.set()
    server.shutdown()
    server.server_close()
    thread.join(5)


@pytest.fixture
def key(made):
    """The content of a service account's key file."""
    return {
        "type": "service_account",
        "client_email": "mail@made-up.iam.gserviceaccount.com",
        "private_key_id": "1",
        "private_key": (made / "key.pem").read_text(),
        # Another's address, which must never be asked.
        "token_uri": "https://elsewhere.example.org/token",
    }


def letter(**values):
    """An email to one person."""
    given = {"subject": "Hello", "sender": f"ParishKit Sync <{MAILBOX}>", "to": [TO]}
    return Email(**{**given, "text": "A body.", **values})


def refused(provider, message=None) -> GmailError:
    """The error of a send. It repeats nothing that is anyone's."""
    with pytest.raises(GmailError) as caught:
        provider.send(message or letter())
    error = caught.value
    assert isinstance(error, ConfigError)
    told = "".join(traceback.format_exception(error))
    assert str(error) == WORDS[error.code]
    for private in (TO, MAILBOX, TOKEN, SPOKEN, "PRIVATE KEY"):
        assert private not in told + repr(error) + repr(provider)
    return error


def google_says(status, reason, *, new_form=False):
    """An error of Google's, with words of its own."""
    error = {"code": status, "message": f"{SPOKEN} {TO}"}
    where = "details" if new_form else "errors"
    return status, {"error": {**error, where: [{"reason": reason, "x": SPOKEN}]}}


# ---- What is sent ------------------------------------------------------------


def test_a_message_arrives_whole(google, key):
    """Headers, both bodies and every recipient; ``Bcc`` is in it for Google."""
    provider = GmailProvider(key=key, mailbox=MAILBOX, hidden=True)
    message = letter(
        subject="Zażółć",
        html="<p>A body.</p>",
        cc=["c@example.org"],
        bcc=["b@example.org", "d@example.org"],
    )
    built = provider.send(message)
    (got,) = google.messages()
    assert got["Subject"] == built["Subject"] == "Zażółć"
    assert (got["To"], got["Cc"]) == (TO, "c@example.org")
    assert got["Bcc"] == "b@example.org, d@example.org"
    assert got["From"] == f"ParishKit Sync <{MAILBOX}>"
    assert got.get_body(("plain",)).get_content().strip() == "A body."
    assert "<p>A body.</p>" in got.get_body(("html",)).get_content()
    ((headers, _),) = google.sent()
    assert headers["Authorization"] == f"Bearer {TOKEN}"
    assert headers["Host"] == "gmail.googleapis.com"


def test_it_asks_for_permission_to_send_only(google, key):
    """The signed request names the one narrow scope and the mailbox, and goes
    to Google, whatever address the key file has."""
    GmailProvider(key=key, mailbox=MAILBOX).send(letter())
    path, headers, body = google.asked[0]
    assert (path, headers["Host"]) == ("/token", "oauth2.googleapis.com")
    signed = parse_qs(body.decode())["assertion"][0].split(".")[1]
    claims = json.loads(base64.urlsafe_b64decode(signed + "=" * (-len(signed) % 4)))
    assert claims["scope"] == "https://www.googleapis.com/auth/gmail.send"
    assert claims["sub"] == MAILBOX
    assert claims["aud"] == "https://oauth2.googleapis.com/token"


def test_a_token_serves_several_messages(google, key):
    """One request for a token, until it has run out."""
    provider = GmailProvider(key=key, mailbox=MAILBOX)
    provider.send(letter())
    provider.send(letter())
    assert [path for path, *_ in google.asked].count("/token") == 1
    provider._account.expiry = dt.datetime(2020, 1, 1)
    provider.send(letter())
    assert [path for path, *_ in google.asked].count("/token") == 2


def test_a_withdrawn_token_is_renewed_once(google, key):
    """Google didn't take the message then, so it is sent with a new token;
    a second refusal is the key's."""
    google.answers = [google_says(401, "authError"), (200, {})]
    GmailProvider(key=key, mailbox=MAILBOX).send(letter())
    assert len(google.sent()) == 2
    google.answers = [google_says(401, "authError")]
    error = refused(GmailProvider(key=key, mailbox=MAILBOX))
    assert (error.code, error.perhaps_sent) == ("refused_key", False)
    assert len(google.sent()) == 4


def test_a_dry_run_asks_nobody(lookup, key):
    """It builds the message, without a connection (``lookup`` has none)."""
    provider = GmailProvider(key=key, mailbox=MAILBOX, hidden=True)
    built = provider.send(letter(bcc=["b@example.org"]), dry_run=True)
    assert (built["To"], built["Bcc"]) == (TO, "b@example.org")


# ---- Not sent, or perhaps sent -----------------------------------------------


@pytest.mark.parametrize(
    ("answer", "code"),
    [
        (google_says(400, "invalidArgument"), "refused_message"),
        (google_says(400, "failedPrecondition"), "no_mailbox"),
        (google_says(403, "accessNotConfigured"), "api_off"),
        (google_says(403, "SERVICE_DISABLED", new_form=True), "api_off"),
        (google_says(403, "insufficientPermissions"), "not_allowed"),
        (
            google_says(403, "ACCESS_TOKEN_SCOPE_INSUFFICIENT", new_form=True),
            "not_allowed",
        ),
        (google_says(403, "userRateLimitExceeded"), "throttled"),
        (google_says(429, "rateLimitExceeded"), "throttled"),
        ((429, b""), "throttled"),
        ((403, b"<html>" + SPOKEN.encode()), "unclear"),
        ((404, b"[]"), "unclear"),
        ((400, {"error": SPOKEN}), "unclear"),
        ((400, {"error": {"errors": [3, {"reason": 4}], "details": 5}}), "unclear"),
        ((302, b"", ("Location", "https://elsewhere.example.org/")), "unclear"),
    ],
)
def test_a_refused_message_was_not_sent(google, key, answer, code):
    """Google's refusals, each with words of ours, and asked once only."""
    google.answers = [answer]
    error = refused(GmailProvider(key=key, mailbox=MAILBOX))
    assert (error.code, error.perhaps_sent) == (code, False)
    assert len(google.sent()) == 1


def test_a_pause_that_google_asks_for_is_passed_on(google, key):
    """Nothing waits here: the caller knows better what to do meanwhile."""
    google.answers = [(429, b"", ("Retry-After", "77"))]
    began = time.monotonic()
    error = refused(GmailProvider(key=key, mailbox=MAILBOX))
    assert error.retry_after == 77
    assert time.monotonic() - began < LIMIT + 5


@pytest.mark.parametrize(
    ("asked", "seconds"),
    [
        ("inf", 5),
        ("nan", 5),
        ("1e400", 5),
        ("-5", 0),
        ("9999999", 24 * 3600),
        ("Fri, 31 Dec 9999 23:59:59 GMT", 24 * 3600),
        ("Fri, 31 Dec 9999 23:59:59 -2359", 24 * 3600),
        ("soon", 5),
    ],
)
def test_no_pause_is_endless(google, key, asked, seconds):
    """A day is the longest, whatever the answer says, also for a token."""
    for plan in (google.answers, google.tokens):
        plan[:] = [(429, b"", ("Retry-After", asked))]
        assert refused(GmailProvider(key=key, mailbox=MAILBOX)).retry_after == seconds
        plan[:] = [(200, {"access_token": TOKEN})]


@pytest.mark.parametrize(
    "does",
    [
        google_says(500, "backendError"),
        google_says(503, "backendError"),
        (504, b""),
        (408, b""),
        # A success, but not the one that Google's documentation names.
        *((status, b"") for status in (201, 202, 204, 206)),
        BREAK,
        SILENT,
        DRIP,
    ],
)
def test_without_a_clear_answer_it_may_have_been_sent(google, key, does):
    """The request has left by then. It is never sent a second time, and the
    time limit holds however the server behaves."""
    google.answers = [does]
    began = time.monotonic()
    error = refused(GmailProvider(key=key, mailbox=MAILBOX, seconds=LIMIT))
    assert (error.code, error.perhaps_sent) == ("delivery_unknown", True)
    assert time.monotonic() - began < LIMIT + 5
    assert len(google.sent()) == 1


@pytest.mark.parametrize("does", [CUT, STALL])
def test_an_answer_cut_off_after_its_status_counts(google, key, does):
    """Google has said that it took the message."""
    google.answers = [does]
    GmailProvider(key=key, mailbox=MAILBOX, seconds=LIMIT).send(letter())
    assert len(google.sent()) == 1


@pytest.mark.parametrize(
    ("does", "code"),
    [
        ((400, {"error": "invalid_grant", "error_description": SPOKEN}), "refused_key"),
        ((401, {"error": "invalid_client"}), "refused_key"),
        (
            (
                400,
                {
                    "error": "invalid_grant",
                    "error_description": "Check your iat and exp values.",
                },
            ),
            "clock",
        ),
        ((401, {"error": "unauthorized_client"}), "not_allowed"),
        ((403, {"error": "access_denied"}), "not_allowed"),
        ((400, {"error": "internal_failure"}), "unclear"),
        ((403, b"<html>"), "unclear"),
        ((200, b"<html>"), "unclear"),
        ((200, {"id_token": "x"}), "unclear"),
        ((200, {"access_token": "two\nlines", "expires_in": 9}), "unclear"),
        ((429, b""), "throttled"),
        ((503, b""), "unreachable"),
        (BREAK, "unreachable"),
        (SILENT, "unreachable"),
        (DRIP, "unreachable"),
    ],
)
def test_without_a_token_nothing_was_sent(google, key, does, code):
    """The token is asked for once: google-auth would try some of these again,
    and wait in between."""
    google.tokens = [does]
    began = time.monotonic()
    error = refused(GmailProvider(key=key, mailbox=MAILBOX, seconds=LIMIT))
    assert (error.code, error.perhaps_sent) == (code, False)
    assert time.monotonic() - began < LIMIT + 5
    assert [path for path, *_ in google.asked] == ["/token"]


def test_the_time_is_one_for_token_and_message(google, key):
    """A slow token leaves less for the message."""
    google.tokens = [SILENT]
    provider = GmailProvider(key=key, mailbox=MAILBOX, seconds=LIMIT)
    assert refused(provider).code == "unreachable"
    google.tokens = [(200, {"access_token": TOKEN, "expires_in": 3600})]
    google.answers = [SILENT]
    began = time.monotonic()
    assert refused(provider).code == "delivery_unknown"
    assert time.monotonic() - began < LIMIT + 5


def test_one_limit_holds_for_every_request_of_a_send(google, key, monkeypatch):
    """The token, the message, and both again after a 401 end at the same
    moment, which is set once as ``send`` begins."""
    real, ends, began = gmail_api._post, [], time.monotonic()
    monkeypatch.setattr(
        gmail_api, "_post", lambda *given: ends.append(given[3]) or real(*given)
    )
    google.answers = [google_says(401, "authError"), (200, {})]
    GmailProvider(key=key, mailbox=MAILBOX, seconds=LIMIT).send(letter())
    assert [path[:6] for path, *_ in google.asked] == ["/token", "/gmail"] * 2
    assert len(ends) == 4 and len(set(ends)) == 1
    assert began + LIMIT <= ends[0] < began + LIMIT + 5


def test_no_more_of_an_answer_is_read_than_a_little(google, key, monkeypatch):
    """It could be endless, and fill the memory."""
    real, read = gmail_api._post, []
    monkeypatch.setattr(
        gmail_api, "_post", lambda *given: read.append(real(*given)) or read[-1]
    )
    google.answers = [(403, b"x" * (gmail_api.MOST_BYTES + 5000))]
    assert refused(GmailProvider(key=key, mailbox=MAILBOX)).code == "unclear"
    assert len(read[-1].data) == gmail_api.MOST_BYTES == 256 * 1024


# ---- Before a connection stands ----------------------------------------------


def unused_port():
    """A port on this computer where nobody listens."""
    with socket.socket() as one:
        one.bind(("127.0.0.1", 0))
        return one.getsockname()[1]


def connected(google, key):
    """A provider that has its token, so that the next thing is the message."""
    provider = GmailProvider(key=key, mailbox=MAILBOX, seconds=LIMIT)
    provider.send(letter())
    google.asked.clear()
    return provider


def test_nobody_answers(google, key, lookup):
    """No connection, so surely not sent."""
    provider = connected(google, key)
    lookup[:] = [unused_port()]
    error = refused(provider)
    assert (error.code, error.perhaps_sent) == ("unreachable", False)


def test_the_name_is_unknown(google, key, monkeypatch):
    """The same without an address."""
    provider = connected(google, key)

    def fail(*args, **kwargs):
        raise socket.gaierror(8, SPOKEN)

    monkeypatch.setattr(socket, "getaddrinfo", fail)
    error = refused(provider)
    assert (error.code, error.perhaps_sent) == ("unreachable", False)


def test_the_next_address_is_tried(google, key, lookup):
    """A name has several addresses, and the first may be down."""
    lookup.insert(0, unused_port())
    GmailProvider(key=key, mailbox=MAILBOX).send(letter())
    assert len(google.messages()) == 1


def test_a_server_that_never_speaks_tls(google, key, lookup):
    """It takes the connection and is silent. Nothing of the message has left,
    and the time limit holds."""
    provider = connected(google, key)
    with socket.socket() as mute:
        mute.bind(("127.0.0.1", 0))
        mute.listen()
        lookup[:] = [mute.getsockname()[1]]
        began = time.monotonic()
        error = refused(provider)
    assert (error.code, error.perhaps_sent) == ("unreachable", False)
    assert time.monotonic() - began < LIMIT + 5


def test_a_timer_that_is_late_leaves_the_sockets_own_limit(
    google, key, lookup, monkeypatch
):
    """A busy server may run the timer's thread late. Silence ends in time."""
    provider, over = connected(google, key), threading.Event()
    usual = gmail_api._Line._cut
    monkeypatch.setattr(
        gmail_api._Line, "_cut", lambda self: over.wait(LIMIT + 10) or usual(self)
    )
    with socket.socket() as mute:
        mute.bind(("127.0.0.1", 0))
        mute.listen()
        lookup[:] = [mute.getsockname()[1]]
        began = time.monotonic()
        error = refused(provider)
        took = time.monotonic() - began
        over.set()
    assert (error.code, error.perhaps_sent) == ("unreachable", False)
    assert took < LIMIT + 5


def test_a_server_that_speaks_tls_too_slowly(google, key, lookup):
    """A byte now and then is no silence, so only the timer can end it."""
    provider = connected(google, key)
    over = threading.Event()

    def drip(server):
        """The beginning of an answer in TLS, without an end."""
        line, _ = server.accept()
        with line:
            until = time.monotonic() + 20
            part = b"\x16\x03\x03\x40\x00"
            while time.monotonic() < until and not over.wait(0.05):
                try:
                    line.sendall(part)
                except OSError:
                    return
                part = b"\x00"

    with socket.socket() as slow:
        slow.bind(("127.0.0.1", 0))
        slow.listen()
        thread = threading.Thread(target=drip, args=(slow,), daemon=True)
        thread.start()
        lookup[:] = [slow.getsockname()[1]]
        began = time.monotonic()
        error = refused(provider)
        took = time.monotonic() - began
        over.set()
        thread.join(5)
    assert (error.code, error.perhaps_sent) == ("unreachable", False)
    assert LIMIT - 1 < took < LIMIT + 5


def test_a_certificate_for_another_name_gets_nothing(google, key, monkeypatch):
    """It is trusted, and isn't Google's."""
    provider = connected(google, key)
    monkeypatch.setattr(
        gmail_api, "SEND_URL", gmail_api.SEND_URL.replace("gmail.", "mail.", 1)
    )
    monkeypatch.setattr(f"{__name__}.NAMES", (*NAMES, "mail.googleapis.com"))
    error = refused(provider)
    assert (error.code, error.perhaps_sent) == ("unreachable", False)
    assert google.asked == []


def test_without_a_thread_for_the_timer_nothing_is_sent(google, key, monkeypatch):
    """A server can have no more of them. Without the timer a send could last
    for ever."""
    provider = connected(google, key)

    def fail(self):
        raise RuntimeError("can't start new thread")

    monkeypatch.setattr(threading.Timer, "start", fail)
    error = refused(provider)
    assert (error.code, error.perhaps_sent) == ("unreachable", False)
    assert google.asked == []


def test_an_unknown_certificate_gets_nothing(google, key, monkeypatch):
    """Without the made-up certificate among the trusted ones, neither the
    token nor the message is asked for."""
    provider = connected(google, key)
    monkeypatch.delenv("SSL_CERT_FILE")
    error = refused(provider)
    assert (error.code, error.perhaps_sent) == ("unreachable", False)
    assert google.asked == []


def test_no_thread_and_no_log_is_left(google, key, caplog):
    """Each timer ends with its send, and nothing is logged."""
    before = {each for each in threading.enumerate() if isinstance(each, TIMER)}
    with caplog.at_level(logging.DEBUG):
        GmailProvider(key=key, mailbox=MAILBOX).send(letter())
        google.answers = [BREAK]
        refused(GmailProvider(key=key, mailbox=MAILBOX))
    until = time.monotonic() + 5
    while (left := timers() - before) and time.monotonic() < until:
        time.sleep(0.01)
    assert not left
    for private in (TO, MAILBOX, TOKEN, "PRIVATE KEY"):
        assert private not in caplog.text


TIMER = type(threading.Timer(0, print))


def timers():
    """The timers that run."""
    return {each for each in threading.enumerate() if isinstance(each, TIMER)}


# ---- Through a proxy ---------------------------------------------------------


@pytest.fixture
def proxy(google, lookup, monkeypatch):
    """A made-up proxy, the only way to Google. ``heard`` holds what it was
    asked in the clear, and ``says`` is its answer."""
    heard, ports = [], list(lookup)
    lookup.clear()
    found = SimpleNamespace(heard=heard, says=b"HTTP/1.1 200 OK\r\n\r\n")

    class Hop(socketserver.BaseRequestHandler):
        """One connection through it."""

        def handle(self):
            """Read the request for one, then pass everything on."""
            asked = b""
            while not asked.endswith(b"\r\n\r\n"):
                asked += self.request.recv(1)
            heard.append(asked.decode())
            self.request.sendall(found.says)
            if b" 200 " not in found.says:
                return
            with socket.create_connection(("127.0.0.1", ports[0])) as on:
                lines = [self.request, on]
                while True:
                    for one in select.select(lines, [], [], 20)[0]:
                        data = one.recv(65536)
                        if not data:
                            return
                        lines[one is self.request].sendall(data)

    server = socketserver.ThreadingTCPServer(("127.0.0.1", 0), Hop)
    server.daemon_threads, server.block_on_close = True, False
    threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
    found.at = f"127.0.0.1:{server.server_address[1]}"
    monkeypatch.setenv("HTTPS_PROXY", f"http://{found.at}")
    yield found
    server.shutdown()
    server.server_close()


def test_the_servers_proxy_is_used(google, key, proxy):
    """As some parishes reach the internet only through one. It hears which
    host is asked for and nothing else: the rest is encrypted to Google."""
    GmailProvider(key=key, mailbox=MAILBOX).send(letter())
    assert len(google.messages()) == 1
    assert [each.split("\r\n")[0] for each in proxy.heard] == [
        f"CONNECT {name}:443 HTTP/1.{proxy.heard[0][proxy.heard[0].index('/1.') + 3]}"
        for name in NAMES
    ]
    assert not any("uthorization" in each for each in proxy.heard)


@pytest.mark.parametrize("form", ["http://pat:p%40ss@{}", "pat:p%40ss@{}"])
def test_a_proxys_password_goes_to_the_proxy_alone(
    google, key, proxy, monkeypatch, form
):
    """Also if the address is written without its beginning, as others take it."""
    monkeypatch.setenv("HTTPS_PROXY", form.format(proxy.at))
    GmailProvider(key=key, mailbox=MAILBOX).send(letter())
    wanted = base64.b64encode(b"pat:p@ss").decode()
    assert all(f"Proxy-Authorization: Basic {wanted}\r" in x for x in proxy.heard)
    assert not any("Proxy-Authorization" in heads for _, heads, _ in google.asked)


def test_a_proxy_that_refuses_or_is_silent(google, key, proxy, monkeypatch):
    """Nothing was sent, its words are in no error, and the limit holds."""
    for says in (f"HTTP/1.1 407 {SPOKEN}\r\n\r\n".encode(), b"HTTP/1.1 2"):
        proxy.says = says
        began = time.monotonic()
        error = refused(GmailProvider(key=key, mailbox=MAILBOX, seconds=LIMIT))
        assert (error.code, error.perhaps_sent) == ("unreachable", False)
        assert time.monotonic() - began < LIMIT + 5
    assert google.asked == []


def test_a_proxy_is_not_used_where_it_is_not_wanted(google, key, lookup, monkeypatch):
    """By ``NO_PROXY``, as everywhere."""
    monkeypatch.setenv("HTTPS_PROXY", f"http://127.0.0.1:{unused_port()}")
    monkeypatch.setenv("NO_PROXY", "googleapis.com")
    GmailProvider(key=key, mailbox=MAILBOX).send(letter())
    assert len(google.messages()) == 1


@pytest.mark.parametrize(
    "address",
    [
        "https://p.example.org",
        "socks5://p.example.org",
        "http://:3",
        "x:y",
        "http://my proxy:80",
        "http://a\x01b:80",
        "  ",
        "http://us\udcffer:secret@p.example.org:80",
    ],
    ids=ascii,
)
def test_a_proxy_that_cant_be_used(google, key, monkeypatch, address):
    """It isn't passed by without a word, and the error doesn't repeat it."""
    monkeypatch.setenv("HTTPS_PROXY", address)
    error = refused(GmailProvider(key=key, mailbox=MAILBOX))
    assert (error.code, error.perhaps_sent) == ("bad_proxy", False)
    assert google.asked == []


# ---- What never leaves this computer -----------------------------------------


def test_hidden_recipients_are_refused(lookup, key):
    """Until a real message has shown that Google hides them."""
    error = refused(
        GmailProvider(key=key, mailbox=MAILBOX), letter(bcc=["b@example.org"])
    )
    assert (error.code, error.perhaps_sent) == ("hidden", False)


def test_only_the_smoke_test_may_hide_recipients():
    """Nothing that is installed switches it on."""
    places = [
        path.relative_to(ROOT).as_posix()
        for part in ("src", "scripts")
        for path in (ROOT / part).rglob("*.py")
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        if isinstance(node, ast.Call)
        and getattr(node.func, "attr", getattr(node.func, "id", "")) == "GmailProvider"
        and any(word.arg in ("hidden", None) for word in node.keywords)
    ]
    assert places == ["scripts/smoke-tests/gmail-send-only.py"]


@pytest.mark.parametrize(
    ("entry", "address"),
    [
        (TO, TO),
        ("o'neil+choir.2@mail-1.example.org", None),
        (f"Pat Example <{TO}>", TO),
        (f"St. Example Parish <{TO}>", TO),
        (f'"Doe, Pat \\"Patty\\"" <{TO}>', TO),
        (f"Zoë Müller <{TO}>", TO),
        (f'"Müller, Zoë" <{TO}>', TO),
        (f"{'Parish of a Saint ' * 9}<{TO}>", TO),
        (f'"{"Müller, " * 40}" <{TO}>', TO),
        (f"<{TO}>", TO),
        (f'"Pat @ Home" <{TO}>', TO),
    ],
)
def test_who_it_goes_to(google, key, entry, address):
    """Each of these gives one address, and everyone who reads the message
    finds that one, in every place."""
    message = letter(to=[entry, "a@example.org"], cc=[entry], sender=entry)
    GmailProvider(key=key, mailbox=MAILBOX).send(message)
    (got,) = google.messages()
    wanted = address or entry
    assert [each.addr_spec for each in got["To"].addresses] == [wanted, "a@example.org"]
    for name in ("Cc", "From"):
        assert [each.addr_spec for each in got[name].addresses] == [wanted]


BAD = [
    "",
    "pat",
    "@",
    "<",
    '"',
    "pat@",
    "@example.org",
    "a b@example.org",
    "pat@example.org\\",
    ".pat@example.org",
    "pat@-example.org",
    "pat@[192.0.2.1]",
    '"pat"@example.org',
    "pat@example.org, x@example.org",
    "pat@example.org x@example.org",
    "choir:pat@example.org;",
    "Doe, Pat <pat@example.org>",
    "x@example.org <pat@example.org>",
    '"Pat" x@example.org <pat@example.org>',
    '"Pat\\" <pat@example.org>',
    '"Pat \\" x@example.org, \\"" <pat@example.org>',
    '"x@example.org \\\\" <pat@example.org>',
    "Pat <pat@example.org> x@example.org",
    "Pat <pat@example.org> <x@example.org>",
    "Pat (x@example.org) <pat@example.org>",
    "=?utf-8?q?x=40example.org=2C?= <pat@example.org>",
    "zoë@example.org",
    "pat@bücher.example",
    f"{'a' * 65}@example.org",
    f"pat@{'a' * 64}.org",
    f"pat@{'a.' * 130}org",
    None,
    7,
    *(
        f"Pat{mark}Bcc: x@example.org <pat@example.org>"
        for mark in "\0\t\n\r\x0b\x0c\x1b\x1c\x7f\x85\u2028\u2029\ud800"
    ),
    *(f"Pat{mark}<pat@example.org>" for mark in "\0\t\n\r\x1b\x85\u2028\ud800"),
    *(f"pat@example.org{mark}" for mark in " \0\t\n\r\x85\u2028"),
]


@pytest.mark.parametrize("entry", BAD, ids=ascii)
def test_an_entry_that_is_not_one_plain_address(lookup, key, entry):
    """Else a name from outside could send the message to somebody else, or to
    one more, or Google couldn't read it."""
    provider = GmailProvider(key=key, mailbox=MAILBOX, hidden=True)
    for values in (
        {"to": [entry]},
        {"cc": [entry]},
        {"bcc": [entry]},
        {"to": ["a@example.org", entry]},
        {"sender": entry},
    ):
        error = refused(provider, letter(**values))
        assert (error.code, error.perhaps_sent) == ("bad_message", False), values


@pytest.mark.parametrize("values", [{"to": []}, {"to": TO}, {"to": None}])
def test_an_email_to_nobody_or_to_a_text(lookup, key, values):
    """A text alone would be read letter by letter."""
    error = refused(GmailProvider(key=key, mailbox=MAILBOX), letter(**values))
    assert (error.code, error.perhaps_sent) == ("bad_message", False)


def test_a_subject_can_add_nobody(google, key):
    """A line break is refused. Anything else stays in the subject."""
    provider = GmailProvider(key=key, mailbox=MAILBOX)
    for mark in "\n\r\x0b\x0c\x1c\x85\u2028":
        message = letter(subject=f"One{mark}Bcc: x@example.org")
        assert refused(provider, message).code == "bad_message", ascii(mark)
    for mark in ("\t", "\0", "=?utf-8?q?=0D=0A?= ", " " * 90):
        google.asked.clear()
        provider.send(letter(subject=f"One{mark}Bcc: x@example.org"))
        (got,) = google.messages()
        assert got["Bcc"] is None and got["To"].addresses[0].addr_spec == TO


@pytest.mark.parametrize(
    "header", ["Bcc: x@example.org", "To: x@example.org", "X-Other: 1", "Cc: pat"]
)
def test_the_finished_message_is_read_again(lookup, key, monkeypatch, header):
    """Whatever a library makes of it: who it goes to is what was asked for."""
    real = gmail_api.build_message

    def careless(message):
        """A message with one header more than it shows."""
        made = real(message)
        bytes_of = made.as_bytes
        made.as_bytes = lambda **given: f"{header}\r\n".encode() + bytes_of(**given)
        return made

    monkeypatch.setattr(gmail_api, "build_message", careless)
    assert refused(GmailProvider(key=key, mailbox=MAILBOX)).code == "bad_message"


def test_both_ways_to_read_the_addresses_must_agree(lookup, key, monkeypatch):
    """If either finds somebody else, nobody knows what Google would find."""
    real = gmail_api.build_message

    def careless(message):
        """A message that goes to another."""
        return real(dataclasses.replace(message, to=["x@example.org"]))

    def fooled(texts):
        """The older reader finds just those who were asked for."""
        return [("", TO)] if "x@example.org" in texts else getaddresses(texts)

    monkeypatch.setattr(gmail_api, "build_message", careless)
    monkeypatch.setattr(gmail_api, "getaddresses", fooled)
    assert refused(GmailProvider(key=key, mailbox=MAILBOX)).code == "bad_message"


def test_another_address_in_the_finished_message(lookup, key, monkeypatch):
    """The same headers, and one of them says something else."""
    real = gmail_api.build_message
    for name in ("to", "cc", "sender"):
        wrong = "x@example.org" if name == "sender" else ["x@example.org"]
        monkeypatch.setattr(
            gmail_api,
            "build_message",
            lambda message, n=name, w=wrong: real(
                dataclasses.replace(message, **{n: w})
            ),
        )
        message = letter(cc=["c@example.org"])
        error = refused(GmailProvider(key=key, mailbox=MAILBOX), message)
        assert error.code == "bad_message", name


def test_every_error_while_building_is_one_of_ours(lookup, key, tmp_path, monkeypatch):
    """Without the name of a file or the text of a header."""
    provider = GmailProvider(key=key, mailbox=MAILBOX)
    lost = Attachment(tmp_path / SPOKEN)
    here = tmp_path / "here"
    here.write_bytes(b"x")
    for values in (
        {"text": None},
        {"text": "\ud800"},
        {"text": 5},
        {"attachments": [lost]},
        {"attachments": [Attachment(here, SPOKEN)]},
        {"attachments": [None]},
        {"bcc": None},
    ):
        assert refused(provider, letter(**values)).code == "bad_message", values
    for kind in (HeaderWriteError, IndexError, AttributeError, RecursionError):

        def fail(message, kind=kind):
            raise kind(SPOKEN)

        monkeypatch.setattr(gmail_api, "build_message", fail)
        assert refused(provider).code == "bad_message"


def test_a_message_that_is_too_large(lookup, key, tmp_path):
    """It is refused before anybody is asked."""
    file = tmp_path / "large.bin"
    file.write_bytes(b"x" * gmail_api.MAX_MESSAGE_BYTES)
    message = letter(attachments=[Attachment(file)])
    assert refused(GmailProvider(key=key, mailbox=MAILBOX), message).code == "too_large"


@pytest.mark.parametrize("mailbox", ["", " ", None, "pat", "zoë@example.org", 5])
def test_a_mailbox_that_is_no_address(key, mailbox):
    """An empty one would have Google send as the service account itself."""
    with pytest.raises(GmailError) as caught:
        GmailProvider(key=key, mailbox=mailbox)
    assert caught.value.code == "no_mailbox"


@pytest.mark.parametrize(
    "broken",
    [{}, None, {"client_email": TO}, {"private_key": SPOKEN}, {"private_key": None}],
)
def test_a_key_that_cant_be_used(key, broken):
    """It is refused at once, without a word of it."""
    given = {**key, **broken} if broken and "private_key" in broken else broken
    with pytest.raises(GmailError) as caught:
        GmailProvider(key=given, mailbox=MAILBOX)
    assert caught.value.code == "bad_key"
    assert caught.value.__suppress_context__
    told = "".join(traceback.format_exception(caught.value))
    assert SPOKEN not in told and TO not in told


# ---- What the other tools have stays as it was -------------------------------


def test_the_configuration_offers_no_new_provider():
    """The CLI tools choose as before."""
    for name in ("gmail", "gmail-api", "gmail_api"):
        with pytest.raises(ConfigError, match="must be google-workspace"):
            provider_from_config({"provider": name})


@pytest.mark.parametrize(
    ("file", "imports"),
    [
        (
            "base.py",
            {
                "__future__",
                "abc",
                "collections.abc",
                "dataclasses",
                "datetime",
                "email.message",
                "email.utils",
                "parishkit.config",
                "pathlib",
                "re",
                "typing",
            },
        ),
        (
            "google_workspace.py",
            {
                "__future__",
                "base64",
                "collections.abc",
                "dataclasses",
                "parishkit.config",
                "parishkit.email.base",
                "parishkit.google.auth",
                "pathlib",
                "smtplib",
                "ssl",
                "typing",
            },
        ),
    ],
)
def test_what_stewardship_shares_loads_nothing_new(file, imports):
    """Stewardship sends all its mail with ``email/base.py`` and takes two
    names from ``google_workspace.py``. Neither may come to load this back-end
    or a package that its image lacks."""
    tree = ast.parse((ROOT / "src/parishkit/email" / file).read_text())
    found = set()
    for node in tree.body:
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            found.add(node.module)
    assert found == imports
