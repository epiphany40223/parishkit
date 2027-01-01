"""The Sync container's liveness check (parishkit.sync.healthcheck, #2225)."""

import logging
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit

import pytest

from parishkit.sync import healthcheck, runtime


def serve_once(*replies: bytes, pause: float = 0.0):
    """A one-connection server on 127.0.0.1 that sends ``replies`` to its
    first client, ``pause`` seconds apart. Returns its port and the request
    it received (filled in once the client has sent it)."""
    server = socket.create_server(("127.0.0.1", 0))
    server.settimeout(10)
    received = []

    def answer():
        with server:
            try:
                conn, _ = server.accept()
            except OSError:  # no client came: nothing to answer
                return
            with conn:
                received.append(conn.recv(1024))
                try:
                    for reply in replies:
                        conn.sendall(reply)
                        time.sleep(pause)
                except OSError:  # the client gave up first, as some tests mean it to
                    return

    threading.Thread(target=answer, daemon=True).start()
    return server.getsockname()[1], received


def closed_port():
    """A port nothing listens on (bound, then released)."""
    with socket.create_server(("127.0.0.1", 0)) as probe:
        return probe.getsockname()[1]


@pytest.mark.parametrize(
    ("bind", "expected"),
    [
        ("0.0.0.0:8000", ("127.0.0.1", 8000)),
        (":8000", ("127.0.0.1", 8000)),
        ("[::]:8001", ("::1", 8001)),
        ("10.89.0.5:9000", ("10.89.0.5", 9000)),
        ("[fd00::5]:9001", ("fd00::5", 9001)),
        ("sync:9002", ("sync", 9002)),
    ],
)
def test_a_wildcard_bind_is_reached_at_loopback_any_other_as_written(bind, expected):
    """A bind to one address (the container's network IP, say) is probed
    there, not at loopback where nothing would answer."""
    assert healthcheck.address(bind) == expected


@pytest.mark.parametrize(
    "bind", ["8000", "unix:/run/sync.sock", "0.0.0.0:", "host:http"]
)
def test_a_bind_without_a_tcp_port_is_refused(bind):
    """Only a TCP port can be checked."""
    with pytest.raises(ValueError, match="not host:port"):
        healthcheck.address(bind)


@pytest.mark.parametrize(
    "reply",
    [b"HTTP/1.1 200 OK\r\n\r\n", b"HTTP/1.1 503 Service Unavailable\r\n\r\n"],
)
def test_any_http_answer_is_alive_and_the_request_names_the_portal(reply):
    """A 503 counts too: a restart cannot fix what /health reports. The
    request asks for /health under the given name."""
    port, received = serve_once(reply)
    assert healthcheck.answers("127.0.0.1", port, "sync.example.org")
    assert received == [b"GET /health HTTP/1.0\r\nHost: sync.example.org\r\n\r\n"]


def test_a_status_line_in_pieces_is_still_an_answer():
    """A short read is not a dead server."""
    port, _ = serve_once(b"HT", b"TP/1.1 200 OK\r\n\r\n", pause=0.2)
    assert healthcheck.answers("127.0.0.1", port, "sync.example.org")


def test_a_closed_port_or_a_non_http_answer_is_not_alive():
    """Nothing listening, something that isn't HTTP, or a server that
    closes before a whole status line."""
    assert not healthcheck.answers("127.0.0.1", closed_port(), "x")
    assert not healthcheck.answers("127.0.0.1", serve_once(b"SSH-2.0-x\r\n")[0], "x")
    assert not healthcheck.answers("127.0.0.1", serve_once(b"HTT")[0], "x")


def test_a_trickling_server_fails_within_one_deadline():
    """The timeout bounds the whole check, not each read: a server that
    sends a byte every 0.8 s fails a 1 s check well before the five reads
    (4 s) a per-read timeout would allow."""
    port, _ = serve_once(b"H", b"T", b"T", b"P", b"/", pause=0.8)
    start = time.monotonic()
    assert not healthcheck.answers("127.0.0.1", port, "x", timeout=1.0)
    assert time.monotonic() - start < 3.0


def test_a_name_that_is_not_ascii_is_never_sent():
    """An internationalized name not written in punycode cannot be sent as
    a Host: even a server that would answer gets no request, and the check
    fails rather than raising."""
    port, received = serve_once(b"HTTP/1.1 200 OK\r\n\r\n")
    assert not healthcheck.answers("127.0.0.1", port, "pärish.example.org")
    assert received == []


def test_a_server_that_never_answers_times_out():
    """A hung gunicorn fails the check within the timeout."""
    server = socket.create_server(("127.0.0.1", 0))
    with server:
        assert not healthcheck.answers(
            "127.0.0.1", server.getsockname()[1], "x", timeout=0.5
        )


