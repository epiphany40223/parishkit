"""The connection that a lookup asks a service through: bounded in time, in
what it reads, and in whom it asks (modules spec, "Lookups").

A lookup runs in a thread of the portal, which nothing can kill. So its
``Session`` ends by itself when the lookup's time is over, and holds no more
than one answer of a limited size in the portal's memory.

Only the services' readers import this module, as it loads ``requests``.
"""

import contextlib
import json
import socket
import threading
import time
from collections.abc import Collection
from typing import NamedTuple
from urllib.parse import unquote, urlsplit

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.connection import create_connection
from urllib3.util.wait import wait_for_read

from .lookups import Failed, TimedOut

MOST_BYTES = 2 * 1024 * 1024  # of one answer
CONNECT = 10  # seconds
SCHEMES = ("https",)  # only a test, whose service is on this computer, adds to it


def unreachable(service: str) -> str:
    """The words for a ``service`` that can't be reached."""
    return f"Sync couldn't reach {service}. Check this server's connection."


def unclear(service: str) -> str:
    """The words for an answer that isn't what ``service`` should say."""
    return f"{service} gave an answer that Sync can't read. Try again later."


def climbs(url: str) -> bool:
    """Whether a part of its path is ``.`` or ``..``, however written: the
    libraries resolve those, and so would ask another address than this."""
    return any(unquote(part) in (".", "..") for part in urlsplit(url).path.split("/"))


class Unreachable(Failed):
    """A service that gave no answer, or broke off in one. Its own kind, as a job
    asks once more where a lookup gives up."""

    def __init__(self, service: str):
        super().__init__(unreachable(service))


class TooLarge(Failed):
    """An answer with more than ``most`` bytes, which a job may explain better."""


class Reply(NamedTuple):
    """An answer, read whole. A client written for ``requests`` can read it as
    one of those: its ``text``, its ``json()``, and its ``url``, which holds
    no address, as clients put it in their errors."""

    status_code: int
    headers: dict
    content: bytes

    @property
    def text(self) -> str:
        """What it holds, as text. JSON is always UTF-8."""
        return self.content.decode("utf-8", "replace")

    @property
    def url(self) -> str:
        """Nothing."""
        return ""

    def json(self):
        """What it holds, as JSON; raises ``ValueError`` if it is none."""
        return json.loads(self.content)


class Watched:
    """What makes a pool's connections ones that their ``session`` can end."""

    session: "Session"

    def _new_conn(self) -> socket.socket:
        """Connect, before any TLS or proxy is spoken, to the first of the
        name's addresses that answers. urllib3 would give each of them the
        whole timeout; here they share the time that is left."""
        failed = OSError("The name has no address.")
        for *_, address in socket.getaddrinfo(
            self._dns_host, self.port, type=socket.SOCK_STREAM
        ):
            try:
                made = create_connection(
                    address[:2],
                    min(self.timeout, self.session.left()),
                    socket_options=self.socket_options,
                )
            except OSError as error:
                failed = error
            else:
                self.session.watch(made)
                return made
        raise failed


class Adapter(HTTPAdapter):
    """Shows a ``Session`` every connection that is made for it."""

    def __init__(self, session: "Session"):
        super().__init__()
        self.session = session

    def get_connection_with_tls_context(self, *args, **kwargs):
        """The pool a request takes its connection from."""
        pool = super().get_connection_with_tls_context(*args, **kwargs)
        made = pool.ConnectionCls
        if not issubclass(made, Watched):  # the pool serves several requests
            pool.ConnectionCls = type(
                made.__name__, (Watched, made), {"session": self.session}
            )
        return pool


def stays_open(response) -> bool:
    """Whether the connection of an answer can serve another request: with
    HTTP/1.0 only if the service says so, and else unless it says no."""
    said = response.headers.get("Connection", "").lower()
    if response.raw.version == 10:
        return "keep-alive" in said
    return "close" not in said


