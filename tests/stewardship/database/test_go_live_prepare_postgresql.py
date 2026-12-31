"""The Go live page's Prepare step over HTTP (#1585 slice 3).

A go-live request whose cleanup completed, started by a real Administrator
signed in through the ordinary login. Promotions are real source
promotions, which make the Testing draft's Family links (#205), so every
stage the page shows comes from the owners. Each assertion is a plain GET,
as a browser reload is, and every POST answers a redirect or the Stop
go-live dialog.
"""

from datetime import timedelta
from uuid import uuid4

import pytest
from django.db import DatabaseError, connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from parishkit.stewardship.accounts import (
    go_live_banner,
    go_live_prepare,
    go_live_prepare_views,
)
from parishkit.stewardship.accounts.policy_models import PortalUser
from parishkit.stewardship.accounts.sessions import database_now
from parishkit.stewardship.campaigns import cleanup_tasks
from parishkit.stewardship.campaigns import go_live_sequencing as sequencing
from parishkit.stewardship.campaigns.activation_models import (
    ProductionTokenCancellation,
    ProductionTokenPreparation,
)
from parishkit.stewardship.campaigns.cleanup_requests import begin_cleanup
from parishkit.stewardship.campaigns.credential_models import (
    FamilyAccessToken,
)
from parishkit.stewardship.campaigns.go_live_sequencing import (
    attempts,
    refresh_command_id,
    refreshes_held,
)
from parishkit.stewardship.campaigns.models import Campaign
from parishkit.stewardship.campaigns.production_models import (
    ProductionCleanupCancellation,
    ProductionTransitionRequest,
)
from parishkit.stewardship.campaigns.work_locks import work_transaction
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.jobs.models import TaskRun
from parishkit.stewardship.jobs.storage import _status
from parishkit.stewardship.source.drop_acceptance import reviewed_counts
from parishkit.stewardship.source.drop_models import SourceDropAcceptance
from parishkit.stewardship.source.loading import CountCheck
from parishkit.stewardship.source.refresh_models import SourceRefreshCommand
from parishkit.stewardship.storage import StaleRecordError
from parishkit.stewardship.system_health import NOT_RUNNING, refused_run

from .activation_builders import activation_window, assert_site_busy
from .auth_builders import signed_in, unguarded
from .cleanup_builders import run, settle_test_receipts
from .credential_builders import without_draft_links
from .leader_builders import grant_role
from .task_logins import task_login, web_login
from .taskrun_builders import act
from .test_accept_once_postgresql import FELL as REFUSED_COUNTS
from .test_accept_once_postgresql import refusal
from .test_go_live_sequencing_postgresql import (
    current,
    refreshed,
    run_link_task,
    start,
)
from .test_scheduler_link_preparation_postgresql import cleaned_up, discard
from .test_scheduler_link_preparation_postgresql import prepare as prepare_links
from .test_setup_views_postgresql import post
from .test_system_health_postgresql import insert_row

pytestmark = pytest.mark.django_db(transaction=True)

PREPARE = reverse("admin:go_live_prepare")
CHECK = reverse("admin:go_live")
# A browser's own page load (Fetch Metadata), as opposed to a page's fetch.
NAVIGATE = {"HTTP_SEC_FETCH_MODE": "navigate"}


@pytest.fixture
def prepare_page(response_service, google):
    """The harness, a signed-in Administrator's browser, and their request."""
    browser, login = signed_in()
    assert login.status_code == 302
    admin = PortalUser.objects.get().pk
    request = ProductionTransitionRequest.objects.get(
        pk=cleaned_up(response_service, admin)
    )
    return response_service, browser, admin, request


def shown(browser, **headers):
    """GET the Prepare step and return its response and its Prepare state.

    The page-wide going-live notice never contradicts the step (#4019): it
    is drawn while go-live is in progress, in the step's own state, and in
    the copy the step carries for it.
    """
    with web_login():
        page = browser.get(PREPARE, **headers)
    assert page.status_code == 200, page.content
    stage, notice = page.context["stage"], page.context["admin_chrome"]["go_live_step"]
    if stage.started:
        assert notice.state == stage.state
        drawn = f'data-go-live-banner="{stage.state}"'.encode()
        assert page.content.count(drawn) == 2
    else:
        assert notice is None or notice.state == "stopping"
    return page, stage


