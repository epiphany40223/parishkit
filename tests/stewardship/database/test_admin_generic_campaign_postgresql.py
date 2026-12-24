"""Schedules, changes, the Family portal and campaign settings through ``pk-admin``.

#2780 retires ``schedule show``/``preview``/``confirm``, ``config request
show``/``cancel``, ``portal maintenance show``/``set``, ``campaign
show``/``preview``/``confirm``, ``campaign create-preview``/``create`` and
``campaign shares``/``shares-preview``/``shares-confirm``. Each page's whole
flow works through the generic interface (#2779), proved here end to end on
the restricted web login: a schedule's edit reviewed and applied, and its
deletion; a draft's dates reviewed with its schedules; the change's status
page; a stuck live end-date change cancelled
from that page; the Family portal closed and reopened; a draft's settings
reviewed and applied; the first campaign created; and a campaign's Share
options changed. Process admission is replaced by the test's own Django
assembly; everything after it is real.
"""

# ruff: noqa: F811 -- imported pytest fixtures are injected by name.

from uuid import uuid4

import pytest

from parishkit.stewardship.accounts import family_maintenance
from parishkit.stewardship.accounts.automation_models import AutomationNotice
from parishkit.stewardship.accounts.configuration_installation import (
    DatabaseMaterializer,
    install_request,
)
from parishkit.stewardship.accounts.request_models import ConfigurationChangeRequest
from parishkit.stewardship.audit.models import AuditEvent
from parishkit.stewardship.campaigns.models import (
    Campaign,
    CampaignConfigurationAbort,
)

from ..source_samples import source
from .admin_cli_helpers.generic import form, runner
from .admin_cli_helpers.settings import shares_draft
from .automation_builders import paired
from .test_admin_generic_test_sends_postgresql import rings
from .test_family_maintenance_postgresql import family, maintenance
from .test_live_end_date_postgresql import installed, live
from .test_schedule_views_postgresql import setup as draft_with_reminder
from .test_source_families_postgresql import (  # noqa: F401
    publish,
    source_singletons,
)

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture(autouse=True)
def fresh_state():
    """No test sees another test's cached Family portal switch state."""
    family_maintenance._cache.update(at=None)
    yield
    family_maintenance._cache.update(at=None)


def generic(service, monkeypatch, tmp_path):
    """The generic runner and a full-scope session's secret and row."""
    run = runner(service, monkeypatch, tmp_path, rings())
    _, secret, row = paired(service)
    return run, secret, row


def requests():
    """Every configuration change request's id, oldest first."""
    return list(
        ConfigurationChangeRequest.objects.order_by("created_at").values_list(
            "pk", flat=True
        )
    )


def applied(service, request_id):
    """Install a request as the configuration installer does; it applies."""
    receipt = install_request(
        service.store, request_id=request_id, correlation_id=uuid4()
    )
    assert receipt.state == "applied", receipt


def reviewed(run, secret, page, form_id, *fields, name="page"):
    """Post a page's form; the review answer, which offers an Apply form."""
    code, review, _ = run(
        "post",
        "--from",
        run.save(page, name),
        "--form",
        form_id,
        *fields,
        secret=secret,
    )
    assert code == 0, review
    assert review["outcome"]["result"] == "none", review
    return review


def saved_directly(run, secret, page, form_id, *fields):
    """Post a campaign wizard page's form, which saves directly (#1404)."""
    code, landed, _ = run(
        "post",
        "--from",
        run.save(page, "page"),
        "--form",
        form_id,
        *fields,
        secret=secret,
    )
    assert code == 0, landed
    assert landed["outcome"]["result"] == "saved", landed
    return landed


def apply(run, secret, review, form_id, *extra):
    """Post a review answer's Apply form; the page the change lands on."""
    apply_form = form(review, form_id)
    assert apply_form["available"] and apply_form["hidden"]["preview"], apply_form
    code, landed, _ = run(
        "post",
        "--from",
        run.save(review, "review"),
        "--form",
        form_id,
        *extra,
        secret=secret,
    )
    assert code == 0, landed
    assert landed["outcome"]["result"] == "saved", landed
    return landed


