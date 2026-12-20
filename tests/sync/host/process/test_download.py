"""Downloads by the real curl against a local TLS server (tier P, #2225).

The fake curl models none of curl's flags (tier L pins the argument list
whole); these nodes prove, against Ubuntu's own ``/usr/bin/curl``, what
``download.call``'s list relies on: ``--capath /dev/null/nonexistent``
accepted beside ``--cacert`` (only that: no authority is installed in
the container's ``/etc/ssl/certs``, which every tier P node shares, so
dropping the flag is held by tier L's pinned list); curl's words first
and ``-w``'s code last in one output; ``-q`` against a curlrc and the
base environment against the tool's own (its ``OPENSSL_CONF``,
``SSLKEYLOGFILE`` and curlrc prove that; the certificate and proxy
variables the flags override anyway); an empty 200 still a file;
``--location`` with HTTPS-only redirects and at most five;
``--max-filesize`` with a length, without one and chunked;
``--max-time`` ending a stall before the supervisor does; and ``-o``
writing in place into the file ``durable`` made for it (cosign's,
``Durable.write_by``), keeping its inode, owner and mode.

The server is a child this test starts with ``os.posix_spawn`` (never a
thread in the test process, #2913) and stops through its pidfd. Its
certificates come from two throwaway authorities, A (``download.CA_BUNDLE``
here) and B, made here with ``cryptography``; nothing is committed.
Without ``cryptography`` the module fails to import, and without curl
8.4.0 or later each node fails: neither skips.
"""

from ..tiers import require

require("PARISHKIT_RUN_SYNC_PROCESS_TESTS")

import dataclasses  # noqa: E402
import datetime  # noqa: E402
import ipaddress  # noqa: E402
import os  # noqa: E402
import re  # noqa: E402
import signal  # noqa: E402
import socket  # noqa: E402
import sys  # noqa: E402
import time  # noqa: E402
from pathlib import Path  # noqa: E402

import pytest  # noqa: E402
from cryptography import x509  # noqa: E402
from cryptography.hazmat.primitives import hashes  # noqa: E402
from cryptography.hazmat.primitives.asymmetric import ec  # noqa: E402
from cryptography.hazmat.primitives.serialization import (  # noqa: E402
    Encoding,
    NoEncryption,
    PrivateFormat,
)
from cryptography.x509.oid import NameOID  # noqa: E402

from parishkit.hosttools import download, syscalls  # noqa: E402
from parishkit.hosttools.host import Host  # noqa: E402
from parishkit.hosttools.supervise import Call  # noqa: E402
from parishkit.sync.host import oneoff, paths  # noqa: E402

PEM = Encoding.PEM
LIMIT = 4096
BODY = bytes(range(256)) * 8
# Each download's total, in seconds (#2225): far past what one from
# 127.0.0.1 takes; its call's limit is this and download.MARGIN.
TOTAL = 20
# Each node's own outer bound, in seconds (#2225): its calls are each
# bounded by their limit and the server is killed at the end, so a node
# that takes longer has lost a bound.
NODE_LIMIT = 90
# P7's own outer bound, in seconds (#2225): its three downloads, each
# bounded by its call's limit (TOTAL and download.MARGIN).
IN_PLACE_LIMIT = 3 * (TOTAL + download.MARGIN)

