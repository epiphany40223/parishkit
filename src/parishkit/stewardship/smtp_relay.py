"""The one outgoing mail endpoint: Google Workspace's SMTP relay service (#2541).

Every Stewardship connection that reaches Google for mail opens here: Family
mail and every other kind of email, readiness samples, the mailbox check and
the ``smoke`` command. There is no other path; ``smtp.gmail.com`` is never
used (the shared ``parishkit.email.google_workspace`` provider keeps it as
its default for other tools). Sign-in stays ``AUTH XOAUTH2`` as the
delegated mailbox, done by each caller exactly as before.

This module imports no Django and reads no configuration, so the
environment-free helper processes can use it. The EHLO name a helper sends
arrives in its request from the parent, which records it from the
deployment's public origin (``ehlo_name``; ``deployment.recorded_ehlo_name``).
"""

import re
import ssl
from urllib.parse import urlsplit

RELAY_HOST = "smtp-relay.gmail.com"
# Implicit TLS. On 2026-12-02 an EHLO-only probe (no AUTH, no MAIL) found the
# relay answering on 465 with the same AUTH list, XOAUTH2 included, that it
# advertises on 587 after STARTTLS, so the existing SMTP_SSL transport needs
# no STARTTLS step. Its EHLO also advertised LIMITS RCPTMAX=100.
RELAY_PORT = 465
CONNECT_SECONDS = 10
# The relay takes at most this many recipients in one SMTP transaction.
# Every message is its own transaction, and outbox_validation.recipients
# admits no message with more, so no transaction can pass it.
MAX_RECIPIENTS = 100
# What a deployment whose public origin has no DNS name of its own (the
# loopback origins of the local, development and test profiles) says in
# EHLO. Google asks for a unique name and never ``localhost``; ``.invalid``
# can never belong to anyone (RFC 2606).
FALLBACK_EHLO_NAME = "stewardship.parishkit.invalid"
# A lowercase DNS name with at least two labels whose last label starts
# with a letter, so neither ``localhost`` nor an IP address can match.
_EHLO_NAME = re.compile(
    r"(?=.{1,253}\Z)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+"
    r"[a-z](?:[a-z0-9-]{0,61}[a-z0-9])?"
)
# Google's relay refusals for a sender, address or domain it is not set up
# to relay for (Google's "SMTP relay service error messages" page). They
# answer MAIL or RCPT, but say nothing about the recipient: the relay rule
# is wrong (not turned on, this server's IP not listed, the sender not a
# registered user, or a change not applied yet).
_RELAY_REFUSAL = re.compile(rb"(?i)mail relay denied|invalid credentials for relay")


def ehlo_name(public_origin):
    """The EHLO name for a deployment: its public origin's host, lowercased.

    A fully qualified origin's trailing dot (``example.org.``) is dropped
    first. An origin whose host is not then a DNS name of two or more labels
    (a loopback name such as ``localhost``, an IP address, or a single-label
    name) gives ``FALLBACK_EHLO_NAME`` instead, so no deployment ever greets
    the relay as ``localhost``.
    """
    try:
        host = (urlsplit(public_origin).hostname or "").lower().rstrip(".")
    except (ValueError, TypeError, AttributeError):
        host = ""
    return host if _EHLO_NAME.fullmatch(host) else FALLBACK_EHLO_NAME


def admitted_ehlo_name(value):
    """``value`` when it is a usable EHLO name, else ValueError.

    Helpers check the name their request carries before any connection, so
    a malformed one can never reach the relay.
    """
    if type(value) is not str or not _EHLO_NAME.fullmatch(value):
        raise ValueError("Invalid mail EHLO name.")
    return value


def open_relay(smtp_factory, name):
    """Open one implicit-TLS connection to the relay that greets as ``name``.

    ``smtp_factory`` is ``smtplib.SMTP_SSL`` in service and a fake in tests.
    smtplib's ``ehlo()`` then sends ``name`` (its ``local_hostname``).
    """
    return smtp_factory(
        RELAY_HOST,
        RELAY_PORT,
        timeout=CONNECT_SECONDS,
        context=ssl.create_default_context(),
        local_hostname=admitted_ehlo_name(name),
    )


def relay_refused(reply):
    """Whether one ``(code, text)`` reply is a relay refusal (see _RELAY_REFUSAL).

    Only a permanent (5xx) reply counts, and nothing from it is kept.
    """
    if type(reply) is not tuple or len(reply) != 2 or type(reply[0]) is not int:
        return False
    code, text = reply
    if isinstance(text, str):
        text = text.encode("utf-8", "replace")
    return (
        500 <= code <= 599
        and isinstance(text, bytes)
        and bool(_RELAY_REFUSAL.search(text[:1024]))
    )