def schedules(store):
    """The applied schedules, by id."""
    return {
        row["id"]: row["values"]
        for row in store.active().document()["sections"]["schedules"]
    }


def test_a_schedule_is_edited_and_deleted_and_its_change_read_through_post(
    auth_service, google, monkeypatch, tmp_path
):
    """Dates and mail schedules: Edit's review and Apply, the change's status
    page, and the list's Delete (destructive, so ``--yes``)."""
    store = auth_service.store
    live(store)
    run, secret, _ = generic(auth_service, monkeypatch, tmp_path)
    [reminder] = [
        key for key, values in schedules(store).items() if values["kind"] == "reminder"
    ]

    code, page, _ = run("get", "schedule_settings", secret=secret)
    assert code == 0, page
    delete = form(page, "schedule-actions")
    assert reminder in {choice["value"] for choice in delete["fields"][0]["choices"]}

    # Edit: the entry form's review, then its dialog's Apply.
    code, edit, _ = run(
        "get", "schedule_edit", f"schedule_id={reminder}", secret=secret
    )
    assert code == 0, edit
    known = requests()
    review = reviewed(
        run, secret, edit, "schedule-entry-form", "schedule-time=10:30", name="edit"
    )
    assert requests() == known
    landed = apply(run, secret, review, "schedule-review-apply")
    [request_id] = set(requests()) - set(known)
    # Apply follows the change to its status page, which shows it pending.
    assert landed["page"]["name"] == "configuration_request"
    assert landed["page"]["args"] == {"request_id": str(request_id)}
    assert landed["live"]
    applied(auth_service, request_id)
    assert schedules(store)[reminder]["time"].startswith("10:30")

    # The change's status page, which a read-only session reads too.
    _, reader, _ = paired(auth_service, scope="read-only")
    code, status, _ = run(
        "get", "configuration_request", f"request_id={request_id}", secret=reader
    )
    assert code == 0, status
    assert status["page"]["name"] == "configuration_request"
    assert not status["live"]

    # Delete: a destructive confirmation, refused without --yes.
    code, page, _ = run("get", "schedule_settings", secret=secret)
    saved = run.save(page, "schedules")
    argv = ("post", "--from", saved, "--form", "schedule-actions")
    known = requests()
    code, refused, _ = run(*argv, f"schedule_id={reminder}", secret=secret)
    assert code == 4 and refused["error"]["code"] == "confirmation_required"
    assert requests() == known
    code, landed, _ = run(*argv, f"schedule_id={reminder}", "--yes", secret=secret)
    assert code == 0, landed
    [request_id] = set(requests()) - set(known)
    applied(auth_service, request_id)
    assert reminder not in schedules(store)


def test_a_drafts_dates_are_reviewed_with_its_schedules_through_post(
    auth_service, google, monkeypatch, tmp_path
):
    """Dates and mail schedules' date review (the address Campaign settings
    sends a draft's date change to): its form, drawn with the proposed dates
    and every schedule in the campaign's zone, posts as drawn; its dialog's
    Apply records the change."""
    store = auth_service.store
    campaign, _ = draft_with_reminder(store)
    run, secret, _ = generic(auth_service, monkeypatch, tmp_path)
    code, page, _ = run(
        "get", "schedule_settings", "end_date=2054-10-28", secret=secret
    )
    assert code == 0, page
    dates = form(page, "schedule-dates-form")
    assert dates["hidden"]["zone"] == campaign.active_configuration.values["timezone"]
    known = requests()
    review = reviewed(run, secret, page, "schedule-dates-form", name="dates")
    assert requests() == known
    apply(run, secret, review, "schedule-dates-review-apply")
    [request_id] = set(requests()) - set(known)
    applied(auth_service, request_id)
    campaign.refresh_from_db()
    assert campaign.active_configuration.values["end_date"] == "2054-10-28"