# The server: 127.0.0.1's TLS (1.2 at most) on the listening socket it
# inherits (its descriptor's number is an argument), its answer chosen
# by the path, killed by its own alarm if the test is (#2225: its
# deadline, NODE_LIMIT and a little). Its stderr is /dev/null.
SERVER = r"""
import http.server, signal, socket, ssl, sys, time

cert, key = sys.argv[1:3]
port, limit, listening, deadline = map(int, sys.argv[3:])


class Handler(http.server.BaseHTTPRequestHandler):
    def answer(self, code, data=b"", length=True, **headers):
        self.send_response(code)
        for name, value in headers.items():
            self.send_header(name, value)
        if length:
            self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        path = self.path
        if path == "/ok":
            self.answer(200, bytes(range(256)) * 8)
        elif path == "/empty":
            self.answer(200)
        elif path in ("/to-ok", "/to-http"):
            scheme = "https" if path == "/to-ok" else "http"
            self.answer(302, Location=f"{scheme}://127.0.0.1:{port}/ok")
        elif path.startswith("/hop/"):
            hop = int(path.removeprefix("/hop/"))
            self.answer(302, Location="/ok" if hop >= 5 else f"/hop/{hop + 1}")
        elif path == "/big":
            self.answer(200, b"x" * (limit + 1))
        elif path == "/unsized":  # one write, far past curl's buffer
            self.answer(200, b"x" * (limit * 256), length=False)
        elif path == "/chunked":  # HTTP/1.1, 16 chunks of half the limit
            self.protocol_version = "HTTP/1.1"
            chunked = {"Transfer-Encoding": "chunked", "Connection": "close"}
            self.answer(200, length=False, **chunked)
            piece = b"x" * (limit // 2)
            for _ in range(16):
                self.wfile.write(b"%x\r\n%s\r\n" % (len(piece), piece))
            self.wfile.write(b"0\r\n\r\n")
        elif path == "/stall":
            time.sleep(120)  # never answers: the server is killed first
        else:
            self.answer(404)


context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
context.maximum_version = ssl.TLSVersion.TLSv1_2
context.load_cert_chain(cert, key)
server = http.server.ThreadingHTTPServer(
    ("127.0.0.1", port), Handler, bind_and_activate=False
)
server.socket.close()
server.socket = context.wrap_socket(socket.socket(fileno=listening), server_side=True)
signal.alarm(deadline)
server.serve_forever()
"""

# An OpenSSL configuration that demands TLS 1.3, which the server never
# speaks: curl given it (OPENSSL_CONF) cannot connect.
TLS13_ONLY = """openssl_conf = init
[init]
ssl_conf = ssl
[ssl]
system_default = defaults
[defaults]
MinProtocol = TLSv1.3
"""


def authority(directory, name):
    """A throwaway authority ``name`` and a server certificate it signs
    for 127.0.0.1, written in ``directory``; return the paths of the
    authority's certificate, the server's and its key."""
    now = datetime.datetime.now(datetime.UTC)
    day = datetime.timedelta(days=1)
    keys = [ec.generate_private_key(ec.SECP256R1()) for _ in range(2)]
    issuer = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, f"tier P {name}")])
    address = x509.IPAddress(ipaddress.ip_address("127.0.0.1"))
    made = []
    for key, ca in zip(keys, (True, False), strict=True):
        builder = (
            x509.CertificateBuilder()
            .subject_name(issuer if ca else x509.Name([]))
            .issuer_name(issuer)
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - day)
            .not_valid_after(now + day)
            .add_extension(x509.BasicConstraints(ca=ca, path_length=None), True)
        )
        if not ca:
            # Its address; no more, as OpenSSL's default checks (curl's)
            # need no more.
            builder = builder.add_extension(
                x509.SubjectAlternativeName([address]), True
            )
        made.append(builder.sign(keys[0], hashes.SHA256()).public_bytes(PEM))
    made.append(keys[1].private_bytes(PEM, PrivateFormat.PKCS8, NoEncryption()))
    files = [directory / f"{name}-{part}.pem" for part in ("ca", "server", "key")]
    for file, data in zip(files, made, strict=True):
        file.write_bytes(data)
    return files


