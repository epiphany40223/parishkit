"""Private multi-recipient SMTP submission with explicit, redacted outcomes.

This adapter grants no delivery authority. The outbox owner must commit intent
before invocation and enforce a finite process deadline. In particular, SMTP's
Message-ID is correlation, not a contractual idempotent-send facility.
"""

import logging
import re
import smtplib
import ssl
import time
from contextlib import ExitStack, suppress
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from email import policy
from enum import StrEnum
from uuid import UUID

import requests
from google.auth.exceptions import RefreshError, TransportError

from parishkit.config import ConfigError
from parishkit.email.base import Email, build_message
from parishkit.email.google_workspace import xoauth2_string
from parishkit.google.auth import refused_credential, refused_request_times

from .accounts.credential_errors import CredentialValidationUnavailable
from .accounts.policy_schema import normalized_email
from .automatic_mail import ask_for_no_automatic_reply
from .data_report import DataReportFailed
from .jobs.outbox_validation import mailbox, recipients
from .mail_catcher import (
    MailTransport,
    envelope,
    open_mail_catcher,
    redirected_message,
    workspace_transport,
)
from .mail_layout import email_document
from .provider_check_worker import CheckSession, OddProviderAnswer
from .readiness_delivery import _credentials
from .sender_name import apply_sender_name, clean_sender_name
from .smtp_relay import admitted_ehlo_name, leaving, open_relay
from .smtp_replies import (
    SENDING_LIMITS,
    message_refusal,
    permanent_refusal,
    relay_refused,
    sending_limit,
)
from .web.content import prepare_content, without_email_banner

LOG = logging.getLogger(__name__)


class FamilyDeliveryStatus(StrEnum):
    """Only definitive non-acceptance permits ordinary automatic retry."""

    ACCEPTED = "accepted"
    TRANSIENT = "transient"
    UNAVAILABLE = "unavailable"
    PERMANENT = "permanent"
    UNKNOWN = "delivery_unknown"
    SYSTEMIC = "systemic"


class ProviderHealth(StrEnum):
    """Connection health is independent of whether DATA acceptance is known."""

    HEALTHY = "healthy"
    UNOBSERVED = "unobserved"
    UNAVAILABLE = "unavailable"
    SYSTEMIC = "systemic"


# A batched helper (#284) replaces its SMTP connection after this long or this
# many accepted messages, and refreshes its OAuth token (valid for an hour)
# when a connection is opened within TOKEN_MARGIN of the token's expiry.
CONNECTION_SECONDS = 300
CONNECTION_MESSAGES = 50
TOKEN_MARGIN = timedelta(minutes=5)

# Send statistics (#284) follow exactly the rule that
# stewardship_family_smtp_result_v1 enforces (schema/delivery.sql), so no
# address, host name or provider prose can be kept: at most MAX_STATS keys,
# each a lowercase identifier; values are booleans, non-negative integers of
# at most 12 digits, a helper id, or one of the few closed words below for
# its key. Numeric keys stay open so a new timing needs no schema change;
# every word-valued key is closed.
_STAT_KEY = re.compile(r"[a-z][a-z0-9_]{0,39}")
_HELPER_ID = re.compile(r"h[0-9a-f]{12}")
MAX_STATS = 48
MAX_STAT_NUMBER = 999_999_999_999
STAT_WORDS = {
    "transport": frozenset({"batched", "per_message"}),
    "limit": frozenset({"daily", "rate", "message"}),
    "conn_replaced": frozenset({"cap_messages", "cap_age", "stale"}),
    "conn_end": frozenset({"non_accepted", "connect_failed", "token_failed"}),
    "helper_end": frozenset({"limit", "outage", "systemic", "unknown", "kill"}),
    "prev_helper_end": frozenset(
        {"cap_messages", "cap_age", "idle", "key_change", "exited", "close"}
    ),
}


def send_stats(value):
    """Validate one send-statistics mapping; raise ValueError otherwise."""
    if type(value) is not dict or len(value) > MAX_STATS:
        raise ValueError("Invalid send statistics.")
    for key, item in value.items():
        if type(key) is not str or not _STAT_KEY.fullmatch(key):
            raise ValueError("Invalid send statistics key.")
        if type(item) is bool or (type(item) is int and 0 <= item <= MAX_STAT_NUMBER):
            continue
        if type(item) is str and (
            item in STAT_WORDS.get(key, ())
            or (key == "helper_id" and _HELPER_ID.fullmatch(item))
        ):
            continue
        raise ValueError("Invalid send statistics value.")
    return dict(value)


# The code of a refusal that speaks of the email or its sender (#3744;
# smtp_replies.message_refusal), such as "550 5.7.1" or "554". It is stored as
# two of the numbers above, so it needs no schema change and holds no prose.
_REFUSED = re.compile(r"(5[0-9]{2})(?: 5\.([0-9]{1,3})\.([0-9]{1,3}))?")


def refusal_stats(refused):
    """A refusal's code as the two stored numbers; ``stored_refusal`` reads them.

    ``refused_status`` is 5.7.1 as 5007001, or 0 for a reply without one.
    """
    code, subject, detail = _REFUSED.fullmatch(refused).groups()
    status = 0 if subject is None else 5_000_000 + int(subject) * 1000 + int(detail)
    return {"refused_reply": int(code), "refused_status": status}


