"""Every Stewardship email goes through the Workspace SMTP relay (#2541).

These tests pin the relay endpoint, the EHLO name each deployment gives it,
the 100-recipient transaction bound, the plain reading of relay refusals and
that the shared ParishKit provider (used by ParishKit Sync) keeps its own
``smtp.gmail.com`` default. Nothing here contacts a real server.
"""

import ssl
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from parishkit.config import ConfigError
from parishkit.stewardship import provider_check_worker as worker
from parishkit.stewardship import smtp_relay
from parishkit.stewardship.deployment import load_deployment, recorded_ehlo_name
from parishkit.stewardship.family_delivery import FamilyDeliveryResult
from parishkit.stewardship.family_delivery import FamilyDeliveryStatus as Status
from parishkit.stewardship.jobs.outbox_validation import recipients
from parishkit.stewardship.runtime_database import profile_settings

from .test_family_delivery import EHLO_NAME, delivery
from .test_provider_checks import payload

DENIED = (
    550,
    b"5.7.0 Mail relay denied [203.0.113.10]. Invalid credentials for relay for "
    b"one of the domains in: example.org (as obtained from HELO and MAIL FROM).",
)


def test_the_relay_endpoint_is_implicit_tls_on_465():
    """One constant names the host, port and limits every caller uses."""
    assert smtp_relay.RELAY_HOST == "smtp-relay.gmail.com"
    assert smtp_relay.RELAY_PORT == 465
    assert smtp_relay.CONNECT_SECONDS == 10
    assert smtp_relay.MAX_RECIPIENTS == 100


def test_open_relay_greets_with_the_given_name_over_verified_tls():
    """The factory gets the relay, the timeout, a verifying context and the name."""
    factory = Mock()
    smtp_relay.open_relay(factory, "stewardship.example.org")
    (host, port), kwargs = factory.call_args
    assert (host, port) == ("smtp-relay.gmail.com", 465)
    assert kwargs["timeout"] == 10
    assert kwargs["local_hostname"] == "stewardship.example.org"
    assert isinstance(kwargs["context"], ssl.SSLContext)
    assert kwargs["context"].check_hostname
    assert kwargs["context"].verify_mode is ssl.CERT_REQUIRED


@pytest.mark.parametrize("name", [None, "", "localhost", "203.0.113.10", "a b.org"])
def test_open_relay_refuses_an_unusable_name_before_connecting(name):
    """Nothing is opened without a real DNS name to greet the relay with."""
    factory = Mock()
    with pytest.raises(ValueError):
        smtp_relay.open_relay(factory, name)
    factory.assert_not_called()


@pytest.mark.parametrize(
    "origin,expected",
    [
        ("https://stewardship.example.org", "stewardship.example.org"),
        ("https://Stewardship.Example.ORG:8443/", "stewardship.example.org"),
        ("https://localhost:8443", "stewardship.parishkit.invalid"),
        ("http://localhost:8000", "stewardship.parishkit.invalid"),
        ("http://127.0.0.1:8000", "stewardship.parishkit.invalid"),
        ("http://[::1]:8000", "stewardship.parishkit.invalid"),
        ("https://203.0.113.10", "stewardship.parishkit.invalid"),
        ("", "stewardship.parishkit.invalid"),
    ],
)
def test_the_ehlo_name_is_the_public_host_never_localhost(origin, expected):
    """A DNS public origin gives its host; anything else the fixed fallback."""
    assert smtp_relay.ehlo_name(origin) == expected
    assert smtp_relay.admitted_ehlo_name(expected) == expected


@pytest.mark.parametrize(
    "value",
    [None, 7, "", "localhost", "LOCALHOST", "203.0.113.10", "a" * 64 + ".org"],
)
def test_a_helper_refuses_a_malformed_ehlo_name(value):
    """The wire value is checked again by the environment-free helper."""
    with pytest.raises(ValueError):
        smtp_relay.admitted_ehlo_name(value)


def test_the_deployment_records_its_public_host_for_every_role():
    """profile_settings records the name every mail parent reads."""
    configuration = replace(
        load_deployment(environ={}), public_origin="https://stewardship.example.org"
    )
    assert (
        profile_settings(configuration)["STEWARDSHIP_SMTP_EHLO_NAME"]
        == "stewardship.example.org"
    )
    loopback = load_deployment(environ={})
    assert (
        profile_settings(loopback)["STEWARDSHIP_SMTP_EHLO_NAME"]
        == smtp_relay.FALLBACK_EHLO_NAME
    )


def test_a_process_without_a_recorded_name_fails_closed(settings):
    """No recorded name is a ConfigError, so no helper request is written."""
    assert recorded_ehlo_name() == smtp_relay.FALLBACK_EHLO_NAME
    settings.STEWARDSHIP_SMTP_EHLO_NAME = "stewardship.example.org"
    assert recorded_ehlo_name() == "stewardship.example.org"
    # pytest-django's wrapper restores a deleted setting after the test.
    del settings.STEWARDSHIP_SMTP_EHLO_NAME
    with pytest.raises(ConfigError):
        recorded_ehlo_name()


def test_no_message_can_exceed_one_relay_transaction():
    """100 recipients fit one transaction; 101 are refused at admission."""
    addresses = [f"family{index}@example.org" for index in range(101)]
    assert len(recipients(addresses[:100])) == 100
    with pytest.raises(ValueError):
        recipients(addresses)