def test_the_probe_logs_nothing_against_production_allowed_hosts(
    live_server, settings, caplog
):
    """Against Django with only the portal's name allowed, as in
    production, the probe's request is accepted and logs no ERROR. A
    ``Host: localhost`` probe would log DisallowedHost at ERROR in the
    logbook every minute (the review of #2225's first slice)."""
    settings.ALLOWED_HOSTS = ["sync.example.org"]
    port = urlsplit(live_server.url).port
    with caplog.at_level(logging.WARNING):
        assert healthcheck.answers("127.0.0.1", port, "sync.example.org")
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]
    with caplog.at_level(logging.WARNING):
        assert healthcheck.answers("127.0.0.1", port, "localhost")
    assert [r for r in caplog.records if r.name == "django.security.DisallowedHost"]


def run_main(tmp_path, bind, hosts="[sync.example.org]", command=None):
    """Run the module as the quadlet does (or ``command``, a Python
    program), with a bootstrap naming ``bind`` and ``hosts``."""
    config = tmp_path / "sync.yaml"
    config.write_text(f"bind: '{bind}'\nallowed_hosts: {hosts}\n")
    program = ["-c", command] if command else ["-m", "parishkit.sync.healthcheck"]
    return subprocess.run(
        [sys.executable, *program],
        env={
            "PARISHKIT_ROOT": str(tmp_path),
            runtime.CONFIG_ENV: str(config),
            # This checkout's package, as the test imported it.
            "PYTHONPATH": str(Path(healthcheck.__file__).parents[2]),
        },
        capture_output=True,
        text=True,
        timeout=60,
    )


def test_the_module_probes_the_bind_for_the_first_allowed_host(tmp_path):
    """Exit 0 when gunicorn answers at the configured bind, asked for the
    portal's first name (a leading subdomain dot dropped); 1, saying why,
    when nothing does or the bootstrap names no TCP port."""
    port, received = serve_once(b"HTTP/1.1 200 OK\r\n\r\n")
    done = run_main(tmp_path, f"127.0.0.1:{port}", "['.example.org', other.org]")
    assert done.returncode == 0, done.stderr
    assert b"Host: example.org\r\n" in received[0]
    down = run_main(tmp_path, f"0.0.0.0:{closed_port()}")
    assert down.returncode == 1
    assert "no HTTP status line from 127.0.0.1 port" in down.stderr
    bad = run_main(tmp_path, "unix:/run/sync.sock")
    assert bad.returncode == 1 and "not host:port" in bad.stderr
    # A first name that is not ASCII is named as the problem, not gunicorn.
    port, received = serve_once(b"HTTP/1.1 200 OK\r\n\r\n")
    idn = run_main(tmp_path, f"127.0.0.1:{port}", "['pärish.example.org']")
    assert idn.returncode == 1
    assert "is not ASCII; write it in punycode" in idn.stderr
    assert "no HTTP status line" not in idn.stderr


def test_the_probe_never_imports_django(tmp_path):
    """A whole check, bootstrap included, loads no Django module: starting
    Django every minute would cost memory on a 512 MB VM."""
    port, _ = serve_once(b"HTTP/1.1 200 OK\r\n\r\n")
    done = run_main(
        tmp_path,
        f"127.0.0.1:{port}",
        command=(
            "import sys\n"
            "from parishkit.sync import healthcheck\n"
            "assert healthcheck.main() == 0\n"
            "print(sorted(m for m in sys.modules if m.split('.')[0] == 'django'))"
        ),
    )
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == "[]"


# The updater's two questions: a contract with every later updater (the
# deployment spec's "The image's commands for the host").
WELL = b'{"status": "ok", "database": true}'


def http(body, status=b"200 OK", length=None):
    """/health's answer as gunicorn sends it."""
    size = len(body) if length is None else length
    return b"HTTP/1.1 %s\r\nContent-Length: %d\r\n\r\n%s" % (status, size, body)


@pytest.fixture
def check(monkeypatch, capsys):
    """Run the check against a server that sends ``replies``: its status,
    its standard output and its errors."""

    def run(option, *replies, timeout=5, **how):
        port, _ = serve_once(*replies, **how)
        monkeypatch.setattr(healthcheck, "portal", lambda: ("127.0.0.1", port, "x"))
        ask = healthcheck.health
        monkeypatch.setattr(
            healthcheck, "health", lambda *where: ask(*where, timeout=timeout)
        )
        status = healthcheck.main([option])
        monkeypatch.setattr(healthcheck, "health", ask)
        done = capsys.readouterr()
        return status, done.out, done.err

    return run


@pytest.mark.parametrize("status", [b"200 OK", b"503 Service Unavailable"])
def test_json_prints_healths_answer_on_one_line(check, status):
    """Whole, in ASCII, and also when it says that Sync is not well: the
    status says only that there was an answer."""
    body = '{"status": "é\\n",\n "new": [1]}'.encode()
    assert check("--json", http(body, status)) == (
        0,
        '{"status": "\\u00e9\\n", "new": [1]}\n',
        "",
    )