def stored_refusal(stats):
    """The refusal's code in stored statistics, or None when they hold none."""
    if type(stats) is not dict:
        return None
    code, status = stats.get("refused_reply"), stats.get("refused_status")
    if type(code) is not int or type(status) is not int:
        return None
    value = str(code)
    if status:
        value += f" {status // 1_000_000}.{status // 1000 % 1000}.{status % 1000}"
    return value if _REFUSED.fullmatch(value) else None


def usable_stats(value):
    """``value`` validated, or None (with a warning) when it is not.

    Statistics are observations, never evidence: an invalid one must never
    turn an outcome, above all an accepted one, into a rejected result.
    """
    if value is None:
        return None
    try:
        return send_stats(value)
    except (ValueError, TypeError):
        LOG.warning("Invalid mail send statistics were dropped.")
        return None


def elapsed_ms(started, ended=None):
    """Whole milliseconds between two time.monotonic() readings."""
    ended = time.monotonic() if ended is None else ended
    return max(0, round((ended - started) * 1000))


def _limit_error(error, stage=""):
    """The sending limit carried by an SMTP exception, if any."""
    if isinstance(error, smtplib.SMTPResponseException):
        return sending_limit((error.smtp_code, error.smtp_error), stage=stage)
    return None


_RESULT_HEALTH = {
    FamilyDeliveryStatus.ACCEPTED: (ProviderHealth.HEALTHY,),
    FamilyDeliveryStatus.TRANSIENT: (
        ProviderHealth.HEALTHY,
        ProviderHealth.UNOBSERVED,
        ProviderHealth.UNAVAILABLE,
    ),
    FamilyDeliveryStatus.PERMANENT: (ProviderHealth.HEALTHY, ProviderHealth.UNOBSERVED),
    FamilyDeliveryStatus.UNKNOWN: (ProviderHealth.UNAVAILABLE, ProviderHealth.SYSTEMIC),
    FamilyDeliveryStatus.UNAVAILABLE: (ProviderHealth.UNAVAILABLE,),
    FamilyDeliveryStatus.SYSTEMIC: (ProviderHealth.SYSTEMIC,),
}