def check_bar(browser):
    """GET Check while go-live is in progress: its step bar and its page."""
    with web_login():
        page = browser.get(CHECK)
    assert page.status_code == 200 and page.context["state"] == "started"
    return page.context["wizard"], page.content


def boxes(stage):
    """Each stage box's state, left to right."""
    return [box["state"] for box in stage.boxes]


def fail(task_id):
    """Fail the newest run of a task chain after its retries, as its worker would."""
    task = TaskRun.objects.filter(root_id=task_id).order_by("-retry_sequence").first()
    act(act(_status(task), "claim"), "permanent_failure")


def stop(browser):
    """Apply Stop go-live with the control the step shows now; return the answer."""
    control = shown(browser)[1].controls["stop"]
    with web_login():
        return post(browser, PREPARE, {"action": "stop", "control": control})


def ready(harness, request, admin):
    """Begin attempt 1 and promote its refresh, which makes the draft's links."""
    start(request, admin)
    refreshed(harness)
    return Campaign.objects.get(pk=harness.campaign.pk).active_token_generation_id


def links(generation):
    """Every live link of ``generation``, to prove none changed."""
    return set(
        FamilyAccessToken.objects.filter(
            generation_id=generation, destroyed_at__isnull=True
        ).values_list("pk", "family_id", "digest", "ciphertext")
    )


@pytest.fixture
def cleanup_page(response_service, google):
    """The harness, a signed-in Administrator's browser, them, and a go-live
    request whose Testing cleanup is queued, not yet run, with attempt 1."""
    browser, login = signed_in()
    assert login.status_code == 302
    admin = PortalUser.objects.get().pk
    with work_transaction():
        settle_test_receipts(response_service)
    now = database_now()
    status = begin_cleanup(
        campaign_id=response_service.campaign.pk,
        request_key=uuid4(),
        actor_id=admin,
        correlation_id=uuid4(),
        readiness_digest="b" * 64,
        acknowledged_at=now,
        reauthenticated_at=now - timedelta(seconds=1),
        admit=lambda *args: True,
    )
    request = ProductionTransitionRequest.objects.get(pk=status.request_id)
    start(request, admin)
    return response_service, browser, admin, request, status


def test_prepare_follows_the_refresh_and_checks_the_links(prepare_page):
    """Refresh and check again begins an attempt; the boxes follow the work.

    A request with no attempt, whose draft has no links yet, offers Refresh
    and check again (sent twice, one attempt); then the refresh box runs
    with no primary, the refresh makes the links, Ready to confirm completes
    the step (a browser's own load opens Confirm Production), and a later
    promotion leaves the same links and the step ready.
    """
    harness, browser, admin, request = prepare_page
    without_draft_links(harness.campaign)
    page, stage = shown(browser)
    assert (stage.state, stage.reason) == ("again", "no_attempt")
    assert b"Refresh and check again" in page.content
    # Waiting for the Administrator: nothing runs, so pk-admin's --watch
    # of this step ends at once (#2830).
    assert b"data-live-running" not in page.content
    assert page.content.count(b"data-go-live-primary") == 1
    assert b"data-go-live-stop" in page.content
    again = {"action": "again", "control": stage.controls["again"]}
    with web_login():
        assert browser.post(PREPARE, again).status_code == 403
        answer = post(browser, PREPARE, again)
        assert answer.status_code == 303 and answer["Location"] == PREPARE
        # Sent again (an answer lost): no second attempt.
        assert post(browser, PREPARE, again).status_code == 303
        forged = {"action": "again", "control": "forged"}
        assert post(browser, PREPARE, forged).status_code == 400
    assert len(attempts(request)) == 1
    insert_row("worker")
    page, stage = shown(browser)
    assert (stage.state, stage.reason) == ("running", "refresh")
    assert boxes(stage) == ["done", "active", "waiting"]
    assert b"Waiting for the ParishSoft refresh to finish" in page.content
    assert b"Nothing to do here; this page updates by itself." in page.content
    assert b"data-go-live-primary" not in page.content
    assert b"data-live-pending" in page.content
    assert b"data-live-running" in page.content
    assert b"data-live-interval" not in page.content
    assert b"Step 2 of 4:" in page.content
    assert b"1 of 4 steps completed" in page.content
    steps, body = check_bar(browser)
    assert steps.step("confirm").url is None and steps.completed == 1
    assert b"Not available yet: the Family links are not checked yet." in body
    # The refresh promotes and makes the draft's links (#205).
    refreshed(harness)
    page, stage = shown(browser)
    assert stage.state == "ready" and boxes(stage) == ["done", "done", "done"]
    assert b"data-live-running" not in page.content
    confirmation = reverse("admin:go_live_confirm")
    assert stage.confirm_url == confirmation
    assert b"Continue to Confirm Production" in page.content
    assert b"2 of 4 steps completed" in page.content
    assert page.context["wizard"].step("confirm").url == confirmation
    # Check's own bar opens it too (#4455), as it didn't while the refresh ran.
    steps, body = check_bar(browser)
    assert steps.step("confirm").url == confirmation and steps.completed == 2
    assert b"the Family links are not checked yet" not in body
    # The step completed, so a browser's own load opens Confirm Production.
    with web_login():
        reload = browser.get(PREPARE, **NAVIGATE)
    assert reload.status_code == 303 and reload["Location"] == confirmation
    # A later promotion never makes the links stale or replaces one.
    generation = stage.prepared.pk
    before = links(generation)
    assert before
    refreshed(harness)
    page, stage = shown(browser)
    assert stage.state == "ready" and stage.prepared.pk == generation
    assert links(generation) == before
    assert not ProductionTokenPreparation.objects.exists()


