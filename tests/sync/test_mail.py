"""Sync's email: Settings > Email, its test message, and ``ctx.mail`` (#2468).

Nothing here opens a connection: ``google`` stands in the place of the one
function that asks Google (``gmail_api._post``), so that everything above it
is real. What an answer of Google's means is in ``tests/test_email_gmail_api``.
"""

import base64
import json
import logging
import threading
from email import message_from_bytes, policy
from unittest.mock import Mock
from urllib.parse import unquote

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from parishkit.email import gmail_api
from parishkit.sync import gunicorn_conf, mail
from parishkit.sync.accounts.models import AllowlistEntry
from parishkit.sync.audit.models import AuditRecord
from parishkit.sync.core.models import CoreSettings
from parishkit.sync.core.settings_sections import email as section
from parishkit.sync.jobs import context as jobs_context
from parishkit.sync.jobs.context import MailNotSent, MailUnsure, StepFailed
from parishkit.sync.jobs.errors import Stopped
from parishkit.sync.jobs.protocol import Change, Heartbeat
from parishkit.sync.secrets import CredentialUnavailable, credentials, slots

from .test_jobs_worker import (  # noqa: F401 - lists is used by each test
    ctx_of,
    lists,
    previewed,
    started,
)

pytestmark = pytest.mark.django_db

ME = "admin@example.org"
MAILBOX = "no-reply@example.org"
ZOE = "zoe@example.org"
PAGE, TEST = "/settings/email/", "/settings/email/test/"
INPLACE = {"X-ParishKit-Inplace": "1"}
LOST, UNREACHED = gmail_api._Lost(True), gmail_api._Lost(False)
OK = (200, {"id": "1"})
NOT_ALLOWED = (403, {"error": {"errors": [{"reason": "insufficientPermissions"}]}})
REFUSED = (400, {"error": {"errors": [{"reason": "invalidArgument"}]}})


@pytest.fixture(scope="module")
def key():
    """A service account's key file, made here."""
    private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    return {
        "type": "service_account",
        "client_email": "mail@example-project.iam.gserviceaccount.com",
        "private_key_id": "made-up-id",
        "private_key": private.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        ).decode(),
    }


class Google:
    """What Google says next (the last answer again and again), and what it
    was sent."""

    def __init__(self):
        self.answers = [OK]
        self.bodies = []
        self.seconds = []
        self.tokens = 0

    def post(self, url, headers, body, ends):
        """Answer as ``_post`` does."""
        logging.getLogger("google.auth.transport").warning("WORDS-OF-A-LIBRARY")
        if url == gmail_api.TOKEN_URL:
            self.tokens += 1
            data = {"access_token": "made-up", "expires_in": 3600}
            return gmail_api._Answer(200, {}, json.dumps(data).encode())
        self.bodies.append(body)
        self.seconds.append(ends - gmail_api.time.monotonic())
        answer = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if isinstance(answer, BaseException):
            raise answer
        status, data, *heads = answer
        found = heads[0] if heads else {}
        return gmail_api._Answer(status, found, json.dumps(data).encode())

    def messages(self):
        """The messages that came, read again."""
        return [
            message_from_bytes(
                base64.urlsafe_b64decode(json.loads(body)["raw"]), policy=policy.default
            )
            for body in self.bodies
        ]


@pytest.fixture
def google(monkeypatch):
    """Google, made up."""
    made = Google()
    monkeypatch.setattr(gmail_api, "_post", made.post)
    return made


@pytest.fixture
def account(key):
    """The credential that sends, chosen for Sync's email."""
    fields = {"key_json": json.dumps(key), "subject": MAILBOX}
    name, errors = credentials.save(
        "google_service_account", fields, label="Parish mail", actor=ME
    )
    assert not errors
    slots.bind("core", "mail", name, actor=ME)
    return name


@pytest.fixture
def portal(signed_in):
    """A signed-in administrator on a finished setup."""
    CoreSettings.load().finish_setup()
    return signed_in


def ask(client, **changes):
    """Press Send a test message."""
    data = {"version": section.version(), **changes}
    return client.post(TEST, data, headers=INPLACE)


def told(response):
    """An answer's words."""
    if response.status_code == 204:
        return unquote(response["X-ParishKit-Status"])
    return response.json()["message"]


# ---- The page ----------------------------------------------------------------


