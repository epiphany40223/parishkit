"""The Sync container's liveness check: ``python3 -m parishkit.sync.healthcheck``.

The Sync quadlet (``deploy/sync/host/parishkit-sync.container``, #2225) runs
it every minute. After three failures in a row Podman kills the container,
and systemd restarts it.

It asks whether gunicorn answers ``GET /health`` at the bootstrap's
``bind`` address. Any HTTP answer counts, a 503 included: /health's 503
means a failed config upgrade or an unusable database, and a restart fixes
neither. Then a restart loop would only hide the problem. The installer's
and updater's checks, made through Caddy and HTTPS, read /health's status
instead.

The request names the portal's own DNS name (the bootstrap's first
``allowed_hosts`` entry) as its Host. Otherwise Django would refuse it and
log ``DisallowedHost`` at ERROR in the logbook on every probe. A healthy
probe logs nothing: gunicorn keeps no access log, and /health writes
nothing. While /health answers 503, Django logs each probe's 503 at ERROR
(``django.request``), one logbook row and one journald line a minute:
that state is a real failure the administrator should see; the logbook's
retention caps its rows, and journald's its lines.

It reads the bootstrap file (with ``runtime``'s loader, so PyYAML) but
never imports Django: starting Django every minute would cost memory on a
512 MB VM. It also speaks plain HTTP inside the container, with no TLS.
"""

import socket
import sys
import time

from parishkit.sync import runtime

# How long one whole check may take, connecting and reading the status
# line, in seconds; the quadlet's HealthTimeout (10s) is longer.
TIMEOUT = 5
# What a wildcard bind address is reached at from inside the container.
LOOPBACK = {"": "127.0.0.1", "0.0.0.0": "127.0.0.1", "::": "::1"}
STATUS = b"HTTP/"


def address(bind: str) -> tuple[str, int]:
    """Where to reach a ``host:port`` bind address, such as ``0.0.0.0:8000``,
    ``[::]:8000`` or ``10.89.0.5:8000``.

    A wildcard host is reached at loopback; any other host as written.
    """
    host, colon, number = bind.rpartition(":")
    if not colon or not number.isdigit():
        raise ValueError(f"bind {bind!r} is not host:port")
    host = host.removeprefix("[").removesuffix("]")
    return LOOPBACK.get(host, host), int(number)


def remaining(deadline: float) -> float:
    """Seconds left before ``deadline`` (a ``time.monotonic()`` value);
    raises ``TimeoutError`` once it has passed."""
    left = deadline - time.monotonic()
    if left <= 0:
        raise TimeoutError("the check's deadline passed")
    return left


def answers(host: str, number: int, name: str, timeout: float = TIMEOUT) -> bool:
    """Whether an HTTP server at ``host``:``number`` sends a status line to
    ``GET /health`` for the host ``name`` within ``timeout`` seconds.

    A name that is not ASCII cannot be a Host header: it counts as no
    answer rather than raising (``main`` says why before probing).
    """
    deadline = time.monotonic() + timeout
    try:
        request = f"GET /health HTTP/1.0\r\nHost: {name}\r\n\r\n".encode("ascii")
        # The bind is an address, so there is one connect attempt; each
        # step after it gets only what is left of the one deadline.
        with socket.create_connection((host, number), timeout=timeout) as conn:
            conn.settimeout(remaining(deadline))
            conn.sendall(request)
            got = b""
            # A status line can arrive in pieces; read until it is whole
            # enough to tell, the server closes the connection, or the
            # deadline passes (TimeoutError, an OSError, is no answer).
            while len(got) < len(STATUS):
                conn.settimeout(remaining(deadline))
                chunk = conn.recv(len(STATUS) - len(got))
                if not chunk:
                    break
                got += chunk
            return got == STATUS
    except (OSError, UnicodeError):
        return False


def main() -> int:
    """Exit 0 when gunicorn answers, 1 (saying why) when it does not."""
    try:
        bootstrap = runtime.load()
        host, number = address(bootstrap.bind)
    except (ValueError, OSError) as exc:  # ConfigError is a ValueError
        print(f"healthcheck: {exc}", file=sys.stderr)
        return 1
    # A leading dot (".example.org") allows subdomains; its name is the rest.
    names = [name.lstrip(".") for name in bootstrap.allowed_hosts if name != "*"]
    name = names[0] if names and names[0] else "localhost"
    if not name.isascii():
        print(
            f"healthcheck: allowed_hosts' first name {name!r} is not ASCII; "
            "write it in punycode (xn--...)",
            file=sys.stderr,
        )
        return 1
    if answers(host, number, name):
        return 0
    print(
        f"healthcheck: no HTTP status line from {host} port {number} within "
        f"{TIMEOUT}s (refused, hung, or not HTTP)",
        file=sys.stderr,
    )
    return 1


if __name__ == "__main__":
    sys.exit(main())
