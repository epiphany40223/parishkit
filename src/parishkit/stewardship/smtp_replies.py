"""What the mail provider's SMTP replies mean: the one place that reads them.

Every reading of a reply's enhanced status code (RFC 3463) or wording is here,
so a new one is added beside the others and to the one table of examples in
``tests/stewardship/test_smtp_replies.py``:

- ``sending_limit``: a limit, which holds mail and blames nothing;
- ``relay_refused``: the relay will not relay for this server or sender;
- ``permanent_refusal``: what a 5xx in answer to a recipient's address
  speaks of (#3747);
- ``message_refusal``: the code of a 5xx that refuses the email or its
  sender, which halts a send when it keeps coming (#3744).

The codes decide. Wording is read only where the provider shares one code
between two meanings, or gives no code. A reply can be anything, so a
malformed one is read, never raised on. Nothing from a reply is kept or
logged but the code ``message_refusal`` returns. This module imports no Django
and reads no configuration, so the environment-free helper processes can use
it.
"""

import re

# Only this much of a reply is read.
_MAX_BYTES = 1024

# Gmail's own sending limits for the whole sending mailbox, recognized only by
# the RFC 3463 enhanced status code that starts a reply line, never by one
# later in the text: a limit holds all mail. "5.4.5" is the daily user sending
# limit (despite its 5xx code it clears as the rolling day moves on). "421
# 4.7.x" is Gmail closing the connection for a sending-rate limit, and "454
# 4.7.x" in reply to AUTH is its login-rate limit. A "421 4.7.x" answering DATA
# is still a rate limit (421 closes the session; a content or size refusal
# would be 5.7.x or 552), but it is reported as "message": that message waits
# like any limit refusal without pausing all other mail, so one message Gmail
# keeps refusing cannot hold up the queue at every retry. Other 4.7.x replies
# (for example to one RCPT) stay ordinary per-message or per-address temporary
# refusals.
#
# Any other 421 (the session is closing) and any 4.3.x or 4.4.x (a mail
# system or network condition, such as "451 4.3.0 Temporary System Problem")
# in reply to RCPT or DATA is the provider's temporary trouble, not the
# message's: it is a "message" limit too, so a partial Google incident cannot
# spend the attempt budget of every queued invitation. (At MAIL such replies
# are already a shared outage; see family_delivery._handshake_failure.)
_DAILY_LIMIT = re.compile(rb"(?m)^[ \t]*5\.4\.5(?=\s|$)")
_RATE_LIMIT = re.compile(rb"(?m)^[ \t]*4\.7\.[0-9]{1,3}(?=\s|$)")
_PROVIDER_TROUBLE = re.compile(rb"(?m)^[ \t]*4\.[34]\.[0-9]{1,3}(?=\s|$)")
# Gmail answers AUTH with "454 4.7.0 Cannot authenticate due to a temporary
# system problem" when its own login service is failing, and with "454 4.7.0
# Too many login attempts" at its login-rate limit. Both carry 4.7.0, so only
# this documented wording tells them apart (#382). The first is a shared
# outage, not a healthy rate limit: it must count toward the outage streak
# that pauses sending and raises mail_provider_failed. The SMTP relay
# (#2541) words its sign-in outage "454 4.7.0 Cannot sign in due to a
# temporary problem or too many sign-in attempts" (Google's "SMTP relay
# service error messages" page). It names the attempt limit too. The
# batched Family transport signs in once per connection, but the per-message
# fallback and the other mail helpers sign in for every email, so a genuine
# attempt-limit reply also pauses sending and raises the outage alert. That
# is the safe side: nothing is lost or sent twice, and sending resumes once
# the probe passes. If Google ever rewords either, the reply falls back to
# being read as the login-rate limit, as before.
_AUTH_TROUBLE = re.compile(
    rb"(?i)temporary system problem|cannot sign in due to a temporary problem"
)
# The relay's daily limit for the whole organization is "550 5.7.1 Daily SMTP
# relay sending limit exceeded for this customer", and 5.7.1 also carries
# spam and policy refusals, so only this documented wording tells it apart
# (#3747). It is the same kind of limit as the user's own 5.4.5.
_CUSTOMER_LIMIT = re.compile(rb"(?i)daily smtp relay (?:sending )?limit exceeded")
# The organization's other limit is on its peak rate: "450 4.2.1 Peak SMTP
# relay limit exceeded for customer. This is a temporary error." 4.2.1 is
# also one throttled mailbox, but this defers all of the organization's mail.
_CUSTOMER_PEAK = re.compile(rb"(?i)peak smtp relay (?:sending )?limit exceeded")
# Google calls itself rate limiting an email under several codes, one of them
# permanent-looking: "550 5.7.1 This email has been rate limited", and "451
# 4.7.23" and "451 4.7.24 ... has been temporarily rate limited" beside the 421
# ones above (its "Gmail SMTP errors and codes" page, read 2026-12-28). 5.7.1 is
# also spam and policy, so the wording tells (#4093). Its neighbour "550 5.7.28
# There is an unusual rate of unsolicited email ... has been blocked" is not
# one: that is a block, which waiting may not lift, so it still counts as a
# refusal.
_RATE_LIMITED = re.compile(rb"(?i)\brate[- ]limited\b")
# "message" holds one email, but may speak of the sender: the same for several
# Families in a row holds all mail (DeliveryCircuit.note_limit). "recipient" is
# one mailbox's own limit, and never does.
SENDING_LIMITS = frozenset({"daily", "rate", "message", "recipient"})