def test_the_page_without_an_account(portal):
    """It says what Google needs, and the test waits with its reason."""
    page = portal.get(PAGE).content.decode()
    assert "Not set" in page and "No email is sent until you choose one." in page
    # Nothing behind the scope, as it would be copied with it.
    assert "<code>https://www.googleapis.com/auth/gmail.send</code></li>" in page
    assert "client_id" in page and "mail-steps" not in page
    assert 'href="/credentials/?module=core&amp;slot=mail"' in page
    button = page.split('id="mail-test"')[1].split("</button>")[0]
    assert 'data-unavailable="prerequisite"' in button
    assert f'data-reason-prerequisite="{section.CHOOSE}"' in button
    assert "data-needs-saved" not in button  # settings.js leaves it alone


def test_the_page_with_an_account(portal, account, key):
    """It names the mailbox and who gets the test, and nothing of the key."""
    page = portal.get(PAGE).content.decode()
    assert "Parish mail" in page and "Valid" in page
    assert f"<strong>{MAILBOX}</strong>" in page and f"<strong>{ME}</strong>" in page
    assert 'value="ParishKit Sync"' in page
    steps = page.split('<details class="settings-fold" id="mail-steps">')[1]
    assert "What Google needs" in steps and "client_id" in steps
    assert "Before you choose one" not in page and "Not checked" not in page
    # The sidebar's own account isn't this one.
    assert f'<span class="account-name">{ME}</span>' in page
    assert key["private_key_id"] not in page and "PRIVATE KEY" not in page
    button = page.split('id="mail-test"')[1].split("</button>")[0]
    assert "data-needs-saved" in button and "data-unavailable" not in button


def test_the_page_with_an_account_that_can_not_be_read(portal, account, monkeypatch):
    """As after its master key was lost: no address, why, and what to do."""
    lost = Mock(side_effect=CredentialUnavailable())
    for module in (slots, mail):
        monkeypatch.setattr(module, "get", lost)
    page = portal.get(PAGE).content.decode()
    assert "Unreadable" in page and "Its master key is missing" in page
    assert "Email comes from" not in page
    button = page.split('id="mail-test"')[1].split("</button>")[0]
    assert 'data-unavailable="prerequisite"' in button
    assert 'data-reason-prerequisite="Replace the key first."' in button
    assert 'id="mail-steps"' in page


def save(client, name, **changes):
    """Save the sender's name as the page does."""
    data = {"version": section.version(), "mail_sender_name": name, **changes}
    headers = {**INPLACE, "X-ParishKit-Region": "email-region"}
    return client.post(PAGE, data, headers=headers)


def test_the_name_is_saved_and_audited(portal):
    """Once: the same name again is no change."""
    for _ in range(2):
        response = save(portal, "  St. Example   Parish ")
        assert response.status_code == 200
    assert CoreSettings.load().mail_sender_name == mail.name() == "St. Example Parish"
    (record,) = AuditRecord.objects.filter(action="settings.set")
    assert record.details == {"mail_sender_name": "St. Example Parish"}


@pytest.mark.parametrize(
    "name",
    [
        "",
        "  ",
        "x" * 71,
        "a\x00b",
        "Pat <pat@example.org>",
        "pat@example.org",
        "=?utf-8?q?x?=",
    ],
)
def test_a_name_that_is_none_is_refused(portal, account, name):
    """At its field, and the test waits, as it would use the saved one."""
    response = save(portal, name)
    page = response.content.decode()
    assert response.status_code == 400
    assert 'id="s-mail-name-error"><svg' in page
    button = page.split('id="mail-test"')[1].split("</button>")[0]
    assert 'data-unavailable="prerequisite"' in button
    assert mail.name() == "ParishKit Sync"


def test_an_invisible_sign_has_words_of_its_own(portal):
    """Nobody sees what is wrong with it otherwise."""
    for name in ("St.\u200b Example", "a\x00b"):
        page = save(portal, name).content.decode()
        assert "This name has an invisible character in it." in page
        assert "without an address" not in page
    assert "without an address" in save(portal, "pat@example.org").content.decode()


def test_another_name_makes_the_page_old(portal, account, google):
    """The test must not go out under a name that the page doesn't show."""
    old = section.version()
    save(portal, "St. Example Parish")
    response = ask(portal, version=old)
    assert (response.status_code, told(response)) == (409, section.CHANGED)
    assert google.bodies == []


