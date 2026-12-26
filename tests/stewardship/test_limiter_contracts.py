"""No caller can use a nominal counter field to retain raw private values."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from ipaddress import IPv4Address, IPv6Address
from threading import Event
from unittest.mock import Mock

import pytest
from django.db import DatabaseError
from redis._parsers.base import BaseParser
from redis.exceptions import ConnectionError as StoreConnectionError
from redis.exceptions import RedisError
from redis.exceptions import TimeoutError as StoreTimeoutError

from parishkit.stewardship.accounts.limiting import (
    Counter,
    Limiter,
    LimiterUnavailable,
    LocalBuckets,
    source_network,
)


@pytest.mark.parametrize(
    "name",
    [
        "admin_start",
        "admin_callback",
        "admin_identity_1",
        "admin_identity_99",
        "family_ip",
        "family_pair",
    ],
)
def test_counter_closed_names_include_policy_epoch(name):
    assert Counter(name, "f" * 64, 5, 900).name == name


@pytest.mark.parametrize(
    "values",
    [
        ("private@example.org", "f" * 64, 5, 900),
        ("admin_identity_private", "f" * 64, 5, 900),
        ("admin_identity_0", "f" * 64, 5, 900),
        ("family_pair", "SECRET", 5, 900),
        ("family_pair", "f" * 64, True, 900),
        ("family_pair", "f" * 64, 0, 900),
        ("family_pair", "f" * 64, 10001, 900),
        ("family_pair", "f" * 64, 5, 86401),
    ],
)
def test_counter_bad_inputs_rejected_without_echoing(values):
    with pytest.raises(ValueError, match="counter policy") as raised:
        Counter(*values)
    assert all(
        value not in str(raised.value) for value in values if isinstance(value, str)
    )


def test_local_token_buckets_have_fixed_memory_and_refill():
    """The bounded outage fallback is tested without either backing service."""
    now = [0]
    buckets = LocalBuckets(capacity=2, clock=lambda: now[0])
    for _ in range(30):
        assert buckets.consume("one") == 0
    assert buckets.consume("one") == 1
    assert buckets.consume("two") == 0
    assert buckets.consume("three") == 60
    now[0] += 1
    assert buckets.consume("one") == 0
    now[0] += 121
    assert buckets.consume("three") == 0
    assert len(buckets.entries) == 1


def test_post_login_counter_cleanup_cannot_fail_the_committed_login():
    """Even simultaneous broker/incident outages leave post-commit success intact."""
    client = Mock()
    client.delete.side_effect = RedisError("synthetic broker failure")
    incident = Mock(side_effect=DatabaseError("synthetic incident failure"))
    limiter = Limiter(client, b"s" * 32, incident=incident)
    limiter.clear(Counter("family_pair", "f" * 64, 5, 900))
    assert limiter.outage is True
    incident.assert_called_once()


@pytest.mark.parametrize(
    ("address", "network"),
    [
        (IPv4Address("192.0.2.7"), "192.0.2.7"),
        ("192.0.2.7", "192.0.2.7"),
        (IPv6Address("2001:db8:1:2:aaaa:bbbb:cccc:dddd"), "2001:db8:1:2::/64"),
        ("2001:db8:1:2::1", "2001:db8:1:2::/64"),
        ("2001:DB8:0001:0002:0:0:0:FFFF", "2001:db8:1:2::/64"),
        ("fe80::1%eth0", "fe80::/64"),
        (IPv6Address("::ffff:192.0.2.7"), "192.0.2.7"),
        ("::1", "::/64"),
    ],
)
def test_source_network_groups_ipv6_by_64_and_keeps_ipv4_exact(address, network):
    """#383: one IPv6 end site (a /64) is one limiter source; IPv4 is exact."""
    assert source_network(address) == network


@pytest.mark.parametrize(
    "value",
    [
        "",
        "not-an-address",
        "2001:db8::/64",
        None,
        3221225985,
        b"\xc0\x00\x02\x01",
        True,
    ],
)
def test_source_network_refuses_anything_but_an_address(value):
    """A malformed source fails closed instead of becoming its own budget."""
    with pytest.raises(ValueError):
        source_network(value)


def test_source_fingerprints_share_a_64_and_separate_others():
    """Every per-source limit keys on the fingerprint, so this is the grouping."""
    limiter = Limiter(Mock(), b"s" * 32, incident=Mock())
    one = limiter.fingerprint("ip", IPv6Address("2001:db8:1:2::1"))
    assert one == limiter.fingerprint("ip", IPv6Address("2001:db8:1:2:ffff::9"))
    assert one == limiter.fingerprint("ip", "2001:db8:1:2::1234")
    assert one != limiter.fingerprint("ip", IPv6Address("2001:db8:1:3::1"))
    mapped = limiter.fingerprint("ip", IPv6Address("::ffff:192.0.2.7"))
    assert mapped == limiter.fingerprint("ip", IPv4Address("192.0.2.7"))
    assert mapped != limiter.fingerprint("ip", IPv4Address("192.0.2.8"))
    # Domain separation still holds, and only the "ip" kind is grouped.
    assert one != limiter.fingerprint("pair", "2001:db8:1:2::/64")
    assert limiter.fingerprint(
        "pair", IPv6Address("2001:db8:1:2::1")
    ) == limiter.fingerprint("pair", "2001:db8:1:2::1")
    assert limiter.fingerprint(
        "pair", IPv6Address("2001:db8:1:2::1")
    ) != limiter.fingerprint("pair", IPv6Address("2001:db8:1:2::2"))