# Google's relay refusals for a sender, address or domain it is not set up
# to relay for (Google's "SMTP relay service error messages" page). They
# answer MAIL or RCPT, but say nothing about the recipient: the relay rule
# is wrong (not turned on, this server's IP not listed, the sender not a
# registered user, or a change not applied yet).
_RELAY_REFUSAL = re.compile(rb"(?i)mail relay denied|invalid credentials for relay")
# "550 5.7.0 Email sending denied" is the relay refusing this sender, with
# the code it also uses for blocked content.
_SENDING_DENIED = re.compile(rb"(?i)\be?mail sending denied")

_CODE = rb"[245]\.[0-9]{1,3}\.[0-9]{1,3}"
# An enhanced status code where RFC 2034 puts it: at the start of a reply
# line. A "#" before it or punctuation after it is tolerated, but not a longer
# dotted number, such as an IP address.
_STATUS_CODE = re.compile(rb"(?m)^[ \t]*#?(" + _CODE + rb")(?!\.?[0-9])")
# A code anywhere, for a reply in which no line starts with one, such as
# "550 Rejected: [5.7.1] policy".
_LATER_CODE = re.compile(rb"(?<![0-9.])(" + _CODE + rb")(?!\.?[0-9])")
# Where a long reply was folded: the new line may repeat the enhanced code.
_FOLD = re.compile(rb"\s*\n[ \t]*(?:" + _CODE + rb"(?=\s))?\s*")