def test_another_account_makes_the_page_old(portal, account):
    """UI-R-004: for the Save as for the test, which must not go out from an
    account that the page doesn't show."""
    old = section.version()
    slots.unbind("core", "mail", actor=ME)
    response = save(portal, "St. Example Parish", version=old)
    assert response.status_code == 409
    assert "Reload the page to send one." in response.content.decode()
    response = ask(portal, version=old)
    assert (response.status_code, told(response)) == (409, section.CHANGED)
    assert mail.name() == "ParishKit Sync"


def test_nobody_writes_by_reading_who_sends():
    """A job asks for the name, and a missing row stays missing."""
    CoreSettings.objects.all().delete()
    assert mail.name() == "ParishKit Sync" and mail.address() == ""
    assert not CoreSettings.objects.exists()


# ---- The test message ----------------------------------------------------------


def test_it_goes_to_the_one_who_asks(portal, account, google):
    """Whatever else is posted, and under the saved name."""
    save(portal, "St. Éxample, Parish")
    response = ask(portal, to=ZOE, address=ZOE, mail_sender_name="Unsaved")
    assert (response.status_code, told(response)) == (204, section.WORDS[mail.SENT])
    (message,) = google.messages()
    assert message["To"] == ME and message["Cc"] is message["Bcc"] is None
    (sender,) = message["From"].addresses
    assert (sender.display_name, sender.addr_spec) == ("St. Éxample, Parish", MAILBOX)
    assert f"http://testserver{PAGE}" in message.get_content()
    record = AuditRecord.objects.get(action="mail.test")
    assert (record.actor, record.outcome, record.details) == (ME, "ok", {})


@pytest.mark.parametrize(
    "answer, code",
    [
        (NOT_ALLOWED, "not_allowed"),
        (LOST, "delivery_unknown"),
        (UNREACHED, "unreachable"),
        (ValueError("WORDS-OF-A-LIBRARY"), mail.BROKEN),
    ],
)
def test_a_test_that_fails_says_why(portal, account, google, caplog, answer, code):
    """Once, in Sync's words; nothing else reaches the log or Audit."""
    caplog.set_level(logging.DEBUG)
    google.answers = [answer]
    response = ask(portal)
    assert (response.status_code, told(response)) == (400, section.WORDS[code])
    assert len(google.bodies) == 1
    record = AuditRecord.objects.get(action="mail.test")
    assert (record.outcome, record.details) == ("failed", {"reason": code})
    assert "WORDS-OF" not in caplog.text and MAILBOX not in caplog.text


def test_every_failure_has_words():
    """But for the two that a test message can't have: it is small, and hides
    nobody."""
    cant = {"hidden", "too_large"}
    assert gmail_api.WORDS.keys() - cant <= section.WORDS.keys()
    assert gmail_api.WORDS.keys() >= mail.SETUP | mail.AGAIN


def test_every_failure_is_of_one_kind():
    """A new one must be sorted: does the account fail, or this message alone?"""
    alone = {"bad_message", "hidden", "too_large", "refused_message"}
    kinds = [mail.SETUP, mail.AGAIN, alone, {"delivery_unknown"}]
    assert sorted(code for kind in kinds for code in kind) == sorted(gmail_api.WORDS)


def test_a_key_that_is_none(portal, account, google, key):
    """It has the form of one, which is all that the store checks."""
    bad = key["private_key"].replace("MII", "AAA", 1)
    fields = {"key_json": json.dumps({**key, "private_key": bad}), "subject": MAILBOX}
    _, errors = credentials.save(
        "google_service_account", fields, label="Parish mail", actor=ME, name=account
    )
    assert not errors
    response = ask(portal)
    assert (response.status_code, told(response)) == (400, section.WORDS["bad_key"])
    assert google.bodies == []


@pytest.mark.parametrize("address", [ME, "zoë@example.org"])
def test_a_mailbox_that_is_none(portal, account, google, monkeypatch, address):
    """Said as it is, and not as a bad key."""
    value = json.loads(slots.value_for("core", "mail")) | {"subject": address}
    monkeypatch.setattr(slots, "value_for", lambda *args: json.dumps(value))
    right = address == ME
    words = section.WORDS[mail.SENT if right else "no_mailbox"]
    assert told(ask(portal)) == words and len(google.bodies) == right