@pytest.mark.parametrize(
    "counts, expected",
    [
        (b', "steps_running": 0, "steps_stuck": 0', 0),
        (b', "steps_running": 2, "steps_stuck": 0', 3),
        (b', "steps_running": 1, "steps_stuck": 1', 1),
        (b', "steps_running": 0, "steps_stuck": 1', 1),
        (b"", 1),
        (b', "steps_running": 0', 1),
        (b', "steps_running": 2', 1),
        (b', "steps_stuck": 0', 1),
        (b', "steps_stuck": 0, "steps_running": "0"', 1),
        (b', "steps_stuck": 0, "steps_running": null', 1),
        (b', "steps_stuck": 0, "steps_running": false', 1),
        (b', "steps_stuck": 0, "steps_running": -1', 1),
        (b', "steps_running": 1, "steps_stuck": 0, "steps_unsure": 599', 3),
        (b', "steps_running": 1, "steps_stuck": 0, "steps_unsure": 600', 1),
        (b', "steps_running": 1, "steps_stuck": 0, "steps_unsure": "9"', 1),
    ],
)
def test_idle_says_idle_not_yet_or_no_answer(check, counts, expected):
    """0 idle, 3 not yet, 1 otherwise: a stuck step, which waiting does not
    end, a count that is missing or none, and a scheduler that hasn't been
    able to say what runs for too long."""
    status, out, err = check("--idle", http(WELL[:-1] + counts + b"}"))
    assert (status, out) == (expected, "")
    assert bool(err) is (expected == 1)


@pytest.mark.parametrize(
    "body", [b'{"database": false}', b"{}", b'{"database": 1}'], ids=str
)
def test_idle_is_never_said_without_the_database(check, body):
    """The steps are recorded there, so nobody knows what runs."""
    assert check("--idle", http(body, b"503 Service Unavailable"))[0] == 1


@pytest.mark.parametrize("option", ["--json", "--idle"])
@pytest.mark.parametrize(
    "reply",
    [
        b"",
        b"SSH-2.0-x\r\n\r\n",
        b"HTTP/1.1 200 OK\r\n",
        http(WELL, b"400 Bad Request"),
        http(WELL, b"302 Found"),
        http(WELL, length=len(WELL) + 1),
        http(b""),
        http(b"<html>"),
        http(b"[]"),
        http(b"[" * 20_000),
        http(WELL + b" " * healthcheck.LARGEST),
    ],
    ids=[
        "closed",
        "not http",
        "headers cut",
        "400",
        "302",
        "body cut",
        "empty",
        "not json",
        "list",
        "deep",
        "large",
    ],
)
def test_anything_but_healths_own_answer_is_none(check, option, reply):
    """1, with the reason on standard error only."""
    status, out, err = check(option, reply)
    assert (status, out) == (1, "") and err.startswith("healthcheck: ")


@pytest.mark.parametrize("option", ["--json", "--idle"])
def test_a_slow_answer_is_none_within_one_deadline(check, option):
    """A timeout is never idle, nor "not yet", however the bytes trickle."""
    start = time.monotonic()
    pieces = [http(WELL)[:40], *[b" "] * 5]
    assert check(option, *pieces, timeout=1.0, pause=0.8)[0] == 1
    assert time.monotonic() - start < 3.0


@pytest.mark.parametrize("option", ["--json", "--idle"])
def test_a_portal_that_is_down_gives_no_answer(tmp_path, option):
    """The real program, its bootstrap included: 1."""
    done = run_main(
        tmp_path,
        f"127.0.0.1:{closed_port()}",
        command=f"from parishkit.sync.healthcheck import main\n"
        f"raise SystemExit(main([{option!r}]))",
    )
    assert done.returncode == 1 and done.stdout == ""


@pytest.mark.parametrize("argv", [["--ready"], ["--json", "--idle"], ["--json", "x"]])
def test_other_arguments_are_refused_before_any_request(monkeypatch, capsys, argv):
    """2, never the liveness check's 0: a newer updater's question that this
    release does not know gets no answer."""
    monkeypatch.setattr(healthcheck, "portal", lambda: pytest.fail("asked"))
    assert healthcheck.main(argv) == 2
    assert "usage" in capsys.readouterr().err


def test_idle_reads_the_real_health_answer(live_server, settings, monkeypatch):
    """Against the real view: nothing runs, so it is idle."""
    settings.ALLOWED_HOSTS = ["sync.example.org"]
    where = ("127.0.0.1", urlsplit(live_server.url).port, "sync.example.org")
    monkeypatch.setattr(healthcheck, "portal", lambda: where)
    assert healthcheck.main(["--idle"]) == 0
    assert healthcheck.main(["--json"]) == 0
