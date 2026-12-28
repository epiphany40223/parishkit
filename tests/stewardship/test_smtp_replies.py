"""The one table of what the mail provider's SMTP replies mean (#3747).

A reply that turns up, or a new reading of one, is a row here first. What a
send then does with each meaning is tested beside the send, over the same rows
(test_family_delivery.py).
"""

import pytest

from parishkit.stewardship.family_delivery import refusal_stats, stored_refusal
from parishkit.stewardship.smtp_replies import (
    message_refusal,
    permanent_refusal,
    relay_refused,
    sending_limit,
)

# Real Gmail replies (prose as Gmail sends it) for its sending limits.
DAILY = (
    550,
    b"5.4.5 Daily user sending limit exceeded. For more information on"
    b" Gmail sending limits go to https://support.google.com/a/answer/166852",
)
RATE = (421, b"4.7.0 Try again later, closing connection. (EHLO) - gsmtp")
TROUBLE = (451, b"4.3.0 Temporary System Problem. Try again later. - gsmtp")
LOGINS = (454, b"4.7.0 Too many login attempts, please try again later. - gsmtp")
CUSTOMER_DAILY = (
    550,
    b"5.7.1 Daily SMTP relay sending limit exceeded for this customer. For\n"
    b"5.7.1 more information on SMTP relay sending limits, contact your\n"
    b"5.7.1 administrator - gsmtp",
)
SENDING_DENIED = (550, b"5.7.0 Email sending denied. For more information, go to")
POLICY = (
    550,
    b"5.7.1 The user or domain that you are sending to (or from) has a policy\n"
    b"5.7.1 that prohibits the email that you sent. - gsmtp",
)
CUSTOMER_PEAK = (
    450,
    b"4.2.1 Peak SMTP relay limit exceeded for customer. This is a temporary\n"
    b"4.2.1 error. For more information on SMTP relay sending limits",
)
# "Rate limited", in Google's words, whatever the code (#4093).
EMAIL_RATE = (
    550,
    b"5.7.1 This email has been rate limited. For more information, go to\n"
    b"5.7.1 https://support.google.com/mail/answer/22839 - gsmtp",
)
SPF_RATE = (
    451,
    b"4.7.24 The SPF record of the sending domain has one or more suspicious\n"
    b"4.7.24 entries. To protect our users from spam, email sent from your IP\n"
    b"4.7.24 address has been temporarily rate limited.",
)
# A good mailbox that is getting too much mail just now, both codes.
BUSY = (
    550,
    b"5.2.1 The user you are trying to contact is receiving email at\n"
    b"5.2.1 a rate that prevents additional messages from being",
)
BUSY_FOR_NOW = (
    450,
    b"4.2.1 The user you are trying to contact is receiving email too\n"
    b"4.2.1 quickly. Please resend your message at a later time.",
)
BUSY_WITHOUT_CODE = (550, b"The user is receiving email at a rate that")
# A block, not a limit, although it speaks of a rate.
BLOCKED_RATE = (
    550,
    b"5.7.28 There is an unusual rate of unsolicited email originating from\n"
    b"5.7.28 your IP address. To protect our users from spam, email sent from\n"
    b"5.7.28 your IP address has been blocked.",
)
DENIED = (
    550,
    b"5.7.0 Mail relay denied [203.0.113.10]. Invalid credentials for relay for "
    b"one of the domains in: example.org (as obtained from HELO and MAIL FROM).",
)

