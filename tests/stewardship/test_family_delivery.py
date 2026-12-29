"""Credential-free multi-recipient SMTP boundaries and refusal classification."""

import smtplib
import ssl
from contextlib import nullcontext
from dataclasses import replace
from types import SimpleNamespace
from uuid import uuid4

import pytest

from parishkit.config import ConfigError
from parishkit.stewardship.deployment import DeploymentProfile
from parishkit.stewardship.family_delivery import (
    FamilyDeliveryMail,
    FamilyDeliveryResult,
    ProviderHealth,
    deliver_family,
)
from parishkit.stewardship.family_delivery import (
    FamilyDeliveryStatus as Status,
)
from parishkit.stewardship.smtp_replies import message_refusal

from .test_smtp_replies import (
    BUSY,
    BUSY_FOR_NOW,
    BUSY_WITHOUT_CODE,
    CUSTOMER_DAILY,
    CUSTOMER_PEAK,
    DAILY,
    EMAIL_RATE,
    LOGINS,
    POLICY,
    RATE,
    REFUSALS,
    SENDING_DENIED,
    SPF_RATE,
    TROUBLE,
)

# The deployment's public host name, which every relay connection gives
# in EHLO (#2541).
EHLO_NAME = "stewardship.example.org"
SETTINGS = {
    "delegated_email": "mail@example.org",
    "sender": "office@example.org",
    "reply_to": "reply@example.org",
}


def sample():
    """Synthetic private substitutions never require an actual Family or provider."""
    return FamilyDeliveryMail(
        uuid4(),
        SETTINGS["sender"],
        SETTINGS["reply_to"],
        ("a@example.org", "b@example.org"),
        "Campaign",
        "<p>Synthetic private code</p>",
        "Synthetic private code",
    )


def delivery(
    monkeypatch,
    *,
    replies=None,
    failure=None,
    quit_error=False,
    mail=None,
    international=False,
    credential_error=None,
    smtp_error=None,
    stage_error=None,
    adapter=deliver_family,
):
    """Inject replies or failure at exact protocol boundaries, without network IO."""
    seen = []
    replies = {
        "ehlo": 250,
        "auth": 235,
        "mail": 250,
        "rcpt0": 250,
        "rcpt1": 250,
        "data": 250,
    } | (replies or {})

    def credentials(*args):
        if credential_error is not None:
            raise credential_error
        return SimpleNamespace(token="synthetic-private-token")

    monkeypatch.setattr(
        "parishkit.stewardship.family_delivery._credentials", credentials
    )

    def response(step):
        seen.append(step)
        if failure == step:
            raise stage_error or TimeoutError("private SMTP response")
        value = replies[step]
        # A tuple is a full (code, text) reply, e.g. a real Gmail limit reply.
        return value if isinstance(value, tuple) else (value, b"private SMTP response")

    class SMTP:
        def __init__(self, host, port, **kwargs):
            """The relay endpoint, timeout and EHLO name are compiled (#2541)."""
            assert (host, port, kwargs["timeout"]) == ("smtp-relay.gmail.com", 465, 10)
            assert kwargs["local_hostname"] == EHLO_NAME
            assert kwargs["context"].check_hostname
            if smtp_error is not None:
                raise smtp_error
            self.addresses = []

        def __enter__(self):
            return self

        def __exit__(self, *args):
            if quit_error:
                raise OSError("private QUIT response")

        def ehlo(self):
            return response("ehlo")

        def docmd(self, name, value):
            assert name == "AUTH" and value.startswith("XOAUTH2 ")
            return response("auth")

        def mail(self, sender, *, options):
            assert sender == SETTINGS["sender"]
            assert options == (["SMTPUTF8", "BODY=8BITMIME"] if international else [])
            return response("mail")

        def has_extn(self, name):
            assert name == "smtputf8"
            return international

        def rcpt(self, address):
            self.addresses.append(address)
            return response("rcpt" + str(len(self.addresses) - 1))

        def data(self, content):
            if not international:
                assert content.isascii()
            return response("data")

    return adapter(
        b"synthetic-key",
        SETTINGS | ({"reply_to": mail.reply_to} if mail else {}),
        mail or sample(),
        profile=DeploymentProfile.PRODUCTION,
        ehlo_name=EHLO_NAME,
        smtp_factory=SMTP,
        session_factory=nullcontext,
    ), seen


