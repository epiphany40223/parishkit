"""How long the Family form takes, counted and read back (#3802).

Which requests count, the slots and their end, a Valkey that is away, slow or
holds something unexpected, and an update during which old and new web
processes write together. ``FakeValkey`` does in Python what the script does;
test_broker_valkey_container.py runs the script itself.
"""

import socket
from pathlib import Path
from time import monotonic
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from django.http import HttpResponse
from django.test import RequestFactory
from django.urls import resolve, reverse
from redis import Redis
from redis.backoff import NoBackoff
from redis.exceptions import ConnectionError, NoPermissionError, TimeoutError
from redis.retry import Retry

from parishkit.stewardship import runtime_health, system_health
from parishkit.stewardship.runtime_health import (
    FAMILY_EARLIER_SLOTS,
    FAMILY_EXPIRE_SECONDS,
    FAMILY_LAG_MINUTES,
    FAMILY_SLOT_SECONDS,
    FAMILY_SLOW_PERCENT,
    FAMILY_SLOW_REQUESTS,
    FAMILY_SLOW_SECONDS,
    FAMILY_STEPS,
    FAMILY_WINDOW_MINUTES,
    HTTP_KEY,
    HTTP_SCRIPT,
    HttpMetricsMiddleware,
    RuntimeHealth,
    StepSpeed,
    family_key,
    family_speed,
    family_step,
    http_metric_lines,
    mostly_slow,
    record_http,
)

ROOT = Path(__file__).parents[2]
# The first second of a slot.
START = 5_000_000 * FAMILY_SLOT_SECONDS
NOTHING = tuple(StepSpeed(step, 0, 0, 0) for step in ("form", "submit"))


class FakeValkey:
    """The hashes the script writes, with their end, for one shared clock."""

    def __init__(self):
        """Nothing is stored yet."""
        self.hashes, self.ends, self.now = {}, {}, START
        self.trips = 0

    def _add(self, key, field, value):
        """HINCRBY, on a hash that has not ended."""
        if self.ends.get(key, self.now + 1) <= self.now:
            del self.hashes[key], self.ends[key]
        fields = self.hashes.setdefault(key, {})
        name = field.encode()
        fields[name] = b"%d" % (int(fields.get(name, b"0")) + int(value))

    def register_script(self, script):
        """The script's effect, for one or two keys."""
        assert script == HTTP_SCRIPT

        def run(*, keys, args):
            self.trips += 1
            plain = args if len(keys) == 1 else args[:-3]
            self._add(keys[0], plain[0], 1)
            self._add(keys[0], "count", 1)
            self._add(keys[0], "milliseconds", plain[1])
            for bucket in plain[2:]:
                self._add(keys[0], bucket, 1)
            if len(keys) == 2:
                step, slow, seconds = args[-3:]
                self._add(keys[1], f"{step}_count", 1)
                self._add(keys[1], f"{step}_milliseconds", args[1])
                self._add(keys[1], f"{step}_slow", slow)
                self.ends[keys[1]] = self.now + seconds

        return run

    def hgetall(self, key):
        """The hash, or an empty one when it has none or has ended."""
        if self.ends.get(key, self.now + 1) <= self.now:
            return {}
        return self.hashes.get(key, {})

    def pipeline(self, *, transaction):
        """The reads sent together; the web login may not use MULTI."""
        assert transaction is False
        keys = []

        def execute():
            self.trips += 1
            return [self.hgetall(key) for key in keys]

        return SimpleNamespace(hgetall=keys.append, execute=execute)

    def finish(self, step, seconds, *, after=0, times=1):
        """``times`` answers of ``step`` that took ``seconds``, ``after``
        START's second."""
        self.now = START + after
        for _ in range(times):
            record_http(self, 200, seconds, step=step, now=self.now)

    def speed(self, after=0):
        """The figures as read ``after`` START's second."""
        self.now = START + after
        return family_speed(self, self.now)


def answered(path="/family/form", *, method="POST", matched=True):
    """A request as it stands once its view has answered."""
    request = RequestFactory().generic(method, path)
    if matched:
        request.resolver_match = resolve(path)
    return request


# --------------------------------------------------------- what is counted