# The IANA registry's codes for a destination address or mailbox that cannot
# be used: unknown, malformed, ambiguous, moved, null MX, disabled, full or a
# broken list. Not here, though in the same two groups: 5.1.7 and 5.1.8 (the
# sender's address), 5.1.5 and 5.1.9 (the address is valid) and 5.2.3 (this
# message is too long for the mailbox).
_ADDRESS_CODES = frozenset(
    b"5.1.1 5.1.2 5.1.3 5.1.4 5.1.6 5.1.10 5.2.1 5.2.2 5.2.4".split()
)
# Codes that say too little: "other" address or mailbox status (5.1.0 is also
# "Sender rejected"), no answer from the host (5.4.1) and "other" protocol
# status (5.5.0). Microsoft gives the last two for an unknown recipient. They
# count as the address's only with words that say so.
_VAGUE_CODES = frozenset(b"5.1.0 5.2.0 5.4.1 5.5.0".split())
_UNKNOWN_RECIPIENT = re.compile(
    rb"(?i)\brecipient(?: address(?:es)?)? "
    rb"(?:rejected(?! (?:the|this|your)\b)|unknown|not found)"
    rb"|\b(?:no such|unknown) (?:user|recipient|mailbox)"
    rb"|\b(?:user|mailbox) (?:unknown|unavailable|not found)"
)
# The replies that RFC 5321 (4.2.3) gives the address, when no enhanced code
# says more: 550 mailbox unavailable, 551 user not local and 553 mailbox name
# not allowed. 552 is not one: it is "exceeded storage allocation", for a full
# mailbox but also for the size of this message (4.5.3.1.9), and RFC 821 had it
# for too many recipients, which 4.5.3.1.10 says to take as temporary. The
# others are about the transaction (554), the command (500 to 504) or signing
# in (530, 535).
_ADDRESS_REPLIES = frozenset({550, 551, 553})
# RFC 5321 also gives 550 to a "command rejected for policy reasons". These
# words show it. They are read only when no line starts with a code.
_POLICY_WORDS = re.compile(
    rb"(?i)\bspam|unsolicited|\bpolic(?:y|ies)\b|\bblock(?:ed|list)|\bblack ?list"
    rb"|reputation|\b(?:spf|dkim|dmarc)\b|authenticat|prohibit|\btoo many\b"
    rb"|limit(?:ed| exceeded)\b|\brelay(?:ing)? (?:access )?(?:denied|not permitted)"
)
# Google sends 5.2.1 both for an inactive account and for "The user you are
# trying to contact is receiving email at a rate that prevents additional
# messages from being delivered", which is a good address. 450 4.2.1 has the
# same words. At RCPT only that address waits, and the Family's others get the
# email. In answer to the data, or with a 421, which closes the connection, it is
# the whole email that Google didn't take, so there it is a limit, "recipient"
# (#4093).
_BUSY_MAILBOX = re.compile(rb"(?i)receiving e?mail (?:at a rate|too quickly)")
# Codes about the recipient: the address (5.1.x, but not 5.1.7 and 5.1.8, the
# sender's), the mailbox (5.2.x) and the way to its server (5.4.x). 5.2.3 is
# among them: RFC 3463 gives it to a mailbox whose own limit on an email's
# length is below the system's. An email too long for the system is 5.3.4,
# which Google sends and which counts (#3791).
_RECIPIENT_CODE = re.compile(rb"5\.(?:1\.(?![78]$)|2\.|4\.)")


def _parts(reply):
    """One reply's ``(code, text, prose)``, or None when it is no reply.

    ``text`` is its bounded bytes, empty when it has none. ``prose`` is the
    same with folded lines joined, so that a phrase broken over two lines is
    still found.
    """
    if type(reply) is not tuple or len(reply) != 2 or type(reply[0]) is not int:
        return None
    code, text = reply
    if isinstance(text, str):
        text = text.encode("utf-8", "replace")
    text = text[:_MAX_BYTES] if isinstance(text, bytes) else b""
    return code, text, _FOLD.sub(b" ", text)


def sending_limit(reply, *, stage=""):
    """The limit one ``(code, message)`` reply names (SENDING_LIMITS), or None.

    ``stage`` is the SMTP command answered ("auth" admits the login-rate
    limit; "data" makes a rate limit "message"; "rcpt" and "data" admit
    provider trouble as "message"). Only the enhanced status code at the
    start of a reply line is inspected, except where Google shares one code.
    Then the text is read: a 454 to AUTH for the sign-in outage wording
    (_AUTH_TROUBLE), a 5xx for the organization's daily limit
    (_CUSTOMER_LIMIT), a 4xx for its peak limit (_CUSTOMER_PEAK), and either
    for "rate limited" (_RATE_LIMITED) and for a mailbox receiving too much
    (_BUSY_MAILBOX). "Rate limited" may be about this email alone, so at RCPT
    and DATA it is "message", except a 421 4.7.x to RCPT, which is "rate" as
    ever, and not beside a code that says the address is bad.
    """
    parts = _parts(reply)
    if parts is None:
        return None
    code, text, prose = parts
    if 500 <= code <= 599 and (
        _DAILY_LIMIT.search(text) or _CUSTOMER_LIMIT.search(prose)
    ):
        return "daily"
    if 400 <= code <= 499 and _CUSTOMER_PEAK.search(prose):
        return "rate"
    named = stage in {"rcpt", "data"}
    if named and 400 <= code <= 599 and _BUSY_MAILBOX.search(prose):
        return "recipient" if stage == "data" or code == 421 else None
    rate = code == 421 or (
        code == 454 and stage == "auth" and not _AUTH_TROUBLE.search(prose)
    )
    if rate and _RATE_LIMIT.search(text):
        return "message" if stage == "data" else "rate"
    if (
        400 <= code <= 599
        and _RATE_LIMITED.search(prose)
        and _ADDRESS_CODES.isdisjoint(_STATUS_CODE.findall(text))
    ):
        return "message" if named else "rate"
    if named and (
        code == 421 or (400 <= code <= 499 and _PROVIDER_TROUBLE.search(text))
    ):
        return "message"
    return None