@pytest.mark.parametrize("quit_error", [False, True])
@pytest.mark.parametrize("code", [450, 550])
def test_partial_refusal_still_accepts_one_family_message(
    monkeypatch, code, quit_error
):
    """A refused address cannot cause a duplicate send to the accepted address."""
    result, seen = delivery(monkeypatch, replies={"rcpt0": code}, quit_error=quit_error)
    assert result == FamilyDeliveryResult(
        Status.ACCEPTED, 2, (0,) if code == 550 else (), (0,) if code == 450 else ()
    )
    assert seen.count("data") == 1


@pytest.mark.parametrize(
    "first,second,status",
    [
        (550, 550, Status.PERMANENT),
        (450, 550, Status.TRANSIENT),
        (550, 450, Status.TRANSIENT),
        (450, 450, Status.TRANSIENT),
    ],
)
def test_all_refused_never_submits_data(monkeypatch, first, second, status):
    """Mixed permanent/transient refusals remain retryable for usable addresses."""
    result, seen = delivery(monkeypatch, replies={"rcpt0": first, "rcpt1": second})
    assert result.status is status and "data" not in seen
    assert result.permanent == tuple(
        i for i, code in enumerate((first, second)) if code == 550
    )


@pytest.mark.parametrize(
    "step,status",
    [
        ("ehlo", Status.UNAVAILABLE),
        ("auth", Status.UNAVAILABLE),
        ("mail", Status.UNAVAILABLE),
        ("rcpt0", Status.UNAVAILABLE),
        ("rcpt1", Status.UNAVAILABLE),
        ("data", Status.UNKNOWN),
    ],
)
def test_timeout_classification_tracks_data_boundary(monkeypatch, step, status):
    """Neither RCPT acceptance nor a lost DATA acknowledgement proves delivery."""
    result, seen = delivery(monkeypatch, failure=step)
    assert result.status is status and seen[-1] == step


@pytest.mark.parametrize(
    "code,status",
    [
        (250, Status.ACCEPTED),
        (451, Status.TRANSIENT),
        (554, Status.PERMANENT),
        (251, Status.UNKNOWN),
        (-1, Status.UNKNOWN),
        (True, Status.UNKNOWN),
    ],
)
def test_data_reply_preserves_refusals_and_survives_quit(monkeypatch, code, status):
    """Only a complete accepted DATA response fulfills the Family semantic slot."""
    result, _ = delivery(
        monkeypatch, replies={"rcpt0": 550, "data": code}, quit_error=True
    )
    assert result == FamilyDeliveryResult(
        status,
        2,
        permanent=(0,),
        health=ProviderHealth.SYSTEMIC
        if status is Status.UNKNOWN
        else ProviderHealth.HEALTHY,
        refused="554" if code == 554 else None,
    )
    assert "private" not in repr(result)


@pytest.mark.parametrize("stage", ["ehlo", "auth", "mail", "rcpt0"])
def test_invalid_handshake_stops_before_data(monkeypatch, stage):
    """Unexpected statuses are not fabricated as address-specific refusals."""
    result, seen = delivery(monkeypatch, replies={stage: 299})
    assert result.status is (Status.TRANSIENT if stage == "rcpt0" else Status.SYSTEMIC)
    assert "data" not in seen


def test_mail_is_private_and_has_no_cross_family_headers():
    """MIME includes exactly the admitted envelope, with stable correlation only."""
    mail = sample()
    message = mail.message()
    assert str(message["To"]) == "a@example.org, b@example.org"
    assert message["Reply-To"] == SETTINGS["reply_to"]
    assert message["Message-ID"] == mail.message()["Message-ID"]
    assert len(message.get_all("Date")) == 1
    # No out-of-office replies (#4093), but bounces: never "All" or "NDR".
    assert message["Auto-Submitted"] == "auto-generated"
    assert message["X-Auto-Response-Suppress"] == "OOF, AutoReply"
    assert not message["Cc"] and not message["Bcc"]
    assert "Synthetic private code" not in repr(mail)