@pytest.mark.parametrize(
    ("path", "step"), [("/family/form", "form"), ("/family/submit", "submit")]
)
def test_the_two_steps_count_by_their_routes(path, step):
    """The names the module knows are the routes the browser posts to."""
    assert path in {reverse(name) for name in FAMILY_STEPS}
    for status in (200, 204, 500, 503):
        assert family_step(answered(path), status) == step
    for status in (100, 302, 400, 403, 409, 413, 422, 429, 499):
        assert family_step(answered(path), status) is None
    assert family_step(answered(path, method="GET"), 200) is None


@pytest.mark.parametrize(
    "path", ["/family/presence", "/family/keepalive", "/access/private-token", "/"]
)
def test_no_other_request_counts(path):
    """A link's address holds a secret, so only the route's name is looked at."""
    assert family_step(answered(path), 200) is None


def test_an_answer_before_the_address_was_looked_up_does_not_count():
    """Such as one from a middleware: nobody opened or sent anything."""
    assert family_step(answered(matched=False), 503) is None


def test_exactly_the_limit_is_not_slow():
    """ "Longer than": the limit itself is not."""
    valkey = FakeValkey()
    valkey.finish("form", FAMILY_SLOW_SECONDS)
    valkey.finish("form", FAMILY_SLOW_SECONDS + 0.001)
    form, submit = valkey.speed()
    assert (form.count, form.slow) == (2, 1)
    assert form.average_seconds == pytest.approx(FAMILY_SLOW_SECONDS, abs=0.01)
    assert submit == StepSpeed("submit", 0, 0, 0) and submit.average_seconds is None


def test_a_counted_request_makes_one_call_and_leaves_metrics_as_they_were():
    """/metrics says the same of it as of any other request, and nothing more."""
    plain, counted = FakeValkey(), FakeValkey()
    record_http(plain, 200, 0.3)
    record_http(counted, 200, 0.3, step="submit", now=START)
    assert counted.trips == plain.trips == 1
    assert counted.hashes[HTTP_KEY] == plain.hashes[HTTP_KEY]
    lines = http_metric_lines(counted)
    assert lines == http_metric_lines(plain)
    assert not any("family" in line or "submit" in line for line in lines)


