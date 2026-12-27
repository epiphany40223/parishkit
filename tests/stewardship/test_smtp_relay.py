"""Every Stewardship email goes through the Workspace SMTP relay (#2541).

These tests pin the relay endpoint, the EHLO name each deployment gives it,
the 100-recipient transaction bound, the plain reading of relay refusals and
that the shared ParishKit provider (used by ParishKit Sync) keeps its own
``smtp.gmail.com`` default. Nothing here contacts a real server.
"""

import smtplib
import socket
import ssl
from contextlib import nullcontext, suppress
from dataclasses import replace
from threading import Event, Thread
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from parishkit.config import ConfigError
from parishkit.stewardship import family_delivery, readiness_delivery, smtp_relay
from parishkit.stewardship import provider_check_worker as worker
from parishkit.stewardship.deployment import (
    DeploymentProfile,
    load_deployment,
    recorded_ehlo_name,
)
from parishkit.stewardship.family_delivery import (
    FamilyDeliveryResult,
    ProviderHealth,
    SmtpSession,
    _handshake,
    sending_limit,
)
from parishkit.stewardship.family_delivery import FamilyDeliveryStatus as Status
from parishkit.stewardship.jobs import family_mail_delivery_tasks as tasks
from parishkit.stewardship.jobs.family_mail_bulk import MIN_LAUNCH_SECONDS
from parishkit.stewardship.jobs.outbox_validation import recipients
from parishkit.stewardship.readiness_delivery import deliver_sample
from parishkit.stewardship.runtime_database import profile_settings

from . import test_readiness_delivery as readiness
from .test_family_delivery import EHLO_NAME, SETTINGS, delivery
from .test_family_delivery import sample as family_sample
from .test_provider_checks import payload
from .test_smtp_replies import DENIED


def test_the_relay_endpoint_is_implicit_tls_on_465():
    """One constant names the host, port and limits every caller uses."""
    assert smtp_relay.RELAY_HOST == "smtp-relay.gmail.com"
    assert smtp_relay.RELAY_PORT == 465
    assert smtp_relay.CONNECT_SECONDS == 10
    assert smtp_relay.ANSWER_SECONDS == 20
    assert smtp_relay.QUIT_SECONDS == 2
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
        # A fully qualified origin's trailing dot is dropped, not refused.
        ("https://stewardship.example.org.", "stewardship.example.org"),
        ("https://stewardship.example.org.:8443/", "stewardship.example.org"),
        ("https://localhost.:8443", "stewardship.parishkit.invalid"),
        ("https://stewardship", "stewardship.parishkit.invalid"),
        ("https://stewardship.", "stewardship.parishkit.invalid"),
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


def test_a_relay_refusal_at_the_end_of_data_halts(monkeypatch):
    """A relay refusal answering the message content is systemic too, and
    keeps no address evidence, not even an earlier RCPT refusal."""
    result, seen = delivery(monkeypatch, replies={"rcpt0": 550, "data": DENIED})
    assert result == FamilyDeliveryResult(Status.SYSTEMIC, 2)
    assert result.health is ProviderHealth.SYSTEMIC
    assert seen[-1] == "data"


def test_a_relay_refusal_raised_at_data_halts(monkeypatch):
    """smtplib raises SMTPDataError when DATA itself is refused; the relay's
    wording there is systemic, never one message's permanent refusal."""
    result, _ = delivery(
        monkeypatch, failure="data", stage_error=smtplib.SMTPDataError(*DENIED)
    )
    assert result == FamilyDeliveryResult(Status.SYSTEMIC, 2)


@pytest.mark.parametrize(
    "code,text,status",
    [
        (550, b"5.7.1 Message rejected as spam.", Status.PERMANENT),
        (451, b"4.7.0 Mail relay denied", Status.TRANSIENT),
    ],
)
def test_other_data_refusals_keep_their_meaning(monkeypatch, code, text, status):
    """Only the relay's wording on a 5xx reply halts; others stay per message,
    whether DATA answers with a reply or smtplib raises. A 5xx is named by its
    code, since a row of them halts too (#3744)."""
    raised, _ = delivery(
        monkeypatch, failure="data", stage_error=smtplib.SMTPDataError(code, text)
    )
    answered, _ = delivery(monkeypatch, replies={"data": (code, text)})
    refused = "550 5.7.1" if code == 550 else None
    assert raised == answered == FamilyDeliveryResult(status, 2, refused=refused)