@pytest.mark.parametrize(
    "changes",
    [
        {"recipient_count": True},
        {"recipient_count": 0},
        {"permanent": (True,)},
        {"permanent": (2,)},
        {"permanent": (0, 0)},
        {"permanent": (0,), "transient": (0,)},
        {"permanent": (0, 1)},
        {"status": "accepted"},
        {"transient": [0]},
        {"health": "healthy"},
        {"health": ProviderHealth.UNOBSERVED},
    ],
)
def test_result_rejects_contradictory_or_untyped_evidence(changes):
    """Private IPC must not fabricate accepted-all-refused or cross-envelope data."""
    with pytest.raises(ValueError):
        replace(FamilyDeliveryResult(Status.ACCEPTED, 2), **changes)


def test_unadmitted_headers_fail_before_provider_access():
    """The helper cannot change the sender selected by the owning configuration."""
    with pytest.raises(ValueError, match="admitted context"):
        deliver_family(
            b"unused",
            SETTINGS,
            replace(sample(), sender="other@example.org"),
            profile=DeploymentProfile.PRODUCTION,
        )


@pytest.mark.parametrize(
    "code,status",
    [(451, Status.TRANSIENT), (554, Status.PERMANENT), (250, Status.UNKNOWN)],
)
def test_data_exception_with_definitive_code_is_not_unknown(monkeypatch, code, status):
    """The stdlib may raise instead of returning a rejected DATA command."""
    from parishkit.stewardship.family_delivery import _submit

    smtp = SimpleNamespace(
        mail=lambda *args, **kwargs: (250, b""),
        rcpt=lambda *args: (250, b""),
    )

    def refused(*args):
        raise smtplib.SMTPDataError(code, b"private")

    smtp.data = refused
    assert _submit(smtp, sample()).status is status


@pytest.mark.parametrize("stage", ["ehlo", "auth", "mail"])
@pytest.mark.parametrize("code", [421, 451, 454])
def test_temporary_handshake_reply_retries_without_halting(monkeypatch, stage, code):
    """No DATA was sent; short provider outages cannot permanently fail a Family."""
    result, seen = delivery(monkeypatch, replies={stage: code})
    assert result.status is Status.UNAVAILABLE and "data" not in seen


@pytest.mark.parametrize("error", [ConfigError("key"), ValueError("key")])
def test_a_key_file_that_cannot_be_read_halts(monkeypatch, error):
    """No answer of Google's is involved, so waiting cures nothing (#4105)."""
    result, seen = delivery(monkeypatch, credential_error=error)
    assert not seen and result.status is Status.SYSTEMIC


def test_token_timeout_is_definitively_unsent(monkeypatch):
    """Token exchange precedes SMTP, so its timeout needs no duplicate-risk review."""
    result, seen = delivery(monkeypatch, credential_error=TimeoutError("private"))
    assert not seen and result.status is Status.UNAVAILABLE


@pytest.mark.parametrize("international", [False, True])
def test_international_family_does_not_halt_other_families(monkeypatch, international):
    """Lack of SMTPUTF8 is not evidence that an address was refused by RCPT."""
    mail = replace(sample(), recipients=("a@éxample.org", "b@example.org"))
    result, seen = delivery(monkeypatch, mail=mail, international=international)
    assert result.status is (Status.ACCEPTED if international else Status.PERMANENT)
    assert result.permanent == ()
    assert ("data" in seen) is international


def test_unicode_body_uses_seven_bit_transfer_encoding(monkeypatch):
    """ASCII envelopes do not silently send raw eight-bit bodies without negotiation."""
    mail = replace(sample(), html="<p>Église</p>", text="Église")
    result, seen = delivery(monkeypatch, mail=mail)
    assert result.status is Status.ACCEPTED and "data" in seen


