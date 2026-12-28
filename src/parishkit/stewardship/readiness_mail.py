"""Closed fictional readiness mail, always routed to one explicit test address.

This is message construction, not authorization, queueing or provider delivery.
The owning worker must persist intent and submitting state before provider IO.
No real Family lookup, live code, attachment or arbitrary header is supported.
"""

from dataclasses import dataclass
from uuid import UUID

from parishkit.email.base import Email, build_message

from .accounts.policy_schema import normalized_email
from .automatic_mail import ask_for_no_automatic_reply
from .mail_layout import email_document
from .sender_name import apply_sender_name, clean_sender_name
from .web.content import prepare_content, validate_template, without_email_banner

# What a test of an email that shows the number of Families responded says
# about it (#3261). The stored test's fields are closed
# (stewardship_campaign_mail_guard_v1), so the sentence is stored as the first
# paragraph of its plain text (``counted_text``), and ``message`` repeats it in
# the HTML version's notice.
COUNT_NOTE = (
    "The number of Families that have responded is the count when this test was "
    "requested. Each send takes its own count when it starts."
)


def counted_text(text):
    """``text``, the plain-text version of a test, with COUNT_NOTE in front."""
    return COUNT_NOTE + "\n\n" + text


@dataclass(frozen=True, repr=False)
class ReadinessMail:
    """One bounded safe sample plus immutable, normalized test delivery scope."""

    delivery_id: UUID
    sender: str
    reply_to: str
    recipient: str
    subject: str
    html: str
    text: str
    # The From display name (sender_name.py), resolved when the test is queued.
    sender_name: str = ""
    # The deployment's public origin, from the owning process's own
    # configuration and never stored in the payload: the only host a campaign
    # banner (#248) in a campaign email sample may load from.
    banner_origin: str = ""

    def __post_init__(self):
        """Restored queue payloads receive the same checks as initial rendering."""
        if not isinstance(self.delivery_id, UUID):
            raise ValueError("An explicit readiness delivery UUID is required.")
        if any(
            normalized_email(value) != value
            for value in (self.sender, self.reply_to, self.recipient)
        ):
            raise ValueError("Readiness delivery addresses must be normalized.")
        if clean_sender_name(self.sender_name) != self.sender_name:
            raise ValueError("Readiness mail requires a clean From name.")
        if type(self.subject) is not str or not self.subject.strip():
            raise ValueError("Readiness mail requires a subject.")
        validate_template(self.subject, subject=True)
        # A campaign email sample may start with the one server-built banner.
        html = without_email_banner(self.html, self.banner_origin)
        # Hosted images (#346) come only from the same public origin.
        prepared = prepare_content(
            html, text=self.text, origin=self.banner_origin or None
        )
        if prepared.html != html or prepared.text != self.text:
            raise ValueError("Readiness mail must contain canonical safe content.")

    def payload(self):
        """Return only closed serializable public input; there are no secret fields."""
        return {
            "delivery_id": str(self.delivery_id),
            "sender": self.sender,
            "reply_to": self.reply_to,
            "recipient": self.recipient,
            "subject": self.subject,
            "html": self.html,
            "text": self.text,
            "sender_name": self.sender_name,
        }

    @classmethod
    def from_payload(cls, value, *, banner_origin=""):
        """Reject unknown fields, coercions and alternate UUID spellings at IPC.

        ``banner_origin`` comes from the caller's own deployment configuration
        (or its private transport envelope), not from the stored payload.
        """
        fields = {
            "delivery_id",
            "sender",
            "reply_to",
            "recipient",
            "subject",
            "html",
            "text",
        }
        # A test queued before the optional From name existed has no key.
        if (
            type(value) is not dict
            or set(value) - {"sender_name"} != fields
            or any(type(item) is not str for item in value.values())
        ):
            raise ValueError("Invalid readiness mail payload.")
        identifier = UUID(value["delivery_id"])
        if str(identifier) != value["delivery_id"]:
            raise ValueError("Invalid readiness mail identity.")
        return cls(**(value | {"delivery_id": identifier}), banner_origin=banner_origin)

    def message(self):
        """Reuse shared MIME construction with mandatory TEST subject/body overrides.

        A stable Message-ID is correlation only. SMTP has no contractual
        idempotent-send facility; this header never justifies an automatic resend.
        """
        banner = (
            "TEST — readiness sample, not a live Family message. "
            + f"Sent only to {self.recipient}. "
            + "The Family's names, code and own link are made up."
        )
        # One small notice line above the sample, not a large heading that
        # pushes the content being tested out of view. Only the Family's own
        # values are made up: the sign-in address is this site's real one
        # (#3227 D20).
        notice = (
            f"Test message — sent only to {self.recipient}. "
            "The Family's names, code and own link in this sample are made up."
        )
        if self.text.startswith(COUNT_NOTE):
            notice += " " + COUNT_NOTE
        result = build_message(
            Email(
                subject="[TEST] " + self.subject,
                sender=self.sender,
                to=[self.recipient],
                html=email_document(self.html, notice=notice, family=True),
                text=banner + "\n\n" + self.text,
            )
        )
        apply_sender_name(result, self.sender_name, self.sender)
        result["Reply-To"] = self.reply_to
        result["Message-ID"] = (
            f"<stewardship-readiness-{self.delivery_id.hex}@parishkit.invalid>"
        )
        return ask_for_no_automatic_reply(result)
