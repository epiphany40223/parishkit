"""Going live through ``pk-admin get``/``post`` (#2779, #2780).

#2780 retired the 13 ``go-live *`` commands. Each page's whole flow works
through the generic interface instead, proved here end to end on the
restricted web login, over the real setup, cleanup, links and
confirmation fixtures the pages' own suites use: the Go live page's
Check (its readiness read) and Testing responses, Prepare's Refresh and
check again and Stop go-live (its review dialog), Confirm Production (a
typed word in an irreversible review), Production activation (its
progress read), Cancel go-live (a reason in an irreversible review) and
each step's Retry. Start go-live is proved in
test_admin_generic_reviews_postgresql.py. The irreversible actions'
notices are recorded by the pages' own owners for an automation caller,
as the retired commands' were.
"""

# ruff: noqa: F811 -- imported pytest fixtures are injected by name.

import json
from datetime import timedelta

import pytest
from django.urls import reverse

from parishkit.automation.document import validate
from parishkit.stewardship.accounts import confirmation_progress, go_live_prepare
from parishkit.stewardship.accounts.authentication import runtime
from parishkit.stewardship.accounts.automation_models import AutomationNotice
from parishkit.stewardship.accounts.runtime_models import SystemConfiguration
from parishkit.stewardship.accounts.sessions import database_now
from parishkit.stewardship.campaigns.confirmation_models import ProductionConfirmation
from parishkit.stewardship.campaigns.go_live_sequencing import attempts
from parishkit.stewardship.campaigns.models import (
    ActivationCatchUpDemand,
    Campaign,
    ScheduleRevision,
)
from parishkit.stewardship.campaigns.production_models import (
    ProductionCleanupCancellation,
    ProductionTransitionRequest,
)
from parishkit.stewardship.campaigns.withdrawal_models import ProductionWithdrawal
from parishkit.stewardship.campaigns.work_locks import work_transaction
from parishkit.stewardship.jobs.models import TaskRun
from parishkit.stewardship.jobs.storage import _status

from . import setup_inputs
from .admin_cli_helpers.generic import form, runner
from .admin_cli_helpers.go_live import approved, confirmed, page_browser
from .automation_builders import paired
from .campaign_builders import campaign_clock
from .snapshots import db_snapshots  # noqa: F401
from .task_logins import web_login
from .taskrun_builders import act
from .test_admin_generic_test_sends_postgresql import rings
from .test_go_live_confirm_postgresql import (  # noqa: F401
    bootstrapped,
    config_role,
    confirmable,
    ready_cleanup,
    ready_links,
    setup_service,
)
from .test_go_live_prepare_postgresql import (  # noqa: F401
    cleanup_page,
    fail,
    fail_cleanup,
    prepare_page,
    stop,
)
from .test_go_live_sequencing_postgresql import refreshed, run_link_task, start
from .test_scheduler_link_preparation_postgresql import discard
from .test_scheduler_link_preparation_postgresql import prepare as prepare_links
from .test_setup_views_postgresql import post

pytestmark = pytest.mark.django_db(transaction=True)


def notices(kind):
    """How many automation notices of ``kind`` were recorded."""
    return AutomationNotice.objects.filter(kind=kind).count()


def ids(document):
    """The ids of the forms a page document offers."""
    return {item["id"] for item in document["forms"]}


def read(run, page, *, secret):
    """``get page``: a valid, successful document."""
    code, document, _ = run("get", page, secret=secret)
    assert code == 0, document
    assert validate(document) == []
    assert document["page"]["name"] == page
    return document