def test_unicode_reply_to_participates_in_utf8_negotiation(monkeypatch):
    """Shared address headers use the same SMTPUTF8 decision as the envelope."""
    mail = replace(sample(), reply_to="reply@éxample.org")
    result, seen = delivery(monkeypatch, mail=mail, international=True)
    assert result.status is Status.ACCEPTED and "data" in seen


@pytest.mark.parametrize(
    "error,status",
    [
        (TimeoutError("private"), Status.UNAVAILABLE),
        (ssl.SSLCertVerificationError("private"), Status.UNAVAILABLE),
        (ssl.SSLError(1, "WRONG_VERSION_NUMBER"), Status.UNAVAILABLE),
        (smtplib.SMTPConnectError(421, b"private"), Status.UNAVAILABLE),
        (smtplib.SMTPConnectError(554, b"private"), Status.SYSTEMIC),
        (smtplib.SMTPServerDisconnected("private"), Status.UNAVAILABLE),
        (ValueError("private"), Status.SYSTEMIC),
    ],
)
def test_shared_connection_failures_have_explicit_classification(
    monkeypatch, error, status
):
    """A broken protocol stops the run; a TLS fault is an outage (#4267)."""
    result, seen = delivery(monkeypatch, smtp_error=error)
    assert result.status is status and not seen
    # The statistic that lets the parent log the cause.
    assert result.stats.get("tls_failed", False) is isinstance(error, ssl.SSLError)


@pytest.mark.parametrize("stage", ["ehlo", "auth"])
def test_malformed_handshake_reply_is_systemic(monkeypatch, stage):
    """A malformed shared reply is not a recipient-specific retryable refusal."""
    result, seen = delivery(monkeypatch, replies={stage: "invalid"})
    assert result.status is Status.SYSTEMIC and "data" not in seen


@pytest.mark.parametrize("stage", ["ehlo", "auth", "mail"])
def test_quit_cannot_hide_definitive_shared_refusal(monkeypatch, stage):
    """The observed shared refusal survives a subsequent broken connection."""
    result, seen = delivery(monkeypatch, replies={stage: 554}, quit_error=True)
    assert result.status is Status.SYSTEMIC and "data" not in seen


def test_unicode_shared_header_without_extension_is_systemic(monkeypatch):
    """Unlike a Family-specific address, the configured header affects all mail."""
    result, seen = delivery(
        monkeypatch, mail=replace(sample(), reply_to="reply@éxample.org")
    )
    assert result.status is Status.SYSTEMIC and not seen[2:]


def test_token_certificate_failure_is_an_outage(monkeypatch):
    """A router answering in Google's place is an outage, as its web page is (#4267)."""
    import requests

    result, seen = delivery(
        monkeypatch, credential_error=requests.exceptions.SSLError("private")
    )
    assert result.status is Status.UNAVAILABLE and not seen
    assert result.health is ProviderHealth.UNAVAILABLE
    assert result.stats["tls_failed"] is True


def test_a_tls_fault_is_named_through_another_librarys_error(monkeypatch):
    """google-auth and smtplib raise their own error because of it (#4267)."""
    from google.auth.exceptions import TransportError

    fault = ssl.SSLCertVerificationError("private")
    token = TransportError("private")
    token.__cause__ = fault
    relay = smtplib.SMTPServerDisconnected("private")
    relay.__context__ = fault
    for failure in ({"credential_error": token}, {"smtp_error": relay}):
        result, _ = delivery(monkeypatch, **failure)
        assert result.status is Status.UNAVAILABLE
        assert result.stats["tls_failed"] is True
    # An error that is its own cause's cause ends the search.
    fault = TransportError("private")
    fault.__cause__ = other = TransportError("private")
    other.__context__ = fault
    result, _ = delivery(monkeypatch, credential_error=fault)
    assert result.status is Status.UNAVAILABLE and "tls_failed" not in result.stats


