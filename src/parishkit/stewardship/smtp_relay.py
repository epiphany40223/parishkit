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
from functools import partial
from time import monotonic
from urllib.parse import urlsplit

RELAY_HOST = "smtp-relay.gmail.com"
# Implicit TLS. On 2026-12-02 an EHLO-only probe (no AUTH, no MAIL) found the
# relay answering on 465 with the same AUTH list, XOAUTH2 included, that it
# advertises on 587 after STARTTLS, so the existing SMTP_SSL transport needs
# no STARTTLS step. Its EHLO also advertised LIMITS RCPTMAX=100.
RELAY_PORT = 465
# The limit of each wait before DATA: the TCP connect to one address, TLS, the
# greeting and every answer. Until then nothing was sent, so
# giving up early is safe, and a dead kept connection is noticed in time to
# send the message on a fresh one.
CONNECT_SECONDS = 10
# The limit of each read and write while DATA is answered (#4049). By then the
# relay may have taken the email, and giving up makes a delivered one "Not
# sure it arrived". It is not RFC 5321's ten minutes, because a helper is
# killed after 30 seconds.
ANSWER_SECONDS = 20
# A message's helper should end by itself this long after it began: a killed
# one loses which addresses were refused. So each limit in DATA is what is left
# of this, but never less than CONNECT_SECONDS. The shortest time a message is
# launched with (family_mail_bulk.MIN_LAUNCH_SECONDS) is three seconds more, for
# starting the helper and for QUIT.
EXCHANGE_SECONDS = 22
# The limit of QUIT once the result is known (``leaving``).
QUIT_SECONDS = 2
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


def open_relay(smtp_factory, name, *, began=None):
    """Open one implicit-TLS connection to the relay that greets as ``name``.

    ``smtp_factory`` is ``smtplib.SMTP_SSL`` in service and a fake in tests.
    smtplib's ``ehlo()`` then sends ``name`` (its ``local_hostname``).

    The connection keeps CONNECT_SECONDS except while DATA is answered (see
    ``_data``). ``began`` returns when the current message's work began
    (``time.monotonic``), if that was before this connection opened or the
    connection is kept for several messages.
    """
    opened = monotonic()
    smtp = smtp_factory(
        RELAY_HOST,
        RELAY_PORT,
        timeout=CONNECT_SECONDS,
        context=ssl.create_default_context(),
        local_hostname=admitted_ehlo_name(name),
    )
    # On the instance, so that smtplib's own send_message() uses it too.
    smtp.data = partial(_data, smtp, began or (lambda: opened))
    return smtp


def _data(smtp, began, message):
    """smtplib's ``data()``, waiting longer for the relay's answers (#4049).

    It waits for the relay to take the command, then the message, so the limit
    is worked out again around each answer: before it for the wait itself, and
    after it for writing the message. ``data()`` calls ``getreply`` on the
    instance, which is all this needs of smtplib's own code.

    A socket's limit holds for each read, not for the exchange: a relay that
    answers in drips can take longer, and then the helper's parent ends it.
    """

    def allow():
        """Give the next wait what is left of the exchange."""
        left = EXCHANGE_SECONDS - (monotonic() - began())
        _limit(smtp, max(CONNECT_SECONDS, min(ANSWER_SECONDS, left)))

    def getreply():
        """One answer, with a fresh limit before and after it."""
        allow()
        reply = type(smtp).getreply(smtp)
        allow()
        return reply

    smtp.getreply = getreply
    try:
        return type(smtp).data(smtp, message)
    finally:
        del smtp.getreply
        _limit(smtp, CONNECT_SECONDS)


def leaving(smtp):
    """Shorten the limit for the QUIT that follows: its answer decides nothing.

    A one-message helper reports its result only after QUIT, so a silent relay
    must not hold back a known "accepted" until the helper is killed.
    """
    _limit(smtp, QUIT_SECONDS)


def _limit(smtp, seconds):
    """Set the open socket's limit; smtplib drops a lost connection's socket."""
    sock = getattr(smtp, "sock", None)
    if sock is not None:
        sock.settimeout(seconds)