# Google's documented permanent refusals (its "Gmail SMTP errors and codes" and
# "SMTP relay service error messages" pages, read 2026-12-23), a few from the
# IANA registry of enhanced codes, and what each speaks of at RCPT (#3747).
# Google doesn't say at which step any of them comes.
REFUSALS = [
    # The address: only these set it aside.
    ((550, b"5.1.1 The email account that you tried to reach does not"), "address"),
    ((553, b"5.1.2 We weren't able to find the recipient domain."), "address"),
    ((553, b"5.1.3 The recipient address is not a valid RFC 5321"), "address"),
    ((556, b"5.1.10 Recipient address has null MX"), "address"),
    ((550, b"5.2.1 The email account that you tried to reach is inactive"), "address"),
    ((552, b"5.2.2 The recipient's inbox is out of storage space and"), "address"),
    ((550, "5.1.1 a reply decoded as text"), "address"),
    ((550, b"5.1.1: no such user\n5.1.1 here"), "address"),
    # Vague codes, only with words that say the recipient is unknown.
    ((550, b"5.4.1 Recipient address rejected: Access denied."), "address"),
    (
        (550, b"5.5.0 Requested action not taken:\n5.5.0 mailbox unavailable"),
        "address",
    ),
    ((550, b"5.1.0 No such user"), "address"),
    ((550, b"5.4.1 No answer from host"), "message"),
    ((550, b"5.5.0 Protocol error"), "message"),
    ((550, b"5.5.0 Sender address rejected"), "message"),
    ((550, b"5.4.1 Recipient rejected the email by policy"), "message"),
    ((550, b"5.5.0 Recipient rejected your message"), "message"),
    ((550, b"5.1.0 Sender rejected"), "message"),
    ((550, b"5.2.0 Message refused, content"), "message"),
    # No enhanced code: only 550, 551 and 553 are about the address, and not
    # with a word of spam or a policy.
    ((550, b"No such user here"), "address"),
    ((550, b"Mailbox unavailable"), "address"),
    ((550, b"User unknown (5.1.1)"), "address"),
    ((551, b"User not local"), "address"),
    ((550, b""), "address"),
    ((550, 7), "address"),
    ((550, b"\xff\x00\xfe"), "address"),
    ((550, b"Rejected as spam"), "message"),
    ((550, b"Message refused for policy reasons"), "message"),
    ((553, b"Blocked, see our block list"), "message"),
    ((550, b"Relaying denied"), "message"),
    (BUSY_WITHOUT_CODE, "message"),
    ((552, b"Requested mail action aborted: exceeded storage"), "message"),
    ((554, b"Message rejected as spam"), "message"),
    ((554, b"Transaction failed"), "message"),
    ((530, b"Authentication required"), "message"),
    ((503, b"Bad sequence of commands"), "message"),
    ((500, b"Syntax error"), "message"),
    ((571, b"Blocked"), "message"),
    # A code that no line starts with.
    ((550, b"Rejected: 5.7.1 by the domain"), "message"),
    ((550, b"[5.7.1] refused"), "message"),
    ((550, b"(5.7.1) refused"), "message"),
    ((550, b"Refused (5.1.1), a policy forbids it"), "message"),
    ((553, b"203.0.113.10 is not the code"), "address"),
    ((550, None), "address"),
    # A limit holds mail, whichever of the relay's two is reached.
    (DAILY, "limit"),
    ((550, b"5.4.5 Daily SMTP relay limit exceeded for user."), "limit"),
    (CUSTOMER_DAILY, "limit"),
    ((550, b"5.7.1 Daily SMTP relay sending\r\n5.7.1 limit exceeded for"), "limit"),
    ((550, b"Daily SMTP relay limit exceeded for customer"), "limit"),
    # The relay will not send for this server or sender.
    ((550, b"5.7.0 Email relay denied [203.0.113.10]. Invalid credentials"), "sender"),
    ((550, b"5.7.0 Email relay denied. The sending email account has been"), "sender"),
    ((550, b"5.7.1 Invalid credentials for relay [203.0.113.10]."), "sender"),
    (SENDING_DENIED, "sender"),
    ((550, b"5.7.1 Invalid credentials for\n5.7.1 relay [203.0.113.10]"), "sender"),
    ((550, b"5.7.0 Mail relay\n5.7.0 denied"), "sender"),
    # Anything else says nothing sure about the address.
    (POLICY, "message"),
    ((550, b"5.7.1 This message violates example.com email policy. - gcdp"), "message"),
    ((550, b"5.7.1 This message is likely unsolicited email."), "message"),
    ((550, b"5.7.26 This email has been blocked because the sender is"), "message"),
    ((550, b"5.7.27 This message was blocked because it didn't pass SPF"), "message"),
    (BLOCKED_RATE, "message"),
    ((550, b"5.7.30 This message was blocked because it didn't pass"), "message"),
    ((550, b"5.7.40 Your message was blocked because the sending"), "message"),
    ((550, b"5.7.32 Your email was blocked because the From: header"), "message"),
    ((552, b"5.7.0 This message was blocked because its content"), "message"),
    ((552, b"5.3.4 Your message exceeded Google's message size limits."), "message"),
    ((554, b"5.4.6 Message exceeded 50 hops, this may show a mail loop."), "message"),
    ((550, b"5.5.3 Too many recipients for this sender."), "message"),
    ((554, b"5.6.0 Email message is malformed. Not accepted."), "message"),
    ((552, b"5.2.3 Message length exceeds administrative limit"), "message"),
    ((553, b"5.1.7 The sender address is not a valid RFC 5321 address"), "message"),
    ((550, b"5.1.8 Bad sender's system address"), "message"),
    # Google shares 5.2.1 with a good but busy mailbox.
    (BUSY, "message"),
    # Lines or classes that disagree must not cost an address.
    ((550, b"5.1.1 rejected\n5.7.1 by policy"), "message"),
    ((550, b"4.7.0 odd"), "message"),
]