@pytest.mark.parametrize("stage", ["mail", "rcpt1", "data"])
@pytest.mark.parametrize(
    "error,fault",
    [
        (ssl.SSLCertVerificationError("private"), Status.UNAVAILABLE),
        (ssl.SSLError(1, "BAD_RECORD_MAC"), Status.UNAVAILABLE),
        (ssl.SSLEOFError("private"), Status.UNAVAILABLE),
        (ssl.SSLZeroReturnError("private"), Status.UNAVAILABLE),
        (ssl.SSLSyscallError("private"), Status.UNAVAILABLE),
        (smtplib.SMTPServerDisconnected("private"), Status.UNAVAILABLE),
        (TimeoutError("private"), Status.UNAVAILABLE),
        (ValueError("private"), Status.SYSTEMIC),
    ],
)
def test_shared_fault_preserves_protocol_certainty_and_earlier_refusals(
    monkeypatch, stage, error, fault
):
    """Connection health cannot erase prior RCPT refusal or invent DATA certainty."""
    result, seen = delivery(
        monkeypatch, failure=stage, stage_error=error, replies={"rcpt0": 550}
    )
    assert result.status is (Status.UNKNOWN if stage == "data" else fault)
    assert result.health is ProviderHealth(fault.value)
    assert result.permanent == (() if stage == "mail" else (0,))
    assert seen[-1] == stage


@pytest.mark.parametrize(
    "error",
    [
        ssl.SSLEOFError("private"),
        ssl.SSLZeroReturnError("private"),
        ssl.SSLSyscallError("private"),
        ssl.SSLCertVerificationError("private"),
        ssl.SSLError(1, "WRONG_VERSION_NUMBER"),
    ],
)
def test_every_tls_fault_of_the_token_request_is_an_outage(monkeypatch, error):
    """However requests and urllib3 wrap it, no TLS fault halts sending (#4267)."""
    import requests
    from urllib3.exceptions import MaxRetryError, SSLError

    wrapped = requests.exceptions.SSLError(
        MaxRetryError(None, "private", SSLError(error))
    )
    result, seen = delivery(monkeypatch, credential_error=wrapped)
    assert not seen
    assert result.status is Status.UNAVAILABLE


def test_unobserved_result_cannot_claim_a_recipient_refusal():
    """The local-only result vocabulary cannot manufacture provider evidence."""
    with pytest.raises(ValueError, match="Unobserved"):
        FamilyDeliveryResult(
            Status.PERMANENT, 2, permanent=(0,), health=ProviderHealth.UNOBSERVED
        )


@pytest.mark.parametrize(
    "step,reply,kind",
    [(step, DAILY, "daily") for step in ("mail", "rcpt0", "rcpt1", "data")]
    + [(step, RATE, "rate") for step in ("mail", "rcpt0", "rcpt1")]
    + [(step, CUSTOMER_PEAK, "rate") for step in ("mail", "rcpt0", "rcpt1", "data")]
    + [("data", RATE, "message")]
    + [(step, TROUBLE, "message") for step in ("rcpt0", "rcpt1", "data")]
    + [
        (step, reply, "rate" if step == "mail" else "message")
        for reply in (EMAIL_RATE, SPF_RATE)
        for step in ("mail", "rcpt0", "rcpt1", "data")
    ]
    + [("data", BUSY, "recipient"), ("data", BUSY_FOR_NOW, "recipient")],
)
def test_a_sending_limit_defers_without_blaming_any_address(
    monkeypatch, step, reply, kind
):
    """A limit refusal is a healthy, definitive non-acceptance with no refusals.

    Recording the RCPT index as a permanent refusal would wrongly suppress a
    Family's address; recording an outage would trip the delivery circuit.
    """
    result, seen = delivery(monkeypatch, replies={step: reply})
    assert result == FamilyDeliveryResult(
        Status.TRANSIENT, 2, health=ProviderHealth.HEALTHY, limit=kind
    )
    assert result.permanent == result.transient == ()
    # Nothing after the refused step is attempted.
    assert seen[-1] == step