def test_a_stuck_end_date_change_is_cancelled_on_its_status_page(
    auth_service, google, monkeypatch, tmp_path
):
    """A live campaign's end-date change, made through Campaign settings and
    stopped once its candidate is prepared, is cancelled with Change status'
    own form; the page's event names the session's Administrator."""
    store = auth_service.store
    live(store)
    run, secret, row = generic(auth_service, monkeypatch, tmp_path)
    code, page, _ = run("get", "campaign_settings", secret=secret)
    assert code == 0, page
    known = requests()
    review = reviewed(run, secret, page, "settings-form", "end_date=2054-11-15")
    apply(run, secret, review, "campaign-review-apply")
    [request_id] = set(requests()) - set(known)
    checkpoint = DatabaseMaterializer.checkpoint

    def interrupted(materializer, state, **kwargs):
        """The installer stops once the candidate is prepared."""
        if state == "prepared":
            raise RuntimeError("synthetic interruption")
        return checkpoint(materializer, state, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(DatabaseMaterializer, "checkpoint", interrupted)
        with pytest.raises(RuntimeError, match="synthetic interruption"):
            installed(store, request_id)

    code, status, _ = run(
        "get", "configuration_request", f"request_id={request_id}", secret=secret
    )
    assert code == 0, status
    cancel = form(status, "change-cancel")
    assert cancel["available"] and cancel["hidden"]["request"] == str(request_id)
    # Its confirmation dialog marks it: refused without --yes.
    assert cancel["confirm"] == "destructive"
    saved = run.save(status, "status")
    argv = ("post", "--from", saved, "--form", "change-cancel", "reason=Keep it.")
    code, refused, _ = run(*argv, secret=secret)
    assert code == 4 and refused["error"]["code"] == "confirmation_required"
    assert not CampaignConfigurationAbort.objects.exists()
    code, landed, _ = run(*argv, "--yes", secret=secret)
    assert code == 0, landed
    assert landed["page"]["name"] == "configuration_request"
    [event] = AuditEvent.objects.filter(event_type="campaign_end_date_cancelled")
    assert event.subject_id == request_id and event.actor_id == row.principal_id
    assert CampaignConfigurationAbort.objects.count() == 1


def test_the_family_portal_is_closed_and_reopened_through_post(
    auth_service, google, monkeypatch, tmp_path
):
    """Family portal availability's Close and Reopen: privileged, so each
    needs ``--yes`` and leaves the fresh-gate trail, as the retired command
    did."""
    run, secret, row = generic(auth_service, monkeypatch, tmp_path)

    def trail():
        """The fresh-gate events and fresh-gated notices so far."""
        return (
            AuditEvent.objects.filter(event_type="automation_fresh_gate").count(),
            AutomationNotice.objects.filter(kind="fresh_gated").count(),
        )

    _, reader, _ = paired(auth_service, scope="read-only")
    code, page, _ = run("get", "family_portal", secret=reader)
    assert code == 0, page
    close = form(page, "close")
    assert close["confirm"] == "privileged" and close["available"]
    saved = run.save(page, "portal")
    argv = ("post", "--from", saved, "--form", "close", "message=Back by 3 PM.")
    code, refused, _ = run(*argv, secret=secret)
    assert code == 4 and refused["error"]["code"] == "confirmation_required"
    assert not maintenance(family("get", "/")) and trail() == (0, 0)

    code, landed, _ = run(*argv, "--yes", secret=secret)
    assert code == 0, landed
    assert landed["page"]["name"] == "family_portal"
    started = AuditEvent.objects.get(event_type="family_maintenance_started")
    assert started.actor_id == row.principal_id
    assert started.auditcontext.context == {"review_reason": "Back by 3 PM."}
    assert trail() == (1, 1)
    closed = family("get", "/")
    assert closed.status_code == 503 and b"Back by 3 PM." in closed.content

    # Closing a closed portal is the page's refusal; nothing more recorded.
    code, again, _ = run(*argv, "--yes", secret=secret)
    assert code == 1, again
    assert trail() == (1, 1)

    reopen = form(landed, "open")
    assert reopen["confirm"] == "privileged"
    code, reopened, _ = run(
        "post",
        "--from",
        run.save(landed, "closed"),
        "--form",
        "open",
        "--yes",
        secret=secret,
    )
    assert code == 0, reopened
    assert AuditEvent.objects.filter(event_type="family_maintenance_ended").count() == 1
    assert trail() == (2, 2)
    assert not maintenance(family("get", "/"))


def test_a_drafts_settings_are_saved_through_post(
    auth_service, google, monkeypatch, tmp_path
):
    """A Testing draft's Campaign settings: inside the campaign wizard its
    Save records the change directly (a live campaign's review and Apply are
    in the end-date test above)."""
    store = auth_service.store
    campaign, _ = draft_with_reminder(store)
    run, secret, _ = generic(auth_service, monkeypatch, tmp_path)
    code, page, _ = run("get", "campaign_settings", secret=secret)
    assert code == 0, page
    known = requests()
    saved_directly(run, secret, page, "settings-form", "name=Renewal campaign")
    [request_id] = set(requests()) - set(known)
    applied(auth_service, request_id)
    campaign.refresh_from_db()
    assert campaign.active_configuration.values["name"] == "Renewal campaign"


def test_the_first_campaign_is_created_through_post(
    auth_service, google, source_singletons, monkeypatch, tmp_path
):
    """Create the campaign's form, its review and Apply add the deployment's
    first campaign; the page is then unavailable for good, which a ``get``
    says through the web's whole middleware stack (#3762)."""
    publish(source())
    run, secret, _ = generic(auth_service, monkeypatch, tmp_path)
    code, page, _ = run("get", "campaign_create", secret=secret)
    assert code == 0, page
    [create] = [
        item
        for item in page["forms"]
        if item["target"]["page"] == "campaign_create" and item["fields"]
    ]
    review = reviewed(
        run,
        secret,
        page,
        create["id"],
        "name=First campaign",
        "start_date=2054-10-01",
        "end_date=2054-10-31",
    )
    assert not Campaign.objects.exists()
    apply(run, secret, review, "campaign-create-review-apply")
    [request_id] = requests()
    applied(auth_service, request_id)
    [campaign] = Campaign.objects.all()
    assert campaign.active_configuration.values["name"] == "First campaign"
    code, refused, _ = run("get", "campaign_create", secret=secret)
    assert code == 1 and refused["status"] == 409, refused
    assert refused["error"]["code"] == "not_available", refused


def test_share_options_are_saved_through_post(
    auth_service, google, monkeypatch, tmp_path
):
    """A Testing draft's Share options, relabelled, moved, deleted and added
    through the form the table editor draws (#2995), with no script: inside
    the campaign wizard its Save
    records the change directly."""
    store = auth_service.store
    campaign, _ = shares_draft(store)
    run, secret, _ = generic(auth_service, monkeypatch, tmp_path)
    code, page, _ = run("get", "share_settings", secret=secret)
    assert code == 0, page
    [save] = [
        item
        for item in page["forms"]
        if item["target"]["page"] == "share_settings" and item["fields"]
    ]
    fields = {item["name"]: item for item in save["fields"]}
    before = [
        option["label"]
        for option in campaign.active_configuration.values["share_options"]
    ]
    last = len(before)
    assert fields["options-0-label"]["label"] == "Full label (option 1)"
    assert fields["options-0-label"]["limits"]["max_length"] == 1024
    assert fields["options-0-ORDER"]["value"] == "1"
    assert fields["options-1-DELETE"]["label"] == "Delete option 2"
    # The blank last row adds an option; left blank it sends no order.
    assert fields[f"options-{last}-ORDER"]["value"] == ""
    known = requests()
    saved_directly(
        run,
        secret,
        page,
        save["id"],
        "options-2-label=Weekly gift",
        f"options-0-ORDER={last + 1}",
        "options-1-DELETE=on",
        f"options-{last}-label=A gift card",
        f"options-{last}-ORDER=2",
    )
    [request_id] = set(requests()) - set(known)
    applied(auth_service, request_id)
    campaign.refresh_from_db()
    labels = [
        option["label"]
        for option in campaign.active_configuration.values["share_options"]
    ]
    assert labels == ["A gift card", "Weekly gift", *before[3:], before[0]]