def test_a_step_whose_worker_stopped_links_system_health(prepare_page):
    """With no worker, "Nothing to do here" would be wrong (#4455). A restart of
    a few seconds isn't said, as on System health; the state, the boxes and the
    controls are the same either way."""
    _, browser, admin, request = prepare_page
    start(request, admin)
    stopped = b"A background worker isn't running, so this step may stand still"
    idle = b"Nothing to do here; this page updates by itself."

    def step():
        """Whether the step says that a worker stopped, and what it offers."""
        page, stage = shown(browser)
        body = page.content.replace(b"&#x27;", b"'")
        assert (stopped in body) != (idle in body)
        note = body.split(b"data-go-live-note")[1].split(b"</p>")[0]
        assert (b'href="/admin/system/health/"' in note) == (stopped in body)
        assert page.context["live_running"] and stage.state == "running"
        return stopped in body, boxes(stage), set(stage.controls)

    never, *offered = step()
    assert never
    # Its last report is too old, then one of a moment before a restart.
    insert_row("worker", age=NOT_RUNNING + timedelta(minutes=1))
    assert step() == (True, *offered)
    insert_row("worker", age=NOT_RUNNING - timedelta(seconds=30))
    assert step() == (False, *offered)
    # The second process, which refreshes, stopped while the first runs.
    insert_row("worker")
    insert_row("worker", process="source", age=NOT_RUNNING + timedelta(minutes=1))
    assert step() == (True, *offered)


def test_missing_links_fail_the_box_until_a_refresh_makes_them(
    prepare_page, monkeypatch
):
    """The promotion's link step failed: the links box is Failed, and Refresh
    and check again starts an attempt whose refresh makes them.

    The failed step rolls back only the links: its refresh commits.
    """
    from parishkit.stewardship.accounts.cryptography import CryptographicError
    from parishkit.stewardship.campaigns import link_tokens

    harness, browser, admin, request = prepare_page
    without_draft_links(harness.campaign)
    start(request, admin)

    def failing(*args, **kwargs):
        """The public token keyring cannot seal."""
        raise CryptographicError("synthetic keyring mismatch")

    with monkeypatch.context() as patch:
        patch.setattr(link_tokens, "make_draft_links", failing)
        promoted = refreshed(harness)
    (attempt,) = attempts(request)
    assert attempt.promoted_at == promoted.promoted_at
    draft = Campaign.objects.get(pk=harness.campaign.pk)
    assert draft.active_token_generation_id is None
    page, stage = shown(browser)
    assert (stage.state, stage.reason) == ("again", "links_missing")
    assert boxes(stage) == ["done", "done", "failed"]
    assert b"Refresh ParishSoft data and check again." in page.content
    assert page.content.count(b"data-go-live-primary") == 1
    assert b"data-go-live-retry" not in page.content
    again = {"action": "again", "control": stage.controls["again"]}
    with web_login():
        assert post(browser, PREPARE, again)["Location"] == PREPARE
    assert len(attempts(request)) == 2
    # The next attempt's refresh is still to promote: its box runs, the
    # links wait for it, and then they are there.
    assert boxes(shown(browser)[1])[1] == "active"
    refreshed(harness)
    stage = shown(browser)[1]
    assert stage.state == "ready"
    draft.refresh_from_db()
    assert draft.active_token_generation_id == stage.prepared.pk