def test_check_and_testing_responses_are_read_through_get(
    ready_links, monkeypatch, tmp_path
):
    """Check's readiness and the Prepare step's state from a read-only
    session; the Testing responses list, personal data, from a full one."""
    _, _, ring, login = ready_links
    service = runtime()
    run = runner(service, monkeypatch, tmp_path, ring)
    reader = approved(service, login, scope="read-only")
    secret = approved(service, login)

    # Check, once cleanup has started, shows the go-live in progress.
    check = read(run, "go_live", secret=reader)
    assert not {"verify", "review"} & ids(check)
    assert any(
        link.get("page") == "go_live_prepare" and "Prepare" in link["text"]
        for link in check["links"]
    ), check["links"]
    # Testing responses shows personal data: read with --out, from a
    # full-scope session only (AUTO-R-013; the retired ``go-live families``
    # took a read-only one).
    code, payload, err = run.raw("get", "go_live_families", "--out", "-", secret=secret)
    assert code == 0, err
    families = json.loads(payload)
    assert validate(families) == [] and families["page"]["name"] == "go_live_families"
    [table] = families["tables"]
    assert table["rows"]
    for argv, scope, error in (
        ((), secret, "personal_data"),
        (("--out", "-"), reader, "denied"),
    ):
        code, payload, err = run.raw("get", "go_live_families", *argv, secret=scope)
        # Only the refusal is written, wherever the page would have gone.
        [refusal] = [
            json.loads(line)
            for line in (payload.decode() + err).splitlines()
            if line.startswith('{"') and '"schema"' in line
        ]
        assert code != 0 and refusal["error"]["code"] == error, refusal
        assert "tables" not in refusal
    # The Prepare step: the controls its page offers for its state.
    prepare = read(run, "go_live_prepare", secret=reader)
    request = ProductionTransitionRequest.objects.get()
    with web_login():
        shown = go_live_prepare.read(login, service, request.campaign_id)
    assert (shown.state, shown.reason) == ("again", "no_attempt")
    assert {"again", "review_stop"} <= ids(prepare) and "retry" not in ids(prepare)
    # A read-only session reads, but posts nothing.
    code, refused, _ = run("post", "go_live_prepare", "--form", "again", secret=reader)
    assert code == 1 and refused["error"]["code"] == "denied", refused
    assert not attempts(request)


def test_refresh_and_check_again_then_stop_go_live(ready_links, monkeypatch, tmp_path):
    """Refresh and check again begins the next attempt once; Stop go-live's
    review offers its Apply, which stops Testing cleanup and lands on Check."""
    _, _, ring, login = ready_links
    service = runtime()
    run = runner(service, monkeypatch, tmp_path, ring)
    secret = approved(service, login)
    request = ProductionTransitionRequest.objects.get()

    prepare = read(run, "go_live_prepare", secret=secret)
    saved = run.save(prepare, "prepare")
    code, again, _ = run("post", "--from", saved, "--form", "again", secret=secret)
    assert code == 0, again
    assert again["outcome"]["result"] == "saved"
    assert len(attempts(request)) == 1
    # The same control again begins nothing more.
    code, repeat, _ = run("post", "--from", saved, "--form", "again", secret=secret)
    # The control no longer matches the step: the page does nothing more.
    assert code == 0 and repeat["outcome"]["result"] == "saved", repeat
    assert len(attempts(request)) == 1
    with web_login():
        shown = go_live_prepare.read(login, service, request.campaign_id)
    assert (shown.state, shown.reason) == ("running", "refresh")

    # Stop go-live: its review, then the review answer's Apply.
    prepare = read(run, "go_live_prepare", secret=secret)
    code, review, _ = run(
        "post", "go_live_prepare", "--form", "review_stop", secret=secret
    )
    assert code == 0, review
    assert validate(review) == [] and review["outcome"]["result"] == "none"
    apply = form(review, "go-live-stop-review-apply")
    # The same address the page's dialog posts its Apply to.
    assert apply["target"] == form(prepare, "go-live-stop-review-apply")["target"]
    assert apply["hidden"]["action"] == "stop" and apply["hidden"]["control"]
    # The page asks first, in its confirmation dialog: destructive, --yes.
    assert apply["confirm"] == "destructive"
    saved = run.save(review, "stop-review")
    code, refused, _ = run(
        "post", "--from", saved, "--form", "go-live-stop-review-apply", secret=secret
    )
    assert code == 4 and refused["error"]["code"] == "confirmation_required"
    assert not ProductionCleanupCancellation.objects.exists()
    code, stopped, _ = run(
        "post",
        "--from",
        saved,
        "--form",
        "go-live-stop-review-apply",
        "--yes",
        secret=secret,
    )
    assert code == 0, stopped
    assert stopped["outcome"]["result"] == "saved"
    assert stopped["page"]["name"] == "go_live"
    assert ProductionCleanupCancellation.objects.filter(request=request).exists()
    # Nothing is left to stop.
    prepare = read(run, "go_live_prepare", secret=secret)
    assert "review_stop" not in ids(prepare)


