"""Retrying a failed start or close of the campaign (#4074).

The task's page on Background work offers Retry only while the retry would do
something, and otherwise says why not; the retry then does what an undisturbed
task does. Until it has, Finish the campaign names the failed close and leads to
its task. Everything runs as the exact web login, which SQL lets create such a
task only as the retry of a failed one (migration 0290).
"""

import re
from contextlib import contextmanager
from datetime import timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from django.db import DatabaseError, connection, transaction
from django.urls import reverse

from parishkit.stewardship.accounts import admin_context
from parishkit.stewardship.accounts import admin_navigation as navigation
from parishkit.stewardship.campaigns.boundary_production import (
    TASK_TYPE,
    produce_boundaries,
)
from parishkit.stewardship.campaigns.boundary_retry import failed_close
from parishkit.stewardship.campaigns.lifecycle import Action
from parishkit.stewardship.campaigns.models import Campaign, CampaignBoundaryOccurrence
from parishkit.stewardship.jobs.models import TaskRun
from parishkit.stewardship.jobs.scheduler import scheduler_session
from parishkit.stewardship.jobs.storage import _status

from ..error_page_ways import ways
from ..policy_factory import address
from .admin_cli_helpers.task_retry import approved_by_browser
from .auth_builders import signed_in, unguarded
from .campaign_builders import add_draft, campaign_clock, change, command
from .earlier_guards import FILES, definition_before
from .task_logins import web_login
from .taskrun_builders import act, new
from .test_admin_generic_mail_postgresql import retry_form, runner
from .test_admin_generic_test_sends_postgresql import rings
from .test_boundary_tasks_postgresql import run
from .test_export_views_postgresql import post

pytestmark = pytest.mark.django_db(transaction=True)

FINISH = "/admin/campaign/finish/"
PAGE = {"HTTP_ACCEPT": "text/html", "HTTP_SEC_FETCH_MODE": "navigate"}


def fail(item):
    """End a boundary's task as its last failed try does."""
    task = _status(TaskRun.objects.get(pk=item.task_root_id))
    act(act(task, "claim"), "permanent_failure")
    return item


@pytest.fixture
def overdue(auth_service, google, monkeypatch):
    """A live campaign an hour past its end, its start and close both failed."""
    store = auth_service.store
    add_draft(store, store.active(), uuid4())
    campaign = Campaign.objects.select_related("active_configuration").get()
    dates = campaign.active_configuration
    with campaign_clock(dates.starts_at - timedelta(days=1)):
        command(campaign, uuid4(), Action.ACTIVATE)
    late = dates.ends_at + timedelta(hours=1)
    # The menu compares the end with the wall clock before it reads anything.
    monkeypatch.setattr(admin_context, "timezone", SimpleNamespace(now=lambda: late))
    with campaign_clock(late):
        with scheduler_session() as guard:
            start, close = (fail(item) for item in produce_boundaries(guard))
        browser, response = signed_in()
        assert response.status_code == 302
        yield SimpleNamespace(
            service=auth_service,
            campaign=campaign,
            start=start,
            close=close,
            browser=browser,
        )


def page(item, task_id):
    """The task's page as the web login serves it."""
    with web_login():
        response = item.browser.get(f"/admin/system/background/{task_id}/")
    assert response.status_code == 200, response.content
    return response.content.decode()


def key_of(html):
    """The retry's command id that the page's form carries, or None."""
    found = re.search(r'name="command_id" value="([a-f0-9-]+)"', html)
    return found and found[1]


def send(item, task_id, key, browser=None):
    """Post the page's Retry."""
    path = reverse("admin:retry_campaign_boundary", args=[task_id])
    with web_login():
        return post(browser or item.browser, path, {"command_id": key})