def test_stop_go_live_keeps_the_links_and_opens_check(prepare_page):
    """Stop go-live's dialog: worded for the state, Apply stops and opens Check.

    The go-live is cancelled through its owner, which releases the gate and
    the refresh hold, and every link stays (#205); Prepare then leads to
    Check by itself, and a second Apply does nothing more.
    """
    harness, browser, admin, request = prepare_page
    generation = ready(harness, request, admin)
    before = links(generation)
    assert before and refreshes_held(database_now())
    with web_login():
        review = post(browser, PREPARE, {"action": "review_stop"})
    assert review.status_code == 200, review.content
    assert b"data-review-answer" in review.content
    assert b"discarded" not in review.content
    assert b"Testing data already deleted is not restored." in review.content
    stop = {"action": "stop", "control": shown(browser)[1].controls["stop"]}
    with web_login():
        assert browser.post(PREPARE, stop).status_code == 403
        answer = post(browser, PREPARE, stop)
        assert answer.status_code == 303 and answer["Location"] == CHECK
        assert post(browser, PREPARE, stop).status_code == 303
    assert not ProductionTokenCancellation.objects.exists()
    draft = Campaign.objects.get(pk=harness.campaign.pk)
    assert draft.active_token_generation_id == generation
    assert links(generation) == before
    assert ProductionCleanupCancellation.objects.filter(request=request).count() == 1
    assert ProductionTransitionRequest.objects.get(pk=request.pk).state == "cancelled"
    assert not refreshes_held(database_now())
    page, stage = shown(browser)
    assert stage.state == "stopped" and not stage.stopped_by_other
    assert b"Go-live was stopped." in page.content
    assert b"data-live-follow" in page.content and b"data-live-pending" not in (
        page.content
    )
    # A review after the stop is refused inside the dialog.
    with web_login():
        late = post(browser, PREPARE, {"action": "review_stop"})
    assert late.status_code == 409
    assert b"Go-live was already stopped." in late.content
    with web_login():
        check = browser.get(CHECK)
    assert check.status_code == 200
    assert b"Another Administrator stopped go-live." not in check.content


def test_stop_by_another_administrator_moves_prepare_to_check(prepare_page, google):
    """Another Administrator's stop: Prepare settles toward Check; both say so.

    The page that was watching settles (no data-live-pending) with its one
    primary marked data-live-follow, so it opens Check by itself.
    """
    harness, browser, admin, request = prepare_page
    start(request, admin)
    grant_role(harness.service.store, "other@example.org", "administrator")
    google[0].update(email="other@example.org", sub="another-google-subject")
    other, login = signed_in()
    assert login.status_code == 302
    # A control is bound to its own sign-in.
    mine = shown(browser)[1].controls["stop"]
    with web_login():
        control = other.get(PREPARE).context["stage"].controls["stop"]
        refused = post(other, PREPARE, {"action": "stop", "control": mine})
        assert refused.status_code == 403
        answer = post(other, PREPARE, {"action": "stop", "control": control})
        assert answer.status_code == 303 and answer["Location"] == CHECK
    page, stage = shown(browser)
    assert stage.state == "stopped" and stage.stopped_by_other
    assert b"Another Administrator stopped go-live." in page.content
    assert b"data-live-pending" not in page.content
    assert page.content.count(b"data-live-follow") == 1
    assert b"Open Check" in page.content
    with web_login():
        check = browser.get(CHECK)
    assert check.status_code == 200
    assert b"Another Administrator stopped go-live." in check.content
    with web_login():
        mine_check = other.get(CHECK)
    assert b"Another Administrator stopped go-live." not in mine_check.content


def test_prepare_beside_a_settings_change_says_so(prepare_page):
    """Its posts while the settings file is ahead of the database (#4099) do
    nothing and say why; Stop go-live's same control then works."""
    harness, browser, admin, request = prepare_page
    start(request, admin)
    control = shown(browser)[1].controls["stop"]
    with web_login(), activation_window(harness.service.store):
        assert_site_busy(post(browser, PREPARE, {"action": "review_stop"}))
        for action in ("retry", "again", "stop"):
            values = {"action": action, "control": control}
            assert_site_busy(post(browser, PREPARE, values))
    assert shown(browser)[1].started
    with web_login():
        stopped = post(browser, PREPARE, {"action": "stop", "control": control})
    assert stopped.status_code == 303 and stopped["Location"] == CHECK


