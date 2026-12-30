"""Explicit opt-in stock-image validation; never contact ACME or real providers."""

import gzip
import http.client
import json
import os
import socket
import ssl
import struct
import subprocess
import time
import uuid
from concurrent.futures import ThreadPoolExecutor

import pytest

from parishkit.stewardship.deployment import DeploymentProfile
from parishkit.stewardship.runtime_ingress import (
    ARCHIVE_REVIEW,
    ARCHIVE_REVIEW_LIMIT,
    HOSTED_FILE_UPLOAD,
    HOSTED_FILE_UPLOAD_LIMIT,
    ORDINARY_BODY_LIMIT,
    READ_BODY_LIMIT,
    REQUEST_BUFFER,
    SETUP_FILE_UPLOAD,
    SETUP_FILE_UPLOAD_LIMIT,
    STALLED_READER_SECONDS,
    render_caddy,
    render_local_caddy,
)
from parishkit.stewardship.runtime_topology import CADDY_IMAGE
from parishkit.stewardship.static_assets import write_gzip_sidecars

from .test_local_profile import configuration_for
from .test_runtime_topology import caddy_bytes, configuration_at

pytestmark = pytest.mark.skipif(
    os.environ.get("PARISHKIT_RUN_RUNTIME_TESTS") != "1",
    reason="Requires explicitly opted-in disposable Docker runtime validation",
)


