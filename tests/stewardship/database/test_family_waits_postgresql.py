"""What a Family's request does behind a held work lock or a settings change (#3753).

Real HTTP requests, with a second connection that really holds the lock.
"""

import logging
from contextlib import ExitStack, contextmanager
from copy import deepcopy
from dataclasses import replace
from threading import Event, Thread, Timer
from uuid import uuid4

import pytest
from django.db import connection, connections, transaction
from django.test import Client

from parishkit.stewardship import family_waits
from parishkit.stewardship.accounts import configuration_installation
from parishkit.stewardship.accounts.limiting import Limiter
from parishkit.stewardship.audit.models import OperationalLog
from parishkit.stewardship.campaigns.credential_models import FamilyCampaign
from parishkit.stewardship.campaigns.work_locks import (
    WORK_ORDER_LOCK,
    WorkOrderBusy,
    work_transaction,
)
from parishkit.stewardship.jobs.operational_models import OperationalIncident
from parishkit.stewardship.responses.models import (
    FamilyFormBaseline,
    Submission,
    SubmissionReceiptOccurrence,
)

from .activation_builders import activation_window, errors
from .campaign_builders import change
from .credential_builders import family_link
from .response_builders import answers_for, load_form, login, post
from .role_grants import web_login

pytestmark = pytest.mark.django_db(transaction=True)
WORK_LOCK = ("SELECT pg_advisory_xact_lock(%s,%s)", WORK_ORDER_LOCK)
CONFIGURATION_ROW = ("SELECT id FROM stewardship_system_configuration FOR UPDATE", [])


@pytest.fixture(autouse=True)
def short_limits(monkeypatch):
    """One second for the lock, and no durable entry yet from this process."""
    monkeypatch.setattr(family_waits, "LOCK_SECONDS", 1)
    monkeypatch.setattr(family_waits, "_ended", family_waits._Ended())


@contextmanager
def held(statement=WORK_LOCK, *, seconds=None):
    """Another connection holds the lock for the block, or for ``seconds``.

    Yields the event that lets it go sooner."""
    taken, release = Event(), Event()

    def hold():
        """One transaction on this thread's own connection."""
        try:
            with transaction.atomic(), connection.cursor() as cursor:
                cursor.execute(*statement)
                taken.set()
                release.wait(60)
        finally:
            connections.close_all()

    holder = Thread(target=hold, daemon=True)
    holder.start()
    assert taken.wait(10)
    timer = Timer(seconds, release.set) if seconds else None
    if timer:
        timer.start()
    try:
        yield release
    finally:
        release.set()
        holder.join(10)
        if timer:
            timer.cancel()


def submit(harness, form):
    """Post the form's own answers, as the page does."""
    body = {"baseline": form["baseline"], "answers": answers_for(form)}
    return post(harness.client, "/family/submit", body)


def lock_timeout():
    """The limit in force on this connection now."""
    with connection.cursor() as cursor:
        cursor.execute("SELECT current_setting('lock_timeout')")
        return cursor.fetchone()[0]


def waiting():
    """How many connections wait for the work lock now."""
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT count(*) FROM pg_locks WHERE locktype='advisory' "
            "AND classid=%s AND objid=%s AND objsubid=2 AND NOT granted",
            WORK_ORDER_LOCK,
        )
        return cursor.fetchone()[0]


def test_an_ended_submit_saved_nothing_and_the_same_answers_go_through(
    live_response_service, caplog
):
    """The Family presses Submit again with the same form, once."""
    harness = live_response_service
    form = load_form(harness)
    with web_login():
        with held(), caplog.at_level(logging.INFO):
            for _ in range(2):
                refused = submit(harness, form)
                assert refused.status_code == 503
                assert refused.json() == {"error": "temporarily_unavailable"}
        assert not Submission.objects.exists()
        assert FamilyFormBaseline.objects.get(pk=form["baseline"]).state == "open"
        accepted = submit(harness, form)
        assert accepted.status_code == 200 and accepted.json()["accepted"]
        # The accepted form cannot be sent a second time.
        assert submit(harness, form).status_code == 403
    assert (
        Submission.objects.count() == SubmissionReceiptOccurrence.objects.count() == 1
    )
    # Two refusals: a line each, one entry, no error, no incident.
    named = [
        record.extra["timeout"]
        for record in caplog.records
        if getattr(record, "extra", {}).get("timeout")
    ]
    assert named == ["family_submit_lock"] * 2
    assert not errors(caplog)
    entry = OperationalLog.objects.get()
    assert (entry.event, entry.level) == ("task_timed_out", "WARNING")
    assert entry.context == {
        "what": "lock_timeout",
        "limit_seconds": 1,
        "elapsed_seconds": 1,
        "count": 1,
    }
    assert not OperationalIncident.objects.exists()


