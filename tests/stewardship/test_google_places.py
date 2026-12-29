"""Sign-ins waiting for Google leave threads for Families (#4109).

What the session and the limits are left with is in
``database/test_google_postgresql.py``.
"""

import json
import threading
from concurrent.futures import ThreadPoolExecutor
from time import sleep
from types import SimpleNamespace

import pytest
import requests
from allauth.socialaccount.providers.google.views import ACCESS_TOKEN_URL
from allauth.socialaccount.providers.oauth2.client import OAuth2Client

from parishkit.stewardship.accounts import authentication, google_places
from parishkit.stewardship.accounts.google_places import GoogleBusy
from parishkit.stewardship.observability import SafeJsonFormatter
from parishkit.stewardship.runtime_budget import RuntimeBudget

from .google_refusals import GOOD_TOKEN, answer_tokens
from .test_sign_in_clock import _Limiter


@pytest.fixture(autouse=True)
def fresh_process(monkeypatch):
    """No place is taken and nothing was logged yet."""
    monkeypatch.setattr(
        google_places, "_places", google_places.Places(google_places.PLACES)
    )
    monkeypatch.setattr(google_places, "_logged", None)


@pytest.fixture
def callback(rf, monkeypatch):
    """One sign-in's callback, from its admitted state on; ``limiter`` counts."""
    limiter = _Limiter()
    monkeypatch.setattr(
        authentication, "runtime", lambda: SimpleNamespace(limiter=limiter)
    )
    monkeypatch.setattr(authentication, "record_login_rejection", lambda kind: None)
    app = SimpleNamespace(client_id="synthetic-client", secret="s", pk=None)
    provider = SimpleNamespace(app=app, id="google")
    monkeypatch.setattr(
        authentication.SignedGoogleAdapter, "get_provider", lambda self: provider
    )
    monkeypatch.setattr(
        authentication.GoogleCallback, "_get_state", lambda *args: ({}, None)
    )

    def finish():
        """What the browser gets."""
        request = rf.get("/admin/oauth/callback", {"code": "synthetic"})
        request.client_address = "192.0.2.1"
        return authentication.callback(request)

    finish.limiter = limiter
    return finish


def ask(rf):
    """Ask for a token with allauth's own client."""
    client = OAuth2Client(
        rf.get("/"), "c", "s", "POST", ACCESS_TOKEN_URL, "https://example.org/"
    )
    return client.get_access_token("synthetic-code")


def free():
    """How many places are free now, with nobody left in the queue."""
    assert not google_places._places.queue
    return google_places._places.free


def test_a_hanging_google_keeps_only_the_places(callback, monkeypatch, caplog):
    """With every place taken, the next sign-ins are answered, not held."""
    monkeypatch.setattr(google_places, "WAIT_SECONDS", 0.05)
    waiting, answer = threading.Semaphore(0), threading.Event()

    def hang(*args, **kwargs):
        waiting.release()
        assert answer.wait(20)
        raise requests.ReadTimeout("private")

    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", hang)
    with ThreadPoolExecutor(RuntimeBudget().web_threads) as threads:
        try:
            held = [threads.submit(callback) for _ in range(google_places.PLACES)]
            for _ in held:
                assert waiting.acquire(timeout=10)
            turned_away = [threads.submit(callback) for _ in range(3)]
            for each in turned_away:
                response = each.result(timeout=10)
                assert response.status_code == 403
                assert b"Try signing in again" in response.content
            assert not any(each.done() for each in held)
        finally:
            answer.set()
        assert [each.result(timeout=10).status_code for each in held] == [403] * 4
    assert callback.limiter.counted == 0
    assert free() == google_places.PLACES
    lines = [
        json.loads(SafeJsonFormatter().format(record))["extra"]
        for record in caplog.records
        if record.levelname == "WARNING"
    ]
    # One line for the three that were turned away, and one for each that waited.
    assert [line["error_class"].rpartition(".")[2] for line in lines] == [
        "GoogleBusy",
        *["ReadTimeout"] * 4,
    ]
    assert all(
        line.keys() == {"failure_kind", "error_class"}
        and line["failure_kind"] == "sign_in_failed_at_google"
        for line in lines
    )