@pytest.mark.parametrize("step", ["rcpt0", "rcpt1"])
@pytest.mark.parametrize("reply,speaks_of", REFUSALS)
def test_only_a_refusal_of_the_address_sets_it_aside(
    monkeypatch, step, reply, speaks_of
):
    """At RCPT each class has one result, and the Family's other address, when
    this one alone is refused, still gets exactly this one email (#3747)."""
    result, seen = delivery(monkeypatch, replies={step: reply})
    index = (int(step[-1]),)
    assert (
        result
        == {
            "address": FamilyDeliveryResult(Status.ACCEPTED, 2, permanent=index),
            "message": FamilyDeliveryResult(
                Status.ACCEPTED, 2, transient=index, by_policy=True
            ),
            "limit": FamilyDeliveryResult(Status.TRANSIENT, 2, limit="daily"),
            "sender": FamilyDeliveryResult(Status.SYSTEMIC, 2),
        }[speaks_of]
    )
    assert seen.count("data") == (speaks_of in {"address", "message"})
    assert result.health is (
        ProviderHealth.SYSTEMIC if speaks_of == "sender" else ProviderHealth.HEALTHY
    )


@pytest.mark.parametrize("raised", [False, True])
@pytest.mark.parametrize("reply,speaks_of", REFUSALS)
def test_a_refusal_at_the_other_steps_blames_no_address(
    monkeypatch, reply, speaks_of, raised
):
    """MAIL halts and DATA fails the email alone, naming a refusal of the email
    by its code (#3744), except that a daily limit is a limit at every step and
    a busy mailbox is one at DATA (#4093)."""
    limit = FamilyDeliveryResult(Status.TRANSIENT, 2, limit="daily")
    at_mail, _ = delivery(monkeypatch, replies={"mail": reply})
    assert at_mail == (
        limit if speaks_of == "limit" else FamilyDeliveryResult(Status.SYSTEMIC, 2)
    )
    at_data, _ = (
        delivery(monkeypatch, failure="data", stage_error=smtplib.SMTPDataError(*reply))
        if raised
        else delivery(monkeypatch, replies={"data": reply})
    )
    if speaks_of == "limit":
        assert at_data == limit
    elif reply in (BUSY, BUSY_WITHOUT_CODE):
        assert at_data == replace(limit, limit="recipient")
    elif speaks_of == "sender" and reply is not SENDING_DENIED:
        assert at_data == FamilyDeliveryResult(Status.SYSTEMIC, 2)
    else:
        assert at_data == FamilyDeliveryResult(
            Status.PERMANENT, 2, refused=message_refusal(reply, stage="data")
        )


@pytest.mark.parametrize(
    "first,second,expected",
    [
        # No address took it, and a policy is why: named by its code (#3744).
        (POLICY, POLICY, dict(transient=(0, 1), by_policy=True, refused="550 5.7.1")),
        (
            (550, b"5.1.1 No"),
            POLICY,
            dict(permanent=(0,), transient=(1,), by_policy=True, refused="550 5.7.1"),
        ),
        (
            POLICY,
            (450, b"4.2.1 Busy"),
            dict(transient=(0, 1), by_policy=True, refused="550 5.7.1"),
        ),
        # Held for a reason that may be the recipient's own: not named.
        (
            (550, b"5.4.1 No answer from host"),
            (450, b"4.2.1 Busy"),
            dict(transient=(0, 1), by_policy=True),
        ),
        # A 4xx alone is no policy.
        ((450, b"4.2.1 Busy"), (450, b"4.2.1 Busy"), dict(transient=(0, 1))),
        # A limit or a halt keeps nothing, not even an earlier refusal.
        ((550, b"5.1.1 No"), CUSTOMER_DAILY, dict(limit="daily")),
        (POLICY, SENDING_DENIED, None),
    ],
)
def test_an_email_with_no_address_left_is_never_failed_by_a_policy(
    monkeypatch, first, second, expected
):
    """While one address is refused only for now, the email waits to be tried
    again; DATA is never sent, so nothing can arrive twice."""
    result, seen = delivery(monkeypatch, replies={"rcpt0": first, "rcpt1": second})
    assert result == (
        FamilyDeliveryResult(Status.SYSTEMIC, 2)
        if expected is None
        else FamilyDeliveryResult(Status.TRANSIENT, 2, **expected)
    )
    assert "data" not in seen


