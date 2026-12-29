"""Private single-recipient SMTP submission with explicit acceptance uncertainty.

This internal adapter is intended for the bounded mail-dispatch helper only.
It does not authorize delivery or retry. Its caller must durably record intent,
keep ownership alive, impose a total deadline and reconcile missing outcomes.
"""

import smtplib
import time
from enum import StrEnum
from types import SimpleNamespace

from parishkit.config import ConfigError
from parishkit.email.google_workspace import xoauth2_string
from parishkit.google.auth import require_token_answer

from .accounts.integration_candidates import GOOGLE_TOKEN_URI, workspace_candidate
from .accounts.provider_context import validated_context
from .data_report import DataReportFailed
from .mail_catcher import (
    MailTransport,
    envelope,
    open_mail_catcher,
    redirected_message,
    workspace_transport,
)
from .provider_check_worker import CheckSession
from .readiness_mail import ReadinessMail
from .smtp_relay import admitted_ehlo_name, leaving, open_relay


class DeliveryOutcome(StrEnum):
    """Provider acceptance is distinct from recipient inbox arrival or uncertainty."""

    ACCEPTED = "accepted"
    NOT_SENT = "not_sent"
    UNKNOWN = "delivery_unknown"


def _credentials(value, settings, session):
    """Only the canonical token endpoint receives the in-memory delegated assertion."""
    credentials = workspace_candidate(
        value, delegated_email=settings["delegated_email"]
    )

    def token_request(url, method="GET", body=None, headers=None, **kwargs):
        """Reuse bounded HTTP without inheriting ambient proxy settings."""
        if url != GOOGLE_TOKEN_URI or method != "POST":
            raise ValueError("Unsupported token exchange.")
        response = session.request(method, url, data=body, headers=headers)
        require_token_answer(response.status_code, response.content)
        return SimpleNamespace(
            status=response.status_code, data=response.content, headers=response.headers
        )

    credentials.refresh(token_request)
    return credentials


def deliver_sample(
    value,
    settings,
    mail,
    *,
    profile,
    ehlo_name=None,
    smtp_factory=smtplib.SMTP_SSL,
    session_factory=CheckSession,
    redirect=None,
    before_data=None,
):
    """Never retry, leak provider exceptions or mistake a failed QUIT for non-delivery.

    smtplib sends only after MAIL/RCPT negotiation. Explicit address/data rejection
    proves non-acceptance; timeout, disconnect and unexpected responses after
    submission starts are unknown. A successful DATA response remains acceptance
    even if connection shutdown subsequently fails.

    The transport follows the installed document and ``profile`` (see
    ``mail_catcher.workspace_transport``): the Workspace SMTP relay with
    XOAUTH2 for a service account, greeting it with ``ehlo_name``
    (``smtp_relay``, #2541; in LOCAL only beside a mail redirect, #1399), the plain
    mail-catcher connection for the mail-catcher document in LOCAL. A
    document the profile does not admit is definitively not sent.

    The envelope is routed by ``mail_catcher.envelope`` (#1399) before
    anything is contacted: with a LOCAL ``redirect`` the sample goes to that
    address instead, and a refused route is definitively not sent.

    ``before_data`` tells the helper's parent that the sample may leave now
    (``data_report``, #4267); if that fails, it is not sent.
    """
    began = time.monotonic()
    settings = validated_context("google_workspace", settings)
    if not isinstance(mail, ReadinessMail) or any(
        getattr(mail, key) != settings[key]
        for key in ("sender", "reply_to", "recipient")
    ):
        raise ValueError("The sample differs from its admitted mail context.")
    try:
        transport = workspace_transport(value, profile, redirect=redirect)
        (recipient,) = envelope(
            (mail.recipient,), profile=profile, transport=transport, redirect=redirect
        )
    except ConfigError:
        return DeliveryOutcome.NOT_SENT
    outcome = DeliveryOutcome.NOT_SENT
    try:
        message = redirected_message(mail.message(), redirect)
        if transport is MailTransport.MAIL_CATCHER:
            with open_mail_catcher() as smtp:
                code, _ = smtp.ehlo()
                if code != 250:
                    return DeliveryOutcome.NOT_SENT
                outcome = DeliveryOutcome.UNKNOWN
                outcome = _submit(smtp, message, mail.sender, recipient, before_data)
            return outcome
        # A missing or malformed greeting is refused before any token
        # exchange: definitively not sent.
        admitted_ehlo_name(ehlo_name)
        with session_factory() as session:
            credentials = _credentials(value, settings, session)
        with open_relay(smtp_factory, ehlo_name, began=lambda: began) as smtp:
            code, _ = smtp.ehlo()
            if code != 250:
                return DeliveryOutcome.NOT_SENT
            code, _ = smtp.docmd(
                "AUTH",
                "XOAUTH2 "
                + xoauth2_string(settings["delegated_email"], credentials.token),
            )
            if code != 235:
                return DeliveryOutcome.NOT_SENT
            outcome = DeliveryOutcome.UNKNOWN
            outcome = _submit(smtp, message, mail.sender, recipient, before_data)
            leaving(smtp)
            # Once send_message supplied its complete response, QUIT cannot
            # change that decision, including an explicit single-address refusal.
    except Exception:
        # Private credential/provider strings never reach the parent or logging.
        # Preserve a known DATA result even when QUIT fails during cleanup.
        pass
    return outcome


def _submit(smtp, message, sender, recipient, before_data=None):
    """Classify DATA before context-manager cleanup can obscure its real outcome.

    ``recipient`` is the one envelope address ``deliver_sample`` routed.
    """
    if before_data is not None:
        send = smtp.data

        def data(content):
            """Report, and only then send DATA."""
            before_data()
            return send(content)

        # On the instance: smtplib's own send_message() calls it.
        smtp.data = data
    try:
        refused = smtp.send_message(message, from_addr=sender, to_addrs=[recipient])
        if refused == {}:
            return DeliveryOutcome.ACCEPTED
        if isinstance(refused, dict) and set(refused) == {recipient}:
            return DeliveryOutcome.NOT_SENT
    except (
        smtplib.SMTPRecipientsRefused,
        smtplib.SMTPSenderRefused,
        smtplib.SMTPNotSupportedError,
        DataReportFailed,
    ):
        return DeliveryOutcome.NOT_SENT
    except smtplib.SMTPDataError as error:
        return (
            DeliveryOutcome.NOT_SENT
            if type(error.smtp_code) is int and 400 <= error.smtp_code <= 599
            else DeliveryOutcome.UNKNOWN
        )
    except Exception:
        pass
    return DeliveryOutcome.UNKNOWN
