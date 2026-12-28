"""The site keeps working when the server's clock was set back an hour (#4106)."""

# ruff: noqa: F811

from datetime import timedelta

import pytest
from django.db import DatabaseError, connection, connections, transaction
from django.db.models import F
from django.db.models.functions import Now
from django.test import Client

from parishkit import parishsoft_transport
from parishkit.stewardship.accounts.models import PortalSession, PortalUser
from parishkit.stewardship.accounts.sessions import database_now as database_clock
from parishkit.stewardship.audit.models import OperationalLog
from parishkit.stewardship.campaigns.credential_models import (
    FamilyCampaign,
    FamilySession,
)
from parishkit.stewardship.campaigns.work_locks import work_transaction
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.jobs.models import TaskRun
from parishkit.stewardship.jobs.ownership import TaskClaim, database_now
from parishkit.stewardship.jobs.storage import _status
from parishkit.stewardship.responses.models import FamilyFormBaseline, Submission
from parishkit.stewardship.runtime_background import bind_authority
from parishkit.stewardship.source import refreshing
from parishkit.stewardship.source.cursors import refresh_cursor
from parishkit.stewardship.source.leases import (
    SourceLeaseUnavailable,
    acquire_source,
    follow_clock,
    release_source,
    renew_source,
)
from parishkit.stewardship.source.models import SourceMutationLease
from parishkit.stewardship.source.outcomes import admit_refresh_metadata
from parishkit.stewardship.source.requests import TASK_TYPE
from parishkit.stewardship.source.snapshot_models import SourceCurrent, SourceSnapshot

from .auth_builders import (  # noqa: F401
    auth_service,
    google,
    signed_in,
    unguarded,
)
from .campaign_builders import campaign_clock
from .clock_jumps import HOUR, set_back
from .earlier_guards import FILES, definition_before
from .refresh_harness import Refreshes
from .response_builders import (  # noqa: F401
    answers_for,
    live_response_service,
    load_form,
    login,
    post,
    response_service,
    revisit,
)
from .role_grants import web_login
from .source_builders import (
    command,
    delay,
    fake_provider,
    pages,
    run,
    running_source_task,
)
from .task_logins import task_login

pytestmark = pytest.mark.django_db(transaction=True)

# The campaign's own dates are also in its settings document, so its clock is
# moved (``campaign_clock``), not they.
DATES = ("starts_at", "ends_at", "due_at")


@pytest.fixture(params=[HOUR])
def open_form(live_response_service, request):
    """A Family's open form, a moment before the clock is set back an hour.

    The Family has submitted once before, so its earlier answers and the report
    totals that they asked for are later than the clock too.
    """
    harness, seconds = live_response_service, request.param
    now = harness.campaign.active_configuration.starts_at + timedelta(days=3)
    with campaign_clock(now), web_login():
        harness.client, _ = login(harness.code)
        assert harness.client.get("/family/").status_code == 200
        assert submit(harness, load_form(harness)).status_code == 200
        form = revisit(harness)
        assert harness.client.get("/family/").status_code == 200
        assert beat(harness.client, "/family/keepalive").status_code == 200
    set_back(seconds, skip=DATES)
    with campaign_clock(now - timedelta(seconds=seconds)), web_login():
        harness.client.raise_request_exception = False
        yield harness, form
    connections.close_all()


def beat(client, path, **fields):
    """Post the page's own small request, with its CSRF token in the header."""
    token = client.cookies["pk_family_csrf"].value
    if fields:
        return client.post(path, fields, HTTP_X_CSRFTOKEN=token)
    return client.post(
        path, b"", content_type="application/json", HTTP_X_CSRFTOKEN=token
    )


def visits_kept():
    """Whether every Family visit was recorded; no page shows a failure."""
    failed = OperationalLog.objects.filter(event="family_engagement_failed")
    return not failed.exists()