class Session(requests.Session):
    """Sends every request of a lookup, one for a token too: to the
    ``service``'s own ``addresses`` only, following no redirect, and reading
    no more than ``MOST_BYTES`` or past the time at which the lookup ``ends``
    (``time.monotonic``). An address that ends with a slash stands for all
    that is under it; any other for itself alone.

    A timeout of ``requests`` starts anew with every byte that comes, so a
    peer that sends one now and then could hold the thread for ever. So a
    timer ends every connection when the time is over, whatever is waited
    for then: TLS, headers or the body. Connecting, which comes before, takes
    no more than the time left either, however many addresses a name has
    (``Watched``). Only finding those (DNS) has no limit of Sync's own.
    ``last`` is the newest answer.

    A job has more time than a lookup, and asks more. So it gives its own
    ``most`` bytes for one answer, and the ``seconds`` that one request may
    take within that time: the connections are then ended when those are over,
    and the next request makes new ones.

    Mind when using it:

    - Its headers, such as a key, go to every one of the addresses. So one
      session serves one service.
    - Only ``request`` and what calls it (``get``, ``post``) are limited. A
      call of ``send`` isn't.
    - ``service`` is a fixed word of Sync's, never text from outside, as the
      errors say it.
    - What the libraries log is kept out by ``lookups.quiet`` alone, which
      ``lookups.attempt`` uses. Whoever uses a session elsewhere does too."""

    def __init__(
        self,
        ends: float,
        service: str,
        addresses: Collection[str],
        *,
        most: int | None = None,
        seconds: float | None = None,
    ):
        if isinstance(addresses, str):  # any part of it would be allowed
            raise ValueError("The addresses are a list, not one text")
        for each in addresses:
            parts = urlsplit(each)
            if parts.scheme not in SCHEMES or not parts.hostname or not parts.path:
                raise ValueError("An address needs https, a host and a path")
            if climbs(each):
                raise ValueError("An address can't have a part that is . or ..")
        super().__init__()
        self.ends, self.service = ends, service
        self.most, self.seconds = most, seconds
        self.until = ends  # the end of the request under way
        self.addresses = addresses
        self.under = tuple(each for each in addresses if each.endswith("/"))
        self.last: Reply | None = None
        self.lock = threading.Lock()
        self.connections: list[socket.socket] = []
        for scheme in list(self.adapters):
            self.mount(scheme, Adapter(self))
        self.start_timer()

    def start_timer(self) -> None:
        """End every connection at ``until``."""
        timer = threading.Timer(max(0, self.until - time.monotonic()), self.cut)
        timer.daemon = True
        timer.start()
        # Only one that runs: ``begin`` waits for it, which one that never began
        # would refuse, if no thread was to be had or a stop came in between.
        self.timer = timer

    def begin(self, seconds: float) -> None:
        """Give the next request its own time, and let go of the connections
        that have ended: a job could otherwise use up the numbers for files."""
        self.timer.cancel()
        self.timer.join()  # it may be ending the connections just now
        with self.lock:
            for connection in self.connections[:]:
                # One that isn't in use has nothing to read but its end. That
                # is how urllib3 knows it too, and then it makes a new one.
                if wait_for_read(connection, timeout=0):
                    connection.close()
                    self.connections.remove(connection)
        self.until = min(self.ends, time.monotonic() + seconds)
        self.start_timer()

    def watch(self, made: socket.socket) -> None:
        """Keep a second handle on a new connection: the first one becomes
        TLS's own, which only its thread may touch."""
        with self.lock:
            self.connections.append(made.dup())
        if time.monotonic() >= min(self.ends, self.until):
            self.cut()

    def cut(self) -> None:
        """End every connection, which wakes the thread that waits for one."""
        with self.lock:
            for connection in self.connections:
                with contextlib.suppress(OSError):  # the peer was first
                    connection.shutdown(socket.SHUT_RDWR)

    def close(self) -> None:
        """Let everything go."""
        self.timer.cancel()
        super().close()
        with self.lock:
            for connection in self.connections:
                connection.close()
            self.connections.clear()

    def request(
        self, method, url, *, timeout=None, allow_redirects=None, **kwargs
    ) -> Reply:
        """One request, its errors told apart without their words, which
        hold the address and so what was asked for. Whatever ``timeout`` and
        ``allow_redirects`` say, the time left counts, and no redirect is
        followed: ``get`` asks for that by itself."""
        known = url in self.addresses or url.startswith(self.under)
        if not known or climbs(url):
            raise Failed(unclear(self.service))
        if self.seconds is None:
            return self.send_one(method, url, **kwargs)
        self.begin(self.seconds)
        try:
            return self.send_one(method, url, **kwargs)
        except BaseException:
            # The session goes on, and this connection must not: the second
            # handle would keep it open.
            self.cut()
            raise

    def send_one(self, method, url, **kwargs) -> Reply:
        """Send it, in the time that is left."""
        left = self.left()
        try:
            with super().request(
                method,
                url,
                timeout=(min(CONNECT, left), left),
                allow_redirects=False,
                stream=True,
                **kwargs,
            ) as response:
                self.last = Reply(
                    response.status_code, dict(response.headers), self.body(response)
                )
                if self.seconds is not None and not stays_open(response):
                    # The service may wait for this end before it ends its own,
                    # and the second handle would keep that from it.
                    self.cut()
                return self.last
        except requests.RequestException:
            self.left()
            raise Unreachable(self.service) from None

    def body(self, response) -> bytes:
        """The answer's body, unless it is too large or comes too slowly."""
        found = bytearray()
        for part in response.iter_content(64 * 1024):
            found += part
            self.left()
            if len(found) > (MOST_BYTES if self.most is None else self.most):
                raise TooLarge(unclear(self.service))
        self.left()  # one that was cut off can look like one that ended
        return bytes(found)

    def left(self) -> float:
        """The seconds left for the request under way; raises ``TimedOut`` when
        there are none."""
        left = min(self.ends, self.until) - time.monotonic()
        if left <= 0:
            raise TimedOut()
        return left