def test_only_a_step_and_three_totals_are_kept():
    """No Family, address or path, and the slot ends an hour after its use."""
    client = Mock()
    record_http(client, 200, 6, step="form", now=START + 7)
    client.register_script.return_value.assert_called_once_with(
        keys=[HTTP_KEY, family_key(START // FAMILY_SLOT_SECONDS)],
        args=["status_2", 6000, "form", 1, FAMILY_EXPIRE_SECONDS],
    )
    assert family_key(1).startswith("stewardship:ops:v1:")


# ---------------------------------------------------------- slots and expiry


def test_the_window_is_this_slot_and_the_three_before_it():
    """At the first second of a slot, and at the last one that still reads it."""
    valkey = FakeValkey()
    valkey.finish("form", 2, after=0)
    window = FAMILY_SLOT_SECONDS * (FAMILY_EARLIER_SLOTS + 1)
    assert valkey.speed(window - 1)[0].count == 1
    assert valkey.speed(window) == NOTHING
    # It spans at least the time the page names.
    assert window - FAMILY_SLOT_SECONDS == FAMILY_WINDOW_MINUTES * 60
    assert window + FAMILY_SLOT_SECONDS < FAMILY_EXPIRE_SECONDS


def test_the_slots_add_up_and_one_read_is_one_round_trip():
    """Each slot has its own key; the read asks for all of them together."""
    valkey = FakeValkey()
    for slot in range(FAMILY_EARLIER_SLOTS + 1):
        valkey.finish("submit", 6 if slot else 1, after=slot * FAMILY_SLOT_SECONDS)
    keys = FAMILY_EARLIER_SLOTS + 2
    assert len(valkey.hashes) == keys
    before = valkey.trips
    last = FAMILY_EARLIER_SLOTS * FAMILY_SLOT_SECONDS
    assert valkey.speed(last)[1] == StepSpeed("submit", 4, 19000, 3)
    assert valkey.trips == before + 1


@pytest.mark.parametrize("jump", [-7200, -400, 400, 7200, 10**9])
def test_a_clock_that_jumps_starts_a_new_window(jump):
    """Requests go on being counted, and the read never fails."""
    valkey = FakeValkey()
    valkey.finish("form", 2, times=3)
    valkey.finish("form", 2, after=jump)
    speed = valkey.speed(jump)
    assert speed is not None and 1 <= speed[0].count <= 4


# ------------------------------------------------ Valkey away, slow or wrong


def failing(error):
    """A client whose every use raises ``error``."""
    return Mock(
        register_script=Mock(side_effect=error), pipeline=Mock(side_effect=error)
    )


@pytest.mark.parametrize(
    "error",
    [ConnectionError("away"), TimeoutError("slow"), NoPermissionError("refused")],
)
def test_a_failing_valkey_changes_no_answer_and_reads_as_not_known(settings, error):
    """The Family's answer is the view's own object, whatever Valkey does."""
    client = failing(error)
    settings.STEWARDSHIP_HEALTH_RUNTIME = RuntimeHealth(
        SimpleNamespace(), object(), Mock(), b"t" * 43, telemetry_client=client
    )
    answer = HttpResponse("saved")
    assert HttpMetricsMiddleware(lambda request: answer)(answered()) is answer
    assert client.register_script.called
    assert family_speed(client, START) is None


def test_a_fault_in_naming_the_step_changes_no_answer(settings, monkeypatch):
    """Everything about the counting is inside the same guard."""
    settings.STEWARDSHIP_HEALTH_RUNTIME = RuntimeHealth(
        SimpleNamespace(), object(), Mock(), b"t" * 43
    )
    monkeypatch.setattr(runtime_health, "family_step", Mock(side_effect=TypeError))
    answer = HttpResponse("saved")
    assert HttpMetricsMiddleware(lambda request: answer)(answered()) is answer


@pytest.mark.parametrize("listening", [True, False])
def test_a_valkey_that_never_answers_costs_a_moment(listening):
    """With the real client and web's limits: a server that takes the
    connection and says nothing, and a port nobody listens on."""
    with socket.socket() as server:
        server.bind(("127.0.0.1", 0))
        if listening:
            server.listen()
        client = Redis(
            host="127.0.0.1",
            port=server.getsockname()[1],
            socket_connect_timeout=0.05,
            socket_timeout=0.05,
            retry=Retry(NoBackoff(), 0),
        )
        started = monotonic()
        assert family_speed(client, START) is None
        # Far under a socket's own patience; generous for a busy test machine.
        assert monotonic() - started < 2
        client.close()


@pytest.mark.parametrize(
    "fields",
    [
        {b"form_count": b"x"},
        {b"form_count": b"-1"},
        {b"form_count": b"1.5"},
        {b"form_count": b"9" * 40},
        {b"form_count": "\N{SNOWMAN}"},
        {b"submit_milliseconds": None},
        {b"form_count": b"1", b"form_slow": b"2"},
        None,
        [],
    ],
)
def test_an_unexpected_value_reads_as_not_known(fields):
    """Never a wrong number, and never an error on the page."""
    valkey = FakeValkey()
    valkey.hashes[family_key(START // FAMILY_SLOT_SECONDS)] = fields
    assert valkey.speed() is None


def test_an_unknown_field_is_ignored():
    """A later version may keep more in a slot."""
    valkey = FakeValkey()
    valkey.finish("form", 1)
    valkey._add(family_key(START // FAMILY_SLOT_SECONDS), "later_count", 9)
    assert valkey.speed()[0] == StepSpeed("form", 1, 1000, 0)


# --------------------------------------------------------- during an update


def test_old_and_new_processes_write_the_same_counters():
    """An old one adds to /metrics alone, as before: the total stays whole and
    the figures are the new one's, never a mixture."""
    valkey = FakeValkey()
    # What a process of the version before this one sends: one key, no step.
    old = {"keys": [HTTP_KEY], "args": ["status_2", 9000]}
    for _ in range(3):
        valkey.register_script(HTTP_SCRIPT)(**old)
        valkey.finish("form", 2)
    assert valkey.hashes[HTTP_KEY][b"count"] == b"6"
    assert valkey.hashes[HTTP_KEY][b"milliseconds"] == b"33000"
    assert valkey.speed()[0] == StepSpeed("form", 3, 6000, 0)


def test_processes_with_another_limit_count_apart(monkeypatch):
    """An update that changes the limit: 6 seconds is slow for one side only,
    so neither may read the other's figures."""
    valkey = FakeValkey()
    valkey.finish("submit", 6, times=2)
    monkeypatch.setattr(runtime_health, "FAMILY_SLOW_SECONDS", 8)
    valkey.finish("submit", 6)
    assert valkey.speed()[1] == StepSpeed("submit", 1, 6000, 0)
    monkeypatch.undo()
    assert valkey.speed()[1] == StepSpeed("submit", 2, 12000, 2)


# ------------------------------------------------------------- the threshold


def test_the_threshold_needs_enough_requests_and_more_than_the_share():
    """One request fewer, exactly the share, and one more than it."""
    many = FAMILY_SLOW_REQUESTS * 10
    share = many * FAMILY_SLOW_PERCENT // 100
    assert not mostly_slow(0, 0)
    assert not mostly_slow(FAMILY_SLOW_REQUESTS - 1, FAMILY_SLOW_REQUESTS - 1)
    assert mostly_slow(FAMILY_SLOW_REQUESTS, FAMILY_SLOW_REQUESTS)
    assert not mostly_slow(many, share)
    assert mostly_slow(many, share + 1)


def test_the_warning_changes_only_when_a_slot_ends():
    """The running slot shows in the figures but is not judged, so requests near
    the limit cannot turn the warning on and off."""
    valkey, slot = FakeValkey(), FAMILY_SLOT_SECONDS
    slow = FAMILY_SLOW_REQUESTS
    valkey.finish("form", 6, times=slow)
    form, submit = valkey.speed(slot - 1)
    assert (form.count, form.slow, form.mostly_slow) == (slow, slow, False)
    assert valkey.speed(slot)[0].mostly_slow and not submit.mostly_slow
    # Many quick ones: the figures follow at once, the warning with the slot.
    valkey.finish("form", 1, after=slot, times=slow * 3)
    form = valkey.speed(2 * slot - 1)[0]
    assert (form.count, form.slow, form.mostly_slow) == (slow * 4, slow, True)
    assert not valkey.speed(2 * slot)[0].mostly_slow


def test_the_warning_ends_within_the_time_the_page_names():
    """Even for slow requests in the first second of their slot."""
    valkey = FakeValkey()
    valkey.finish("submit", 6, times=FAMILY_SLOW_REQUESTS)
    assert valkey.speed(FAMILY_LAG_MINUTES * 60 - 1)[1].mostly_slow
    assert valkey.speed(FAMILY_LAG_MINUTES * 60) == NOTHING


@pytest.mark.parametrize(
    ("path", "start", "end"),
    [
        (
            "src/parishkit/stewardship/help/en/system-health.md",
            "{#family-slow}",
            "\n## ",
        ),
        (
            "docs/specs/stewardship/admin-portal/spec.md",
            "- **A slow Family form**",
            "\n- **",
        ),
    ],
)
def test_the_written_words_follow_the_threshold(path, start, end):
    """A load test may change the threshold: these places say its numbers."""
    text = (ROOT / path).read_text()
    part = " ".join(text[text.index(start) :].split(end)[0].split())
    assert f"at least {FAMILY_SLOW_REQUESTS} " in part
    assert f"longer than {FAMILY_SLOW_SECONDS} seconds" in part
    assert FAMILY_SLOW_PERCENT == 50 and "more than half" in part
    if "help" in path:
        assert f"about the last {FAMILY_WINDOW_MINUTES} minutes" in part
        assert f"at most about {FAMILY_LAG_MINUTES} minutes" in part
    assert f"still shows {FAMILY_LAG_MINUTES} minutes after the last email" in part


# ------------------------------------------------------- what the pages read


def test_the_pages_read_the_counters_connection(settings):
    """The one with the short limits; without a health runtime, as on the
    command line, or with a broken one, the speed is not known."""
    valkey = FakeValkey()
    settings.STEWARDSHIP_HEALTH_RUNTIME = RuntimeHealth(
        SimpleNamespace(), object(), Mock(), b"t" * 43, telemetry_client=valkey
    )
    request = answered("/family/submit")
    HttpMetricsMiddleware(lambda request: HttpResponse("saved"))(request)
    assert system_health._speed()[1].count == 1
    for runtime in (None, object()):
        settings.STEWARDSHIP_HEALTH_RUNTIME = runtime
        assert system_health._speed() is None
    del settings.STEWARDSHIP_HEALTH_RUNTIME
    assert system_health._speed() is None