def closed_port():
    """A port at 127.0.0.1 nothing listens on (one just let go)."""
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@pytest.fixture
def servers(machine, trusted, tmp_path, monkeypatch):
    """A's server and B's, each a child of this test, as their URLs'
    starts; ``download.CA_BUNDLE`` names A's authority, and
    ``paths.WORK_DIR`` a scratch directory of root's (``layout``). Each node fails
    first unless ``/usr/bin/curl`` is 8.4.0 or later (its
    ``--max-filesize`` stops a transfer of unknown size)."""
    supervisor, _ = machine
    assert os.path.isfile(paths.CURL), "tier P needs curl 8.4.0 or later"
    # curl --version: 10 s and a 1 s grace bound it (#2225).
    found = Host(oneoff.check, supervisor).run(
        Call("curl", (str(paths.CURL), "--version"), 10, 1)
    )
    version = re.match(rb"curl ([0-9]+)\.([0-9]+)\.([0-9]+) ", found.output or b"")
    assert version and tuple(map(int, version.groups())) >= (8, 4, 0), found.output
    started = []

    def serve(name):
        """Start ``name``'s server; return its URL's start."""
        _, cert, key = authority(tmp_path, name)
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen()
            port = listener.getsockname()[1]
            # Its own number, inheritable for this spawn alone: the test
            # process starts nothing else meanwhile, and closes it next.
            listener.set_inheritable(True)
            deadline = NODE_LIMIT + 30
            given = map(str, (cert, key, port, LIMIT, listener.fileno(), deadline))
            pid = os.posix_spawn(
                sys.executable,
                [sys.executable, "-I", "-c", SERVER, *given],
                {"PATH": "/usr/bin:/bin"},
                file_actions=[
                    (os.POSIX_SPAWN_OPEN, 0, "/dev/null", os.O_RDONLY, 0),
                    (os.POSIX_SPAWN_OPEN, 1, "/dev/null", os.O_WRONLY, 0),
                    (os.POSIX_SPAWN_DUP2, 1, 2),
                ],
                setsigmask=(),
                setsigdef=syscalls.catchable_signals(),
            )
        started.append(os.pidfd_open(pid))
        return f"https://127.0.0.1:{port}"

    monkeypatch.setattr(paths, "WORK_DIR", trusted)
    try:
        urls = {"A": serve("A"), "B": serve("B")}
        monkeypatch.setattr(download, "CA_BUNDLE", tmp_path / "A-ca.pem")
        yield urls
    finally:
        for pidfd in started:
            signal.pidfd_send_signal(pidfd, signal.SIGKILL)
            os.waitid(os.P_PIDFD, pidfd, os.WEXITED)
            os.close(pidfd)


def got():
    """Where each download is written: ``got`` in the work directory."""
    return Path(paths.WORK_DIR / "got")


def layout():
    """Sync's layout, with the places the fixtures point ``paths`` at now
    (its scratch working and library directories), as download is given
    it."""
    return dataclasses.replace(
        paths.LAYOUT,
        work_dir=paths.WORK_DIR,
        lib_dir=paths.LIB_DIR,
        cosign=paths.COSIGN,
    )


def fetched(supervisor, url, total=TOTAL, env=None):
    """The ``Result`` of ``download.call`` for ``url`` through the real
    host, any file an earlier call left removed first; ``env`` replaces
    the call's own (a test's, to prove what curl reads)."""
    got().unlink(missing_ok=True)
    call = download.call(layout(), "a test download", url, got(), LIMIT, total)
    if env is not None:
        call = dataclasses.replace(call, env=env)
    return Host(oneoff.check, supervisor).run(call)


def received():
    """The download at ``got``, read as the flows read it."""
    store = Host(oneoff.check).durable()
    work = store.open_trusted(paths.WORK_DIR)
    try:
        return download.received(layout(), store, work, "got", LIMIT)
    finally:
        store.close(work)