def test_confirm_production_through_its_review(
    confirmable, ready_links, monkeypatch, tmp_path
):
    """Confirm Production's review offers its Apply, marked irreversible,
    with the typed word; the wrong word and a missing --yes confirm nothing;
    the right one confirms once, records the irreversible notice and lands
    on Production activation, whose progress reads through ``get``."""
    _browser, login, _arguments, _request = confirmable
    ring = ready_links[2]
    service = runtime()
    run = runner(service, monkeypatch, tmp_path, ring)
    secret = approved(service, login)

    page = read(run, "go_live_confirm", secret=secret)
    assert form(page, "review")["available"]
    code, review, _ = run(
        "post", "--from", run.save(page, "confirm"), "--form", "review", secret=secret
    )
    assert code == 0, review
    assert validate(review) == [] and review["outcome"]["result"] == "none"
    apply = form(review, "go-live-confirm-review-apply")
    # The same address the page's dialog posts its Apply to.
    assert apply["target"] == form(page, "go-live-confirm-review-apply")["target"]
    assert apply["confirm"] == "irreversible" and apply["hidden"]["review"]
    assert "typed" in {field["name"] for field in apply["fields"]}
    saved = run.save(review, "confirm-review")

    def confirm(*extra):
        """Post the review's Apply with ``extra`` arguments."""
        return run(
            "post",
            "--from",
            saved,
            "--form",
            "go-live-confirm-review-apply",
            *extra,
            secret=secret,
        )

    code, refused, _ = confirm("typed=Production")
    assert code == 4 and refused["error"]["code"] == "confirmation_required"
    code, refused, _ = confirm("typed=production", "--yes")
    assert code == 1 and refused["error"]["code"] == "invalid", refused
    assert refused["error"]["reason"] == "unexpected_fields"
    assert not ProductionConfirmation.objects.exists()
    code, confirmed_page, _ = confirm("typed=Production", "--yes")
    assert code == 0, confirmed_page
    assert confirmed_page["outcome"]["result"] == "saved"
    assert confirmed_page["page"]["name"] == "production_progress"
    receipt = ProductionConfirmation.objects.get()
    assert SystemConfiguration.objects.get().mode == "production"
    assert notices("irreversible") == 1
    irreversible = AutomationNotice.objects.get(kind="irreversible")
    assert str(irreversible.correlation_id) == confirmed_page["correlation_id"]
    assert irreversible.command_type == "admin_cmd_post"
    # The notice names the campaign, as the retired command's did.
    assert irreversible.campaign_id == receipt.request.campaign_id
    # The same Apply again confirms nothing more and records nothing more.
    code, again, _ = confirm("typed=Production", "--yes")
    assert code == 0 and again["outcome"]["result"] == "saved", again
    assert ProductionConfirmation.objects.get() == receipt
    assert notices("irreversible") == 1

    # Production activation: its progress, read through get.
    progress = read(run, "production_progress", secret=secret)
    reader = approved(service, login, scope="read-only")
    assert ids(read(run, "production_progress", secret=reader)) == ids(progress)
    # Production is confirmed: Confirm Production offers no review now.
    code, after, _ = run("get", "go_live_confirm", secret=secret)
    assert code == 0 and "review" not in ids(after), after


def test_cancel_go_live_through_its_review(request, monkeypatch, tmp_path):
    """Cancel go-live's review offers its Apply, marked irreversible, with
    the reason; a blank reason and a missing --yes cancel nothing; the
    reason given cancels once, records the irreversible notice and lands on
    Check, the campaign a Testing draft again."""
    state = confirmed(request, monkeypatch, days=2)
    ring = request.getfixturevalue("ready_links")[2]
    service = runtime()
    run = runner(service, monkeypatch, tmp_path, ring)
    secret = approved(service, state.login)

    progress = read(run, "production_progress", secret=secret)
    assert "retry" not in ids(progress)
    code, review, _ = run(
        "post", "production_progress", "--form", "review_cancel", secret=secret
    )
    assert code == 0, review
    assert validate(review) == [] and review["outcome"]["result"] == "none"
    apply = form(review, "production-cancel-review-apply")
    # The same address the page's dialog posts its Apply to.
    assert apply["target"] == form(progress, "production-cancel-review-apply")["target"]
    assert apply["confirm"] == "irreversible" and apply["hidden"]["review"]
    assert "reason" in {field["name"] for field in apply["fields"]}
    saved = run.save(review, "cancel-review")

    def cancel(*extra):
        """Post the review's Apply with ``extra`` arguments."""
        return run(
            "post",
            "--from",
            saved,
            "--form",
            "production-cancel-review-apply",
            *extra,
            secret=secret,
        )

    code, refused, _ = cancel("reason=Dates moved")
    assert code == 4 and refused["error"]["code"] == "confirmation_required"
    code, refused, _ = cancel("reason=  ", "--yes")
    assert code == 1 and refused["error"]["code"] == "invalid", refused
    assert refused["error"]["reason"] == "unexpected_fields"
    assert not ProductionWithdrawal.objects.exists()
    code, cancelled, _ = cancel("reason=Dates moved", "--yes")
    assert code == 0, cancelled
    assert cancelled["outcome"]["result"] == "saved"
    assert cancelled["page"]["name"] == "go_live"
    withdrawal = ProductionWithdrawal.objects.get()
    assert withdrawal.reason == "Dates moved"
    assert Campaign.objects.get(pk=state.campaign.pk).state == "draft"
    assert notices("irreversible") == 1
    irreversible = AutomationNotice.objects.get(kind="irreversible")
    assert irreversible.campaign_id == state.campaign.pk
    # The same Apply again cancels nothing more and records nothing more.
    code, again, _ = cancel("reason=Dates moved", "--yes")
    assert code == 0 and again["outcome"]["result"] == "saved", again
    assert ProductionWithdrawal.objects.get() == withdrawal
    assert notices("irreversible") == 1


