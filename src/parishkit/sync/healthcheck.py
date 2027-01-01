"""The Sync container's checks: ``python3 -m parishkit.sync.healthcheck``.

**With no argument** it is the liveness check. The Sync quadlet
(``deploy/sync/host/parishkit-sync.container``, #2225) runs it every minute.
After three failures in a row Podman kills the container, and systemd
restarts it.

It asks whether gunicorn answers ``GET /health`` at the bootstrap's
``bind`` address. Any HTTP answer counts, a 503 included: /health's 503
means a failed config upgrade or an unusable database, and a restart fixes
neither. Then a restart loop would only hide the problem. The installer's
and updater's checks, made through Caddy and HTTPS, read /health's status
instead.

**With one argument** it answers the host's updater, in the running
container (deployment spec, The image's commands for the host; a contract
with every later updater):

- ``--json`` prints /health's answer, one line of JSON, and exits 0, also
  when that answer says that Sync is not well (HTTP 503);
- ``--idle`` prints nothing and exits 0 when no step runs and 3
  (``NOT_YET``) when waiting can help, as steps run.

Either exits 1 for no answer, whatever the reason, and 2 for arguments it
does not know, saying why on standard error. ``NOT_YET`` is a status of its
own, and Podman's own failures are 125 and up, so a loop that waits never
takes an error for "not yet", nor for idle.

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

import json
import re
import socket
import sys
import time

from parishkit.sync import runtime

# How long one whole check may take, connecting and reading the answer,
# in seconds; the quadlet's HealthTimeout (10s) is longer.
TIMEOUT = 5
# What a wildcard bind address is reached at from inside the container.
LOOPBACK = {"": "127.0.0.1", "0.0.0.0": "127.0.0.1", "::": "::1"}
STATUS = b"HTTP/"
# The most bytes of a whole answer, its headers included.
LARGEST = 64 * 1024
# The updater's two questions, and their statuses (see above).
JSON, IDLE = "--json", "--idle"
NO_ANSWER, USAGE, NOT_YET = 1, 2, 3
# Once the scheduler could not say what runs for this many seconds, waiting
# for it is no use (deployment spec, What the updater does by /health).
UNSURE = 600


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


def ask(host: str, number: int, name: str, enough: int, timeout: float) -> bytes:
    """The first ``enough`` bytes of the answer to ``GET /health`` for the
    host ``name``, or all of it if the server closes sooner.

    One deadline covers it all; past it, ``TimeoutError`` (an ``OSError``).
    """
    deadline = time.monotonic() + timeout
    request = f"GET /health HTTP/1.0\r\nHost: {name}\r\n\r\n".encode("ascii")
    # The bind is an address, so there is one connect attempt; each
    # step after it gets only what is left of the one deadline.
    with socket.create_connection((host, number), timeout=timeout) as conn:
        conn.settimeout(remaining(deadline))
        conn.sendall(request)
        got = b""
        # An answer can arrive in pieces.
        while len(got) < enough:
            conn.settimeout(remaining(deadline))
            chunk = conn.recv(enough - len(got))
            if not chunk:
                break
            got += chunk
        return got


def answers(host: str, number: int, name: str, timeout: float = TIMEOUT) -> bool:
    """Whether an HTTP server at ``host``:``number`` sends a status line to
    ``GET /health`` for the host ``name`` within ``timeout`` seconds.

    A name that is not ASCII cannot be a Host header: it counts as no
    answer rather than raising (``portal`` says why before probing).
    """
    try:
        return ask(host, number, name, len(STATUS), timeout) == STATUS
    except (OSError, UnicodeError):
        return False


def health(host: str, number: int, name: str, timeout: float = TIMEOUT) -> dict:
    """/health's whole answer, as the object it is.

    ``ValueError`` or ``OSError``, saying why, for anything else: only its
    own two statuses count (200, and 503 when Sync is not well), and a cut
    or oversized answer, or one that is no JSON object, is none.
    """
    got = ask(host, number, name, LARGEST + 1, timeout)
    if len(got) > LARGEST:
        raise ValueError(f"/health's answer is over {LARGEST} bytes")
    head, blank, body = got.partition(b"\r\n\r\n")
    status = re.match(rb"HTTP/1\.[01] (\d{3})\b", head)
    if not blank or status is None:
        raise ValueError("the answer is not whole HTTP")
    if status[1] not in (b"200", b"503"):
        raise ValueError(f"/health answered with HTTP status {status[1].decode()}")
    length = re.search(rb"(?im)^content-length:[ \t]*(\d{1,9})[ \t]*\r?$", head)
    if length is not None and int(length[1]) != len(body):
        raise ValueError("/health's answer is cut short")
    try:
        found = json.loads(body)
    except (ValueError, RecursionError):
        raise ValueError("/health's answer is not JSON") from None
    if not isinstance(found, dict):
        raise ValueError("/health's answer is not a JSON object")
    return found


def steps(found: dict) -> tuple[int, int]:
    """How many steps run, and how many are stuck, by /health's answer
    (``scheduler.steps``). A count that is missing or no count is a
    ``ValueError``: nobody knows what runs, which is never idle."""
    counts = found.get("steps_running"), found.get("steps_stuck")
    if not all(type(count) is int and count >= 0 for count in counts):
        raise ValueError("/health does not count the steps that run")
    return counts


def idle(found: dict) -> int:
    """``--idle``'s status for /health's answer ``found``.

    Three things are no answer, a ``ValueError``: a database that cannot be
    used, since the steps are recorded there; a stuck step, which no waiting
    ends; and a scheduler that hasn't been able to write for ``UNSURE``
    seconds (``--json`` tells them apart).
    """
    if found.get("database") is not True:
        raise ValueError("the database cannot be used, so nobody knows what runs")
    running, stuck = steps(found)
    if stuck:
        raise ValueError(f"{stuck} stuck, which waiting does not end")
    # A portal from before this field doesn't send it.
    unsure = found.get("steps_unsure", 0)
    if type(unsure) is not int or not 0 <= unsure < UNSURE:
        raise ValueError("the scheduler cannot say what runs")
    return NOT_YET if running else 0


def portal() -> tuple[str, int, str]:
    """The address gunicorn listens on and the portal's name, from the
    bootstrap; ``ValueError`` or ``OSError`` saying what is wrong with it."""
    bootstrap = runtime.load()
    host, number = address(bootstrap.bind)
    # A leading dot (".example.org") allows subdomains; its name is the rest.
    names = [name.lstrip(".") for name in bootstrap.allowed_hosts if name != "*"]
    name = names[0] if names and names[0] else "localhost"
    if not name.isascii():
        raise ValueError(
            f"allowed_hosts' first name {name!r} is not ASCII; "
            "write it in punycode (xn--...)"
        )
    return host, number, name


def main(argv: list[str] | None = None) -> int:
    """Run the check ``argv`` names (see the module); return its status."""
    argv = sys.argv[1:] if argv is None else argv
    if argv not in ([], [JSON], [IDLE]):
        print(f"usage: healthcheck [{JSON} | {IDLE}]", file=sys.stderr)
        return USAGE
    try:
        where = portal()
        if argv:
            found = health(*where)
            if argv == [IDLE]:
                return idle(found)
            # ASCII, one line: safe in any log, whatever the answer holds.
            print(json.dumps(found), flush=True)
            return 0
    except (ValueError, OSError) as exc:  # ConfigError is a ValueError
        print(f"healthcheck: {exc}", file=sys.stderr)
        return NO_ANSWER
    if answers(*where):
        return 0
    print(
        f"healthcheck: no HTTP status line from {where[0]} port {where[1]} within "
        f"{TIMEOUT}s (refused, hung, or not HTTP)",
        file=sys.stderr,
    )
    return NO_ANSWER


if __name__ == "__main__":
    sys.exit(main())