@pytest.mark.parametrize(
    "name",
    [
        "ParishKit Sync",
        "St. Éxample, Parish",
        'The "Old" Parish',
        "A\\B; (C) [D]:",
        "日本",
        "É" * 70,
    ],
)
def test_every_name_that_settings_takes_can_send(portal, account, google, name):
    """Or every email would fail because of it."""
    assert save(portal, name).status_code == 200
    assert told(ask(portal)) == section.WORDS[mail.SENT]
    (message,) = google.messages()
    (sender,) = message["From"].addresses
    assert (sender.display_name, sender.addr_spec) == (name, MAILBOX)


def test_it_waits_for_google_no_longer_than_its_time(
    portal, account, monkeypatch, google
):
    """Even where the library hangs. Meanwhile no second one starts, and the
    page answers."""
    hangs, ends = threading.Event(), threading.Event()

    def hang(*args):
        """As a name server that doesn't answer does."""
        hangs.set()
        ends.wait(20)
        raise UNREACHED

    monkeypatch.setattr(gmail_api, "_post", hang)
    monkeypatch.setattr(mail, "TEST_LIMIT", 0.5)
    assert told(ask(portal)) == section.WORDS["unreachable"]
    assert hangs.wait(5)
    assert told(ask(portal)) == section.WORDS[mail.BUSY]
    ends.set()
    (thread,) = [
        each for each in threading.enumerate() if each.name == "sync-mail-test"
    ]
    thread.join(5)
    monkeypatch.undo()
    assert mail._testing.acquire(blocking=False)
    mail._testing.release()


def test_a_stop_of_sync_can_wait_for_a_test(portal, account, google):
    """Gunicorn kills a worker whose requests last longer, and that would look
    like a crash. The message ends before the page stops waiting."""
    assert mail.TEST_SECONDS < mail.TEST_LIMIT <= gunicorn_conf.graceful_timeout - 4
    ask(portal)
    (left,) = google.seconds
    assert mail.TEST_SECONDS - 1 < left <= mail.TEST_SECONDS


def test_an_account_that_goes_as_it_was_asked(portal, account, google, monkeypatch):
    """After the page's version was compared."""
    monkeypatch.setattr(mail, "sender", Mock(side_effect=mail.NotSetUp))
    response = ask(portal)
    assert (response.status_code, told(response)) == (409, section.CHOOSE)
    response = portal.post(TEST, {"version": section.version()})
    assert (response.status_code, response["Location"]) == (303, PAGE)
    assert google.bodies == [] and not AuditRecord.objects.filter(action="mail.test")


def test_no_thread_can_be_started(portal, account, google, monkeypatch):
    """The next one isn't told to wait for it."""

    def refuse(self):
        """As a server without memory does."""
        raise RuntimeError("can't start new thread")

    monkeypatch.setattr(mail.threading.Thread, "start", refuse)
    for _ in range(2):
        assert told(ask(portal)) == section.WORDS[mail.BROKEN]


def test_who_may_not_ask(portal, account, google):
    """One without the page, and one whose account was unlinked meanwhile."""
    version = section.version()
    assert ask(portal, version="").status_code == 409
    for read in (portal.get, portal.head):
        response = read(TEST, {"version": version}, headers=INPLACE)
        assert (response.status_code, response["Location"]) == (303, PAGE)
    AllowlistEntry.objects.filter(address=ME).update(user=None)
    assert ask(portal, version=version).status_code == 401
    assert google.bodies == [] and not AuditRecord.objects.filter(action="mail.test")


def test_who_was_removed_as_it_was_asked(portal, account, google, monkeypatch):
    """After the request was let in."""
    monkeypatch.setattr(section, "me", lambda request: None)
    response = ask(portal)
    assert (response.status_code, response.json()["error"]) == (401, "signed_out")
    assert google.bodies == []


def test_not_during_an_update(portal, account, google, settings, tmp_path):
    """The barrier refuses it like any change."""
    version = section.version()
    settings.SYNC_MAINTENANCE_FILE = tmp_path / "maintenance"
    settings.SYNC_MAINTENANCE_FILE.write_text("Updating to 1.4.0\n")
    assert ask(portal, version=version).status_code == 503
    assert google.bodies == []