def submit(harness, form):
    """Submit the form as it stands."""
    body = {"baseline": form["baseline"], "answers": answers_for(form)}
    return post(harness.client, "/family/submit", body)


@pytest.mark.parametrize("open_form", [HOUR, 24 * HOUR], indirect=True)
def test_a_familys_open_form_is_submitted(open_form):
    harness, form = open_form
    assert submit(harness, form).status_code == 200
    assert Submission.objects.count() == 2


def test_a_family_goes_on_in_its_session(open_form):
    harness, _ = open_form
    assert harness.client.get("/family/").status_code == 200
    assert beat(harness.client, "/family/keepalive").status_code == 200
    kept = FamilySession.objects.get(last_keepalive_at__isnull=False)
    assert kept.last_keepalive_at <= database_clock()
    assert beat(harness.client, "/family/presence", section="census").status_code == 200
    form = load_form(harness)
    assert submit(harness, form).status_code == 200
    assert visits_kept()


def test_a_family_signs_in_again(open_form):
    harness, _ = open_form
    harness.client, answer = login(harness.code, harness.client)
    assert answer.status_code == 302
    assert submit(harness, load_form(harness)).status_code == 200
    assert visits_kept()


def test_a_family_signs_out(open_form):
    harness, _ = open_form
    assert beat(harness.client, "/family/logout").status_code == 302


def test_an_administrator_signs_in_again(auth_service, google):
    """The old session ends, as its limits can't be judged; a new one works."""
    client, answer = signed_in()
    assert answer.status_code == 302
    client.raise_request_exception = False
    set_back()
    ended = client.get("/admin/")
    assert ended.status_code == 302
    assert ended["Location"].startswith("/admin/login")
    assert PortalSession.objects.get().revoked_at is not None
    again, answer = signed_in()
    assert answer.status_code == 302
    assert again.get("/admin/").status_code == 200
    same, answer = signed_in(client)
    assert answer.status_code == 302
    assert same.get("/admin/").status_code == 200
    now = database_clock()
    for row in PortalSession.objects.filter(revoked_at=None):
        assert row.authenticated_at <= now
    assert signed_in(Client(enforce_csrf_checks=True))[1].status_code == 302


def refreshed(parish, monkeypatch, *, at=None, receipt=None):
    """Run one refresh; the clock is set back before its request number ``at``."""
    fake_provider(monkeypatch, pages())
    answer, asked = parishsoft_transport._exchange, []

    def exchange(payload, **kwargs):
        """ParishSoft's answer, with the clock set back before one of them."""
        asked.append(payload)
        if len(asked) == at:
            set_back()
        return answer(payload, **kwargs)

    def cursor(*, started_at, **values):
        """The refresh holds its start in memory, which ``set_back`` can't move."""
        moved = timedelta(seconds=HOUR if at else 0)
        return refresh_cursor(started_at=started_at + moved, **values)

    monkeypatch.setattr(parishsoft_transport, "_exchange", exchange)
    monkeypatch.setattr(refreshing, "refresh_cursor", cursor)
    receipt = receipt or command()
    with task_login(ServiceRole.WORKER, reconnect=True):
        bound = bind_authority({TASK_TYPE: parish.compiled}, parish.store)[TASK_TYPE]
        run(receipt, bound)
    return TaskRun.objects.get(pk=receipt.task_root_id)


@pytest.fixture
def parish(tmp_path, monkeypatch):
    """A parish whose first refresh has just ended, its last request included."""
    SourceMutationLease.objects.get_or_create(singleton=True)
    SourceCurrent.objects.get_or_create(singleton=True)
    value = Refreshes(tmp_path, monkeypatch)
    delay(2.05)
    return value


