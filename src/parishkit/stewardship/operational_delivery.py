"""Operational-only transports compile safe facts again inside the private helper.

These types establish content shape, not authority. The durable delivery owner
must separately admit the current recipient/channel and commit submission first.
"""

import smtplib
from dataclasses import dataclass
from html import escape
from uuid import UUID

from parishkit.config import ConfigError
from parishkit.email.base import Email, build_message

from .accounts.integration_candidates import slack_candidate
from .accounts.provider_context import validated_context
from .family_delivery import _deliver_validated, delivery_settings
from .jobs.operational_content import (
    OperationalAlert,
    page_link,
    render_alert,
    usable_origin,
)
from .jobs.operational_payload import alert_payload, canonical_id, decode_alert
from .jobs.outbox_validation import mailbox, recipients
from .mail_layout import email_document
from .provider_check_worker import CheckSession
from .readiness_delivery import DeliveryOutcome
from .readiness_notification import _post_notification


def _origin_field(origin):
    """The payload's address of the site, left out when there is no link."""
    return {} if origin is None else {"origin": origin}


@dataclass(frozen=True, repr=False)
class OperationalMail:
    """One current Admin envelope with no user-authored body or attachment slots."""

    semantic_key: UUID
    sender: str
    reply_to: str
    recipients: tuple[str, ...]
    alert: OperationalAlert
    # The site's address for the closing link (#3766). None sends the alert
    # without one, as the updater's own notice does: the site may be down.
    origin: str | None = None

    def __post_init__(self):
        """Validate before credential exchange or any possible provider connection.

        An unusable origin only drops the link; it never refuses the alert.
        """
        object.__setattr__(self, "origin", usable_origin(self.origin))
        if not isinstance(self.semantic_key, UUID) or not isinstance(
            self.alert, OperationalAlert
        ):
            raise ValueError("Invalid operational mail identity or facts.")
        mailbox(self.sender)
        mailbox(self.reply_to)
        object.__setattr__(self, "recipients", recipients(self.recipients))
        if len(self.recipients) != 1:
            raise ValueError("An operational envelope requires exactly one Admin.")

    def payload(self):
        """No rendered campaign text or secret-bearing URL enters this schema."""
        return {
            "schema": "operational-mail-v1",
            "semantic_key": str(self.semantic_key),
            "sender": self.sender,
            "reply_to": self.reply_to,
            "recipients": list(self.recipients),
            "alert": alert_payload(self.alert),
        } | _origin_field(self.origin)

    @classmethod
    def from_payload(cls, value):
        """Keep the operational exemption unavailable to ordinary mail payloads."""
        if (
            type(value) is not dict
            or set(value) - {"origin"}
            != {"schema", "semantic_key", "sender", "reply_to", "recipients", "alert"}
            or value["schema"] != "operational-mail-v1"
            or type(value["recipients"]) is not list
        ):
            raise ValueError("Invalid operational mail payload.")
        return cls(
            canonical_id(value["semantic_key"]),
            value["sender"],
            value["reply_to"],
            tuple(value["recipients"]),
            decode_alert(value["alert"]),
            value.get("origin"),
        )

    def message(self):
        """Recompile fixed content after IPC; use shared MIME and stable message ID.

        The link joins here, not in ``render_alert``: SQL compares that
        content byte for byte with its own, which knows no address (#3766).
        """
        content = render_alert(self.alert)
        html, text = content.html, content.text
        link = page_link(self.alert.kind, self.origin)
        if link is not None:
            name, url = link
            html += (
                f'<p>Open {escape(name)}: <a href="{escape(url)}">{escape(url)}</a></p>'
            )
            text += f"\n\nOpen {name}: {url}"
        result = build_message(
            Email(
                subject=content.subject,
                sender=self.sender,
                to=self.recipients,
                html=email_document(html, family=False),
                text=text,
            )
        )
        result["Reply-To"] = self.reply_to
        result["Message-ID"] = (
            f"<stewardship-{self.semantic_key.hex}@parishkit.invalid>"
        )
        return result


@dataclass(frozen=True, repr=False)
class OperationalSlack:
    """Fixed non-personal text and a validated channel, with no mention/template API."""

    delivery_id: UUID
    channel_id: str
    alert: OperationalAlert
    # As OperationalMail's.
    origin: str | None = None

    def __post_init__(self):
        """Validate fixed schema before the private helper receives any credentials."""
        object.__setattr__(self, "origin", usable_origin(self.origin))
        if not isinstance(self.delivery_id, UUID) or not isinstance(
            self.alert, OperationalAlert
        ):
            raise ValueError("Invalid operational Slack identity or facts.")
        if self.alert.update is not None and self.alert.update.cause is not None:
            # No free text goes to Slack, checked or not (#3590).
            raise ValueError("An update's cause never goes to Slack.")
        validated_context("slack", {"channel_id": self.channel_id})

    def payload(self):
        """Only the incident fact vocabulary crosses the operational Slack pipe."""
        return {
            "schema": "operational-slack-v1",
            "delivery_id": str(self.delivery_id),
            "channel_id": self.channel_id,
            "alert": alert_payload(self.alert),
        } | _origin_field(self.origin)

    @classmethod
    def from_payload(cls, value):
        """Reject readiness samples, arbitrary message text and unknown fields."""
        if (
            type(value) is not dict
            or set(value) - {"origin"}
            != {"schema", "delivery_id", "channel_id", "alert"}
            or value["schema"] != "operational-slack-v1"
        ):
            raise ValueError("Invalid operational Slack payload.")
        return cls(
            canonical_id(value["delivery_id"]),
            value["channel_id"],
            decode_alert(value["alert"]),
            value.get("origin"),
        )

    def message(self):
        """Explicit mode remains visible; disable formatting and link expansion."""
        content = render_alert(self.alert)
        text = content.subject + "\n\n" + content.text
        link = page_link(self.alert.kind, self.origin)
        if link is not None:
            # Slack's explicit link form, since "parse": "none" stops Slack
            # from linking a bare address. Whether "mrkdwn": False leaves this
            # form a link is not documented: one real test alert after the
            # deployment settles it. If it can't be tapped, the bare address
            # must still be there to read and copy, so it has no link text.
            text += f"\n\nOpen {link[0]}: <{link[1]}>"
        return {
            "channel": self.channel_id,
            "text": text,
            "mrkdwn": False,
            "parse": "none",
            "unfurl_links": False,
            "unfurl_media": False,
        }


def deliver_operational_mail(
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
    """Reuse proven SMTP outcome handling without widening ordinary-mail types."""
    settings = delivery_settings(settings)
    if not isinstance(mail, OperationalMail) or any(
        getattr(mail, name) != settings[name] for name in ("sender", "reply_to")
    ):
        raise ValueError("Operational mail differs from its admitted context.")
    return _deliver_validated(
        value,
        settings,
        mail,
        profile=profile,
        ehlo_name=ehlo_name,
        smtp_factory=smtp_factory,
        session_factory=session_factory,
        redirect=redirect,
        before_data=before_data,
    )


def deliver_operational_slack(value, notification, before_send=None):
    """One fixed-endpoint attempt, with no retries or recursive failure alerts.

    ``before_send`` is the helper's report to its parent (``data_report``).
    """
    try:
        if not isinstance(notification, OperationalSlack):
            raise ValueError("Invalid operational notification.")
        token = slack_candidate(value)
    except (ConfigError, ValueError, TypeError):
        return DeliveryOutcome.NOT_SENT
    return _post_notification(token, notification, before_send)