def relay_refused(reply):
    """Whether one ``(code, text)`` reply is a relay refusal (see _RELAY_REFUSAL).

    Only a permanent (5xx) reply counts.
    """
    parts = _parts(reply)
    return (
        parts is not None
        and 500 <= parts[0] <= 599
        and bool(_RELAY_REFUSAL.search(parts[2]))
    )


def permanent_refusal(reply):
    """What a 5xx reply to RCPT speaks of (#3747): one closed word.

    - "limit": a sending limit (``sending_limit`` names which). It holds mail.
    - "sender": the relay will not send for this server or sender. Every other
      email would meet the same, so it halts sending.
    - "address": the address or its mailbox cannot be used. Only this sets
      the address aside, so it takes a code that says so, a vague code with
      words that say so, or a 550, 551 or 553 with no code and no word of
      spam or a policy.
    - "message": anything else, such as a policy (5.7.x), the system or the
      protocol. It says nothing sure about the address, and it may be one
      recipient's own domain speaking, so it neither sets the address aside
      nor halts: the address is refused for now.

    A code later in the text is read only when no line starts with one. Codes
    that disagree count as "message", the choice that loses nothing.
    """
    parts = _parts(reply)
    if parts is None:
        return "message"
    code, text, prose = parts
    if sending_limit(reply, stage="rcpt"):
        return "limit"
    if relay_refused(reply) or _SENDING_DENIED.search(prose):
        return "sender"
    if _BUSY_MAILBOX.search(prose):
        return "message"
    codes = set(_STATUS_CODE.findall(text))
    policy = _POLICY_WORDS.search(prose)
    if not codes:
        if policy:
            return "message"
        codes = set(_LATER_CODE.findall(text))
        if not codes:
            return "address" if code in _ADDRESS_REPLIES else "message"
    if codes <= _ADDRESS_CODES:
        return "address"
    if (
        codes <= _ADDRESS_CODES | _VAGUE_CODES
        and _UNKNOWN_RECIPIENT.search(prose)
        and not policy
    ):
        return "address"
    return "message"


def message_refusal(reply, *, stage):
    """The code of a 5xx that refuses the email or its sender, or None (#3744).

    The code is what is kept of the reply: "550 5.7.1", or "550" when it has
    no enhanced code. ``stage`` is "rcpt" or "data". Such refusals, coming
    for one Family after another, halt a send, so a reply that may speak of
    this one recipient is left out: any code about the address, the mailbox
    or the way there, words for an unknown recipient or a busy mailbox, and
    at RCPT a plain 550, 551, 552 or 553 with no word of spam or a policy.
    So are a limit and a relay refusal, which stop sending in their own way.
    """
    parts = _parts(reply)
    if parts is None or not 500 <= parts[0] <= 599:
        return None
    code, text, prose = parts
    if (
        sending_limit(reply, stage=stage)
        or relay_refused(reply)
        or _BUSY_MAILBOX.search(prose)
    ):
        return None
    policy = _POLICY_WORDS.search(prose)
    if _UNKNOWN_RECIPIENT.search(prose) and not policy:
        return None
    codes = _STATUS_CODE.findall(text) or _LATER_CODE.findall(text)
    if any(_RECIPIENT_CODE.match(item) or not item.startswith(b"5.") for item in codes):
        return None
    if codes:
        return f"{code} {codes[0].decode('ascii')}"
    if stage == "rcpt" and not policy and code in _ADDRESS_REPLIES | {552}:
        return None
    return str(code)