def test_a_browser_that_posts_it_itself(portal, account, google):
    """It comes back to the page (UI-R-001)."""
    response = portal.post(TEST, {"version": section.version()})
    assert (response.status_code, response["Location"]) == (303, PAGE)
    assert len(google.bodies) == 1


# ---- ctx.mail --------------------------------------------------------------------


@pytest.fixture
def clock(monkeypatch):
    """A clock that only waiting moves. Returns the pauses."""
    now, pauses = [1000.0], []

    def sleep(seconds):
        """Wait, in no time."""
        pauses.append(seconds)
        assert len(pauses) < 100, "it tries without an end"
        now[0] += seconds

    class Clock:
        """What ``jobs.context`` sees of ``time``."""

        monotonic = staticmethod(lambda: now[0])

    Clock.sleep = staticmethod(sleep)
    monkeypatch.setattr(jobs_context, "time", Clock)
    return pauses


HELLO = {"to": [ZOE], "subject": "Zoe joined", "text": "Hello"}


def test_a_job_sends(account, google, caplog):
    """Everything of it, with one token for all; no address in the log."""
    caplog.set_level(logging.INFO, "parishkit.sync.mail")
    ctx, events = ctx_of(started())
    ctx.mail.send(
        to=iter([ZOE]),
        cc=(each for each in ["yan@example.org"]),
        subject="Zoe joined",
        text="Hello",
        html="<p>Hello</p>",
    )
    ctx.mail.send(**HELLO)
    first, second = google.messages()
    assert (first["To"], first["Cc"]) == (ZOE, "yan@example.org")
    assert first.get_body(("html",)).get_content().strip() == "<p>Hello</p>"
    assert first["From"] == f"ParishKit Sync <{MAILBOX}>" == second["From"]
    assert events == [] and google.tokens == 1
    said = [each.getMessage() for each in caplog.records if each.name == mail.__name__]
    assert said == [
        "Sent an email to 2 addresses.",
        "Sent an email to 1 address.",
    ]


def test_a_job_never_tells_the_key(account, google, key):
    """It is hidden before anything is done with it, as ``ctx.credentials``
    hides its own."""
    ctx, events = ctx_of(started())
    ctx.mail.send(**HELLO)
    line = key["private_key"].splitlines()[1]
    ctx._outbox.send(jobs_context.Log, level=20, msg=f"Oh: {line}", fields={})
    assert line not in str(events) and len(events) == 1


def test_mail_that_is_not_set_up_ends_the_step(google):
    """Every message would fail."""
    ctx, _ = ctx_of(started())
    with pytest.raises(StepFailed, match="Settings > Email"):
        ctx.mail.send(**HELLO)
    assert google.bodies == []


def test_a_preview_lists_mail_before_it_is_set_up(google):
    """A module is tried out before it is turned on."""
    ctx, events = ctx_of(previewed())
    ctx.mail.send(**HELLO)
    assert events == [Change("Send the email “Zoe joined”", ZOE, "")]
    assert google.bodies == []


@pytest.mark.parametrize("code", sorted(mail.SETUP))
def test_an_account_that_google_refuses_ends_the_step(account, google, code):
    """At once, with the reason."""
    ctx, _ = ctx_of(started())
    google.answers = [gmail_api.GmailError(code)]
    with pytest.raises(StepFailed) as failed:
        ctx.mail.send(**HELLO)
    assert gmail_api.WORDS[code] in failed.value.reason
    assert len(google.bodies) == 1


def warnings_of(caplog):
    """What the log warns of."""
    return [
        each.getMessage()
        for each in caplog.records
        if each.name == mail.__name__ and each.levelno == logging.WARNING
    ]


def test_a_message_that_was_perhaps_sent_is_never_sent_again(
    account, google, clock, caplog
):
    """The job goes on with the next, and the log says it."""
    ctx, _ = ctx_of(started())
    google.answers = [LOST, OK]
    with pytest.raises(MailUnsure, match="may have been sent"):
        ctx.mail.send(**HELLO)
    assert clock == [] and len(google.bodies) == 1
    ctx.mail.send(**HELLO)
    words = gmail_api.WORDS["delivery_unknown"]
    assert warnings_of(caplog) == [f"An email was perhaps not sent. {words}"]