def test_an_ended_opening_leaves_no_form_and_opens_on_the_next_try(response_service):
    harness = response_service
    before = FamilyFormBaseline.objects.count()
    with held():
        refused = post(harness.client, "/family/form", {})
    assert refused.status_code == 503
    assert refused.json() == {"error": "temporarily_unavailable"}
    assert FamilyFormBaseline.objects.count() == before
    assert load_form(harness)["baseline"]


def test_a_submit_that_has_the_lock_is_never_ended_by_the_limit(
    live_response_service,
):
    """The border is the lock's grant: a later wait, on a row, for longer than
    the limit, ends nothing and the response is saved."""
    harness = live_response_service
    form = load_form(harness)
    with held(CONFIGURATION_ROW, seconds=2):
        started = family_waits.monotonic()
        accepted = submit(harness, form)
        elapsed = family_waits.monotonic() - started
    assert accepted.status_code == 200 and accepted.json()["accepted"]
    assert elapsed > 1.5 > family_waits.LOCK_SECONDS
    assert Submission.objects.count() == 1


def test_every_other_caller_still_waits_without_a_limit():
    """A send, a refresh, an upgrade: the lock's own function has no limit."""
    with held(seconds=1.5):
        started = family_waits.monotonic()
        with work_transaction():
            assert lock_timeout() == "0"
        assert family_waits.monotonic() - started > 1.2


def test_the_limit_leaves_no_trace_on_the_connection():
    """Granted or ended, the earlier value is back for the next statement, and
    a caller's transaction around an ended wait can go on."""
    with connection.cursor() as cursor:
        cursor.execute("SET lock_timeout='7s'")
    try:
        with work_transaction(wait_seconds=1):
            assert lock_timeout() == "7s"
        assert lock_timeout() == "7s"
        with held(), transaction.atomic():
            limited = work_transaction(wait_seconds=1)
            with pytest.raises(WorkOrderBusy) as ended, limited:
                pytest.fail("The lock is held elsewhere.")
            assert lock_timeout() == "7s"
        assert ended.value.limit == 1 <= ended.value.elapsed < 5
        assert lock_timeout() == "7s"
    finally:
        with connection.cursor() as cursor:
            cursor.execute("RESET lock_timeout")


@pytest.mark.parametrize("step", ["page", "code", "link", "shell", "form", "submit"])
def test_every_step_waits_out_a_settings_change(live_response_service, caplog, step):
    """Only the step itself is sent during the change, so each case fails when
    that one request does not wait."""
    harness = live_response_service
    client = Client(enforce_csrf_checks=True)
    client.get("/")
    code = {
        "code": harness.code,
        "csrfmiddlewaretoken": client.cookies["pk_family_csrf"].value,
    }
    family = FamilyCampaign.objects.get(campaign=harness.campaign, family_duid=1)
    link = "/access/" + family_link(harness.rings, family)
    form = load_form(harness) if step == "submit" else None
    send, status = {
        "page": (lambda: client.get("/"), 200),
        "code": (lambda: client.post("/", code), 302),
        "link": (lambda: client.get(link), 302),
        "shell": (lambda: harness.client.get("/family/"), 200),
        "form": (lambda: post(harness.client, "/family/form", {}), 200),
        "submit": (lambda: submit(harness, form), 200),
    }[step]
    with (
        caplog.at_level(logging.INFO),
        activation_window(harness.service.store, waited_out=True),
    ):
        response = send()
    assert response.status_code == status, response.content
    if status == 302:
        assert response["Location"] == "/family/"
    assert Submission.objects.count() == (step == "submit")
    assert not errors(caplog)


def test_a_change_that_begins_during_the_read_is_waited_out_too(
    live_response_service, monkeypatch, caplog
):
    """The new file is selected between a Submit's two reads of the manifest."""
    harness = live_response_service
    form = load_form(harness)
    real, windows = configuration_installation.intake_base, ExitStack()

    def switching(digest):
        """The first full read, during which the installer selects the file."""
        result = real(digest)
        monkeypatch.setattr(configuration_installation, "intake_base", real)
        window = activation_window(harness.service.store, waited_out=True)
        windows.enter_context(window)
        return result

    monkeypatch.setattr(configuration_installation, "intake_base", switching)
    with windows, caplog.at_level(logging.INFO):
        accepted = submit(harness, form)
    assert configuration_installation.intake_base is real
    assert accepted.status_code == 200 and accepted.json()["accepted"]
    assert Submission.objects.count() == 1
    assert not errors(caplog)


