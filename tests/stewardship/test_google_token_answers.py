"""What each answer of Google's token address does to email (#4105)."""

import pytest

from parishkit.google.auth import CREDENTIAL_REFUSALS
from parishkit.stewardship import provider_check_worker, readiness_delivery
from parishkit.stewardship.deployment import DeploymentProfile
from parishkit.stewardship.family_delivery import FamilyDeliveryStatus as Status
from parishkit.stewardship.family_delivery import ProviderHealth, SmtpSession

from .google_refusals import (
    CREDENTIAL_FAULTS,
    GOOD_TOKEN,
    ODD_ANSWERS,
    KeyWithoutSignature,
    answer_tokens,
    error_body,
)
from .test_family_delivery import EHLO_NAME, SETTINGS, sample
from .test_family_mail_session import Server
from .test_mail_clock import SENDERS
from .test_provider_checks import payload

CASES = [
    *(
        pytest.param(*answer, True, id=name)
        for name, answer in CREDENTIAL_FAULTS.items()
    ),
    *(pytest.param(*answer, False, id=name) for name, answer in ODD_ANSWERS.items()),
]


@pytest.fixture(autouse=True)
def key(monkeypatch):
    """A key whose signature nobody checks, and google-auth's waits skipped."""
    for module in (readiness_delivery, provider_check_worker):
        monkeypatch.setattr(
            module, "workspace_candidate", lambda *a, **k: KeyWithoutSignature()
        )
    monkeypatch.setattr("google.auth._exponential_backoff.time.sleep", lambda s: None)


def no_relay(*args, **kwargs):
    """The mail relay may not be contacted without a token."""
    raise AssertionError("An email must not reach the relay.")


def test_every_code_that_halts_is_tried_here():
    """A code added to the product's list needs its case."""
    tried = {
        code
        for code in CREDENTIAL_REFUSALS
        if any(f'"{code}"' in body for _, body in CREDENTIAL_FAULTS.values())
    }
    assert tried == CREDENTIAL_REFUSALS


@pytest.mark.parametrize("kind", sorted(SENDERS))
@pytest.mark.parametrize("status,body,halts", CASES)
def test_only_a_named_fault_halts_any_sender(monkeypatch, kind, status, body, halts):
    """Either way the email is certainly unsent; an outage is tried again."""
    asked = answer_tokens(monkeypatch, (status, body))
    adapter, make = SENDERS[kind]
    mail = make()
    result = adapter(
        b"synthetic-key",
        SETTINGS | {"reply_to": mail.reply_to},
        mail,
        profile=DeploymentProfile.PRODUCTION,
        ehlo_name=EHLO_NAME,
        smtp_factory=no_relay,
    )
    assert asked
    assert (result.status, result.health) == (
        (Status.SYSTEMIC, ProviderHealth.SYSTEMIC)
        if halts
        else (Status.UNAVAILABLE, ProviderHealth.UNAVAILABLE)
    )


@pytest.mark.parametrize("status,body,halts", CASES)
def test_the_mailbox_check_agrees_with_the_senders(monkeypatch, status, body, halts):
    """The check behind Clear the halt refuses just what halts sending."""
    answer_tokens(monkeypatch, (status, body))
    monkeypatch.setattr(provider_check_worker.smtplib, "SMTP_SSL", no_relay)
    outcome = provider_check_worker.check_request(payload("google_workspace"))
    assert outcome == ("invalid" if halts else "unavailable")


@pytest.mark.parametrize("status,body", ODD_ANSWERS.values(), ids=ODD_ANSWERS)
def test_the_same_email_goes_out_when_google_is_back(monkeypatch, status, body):
    """One odd answer, then a token: nothing to clear, and one email sent."""
    answer_tokens(monkeypatch, (status, body), (200, GOOD_TOKEN))
    server, mail = Server(), sample()
    session = SmtpSession(
        b"synthetic-key",
        SETTINGS,
        profile=DeploymentProfile.PRODUCTION,
        ehlo_name=EHLO_NAME,
        smtp_factory=server.factory,
    )
    assert session.deliver(mail).status is Status.UNAVAILABLE and not server.data
    assert session.deliver(mail).status is Status.ACCEPTED and len(server.data) == 1


def test_a_failure_google_calls_passing_is_no_fault_of_the_key(monkeypatch):
    """google-auth asks again by itself; what stays is still an outage."""
    body = error_body("invalid_grant", "temporarily_unavailable")
    asked = answer_tokens(monkeypatch, (400, body))
    adapter, make = SENDERS["family"]
    result = adapter(
        b"synthetic-key",
        SETTINGS,
        make(),
        profile=DeploymentProfile.PRODUCTION,
        ehlo_name=EHLO_NAME,
        smtp_factory=no_relay,
    )
    assert result.status is Status.UNAVAILABLE and len(asked) > 1