RELAY_SIGN_IN_TROUBLE = (
    454,
    b"4.7.0 Cannot sign in due to a temporary problem or too many sign-in "
    b"attempts. Try again later.",
)


def test_the_relays_sign_in_outage_counts_toward_the_outage_pause(monkeypatch):
    """The relay's 454 sign-in wording is an outage, not a healthy rate limit:
    three in a row pause sending, as Gmail's own wording does (#382)."""
    assert sending_limit(RELAY_SIGN_IN_TROUBLE, stage="auth") is None
    clock = [100.0]
    monkeypatch.setattr(tasks, "monotonic", lambda: clock[0])
    circuit = tasks.DeliveryCircuit()
    for number in range(1, 4):
        result = _handshake("auth", RELAY_SIGN_IN_TROUBLE, 235, 1)
        assert result.status is Status.UNAVAILABLE and result.limit is None
        assert result.health is ProviderHealth.UNAVAILABLE
        assert circuit.observe(result.health) is (number == 3)
        clock[0] += 60
    assert circuit.blocks_new_send()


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


# --- A slow relay, over a real socket (#4049) --------------------------------


class Relay:
    """A loopback server speaking just enough SMTP, and the client it is given.

    ``replies`` maps a stage (``greeting``, a lowercase command, or ``content``
    for the end of the message) to what it does there instead of saying yes, one
    entry taken per use: the seconds to wait first (None waits until the test
    ends), and then the answer (None closes the connection).

    ``limits`` lists, for each connection, each wait of the client's with the
    limit its socket then has. ``write`` is the writing of the message. The
    client notes them itself, so no thread has to be on time. ``takes`` maps a
    stage to the seconds its answer costs on ``clock``, which only that moves.
    """

    YES = {"greeting": b"220 ready", "data": b"354 go on", "auth": b"235 welcome"}

    def __init__(self, replies=None, takes=None, clock=None):
        """Listen on a free loopback port and serve until ``close``."""
        self.replies = replies or {}
        self.takes, self.clock = takes or {}, clock
        self.limits, self.over = [], Event()
        self.listener = socket.create_server(("127.0.0.1", 0))
        Thread(target=self.serve, daemon=True).start()

    def close(self):
        """End the server and every wait it is in."""
        self.over.set()
        self.listener.close()

    def serve(self):
        """Give every connection its own thread; closing the listener ends it."""
        with suppress(OSError):
            while True:
                peer, _ = self.listener.accept()
                Thread(target=self.talk, args=(peer,), daemon=True).start()

    def talk(self, peer):
        """Answer one connection until either side leaves."""
        with suppress(OSError), peer, peer.makefile("rwb") as stream:
            stage = "greeting"
            while self.answer(stage, stream):
                if stage == "data":
                    while stream.readline() not in (b".\r\n", b""):
                        pass
                    stage = "content"
                elif line := stream.readline():
                    stage = line.split()[0].decode().lower()
                else:
                    return

    def answer(self, stage, stream):
        """Do what ``replies`` says for this stage; false ends the connection."""
        reply = self.YES.get(stage, b"250 ok")
        if planned := self.replies.get(stage):
            wait, reply = planned.pop(0)
            if self.over.wait(wait):
                return False
        if reply is None:
            return False
        stream.write(reply + b"\r\n")
        stream.flush()
        return True

    def factory(self, host, port, *, context, **options):
        """The real client, sent here instead of to the relay and without TLS."""
        assert (host, port) == ("smtp-relay.gmail.com", 465)
        relay, limits = self, []
        self.limits.append(limits)

        class Client(smtplib.SMTP):
            """Notes the limit of each wait."""

            stage = "greeting"

            def putcmd(self, command, args=""):
                self.stage = command.lower()
                super().putcmd(command, args)

            def send(self, data):
                if self.stage == "content":
                    limits.append(("write", self.sock.gettimeout()))
                super().send(data)

            def getreply(self):
                stage = self.stage
                limits.append((stage, self.sock and self.sock.gettimeout()))
                try:
                    reply = super().getreply()
                finally:
                    if relay.clock:
                        relay.clock[0] += relay.takes.get(stage, 0)
                if stage == "data":
                    self.stage = "content"
                return reply

        return Client("127.0.0.1", self.listener.getsockname()[1], **options)

    def limit(self, stage, connection=-1):
        """The limits of one stage's waits on one connection."""
        return [limit for name, limit in self.limits[connection] if name == stage]


