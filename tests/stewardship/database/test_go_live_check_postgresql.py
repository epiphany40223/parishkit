"""The Go live page's Check step while go-live is stopping (#1585 slice 2), and
its warning of a refused ParishSoft refresh (#4432).

Real setup, cleanup and link-preparation owners; only the worker runs and
their exhausted retries are driven directly. Check draws each state from
durable rows, so every assertion is a plain GET, as a browser reload is.
"""

# ruff: noqa: F811 -- imported fixtures are injected by pytest name.

from datetime import timedelta
from uuid import uuid4

import pytest
from django.db import DatabaseError, connection
from django.urls import reverse

from parishkit.parishsoft import ParishSoftAPIError
from parishkit.parishsoft_source import SourceOrganizationMismatch
from parishkit.parishsoft_transport import InvalidSourceResponse
from parishkit.stewardship import system_health
from parishkit.stewardship.accounts import go_live_progress
from parishkit.stewardship.campaigns.activation_models import (
    ProductionTokenCancellation,
    ProductionTokenPreparation,
)
from parishkit.stewardship.campaigns.activation_tasks import token_handler
from parishkit.stewardship.campaigns.production_models import (
    ProductionTransitionRequest,
)
from parishkit.stewardship.campaigns.work_locks import work_transaction
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.jobs.dispatch import execute_hint
from parishkit.stewardship.jobs.models import TaskRun
from parishkit.stewardship.jobs.operational_content import IncidentKind, IncidentLevel
from parishkit.stewardship.jobs.operational_models import OperationalIncident
from parishkit.stewardship.jobs.operational_policy import IncidentPolicy
from parishkit.stewardship.jobs.operational_storage import record_observation
from parishkit.stewardship.jobs.queues import WorkQueue
from parishkit.stewardship.jobs.storage import _status
from parishkit.stewardship.source.attempts import begin_refresh_attempt
from parishkit.stewardship.source.canonical import InvalidSourcePayload
from parishkit.stewardship.source.credentials import SourceCredential
from parishkit.stewardship.source.drop_acceptance import reviewed_counts
from parishkit.stewardship.source.drop_models import SourceDropAcceptance
from parishkit.stewardship.source.failures import settle_failed_read
from parishkit.stewardship.source.leases import acquire_source
from parishkit.stewardship.source.loading import CountCheck, DestructiveSourceChange

from .auth_builders import unguarded
from .setup_builders import CANDIDATE, wait_for_source
from .snapshots import db_snapshots  # noqa: F401
from .source_builders import command
from .task_logins import task_login, web_login
from .taskrun_builders import act
from .test_activation_views_postgresql import ready_links  # noqa: F401
from .test_critical_events_postgresql import BANNER, acknowledge
from .test_go_live_cleanup_postgresql import (  # noqa: F401
    bootstrapped,
    config_role,
    ready_cleanup,
    setup_service,
)
from .test_setup_views_postgresql import post
from .test_source_health_postgresql import publish
from .test_source_requests_postgresql import claim

pytestmark = pytest.mark.django_db(transaction=True)

CHECK = reverse("admin:go_live")


def _cancel_cleanup(login, service, campaign_id, request_id):
    """Stop go-live's cleanup through today's cancellation owner."""
    with web_login():
        page = go_live_progress.progress(login, service, campaign_id, request_id)
        return go_live_progress.control(
            login, service, campaign_id, request_id, token=page["controls"]["cancel"]
        )


def _work(task, handler):
    """Run one queued task to its end as the maintained worker would."""
    with task_login(ServiceRole.WORKER, exact=True, reconnect=True):
        assert execute_hint(
            task.pk,
            queue=WorkQueue.GENERAL,
            worker_id=uuid4(),
            handlers={task.task_type: handler},
        )