@pytest.mark.parametrize("reply,speaks_of", REFUSALS)
def test_a_permanent_refusal_is_read_from_its_enhanced_code(reply, speaks_of):
    """Each documented reply says one thing; none keeps anything of its text."""
    assert permanent_refusal(reply) == speaks_of


# What a refusal of the email or its sender is named by (#3744): at RCPT, and
# in answer to the data, where a reply without a code can only be the email's.
@pytest.mark.parametrize(
    "reply,at_rcpt,at_data",
    [
        (POLICY, "550 5.7.1", "550 5.7.1"),
        ((550, b"5.7.26 This email has been blocked"), "550 5.7.26", "550 5.7.26"),
        ((552, b"5.7.0 blocked because its content"), "552 5.7.0", "552 5.7.0"),
        ((552, b"5.3.4 Your message exceeded"), "552 5.3.4", "552 5.3.4"),
        ((554, b"5.6.0 Email message is malformed."), "554 5.6.0", "554 5.6.0"),
        # The sender's address, not the recipient's.
        ((553, b"5.1.7 The sender address is not valid"), "553 5.1.7", "553 5.1.7"),
        ((550, b"5.1.8 Bad sender's system address"), "550 5.1.8", "550 5.1.8"),
        (SENDING_DENIED, "550 5.7.0", "550 5.7.0"),
        # No enhanced code.
        ((554, b"Message rejected as spam"), "554", "554"),
        ((550, b"Rejected as spam"), "550", "550"),
        ((550, b"Refused"), None, "550"),
        ((552, b"Requested mail action aborted"), None, "552"),
        # What may be this recipient's own trouble is never counted.
        ((550, b"5.1.1 No such user"), None, None),
        ((550, b"5.2.1 The user is receiving email at a rate that"), None, None),
        ((552, b"5.2.2 The recipient's inbox is out of storage"), None, None),
        # Longer than this mailbox's own limit (RFC 3463); 5.3.4, above, is
        # the code of an email too long for the system (#3791).
        ((552, b"5.2.3 Message length exceeds administrative limit"), None, None),
        ((550, b"5.4.1 No answer from host"), None, None),
        ((550, b"No such user here"), None, None),
        ((550, b"5.1.1 rejected\n5.7.1 by policy"), None, None),
        # Limits, the relay's refusal, temporary replies and malformed ones.
        (DAILY, None, None),
        (CUSTOMER_DAILY, None, None),
        (EMAIL_RATE, None, None),
        (BUSY, None, None),
        # A block is a refusal, although it speaks of a rate.
        (BLOCKED_RATE, "550 5.7.28", "550 5.7.28"),
        (DENIED, None, None),
        (RATE, None, None),
        ((451, b"4.7.1 Blocked for now"), None, None),
        ((550, b"4.7.0 odd"), None, None),
        ((250, b"2.0.0 OK"), None, None),
        (None, None, None),
        ((True, b"5.7.1"), None, None),
    ],
)
def test_a_refusal_of_the_email_is_named_by_its_code(reply, at_rcpt, at_data):
    """Only a refusal that speaks of the email or its sender has a name, and
    the name is the code alone."""
    assert message_refusal(reply, stage="rcpt") == at_rcpt
    assert message_refusal(reply, stage="data") == at_data