def test_a_retried_close_closes_the_campaign_once(overdue):
    """The page's Retry queues one more run, which starts and closes the campaign
    in order; the same press again is the same retry, also once it is done."""
    task = overdue.close.task_root_id
    html = page(overdue, task)
    assert "Retry closing the campaign" in html
    key = key_of(html)
    first = send(overdue, task, key)
    assert first.status_code == 302, first.content
    assert send(overdue, task, key)["Location"] == first["Location"]
    child = TaskRun.objects.get(parent_id=task)
    assert (child.state, child.action) == ("queued", "explicit_retry")
    assert first["Location"] == f"/admin/system/background/{child.pk}/"
    before = page(overdue, task)
    assert key_of(before) is None and "View the latest retry" in before
    assert run(SimpleNamespace(task_root_id=child.pk))
    overdue.campaign.refresh_from_db()
    assert overdue.campaign.state == "closed"
    child.refresh_from_db()
    assert child.state == "succeeded"
    assert send(overdue, task, key)["Location"] == first["Location"]
    assert TaskRun.objects.filter(task_type=TASK_TYPE).count() == 3


def test_a_retried_start_after_the_end_closes_the_campaign_too(overdue):
    """A start retried once the campaign has ended leaves it closed; the failed
    close then has nothing left to do, and its page says so."""
    task = overdue.start.task_root_id
    html = page(overdue, task)
    assert "Retry starting the campaign" in html
    assert send(overdue, task, key_of(html)).status_code == 302
    child = TaskRun.objects.get(parent_id=task)
    assert run(SimpleNamespace(task_root_id=child.pk))
    overdue.campaign.refresh_from_db()
    assert overdue.campaign.state == "closed"
    close = page(overdue, overdue.close.task_root_id)
    assert key_of(close) is None
    assert "The campaign has closed since, so this task has nothing left" in close


def signed_in_as(item, google, role):
    """Another person's browser, signed in with ``role``."""
    store, email = item.service.store, f"{role}@example.org"
    record = address(email, roles=(role,))
    operation = {"operation": "add", "section": "login_rules", **record}
    change(store, store.active(), uuid4(), [operation])
    google[0].update(email=email, sub=f"synthetic-boundary-{role}")
    browser, response = signed_in()
    assert response.status_code == 302
    return browser


def test_a_second_administrators_press_is_refused(overdue, google):
    """Two Administrators press Retry on the same page: one run, and one 409.
    Nor does the first one's own request, sent by the other, count as theirs."""
    task = overdue.close.task_root_id
    other = SimpleNamespace(browser=signed_in_as(overdue, google, "administrator"))
    mine, theirs = key_of(page(overdue, task)), key_of(page(other, task))
    assert None not in (mine, theirs) and mine != theirs
    assert send(overdue, task, mine).status_code == 302
    assert send(other, task, theirs).status_code == 409
    assert send(other, task, mine).status_code == 400
    child = TaskRun.objects.get(parent_id=task)
    root = TaskRun.objects.get(pk=task)
    assert child.initiated_by_id is not None and root.initiated_by_id is None


def test_a_retry_that_fails_can_be_retried_again(overdue):
    """The retry has all its tries before it; once it fails too, only its own
    page offers Retry, and Finish the campaign leads to it."""
    task = overdue.close.task_root_id
    assert TaskRun.objects.get(pk=task).attempt == 1
    assert send(overdue, task, key_of(page(overdue, task))).status_code == 302
    child = TaskRun.objects.get(parent_id=task)
    assert (child.attempt, child.retry_sequence) == (0, 1)
    fail(SimpleNamespace(task_root_id=child.pk))
    assert key_of(page(overdue, task)) is None
    key = key_of(page(overdue, child.pk))
    assert key is not None
    _, body = finish(overdue)
    url = f"/admin/system/background/{child.pk}/"
    assert ways(body)[1:] == [("secondary", url, "Go to the failed task")]
    # The first run's page is out of date by now.
    assert send(overdue, task, str(uuid4())).status_code == 409
    assert send(overdue, child.pk, key).status_code == 302
    again = TaskRun.objects.get(parent_id=child.pk)
    assert (again.root_id, again.attempt, again.retry_sequence) == (task, 0, 2)