def test_a_running_refresh_and_the_next_one_finish(parish, monkeypatch):
    row = refreshed(parish, monkeypatch, at=4)
    assert row.state == "succeeded"
    done = SourceSnapshot.objects.get(task_id=row.pk)
    assert (done.state, done.completed_at) == ("promoted", done.started_at)
    assert done.promoted_at == done.completed_at
    # The second refresh finds the Family changed within the hour.
    assert FamilyCampaign.objects.filter(email_eligible=True).update(
        email_eligible=False, email_deliverable=False, version=F("version") + 1
    )
    delay(2.05)
    row = refreshed(parish, monkeypatch)
    assert row.state == "succeeded"
    assert SourceCurrent.objects.get().snapshot.task_id == row.pk
    # Its change keeps the later time that was stored before the step.
    changed = FamilyCampaign.objects.filter(email_eligible=True)
    assert changed.filter(eligibility_changed_at__gt=database_clock()).exists()


def test_a_refresh_waits_only_for_what_was_left_before_the_step(parish, monkeypatch):
    """The last request's safety time, two seconds here, is kept, not an hour."""
    lease = SourceMutationLease.objects.get()
    left = lease.external_deadline - lease.updated_at
    set_back()
    receipt = command()
    status = _status(TaskRun.objects.get(pk=receipt.task_root_id))
    with work_transaction():
        assert admit_refresh_metadata("hint", status)
    row = refreshed(parish, monkeypatch, receipt=receipt)
    assert row.state in {"retry_wait", "succeeded"}
    lease.refresh_from_db()
    if row.state == "succeeded":
        return  # A slow machine: the two seconds had passed.
    assert lease.external_deadline - lease.updated_at <= left
    with work_transaction():
        assert lease.external_deadline <= database_now() + left
    delay(2.05)
    with unguarded():
        TaskRun.objects.filter(pk=row.pk).update(not_before=row.created_at)
    assert refreshed(parish, monkeypatch, receipt=receipt).state == "succeeded"


# What each changed guard still refuses.


def refuses(message, change):
    """``change`` is refused by the guard whose words are ``message``."""
    with pytest.raises(DatabaseError, match=message), transaction.atomic():
        change()


def moved(lease, **others):
    """The step back that ``follow_clock`` writes, with ``others`` changed."""
    back = F("updated_at") - Now()
    names = ("acquired_at", "heartbeat_at", "expires_at", "external_deadline")
    values = {name: F(name) - back for name in names} | others
    return lambda: SourceMutationLease.objects.filter(pk=lease.pk).update(
        version=F("version") + 1, **values
    )


def test_the_source_lease_moves_back_only_with_the_clock(parish):
    lease = SourceMutationLease.objects.get()
    refuses("Source fence transition", moved(lease))
    set_back()
    hour = timedelta(seconds=HOUR)
    refuses("Source fence", moved(lease, external_deadline=None))
    refuses("Source fence", moved(lease, external_deadline=Now() - hour))
    refuses("Source fence", moved(lease, task_fence=F("task_fence") + 1))
    moved(lease)()
    refuses("Source fence", moved(lease))


def test_a_live_source_owner_is_not_replaced_after_the_step(parish):
    owner, other = running_source_task(), running_source_task()
    claim = acquire_source(**owner, phase="full")
    set_back()
    proof = TaskClaim(other["task_id"], other["task_fence"], other["worker_id"])
    follow_clock(proof)
    with pytest.raises(SourceLeaseUnavailable):
        acquire_source(**other, phase="full")
    renew_source(claim)
    release_source(claim)


def test_a_form_never_ends_before_it_began(open_form):
    row = FamilyFormBaseline.objects.get(state="open")
    earlier = row.created_at - timedelta(seconds=1)

    def end(instant):
        """End the form at ``instant``, as the web login."""
        with work_transaction():
            FamilyFormBaseline.objects.filter(pk=row.pk).update(
                state="cancelled", ended_at=instant, version=F("version") + 1
            )

    refuses("immutable", lambda: end(row.created_at))
    set_back(-HOUR, skip=DATES)
    earlier -= timedelta(seconds=HOUR)
    refuses("family_baseline_state_shape", lambda: end(earlier))


