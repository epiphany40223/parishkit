"""The limits that a job gives its connection (``modules.bounded``), with a real
peer on this computer's own address. A lookup gives none, and keeps what it had:
``test_google_calendar*.py`` and ``test_parishsoft_names.py`` hold that."""

import threading
import time

import pytest

from parishkit.sync.modules import bounded, google_calendar, parishsoft
from parishkit.sync.modules.lookups import Failed, TimedOut

from .test_google_calendar_peer import OK, Peer

LIMIT = 10  # seconds: the most that a test waits for what should be over
SHORT = 0.5


@pytest.fixture
def peer(monkeypatch):
    """Start a peer, which may do without TLS."""
    started = []
    monkeypatch.setattr(bounded, "SCHEMES", ("https", "http"))
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")

    def start(answer):
        """Answer so."""
        started.append(Peer(answer))
        return f"{started[-1].address}/"

    yield start
    for one in started:
        one.stop()


def at_once(peer, connection):
    """An answer, and an end."""
    connection.sendall(OK + b"Connection: close\r\n\r\nhello")


def kept_open(peer, connection):
    """An answer on a connection that could serve more, until it is ended."""
    connection.sendall(OK + b"Content-Length: 5\r\n\r\nhello")
    connection.settimeout(LIMIT)
    connection.recv(1)


def slow_at_first(peer, connection):
    """Nothing the first time."""
    if peer.answered:
        return at_once(peer, connection)
    peer.answered = True
    connection.settimeout(LIMIT)
    connection.recv(1)


@pytest.mark.parametrize(
    "session",
    [
        lambda ends: google_calendar.Session(ends),
        lambda ends: parishsoft.Session(ends, "ministry/type/list"),
    ],
    ids=["google", "parishsoft"],
)
def test_a_lookup_has_one_time_for_all_its_requests(peer, session):
    """As before there were others: one timer, and the usual size."""
    with session(time.monotonic() + 30) as one:
        one.addresses = (address := peer(at_once),)
        timer, until = one.timer, one.until
        for _ in range(3):
            assert one.get(address).text == "hello"
        assert one.timer is timer and one.until == until == one.ends
        assert one.most is None and one.seconds is None
    assert bounded.MOST_BYTES == 2 * 1024 * 1024 and bounded.CONNECT == 10


def test_one_request_that_takes_too_long_ends_alone(peer):
    """The next one works, on a connection of its own."""
    address = peer(slow_at_first)
    ends = time.monotonic() + LIMIT
    with bounded.Session(ends, "Some Service", [address], seconds=SHORT) as session:
        began = time.monotonic()
        with pytest.raises(TimedOut):
            session.get(address)
        assert SHORT <= time.monotonic() - began < LIMIT / 2
        assert session.get(address).text == "hello"


def test_no_request_outlasts_the_whole(peer):
    """However much time each may take."""
    address = peer(slow_at_first)
    began = time.monotonic()
    with bounded.Session(
        began + SHORT, "Some Service", [address], seconds=LIMIT
    ) as session:
        for _ in range(2):
            with pytest.raises(TimedOut):
                session.get(address)
    assert SHORT <= time.monotonic() - began < LIMIT / 2


def test_a_connection_that_was_ended_while_idle_is_replaced(peer):
    """Its timer runs out between two requests, as while a job works."""
    address = peer(kept_open)
    ends = time.monotonic() + LIMIT
    with bounded.Session(ends, "Some Service", [address], seconds=SHORT) as session:
        for _ in range(2):
            assert session.get(address).text == "hello"
            session.timer.join(LIMIT)
            assert not session.timer.is_alive()


def test_ended_connections_are_let_go(peer):
    """A job makes hundreds of requests. And one timer runs at a time."""
    address = peer(at_once)
    ends = time.monotonic() + LIMIT
    before = threading.active_count()
    with bounded.Session(ends, "Some Service", [address], seconds=LIMIT) as session:
        for _ in range(20):
            assert session.get(address).text == "hello"
        assert len(session.connections) <= 2
        assert threading.active_count() <= before + 1
    assert session.connections == []


def test_a_refused_answers_connection_is_ended_at_once(peer, monkeypatch):
    """Not only when its time is over: the service may still be sending."""
    ended = threading.Event()

    def sending(one, connection):
        """Too much, and then a wait for the end."""
        connection.sendall(OK + b"Content-Length: 50\r\n\r\nhello")
        connection.settimeout(LIMIT)
        if connection.recv(1) == b"":
            ended.set()

    def refused(response):
        """As an answer that is too large, without waiting for its rest."""
        raise Failed("too much")

    address = peer(sending)
    ends = time.monotonic() + 3 * LIMIT
    with bounded.Session(ends, "Some Service", [address], seconds=3 * LIMIT) as session:
        monkeypatch.setattr(session, "body", refused)
        with pytest.raises(Failed, match="too much"):
            session.get(address)
        assert ended.wait(LIMIT / 2)


@pytest.mark.parametrize(("most", "fits"), [(5, True), (4, False)])
def test_a_size_of_its_own(peer, most, fits):
    """In place of a lookup's, larger or smaller."""
    address = peer(at_once)
    ends = time.monotonic() + LIMIT
    with bounded.Session(ends, "Some Service", [address], most=most) as session:
        if fits:
            assert session.get(address).text == "hello"
        else:
            with pytest.raises(Failed, match="can't read"):
                session.get(address)