@pytest.mark.parametrize(
    "data,status",
    [(554, Status.PERMANENT), (451, Status.TRANSIENT), (251, Status.UNKNOWN)],
)
def test_a_policy_refusal_changes_no_reading_of_data(monkeypatch, data, status):
    """What DATA answered still decides the email, and an uncertain answer
    stays uncertain, beside an address refused by policy."""
    result, _ = delivery(monkeypatch, replies={"rcpt0": POLICY, "data": data})
    assert result.status is status
    assert (result.permanent, result.transient) == ((), (0,))


def test_a_policy_refusal_is_tried_again_on_the_bounded_schedule():
    """The only address refused by policy waits as one refused for now does:
    five tries over about 17 hours, never for ever."""
    from parishkit.stewardship.jobs.family_mail_dispatch import (
        MAX_ATTEMPTS,
        RECIPIENT_RETRY_SECONDS,
        result_retry_seconds,
    )

    refused = FamilyDeliveryResult(Status.TRANSIENT, 1, transient=(0,))
    waits = [
        result_retry_seconds(refused, attempt, counted=attempt)
        for attempt in range(1, MAX_ATTEMPTS)
    ]
    assert tuple(waits) == RECIPIENT_RETRY_SECONDS
    assert 17 * 3600 < sum(waits) < 18 * 3600


def test_a_policy_refusal_crosses_only_the_wire():
    """The helper's line says a policy refused; stored evidence cannot, and an
    outcome without a refused-for-now address, or a word for it, is invalid."""
    refused = FamilyDeliveryResult(Status.TRANSIENT, 1, transient=(0,), by_policy=True)
    wire = refused.wire_payload()
    assert wire["by_policy"] is True and "by_policy" not in refused.payload()
    read = FamilyDeliveryResult.from_payload
    assert read(wire, recipient_count=1, wire=True) == refused
    with pytest.raises(ValueError):
        read(wire, recipient_count=1)
    with pytest.raises(ValueError):
        read(wire | {"by_policy": "yes"}, recipient_count=1, wire=True)
    with pytest.raises(ValueError):
        FamilyDeliveryResult(Status.TRANSIENT, 1, by_policy=True)
    plain = FamilyDeliveryResult(Status.TRANSIENT, 1, transient=(0,))
    assert plain.wire_payload() == plain.payload()


def test_a_refusals_code_crosses_the_wire_and_nothing_else_does():
    """The helper names a refusal of the email by its code alone (#3744): the
    evidence form has no place for it, prose is refused, and an email that was
    accepted, or may have been, or met a limit has none."""
    refused = FamilyDeliveryResult(Status.PERMANENT, 1, refused="550 5.7.1")
    wire = refused.wire_payload()
    assert wire["refused"] == "550 5.7.1" and "refused" not in refused.payload()
    read = FamilyDeliveryResult.from_payload
    assert read(wire, recipient_count=1, wire=True) == refused
    with pytest.raises(ValueError):
        read(wire, recipient_count=1)
    for value in ("550 5.7.1 Blocked", "450", "550 4.7.1", "", 550, True):
        with pytest.raises(ValueError):
            read(wire | {"refused": value}, recipient_count=1, wire=True)
    for values in (
        {"status": Status.ACCEPTED},
        {"status": Status.UNKNOWN},
        {"status": Status.UNAVAILABLE},
        {"status": Status.TRANSIENT, "limit": "rate"},
    ):
        with pytest.raises(ValueError):
            FamilyDeliveryResult(recipient_count=1, refused="550", **values)