def test_retired_go_live_pages_answer_as_unknown_addresses(prepare_page):
    """Testing cleanup and the Family links page are gone, with no redirect."""
    _, browser, _, request = prepare_page
    with web_login():
        for path in (
            f"/admin/campaign/go-live/cleanup/{request.pk}/",
            f"/admin/campaign/go-live/cleanup/{request.pk}/links/",
            f"/admin/campaign/go-live/cleanup/{request.pk}",
            f"/admin/campaign/go-live/cleanup/{request.pk}/links",
        ):
            assert browser.get(path).status_code == 404, path
            assert post(browser, path, {"control": "x"}).status_code == 404, path


def test_an_old_discard_that_fails_after_stop_stays_retryable_on_check(prepare_page):
    """A stopped go-live's link discard, from before #205, that fails.

    Check shows Stopping while it runs, then Stop failed with its one
    primary, Retry stopping go-live; Start is refused until the discard is
    done. The retry (sent twice) re-requests the same disposal once, and
    once it runs the links are disposed and Check says when go-live stopped.
    The preparation and its discard are recorded through their owners, as
    the links page recorded them.
    """
    harness, browser, admin, request = prepare_page
    start(request, admin)
    refreshed(harness)
    preparation = prepare_links(request.pk, admin)
    assert run_link_task(harness, preparation.task_id)
    cancellation = discard(preparation, admin)
    answer = stop(browser)
    assert answer.status_code == 303 and answer["Location"] == CHECK
    with web_login():
        check = browser.get(CHECK)
    assert check.context["state"] == "stopping"
    assert check.context["stage"].stop_kind == "links"
    fail(cancellation.task_id)
    # Prepare is no longer the step in progress; it leads to Check.
    assert shown(browser)[1].state == "stopped"
    with web_login():
        check = browser.get(CHECK)
        assert check.context["state"] == "stop_failed"
        assert b"Retry stopping go-live" in check.content
        assert check.content.count(b"data-go-live-primary") == 1
        # Start go-live stays unavailable until the disposal finishes.
        review = post(browser, CHECK, {"action": "review"})
        assert review.status_code == 409
        assert b"Stopping go-live did not finish." in review.content
        retry = {"action": "retry_stop", "control": check.context["stage"].retry}
        assert post(browser, CHECK, retry).status_code == 303
        assert post(browser, CHECK, retry).status_code == 303
    assert TaskRun.objects.filter(root_id=cancellation.task_id).count() == 2
    child = TaskRun.objects.filter(root_id=cancellation.task_id).latest(
        "retry_sequence"
    )
    assert run_link_task(harness, child.pk, cleanup=True)
    with web_login():
        check = browser.get(CHECK)
    assert check.context["state"] not in {"stopping", "stop_failed"}
    assert check.context["stage"].stopped_at is not None


def test_stop_during_a_cleanup_batch_stops_cleanup_and_keeps_links(
    cleanup_page,
):
    """Stop while a Testing cleanup batch runs: it stops at its safe point.

    Prepare offers Stop while cleanup runs; the stop records intent, the
    running batch then ends cancelled instead of complete. A promotion
    while it was going on still makes the draft's links, which stay.
    """
    from parishkit.stewardship.campaigns.cleanup_tasks import TASK_TYPE as CLEANUP
    from parishkit.stewardship.campaigns.cleanup_tasks import cleanup_handler
    from parishkit.stewardship.jobs.dispatch import claim_hint
    from parishkit.stewardship.jobs.lifetime import maintain_execution
    from parishkit.stewardship.jobs.queues import WorkQueue

    harness, browser, admin, request, status = cleanup_page
    with task_login(ServiceRole.WORKER, exact=True):
        execution = claim_hint(
            status.task_id,
            queue=WorkQueue.GENERAL,
            worker_id=uuid4(),
            handlers={CLEANUP: cleanup_handler()},
        )
    page, stage = shown(browser)
    assert (stage.state, stage.reason) == ("running", "cleanup")
    assert stage.stop_kind == "cleanup"
    assert stop(browser)["Location"] == CHECK
    assert ProductionCleanupCancellation.objects.filter(request=request).exists()
    notice = shown(browser)[0].context["admin_chrome"]["go_live_step"]
    assert (notice.state, notice.url) == ("stopping", None)
    with (
        task_login(ServiceRole.WORKER, exact=True, reconnect=True),
        maintain_execution(execution),
    ):
        execution.handler.execute(execution)
    assert current(request).state == "cancelled"
    assert shown(browser)[0].context["admin_chrome"]["go_live_step"] is None
    refreshed(harness)
    draft = Campaign.objects.get(pk=harness.campaign.pk)
    assert links(draft.active_token_generation_id)
    assert not ProductionTokenPreparation.objects.exists()
    assert not refreshes_held(database_now())