def test_a_stop_while_it_sends_is_told(account, google, clock, caplog):
    """Nobody knows whether it went out. The stop goes on."""
    caplog.set_level(logging.INFO, "parishkit.sync.mail")
    ctx, _ = ctx_of(started())
    google.answers = [Stopped()]
    with pytest.raises(Stopped):
        ctx.mail.send(**HELLO)
    (said,) = [
        each.getMessage() for each in caplog.records if each.name == mail.__name__
    ]
    assert said == "The job was stopped while it sent an email, which was perhaps sent."
    assert clock == [] and len(google.bodies) == 1


def test_a_stop_between_two_tries_says_nothing(account, google, monkeypatch, caplog):
    """The message surely wasn't sent."""
    monkeypatch.setattr(jobs_context.time, "sleep", Mock(side_effect=Stopped))
    ctx, _ = ctx_of(started())
    google.answers = [UNREACHED]
    with pytest.raises(Stopped):
        ctx.mail.send(**HELLO)
    assert warnings_of(caplog) == []


def test_people_given_as_one_text(account, google):
    """Each of its letters would be somebody."""
    ctx, _ = ctx_of(started())
    for people in ({"to": ZOE}, {"to": [ZOE], "cc": ZOE}):
        with pytest.raises(TypeError, match="lists of addresses"):
            ctx.mail.send(**people, subject="Hi", text="Hello")
    assert google.bodies == []


def test_a_message_that_google_refuses(account, google, clock, caplog):
    """It isn't tried again, and the next has all its time. The log says it."""
    ctx, _ = ctx_of(started())
    google.answers = [REFUSED, UNREACHED, OK]
    with pytest.raises(MailNotSent, match="refused this email"):
        ctx.mail.send(**HELLO)
    ctx.mail.send(**HELLO)
    assert clock == [5] and len(google.bodies) == 3
    words = gmail_api.WORDS["refused_message"]
    assert warnings_of(caplog) == [f"An email was not sent. {words}"]


def test_a_message_that_surely_was_not_sent_is_tried_again(account, google, clock):
    """Google's own pause counts, and the job shows that it is alive."""
    ctx, events = ctx_of(started())
    google.answers = [UNREACHED, (429, {}, {"Retry-After": "20"}), OK]
    ctx.mail.send(**HELLO)
    assert clock == [5, 20] and len(google.bodies) == 3
    assert events[0] == Heartbeat()


def test_trying_ends_within_a_minute(account, google, clock):
    """The next messages get one try each until one gets through: a job with
    many must not take hours to fail."""
    ctx, _ = ctx_of(started())
    google.answers = [UNREACHED]
    with pytest.raises(MailNotSent, match="not sent"):
        ctx.mail.send(**HELLO)
    assert sum(clock) <= 60 and len(google.bodies) == 12
    # The last of them have no more than what is left of the minute.
    assert google.seconds[0] > 29 and google.seconds[-1] < 6
    for _ in range(3):
        with pytest.raises(MailNotSent):
            ctx.mail.send(**HELLO)
    assert len(google.bodies) == 15
    google.answers = [OK, UNREACHED, OK]
    ctx.mail.send(**HELLO)
    ctx.mail.send(**HELLO)
    assert len(google.bodies) == 18


def test_a_long_pause_is_not_waited_for(account, google, clock):
    """Google asks for more than the message's minute."""
    ctx, _ = ctx_of(started())
    google.answers = [(429, {}, {"Retry-After": "300"})]
    with pytest.raises(MailNotSent):
        ctx.mail.send(**HELLO)
    assert clock == [] and len(google.bodies) == 1


@pytest.mark.parametrize("preview", [True, False])
def test_a_job_can_not_write_to_the_whole_parish(account, google, monkeypatch, preview):
    """Neither in one message nor in many, and a Preview shows it."""
    assert jobs_context.MOST_MESSAGES == 300
    monkeypatch.setattr(jobs_context, "MOST_MESSAGES", 3)
    ctx, _ = ctx_of(previewed() if preview else started())
    people = [f"p{n}@example.org" for n in range(51)]
    with pytest.raises(ValueError, match="at most 50"):
        ctx.mail.send(to=people[:30], cc=people[30:], subject="Hi", text="Hello")
    for _ in range(3):
        ctx.mail.send(to=people[:50], subject="Hi", text="Hello")
    with pytest.raises(StepFailed, match="more than 3 emails"):
        ctx.mail.send(**HELLO)
    assert len(google.bodies) == (0 if preview else 3)
    assert jobs_context.MAIL_SECONDS == 60