def starting(monkeypatch, error):
    """A limiter whose store fails its first probe with ``error`` (#3758)."""
    incident = Mock()
    limiter = Limiter(Mock(), b"s" * 32, incident=incident)
    monkeypatch.setattr(limiter, "check_health", Mock(side_effect=error))
    return limiter, incident


@pytest.mark.parametrize(
    "error",
    [
        StoreConnectionError("refused, or no such name"),
        StoreTimeoutError("no answer"),
        BaseParser.parse_error("LOADING Valkey is loading the dataset in memory"),
    ],
)
def test_a_start_without_valkey_records_the_outage_and_stays_closed(monkeypatch, error):
    """#3758: even a script that would answer is not run before a whole check."""
    limiter, incident = starting(monkeypatch, error)
    assert isinstance(limiter.check_start(), LimiterUnavailable)
    assert limiter.outage
    incident.assert_called_once_with("limiter_unavailable", 2, 0, (0, 0, 0, 0))
    # The next check is not due yet, or another thread is making it.
    limiter.check_health = Mock(return_value=False)
    script = limiter.window_script = Mock(return_value=0)
    counter = Counter("family_pair", "f" * 64, 5, 900)
    with pytest.raises(LimiterUnavailable):
        limiter.counters([counter])
    script.assert_not_called()


@pytest.mark.parametrize(
    "error",
    [
        BaseParser.parse_error("WRONGPASS invalid username-password pair"),
        BaseParser.parse_error("NOAUTH Authentication required."),
        BaseParser.parse_error("NOPERM this user has no permissions"),
        BaseParser.parse_error("DENIED protected mode"),
        BaseParser.parse_error("ERR DB index is out of range"),
        BaseParser.parse_error("READONLY You can't write"),
        RedisError("Limiter health evidence is unavailable."),
        DatabaseError("synthetic"),
    ],
)
def test_a_start_with_a_wrongly_set_up_store_still_stops(monkeypatch, error):
    """#3758: an answer that refuses is no outage, though redis-py makes a
    refused password a kind of ConnectionError."""
    limiter, incident = starting(monkeypatch, error)
    with pytest.raises(type(error)):
        limiter.check_start()
    incident.assert_not_called()


def unchecked_limiter(monkeypatch, observe):
    """A process that started without Valkey, over a stand-in for the check."""
    from parishkit.stewardship.accounts import limiter_health

    limiter = Limiter(Mock(), b"s" * 32, incident=Mock())
    limiter.unchecked = True
    monkeypatch.setattr(limiter_health, "observe_store", observe)
    return limiter


def test_only_an_accepted_check_opens_a_start_without_valkey(monkeypatch):
    """#3758: a discarded sample was compared with nothing, so it opens nothing."""
    from parishkit.stewardship.accounts.limiter_health import StoreObservation

    accepted = StoreObservation(lost=False, available=True)
    observe = Mock(side_effect=[None, accepted])
    limiter = unchecked_limiter(monkeypatch, observe)
    limiter.check_health(force=True, skip_busy=True)
    assert limiter.unchecked
    limiter.check_health(force=True)
    assert not limiter.unchecked


def test_an_unchecked_process_tries_again_after_five_seconds(monkeypatch):
    """#3758: and one that has been checked after 30, as before."""
    from parishkit.stewardship.accounts import limiting

    now = [100.0]
    monkeypatch.setattr(limiting, "monotonic", lambda: now[0])
    observe = Mock(side_effect=StoreConnectionError("down"))
    limiter = unchecked_limiter(monkeypatch, observe)
    for later, unchecked, calls in (
        (0, True, 1),
        (4.9, True, 1),
        (5, True, 2),
        (5 + 29.9, False, 2),
        (5 + 30, False, 3),
    ):
        now[0] = 100 + later
        limiter.unchecked = unchecked
        with suppress(StoreConnectionError):
            limiter.check_health()
        assert observe.call_count == calls


def test_many_requests_at_once_make_one_check(monkeypatch):
    """#3758: one thread checks a slow Valkey; the others are refused at once."""
    entered, release = Event(), Event()
    calls = []

    def observe(*args):
        """A connection that hangs until the others were answered."""
        calls.append(True)
        entered.set()
        assert release.wait(10)
        raise StoreTimeoutError("no answer")

    limiter = unchecked_limiter(monkeypatch, observe)
    counter = Counter("family_pair", "f" * 64, 5, 900)

    def ask():
        """One request's admission."""
        with pytest.raises(LimiterUnavailable):
            limiter.counters([counter])

    with ThreadPoolExecutor(max_workers=8) as pool:
        first = pool.submit(ask)
        try:
            assert entered.wait(10)
            for other in [pool.submit(ask) for _ in range(30)]:
                other.result(timeout=5)
        finally:
            release.set()
        first.result(timeout=5)
    ask()  # Not due again yet.
    assert len(calls) == 1