def test_check_follows_a_stop_through_failure_retry_and_end(ready_links, ready_cleanup):
    """Stop failed offers Retry stopping go-live; Check shows each state on reload.

    Prepared Family links are discarded, the discard fails after its
    retries, and go-live's cleanup is cancelled: Check shows Stop failed
    with its one primary and no Start, the retry posts in place and
    redirects to Check (no page drawn by a POST), the discard then runs as
    Stopping, and once it is done Check says when go-live stopped above its
    readiness checks.
    """
    browser, links, ring, login = ready_links
    transition = ProductionTransitionRequest.objects.get()
    with web_login():
        links.act(links.page()["prepare"])
        preparation = ProductionTokenPreparation.objects.get()
    _work(
        TaskRun.objects.get(pk=preparation.task_id), token_handler(public=ring.public)
    )
    with web_login():
        links.act(links.page()["records"][0]["controls"]["cancel"])
        cancellation = ProductionTokenCancellation.objects.get()
    act(
        act(_status(TaskRun.objects.get(pk=cancellation.task_id)), "claim"),
        "permanent_failure",
    )
    _, service, _ = ready_cleanup
    stopped = _cancel_cleanup(login, service, transition.campaign_id, transition.pk)
    assert stopped.state == "cancelled"
    with web_login():
        drawn = set()
        for _ in range(2):  # A reload shows the same state.
            check = browser.get(CHECK)
            assert check.status_code == 200, check.content
            assert check.context["state"] == "stop_failed"
            body = check.content.decode()
            assert "Stopping go-live did not finish" in body
            assert "Retry stopping go-live" in body
            assert "data-review-open" not in body
            assert body.count("data-go-live-primary") == 1
            assert "Its last attempt failed at" in body
            drawn.add(check.context["stage"].retry)
        # The same control on every read, so the live region stays the same.
        (control,) = drawn
        assert browser.post(CHECK, {"action": "retry_stop"}).status_code == 403
        retried = post(browser, CHECK, {"action": "retry_stop", "control": control})
        assert retried.status_code == 303 and retried["Location"] == CHECK
        # Sent again (an answer lost), the retry is not made twice.
        again = post(browser, CHECK, {"action": "retry_stop", "control": control})
        assert again.status_code == 303
        assert TaskRun.objects.filter(root_id=cancellation.task_id).count() == 2
        forged = {"action": "retry_stop", "control": "forged"}
        assert post(browser, CHECK, forged).status_code == 400
        check = browser.get(CHECK)
        assert check.context["state"] == "stopping"
        assert check.context["stage"].stop_kind == "links"
        body = check.content.decode()
        assert "The prepared Family links are being discarded." in body
        # Nothing to do while it runs, and the step follows it closely.
        assert "data-go-live-primary" not in body
        assert "data-live-interval" not in body
    child = TaskRun.objects.filter(root_id=cancellation.task_id).latest(
        "retry_sequence"
    )
    _work(child, token_handler(cleanup=True))
    with web_login():
        check = browser.get(CHECK)
        assert check.context["state"] != "stop_failed"
        assert check.context["stage"].stopped_at is not None
        assert b"data-go-live-stopped" in check.content
        assert b"Go-live stopped at" in check.content


@pytest.fixture
def check_browser(ready_cleanup, settings, real_limiter):
    """The setup's signed-in Administrator, on a Testing draft that is ready."""
    from django.test import Client

    from parishkit.stewardship.accounts.authentication import AuthRuntime
    from parishkit.stewardship.accounts.setup_completion import setup_is_complete

    login, service, _ = ready_cleanup
    settings.STEWARDSHIP_AUTH_RUNTIME = AuthRuntime(
        service.store, real_limiter, setup_is_complete
    )
    browser = Client(enforce_csrf_checks=True)
    browser.cookies["pk_admin"] = login.session.session_key
    # The setup's own load still keeps other refreshes out for a while.
    wait_for_source()
    return browser


CREDENTIAL = SourceCredential(CANDIDATE)
FELL = CountCheck("family", 100, 60, 25, True)
DROP = DestructiveSourceChange(
    "PRIVATE", measure="family", before=100, after=60, checks=(FELL,)
)


def failed_refresh(error, incident=None):
    """End one real full refresh with ``error``, as the worker does.

    ``incident`` is the alert that the collector opens for it within a
    minute (test_source_health_postgresql.py proves that). Returns the
    refresh's attempt.
    """
    execution = claim(command())
    with execution.effect():
        lease = acquire_source(
            task_id=execution.claim.run_id,
            task_fence=execution.claim.fence,
            worker_id=execution.claim.worker_id,
            phase="full",
        )
    attempt = begin_refresh_attempt(execution, lease, CREDENTIAL)
    settle_failed_read(execution, error, source_claim=lease)
    if incident is not None:
        with work_transaction():
            record_observation(
                incident, IncidentLevel.CRITICAL, policy=IncidentPolicy()
            )
    return attempt