@pytest.mark.parametrize(
    "reply,refused",
    [
        (DENIED, True),
        ((550, "5.7.1 Invalid credentials for relay [203.0.113.10]."), True),
        ((550, b"5.1.1 The email account does not exist"), False),
        ((450, b"4.7.0 Mail relay denied"), False),
        ((550, b"5.4.5 Daily SMTP relay limit exceeded for user."), False),
        ((250, b"OK"), False),
        ("550 Mail relay denied", False),
        ((550,), False),
    ],
)
def test_relay_refusals_are_recognized_by_their_wording(reply, refused):
    """Only a permanent relay refusal counts; a daily limit stays a limit."""
    assert smtp_relay.relay_refused(reply) is refused


@pytest.mark.parametrize("stage", ["rcpt0", "rcpt1"])
def test_a_relay_refusal_never_marks_a_family_address_refused(monkeypatch, stage):
    """ "Mail relay denied" to RCPT is a configuration fault: it halts, and no
    address (not even an earlier refused one) is recorded as refused."""
    replies = {stage: DENIED}
    if stage == "rcpt1":
        replies["rcpt0"] = 550
    result, seen = delivery(monkeypatch, replies=replies)
    assert result == FamilyDeliveryResult(Status.SYSTEMIC, 2)
    assert "data" not in seen


def test_a_relay_refusal_of_mail_from_halts(monkeypatch):
    """MAIL FROM refused by the relay is systemic, before any RCPT."""
    result, seen = delivery(monkeypatch, replies={"mail": DENIED})
    assert result == FamilyDeliveryResult(Status.SYSTEMIC, 2)
    assert seen == ["ehlo", "auth", "mail"]


def test_a_family_send_without_an_ehlo_name_contacts_nothing(monkeypatch):
    """A missing name is SYSTEMIC before a token is fetched or a connection made."""
    from parishkit.stewardship.family_delivery import deliver_family

    from .test_family_delivery import SETTINGS, sample

    forbidden = Mock(side_effect=AssertionError("contacted"))
    monkeypatch.setattr("parishkit.stewardship.family_delivery._credentials", forbidden)
    result = deliver_family(
        b"synthetic-key",
        SETTINGS,
        sample(),
        profile=load_deployment(environ={}).profile,
        smtp_factory=forbidden,
        session_factory=forbidden,
    )
    assert result.status is Status.SYSTEMIC
    forbidden.assert_not_called()


def test_family_mail_still_signs_in_with_xoauth2(monkeypatch):
    """The relay sign-in is the delegated mailbox's XOAUTH2, as before."""
    result, seen = delivery(monkeypatch)
    assert result.status is Status.ACCEPTED and seen[:2] == ["ehlo", "auth"]


@pytest.mark.parametrize(
    "ehlo,auth,expected",
    [
        ((250, b"OK"), [DENIED], "invalid"),
        (DENIED, [], "invalid"),
        ((250, b"OK"), [(334, b"e30="), DENIED], "invalid"),
        ((250, b"OK"), [(235, b"2.7.0 Accepted")], "valid"),
    ],
)
def test_the_mailbox_check_reads_a_relay_refusal_as_refused(
    monkeypatch, ehlo, auth, expected
):
    """A relay that refuses this server is Refused (fixable in the Admin
    console), not an outage; the check still sends no mail."""
    credentials = SimpleNamespace(token="synthetic-token", refresh=lambda request: None)
    monkeypatch.setattr(worker, "workspace_candidate", Mock(return_value=credentials))
    smtp = Mock()
    smtp.__enter__ = Mock(return_value=smtp)
    smtp.__exit__ = Mock(return_value=None)
    smtp.ehlo.return_value = ehlo
    smtp.docmd.side_effect = auth
    factory = Mock(return_value=smtp)
    monkeypatch.setattr(worker.smtplib, "SMTP_SSL", factory)
    assert worker.check_request(payload("google_workspace")) == expected
    assert factory.call_args.args == ("smtp-relay.gmail.com", 465)
    assert factory.call_args.kwargs["local_hostname"] == EHLO_NAME
    if auth:
        assert smtp.docmd.call_args_list[0].args[1].startswith("XOAUTH2 ")
    smtp.send_message.assert_not_called()
    smtp.sendmail.assert_not_called()
    smtp.mail.assert_not_called()


def test_a_check_request_without_an_ehlo_name_is_refused():
    """A malformed request is refused before any provider is contacted."""
    import json

    request = json.loads(payload("google_workspace"))
    del request["ehlo_name"]
    assert worker.check_request(json.dumps(request).encode()) == "invalid"


def test_the_shared_provider_keeps_its_gmail_default_for_sync(monkeypatch):
    """ParishKit Sync's shared provider is unchanged: smtp.gmail.com:465."""
    from parishkit.email.base import provider_from_config

    monkeypatch.setattr(
        "parishkit.email.google_workspace.load_service_account_credentials",
        lambda path, *, scopes, subject: object(),
    )
    provider = provider_from_config(
        {
            "provider": "google-workspace",
            "service_account_file": "/nonexistent/key.json",
            "delegated_user": "no-reply@example.org",
        }
    )
    assert (provider.smtp_host, provider.smtp_port) == ("smtp.gmail.com", 465)