def fail_cleanup(status, monkeypatch):
    """Fail a queued Testing cleanup after its automatic retries, as its worker."""
    task = _status(TaskRun.objects.get(pk=status.task_id))
    for _ in range(4):
        task = act(task, "claim", lease_seconds=60)
        task = act(task, "retryable_failure")
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_sleep(1.05)")
    fail_batch(status, monkeypatch)


def fail_batch(status, monkeypatch):
    """Run the Testing cleanup's next try as its worker; its batch fails."""

    def failure(*args, **kwargs):
        """Inject one batch failure, keeping every real worker fence."""
        raise DatabaseError("synthetic private database failure")

    with monkeypatch.context() as patch:
        patch.setattr(cleanup_tasks, "apply_checkpoint", failure)
        with task_login(ServiceRole.WORKER, exact=True, reconnect=True):
            assert run(status)


def test_a_deletion_that_is_tried_again_says_so(cleanup_page, monkeypatch):
    """Between two automatic tries there is still nothing to do, but the step
    says why it doesn't move (#4479)."""
    _, browser, _, request, status = cleanup_page
    words = b"The deletion ran into a problem, and the system is retrying it"
    page, stage = shown(browser)
    assert stage.state == "running" and not stage.retrying
    assert words not in page.content
    fail_batch(status, monkeypatch)
    assert current(request).state == "cleanup_retry_wait"
    page, stage = shown(browser)
    assert (stage.state, stage.reason, stage.retrying) == ("running", "cleanup", True)
    assert words in page.content
    assert b"data-go-live-primary" not in page.content


def test_a_failed_cleanup_offers_retry_through_its_owner(cleanup_page, monkeypatch):
    """Cleanup failed after its retries: Failed box, the time, one Retry.

    Retry retries the same cleanup task through go_live_progress (sent
    twice, one retry), and the step runs again.
    """
    _, browser, _, request, status = cleanup_page
    fail_cleanup(status, monkeypatch)
    assert current(request).state == "cleanup_failed"
    page, stage = shown(browser)
    assert (stage.state, stage.reason) == ("failed", "cleanup")
    assert boxes(stage)[0] == "failed"
    assert b"Deleting the Testing data failed after its automatic retries." in (
        page.content
    )
    assert b"Its last attempt failed at" in page.content
    assert page.content.count(b"data-go-live-primary") == 1
    retry = {"action": "retry", "control": stage.controls["retry"]}
    with web_login():
        assert post(browser, PREPARE, retry)["Location"] == PREPARE
        assert post(browser, PREPARE, retry).status_code == 303
    assert TaskRun.objects.filter(root_id=status.task_id).count() == 2
    assert current(request).state == "cleanup_queued"
    assert shown(browser)[1].state == "running"


def test_a_failed_refresh_offers_refresh_and_check_again(prepare_page):
    """The attempt's refresh failed: its box is Failed with the time, and
    Refresh and check again begins attempt 2."""
    harness, browser, admin, request = prepare_page
    start(request, admin)
    command = SourceRefreshCommand.objects.select_related("request").get(
        pk=refresh_command_id(request.pk, 1)
    )
    fail(command.request.task_root_id)
    page, stage = shown(browser)
    assert (stage.state, stage.reason) == ("again", "refresh_failed")
    assert boxes(stage) == ["done", "failed", "waiting"]
    # Still re-read now and then for another tab, but nothing runs.
    assert b"data-live-pending" in page.content
    assert b"data-live-running" not in page.content
    assert b"The ParishSoft refresh failed" in page.content
    assert b"Its last attempt failed at" in page.content
    # Refused for no large change, so its words stay (#4455).
    assert stage.refused is None and b"counts fell too far" not in page.content
    again = {"action": "again", "control": stage.controls["again"]}
    with web_login():
        assert post(browser, PREPARE, again)["Location"] == PREPARE
    assert len(attempts(request)) == 2
    assert shown(browser)[1].reason == "refresh"


