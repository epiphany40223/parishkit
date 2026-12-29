"""A server clock that is off pauses email; a refused key still halts it (#4066)."""

import json

import pytest
from django.template.loader import render_to_string
from django.utils import timezone
from google.auth.exceptions import RefreshError

from parishkit.google.auth import refused_request_times
from parishkit.stewardship import family_delivery_process, readiness_delivery
from parishkit.stewardship.digest_delivery import deliver_digest
from parishkit.stewardship.family_delivery import (
    FamilyDeliveryResult,
    ProviderHealth,
    deliver_family,
)
from parishkit.stewardship.family_delivery import FamilyDeliveryStatus as Status
from parishkit.stewardship.jobs.family_mail_delivery_tasks import DeliveryCircuit
from parishkit.stewardship.observability import SafeJsonFormatter
from parishkit.stewardship.operational_delivery import deliver_operational_mail
from parishkit.stewardship.security_delivery import deliver_security_mail
from parishkit.stewardship.system_health import Problem, Subject
from parishkit.stewardship.weekly_delivery import deliver_weekly

from . import (
    test_digest_delivery,
    test_family_delivery,
    test_operational_delivery,
    test_security_delivery,
    test_weekly_delivery,
)
from .google_refusals import CLOCK_REFUSED, KEY_REFUSED, refusal

# Every kind of email: what sends it, and a sample of it.
SENDERS = {
    "family": (deliver_family, test_family_delivery.sample),
    "digest": (deliver_digest, test_digest_delivery.sample),
    "report_or_leader": (deliver_weekly, test_weekly_delivery.sample),
    "alert": (deliver_operational_mail, test_operational_delivery.mail),
    "security": (deliver_security_mail, test_security_delivery.mail),
}


@pytest.mark.parametrize(
    "error,clock",
    [
        (refusal(CLOCK_REFUSED), True),
        (refusal("Check your 'iat' and 'exp' values and use a clock with skew"), True),
        (refusal(KEY_REFUSED), False),
        (refusal("Invalid grant: account not found"), False),
        (refusal("Token has been expired or revoked."), False),
        (refusal("The exp claim is missing"), False),
        (refusal("associated with an expired grant"), False),
        (refusal(None), False),
        (refusal(7), False),
        (refusal(CLOCK_REFUSED, code="unauthorized_client"), False),
        (RefreshError(CLOCK_REFUSED), False),
        (RefreshError("private", "not JSON: iat exp"), False),
        (RefreshError(), False),
    ],
)
def test_only_an_answer_that_names_both_times_is_the_clocks(error, clock):
    """Anything not recognized for certain stays a refused key."""
    assert refused_request_times(error) is clock


@pytest.mark.parametrize("kind", sorted(SENDERS))
@pytest.mark.parametrize(
    "description,status,health",
    [
        (CLOCK_REFUSED, Status.UNAVAILABLE, ProviderHealth.UNAVAILABLE),
        (KEY_REFUSED, Status.SYSTEMIC, ProviderHealth.SYSTEMIC),
    ],
)
def test_every_sender_tells_the_clock_from_the_key(
    monkeypatch, kind, description, status, health
):
    """Nothing is handed over either way; only a refused key halts."""
    adapter, mail = SENDERS[kind]
    result, seen = test_family_delivery.delivery(
        monkeypatch,
        mail=mail(),
        credential_error=refusal(description),
        adapter=adapter,
    )
    assert not seen
    assert (result.status, result.health) == (status, health)
    assert result.stats.get("clock_refused", False) is (status is Status.UNAVAILABLE)
    # The statistic is no part of the stored outcome, and crosses the pipe.
    assert "clock_refused" not in result.payload()
    again = FamilyDeliveryResult.from_payload(
        result.wire_payload(), recipient_count=result.recipient_count, wire=True
    )
    assert again == result and again.stats == result.stats


def test_a_wrong_clock_pauses_sending_and_a_refused_key_stops_it(monkeypatch):
    """Three clock refusals pause, reported each time, and a probe follows by
    itself; one refused key stops until somebody clears it."""
    now = [1000.0]
    monkeypatch.setattr(
        "parishkit.stewardship.jobs.family_mail_delivery_tasks.monotonic",
        lambda: now[0],
    )

    def outcome(description):
        """The health one refused Family email reports."""
        return test_family_delivery.delivery(
            monkeypatch, credential_error=refusal(description)
        )[0].health

    circuit = DeliveryCircuit(recovery_seconds=600, systemic_stops=True)
    clock = outcome(CLOCK_REFUSED)
    assert [circuit.observe(clock) for _ in range(3)] == [False, False, True]
    assert circuit.sender_state()[0] == "outage_paused" and circuit.blocks_new_send()
    now[0] += 601
    assert not circuit.blocks_new_send()
    # Still wrong: the probe's refusal is reported again, not swallowed.
    assert circuit.observe(clock) and circuit.sender_state()[0] == "outage_paused"
    now[0] += 601
    assert not circuit.blocks_new_send()
    circuit.observe(ProviderHealth.HEALTHY)
    assert circuit.sender_state()[0] == "running"
    assert circuit.observe(outcome(KEY_REFUSED))
    now[0] += 6000
    assert circuit.sender_state()[0] == "halted" and circuit.blocks_new_send()


@pytest.mark.parametrize(
    "stats,cause",
    [
        ({"clock_refused": True}, "google_refused_for_clock"),
        ({"tls_failed": True}, "google_tls_failed"),
        ({"clock_refused": False}, None),
        ({}, None),
        (None, None),
    ],
)
def test_the_production_log_names_the_cause(monkeypatch, caplog, stats, cause):
    """The parent logs a closed category and nothing of Google's words."""
    result = FamilyDeliveryResult(Status.UNAVAILABLE, 2, stats=stats)
    monkeypatch.setattr(
        family_delivery_process, "_submit_private", lambda *args, **kwargs: result
    )
    returned = family_delivery_process.submit_family(
        b"synthetic",
        test_family_delivery.SETTINGS,
        test_family_delivery.sample(),
        seconds=5,
        check=lambda: None,
    )
    assert returned is result
    lines = [
        json.loads(SafeJsonFormatter().format(record)) for record in caplog.records
    ]
    assert [(line["level"], line["message"], line["extra"]) for line in lines] == (
        [
            (
                "WARNING",
                "mail_provider_failed",
                {"failure_kind": cause},
            )
        ]
        if cause
        else []
    )


@pytest.mark.parametrize("description", [CLOCK_REFUSED, KEY_REFUSED])
def test_a_test_email_is_not_sent_either_way(monkeypatch, description):
    """A readiness sample is one try that somebody watches: not sent."""
    from .test_readiness_delivery import SETTINGS, sample

    def refused(*args):
        raise refusal(description)

    monkeypatch.setattr(readiness_delivery, "_credentials", refused)
    outcome = readiness_delivery.deliver_sample(
        b"synthetic-key",
        SETTINGS,
        sample(),
        profile=test_family_delivery.DeploymentProfile.PRODUCTION,
        ehlo_name="stewardship.example.org",
        session_factory=test_family_delivery.nullcontext,
    )
    assert outcome is readiness_delivery.DeliveryOutcome.NOT_SENT


def test_a_pause_that_keeps_happening_points_at_the_clock():
    """A wrong clock shows as a pause, so its sentence names the cause."""
    problem = Problem(
        "sender_outage", (Subject("mail-dispatch", "main"),), at=timezone.now()
    )
    words = render_to_string(
        "stewardship/system-health-problem.html", {"problem": problem}
    )
    assert "check the server's date and time first" in words