def test_the_menu_follows_the_newest_close_until_the_campaign_is_closed(overdue):
    """A changed end date's own close counts, not the one it replaced."""
    campaign = overdue.campaign.pk
    assert failed_close(campaign) == overdue.close.task_root_id
    row = CampaignBoundaryOccurrence.objects.get(pk=overdue.close.occurrence_id)
    with unguarded():
        CampaignBoundaryOccurrence.objects.filter(pk=row.pk).update(
            state="skipped", reason="boundary_replaced", completed_at=row.due_at
        )
        row.pk = uuid4()
        row.execution_revision += 1
        row.save(force_insert=True)
    assert failed_close(campaign) is None
    root = new(task_type=TASK_TYPE, domain_request_id=campaign, idempotency_key=row.pk)
    fail(SimpleNamespace(task_root_id=root.run_id))
    assert failed_close(campaign) == root.run_id
    with unguarded():
        CampaignBoundaryOccurrence.objects.filter(pk=row.pk).update(
            state="skipped", reason="not_applicable", completed_at=row.due_at
        )
    assert failed_close(campaign) is None


def test_a_replaced_close_offers_no_retry(overdue):
    """After a changed end date the old task no longer matters: the page says so,
    and a form drawn before the change is refused."""
    task = overdue.close.task_root_id
    key = key_of(page(overdue, task))
    with unguarded(), connection.cursor() as cursor:
        cursor.execute(
            "UPDATE public.stewardship_campaign_boundary SET state='skipped',"
            "reason='boundary_replaced',completed_at=statement_timestamp() "
            "WHERE id=%s",
            [overdue.close.occurrence_id],
        )
    html = page(overdue, task)
    assert key_of(html) is None
    assert "dates were changed since, so this task is no longer used" in html
    assert send(overdue, task, key).status_code == 409
    assert not TaskRun.objects.filter(parent_id=task).exists()


def test_a_held_campaign_offers_no_retry_for_now(overdue):
    """While the campaign's own go-live gate is shut the retry waits with it."""
    task = overdue.close.task_root_id
    key = key_of(page(overdue, task))
    with unguarded(), connection.cursor() as cursor:
        cursor.execute(
            "UPDATE public.stewardship_campaign_credentials SET go_live_gate=true"
        )
    html = page(overdue, task)
    assert key_of(html) is None and "Retry isn't available now" in html
    assert send(overdue, task, key).status_code == 409
    assert not TaskRun.objects.filter(parent_id=task).exists()


def test_the_site_refuses_the_retry_during_a_restore_review(overdue):
    """The access gate answers it, as every Admin page then; the retry's own check
    is in ``test_boundary_retry.py``."""
    task = overdue.close.task_root_id
    key = key_of(page(overdue, task))
    with unguarded(), connection.cursor() as cursor:
        cursor.execute(
            "UPDATE public.stewardship_system_configuration SET "
            "restore_review_required=true,restore_id=gen_random_uuid(),"
            "restore_backup_at=statement_timestamp(),"
            "restore_activated_at=statement_timestamp()"
        )
    assert send(overdue, task, key).status_code == 503
    assert not TaskRun.objects.filter(parent_id=task).exists()


def test_staff_cannot_retry(overdue, google):
    """Staff see neither the page nor its Retry."""
    task = overdue.close.task_root_id
    staff = signed_in_as(overdue, google, "staff")
    assert send(overdue, task, str(uuid4()), browser=staff).status_code == 403
    assert not TaskRun.objects.filter(parent_id=task).exists()