def test_a_200_from_a_server_of_a_trusted_authority_downloads(machine, servers):
    # --capath /dev/null/nonexistent beside --cacert, -w's form: 200.
    # An empty body is an empty file, which curl makes (its "force
    # creation of an empty output file"), so received() refuses none.
    started = time.monotonic()
    supervisor, reports = machine
    host = Host(oneoff.check, supervisor)
    store = host.durable()
    work = store.open_trusted(paths.WORK_DIR)
    try:
        for path, body in (("ok", BODY), ("empty", b"")):
            url = f"{servers['A']}/{path}"
            download.fetch(
                layout(), host.run, store, work, "x", url, got(), LIMIT, TOTAL
            )
            assert download.received(layout(), store, work, "got", LIMIT) == body
    finally:
        store.close(work)
    assert reports == []
    assert time.monotonic() - started < NODE_LIMIT


def test_curls_words_come_first_and_the_http_code_last(machine, servers):
    started = time.monotonic()
    supervisor, _ = machine
    untrusted = fetched(supervisor, f"{servers['B']}/ok")
    assert untrusted.ended.status == 60
    assert re.fullmatch(rb"curl: \(60\) [^\n]*\n.*000", untrusted.output, re.DOTALL)
    missing = fetched(supervisor, f"{servers['A']}/missing")
    assert missing.ended.status == 22
    assert re.fullmatch(rb"curl: \(22\) [^\n]*404\n.*404", missing.output, re.DOTALL)
    refused = download.refusal(
        missing, "a test download", "x", LIMIT, TOTAL, paths.WORK_DIR
    )
    assert (refused.status, refused.http) == (22, "404")
    assert time.monotonic() - started < NODE_LIMIT


def test_no_curlrc_and_nothing_of_the_tools_environment_reaches_curl(
    machine, servers, tmp_path, monkeypatch
):
    started = time.monotonic()
    supervisor, _ = machine
    home = tmp_path / "home"
    home.mkdir()
    proxy = f"127.0.0.1:{closed_port()}"
    (home / ".curlrc").write_text(f"insecure\nproxy = {proxy}\n")
    curlrc = (("HOME", str(home)), ("CURL_HOME", str(home)))
    assert fetched(supervisor, f"{servers['B']}/ok", env=curlrc).ended.status == 60
    # The tool's own environment, which the real spawn never passes on.
    # SSL_CERT_FILE, CURL_CA_BUNDLE and the proxy variables are belt and
    # braces: --cacert and --noproxy override them anyway. OPENSSL_CONF,
    # SSLKEYLOGFILE and HOME/CURL_HOME are what prove it closed: no flag
    # overrides the first two, and -q aside the curlrc would be read.
    (tmp_path / "tls13.cnf").write_text(TLS13_ONLY)
    for name, value in (
        *(
            (name, str(tmp_path / "B-ca.pem"))
            for name in ("SSL_CERT_FILE", "CURL_CA_BUNDLE")
        ),
        *((name, f"http://{proxy}") for name in ("https_proxy", "HTTPS_PROXY")),
        ("ALL_PROXY", f"http://{proxy}"),
        ("OPENSSL_CONF", str(tmp_path / "tls13.cnf")),
        ("SSLKEYLOGFILE", str(tmp_path / "keys")),
        *curlrc,
    ):
        monkeypatch.setenv(name, value)
    assert fetched(supervisor, f"{servers['B']}/ok").ended.status == 60
    trusted = fetched(supervisor, f"{servers['A']}/ok")
    assert (trusted.ended.status, trusted.output, received()) == (0, b"200", BODY)
    assert not (tmp_path / "keys").exists()
    assert time.monotonic() - started < NODE_LIMIT


def test_redirects_are_followed_to_https_only_and_at_most_five(machine, servers):
    started = time.monotonic()
    supervisor, _ = machine
    moved = fetched(supervisor, f"{servers['A']}/to-ok")
    assert (moved.ended.status, moved.output, received()) == (0, b"200", BODY)
    assert fetched(supervisor, f"{servers['A']}/to-http").ended.status == 1
    five = fetched(supervisor, f"{servers['A']}/hop/1")
    assert (five.ended.status, five.output) == (0, b"200")
    assert fetched(supervisor, f"{servers['A']}/hop/0").ended.status == 47
    assert time.monotonic() - started < NODE_LIMIT