@pytest.fixture
def relay(monkeypatch):
    """Start servers; the sign-in token is made up."""
    token = SimpleNamespace(token="synthetic-token", expiry=None)
    for module in (family_delivery, readiness_delivery):
        monkeypatch.setattr(module, "_credentials", lambda *args: token)
    servers = []

    def start(**options):
        """One server, closed after the test."""
        servers.append(Relay(**options))
        return servers[-1]

    yield start
    for server in servers:
        server.close()


@pytest.fixture
def clock(monkeypatch):
    """The time as every sender and the relay's limits see it; it stands still."""
    now = [1000]
    monkeypatch.setattr(smtp_relay, "monotonic", lambda: now[0])
    for module in (family_delivery, readiness_delivery):
        monkeypatch.setattr(module, "time", SimpleNamespace(monotonic=lambda: now[0]))
    return now


@pytest.fixture
def short(monkeypatch):
    """Limits for the few tests that really wait. No step but the one under
    test comes near them, and nothing asserts that a wait was short."""
    monkeypatch.setattr(smtp_relay, "CONNECT_SECONDS", 1)
    monkeypatch.setattr(smtp_relay, "QUIT_SECONDS", 0.1)


# Say nothing until the test ends.
SILENT = (None, None)


def family_session(server):
    """A Family mail session whose relay is ``server``."""
    return SmtpSession(
        b"synthetic-key",
        SETTINGS,
        profile=DeploymentProfile.PRODUCTION,
        ehlo_name=EHLO_NAME,
        smtp_factory=server.factory,
        session_factory=nullcontext,
    )


def send_family(server):
    """One Family email through a one-message helper's path: its status."""
    return family_delivery.deliver_family(
        b"synthetic-key",
        SETTINGS,
        family_sample(),
        profile=DeploymentProfile.PRODUCTION,
        ehlo_name=EHLO_NAME,
        smtp_factory=server.factory,
        session_factory=nullcontext,
    ).status


def send_sample(server):
    """One readiness test email: its outcome."""
    return deliver_sample(
        b"synthetic-key",
        readiness.SETTINGS,
        readiness.sample(),
        profile=DeploymentProfile.PRODUCTION,
        ehlo_name=EHLO_NAME,
        smtp_factory=server.factory,
        session_factory=nullcontext,
    )


SENDERS = pytest.mark.parametrize("send", [send_family, send_sample])


@SENDERS
def test_each_wait_has_its_own_limit(relay, clock, send):
    """Ten seconds up to DATA, twenty in it, two for the QUIT of a known result."""
    server = relay(clock=clock)
    assert send(server) == "accepted"
    ((*before, data, write, content, quitting),) = server.limits
    assert [stage for stage, _ in before][:4] == ["greeting", "ehlo", "auth", "mail"]
    assert {limit for _, limit in before} == {10}
    assert [data, write, content] == [("data", 20), ("write", 20), ("content", 20)]
    assert quitting == ("quit", 2)


@SENDERS
@pytest.mark.parametrize("spent,limit", [(4, 18), (9, 13), (14, 10), (29, 10)])
def test_data_gets_what_is_left_of_the_exchange(relay, clock, send, spent, limit):
    """Less after slow steps before it, but never less than the connect limit."""
    server = relay(clock=clock, takes={"mail": spent})
    assert send(server) == "accepted"
    assert server.limit("data") == server.limit("content") == [limit]


@SENDERS
def test_a_slow_go_ahead_leaves_less_for_the_message(relay, clock, send):
    """The go-ahead after 15 s, then silence: over at 25 s, before the helper is
    killed, not at 35 s."""
    server = relay(clock=clock, takes={"data": 15})
    assert send(server) == "accepted"
    assert server.limit("data") == [20]
    assert server.limit("write") == server.limit("content") == [10]


def test_silence_after_a_slow_go_ahead_keeps_the_refused_address(relay, clock, short):
    """MAIL after 6 s, the go-ahead after 15 s, then silence: the helper ends by
    itself in the second that is left, and says which address was refused."""
    server = relay(
        clock=clock,
        takes={"mail": 6, "data": 15},
        replies={"content": [SILENT], "rcpt": [(0, b"550 5.1.1 no user")]},
    )
    result = family_session(server).deliver(family_sample())
    assert result.status is Status.UNKNOWN and result.permanent == (0,)
    assert server.limit("content") == [1]