def assert_mail_waits(state, *, failed):
    """What the other pages say while the first emails aren't prepared (#4479).

    Home names the invitation, never the reminder, and links Production
    activation; so does a pause's preview. The schedules' own pages name the
    failure, once there is one.
    """
    browser = page_browser(state.login)
    with web_login():
        home = browser.get(reverse("admin:index"))
        mail = home.context["dashboard"]["next_mail"]
        assert (mail["kind"], mail["held"]) == ("initial", "preparing")
        assert b"data-home-invitation-waits" in home.content
        assert b"Next Family mailing" not in home.content
        schedules = browser.get(reverse("admin:schedule_settings"))
        calendar = browser.get(reverse("admin:schedule_calendar") + "?show=all")
        pause = post(
            browser,
            reverse("admin:delivery_control"),
            {"action": "preview_pause", "reason": "Wrong text"},
        )
    for page in (schedules, calendar):
        assert page.status_code == 200, page.content
        assert (b"Preparing mail failed" in page.content) is failed
    assert pause.status_code == 200, pause.content
    (mailing,) = pause.context["holds_up"]
    assert (mailing["kind"], mailing["held"]) == ("initial", "preparing")
    assert b"waits until its preparation is done and you resume." in pause.content


def test_an_invitation_that_comes_due_during_the_preparation(request, monkeypatch):
    """Live at once, with the invitation still ahead (#4479): Production
    activation names its time, and once that has passed, before the first emails
    are prepared, what it waits for."""
    original = setup_inputs.schedule

    def later(*args, **kwargs):
        """The invitation two days from now; the campaign began two days ago."""
        date = database_now().date() + timedelta(days=2)
        return original(*args, **(kwargs | {"date": date.isoformat()}))

    monkeypatch.setattr(setup_inputs, "schedule", later)
    state = confirmed(request, monkeypatch, days=-2)
    assert state.campaign.state == "active"
    demand = ActivationCatchUpDemand.objects.get(campaign=state.campaign)
    assert demand.completed_at is None
    due = ScheduleRevision.objects.filter(kind="initial").latest("created_at").due_at
    assert due > demand.cutoff
    browser = page_browser(state.login)
    with web_login():
        page = browser.get(state.path)
        assert page.status_code == 200, page.content
        assert page.context["invitation_at"] == due
        assert page.context["invitation_held"] is None
        assert b"The invitation to Families is planned for" in page.content
    with campaign_clock(due + timedelta(minutes=1)), web_login():
        page = browser.get(state.path)
    assert page.status_code == 200, page.content
    assert page.context["invitation_at"] == due
    assert page.context["invitation_held"] == "preparing"
    assert b"The invitation to Families was planned for" in page.content
    assert b"It goes out once this preparation is done." in page.content
    # Mail paused after that time: the line stays and says so (#4493).
    later_pause = due + timedelta(seconds=30)
    monkeypatch.setattr(confirmation_progress, "held_since", lambda _: later_pause)
    with campaign_clock(due + timedelta(minutes=1)), web_login():
        page = browser.get(state.path)
    assert page.status_code == 200, page.content
    assert page.context["invitation_at"] == due
    assert page.context["invitation_held"] == "overdue"
    assert b"Mail is paused, so it goes out only once mail is resumed." in page.content