def test_a_file_past_its_limit_is_stopped_with_or_without_its_length(machine, servers):
    started = time.monotonic()
    supervisor, _ = machine
    # Its length known, curl refuses it before writing a byte.
    assert fetched(supervisor, f"{servers['A']}/big").ended.status == 63
    assert not got().exists()
    # Its length unknown, curl 8.4 and later stop it mid-transfer: the
    # server's one write far past the limit makes curl's first read
    # cross it, and curl checks before it writes, so it leaves at most
    # the limit (none, or what came in reads before), never more.
    assert fetched(supervisor, f"{servers['A']}/unsized").ended.status == 63
    assert (got().stat().st_size if got().exists() else 0) <= LIMIT
    # Chunked (HTTP/1.1), its length unknown too: libcurl's chunk decoder
    # writes it, a path of its own (S-2). /run's bound rests on this.
    unbounded = (
        "noble's curl does not stop a chunked body past --max-filesize: "
        "/run then needs a size watch on the -o file (#2225, S-2)"
    )
    chunked = fetched(supervisor, f"{servers['A']}/chunked")
    assert chunked.ended.status == 63, f"{unbounded}: {chunked}"
    assert (got().stat().st_size if got().exists() else 0) <= LIMIT, unbounded
    assert time.monotonic() - started < NODE_LIMIT


def test_a_stall_ends_at_curls_own_deadline_before_the_supervisors(machine, servers):
    # --max-time 2: curl's own 28, not the supervisor's stop at the
    # call's limit (2 s and download.MARGIN); its bound here is just under
    # that limit (#2225), so only curl's own deadline can meet it.
    supervisor, _ = machine
    started = time.monotonic()
    stalled = fetched(supervisor, f"{servers['A']}/stall", total=2)
    assert (stalled.ended.status, stalled.ended.timed_out) == (28, False)
    assert time.monotonic() - started < 2 + download.MARGIN - 0.5


def test_curl_writes_in_place_into_the_file_durable_made_for_it(
    machine, servers, trusted, monkeypatch
):
    # P7 (#2225, 7.2d): write_by makes cosign's temporary file root's
    # 0755 before curl runs, and curl's -o must write into it in place
    # (same inode, owner and mode, one name), or write_by refuses it as
    # not the file made (NotAsMade). A 404 or a file past its limit
    # leaves the cosign there as it was, and no temporary file.
    started = time.monotonic()
    supervisor, reports = machine
    monkeypatch.setattr(paths, "LIB_DIR", trusted)
    monkeypatch.setattr(paths, "COSIGN", trusted / "cosign")
    host = Host(oneoff.check, supervisor)
    store = host.durable()
    cosign = Path(paths.COSIGN)

    def fill(path):
        """curl into the temporary file, from A's ``path``."""
        url = f"{servers['A']}/{path}"
        return lambda temp: download.get(
            layout(), host.run, "x", url, temp, LIMIT, TOTAL
        )

    def check(reader):
        """The file read back must be what the server sent."""
        assert b"".join(store.chunks_of(reader, LIMIT, TOTAL, "reading it")) == BODY

    store.write_by(paths.COSIGN, fill("ok"), check, mode=0o755)
    found = cosign.lstat()
    assert (found.st_mode & 0o7777, found.st_uid, found.st_gid) == (0o755, 0, 0)
    assert (found.st_nlink, cosign.read_bytes()) == (1, BODY)
    assert os.listdir(trusted) == ["cosign"]
    for path, status in (("missing", 22), ("big", 63)):
        with pytest.raises(download.Failed) as raised:
            store.write_by(paths.COSIGN, fill(path), check, mode=0o755)
        assert raised.value.status == status
        assert (cosign.lstat().st_ino, cosign.read_bytes()) == (found.st_ino, BODY)
        assert os.listdir(trusted) == ["cosign"]
    assert reports == []
    assert time.monotonic() - started < IN_PLACE_LIMIT