def test_every_named_refusal_survives_being_stored_as_two_numbers():
    """What the table's replies are named by can be stored and read back."""
    names = {
        message_refusal(reply, stage=stage)
        for reply, _ in REFUSALS
        for stage in ("rcpt", "data")
    } - {None}
    assert {"550", "554", "550 5.7.1", "550 5.7.26"} <= names
    for name in names:
        stats = refusal_stats(name)
        assert all(type(value) is int for value in stats.values())
        assert stored_refusal(stats | {"submit_ms": 5}) == name
    for stats in (
        None,
        {},
        {"refused_reply": 550},
        {"refused_reply": 450, "refused_status": 0},
        {"refused_reply": 550, "refused_status": 4007001},
        {"refused_reply": "550", "refused_status": 0},
    ):
        assert stored_refusal(stats) is None


@pytest.mark.parametrize(
    "reply,stage,kind",
    [
        (DAILY, "", "daily"),
        ((550, "5.4.5 Daily SMTP relay limit exceeded for user"), "rcpt", "daily"),
        # A multi-line reply may carry the code on any line.
        (
            (550, b"Message refused.\n5.4.5 Daily user sending limit exceeded."),
            "",
            "daily",
        ),
        (RATE, "ehlo", "rate"),
        (RATE, "rcpt", "rate"),
        (LOGINS, "auth", "rate"),
        # A 421 answering DATA holds this one message, not the mailbox.
        (RATE, "data", "message"),
        # Provider trouble at RCPT or DATA holds the message, not an address.
        ((451, b"4.3.0 Temporary System Problem. Try again later."), "data", "message"),
        ((451, b"4.4.2 Timeout - closing connection"), "rcpt", "message"),
        ((421, b"Service not available"), "data", "message"),
        ((421, b"Service not available"), "rcpt", "message"),
        ((451, b"4.3.0 Temporary System Problem"), "", None),
        (DAILY, "data", "daily"),
        # The organization's limits hold all mail at any step (#3747).
        (CUSTOMER_DAILY, "data", "daily"),
        (CUSTOMER_PEAK, "rcpt", "rate"),
        (CUSTOMER_PEAK, "data", "rate"),
        ((450, b"4.2.1 Peak SMTP relay\n4.2.1 limit exceeded for"), "mail", "rate"),
        ((450, b"4.2.1 The user is receiving email at a rate"), "rcpt", None),
        ((550, b"5.7.1 Peak SMTP relay limit exceeded"), "rcpt", None),
        # "Rate limited" is a limit under any code (#4093). Once a recipient
        # is named it may be this email's alone, so it holds no other.
        (EMAIL_RATE, "mail", "rate"),
        (EMAIL_RATE, "rcpt", "message"),
        (EMAIL_RATE, "data", "message"),
        ((550, b"5.7.1 This email has been rate\n5.7.1 limited."), "data", "message"),
        (SPF_RATE, "mail", "rate"),
        (SPF_RATE, "rcpt", "message"),
        (SPF_RATE, "data", "message"),
        ((421, b"4.7.27 Your email has been rate limited"), "data", "message"),
        # A 421 4.7.x to an address holds all mail, as it always has.
        ((421, b"4.7.26 This email has been rate limited"), "rcpt", "rate"),
        # A bad address stays one, whatever else the reply says.
        ((550, b"5.1.1 No such user; rate limited"), "rcpt", None),
        ((550, b"5.1.1 No such user; rate limited"), "data", None),
        (BLOCKED_RATE, "mail", None),
        (BLOCKED_RATE, "rcpt", None),
        (BLOCKED_RATE, "data", None),
        ((550, b"5.7.1 This message is likely unsolicited"), "data", None),
        ((250, b"2.0.0 OK, not rate limited"), "data", None),
        # A mailbox that gets too much mail: one address's own trouble at
        # RCPT, the whole email's at DATA.
        (BUSY, "rcpt", None),
        (BUSY, "data", "recipient"),
        (BUSY_FOR_NOW, "rcpt", None),
        (BUSY_FOR_NOW, "data", "recipient"),
        # Never all mail, even when Google also closes the connection.
        ((421, b"4.7.0" + BUSY_FOR_NOW[1][5:]), "rcpt", "recipient"),
        ((421, b"4.7.0" + BUSY_FOR_NOW[1][5:]), "data", "recipient"),
        # A phrase folded over two lines is still read.
        (
            (
                454,
                b"4.7.0 Cannot sign in due to a\n4.7.0 temporary problem",
            ),
            "auth",
            None,
        ),
        # Login throttling is mailbox-wide only in reply to AUTH.
        (LOGINS, "rcpt", None),
        # Other 4.7.x replies stay ordinary per-message temporary refusals.
        ((451, b"4.7.28 Our system has detected an unusual rate"), "rcpt", None),
        ((450, b"4.7.1 Recipient address rejected"), "rcpt", None),
        # A code must START a line: a number merely mentioned is not the code.
        ((550, b"5.7.1 [5.4.5.12] refused"), "", None),
        ((451, b"4.3.0 temporary failure, ref 4.7.1.9"), "", None),
        ((421, b"please see 4.7.0 above"), "", None),
        ((550, b"5.4.52 not the daily limit"), "", None),
        # A 5.4.5 on a 4xx, or a 4.7.x on a 5xx, is not a sending limit.
        ((450, b"5.4.5 odd"), "", None),
        ((550, b"4.7.0 odd"), "", None),
        (
            (550, b"5.1.1 The email account that you tried to reach does not exist"),
            "rcpt",
            None,
        ),
        ((250, b"2.1.5 OK"), "", None),
        ((550, None), "", None),
        ("550", "", None),
    ],
)
def test_sending_limit_recognizes_the_documented_limits(reply, stage, kind):
    """Google's limits are recognized, by code or documented words; nothing else."""
    assert sending_limit(reply, stage=stage) == kind


@pytest.mark.parametrize(
    "reply,refused",
    [
        (DENIED, True),
        ((550, "5.7.1 Invalid credentials for relay [203.0.113.10]."), True),
        ((550, b"5.7.1 Invalid credentials for\n5.7.1 relay [203.0.113.10]."), True),
        ((550, b"5.7.0 Mail relay\r\n5.7.0 denied"), True),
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
    assert relay_refused(reply) is refused


@pytest.mark.parametrize("reply", [None, "550 no", (550,), ("550", b"no"), (True, b"")])
def test_what_is_no_reply_blames_nothing(reply):
    """A malformed reply is read, never raised on, and costs no address."""
    assert permanent_refusal(reply) == "message"
    assert sending_limit(reply, stage="rcpt") is None and not relay_refused(reply)


@pytest.mark.parametrize("fill", [b" ", b"\n", b"5.", b"5.1.1", b"\n5.7.1 "])
def test_a_long_reply_is_read_only_to_a_bound(fill):
    """What lies past the bound isn't read, however the reply is filled."""
    late = fill * 1024 + b" Daily SMTP relay limit exceeded"
    assert permanent_refusal((550, late)) in {"address", "message"}