def test_a_refresh_refused_for_a_large_change_links_where_it_is_settled(prepare_page):
    """#4455: Prepare says why, by the counts recorded with the refusal, and
    links System health; once accepted it says so. The refresh that finishes
    then lets the step go on by itself, with no second attempt."""
    harness, browser, admin, request = prepare_page
    start(request, admin)
    command = SourceRefreshCommand.objects.select_related("request").get(
        pk=refresh_command_id(request.pk, 1)
    )
    root = command.request.task_root_id
    fail(root)
    run_id = TaskRun.objects.get(root_id=root).pk
    attempt = refusal(task_id=run_id)
    said = "was refused because some counts fell too far."
    link = 'href="/admin/system/health/#health-source"'

    def step():
        """The step's two lines, its stage and its refusal."""
        page, stage = shown(browser)
        body = page.content.decode()
        lines = body.split("data-go-live-detail")[1].split("</section>")[0]
        return lines, stage

    def accept(refused):
        """Accept the change of the refused attempt once, for a day."""
        with unguarded():
            SourceDropAcceptance.objects.create(
                actor_id=admin,
                session_id=uuid4(),
                authenticated_at=refused.created_at,
                attempt_id=refused.pk,
                counts=reviewed_counts(
                    [CountCheck(*row[:3], 25, row[3]) for row in REFUSED_COUNTS]
                ),
                expires_at=refused.created_at + timedelta(hours=24),
            )

    lines, stage = step()
    assert (stage.reason, stage.refused) == ("refresh_failed", "open")
    assert said in lines and "Its last attempt failed at" in lines
    assert "A new refresh is refused too" in lines and link in lines
    assert "The ParishSoft refresh failed" not in lines
    assert set(stage.controls) == {"stop", "again"}
    accept(attempt)
    lines, stage = step()
    assert stage.refused == "accepted" and said in lines
    assert "The change was accepted once" in lines and link in lines
    # A later run is refused too: its refusal is the one to settle, until it
    # is accepted in its turn. One with no Families never can be.
    refusal()
    assert refused_run(run_id) == "newer"
    lines, stage = step()
    assert stage.refused == "open" and "accept it there" in lines
    refusal((("family", 1084, 0, True),))
    lines, stage = step()
    assert stage.refused == "empty" and link in lines
    assert "This refusal can't be accepted." in lines
    assert "accept it there" not in lines
    later = refusal()
    accept(later)
    assert refused_run(run_id) == "newer"
    lines, stage = step()
    assert stage.refused == "accepted" and "The change was accepted once" in lines
    refreshed(harness)
    lines, stage = step()
    assert stage.state == "ready" and stage.refused is None
    assert said not in lines and len(attempts(request)) == 1


def test_hold_ended_shows_nothing_in_progress(prepare_page, monkeypatch):
    """The hold ended: Refresh and check again is the primary, and no box is
    In progress, though the links are there."""
    harness, browser, admin, request = prepare_page
    start(request, admin)
    refreshed(harness)
    monkeypatch.setattr(sequencing, "REFRESH_HOLD", timedelta(0))
    page, stage = shown(browser)
    assert (stage.state, stage.reason) == ("again", "hold_ended")
    assert boxes(stage) == ["done", "done", "done"]
    assert b'data-stage-state="active"' not in page.content
    assert b"the hold has ended" in page.content
    assert page.content.count(b"data-go-live-primary") == 1


def test_a_closed_campaign_leaves_only_stop(prepare_page, monkeypatch):
    """The campaign ended while waiting: no primary, Stop go-live stays."""
    harness, browser, admin, request = prepare_page
    start(request, admin)
    ends = request.campaign.active_configuration.ends_at
    later = ends + timedelta(minutes=1)
    monkeypatch.setattr(go_live_prepare, "database_now", lambda: later)
    # The notice takes the page's own instant, which the sign-in reads too:
    # only its rule sees the later time, so the session stays valid.
    monkeypatch.setattr(
        go_live_banner,
        "standing",
        lambda row, now, applied=None: go_live_prepare.standing(row, later, applied),
    )
    page, stage = shown(browser)
    assert stage.state == "closed"
    assert set(stage.controls) == {"stop"}
    assert b"data-go-live-primary" not in page.content
    assert b"data-go-live-stop" in page.content
    assert b"Stop go-live, then review the campaign dates on Check." in page.content