def test_a_verification_is_still_stamped_in_its_own_transaction(auth_service, google):
    signed_in()
    user = PortalUser.objects.get(google_subject=google[0]["sub"])

    def claim(instant, email="other@example.org"):
        """Change the address with a verification dated ``instant``."""
        PortalUser.objects.filter(pk=user.pk).update(
            email=email, verified_at=instant, version=F("version") + 1
        )

    words = "fresh verification"
    refuses(words, lambda: claim(user.verified_at))
    set_back()
    user.refresh_from_db()
    refuses(words, lambda: claim(user.verified_at))
    refuses(words, lambda: claim(user.verified_at + timedelta(seconds=1)))
    refuses(words, lambda: claim(database_clock() - timedelta(minutes=1)))

    def twice():
        """The second change in one transaction needs a later stamp."""
        claim(instant := database_clock())
        claim(instant, email="third@example.org")

    refuses(words, twice)


def test_a_task_older_than_the_step_renews_only_a_short_lease(parish):
    task = running_source_task()
    row = TaskRun.objects.get(pk=task["task_id"])

    def renew(heartbeat, seconds):
        """The worker's own renewal, with its times given."""
        TaskRun.objects.filter(pk=row.pk).update(
            action="heartbeat",
            actor_id=task["worker_id"],
            heartbeat_at=heartbeat,
            lease_expires_at=Now() + timedelta(seconds=seconds),
            version=F("version") + 1,
        )

    words = "Invalid task lease interval"
    refuses(words, lambda: renew(row.created_at - timedelta(seconds=1), 60))
    set_back()
    refuses(words, lambda: renew(Now(), 301))
    renew(Now(), 60)


# The migration itself.

NUMBER = "0292"
FILE = "0292_clock_set_back.sql"
# Those of its six guards that an earlier frozen file holds.
EARLIER = (
    "stewardship_family_baseline_guard_v1",
    "stewardship_family_engagement_guard_v1",
    "stewardship_portal_user_mutable_v1",
    "stewardship_source_snapshot_guard",
)


def installed(cursor):
    """The text of every guard of EARLIER as the database has it."""
    cursor.execute(
        "SELECT string_agg(prosrc, '' ORDER BY proname) FROM pg_proc "
        "WHERE proname=ANY(%s)",
        [list(EARLIER)],
    )
    return cursor.fetchone()[0]


def migration():
    """The frozen file."""
    return (FILES / "migrations" / FILE).read_text(encoding="utf-8")


def test_the_migration_replaces_the_earlier_guards():
    with transaction.atomic(), connection.cursor() as cursor:
        after = installed(cursor)
        for name in EARLIER:
            cursor.execute(definition_before(NUMBER, name))
        assert "#4106" in after and "#4106" not in installed(cursor)
        cursor.execute(migration())
        assert installed(cursor) == after
        transaction.set_rollback(True)


CHECK = "DO $check$"
TASK = "stewardship_task_state_v1"


@pytest.mark.parametrize(
    "old,new,message",
    [
        ("NEW.ended_at := OLD.created_at", "NEW.ended_at := instant", "as written"),
        (CHECK, f"ALTER FUNCTION {TASK}() STRICT;\n{CHECK}", "owner or settings"),
        (
            CHECK,
            "ALTER TABLE stewardship_task_run DISABLE TRIGGER "
            f"stewardship_task_run_state_v1;\n{CHECK}",
            "not attached",
        ),
    ],
    ids=["body", "settings", "trigger"],
)
def test_the_migration_refuses_a_guard_it_does_not_know(old, new, message):
    assert migration().count(old) == 1
    text = migration().replace(old, new)
    with (
        pytest.raises(DatabaseError, match=message),
        transaction.atomic(),
        connection.cursor() as cursor,
    ):
        cursor.execute(text)