@dataclass(frozen=True)
class FamilyDeliveryResult:
    """No response strings or addresses cross the private helper's output pipe.

    Refusals reference positions in the exact admitted envelope, not arbitrary
    addresses. RCPT acceptance alone is never evidence of message acceptance.
    Refusals remain useful even when DATA acceptance is uncertain.
    """

    status: FamilyDeliveryStatus
    recipient_count: int
    permanent: tuple[int, ...] = ()
    transient: tuple[int, ...] = ()
    health: ProviderHealth | None = None
    # The sending limit (smtp_replies.SENDING_LIMITS) that refused this attempt. It
    # crosses the helper's output pipe but is never stored as evidence:
    # durably the attempt is an ordinary definitive non-acceptance by a
    # healthy provider. (The optional send statistics may name it for the
    # send report; nothing that decides a retry or give-up reads them.)
    limit: str | None = None
    # Whether an address in ``transient`` was refused by a 5xx that doesn't
    # speak of it, such as a policy (#3747; smtp_replies.permanent_refusal),
    # rather than by a 4xx. Like ``limit`` it crosses the pipe and is never
    # stored: an email that is a test then fails at once.
    by_policy: bool = False
    # Send statistics (#284; see send_stats). They cross the pipe and are
    # stored beside the evidence, but they are observations about timing,
    # never part of the outcome: equal outcomes compare equal without them,
    # and invalid ones are dropped rather than rejecting the result.
    stats: dict | None = field(default=None, compare=False, repr=False)
    # The code of a definite refusal that speaks of the email or its sender
    # (#3744), such as "550 5.7.1", when no address took the email. It crosses
    # the pipe; of it only the numbers of ``refusal_stats`` are stored.
    # jobs/refused_row.py halts a send that keeps getting them.
    refused: str | None = None

    def __post_init__(self):
        """Reject malformed or contradictory outcomes at the process boundary."""
        object.__setattr__(self, "stats", usable_stats(self.stats))
        if self.limit is not None and (
            self.limit not in SENDING_LIMITS
            or self.status is not FamilyDeliveryStatus.TRANSIENT
            or self.health not in (None, ProviderHealth.HEALTHY)
            or self.permanent
            or self.transient
        ):
            raise ValueError("Invalid Family sending-limit outcome.")
        if type(self.by_policy) is not bool or (self.by_policy and not self.transient):
            raise ValueError("Invalid Family policy outcome.")
        if self.refused is not None and (
            type(self.refused) is not str
            or not _REFUSED.fullmatch(self.refused)
            or self.limit is not None
            or self.status
            not in (
                FamilyDeliveryStatus.PERMANENT,
                FamilyDeliveryStatus.TRANSIENT,
                FamilyDeliveryStatus.SYSTEMIC,
            )
            or self.health
            not in (None, ProviderHealth.HEALTHY, ProviderHealth.SYSTEMIC)
        ):
            raise ValueError("Invalid Family refusal outcome.")
        if (
            not isinstance(self.status, FamilyDeliveryStatus)
            or type(self.recipient_count) is not int
            or not 1 <= self.recipient_count <= 100
        ):
            raise ValueError("Invalid Family delivery outcome.")
        if self.health is None:
            object.__setattr__(self, "health", _RESULT_HEALTH[self.status][0])
        if (
            not isinstance(self.health, ProviderHealth)
            or self.health not in _RESULT_HEALTH[self.status]
        ):
            raise ValueError("Invalid Family provider health.")
        if self.health is ProviderHealth.UNOBSERVED and (
            self.permanent or self.transient
        ):
            raise ValueError("Unobserved provider cannot supply recipient evidence.")
        for indices in (self.permanent, self.transient):
            if (
                type(indices) is not tuple
                or any(type(index) is not int for index in indices)
                or indices != tuple(sorted(set(indices)))
                or any(not 0 <= index < self.recipient_count for index in indices)
            ):
                raise ValueError("Invalid Family recipient outcome.")
        if set(self.permanent) & set(self.transient) or (
            self.status in {FamilyDeliveryStatus.ACCEPTED, FamilyDeliveryStatus.UNKNOWN}
            and len(self.permanent) + len(self.transient) == self.recipient_count
        ):
            raise ValueError("Contradictory Family delivery outcome.")

    def payload(self):
        """The bounded wire result has no secret-bearing error or address field."""
        return {
            "status": self.status.value,
            "recipient_count": self.recipient_count,
            "permanent": list(self.permanent),
            "transient": list(self.transient),
            "health": self.health.value,
        }

    def wire_payload(self):
        """The helper's output line: the result and the hints no evidence keeps."""
        return (
            self.payload()
            | ({"limit": self.limit} if self.limit else {})
            | ({"by_policy": True} if self.by_policy else {})
            | ({"refused": self.refused} if self.refused else {})
            | ({"stats": self.stats} if self.stats is not None else {})
        )

    @classmethod
    def from_payload(cls, value, *, recipient_count, wire=False):
        """Bind a closed helper result to the parent's exact envelope size.

        ``wire`` admits the optional helper-only ``limit``, ``by_policy``,
        ``refused`` and ``stats`` keys; stored core evidence never carries them. Invalid
        statistics are dropped (see usable_stats), never a reason to reject
        the result.
        """
        keys = {"status", "recipient_count", "permanent", "transient", "health"}
        limit = stats = refused = None
        by_policy = False
        if wire and type(value) is dict:
            value = dict(value)
            by_policy = value.pop("by_policy", False)
            limit = value.pop("limit", None)
            refused = value.pop("refused", None)
            stats = value.pop("stats", None)
            if limit is not None and type(limit) is not str:
                raise ValueError("Invalid Family delivery result payload.")
        if (
            type(value) is not dict
            or set(value) != keys
            or type(value["status"]) is not str
            or type(value["health"]) is not str
            or type(value["permanent"]) is not list
            or type(value["transient"]) is not list
            or value["recipient_count"] != recipient_count
        ):
            raise ValueError("Invalid Family delivery result payload.")
        return cls(
            FamilyDeliveryStatus(value["status"]),
            value["recipient_count"],
            tuple(value["permanent"]),
            tuple(value["transient"]),
            ProviderHealth(value["health"]),
            limit,
            by_policy,
            stats,
            refused,
        )


@dataclass(frozen=True, repr=False)
class FamilyDeliveryMail:
    """Resolved private mail lives only in memory and the bounded helper pipe."""

    semantic_key: UUID
    sender: str
    reply_to: str
    recipients: tuple[str, ...]
    subject: str
    html: str
    text: str
    # The deployment's public origin, set by the dispatcher from its own
    # configuration; the only host a campaign banner (#248) may load from.
    banner_origin: str = ""

    def __post_init__(self):
        """Do not admit attachments, injected headers or noncanonical content."""
        if not isinstance(self.semantic_key, UUID):
            raise ValueError("Invalid Family delivery identity.")
        mailbox(self.sender)
        mailbox(self.reply_to)
        object.__setattr__(self, "recipients", recipients(self.recipients))
        if (
            type(self.subject) is not str
            or not self.subject.strip()
            or len(self.subject) > 254
            or any(char in self.subject for char in "\r\n\x00")
        ):
            raise ValueError("Invalid Family delivery subject.")
        # The campaign banner (#248) is the one server-built image allowed;
        # parish content may show hosted images (#346) from the same origin.
        html = without_email_banner(self.html, self.banner_origin)
        content = prepare_content(
            html, text=self.text, origin=self.banner_origin or None
        )
        if content.html != html or content.text != self.text:
            raise ValueError("Invalid Family delivery content.")

    def payload(self):
        """Serialize only for a private pipe; never persist or log this value."""
        return {
            "semantic_key": str(self.semantic_key),
            "sender": self.sender,
            "reply_to": self.reply_to,
            "recipients": list(self.recipients),
            "subject": self.subject,
            "html": self.html,
            "text": self.text,
            "banner_origin": self.banner_origin,
        }

    @classmethod
    def from_payload(cls, value):
        """Reject unknown fields and noncanonical identities at private IPC."""
        if (
            type(value) is not dict
            or set(value)
            != {
                "semantic_key",
                "sender",
                "reply_to",
                "recipients",
                "subject",
                "html",
                "text",
                "banner_origin",
            }
            or type(value["recipients"]) is not list
            or any(
                type(item) is not str
                for key, item in value.items()
                if key != "recipients"
            )
        ):
            raise ValueError("Invalid Family delivery payload.")
        key = UUID(value["semantic_key"])
        if str(key) != value["semantic_key"]:
            raise ValueError("Invalid Family delivery identity.")
        return cls(**(value | {"semantic_key": key}))

    def message(self):
        """Keep the one-Family envelope in To and reuse shared MIME construction."""
        result = build_message(
            Email(
                sender=self.sender,
                to=self.recipients,
                subject=self.subject,
                html=email_document(self.html, family=True),
                text=self.text,
            )
        )
        result["Reply-To"] = self.reply_to
        result["Message-ID"] = (
            f"<stewardship-{self.semantic_key.hex}@parishkit.invalid>"
        )
        return ask_for_no_automatic_reply(result)