def test_a_room_that_signs_in_together_is_never_turned_away(rf, monkeypatch):
    """The 20 that a network's token bucket lets through at once, all in one
    process, two requests each. The limit is only for a test that hangs: that
    nobody waits long is what the order of arrival ensures (the test below)."""
    monkeypatch.setattr(google_places, "WAIT_SECONDS", 30)
    busiest, now, lock = 0, 0, threading.Lock()
    answer_tokens(monkeypatch, (200, GOOD_TOKEN))
    send = requests.adapters.HTTPAdapter.send

    def slow(*args, **kwargs):
        """Count how many are at Google together."""
        nonlocal busiest, now
        with lock:
            now += 1
            busiest = max(busiest, now)
        sleep(0.1)
        with lock:
            now -= 1
        return send(*args, **kwargs)

    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", slow)

    def sign_in(_):
        ask(rf)
        return ask(rf)["access_token"]

    with ThreadPoolExecutor(RuntimeBudget().web_threads) as threads:
        assert list(threads.map(sign_in, range(20))) == ["synthetic-token"] * 20
    assert busiest == google_places.PLACES


def test_places_go_in_order_of_arrival():
    """Whoever gives a place back can't take it again before those who wait."""
    places, served, leave = google_places.Places(1), [], threading.Event()

    def wait(number):
        """Wait for the place, note the turn, and keep it until ``leave``."""
        assert places.acquire(20)
        served.append(number)
        assert leave.wait(20)
        places.release()

    assert places.acquire(0)
    with ThreadPoolExecutor(3) as threads:
        try:
            waiting = []
            for number in range(3):
                waiting.append(threads.submit(wait, number))
                while len(places.queue) <= number:
                    assert not waiting[-1].done()
                    sleep(0.001)
            places.release()
            assert not places.acquire(0)
        finally:
            leave.set()
        for each in waiting:
            each.result(timeout=20)
    assert served == [0, 1, 2]
    assert places.free == 1 and not places.queue


@pytest.mark.parametrize(
    "answer",
    [
        (200, GOOD_TOKEN),
        (400, "{}"),
        (503, ""),
        requests.ConnectionError("private"),
        MemoryError(),
    ],
)
def test_every_ending_frees_the_place(rf, monkeypatch, answer):
    answer_tokens(monkeypatch, answer)
    try:
        ask(rf)
    except Exception as error:
        assert not isinstance(error, GoogleBusy)
    assert free() == google_places.PLACES


def test_an_ended_worker_thread_frees_the_place():
    """gunicorn ends a worker with SystemExit, which is no ``Exception``."""
    with pytest.raises(SystemExit), google_places.google_place():
        raise SystemExit(1)
    assert free() == google_places.PLACES


@pytest.mark.parametrize("handed_over", [False, True])
def test_a_wait_that_is_broken_off_loses_no_place(monkeypatch, handed_over):
    """Also when the place came just before."""
    places = google_places.Places(1)

    class Broken(threading.Event):
        def wait(self, timeout=None):
            if handed_over:
                places.release()
            raise SystemExit(1)

    assert places.acquire(0)
    monkeypatch.setattr(google_places, "Event", Broken)
    with pytest.raises(SystemExit):
        places.acquire(1)
    if not handed_over:
        places.release()
    assert places.free == 1 and not places.queue


def test_the_line_comes_back_after_a_minute(monkeypatch):
    # Start at a fixed whole number so adding LOG_SECONDS stays exact in float.
    now = 100.0
    monkeypatch.setattr(google_places, "monotonic", lambda: now)
    assert [google_places.busy_line_due() for _ in range(3)] == [True, False, False]
    now += google_places.LOG_SECONDS
    assert google_places.busy_line_due()


@pytest.mark.parametrize("threads,places", [(1, 1), (3, 1), (4, 2), (8, 4), (32, 4)])
def test_the_places_are_at_most_half_of_the_configured_threads(threads, places):
    google_places.limit_google_places(threads)
    assert free() == places