def check_page(browser):
    """Check as the web login draws it: its text and its refused-refresh line."""
    with web_login():
        page = browser.get(CHECK)
    assert page.status_code == 200, page.content
    body = page.content.decode()
    _, found, rest = body.partition("<li data-go-live-refused-refresh>")
    return body, rest.partition("</li>")[0].replace("&#x27;", "'") if found else None


def test_check_warns_of_a_refused_refresh_until_it_is_accepted(check_browser):
    """#4432: the line shows beside "Everything else is ready." while the
    counts that fell are neither accepted nor followed by a good refresh,
    whether or not somebody acknowledged the critical problem."""
    assert check_page(check_browser)[1] is None  # Never refused.
    attempt = failed_refresh(DROP, IncidentKind.SOURCE_DESTRUCTIVE_CHANGE)
    body, line = check_page(check_browser)
    assert "some counts fell too far" in line
    assert "Settle it, then refresh from ParishSoft." in line
    assert 'href="/admin/system/health/#health-source"' in line
    assert "Everything else is ready." in body and BANNER in body
    assert acknowledge(check_browser).status_code == 302
    body, line = check_page(check_browser)
    assert BANNER not in body and "some counts fell too far" in line
    # Accepted once: go-live's own refresh would go through, so nothing is
    # said, and once the acceptance ended unused, the line is back.
    with unguarded():
        accepted = SourceDropAcceptance.objects.create(
            actor_id=uuid4(),
            session_id=uuid4(),
            authenticated_at=attempt.created_at,
            attempt_id=attempt.pk,
            counts=reviewed_counts((FELL,)),
            expires_at=attempt.created_at + timedelta(hours=24),
        )
    assert check_page(check_browser)[1] is None
    with unguarded(), connection.cursor() as cursor:
        cursor.execute(
            "UPDATE stewardship_source_drop_acceptance SET expires_at=created_at "
            "WHERE id=%s",
            [accepted.pk],
        )
    assert "some counts fell too far" in check_page(check_browser)[1]
    # A full refresh accepted since ends it at once, while its alert is
    # still open.
    publish(CREDENTIAL)
    assert OperationalIncident.objects.filter(resolved_at__isnull=True).exists()
    assert check_page(check_browser)[1] is None


@pytest.mark.parametrize(
    "error,incident,words",
    [
        (ParishSoftAPIError(401, "PRIVATE", "PRIVATE"), None, "API key"),
        (
            SourceOrganizationMismatch("PRIVATE"),
            IncidentKind.SOURCE_TENANT_MISMATCH,
            "the key reached another organization",
        ),
        # At once, before the collector opens the alert.
        (InvalidSourcePayload("PRIVATE"), None, "sent data this site can't use"),
        # Over by the time go-live refreshes, perhaps: nothing is said.
        (ParishSoftAPIError(503, "PRIVATE", "PRIVATE"), None, None),
        (ParishSoftAPIError(404, "PRIVATE", "PRIVATE"), None, None),
        (
            InvalidSourceResponse("PRIVATE"),
            IncidentKind.SOURCE_REFRESH_FAILED,
            None,
        ),
    ],
    ids=["key", "organization", "invalid", "outage", "not_found", "damaged"],
)
def test_check_warns_only_of_what_go_lives_own_refresh_meets_again(
    check_browser, error, incident, words
):
    """#4432, #4438: a refused key, another organization and a record the site
    can't use stay so until somebody acts; any other failed refresh gives no
    line."""
    failed_refresh(error, incident)
    body, line = check_page(check_browser)
    assert "Everything else is ready." in body
    if words is None:
        assert line is None
    else:
        assert words in line and "unless this is settled" in line