def test_two_copies_of_one_submit_waiting_together_save_once(
    live_response_service, monkeypatch
):
    """The page's Submit and a second press after a lost answer, both waiting."""
    monkeypatch.setattr(family_waits, "LOCK_SECONDS", 20)
    harness = live_response_service
    form = load_form(harness)
    answers = []

    def send():
        """One copy on its own connection, with the same cookies."""
        try:
            client = Client(enforce_csrf_checks=True)
            client.cookies = deepcopy(harness.client.cookies)
            answers.append(submit(replace(harness, client=client), form).status_code)
        finally:
            connections.close_all()

    copies = [Thread(target=send, daemon=True) for _ in range(2)]
    with held():
        for copy in copies:
            copy.start()
        deadline = family_waits.monotonic() + 10
        while waiting() < 2:
            assert family_waits.monotonic() < deadline, "Both never waited."
            Event().wait(0.02)
    for copy in copies:
        copy.join(20)
    assert sorted(answers) == [200, 403]
    assert (
        Submission.objects.count() == SubmissionReceiptOccurrence.objects.count() == 1
    )


def test_a_code_refused_by_a_change_is_no_wrong_code(
    live_response_service, monkeypatch
):
    monkeypatch.setattr(family_waits, "CHANGE_SECONDS", 0.5)
    counted = []
    monkeypatch.setattr(
        Limiter, "failed", lambda self, *args, **kwargs: counted.append(args)
    )
    real = Limiter.counters

    def counters(self, entries, *, failure=False):
        """Note a counted failure; the check itself stays the real one."""
        if failure:
            counted.append(entries)
        return real(self, entries, failure=failure)

    monkeypatch.setattr(Limiter, "counters", counters)
    client = Client(enforce_csrf_checks=True)
    client.get("/")
    token = client.cookies["pk_family_csrf"].value
    body = {"code": live_response_service.code, "csrfmiddlewaretoken": token}
    with activation_window(live_response_service.service.store):
        assert client.post("/", body).status_code == 503
    assert counted == []
    assert client.post("/", body).status_code == 302


def test_a_change_that_outlasts_the_wait_refuses_and_saves_nothing(
    live_response_service, monkeypatch, caplog
):
    monkeypatch.setattr(family_waits, "CHANGE_SECONDS", 0.5)
    harness = live_response_service
    form = load_form(harness)
    with activation_window(harness.service.store), caplog.at_level(logging.INFO):
        refused = submit(harness, form)
    assert refused.status_code == 503 and refused["Retry-After"]
    assert refused.json() == {"error": "temporarily_unavailable"}
    assert not errors(caplog)
    assert not Submission.objects.exists()
    assert not OperationalLog.objects.exists()
    assert submit(harness, form).json()["accepted"]


def test_a_real_change_behind_a_send_lets_a_family_sign_in(
    live_response_service, monkeypatch
):
    """The change waits for the lock that a send holds, with the old file still
    selected (#4091); the code waits behind both."""
    monkeypatch.setattr(family_waits, "LOCK_SECONDS", 10)
    harness = live_response_service
    store = harness.service.store
    base = store.active()
    parish = base.document()["sections"]["parish"][0]["id"]
    outcome = []

    def apply():
        """The installer's own path, on its own connection."""
        try:
            outcome.append(
                change(
                    store,
                    base,
                    uuid4(),
                    [
                        {
                            "operation": "update",
                            "section": "parish",
                            "id": parish,
                            "values": {"name": "Renamed Sample Parish"},
                        }
                    ],
                ).state
            )
        finally:
            connections.close_all()

    client = Client(enforce_csrf_checks=True)
    assert client.get("/").status_code == 200
    with held() as release:
        installer = Thread(target=apply, daemon=True)
        installer.start()
        deadline = family_waits.monotonic() + 10
        while not waiting():
            assert family_waits.monotonic() < deadline, "The change does not wait."
            Event().wait(0.02)
        assert store.active() == base
        Timer(0.3, release.set).start()
        _, signed_in = login(harness.code)
        installer.join(10)
    assert outcome == ["applied"]
    assert signed_in.status_code == 302