def test_a_login_rate_limit_is_not_an_outage(monkeypatch):
    """Gmail's "too many login attempts" defers like any rate limit."""
    result, seen = delivery(monkeypatch, replies={"auth": LOGINS})
    assert result.limit == "rate" and result.health is ProviderHealth.HEALTHY
    assert "mail" not in seen


def test_a_daily_limit_refusal_of_data_is_still_definitive(monkeypatch):
    """smtplib raises for a refused DATA; the limit is read from the exception."""
    result, _ = delivery(
        monkeypatch,
        failure="data",
        stage_error=smtplib.SMTPDataError(*DAILY),
    )
    assert result.limit == "daily" and result.status is Status.TRANSIENT


def test_limit_crosses_the_pipe_but_is_never_stored():
    """Only the helper's wire line carries the limit; stored evidence cannot."""
    result = FamilyDeliveryResult(
        Status.TRANSIENT, 2, health=ProviderHealth.HEALTHY, limit="daily"
    )
    assert "limit" not in result.payload()
    wire = result.wire_payload()
    assert wire["limit"] == "daily"
    assert FamilyDeliveryResult.from_payload(wire, recipient_count=2, wire=True) == (
        result
    )
    with pytest.raises(ValueError):
        FamilyDeliveryResult.from_payload(wire, recipient_count=2)
    plain = FamilyDeliveryResult(Status.ACCEPTED, 2)
    assert plain.wire_payload() == plain.payload()


@pytest.mark.parametrize(
    "kwargs",
    [
        {"status": Status.PERMANENT},
        {"status": Status.UNAVAILABLE, "health": ProviderHealth.UNAVAILABLE},
        {"health": ProviderHealth.UNOBSERVED},
        {"permanent": (0,)},
        {"transient": (1,)},
        {"limit": "weekly"},
    ],
)
def test_a_limit_outcome_is_closed(kwargs):
    """A limit is only ever a clean, healthy, address-free transient outcome."""
    values = {
        "status": Status.TRANSIENT,
        "recipient_count": 2,
        "health": ProviderHealth.HEALTHY,
        "limit": "daily",
    } | kwargs
    with pytest.raises(ValueError):
        FamilyDeliveryResult(**values)


def test_a_connection_rate_limit_at_ehlo_defers(monkeypatch):
    """Gmail's "421 4.7.0 Try again later (EHLO)" is a limit, not an outage."""
    result, seen = delivery(monkeypatch, replies={"ehlo": RATE})
    assert result.limit == "rate" and result.health is ProviderHealth.HEALTHY
    assert seen == ["ehlo"]


def test_a_rate_limited_greeting_defers(monkeypatch):
    """A 421 greeting raises SMTPConnectError while connecting; it still defers."""
    result, _ = delivery(monkeypatch, smtp_error=smtplib.SMTPConnectError(*RATE))
    assert result.limit == "rate" and result.status is Status.TRANSIENT


def test_a_per_address_rate_refusal_stays_per_address(monkeypatch):
    """A 450/451 4.7.x to one RCPT is that address's temporary refusal only."""
    result, seen = delivery(
        monkeypatch, replies={"rcpt0": (451, b"4.7.1 Try this address later")}
    )
    assert result.limit is None and result.status is Status.ACCEPTED
    assert result.transient == (0,) and "data" in seen


@pytest.mark.parametrize("raised", [False, True])
def test_a_rate_refusal_of_data_is_per_message(monkeypatch, raised):
    """A 421 4.7.x answering DATA is a limit on this one message.

    Like any limit it spares the attempt budget, but "message" never pauses
    all Family mail, so one message Gmail keeps refusing cannot hold up the
    queue.
    """
    if raised:
        result, _ = delivery(
            monkeypatch, failure="data", stage_error=smtplib.SMTPDataError(*RATE)
        )
    else:
        result, _ = delivery(monkeypatch, replies={"data": RATE})
    assert result == FamilyDeliveryResult(
        Status.TRANSIENT, 2, health=ProviderHealth.HEALTHY, limit="message"
    )