def test_check_and_system_health_say_the_same_of_data_the_site_cannot_use(
    check_browser,
):
    """#4438: the tile that Check's line links says it too, not that ParishSoft
    gave no answer; an accepted refresh ends both, though the alert is open."""

    def tile():
        """System health's page, as the web login draws it."""
        with web_login():
            page = check_browser.get(reverse("admin:system_health"))
        assert page.status_code == 200, page.content
        return page.content.decode().replace("&#x27;", "'")

    said = "ParishSoft sent data this site can't use"
    failed_refresh(InvalidSourcePayload("PRIVATE"), IncidentKind.SOURCE_REFRESH_FAILED)
    assert said in check_page(check_browser)[1]
    body = tile()
    assert said in body and "ParishSoft refreshes have not finished" not in body
    publish(CREDENTIAL)
    assert OperationalIncident.objects.filter(resolved_at__isnull=True).exists()
    assert check_page(check_browser)[1] is None
    assert said not in tile()


def test_check_opens_when_a_statement_of_the_refresh_warning_fails(
    check_browser, monkeypatch
):
    """#4432: PostgreSQL refuses a statement of the read; Check still draws
    everything after it, without the line."""
    failed_refresh(ParishSoftAPIError(401, "PRIVATE", "PRIVATE"))
    assert check_page(check_browser)[1] is not None
    refused = []

    def broken(*args):
        """Home's problems, read by a statement that PostgreSQL refuses."""
        try:
            with connection.cursor() as cursor:
                cursor.execute("SELECT 1/0")
        except DatabaseError as error:
            refused.append(error)
            raise

    monkeypatch.setattr(system_health, "home_problems", broken)
    body, line = check_page(check_browser)
    assert len(refused) == 1 and line is None
    assert "Everything else is ready." in body and "go-live-warnings" in body


def test_check_shows_stopping_while_cleanup_stops_at_its_safe_point(
    ready_cleanup, settings, real_limiter
):
    """A stop asked while cleanup runs is Stopping, with no primary, until it ends."""
    from parishkit.stewardship.accounts.authentication import AuthRuntime
    from parishkit.stewardship.accounts.go_live_commands import (
        start_cleanup,
        verify_preview,
    )
    from parishkit.stewardship.accounts.setup_completion import setup_is_complete
    from parishkit.stewardship.campaigns.cleanup_tasks import TASK_TYPE as CLEANUP
    from parishkit.stewardship.campaigns.cleanup_tasks import cleanup_handler
    from parishkit.stewardship.jobs.dispatch import claim_hint
    from parishkit.stewardship.jobs.lifetime import maintain_execution

    login, service, campaign = ready_cleanup
    with web_login():
        _, _, token = verify_preview(login, service, campaign.pk)
        status = start_cleanup(
            login, service, campaign.pk, preview_token=token, acknowledge=True
        )
    with task_login(ServiceRole.WORKER, exact=True):
        execution = claim_hint(
            status.task_id,
            queue=WorkQueue.GENERAL,
            worker_id=uuid4(),
            handlers={CLEANUP: cleanup_handler()},
        )
    _cancel_cleanup(login, service, campaign.pk, status.request_id)
    from django.test import Client

    settings.STEWARDSHIP_AUTH_RUNTIME = AuthRuntime(
        service.store, real_limiter, setup_is_complete
    )
    browser = Client(enforce_csrf_checks=True)
    browser.cookies["pk_admin"] = login.session.session_key
    with web_login():
        check = browser.get(CHECK)
        assert check.status_code == 200, check.content
        assert check.context["state"] == "stopping"
        body = check.content.decode()
        assert "Testing data deletion is stopping at the next safe point." in body
        assert "data-go-live-primary" not in body
        # Start go-live is not offered, and its review refuses.
        review = post(browser, CHECK, {"action": "review"})
        assert review.status_code == 409
        assert b"Go-live is still stopping." in review.content
    with (
        task_login(ServiceRole.WORKER, exact=True, reconnect=True),
        maintain_execution(execution),
    ):
        execution.handler.execute(execution)
    with web_login():
        check = browser.get(CHECK)
        assert check.context["stage"].stopped_at is not None
        assert check.context["state"] in {"unchecked", "not_ready"}
        assert b"Check readiness and public web address" in check.content