def test_each_message_of_a_kept_connection_has_its_own_time(relay, clock):
    """The time counts from the message, not from the opening of the connection,
    which a batch keeps for minutes; and the limits before DATA are back."""
    server = relay(clock=clock)
    session = family_session(server)
    for _ in range(2):
        assert session.deliver(family_sample()).status is Status.ACCEPTED
        clock[0] += 100
    session.close()
    assert len(server.limits) == 1
    assert server.limit("mail") == [10, 10] and server.limit("content") == [20, 20]
    assert server.limit("quit") == [2]


@pytest.mark.parametrize(
    "module,send",
    [(family_delivery, send_family), (readiness_delivery, send_sample)],
)
def test_the_sign_in_token_counts_in_the_time(relay, clock, monkeypatch, module, send):
    """The message's work begins before its connection is opened."""

    def slow(*args):
        """A token that took nine seconds."""
        clock[0] += 9
        return SimpleNamespace(token="synthetic-token", expiry=None)

    monkeypatch.setattr(module, "_credentials", slow)
    server = relay(clock=clock)
    assert send(server) == "accepted"
    assert server.limit("content") == [13]


def test_a_dead_kept_connection_counts_in_the_time(relay, clock):
    """The message goes out once, on a fresh connection, in the time left."""
    replies = {"mail": [(0, b"250 ok"), (0, None)]}
    server = relay(clock=clock, takes={"mail": 4}, replies=replies)
    session = family_session(server)
    assert session.deliver(family_sample()).status is Status.ACCEPTED
    assert session.deliver(family_sample()).status is Status.ACCEPTED
    session.close()
    assert len(server.limits) == 2
    assert [server.limit("content", number) for number in (0, 1)] == [[18], [14]]


@pytest.mark.parametrize(
    "send,reply,outcome",
    [
        (send_family, b"250 ok", "accepted"),
        (send_family, b"451 4.3.0 try later", "transient"),
        (send_family, b"550 5.7.1 refused", "permanent"),
        (send_family, None, "delivery_unknown"),
        (send_sample, b"250 ok", "accepted"),
        (send_sample, b"550 5.7.1 refused", "not_sent"),
        (send_sample, None, "delivery_unknown"),
    ],
)
def test_an_answer_slower_than_the_connect_limit_counts(
    relay, short, send, reply, outcome
):
    """A late yes is sent and a late no is refused, not "Not sure it arrived"; a
    connection closed after the message is uncertain. None is sent again."""
    server = relay(replies={"content": [(1.2, reply)]})
    assert send(server) == outcome
    assert len(server.limits) == len(server.limit("content")) == 1


def test_an_answer_that_never_comes_is_uncertain(relay, short, monkeypatch):
    """Never sent again by itself, and the refused address is still reported."""
    monkeypatch.setattr(smtp_relay, "ANSWER_SECONDS", 2)
    server = relay(replies={"content": [SILENT], "rcpt": [(0, b"550 5.1.1 no user")]})
    result = family_session(server).deliver(family_sample())
    assert result == FamilyDeliveryResult(
        Status.UNKNOWN, 2, permanent=(0,), health=ProviderHealth.UNAVAILABLE
    )
    assert len(server.limits) == len(server.limit("content")) == 1


@pytest.mark.parametrize("stage", ["greeting", "mail"])
def test_silence_before_data_is_definitely_not_sent(relay, short, stage):
    """The connect limit ends it, and no message was offered."""
    server = relay(replies={stage: [SILENT]})
    assert send_family(server) is Status.UNAVAILABLE
    assert not server.limit("data")


@SENDERS
def test_a_silent_quit_does_not_lose_the_answer(relay, short, send):
    """The result is known, so QUIT gets only its own short limit."""
    server = relay(replies={"quit": [SILENT]})
    assert send(server) == "accepted"
    assert server.limit("quit") == [0.1]


def test_an_exchange_ends_within_the_shortest_launch_budget():
    """A send batch launches a message with at least this many seconds left."""
    assert smtp_relay.CONNECT_SECONDS < smtp_relay.ANSWER_SECONDS
    assert smtp_relay.ANSWER_SECONDS < smtp_relay.EXCHANGE_SECONDS
    assert smtp_relay.EXCHANGE_SECONDS + smtp_relay.QUIT_SECONDS < MIN_LAUNCH_SECONDS