def test_pk_admin_posts_the_same_retry(overdue, monkeypatch, tmp_path):
    """The generic interface reads the page's form and posts it."""
    task = overdue.close.task_root_id
    cli = runner(overdue.service, monkeypatch, tmp_path, rings())
    secret = approved_by_browser(overdue.service)
    code, found, _ = cli(
        "get", "background_task_page", f"task_id={task}", secret=secret
    )
    assert code == 0, found
    offered = retry_form(found)
    assert offered["target"]["page"] == "retry_campaign_boundary"
    saved = cli.save(found, "task")
    code, landed, _ = cli(
        "post", "--from", saved, "--form", offered["id"], secret=secret
    )
    assert code == 0, landed
    child = TaskRun.objects.get(parent_id=task)
    assert landed["page"]["args"] == {"task_id": str(child.pk)}


def finish(item):
    """Finish the campaign opened by its address: its status and its page."""
    with web_login():
        response = item.browser.get(FINISH, **PAGE)
    return response.status_code, response.content.decode()


def test_finish_the_campaign_leads_to_the_failed_close(overdue):
    """While the close is failed the greyed page and the menu name it and link its
    task; a queued retry is no failure, so the usual reason is back."""
    task = overdue.close.task_root_id
    status, body = finish(overdue)
    assert status == 409
    # On the page and under the menu's entry.
    assert body.count(str(navigation.CLOSE_FAILED)) >= 2
    url = f"/admin/system/background/{task}/"
    assert ways(body)[1:] == [("secondary", url, "Go to the failed task")]
    assert send(overdue, task, key_of(page(overdue, task))).status_code == 302
    status, body = finish(overdue)
    assert status == 409
    assert str(navigation.CLOSE_FAILED) not in body
    assert f"{navigation.NOT_CLOSED}." in body


@contextmanager
def reads_of(table):
    """The statements inside that read ``table``."""
    from django.test.utils import CaptureQueriesContext

    found = []
    with CaptureQueriesContext(connection) as queries:
        yield found
    found += [query["sql"] for query in queries if table in query["sql"]]


def test_before_the_end_the_menu_reads_nothing_more(overdue, monkeypatch):
    """Home asks about the close only once the campaign's end has passed."""
    ends = overdue.campaign.active_configuration.ends_at
    with reads_of(CampaignBoundaryOccurrence._meta.db_table) as after:
        assert overdue.browser.get("/admin/").status_code == 200
    assert len(after) == 1
    early = SimpleNamespace(now=lambda: ends - timedelta(seconds=1))
    monkeypatch.setattr(admin_context, "timezone", early)
    with reads_of(CampaignBoundaryOccurrence._meta.db_table) as before:
        assert overdue.browser.get("/admin/").status_code == 200
    assert before == []


def migration():
    """Migration 0290's frozen SQL."""
    return (FILES / "migrations/0290_boundary_retry.sql").read_text(encoding="utf-8")


def creators(cursor):
    """The logins that may create a start or close."""
    cursor.execute("SELECT stewardship_task_type_creators_v1(%s)", [TASK_TYPE])
    return cursor.fetchone()[0]


def test_the_migration_replaces_the_earlier_functions():
    """On the earlier release's functions the file installs its own and checks
    them; rolled back here."""
    with transaction.atomic(), connection.cursor() as cursor:
        for name in ("task_type_creators_v1", "task_login_guard_v1"):
            cursor.execute(definition_before("0290", f"stewardship_{name}"))
        assert creators(cursor) == ["pk_stewardship_scheduler"]
        cursor.execute(migration())
        assert creators(cursor) == ["pk_stewardship_scheduler", "pk_stewardship_web"]
        transaction.set_rollback(True)


def test_the_migration_refuses_a_body_it_does_not_know():
    """Its closing check fails when a function isn't installed as written."""
    text = migration().replace(
        "NEW.retry_sequence > 0 AND", "NEW.retry_sequence >= 0 AND"
    )
    assert text != migration()
    with (
        pytest.raises(DatabaseError, match="not installed as written"),
        transaction.atomic(),
        connection.cursor() as cursor,
    ):
        cursor.execute(text)