def delivery_settings(value):
    """Workspace identity is closed; routed recipients come only from the mail.

    ``sender_name`` is the optional From display name (see sender_name.py);
    every other value is a normalized address.
    """
    addresses = {"delegated_email", "sender", "reply_to"}
    if type(value) is not dict or set(value) - {"sender_name"} != addresses:
        raise ValueError("Invalid Family delivery settings.")
    if any(normalized_email(value[key]) != value[key] for key in addresses):
        raise ValueError("Invalid Family delivery settings.")
    if "sender_name" in value and (
        type(value["sender_name"]) is not str
        or clean_sender_name(value["sender_name"]) != value["sender_name"]
    ):
        raise ValueError("Invalid Family delivery settings.")
    return dict(value)


def _reply(value):
    """Discard server prose; a malformed reply cannot fabricate a status code."""
    if type(value) is not tuple or len(value) != 2 or type(value[0]) is not int:
        raise ValueError("Invalid SMTP reply.")
    return value[0]


def _submit(
    smtp,
    mail,
    sender_name="",
    marks=None,
    *,
    to=None,
    redirect=None,
    before_data=None,
):
    """Preserve per-address refusals across DATA failure without resending a Family.

    Explicit MAIL/RCPT staging distinguishes pre-DATA connection loss (definitely
    unsent) from ambiguous DATA loss. Content is serialized before MAIL so MIME
    errors cannot be confused with an external side effect.

    ``to`` is the envelope ``SmtpSession`` routed (``mail_catcher.envelope``,
    #1399), one address per recipient index; ``redirect`` rewrites the
    recipient headers to match. An address repeated in ``to`` (only the
    redirect address ever is) gets one RCPT, whose answer stands for every
    index it fills. A refusal of the redirect address is a configuration
    fault (SYSTEMIC), never per-recipient evidence: it says nothing about
    the real addresses, so none of them is marked refused. So is an SMTP
    relay refusal (#2541) at MAIL, RCPT or DATA. A sending limit
    stays a limit. Without them the mail's own recipients are used.

    A permanent refusal of one RCPT is ``permanent`` evidence, which sets the
    address aside, only when it speaks of the address (#3747;
    ``permanent_refusal``). Any other is ``transient``, exactly as a 4xx:
    the Family's other addresses still get this email, and the refused one
    is tried again on the bounded schedule for addresses refused for now.

    When no address took the email, a refusal that speaks of the email or its
    sender, here or at DATA, is also named by its code (``refused``, #3744):
    the caller halts a send that gets it for one Family after another.

    ``before_data`` tells the helper's parent that the email may leave now
    (``data_report``, #4267). It runs right before ``DATA``; when it fails,
    ``DataReportFailed`` passes through and nothing is sent.
    """
    count = len(mail.recipients)
    to = mail.recipients if to is None else tuple(to)
    if len(to) != count:
        raise ValueError("The envelope differs from the mail's recipients.")
    permanent, transient, by_policy, refusals = [], [], [], []

    def result(status, health=None, refused=None):
        return FamilyDeliveryResult(
            status,
            count,
            tuple(permanent),
            tuple(transient),
            health,
            by_policy=bool(transient and by_policy),
            refused=refused,
        )

    def limited(kind):
        # The mailbox is over a Gmail limit: nothing was sent and no address
        # was refused, so no recipient evidence (or suppression) is recorded.
        return _limited_result(kind, count)

    uncertain = False
    stage = "content"
    try:
        addresses = (mail.sender, mail.reply_to, *to)
        international = any(not address.isascii() for address in addresses)
        if international and not smtp.has_extn("smtputf8"):
            # A Family's unsupported address must not halt other Families or
            # fabricate a provider refusal for an address never sent to RCPT.
            return result(
                FamilyDeliveryStatus.SYSTEMIC
                if not mail.sender.isascii() or not mail.reply_to.isascii()
                else FamilyDeliveryStatus.PERMANENT
            )
        message = redirected_message(mail.message(), redirect)
        message = apply_sender_name(message, sender_name, mail.sender).as_bytes(
            policy=(policy.SMTPUTF8 if international else policy.SMTP).clone(
                cte_type="7bit"
            )
        )
        options = ["SMTPUTF8", "BODY=8BITMIME"] if international else []
        stage = "mail"
        if marks is not None:
            marks["mail"] = time.monotonic()
        reply = smtp.mail(mail.sender, options=options)
        if kind := sending_limit(reply, stage="mail"):
            return limited(kind)
        code = _reply(reply)
        if code != 250:
            return result(_handshake_failure(code))
        stage = "rcpt"
        answered = {}
        for index, address in enumerate(to):
            if address not in answered:
                answered[address] = smtp.rcpt(address)
            reply = answered[address]
            if kind := sending_limit(reply, stage="rcpt"):
                return limited(kind)
            code = _reply(reply)
            if code in (250, 251):
                continue
            refusal = permanent_refusal(reply) if 500 <= code <= 599 else None
            if redirect is not None or refusal == "sender":
                # The redirect address was refused, not a Family's address;
                # or the SMTP relay refused to relay at all (#2541): its rule
                # is wrong, or it denies this sender (#3747), which says
                # nothing about this address. Nor about any earlier one, so
                # no recipient evidence is kept.
                permanent.clear()
                transient.clear()
                return result(FamilyDeliveryStatus.SYSTEMIC)
            if refusal == "address":
                permanent.append(index)
            elif 400 <= code <= 599:
                transient.append(index)
                if refusal == "message":
                    by_policy.append(index)
                    if named := message_refusal(reply, stage="rcpt"):
                        refusals.append(named)
            else:
                return result(FamilyDeliveryStatus.TRANSIENT)
        if len(permanent) + len(transient) == count:
            return result(
                FamilyDeliveryStatus.TRANSIENT
                if transient
                else FamilyDeliveryStatus.PERMANENT,
                refused=refusals[0] if refusals else None,
            )
        if before_data is not None:
            before_data()
        uncertain = True
        if marks is not None:
            marks["data"] = time.monotonic()
        try:
            reply = smtp.data(message)
            if kind := sending_limit(reply, stage="data"):
                return limited(kind)
            code = _reply(reply)
        except smtplib.SMTPDataError as error:
            code = error.smtp_code
            reply = (code, error.smtp_error)
            # A limit refusal of DATA is still definitive non-acceptance.
            if kind := _limit_error(error, "data"):
                return limited(kind)
            # smtplib also raises here if the preliminary DATA reply was not
            # 354. An anomalous 250 exception is not final message acceptance.
            if type(code) is not int or not 400 <= code <= 599:
                return result(FamilyDeliveryStatus.UNKNOWN, ProviderHealth.SYSTEMIC)
        if relay_refused(reply):
            # The SMTP relay refused the message at DATA (#2541), either at
            # the command or at the end of the content: definitely not
            # accepted, and its rule is wrong, as at MAIL or RCPT. That halts
            # sending and says nothing about any address.
            permanent.clear()
            transient.clear()
            return result(FamilyDeliveryStatus.SYSTEMIC)
        if type(code) is int:
            if code == 250:
                return result(FamilyDeliveryStatus.ACCEPTED)
            if 400 <= code <= 499:
                return result(FamilyDeliveryStatus.TRANSIENT)
            if 500 <= code <= 599:
                return result(
                    FamilyDeliveryStatus.PERMANENT,
                    refused=message_refusal(reply, stage="data"),
                )
        return result(FamilyDeliveryStatus.UNKNOWN, ProviderHealth.SYSTEMIC)
    except DataReportFailed:
        raise
    except Exception as error:
        if uncertain:
            fault = _connection_failure(error)
            return result(FamilyDeliveryStatus.UNKNOWN, ProviderHealth(fault.value))
        if stage in {"mail", "rcpt"}:
            return result(_connection_failure(error))
        return result(FamilyDeliveryStatus.TRANSIENT, ProviderHealth.UNOBSERVED)