def test_retry_failed_mail_preparation(request, monkeypatch, tmp_path):
    """Production activation's Retry is offered only once preparation failed;
    posting it retries once, and the same control again retries nothing."""
    state = confirmed(request, monkeypatch, days=-2)
    ring = request.getfixturevalue("ready_links")[2]
    service = runtime()
    run = runner(service, monkeypatch, tmp_path, ring)
    secret = approved(service, state.login)
    demand = ActivationCatchUpDemand.objects.get(campaign=state.campaign)

    progress = read(run, "production_progress", secret=secret)
    assert "retry" not in ids(progress) and "review_cancel" not in ids(progress)
    assert_mail_waits(state, failed=False)
    with work_transaction():
        act(
            act(_status(TaskRun.objects.get(pk=demand.task_root_id)), "claim"),
            "permanent_failure",
        )
    assert_mail_waits(state, failed=True)
    progress = read(run, "production_progress", secret=secret)
    saved = run.save(progress, "progress")
    code, retried, _ = run("post", "--from", saved, "--form", "retry", secret=secret)
    assert code == 0, retried
    assert retried["outcome"]["result"] == "saved"
    latest = TaskRun.objects.filter(root_id=demand.task_root_id).latest(
        "retry_sequence"
    )
    assert latest.retry_sequence == 1 and latest.state == "queued"
    code, repeat, _ = run("post", "--from", saved, "--form", "retry", secret=secret)
    # The control no longer matches the step: the page does nothing more.
    assert code == 0 and repeat["outcome"]["result"] == "saved", repeat
    assert TaskRun.objects.filter(root_id=demand.task_root_id).count() == 2
    assert "retry" not in ids(read(run, "production_progress", secret=secret))


def test_retry_a_failed_cleanup(cleanup_page, auth_service, monkeypatch, tmp_path):
    """Prepare's Retry of a failed Testing cleanup, through its own owner, once."""
    _, _browser, _, _, cleanup = cleanup_page
    run = runner(auth_service, monkeypatch, tmp_path, rings())
    _, secret, _ = paired(auth_service)
    fail_cleanup(cleanup, monkeypatch)
    prepare = read(run, "go_live_prepare", secret=secret)
    saved = run.save(prepare, "prepare")
    code, retried, _ = run("post", "--from", saved, "--form", "retry", secret=secret)
    assert code == 0, retried
    assert retried["outcome"]["result"] == "saved"
    assert TaskRun.objects.filter(root_id=cleanup.task_id).count() == 2
    code, repeat, _ = run("post", "--from", saved, "--form", "retry", secret=secret)
    # The control no longer matches the step: the page does nothing more.
    assert code == 0 and repeat["outcome"]["result"] == "saved", repeat
    assert TaskRun.objects.filter(root_id=cleanup.task_id).count() == 2
    assert "retry" not in ids(read(run, "go_live_prepare", secret=secret))


def test_retry_a_failed_stop(prepare_page, auth_service, monkeypatch, tmp_path):
    """Check's Retry stopping go-live, for a go-live stopped before #205
    whose links are still being discarded and whose discard failed, once."""
    harness, browser, admin, transition = prepare_page
    run = runner(auth_service, monkeypatch, tmp_path, rings())
    _, secret, _ = paired(auth_service)
    start(transition, admin)
    refreshed(harness)
    preparation = prepare_links(transition.pk, admin)
    assert run_link_task(harness, preparation.task_id)
    cancellation = discard(preparation, admin)
    stop(browser)
    fail(cancellation.task_id)
    check = read(run, "go_live", secret=secret)
    saved = run.save(check, "check")
    code, retried, _ = run(
        "post", "--from", saved, "--form", "retry_stop", secret=secret
    )
    assert code == 0, retried
    assert retried["outcome"]["result"] == "saved"
    assert TaskRun.objects.filter(root_id=cancellation.task_id).count() == 2
    code, repeat, _ = run(
        "post", "--from", saved, "--form", "retry_stop", secret=secret
    )
    # The control no longer matches the step: the page does nothing more.
    assert code == 0 and repeat["outcome"]["result"] == "saved", repeat
    assert TaskRun.objects.filter(root_id=cancellation.task_id).count() == 2