def test_staff_read_the_notice_on_an_ordinary_page(prepare_page, google):
    """Staff's own page says that going live waits for an Administrator, with
    no link (#4019), at a small fixed cost on every page while it lasts."""
    harness, _, admin, request = prepare_page
    ready(harness, request, admin)
    grant_role(harness.service.store, "office@example.org", "staff")
    google[0].update(email="office@example.org", sub="another-google-subject")
    staff, login = signed_in()
    assert login.status_code == 302
    with web_login():
        page = staff.get(reverse("admin:index"), follow=True)
        campaign = Campaign.objects.get(pk=harness.campaign.pk)
        with CaptureQueriesContext(connection) as queries:
            step = go_live_banner.current(
                campaign, database_now(), request.configuration_id, admin=False
            )
    assert page.status_code == 200, page.content
    assert page.context["admin_chrome"]["go_live_step"] == step
    assert (step.state, step.url) == ("ready", None)
    notice = page.content.decode().split('data-go-live-banner="ready"')[1]
    notice = notice.split("</aside>")[0]
    assert "Going live waits for an Administrator." in notice
    assert "<a " not in notice
    assert len(queries) <= 12, [query["sql"] for query in queries]


def test_a_control_sent_after_the_step_moved_on_does_nothing(prepare_page):
    """Refresh and check again from a page drawn before another tab began
    the attempt answers the step as it stands now and changes nothing."""
    _, browser, admin, request = prepare_page
    old_again = shown(browser)[1].controls["again"]
    start(request, admin)
    with web_login():
        answer = post(browser, PREPARE, {"action": "again", "control": old_again})
    assert answer.status_code == 303 and answer["Location"] == PREPARE
    assert len(attempts(request)) == 1


def test_an_old_retry_control_after_the_failure_was_retried_does_nothing(
    cleanup_page, monkeypatch
):
    """Retry names one failed cleanup run; once retried it does nothing more."""
    _, browser, _, request, status = cleanup_page
    fail_cleanup(status, monkeypatch)
    old_retry = {"action": "retry", "control": shown(browser)[1].controls["retry"]}
    with web_login():
        assert post(browser, PREPARE, old_retry).status_code == 303
        assert post(browser, PREPARE, old_retry).status_code == 303
    assert TaskRun.objects.filter(root_id=status.task_id).count() == 2
    assert current(request).state == "cleanup_queued"


@pytest.mark.parametrize("action", ["retry", "again", "stop"])
def test_a_post_without_its_control_is_refused_not_a_server_error(prepare_page, action):
    """A control-less post is a forged control: a 400 refusal, never a 500.

    The field-set check rejects extra fields, not missing ones, so the
    missing control must be refused by the signature check (#2044).
    """
    _harness, browser, _admin, _request = prepare_page
    browser.raise_request_exception = False
    with web_login():
        missing = post(browser, PREPARE, {"action": action})
        empty = post(browser, PREPARE, {"action": action, "control": ""})
    assert missing.status_code == 400, missing.content
    assert empty.status_code == 400, empty.content


def test_a_stop_that_finds_go_live_moving_says_so_and_stops_nothing(
    prepare_page, monkeypatch
):
    """Stop go-live's owner finds the state moved under its lock: the
    dialog says so (409), and nothing is stopped."""
    harness, browser, admin, request = prepare_page
    ready(harness, request, admin)

    def moved(*args, **kwargs):
        """Cleanup's cancellation owner finds its request moved."""
        raise StaleRecordError("moved")

    monkeypatch.setattr(go_live_prepare_views.go_live_progress, "control", moved)
    answer = stop(browser)
    assert answer.status_code == 409
    assert b"data-review-refusal" in answer.content
    assert b"Go-live changed while it was being stopped" in answer.content
    assert not ProductionTokenCancellation.objects.exists()
    assert not ProductionCleanupCancellation.objects.exists()
    assert current(request).state == "cleanup_complete"
    assert shown(browser)[1].state == "ready"