def deliver_family(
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
    """Perform exactly one fixed-endpoint submission; never log private errors.

    Once DATA has a definitive response, a failing QUIT cannot overturn it.
    Authentication/configuration failures are systemic, not address refusals.
    ``profile`` is the deployment profile the request named; it selects the
    transport together with the installed document (see ``SmtpSession``).
    ``ehlo_name`` is the name the request gave for the SMTP relay's EHLO;
    ``before_data`` is the helper's report to its parent (``_submit``).
    """
    settings = delivery_settings(settings)
    if not isinstance(mail, FamilyDeliveryMail) or any(
        getattr(mail, name) != settings[name] for name in ("sender", "reply_to")
    ):
        raise ValueError("Family mail differs from its admitted context.")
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


def _deliver_validated(
    value,
    settings,
    mail,
    *,
    profile,
    smtp_factory,
    session_factory,
    redirect=None,
    ehlo_name=None,
    before_data=None,
):
    """Share SMTP effects only after a compiled mail adapter validates its contract.

    Public entry points retain their distinct typed mail restrictions. This
    internal transport cannot decide Family/digest admission or authorize retry.
    A one-message session never reuses a connection, so it never retries.
    """
    session = SmtpSession(
        value,
        settings,
        profile=profile,
        ehlo_name=ehlo_name,
        smtp_factory=smtp_factory,
        session_factory=session_factory,
        redirect=redirect,
    )
    try:
        return session.deliver(mail, before_data=before_data)
    finally:
        session.close()


class SmtpSession:
    """One authenticated relay connection reused across messages (#284).

    The batched Family helper keeps one of these for its whole life, so the
    OAuth token and the TLS/SMTP connection are paid for once, not per
    message. Each ``deliver`` is still exactly one submission with the same
    outcome rules as a one-shot helper:

    - The token is fetched when a connection is opened and refreshed there
      when it is missing or within TOKEN_MARGIN of expiry. A connection is
      replaced after CONNECTION_SECONDS (well inside a token's hour), so an
      open connection never outlives the token that authenticated it.
    - A kept connection may have been closed by Gmail while idle. Because an
      UNAVAILABLE result is only ever reported before DATA (definitely
      unsent), exactly one fresh connection is then tried for the same
      message. An uncertain DATA outcome is never retried.
    - Any result other than acceptance drops the connection, so the next
      message starts on a clean connection and SMTP transaction (a refused
      RCPT, a 421 or a broken DATA leave the old one in an unknown state).

    Every result carries send statistics (see ``deliver``): how long each
    phase took and how this message used the connection, never an address.

    The transport follows the installed document and the deployment profile
    (``mail_catcher.workspace_transport``, #476): a Google service account
    authenticates to the Workspace SMTP relay as above (``smtp_relay``,
    #2541), greeting it with ``ehlo_name`` (in LOCAL only beside a mail
    redirect, #1399); the mail-catcher document under LOCAL opens a plain,
    unauthenticated connection to ``LOCAL_SMTP_ENDPOINT`` with no token at
    all. A document the profile does not admit is a SYSTEMIC result before
    any connection is opened, so a mismatched file can never send. ``redirect``
    is the LOCAL deployment's mail redirect (#1399): every message's envelope
    goes through ``mail_catcher.envelope`` before it is sent.
    """

    def __init__(
        self,
        value,
        settings,
        *,
        profile,
        ehlo_name=None,
        smtp_factory=smtplib.SMTP_SSL,
        session_factory=CheckSession,
        clock=time.monotonic,
        redirect=None,
    ):
        """Hold the key in memory only; nothing is contacted until ``deliver``."""
        self.value = value
        self.settings = delivery_settings(settings)
        self.profile = profile
        self.ehlo_name = ehlo_name
        self.redirect = redirect
        self.smtp_factory = smtp_factory
        self.session_factory = session_factory
        self.clock = clock
        self.credentials = None
        self.connection = None
        self.smtp = None
        self.opened = 0.0
        self.sent = 0
        # When the current message began, for the relay's DATA limit.
        self.began = 0.0
        # Statistics: connections attempted so far (numbering them), messages
        # on the current connection, when it opened, and this message's stats.
        self.connections = 0
        self.used = 0
        self.opened_at = 0.0
        self.stats = {}

    def deliver(self, mail, *, before_data=None):
        """Submit one validated mail, reusing the open connection when it is fresh.

        The result carries statistics. Phase times, in milliseconds, appear
        only when the phase happened for this message: ``token_ms``,
        ``connect_ms`` (TCP, TLS and EHLO), ``auth_ms``, ``envelope_ms``
        (MAIL/RCPT) and ``data_ms``, then ``smtp_ms`` for all of it. So a
        reused connection records no setup time, and percentiles describe
        real work. ``conn_seq`` and ``conn_index`` name the connection this
        message used (or tried to open) and its place on it; ``conn_age_ms``
        is the age of a kept connection it reused. ``conn_replaced`` says
        why a connection was replaced before this message (cap_messages,
        cap_age, stale) and ``conn_end`` why it ended after it
        (non_accepted, connect_failed, token_failed). The caps in effect
        are recorded too.

        ``before_data`` is called before each ``DATA`` (``_submit``). A
        message has at most one: a fresh connection is only tried for one
        that never got that far.
        """
        started = self.began = time.monotonic()
        stats = self.stats = {
            "token_refreshed": False,
            "cap_conn_msgs": CONNECTION_MESSAGES,
            "cap_conn_s": CONNECTION_SECONDS,
        }
        if self.smtp is not None and (
            self.sent >= CONNECTION_MESSAGES
            or self.clock() - self.opened >= CONNECTION_SECONDS
        ):
            stats["conn_replaced"] = (
                "cap_messages" if self.sent >= CONNECTION_MESSAGES else "cap_age"
            )
            self.drop()
        reused = self.smtp is not None
        if reused:
            stats["conn_age_ms"] = elapsed_ms(self.opened_at, started)
        result = self._attempt(mail, before_data)
        if reused and result.status is FamilyDeliveryStatus.UNAVAILABLE:
            # Nothing was sent on the stale connection; try a fresh one once.
            # The retry's connection is new: forget the old one's age, number
            # and index, so they cannot describe the retry.
            stats["conn_replaced"] = "stale"
            reused = False
            for key in ("conn_age_ms", "conn_seq", "conn_index"):
                stats.pop(key, None)
            self.drop()
            result = self._attempt(mail, before_data)
        stats["conn_reused"] = reused
        if result.status is FamilyDeliveryStatus.ACCEPTED:
            self.sent += 1
        else:
            if self.smtp is not None:
                stats["conn_end"] = "non_accepted"
            elif "conn_seq" not in stats:
                stats["conn_end"] = "token_failed"
            elif "conn_index" not in stats:
                stats["conn_end"] = "connect_failed"
            self.drop()
        if result.limit is not None:
            # The database takes only the words of STAT_WORDS.
            one = result.limit == "recipient"
            stats["limit"] = "message" if one else result.limit
        stats["smtp_ms"] = elapsed_ms(started)
        try:
            return replace(result, stats=stats)
        except Exception:
            # Statistics never change or reject an outcome.
            return result

    def _add(self, key, milliseconds):
        """Add ``milliseconds`` to this message's ``key`` phase time."""
        self.stats[key] = self.stats.get(key, 0) + milliseconds

    def _attempt(self, mail, before_data):
        """Route the envelope, open a connection when none is kept, then send.

        The transport and the envelope are settled before anything is
        contacted (``mail_catcher.workspace_transport`` and ``envelope``):
        a document that does not match the profile, a redirect outside LOCAL
        or a LOCAL transport beyond the mail catcher without a redirect is a
        SYSTEMIC result, definitively unsent, with no connection opened.
        """
        try:
            transport = workspace_transport(
                self.value, self.profile, redirect=self.redirect
            )
            to = envelope(
                mail.recipients,
                profile=self.profile,
                transport=transport,
                redirect=self.redirect,
            )
        except ConfigError:
            return FamilyDeliveryResult(
                FamilyDeliveryStatus.SYSTEMIC, len(mail.recipients)
            )
        if self.smtp is None:
            failure = self._connect(len(mail.recipients), transport)
            if failure is not None:
                return failure
        self.used += 1
        self.stats["conn_seq"] = self.connections
        self.stats["conn_index"] = self.used
        marks = {}
        try:
            return _submit(
                self.smtp,
                mail,
                self.settings.get("sender_name", ""),
                marks,
                to=to,
                redirect=self.redirect,
                before_data=before_data,
            )
        finally:
            # MAIL/RCPT run until DATA starts (or the transaction ends).
            ended = time.monotonic()
            if "mail" in marks:
                self._add(
                    "envelope_ms", elapsed_ms(marks["mail"], marks.get("data", ended))
                )
            if "data" in marks:
                self._add("data_ms", elapsed_ms(marks["data"], ended))

    def _token(self, count):
        """Keep a live token, or return the definitely-unsent result of failing.

        Only an answer that names a fault of the key or its permissions
        (``refused_credential``) or a malformed key file is SYSTEMIC. Any other
        odd answer is Google being away for a moment, so UNAVAILABLE (#4105);
        three in a row raise the outage's alert. No SMTP command has been sent
        yet, so the email is certainly unsent.
        A request refused for its times is UNAVAILABLE too (#4066): this
        server's clock is wrong, not the key, and sending goes on by itself
        once it is right. The statistic ``clock_refused`` says so to the
        parent, which logs it; the outage's own alert tells the Administrators.
        """
        if self.credentials is not None and not _expiring(self.credentials):
            return None
        self.credentials = None
        self.stats["token_refreshed"] = True
        started = time.monotonic()
        try:
            return self._exchange_token(count)
        finally:
            self._add("token_ms", elapsed_ms(started))

    def _exchange_token(self, count):
        """Fetch a new token; map a failure as ``_token`` describes."""
        try:
            with self.session_factory() as session:
                self.credentials = _credentials(self.value, self.settings, session)
            return None
        except (ssl.SSLError, requests.exceptions.SSLError) as error:
            return FamilyDeliveryResult(_tls_failure(error), count)
        except (
            OSError,
            requests.RequestException,
            TransportError,
            CredentialValidationUnavailable,
            OddProviderAnswer,
        ):
            return FamilyDeliveryResult(FamilyDeliveryStatus.UNAVAILABLE, count)
        except RefreshError as error:
            if refused_request_times(error):
                self.stats["clock_refused"] = True
            return FamilyDeliveryResult(
                FamilyDeliveryStatus.SYSTEMIC
                if refused_credential(error)
                else FamilyDeliveryStatus.UNAVAILABLE,
                count,
            )
        except Exception:
            # A key file that can't be read or a defect here, never an answer:
            # ``require_token_answer`` and ``CheckSession`` name those.
            return FamilyDeliveryResult(FamilyDeliveryStatus.SYSTEMIC, count)

    def _connect(self, count, transport):
        """Open and authenticate one connection, or return why it failed.

        A limit reply ("421 4.7.0 ... (EHLO)", "454 4.7.0" to AUTH, or a
        rate-limited greeting raised by the factory) is a sending limit, not
        an outage. The failed connection is closed; a failing QUIT is ignored.
        The mail-catcher transport (LOCAL only) has no token and no AUTH.
        ``transport`` is the one ``_attempt`` admitted for the document.
        """
        if transport is MailTransport.GMAIL:
            try:
                # A request without a usable relay greeting is a fault in
                # this deployment, found before any token is fetched.
                admitted_ehlo_name(self.ehlo_name)
            except ValueError:
                return FamilyDeliveryResult(FamilyDeliveryStatus.SYSTEMIC, count)
            failure = self._token(count)
            if failure is not None:
                return failure
        self.connections += 1
        self.used = 0
        self.stats["conn_seq"] = self.connections
        stack = ExitStack()
        # The phase under way, so a failure is charged to the right one.
        phase, started = "connect_ms", time.monotonic()
        try:
            if transport is MailTransport.MAIL_CATCHER:
                smtp = stack.enter_context(open_mail_catcher())
            else:
                smtp = stack.enter_context(
                    open_relay(
                        self.smtp_factory, self.ehlo_name, began=lambda: self.began
                    )
                )
            failure = _handshake("ehlo", smtp.ehlo(), 250, count)
            self._add(phase, elapsed_ms(started))
            phase = None
            if failure is None and transport is MailTransport.GMAIL:
                phase, started = "auth_ms", time.monotonic()
                reply = smtp.docmd(
                    "AUTH",
                    "XOAUTH2 "
                    + xoauth2_string(
                        self.settings["delegated_email"], self.credentials.token
                    ),
                )
                failure = _handshake("auth", reply, 235, count)
                self._add(phase, elapsed_ms(started))
                phase = None
            if failure is None:
                self.connection, self.smtp = stack, smtp
                self.opened, self.sent = self.clock(), 0
                self.opened_at = time.monotonic()
                return None
        except Exception as error:
            if phase is not None:
                self._add(phase, elapsed_ms(started))
            kind = _limit_error(error)
            failure = (
                _limited_result(kind, count)
                if kind
                else FamilyDeliveryResult(_connection_failure(error), count)
            )
        _close(stack)
        return failure

    def drop(self):
        """Close the kept connection (QUIT when possible); keep the token."""
        connection, smtp = self.connection, self.smtp
        self.connection = self.smtp = None
        if connection is not None:
            leaving(smtp)
            _close(connection)

    def close(self):
        """End the session: close the connection and forget the key and token."""
        self.drop()
        self.credentials = None
        self.value = None


def _handshake(stage, reply, expected, count):
    """None when an EHLO/AUTH reply is the expected code, else its failure."""
    if kind := sending_limit(reply, stage=stage):
        return _limited_result(kind, count)
    code = _reply(reply)
    if code != expected:
        return FamilyDeliveryResult(_handshake_failure(code), count)
    return None


def _close(stack):
    """Close one connection; once a result is known a QUIT failure cannot change it."""
    with suppress(Exception):
        stack.close()


def _expiring(credentials):
    """Whether a token is missing an expiry or within TOKEN_MARGIN of it."""
    expiry = getattr(credentials, "expiry", None)
    if not isinstance(expiry, datetime):
        return True
    now = datetime.now(UTC)
    if expiry.tzinfo is None:
        # google-auth keeps naive UTC expiries.
        now = now.replace(tzinfo=None)
    return expiry - now <= TOKEN_MARGIN


def _limited_result(kind, count):
    """Nothing was sent and no address was refused: a clean, healthy deferral."""
    return FamilyDeliveryResult(
        FamilyDeliveryStatus.TRANSIENT, count, health=ProviderHealth.HEALTHY, limit=kind
    )


def _handshake_failure(code):
    """Temporary server replies before DATA are safe to retry, not global halts."""
    return (
        FamilyDeliveryStatus.UNAVAILABLE
        if 400 <= code <= 499
        else FamilyDeliveryStatus.SYSTEMIC
    )


def _connection_failure(error):
    """Separate temporary shared outages from deterministic TLS/protocol faults."""
    if isinstance(error, ssl.SSLError):
        return _tls_failure(error)
    if isinstance(error, smtplib.SMTPResponseException):
        return (
            _handshake_failure(error.smtp_code)
            if type(error.smtp_code) is int
            else FamilyDeliveryStatus.SYSTEMIC
        )
    if isinstance(error, (smtplib.SMTPServerDisconnected, OSError)):
        return FamilyDeliveryStatus.UNAVAILABLE
    return FamilyDeliveryStatus.SYSTEMIC


def _tls_failure(error):
    """Inspect bounded typed exception causes, never provider response text.

    Requests wraps urllib3 errors, whose reason/args retain the original SSL
    exception. An EOF/closed/syscall interruption is temporary; certificate or
    unclassified TLS protocol faults remain systemic. Cycles are harmless.
    """
    pending, seen, temporary = [error], set(), False
    for _ in range(32):
        if not pending:
            break
        current = pending.pop()
        if not isinstance(current, BaseException) or id(current) in seen:
            continue
        seen.add(id(current))
        if isinstance(current, ssl.SSLCertVerificationError):
            return FamilyDeliveryStatus.SYSTEMIC
        if isinstance(
            current, (ssl.SSLEOFError, ssl.SSLZeroReturnError, ssl.SSLSyscallError)
        ):
            temporary = True
        pending.extend(current.args[:8])
        pending.extend(
            (current.__cause__, current.__context__, getattr(current, "reason", None))
        )
    return (
        FamilyDeliveryStatus.UNAVAILABLE if temporary else FamilyDeliveryStatus.SYSTEMIC
    )