def test_stock_caddy_accepts_real_generated_configuration(tmp_path):
    """Adapt offline using the exact release digest and inspect resulting handlers."""
    configuration = configuration_at(tmp_path, production=True)
    result = subprocess.run(
        [
            "docker",
            "run",
            "--rm",
            "--interactive",
            "--network",
            "none",
            "--read-only",
            "--user",
            "10001:10001",
            "--cap-drop",
            "ALL",
            "--cap-add",
            "NET_BIND_SERVICE",
            "--security-opt",
            "no-new-privileges:true",
            CADDY_IMAGE,
            "caddy",
            "adapt",
            "--config",
            "-",
            "--adapter",
            "caddyfile",
        ],
        input=render_caddy(configuration),
        text=True,
        capture_output=True,
        timeout=60,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    adapted = json.loads(result.stdout)
    assert adapted["admin"]["disabled"] is True
    servers = adapted["apps"]["http"]["servers"]
    assert len(servers) == 1
    server = next(iter(servers.values()))
    assert server["listen"] == [":8443"]
    assert server["protocols"] == ["h1", "h2"]
    assert server["read_header_timeout"] == 10_000_000_000
    assert server["write_timeout"] == 380_000_000_000
    assert server["write_idle_timeout"] == STALLED_READER_SECONDS * 1_000_000_000
    for logger in adapted["logging"]["logs"].values():
        encoder = logger["encoder"]
        assert encoder["format"] == "filter"
        assert encoder["fields"]["request"]["filter"] == "delete"
        assert encoder["fields"]["resp_headers"]["filter"] == "delete"
    serialized = json.dumps(adapted)
    assert "172.29.241.10:8000" in serialized
    assert "health_checks" not in serialized
    assert "acme-v02.api.letsencrypt.org" in serialized
    # The maintenance page answers only proxy failures to reach web (#162);
    # Caddy's own 413 gets the too-large page (#2435).
    # Caddy nests both handle_errors blocks in the site's one error route.
    (site,) = server["errors"]["routes"]
    route, too_large = site["handle"][0]["routes"]
    assert "{http.error.status_code} in [502, 503]" in json.dumps(route)
    assert '"status_code":503' in json.dumps(route, separators=(",", ":"))
    assert "updating the site" in json.dumps(route)
    assert "{http.error.status_code} in [413]" in json.dumps(too_large)
    assert '"status_code":413' in json.dumps(too_large, separators=(",", ":"))
    assert "too large to send" in json.dumps(too_large)


def post_headers(port, path, length, *, passes=False, method="POST"):
    """Send the headers of a ``method`` request, claiming ``length`` bytes of body,
    and read the answer.

    No body follows: since Caddy 2.11.8 ``request_body`` refuses an
    over-limit ``Content-Length`` before reading anything. A request that
    Caddy ``passes`` on needs as much body as its buffer takes (#4282); it
    then fails to reach the (absent) application, and Caddy answers without
    waiting for the rest. Returns the status, the headers (lower-cased
    names) and up to 8 KiB of the body.
    """
    # Only the container's throwaway internal CA signs this certificate.
    context = ssl._create_unverified_context()
    raw = socket.create_connection(("127.0.0.1", port), timeout=20)
    with raw, context.wrap_socket(raw, server_hostname="localhost") as connection:
        connection.sendall(
            (
                f"{method} {path} HTTP/1.1\r\nHost: localhost\r\n"
                "Content-Type: multipart/form-data; boundary=pk2435\r\n"
                f"Content-Length: {length}\r\nConnection: close\r\n\r\n"
            ).encode()
        )
        if passes:
            connection.sendall(b"x" * min(length, caddy_bytes(REQUEST_BUFFER)))
        response = http.client.HTTPResponse(connection, method=method)
        response.begin()
        headers = {name.lower(): value for name, value in response.getheaders()}
        return response.status, headers, response.read(8192).decode()


def docker(*arguments, check=True):
    """Run one bounded docker command against this test's containers."""
    return subprocess.run(
        ["docker", *arguments],
        capture_output=True,
        text=True,
        timeout=60,
        check=check,
    )


def run_local_caddy(root, name, network=None, static=None, changes=()):
    """Start the pinned Caddy image on the rendered LOCAL Caddyfile.

    LOCAL serves ``localhost`` under Caddy's internal CA, so nothing contacts
    ACME; its route block is Production's unchanged. ``static``, if given, is
    mounted read-only where Caddy serves ``/static/``. ``changes`` are pairs of a
    text that the Caddyfile holds once or more and what replaces it. Returns the
    published loopback port once Caddy listens. The caller removes ``name`` by name.
    """
    caddyfile = root / "Caddyfile"
    text = render_local_caddy(configuration_for(DeploymentProfile.LOCAL, root))
    for old, new in changes:
        assert old in text, old
        text = text.replace(old, new)
    caddyfile.write_text(text)
    docker(
        "create",
        "--name",
        name,
        *(("--network", network) if network else ()),
        "--read-only",
        "--mount",
        f"type=bind,source={caddyfile},target=/etc/caddy/Caddyfile,readonly",
        *(
            ("--mount", f"type=bind,source={static},target=/srv/static,readonly")
            if static
            else ()
        ),
        "--tmpfs",
        "/data:uid=10001,gid=10001",
        "--tmpfs",
        "/config:uid=10001,gid=10001",
        "--user",
        "10001:10001",
        "--cap-drop",
        "ALL",
        "--security-opt",
        "no-new-privileges:true",
        "--publish",
        "127.0.0.1::8443",
        CADDY_IMAGE,
        "caddy",
        "run",
        "--config",
        "/etc/caddy/Caddyfile",
        "--adapter",
        "caddyfile",
    )
    docker("start", name)
    port = int(docker("port", name, "8443/tcp").stdout.split(":")[-1])
    # Wait until Caddy has issued its internal certificate and listens; an
    # over-limit body is answered at once, without the dial timeout.
    deadline = time.monotonic() + 30
    while True:
        try:
            post_headers(port, "/", caddy_bytes(ORDINARY_BODY_LIMIT) + 1)
            return port
        except OSError:
            if time.monotonic() >= deadline:
                logs = docker("logs", name, check=False)
                raise AssertionError(
                    "Caddy did not start: " + logs.stdout + logs.stderr
                ) from None
            time.sleep(0.5)


@pytest.fixture(scope="module")
def local_caddy(tmp_path_factory):
    """Caddy with the rendered LOCAL Caddyfile and no web behind it.

    A request Caddy passes on gets the maintenance page (after the 5-second
    dial timeout). Yields the published loopback port; the uniquely named
    container is removed by name afterwards.
    """
    name = f"pk-2435-caddy-{uuid.uuid4().hex[:12]}"
    try:
        yield run_local_caddy(tmp_path_factory.mktemp("caddy"), name)
    finally:
        docker("rm", "-fv", name, check=False)


# A tiny upstream with as many threads as its argument says. Each reads a request
# body to its end, whether it has a length or comes in chunks, then answers 200.
# An address with "big" in it gets LONG_ANSWER bytes, one with "silent" gets
# LATE_ANSWER bytes after SILENCE seconds, with as long a silence in the middle.
# One with "huge" gets HUGE_ANSWER bytes, a PIECE at a time: far more than the network
# buffers between Caddy and a reader can hold (about 40 MB at most, by the kernel), so
# that Caddy can't be done with it while a slow reader still reads (#4396).
WEB_THREADS = 4
LONG_ANSWER, LATE_ANSWER, SILENCE = 40_000_000, 2_000_000, 6
HUGE_ANSWER, PIECE = 200_000_000, 1_000_000
READING_UPSTREAM = f"""
import concurrent.futures as c
import http.server as h
import sys
import time
class R(h.BaseHTTPRequestHandler):
    def answer(self):
        wait = {SILENCE} if 'silent' in self.path else 0
        part, parts = {LATE_ANSWER // 2} if wait else 0, 2
        if 'big' in self.path:
            part = {LONG_ANSWER // 2}
        if 'huge' in self.path:
            part, parts = {PIECE}, {HUGE_ANSWER // PIECE}
        time.sleep(wait)
        self.send_response(200); self.send_header('Content-Length', str(parts * part))
        self.end_headers()
        self.wfile.write(bytes(part))
        for _ in range(parts - 1):
            time.sleep(wait)
            self.wfile.write(bytes(part))
    def do_POST(self):
        chunked = 'Transfer-Encoding' in self.headers
        length = None if chunked else self.headers.get('Content-Length', 0)
        if length is not None:
            self.rfile.read(int(length))
        while length is None:
            size = int(self.rfile.readline().split(b';')[0], 16)
            self.rfile.read(size + 2)
            if not size:
                break
        self.answer()
    do_GET = do_HEAD = do_POST
class S(h.ThreadingHTTPServer):
    pool = c.ThreadPoolExecutor(int(sys.argv[1]))
    request_queue_size = 64
    def process_request(self, *a):
        self.pool.submit(self.process_request_thread, *a)
S(('', 8000), R).serve_forever()
"""


def run_upstream(name, network, address, threads):
    """Start the stand-in web at ``address``, from the already-built application image.

    The caller removes ``name`` by name.
    """
    docker(
        "run",
        "--detach",
        "--name",
        name,
        "--network",
        network,
        "--ip",
        address,
        "--entrypoint",
        "python",
        "parishkit-stewardship:development",
        "-c",
        READING_UPSTREAM,
        str(threads),
    )


@pytest.fixture(scope="module")
def web_network(tmp_path_factory):
    """A throwaway network with web's real addresses, those that the rendered
    Caddyfile names. Yields its name and the runtime network's description."""
    name = f"pk-2435-net-{uuid.uuid4().hex[:12]}"
    root = tmp_path_factory.mktemp("network")
    topology = configuration_for(DeploymentProfile.LOCAL, root).runtime_network
    try:
        docker("network", "create", "--subnet", topology.proxy, name)
        yield name, topology
    finally:
        docker("network", "rm", name, check=False)


@pytest.fixture(scope="module")
def local_caddy_with_upstream(tmp_path_factory, web_network):
    """Caddy in front of a stand-in web that reads whole request bodies.

    A chunked body has no ``Content-Length`` to refuse up front, so Caddy
    must read it while proxying, and a test needs a web that answers.
    Production rendering is unchanged.
    """
    suffix = uuid.uuid4().hex[:12]
    network, topology = web_network
    upstream, caddy = f"pk-2435-up-{suffix}", f"pk-2435-caddy-{suffix}"
    root = tmp_path_factory.mktemp("caddy-up")
    try:
        run_upstream(upstream, network, topology.web(0), WEB_THREADS)
        yield run_local_caddy(root, caddy, network)
    finally:
        docker("rm", "-fv", caddy, upstream, check=False)


def post_chunked(port, path, total, method="POST"):
    """Send ``total`` bytes with ``Transfer-Encoding: chunked`` (no length).

    Sends 1 MiB chunks. Caddy may answer 413 and close while chunks are
    still going out, so a send failure just stops sending and the answer is
    read anyway. Returns the status, lower-cased headers and up to 8 KiB.
    """
    context = ssl._create_unverified_context()
    raw = socket.create_connection(("127.0.0.1", port), timeout=30)
    with raw, context.wrap_socket(raw, server_hostname="localhost") as connection:
        connection.sendall(
            (
                f"{method} {path} HTTP/1.1\r\nHost: localhost\r\n"
                "Content-Type: multipart/form-data; boundary=pk2435\r\n"
                "Transfer-Encoding: chunked\r\nConnection: close\r\n\r\n"
            ).encode()
        )
        chunk = b"x" * (1 << 20)
        try:
            for _ in range(total >> 20):
                connection.sendall(b"%x\r\n" % len(chunk) + chunk + b"\r\n")
            connection.sendall(b"0\r\n\r\n")
        except OSError:
            pass
        response = http.client.HTTPResponse(connection)
        response.begin()
        headers = {name.lower(): value for name, value in response.getheaders()}
        return response.status, headers, response.read(8192).decode()


@pytest.mark.parametrize(
    ("path", "limit", "view_bound"),
    [
        (HOSTED_FILE_UPLOAD, HOSTED_FILE_UPLOAD_LIMIT, "MAX_UPLOAD_REQUEST"),
        (ARCHIVE_REVIEW, ARCHIVE_REVIEW_LIMIT, "MAX_REVIEW_REQUEST"),
        (SETUP_FILE_UPLOAD, SETUP_FILE_UPLOAD_LIMIT, "MAX_REQUEST"),
        ("/admin/parish/logos/", ORDINARY_BODY_LIMIT, None),
    ],
)
def test_stock_caddy_refuses_only_bodies_over_its_own_limit(
    local_caddy, path, limit, view_bound
):
    """A body just over a view's bound reaches the view; over Caddy's, 413 (#2435).

    Caddy 2.11.8+ answers an over-limit ``Content-Length`` at once. Just
    over the view's own bound, Caddy must pass the request on (here to the
    absent web, so the maintenance page answers), leaving the view to
    explain. Just over Caddy's limit, the answer is Caddy's own plain
    too-large page with its strict headers, not a bare 413.
    """
    # The views' own bounds, imported here as the unit tests do.
    from parishkit.stewardship.accounts.campaign_setup_upload_views import MAX_REQUEST
    from parishkit.stewardship.accounts.hosted_file_views import MAX_UPLOAD_REQUEST
    from parishkit.stewardship.reports.past_campaign_views import MAX_REVIEW_REQUEST

    bounds = {
        "MAX_REQUEST": MAX_REQUEST,
        "MAX_UPLOAD_REQUEST": MAX_UPLOAD_REQUEST,
        "MAX_REVIEW_REQUEST": MAX_REVIEW_REQUEST,
    }
    if view_bound is not None:
        status, _, body = post_headers(
            local_caddy, path, bounds[view_bound] + 1, passes=True
        )
        assert status == 503
        assert "updating the site" in body
    status, headers, body = post_headers(local_caddy, path, caddy_bytes(limit) + 1)
    assert status == 413
    assert headers["content-type"] == "text/html; charset=utf-8"
    assert headers["cache-control"] == "no-store"
    assert headers["content-security-policy"].startswith("default-src 'none'")
    assert "retry-after" not in headers
    assert headers["x-content-type-options"] == "nosniff"
    assert headers["referrer-policy"] == "no-referrer"
    assert "That is too large to send" in body
    # At exactly Caddy's limit the request still passes.
    status, _, _ = post_headers(local_caddy, path, caddy_bytes(limit), passes=True)
    assert status == 503


def test_stock_caddy_refuses_a_chunked_body_over_its_limit(local_caddy_with_upstream):
    """A chunked body (no Content-Length) over a limit gets the 413 page too.

    Caddy cannot refuse it up front; ``request_body``'s MaxBytesError surfaces
    while ``reverse_proxy`` reads the body, and ``handle_errors`` answers 413
    with the same page (#2435). The stand-in upstream reads bodies fully, and
    a chunked body just under the limit still passes to it.
    """
    port = local_caddy_with_upstream
    over = (caddy_bytes(ORDINARY_BODY_LIMIT) >> 20) + 1
    status, headers, body = post_chunked(port, "/admin/parish/logos/", over << 20)
    assert status == 413
    assert headers["cache-control"] == "no-store"
    assert headers["x-content-type-options"] == "nosniff"
    assert headers["referrer-policy"] == "no-referrer"
    assert "That is too large to send" in body
    under = (caddy_bytes(ORDINARY_BODY_LIMIT) >> 20) - 1
    status, _, _ = post_chunked(port, "/admin/parish/logos/", under << 20)
    assert status == 200


def test_a_request_that_only_reads_has_a_small_body_limit(local_caddy_with_upstream):
    """A GET or HEAD with a larger body gets the usual too-large page, whether it says
    its length or not, also on the route of the largest upload. One without a body, or
    with one up to the limit, is answered."""
    port, limit = local_caddy_with_upstream, caddy_bytes(READ_BODY_LIMIT)
    refused = [
        post_headers(port, "/", limit + 1, method="GET"),
        post_headers(port, SETUP_FILE_UPLOAD, limit + 1, method="GET"),
        post_chunked(port, "/", 1 << 20, method="GET"),
    ]
    for status, headers, body in refused:
        assert status == 413
        assert headers["cache-control"] == "no-store"
        assert "That is too large to send" in body
    status, _, body = post_headers(port, "/", limit + 1, method="HEAD")
    assert (status, body) == (413, "")
    for method in ("GET", "HEAD"):
        for length in (0, limit):
            status, _, _ = post_headers(port, "/", length, passes=True, method=method)
            assert status == 200, (method, length)


def post_slowly(port, path, chunk, *, seconds=40, chunked=True):
    """POST ``chunk`` bytes every two seconds for ``seconds``, then end the body.

    A body that isn't ``chunked`` says its length first, as a browser's form does.
    Returns the status, or None if the connection was closed without an answer.
    """
    framing = "Transfer-Encoding: chunked"
    part, end = b"%x\r\n" % chunk + b"x" * chunk + b"\r\n", b"0\r\n\r\n"
    if not chunked:
        framing = f"Content-Length: {seconds // 2 * chunk}"
        part, end = b"x" * chunk, b""
    context = ssl._create_unverified_context()
    raw = socket.create_connection(("127.0.0.1", port), timeout=30)
    with raw, context.wrap_socket(raw, server_hostname="localhost") as connection:
        try:
            connection.sendall(
                (
                    f"POST {path} HTTP/1.1\r\nHost: localhost\r\n"
                    f"{framing}\r\nConnection: close\r\n\r\n"
                ).encode()
            )
            for _ in range(seconds // 2):
                connection.sendall(part)
                time.sleep(2)
            connection.sendall(end)
        except OSError:
            pass  # Caddy closed it; its answer may still be there.
        try:
            response = http.client.HTTPResponse(connection)
            response.begin()
            return response.status
        except (OSError, http.client.HTTPException):
            return None


def test_only_the_starting_file_may_take_longer_than_thirty_seconds(
    local_caddy_with_upstream,
):
    """A slow line (#527): 40 seconds are enough for the starting file's route, at half
    a megabyte a second. The same time on another route is cut off, and so is a body
    that merely trickles on this one."""
    cases = {
        "slow file": (SETUP_FILE_UPLOAD, 1 << 20),
        "other route": ("/admin/parish/logos/", 100_000),
        "trickle": (SETUP_FILE_UPLOAD, 1000),
    }
    with ThreadPoolExecutor(len(cases)) as pool:
        found = {
            name: pool.submit(post_slowly, local_caddy_with_upstream, *case)
            for name, case in cases.items()
        }
        statuses = {name: future.result() for name, future in found.items()}
    assert statuses.pop("slow file") == 200
    assert 200 not in statuses.values(), statuses


def test_web_answers_others_while_forms_still_arrive(local_caddy_with_upstream):
    """Caddy receives a form whole before web sees the request (#4282): while forms
    are still arriving, on each proxied route, another page is answered at once, and
    every form gets its answer at the end."""
    routes = [("/", False), ("/admin/parish/logos/", True), ("/files/example", False)]
    port = local_caddy_with_upstream
    with ThreadPoolExecutor(len(routes) * (WEB_THREADS + 1)) as pool:
        forms = [
            pool.submit(post_slowly, port, path, 1000, seconds=16, chunked=chunked)
            for path, chunked in routes
            for _ in range(WEB_THREADS + 1)
        ]
        time.sleep(4)
        began = time.monotonic()
        status, _, _ = get_static(port, "/")
        waited = time.monotonic() - began
        arriving = not any(form.done() for form in forms)
        statuses = {form.result() for form in forms}
    assert status == 200
    assert arriving and waited < 5, waited
    assert statuses == {200}


# The times that the test below puts in place of 60 and 380 seconds. The overall one
# is longer than the two silences together.
STALLED, OVERALL = 4, 16


@pytest.fixture
def hurried_caddy(tmp_path, web_network):
    """Caddy with short times for its answers, a large static file, and a web of its
    own with a thread for every reader of the test. Yields the published port."""
    suffix = uuid.uuid4().hex[:12]
    network, topology = web_network
    upstream, caddy = f"pk-slow-up-{suffix}", f"pk-slow-caddy-{suffix}"
    static = tmp_path / "static"
    static.mkdir(mode=0o755)
    (static / "big.bin").write_bytes(bytes(LONG_ANSWER))
    (static / "big.bin").chmod(0o644)
    configuration = configuration_for(DeploymentProfile.LOCAL, tmp_path)
    longest = configuration.runtime_budget.proxy_timeout_seconds
    changes = (
        (f"write_idle {STALLED_READER_SECONDS}s", f"write_idle {STALLED}s"),
        (f"            write {longest}s", f"            write {OVERALL}s"),
        (topology.web(0) + ":8000", topology.web(1) + ":8000"),
    )
    try:
        run_upstream(upstream, network, topology.web(1), 20)
        yield run_local_caddy(tmp_path, caddy, network, static, changes)
    finally:
        docker("rm", "-fv", caddy, upstream, check=False)


def reader(port, protocol):
    """A TLS connection to Caddy that speaks ``protocol`` and buffers little itself."""
    context = ssl._create_unverified_context()
    context.set_alpn_protocols([protocol])
    raw = socket.socket()
    raw.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 1 << 16)
    raw.settimeout(30)
    raw.connect(("127.0.0.1", port))
    connection = context.wrap_socket(raw, server_hostname="localhost")
    assert connection.selected_alpn_protocol() == protocol
    return connection


def pace(began, received, rate, until):
    """Sleep so that ``received`` bytes came at ``rate`` a second, for ``until``
    seconds after ``began``; after that, read as fast as they come."""
    passed = time.monotonic() - began
    if rate and passed < until:
        time.sleep(max(0, received / rate - passed))


def read_http1(port, path, *, stall=0, rate=0, until=60):
    """GET ``path`` over HTTP/1.1; return the number of body bytes that came.

    Nothing is read for the first ``stall`` seconds; see ``pace`` for the others.
    """
    with reader(port, "http/1.1") as connection:
        connection.sendall(
            f"GET {path} HTTP/1.1\r\nHost: localhost\r\n"
            "Connection: close\r\n\r\n".encode()
        )
        time.sleep(stall)
        began, received = time.monotonic(), 0
        response = http.client.HTTPResponse(connection)
        try:
            response.begin()
            assert response.status == 200
            while data := response.read1(1 << 16):
                received += len(data)
                pace(began, received, rate, until)
        except (OSError, http.client.HTTPException):
            pass  # Caddy closed it.
        return received


def frame(kind, flags, stream, payload):
    """One HTTP/2 frame (RFC 9113, section 4.1)."""
    head = struct.pack(">I", len(payload))[1:] + bytes((kind, flags))
    return head + struct.pack(">I", stream) + payload


def read_http2(port, path, *, takes=True, rate=0, until=60):
    """GET ``path`` over HTTP/2; return the number of body bytes that came.

    A reader that ``takes`` nothing never makes room for more than the first 65,535
    bytes. Only the few frames that this needs are written here, so that the test
    needs no HTTP/2 library.
    """
    # Indexed :method GET and :scheme https, then :path and :authority as literals.
    host = b"localhost"
    fields = b"\x82\x87\x04" + bytes((len(path),)) + path.encode()
    fields += b"\x01" + bytes((len(host),)) + host
    with reader(port, "h2") as connection, connection.makefile("rb") as stream:
        connection.sendall(
            b"PRI * HTTP/2.0\r\n\r\nSM\r\n\r\n"
            + frame(4, 0, 0, b"")  # SETTINGS: the defaults
            + frame(1, 0x5, 1, fields)  # HEADERS, with END_STREAM and END_HEADERS
        )
        began, received = time.monotonic(), 0
        try:
            while head := stream.read(9):
                size, kind, flags = int.from_bytes(head[:3], "big"), head[3], head[4]
                stream.read(size)
                if kind == 3:  # RST_STREAM: Caddy ended this answer
                    break
                if kind != 0:  # not DATA
                    continue
                received += size
                if flags & 1:  # END_STREAM
                    break
                pace(began, received, rate, until)
                if takes and size:  # WINDOW_UPDATE of the connection and the stream
                    room = struct.pack(">I", size)
                    connection.sendall(frame(8, 0, 0, room) + frame(8, 0, 1, room))
        except OSError:
            pass  # Caddy closed it.
        return received


def test_a_slow_reader_gets_everything_within_the_overall_limit(hurried_caddy):
    """A reader who takes nothing for the time of one piece is ended. One who is only
    slow gets every byte, though that takes longer than this time, and so does one who
    waits for a web that is silent for longer. The overall limit still ends an answer
    that is taken all the time. Pages, buffered files and static files are alike."""
    stalls = {"stall": STALLED * 2}
    slow = {"rate": LONG_ANSWER // 10}
    slower = {"rate": 1_000_000, "until": OVERALL + 2}
    whole = [
        (read_http1, "/big", slow),
        (read_http1, "/files/big", slow),
        (read_http1, "/static/big.bin", slow),
        (read_http1, "/silent", {}),
        (read_http2, "/big", slow),
        (read_http2, "/files/big", slow),
        (read_http2, "/static/big.bin", slow),
        (read_http2, "/silent", {}),
    ]
    ended = [
        (read_http1, "/huge", stalls),
        (read_http1, "/files/big", stalls),
        (read_http1, "/static/big.bin", stalls),
        (read_http2, "/big", {"takes": False}),
        (read_http2, "/files/big", {"takes": False}),
        (read_http2, "/static/big.bin", {"takes": False}),
        (read_http1, "/huge", slower),
        (read_http2, "/huge", slower),
    ]

    def timed(read, path, how):
        began = time.monotonic()
        received = read(hurried_caddy, path, **how)
        return received, time.monotonic() - began

    with ThreadPoolExecutor(len(whole + ended)) as pool:
        futures = [pool.submit(timed, *case) for case in whole + ended]
        found = [future.result() for future in futures]
    for case, (received, _) in zip(whole, found, strict=False):
        expected = LATE_ANSWER if case[1] == "/silent" else LONG_ANSWER
        assert received == expected, case
    for case, (received, seconds) in zip(ended, found[len(whole) :], strict=True):
        whole_answer = HUGE_ANSWER if case[1] == "/huge" else LONG_ANSWER
        assert 0 < received < whole_answer, case
        if case[2] == {"takes": False}:
            assert STALLED - 1 < seconds < OVERALL - 2, (case, seconds)
        if case[2] == slower:  # ended by the overall limit, not by a piece's
            assert seconds > OVERALL - 1, (case, seconds)
    # Slow enough: each of these answers outlasted the time of one piece.
    assert all(seconds > STALLED * 1.5 for _, seconds in found[: len(whole)]), found


def get_static(port, path, accept_encoding=None, headers=None, method="GET"):
    """Request ``path`` from Caddy; return the status, lower-cased headers, body.

    ``accept_encoding`` adds that request header, and ``headers`` maps any
    other request header to its value (``If-None-Match``, ``Range``).
    ``method`` is GET or HEAD; a HEAD answer's body is empty. Headers
    repeated in the answer (``Vary``) are joined with commas. The body is
    returned as sent, still compressed if Caddy sent the gzip copy.
    """
    request = dict(headers or {})
    if accept_encoding:
        request["Accept-Encoding"] = accept_encoding
    extra = "".join(f"{name}: {value}\r\n" for name, value in request.items())
    context = ssl._create_unverified_context()
    raw = socket.create_connection(("127.0.0.1", port), timeout=20)
    with raw, context.wrap_socket(raw, server_hostname="localhost") as connection:
        connection.sendall(
            (
                f"{method} {path} HTTP/1.1\r\nHost: localhost\r\n{extra}"
                "Connection: close\r\n\r\n"
            ).encode()
        )
        # HTTPResponse must know a HEAD answer has no body to read.
        response = http.client.HTTPResponse(connection, method=method)
        response.begin()
        headers = {}
        for header, value in response.getheaders():
            key = header.lower()
            headers[key] = f"{headers[key]}, {value}" if key in headers else value
        return response.status, headers, response.read()


def test_stock_caddy_sends_the_gzip_copy_only_to_browsers_that_accept_it(
    tmp_path,
):
    """#3095: the stored .gz bytes for gzip, the file itself otherwise.

    collect-static's sidecar rule writes the copy. Caddy must send it
    unchanged with ``Content-Encoding: gzip`` when the request admits gzip,
    and the original to a request that does not (none, only ``br``, or
    ``gzip;q=0``). Both answers say ``Vary: Accept-Encoding``, keep
    ``Cache-Control: no-cache``, give their own body's ``Content-Length``
    and carry different ETags, and a conditional request with each form's
    ETag gets 304. HEAD answers like the gzip GET with no body, and a Range
    request counts over the gzip bytes (RFC 9110). A file too small for a
    copy is sent as is. Caddy has broken Content-Length and Range on this
    path before (caddy#7040, caddy#7250), so a pin bump must keep them.
    """
    static = tmp_path / "static"
    static.mkdir(mode=0o755)
    script = b"window.parishkitExample = function () { return 1; };\n" * 200
    (static / "big.js").write_bytes(script)
    (static / "small.css").write_bytes(b"body{color:black}\n")
    write_gzip_sidecars(static)
    assert sorted(p.name for p in static.iterdir()) == [
        "big.js",
        "big.js.gz",
        "small.css",
    ]
    for path in static.iterdir():
        path.chmod(0o644)
    name = f"pk-3095-caddy-{uuid.uuid4().hex[:12]}"
    try:
        port = run_local_caddy(tmp_path, name, static=static)
        sidecar = (static / "big.js.gz").read_bytes()
        status, packed, body = get_static(port, "/static/big.js", "gzip, deflate")
        assert status == 200
        assert packed["content-encoding"] == "gzip"
        assert packed["content-length"] == str(len(sidecar))
        assert body == sidecar
        assert gzip.decompress(body) == script
        for accept in (None, "br", "identity", "gzip;q=0"):
            status, plain, body = get_static(port, "/static/big.js", accept)
            assert status == 200
            assert "content-encoding" not in plain, accept
            assert plain["content-length"] == str(len(script))
            assert body == script
        status, head, body = get_static(port, "/static/big.js", "gzip", method="HEAD")
        assert (status, body) == (200, b"")
        assert head["content-encoding"] == "gzip"
        assert head["content-length"] == str(len(sidecar))
        assert head["etag"] == packed["etag"]
        status, part, body = get_static(
            port, "/static/big.js", "gzip", {"Range": "bytes=0-9"}
        )
        assert status == 206
        assert part["content-encoding"] == "gzip"
        assert part["content-range"] == f"bytes 0-9/{len(sidecar)}"
        assert body == sidecar[:10]
        for headers in (packed, plain):
            assert headers["vary"] == "Accept-Encoding"
            assert headers["cache-control"] == "no-cache"
            assert headers["content-type"].startswith("text/javascript")
        assert packed["etag"] != plain["etag"]
        # A browser revalidating its copy gets 304 for the form it holds.
        for accept, etag in (("gzip", packed["etag"]), (None, plain["etag"])):
            status, _, body = get_static(
                port, "/static/big.js", accept, {"If-None-Match": etag}
            )
            assert (status, body) == (304, b"")
        status, small, body = get_static(port, "/static/small.css", "gzip")
        assert status == 200
        assert "content-encoding" not in small
        assert body == b"body{color:black}\n"
    finally:
        docker("rm", "-fv", name, check=False)
