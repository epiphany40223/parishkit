"""A user, leader or text change applied while going live (#4026, migration 0285).

Every change goes through the real path: the Users page, or a recorded request
that the configuration installer applies. Adding people must not stop a go-live,
neither while Testing data is deleted nor before Confirm Production. A change to
what the sample test showed does stop it, in words, until go-live is stopped, a
new sample is sent and go-live is started again.
"""

# ruff: noqa: F811 -- imported fixture dependencies are injected by pytest name.

import json
import logging
import re
from datetime import timedelta
from html import unescape
from uuid import uuid4

import pytest
from django.db import DatabaseError, connection, transaction
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from parishkit.stewardship.accounts import (
    confirmation_commands,
    go_live_banner,
    go_live_commands,
    go_live_confirm_views,
    go_live_prepare,
    going_live,
    user_views,
)
from parishkit.stewardship.accounts.confirmation_readiness import (
    sample_outdated,
    sample_settings,
)
from parishkit.stewardship.accounts.go_live_views import PROBLEMS
from parishkit.stewardship.accounts.request_models import ConfigurationChangeRequest
from parishkit.stewardship.accounts.runtime_models import SystemConfiguration
from parishkit.stewardship.accounts.sessions import database_now, issue_admin
from parishkit.stewardship.accounts.user_changes import plan_changes
from parishkit.stewardship.campaigns import cleanup_tasks
from parishkit.stewardship.campaigns.cleanup_tasks import TASK_TYPE, cleanup_handler
from parishkit.stewardship.campaigns.confirmation_models import (
    ActivationImpactRevision,
    ProductionConfirmation,
)
from parishkit.stewardship.campaigns.go_live_sequencing import refresh_command_id
from parishkit.stewardship.campaigns.models import (
    ActivationCatchUpDemand,
    Campaign,
    CampaignTransition,
)
from parishkit.stewardship.campaigns.production_models import (
    ProductionTransitionRequest,
)
from parishkit.stewardship.campaigns.runtime import campaign_transaction
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.jobs.dispatch import claim_hint, recover_hint
from parishkit.stewardship.jobs.models import TaskRun
from parishkit.stewardship.jobs.queues import WorkQueue
from parishkit.stewardship.jobs.storage import TaskNotAdmitted
from parishkit.stewardship.jobs.storage import _status as task_status
from parishkit.stewardship.source.refresh_models import SourceRefreshCommand

from ..test_sample_settings import example, variants
from .auth_builders import google, signed_in  # noqa: F401
from .campaign_builders import change
from .cleanup_builders import run
from .confirmation_builders import fresh
from .dated_setup import dated_setup
from .earlier_guards import FILES, definition_before
from .leader_builders import grant_role
from .response_builders import response_source
from .role_grants import seed_user
from .snapshots import db_snapshots  # noqa: F401
from .source_builders import prepare as staged
from .source_builders import promote
from .task_logins import task_login, web_login
from .taskrun_builders import act
from .test_artwork_views_postgresql import carried, confirmed, image
from .test_campaign_views_postgresql import apply as install_change
from .test_confirmation_sql_postgresql import confirmation_values
from .test_go_live_cleanup_postgresql import send_sample
from .test_go_live_confirm_postgresql import (  # noqa: F401
    apply,
    backdate,
    binding,
    bootstrapped,
    config_role,
    confirmable,
    ready_cleanup,
    ready_links,
    review,
    setup_service,
    shown,
)
from .test_go_live_prepare_postgresql import (  # noqa: F401
    NAVIGATE,
    PREPARE,
    cleanup_page,
    fail,
    fail_cleanup,
    prepare_page,
    stop,
)
from .test_go_live_prepare_postgresql import ready as ready_to_confirm
from .test_go_live_sequencing_postgresql import refreshed, start
from .test_leader_emails_postgresql import add_users
from .test_setup_views_postgresql import post
from .test_taskrun_postgresql import expire
from .user_builders import user_change

pytestmark = pytest.mark.django_db(transaction=True)

LEADER = ("leader@example.org", "Leader, Lee", "ministry_leader")
FROZEN = (FILES / "migrations/0285_going_live_changes.sql").read_text(encoding="utf-8")
GUARD = "stewardship_production_confirmation_guard_v1"
EFFECT = "stewardship_production_confirmation_effect_v1"
CLAIM = "stewardship_cleanup_claim_v1"
RECOVERY = "stewardship_cleanup_recovery_v1"
SAMPLE = "requires the campaign, emails and mail account"


def earlier(name):
    """``name``'s definition before 0285: the confirmation's from its last frozen
    file, the deletion's (only ever in the baseline) with its comparison back."""
    if name in {GUARD, EFFECT}:
        return definition_before("0285", name)
    now = definition_before("9999", name)
    kept, row, request = {
        CLAIM: (
            "          AND s.mode='testing' AND NOT s.restore_review_required",
            "s",
            "r",
        ),
        RECOVERY: ("          AND NOT s.restore_review_required", "s", "request"),
    }[name]
    assert now.count(kept) == 1
    return now.replace(
        kept,
        f"{kept} AND {row}.active_configuration_id={request}.configuration_id",
    )


def update(store, section, chosen, values):
    """Apply ``values`` to the one record of ``section`` that ``chosen`` accepts."""
    rows = store.active().document()["sections"][section]
    [row] = [row for row in rows if chosen(row["values"])]
    if "settings" in values:
        values = {"settings": row["values"]["settings"] | values["settings"]}
    patch = [
        {"operation": "update", "section": section, "id": row["id"], "values": values}
    ]
    assert change(store, store.active(), uuid4(), patch).state == "applied"


def user(store, email, **values):
    """Change or delete (``delete=True``) the user ``email``, as the Users page
    plans it."""
    records = store.active().document()["sections"]["login_rules"]
    [row] = [row for row in records if row["values"].get("email") == email]
    _, patch = plan_changes(records, [{"id": row["id"], **values}])
    assert change(store, store.active(), uuid4(), patch).state == "applied"


def reword(store, subject="Another invitation"):
    """Give the invitation another subject, as Pages and emails saves it: a new
    revision, which its schedule selects. Returns the subject before."""
    sections = store.active().document()["sections"]
    [old] = [row for row in sections["content"] if row["values"]["slot"] == "initial"]
    [mail] = [
        row for row in sections["schedules"] if row["values"]["kind"] == "initial"
    ]
    new = str(uuid4())
    patch = [
        {"operation": "remove", "section": "content", "id": old["id"]},
        {
            "operation": "add",
            "section": "content",
            "id": new,
            "values": old["values"] | {"subject": subject},
        },
        {
            "operation": "update",
            "section": "schedules",
            "id": mail["id"],
            "values": {"template_version": new, "subject": subject},
        },
    ]
    assert change(store, store.active(), uuid4(), patch).state == "applied"
    return old["values"]["subject"]


def reply_to(store, address):
    """Change the Reply-to address, as Integrations saves it."""
    update(
        store,
        "integrations",
        lambda row: row["kind"] == "email",
        {"settings": {"reply_to": address}},
    )


# Each kind of change that Start's sample test does not cover.
SHOWN = {
    "an email": reword,
    "the campaign": lambda store: update(
        store, "campaigns", lambda row: True, {"name": "Another name"}
    ),
    "the sender": lambda store: reply_to(store, "another@example.org"),
    "the mail account": lambda store: update(
        store,
        "integrations",
        lambda row: row["kind"] == "google_workspace",
        {"settings": {"delegated_email": "another@example.org"}},
    ),
}


def campaign_value(key, value):
    """A change of one campaign value."""
    return lambda store: update(store, "campaigns", lambda row: True, {key: value})


def added_then(**values):
    """A leader added, then changed or removed."""

    def apply_both(store):
        """Both changes, each applied by itself."""
        add_users(store, LEADER)
        user(store, LEADER[0], **values)

    return apply_both


# Each kind of change that stops nothing, beside a leader added.
HARMLESS = {
    "leader roles": campaign_value("ministry_leader_roles", ["Coordinator"]),
    "inactive roles": campaign_value("ministry_inactive_roles", ["Retired"]),
    "the No-reminders WorkGroup": campaign_value("reminder_workgroup", "No reminders"),
    "the parish name": lambda store: update(
        store, "parish", lambda row: True, {"name": "Another parish name"}
    ),
    "a user removed": added_then(delete=True),
    "a role changed": added_then(role="staff"),
}


def active():
    """The configuration version in use now."""
    return SystemConfiguration.objects.get().active_configuration_id


def begun(ready_cleanup):
    """Start go-live as the web login; its deletion is queued, not yet run."""
    login, service, campaign = ready_cleanup
    with web_login():
        _, _, token = go_live_commands.verify_preview(login, service, campaign.pk)
        return go_live_commands.start_cleanup(
            login, service, campaign.pk, preview_token=token, acknowledge=True
        )


def test_a_leader_added_on_the_users_page_does_not_stop_confirm(confirmable):
    """Added after Start: Confirm still goes through, on the version in use now."""
    browser, _, arguments, row = confirmable
    user_change(
        arguments[1].store,
        browser,
        "/admin/users/new/",
        dict(zip(("email", "name", "role"), LEADER, strict=True)),
    )
    assert row.configuration_id != active()
    page, confirm = shown(browser)
    assert confirm.state == "ready", page.context.get("problems")
    answer = apply(browser, binding(review(browser)))
    assert answer.status_code == 303, answer.content
    assert SystemConfiguration.objects.get().mode == "production"
    assert ProductionConfirmation.objects.count() == 1
    assert CampaignTransition.objects.get().configuration_id == active()


def test_the_users_dialogs_name_no_test_email_while_going_live(
    confirmable, monkeypatch
):
    """A user added then stops nothing, so they don't say that a test ends (#4500):
    the closed gate alone decides, whatever still counts."""
    browser = confirmable[0]
    said = str(user_views.TEST_VOIDED)
    monkeypatch.setattr(user_views, "counting_email", lambda *_: "invitation")
    with web_login():
        page = browser.get("/admin/users/")
        assert page.status_code == 200 and said not in page.content.decode()
        monkeypatch.setattr(user_views, "under_way", lambda _: False)
        assert said in browser.get("/admin/users/").content.decode()


@pytest.mark.parametrize("kind", HARMLESS)
def test_a_change_the_sample_does_not_show_stops_nothing(confirmable, kind):
    """The step stays ready, and Apply confirms on the version in use now."""
    browser, _, arguments, row = confirmable
    HARMLESS[kind](arguments[1].store)
    assert row.configuration_id != active()
    page, confirm = shown(browser)
    assert confirm.state == "ready", page.context.get("problems")
    answer = apply(browser, binding(review(browser)))
    assert answer.status_code == 303, answer.content
    assert CampaignTransition.objects.get().configuration_id == active()


def test_another_administrator_confirms_after_the_starter_lost_the_role(
    confirmable,
):
    """Nothing binds a go-live to who started it: the starter is refused, and
    an Administrator added since confirms."""
    browser, login, arguments, _ = confirmable
    store = arguments[1].store
    token = binding(review(browser))
    add_users(store, ("other@example.org", "Other, Olive", "administrator"))
    user(store, "admin@example.org", role="staff")
    assert apply(browser, token).status_code == 403
    assert not ProductionConfirmation.objects.exists()
    other = seed_user(
        google_subject="another-google-subject",
        email="other@example.org",
        hosted_domain="example.org",
    )
    issue_admin(login, other.pk, store=store, authenticated_at=database_now())
    browser.cookies["pk_admin"] = login.session.session_key
    assert shown(browser)[1].state == "ready"
    assert apply(browser, binding(review(browser))).status_code == 303
    assert ProductionConfirmation.objects.get().actor_id == other.pk


def test_the_catch_up_records_the_version_in_use(request, monkeypatch):
    """A campaign that starts at once: its catch-up goes by the version of now."""
    dated_setup(monkeypatch, -1)
    browser, _, arguments, row = request.getfixturevalue("confirmable")
    add_users(arguments[1].store, LEADER)
    assert apply(browser, binding(review(browser))).status_code == 303
    demand = ActivationCatchUpDemand.objects.get()
    assert demand.configuration_id == active() != row.configuration_id


def test_a_user_added_during_the_refresh_does_not_stop_it(prepare_page):
    """Go-live's own refresh, under way when a user is added, is promoted, and
    the links it makes count: Confirm Production opens."""
    harness, browser, admin, request = prepare_page
    start(request, admin)
    snapshot, claim = staged(response_source())
    grant_role(harness.service.store, "other@example.org", "staff")
    promote(snapshot, claim, harness.campaign, harness.rings)
    _, confirm = shown(browser)
    # This harness lacks other settings that going live needs.
    assert confirm.state == "problems"
    assert "go_live_settings_changed" not in confirm.preview.problems


def test_a_leader_added_during_the_deletion_does_not_stop_it(ready_cleanup):
    """The deletion of Testing data goes on and ends."""
    status = begun(ready_cleanup)
    add_users(ready_cleanup[1].store, LEADER)
    with task_login(ServiceRole.WORKER, exact=True, reconnect=True):
        assert run(status), TaskRun.objects.get(pk=status.task_id).state
    row = ProductionTransitionRequest.objects.get(pk=status.request_id)
    assert row.state == "cleanup_complete"
    assert TaskRun.objects.get(pk=status.task_id).state == "succeeded"


def test_a_leader_added_between_review_and_apply_is_named(confirmable):
    """Apply says that users or settings changed, not ParishSoft; a new Review
    and Apply then confirm."""
    browser, _, arguments, _ = confirmable
    token = binding(review(browser))
    add_users(arguments[1].store, LEADER)
    refused = apply(browser, token)
    assert refused.status_code == 409, refused.content
    text = refused.content.decode()
    assert 'data-go-live-confirm-refused="settings"' in text, text
    assert "ParishSoft" not in text
    assert apply(browser, binding(review(browser))).status_code == 303


def test_a_leader_added_while_apply_runs_is_named(confirmable, monkeypatch):
    """The change lands after Apply's own preview: the final transaction refuses
    it, and the dialog says that users or settings changed."""
    browser, _, arguments, _ = confirmable
    token = binding(review(browser))
    confirm = confirmation_commands.confirm

    def late(*args, **options):
        """Confirm, once the installer (not the web login) has added a leader."""
        monkeypatch.setattr(confirmation_commands, "confirm", confirm)
        with connection.cursor() as cursor:
            cursor.execute("RESET SESSION AUTHORIZATION")
        add_users(arguments[1].store, LEADER)
        with connection.cursor() as cursor:
            cursor.execute("SET SESSION AUTHORIZATION pk_stewardship_web")
        return confirm(*args, **options)

    monkeypatch.setattr(confirmation_commands, "confirm", late)
    refused = apply(browser, token)
    assert refused.status_code == 409, refused.content
    assert b'data-go-live-confirm-refused="settings"' in refused.content
    assert not ProductionConfirmation.objects.exists()
    assert apply(browser, binding(review(browser))).status_code == 303


@pytest.mark.parametrize("kind", SHOWN)
def test_a_change_of_what_the_sample_showed_is_refused(confirmable, kind):
    """In words on the page, and by the guard itself for a caller that asks
    nothing first, with every other input current."""
    browser, login, arguments, row = confirmable
    with web_login():
        preview, _, token = fresh(arguments)
        browser.cookies["pk_admin"] = login.session.session_key
        values = confirmation_values(row, login, preview, token)
    SHOWN[kind](arguments[1].store)
    page, confirm = shown(browser)
    assert confirm.state == "problems"
    assert "go_live_settings_changed" in confirm.preview.problems
    assert "send a new test email" in page.content.decode()
    assert b"data-go-live-stop" in page.content
    refused = apply(browser, binding_of(preview, login, row, arguments))
    assert b'data-go-live-confirm-refused="problems"' in refused.content
    values |= dict(
        expected_campaign_version=Campaign.objects.get(pk=row.campaign_id).version,
        expected_runtime_version=SystemConfiguration.objects.get().version,
        impact_revision=confirm.preview.readiness.impact_revision,
    )
    with web_login(), pytest.raises(DatabaseError, match=SAMPLE):
        create(row, values)
    assert not ProductionConfirmation.objects.exists()


def binding_of(preview, login, row, arguments):
    """The signed Review of ``preview``, as the dialog holds it."""
    readiness = preview.readiness
    return go_live_confirm_views.signing.Signer(
        salt=go_live_confirm_views.SALT
    ).sign_object(
        {
            "actor": str(login.portal_session.principal_id),
            "request": str(row.pk),
            "generation": str(arguments[-1]),
            "digest": readiness.digest,
            "settings": readiness.settings,
            "target": readiness.target_state,
            "counts": confirmation_commands.preview_counts(preview),
            "key": str(uuid4()),
        }
    )


def create(row, values):
    """Insert a confirmation under its locks, asking nothing first."""
    with campaign_transaction(row.campaign_id, correlation_id=uuid4()):
        return ProductionConfirmation.objects.create(**values)


def test_the_guard_binds_the_version_that_was_checked(confirmable):
    """A confirmation made on the version before a leader was added is refused;
    with the versions of now it is admitted and records the one in use."""
    browser, login, arguments, row = confirmable
    with web_login():
        preview, _, token = fresh(arguments)
        values = confirmation_values(row, login, preview, token)
    add_users(arguments[1].store, LEADER)
    now = dict(
        expected_campaign_version=Campaign.objects.get(pk=row.campaign_id).version,
        expected_runtime_version=SystemConfiguration.objects.get().version,
        impact_revision=ActivationImpactRevision.objects.get().version,
    )
    with web_login():
        old = (
            values
            | now
            | {"expected_runtime_version": values["expected_runtime_version"]}
        )
        with pytest.raises(DatabaseError, match="confirmation inputs changed"):
            create(row, old)
        create(row, values | now)
    assert CampaignTransition.objects.get().configuration_id == active()


def test_the_way_out_of_a_changed_invitation_works(
    ready_cleanup, confirmable, tmp_path
):
    """Stop go-live, send a new test email, and going live can start again."""
    browser, login, arguments, row = confirmable
    _, service, campaign = ready_cleanup
    reword(arguments[1].store)
    control = shown(browser)[1].prepare.controls["stop"]
    with web_login():
        stopped = post(browser, PREPARE, {"action": "stop", "control": control})
    assert stopped.status_code == 303, stopped.content
    row.refresh_from_db()
    assert row.state == "cancelled"
    with web_login():
        inputs, _, _ = go_live_commands.verify_preview(login, service, campaign.pk)
    assert "family_test_mail_required" in inputs.problems
    assert send_sample(login, service, campaign, tmp_path)().state == "accepted"
    with web_login():
        inputs, _, _ = go_live_commands.verify_preview(login, service, campaign.pk)
    assert "family_test_mail_required" not in inputs.problems


def test_putting_back_works_for_an_address_but_not_for_a_text(confirmable):
    """As the page says: the Reply-to address put back ends the problem. A text
    saved again with its old words is a new revision, so it doesn't."""
    browser, _, arguments, _ = confirmable
    store = arguments[1].store
    [mail] = [
        row["values"]["settings"]
        for row in store.active().document()["sections"]["integrations"]
        if row["values"]["kind"] == "email"
    ]
    reply_to(store, "another@example.org")
    page, confirm = shown(browser)
    assert "go_live_settings_changed" in confirm.preview.problems
    assert "you can put them back instead" in page.content.decode()
    reply_to(store, mail["reply_to"])
    assert shown(browser)[1].state == "ready"
    reword(store, reword(store))
    assert "go_live_settings_changed" in shown(browser)[1].preview.problems


# ------------------------------------------- said while Prepare works (#4039)


def told(browser, state):
    """Whether the step Prepare, in ``state``, and the notice over it say that a
    new test email is needed. Both do or neither does."""
    with web_login():
        page = browser.get(PREPARE, **NAVIGATE)
        completed = page.status_code == 303
        if completed:
            page = browser.get(PREPARE)
    assert page.status_code == 200, page.content
    stage, notice = page.context["stage"], page.context["admin_chrome"]["go_live_step"]
    assert stage.state == state
    text = page.content.decode()
    assert (
        stage.outdated is (notice.state == "sample") is ("data-go-live-sample" in text)
    )
    # Shown, or the invisible copy that keeps its room.
    assert text.count(str(PROBLEMS["go_live_settings_changed"])) == 1
    assert ("reserve-ghost" in text) is not stage.outdated
    if stage.outdated:
        assert not completed
        assert text.count('data-go-live-banner="sample"') == 2
        assert "data-go-live-primary" not in text
        assert "data-go-live-stop" in text
        assert notice.url == PREPARE
    return stage.outdated


def prepare_working(request):
    """Prepare while the site works by itself: its refresh runs."""
    harness, browser, admin, row = request.getfixturevalue("prepare_page")
    start(row, admin)
    return harness.service.store, browser


def prepare_waiting(request):
    """Prepare while it waits for a person: it asks for a new refresh."""
    harness, browser, _, _ = request.getfixturevalue("prepare_page")
    return harness.service.store, browser


def prepare_failed(request):
    """Prepare after the deletion of Testing data failed."""
    harness, browser, _, _, status = request.getfixturevalue("cleanup_page")
    fail_cleanup(status, request.getfixturevalue("monkeypatch"))
    return harness.service.store, browser


def prepare_done(request):
    """Prepare once Confirm Production is open."""
    browser, _, arguments, _ = request.getfixturevalue("confirmable")
    return arguments[1].store, browser


@pytest.mark.parametrize(
    "arrive, state",
    [
        (prepare_working, "running"),
        (prepare_waiting, "again"),
        (prepare_failed, "failed"),
        (prepare_done, "ready"),
    ],
)
def test_prepare_and_the_notice_say_at_once_that_the_sample_no_longer_counts(
    request, arrive, state
):
    """In every state: an added user says nothing, a changed Reply-to address
    does, and once it is put back nothing does."""
    store, browser = arrive(request)
    [mail] = [
        row["values"]["settings"]
        for row in store.active().document()["sections"]["integrations"]
        if row["values"]["kind"] == "email"
    ]
    assert not told(browser, state)
    if state == "ready":
        add_users(store, LEADER)
    else:
        # This harness has the earlier form of user records.
        grant_role(store, "other@example.org", "staff")
    assert not told(browser, state)
    reply_to(store, "another@example.org")
    assert told(browser, state)
    reply_to(store, mail["reply_to"])
    assert not told(browser, state)


# ------------------------- Check says what the step and the notice say (#4469)


def not_started(request):
    """No go-live was ever started."""
    request.getfixturevalue("response_service")
    request.getfixturevalue("google")
    browser, login = signed_in()
    assert login.status_code == 302
    return browser


def deleting(request):
    """Started: the Testing data is still to be deleted."""
    return request.getfixturevalue("cleanup_page")[1]


def refresh_failed(request):
    """The attempt's own ParishSoft refresh failed."""
    _, browser, admin, row = request.getfixturevalue("prepare_page")
    start(row, admin)
    command = SourceRefreshCommand.objects.select_related("request").get(
        pk=refresh_command_id(row.pk, 1)
    )
    fail(command.request.task_root_id)
    return browser


def refreshed_again(request):
    """Ready, and a newer full refresh was promoted since."""
    harness, browser, admin, row = request.getfixturevalue("prepare_page")
    ready_to_confirm(harness, row, admin)
    refreshed(harness)
    return browser


def hold_ended(request):
    """Ready once, but nobody confirmed before the refresh hold ended."""
    browser, _, _, row = request.getfixturevalue("confirmable")
    backdate(row, 1, database_now() - timedelta(hours=4))
    return browser


def sample_changed(request):
    """Ready, but the test email no longer shows what goes out."""
    store, browser = prepare_done(request)
    reply_to(store, "another@example.org")
    return browser


def campaign_ended(request):
    """The campaign ended while the refresh ran."""
    _, browser, admin, row = request.getfixturevalue("prepare_page")
    start(row, admin)
    later = row.campaign.active_configuration.ends_at + timedelta(minutes=1)
    patch = request.getfixturevalue("monkeypatch")
    patch.setattr(go_live_prepare, "database_now", lambda: later)
    # Only the notice's rule sees the later time, so the sign-in stays valid.
    rule = go_live_prepare.standing
    patch.setattr(
        go_live_banner, "standing", lambda row, now, applied=None: rule(row, later)
    )
    return browser


def being_stopped(request):
    """Stopped while a batch of the deletion runs, which ends at its safe point."""
    _, browser, _, _, status = request.getfixturevalue("cleanup_page")
    with task_login(ServiceRole.WORKER, exact=True):
        claim_hint(
            status.task_id,
            queue=WorkQueue.GENERAL,
            worker_id=uuid4(),
            handlers={TASK_TYPE: cleanup_handler()},
        )
    assert stop(browser).status_code == 303
    return browser


def stopped(request):
    """Stopped, and the stop has finished."""
    _, browser, admin, row = request.getfixturevalue("prepare_page")
    start(row, admin)
    assert stop(browser).status_code == 303
    return browser


START_FIRST = "Not available yet: Start go-live on the Check step first."
CONFIRM_FIRST = "Not available yet: Confirm Production first."
# The step bar's words for Check, Prepare, Confirm Production and Activation.
IDLE = ["Not done yet", START_FIRST, START_FIRST, START_FIRST]
WORKING = [
    "Completed",
    "In progress",
    "Not available yet: the Family links are not checked yet.",
    CONFIRM_FIRST,
]
READY = ["Completed", "Completed", "Not done yet", CONFIRM_FIRST]
# The most statements that Prepare's state adds to Check while going live, its
# transaction and sign-in included.
PREPARE_READ = 27


@pytest.mark.parametrize(
    "arrive, heading, notice, words",
    [
        (not_started, None, None, IDLE),
        (deleting, "Go-live has started.", "running", WORKING),
        (prepare_working, "Go-live has started.", "running", WORKING),
        (prepare_waiting, "Go-live has started.", "again", WORKING),
        (prepare_failed, "Go-live has started.", "failed", WORKING),
        (refresh_failed, "Go-live has started.", "again", WORKING),
        (prepare_done, "Go-live has started.", "ready", READY),
        (refreshed_again, "Go-live has started.", "ready", READY),
        (hold_ended, "Go-live has started.", "again", WORKING),
        (sample_changed, "Go-live has started.", "sample", READY),
        (campaign_ended, "Go-live has started.", "closed", WORKING),
        (being_stopped, "Stopping go-live.", "stopping", IDLE),
        (stopped, None, None, IDLE),
    ],
)
def test_check_agrees_with_prepare_and_the_notice_in_every_state(
    request, monkeypatch, arrive, heading, notice, words
):
    """Check's step bar, its heading and the page-wide notice tell one story,
    and its bar is Prepare's own. Prepare's state is read only while going live."""
    found = arrive(request)
    browser = found[1] if isinstance(found, tuple) else found
    read, reads = go_live_prepare.read, []

    def counted(*args):
        """Prepare's state, and the statements that read it."""
        with CaptureQueriesContext(connection) as queries:
            shown = read(*args)
        reads.append([query["sql"] for query in queries])
        return shown

    with web_login():
        monkeypatch.setattr(go_live_prepare, "read", counted)
        check = browser.get(reverse("admin:go_live"))
        monkeypatch.setattr(go_live_prepare, "read", read)
        prepare = browser.get(PREPARE)
    assert check.status_code == prepare.status_code == 200, check.content
    text, wizard = unescape(check.content.decode()), check.context["wizard"]
    said = [str(step.status) for step in wizard.steps]
    assert said == words
    assert all(line in text for line in words)
    assert said == [str(step.status) for step in prepare.context["wizard"].steps]
    headline = text.split('<h2 id="go-live-state">')[1].split("</h2>")[0]
    if heading:
        assert headline.startswith(heading)
    else:
        assert check.context["state"] in {"not_ready", "unchecked", "passed"}
    step = check.context["admin_chrome"]["go_live_step"]
    assert (step and step.state) == notice
    if notice:
        # On the page, and in the copy that the open page follows.
        assert text.count(f'data-go-live-banner="{notice}"') == 2
    # Confirm Production opens in the bar whenever the notice links it.
    opened = wizard.step("confirm").url
    assert (opened is not None) is (words is READY)
    if notice == "ready":
        assert step.url == opened
    assert len(reads) == (heading == "Go-live has started.")
    for sql in reads:
        assert len(sql) <= PREPARE_READ, (len(sql), sql)


def test_check_is_closed_once_production_is_confirmed(confirmable):
    """Its step bar can't lag then: the page isn't there."""
    browser = confirmable[0]
    assert apply(browser, binding(review(browser))).status_code == 303
    with web_login():
        check = browser.get(reverse("admin:go_live"))
    assert check.status_code == 409, check.content
    assert b"go-live-check" not in check.content


def test_confirm_offers_no_refresh_while_a_new_sample_is_needed(confirmable):
    """The hold ended and the Reply-to address changed: a refresh would lead
    nowhere, so the step leads to Prepare, which says to stop. Once the address
    is put back, it offers the refresh again."""
    browser, _, arguments, row = confirmable
    store = arguments[1].store
    [mail] = [
        record["values"]["settings"]
        for record in store.active().document()["sections"]["integrations"]
        if record["values"]["kind"] == "email"
    ]
    backdate(row, 1, database_now() - timedelta(hours=4))
    assert shown(browser)[1].state == "hold_ended"
    reply_to(store, "another@example.org")
    page, confirm = shown(browser)
    assert confirm.state == "moved"
    assert page.context["admin_chrome"]["go_live_step"].state == "sample"
    text = page.content.decode()
    assert "Refresh and check again" not in text
    assert confirm.prepare.controls["again"] not in text
    assert text.count("data-go-live-primary") == 1 and "data-live-follow" in text
    assert b'data-go-live-confirm-refused="moved"' in review(browser).content
    assert told(browser, "again")
    reply_to(store, mail["reply_to"])
    assert shown(browser)[1].state == "hold_ended"


def test_a_failed_comparison_takes_no_page_down(confirmable, monkeypatch):
    """The notice keeps its ordinary words and a WARNING names the failure; for
    Staff nothing is compared."""
    browser, _, _, row = confirmable
    asked, logged = [], []

    def broken(*versions):
        """A comparison that finds a document it can't read."""
        asked.append(versions)
        raise KeyError("sections")

    monkeypatch.setattr(go_live_prepare, "sample_outdated", broken)
    monkeypatch.setattr(
        go_live_banner,
        "emit_failure",
        lambda error, **values: logged.append((type(error), values["level"])),
    )
    campaign = Campaign.objects.get(pk=row.campaign_id)
    with web_login():
        page = browser.get("/admin/", follow=True)
        assert page.status_code == 200, page.content
        assert page.context["admin_chrome"]["go_live_step"].state == "ready"
        assert asked and logged == [(KeyError, logging.WARNING)] * len(asked)
        asked.clear()
        step = go_live_banner.current(campaign, database_now(), active(), admin=False)
    assert step.state == "ready" and not asked


def test_the_notice_reads_the_two_versions_once(confirmable):
    """One statement more on the first page after a change, none on later ones,
    and never the documents before a change (#4039). Staff keep their words."""
    _, _, arguments, row = confirmable
    campaign = Campaign.objects.get(pk=row.campaign_id)

    def notice(*, admin=True):
        """The notice now, and the statements that drew it."""
        with web_login():
            applied = active()
            with CaptureQueriesContext(connection) as queries:
                step = go_live_banner.current(
                    campaign, database_now(), applied, admin=admin
                )
        return step.state, [query["sql"] for query in queries]

    sample_outdated.cache_clear()
    state, before = notice()
    assert state == "ready" and len(before) <= 12, before
    reply_to(arguments[1].store, "another@example.org")
    state, first = notice()
    assert state == "sample" and len(first) == len(before) + 1, first
    state, later = notice()
    assert state == "sample" and len(later) == len(before), later
    assert not any("canonical_document" in sql for sql in before + later)
    assert notice(admin=False)[0] == "ready"


# ------------------------------------------ what the locked pages say (#4302)


UNDER_WAY = "This can't change while going live is under way."
STOP_FIRST = (
    "Nothing was saved. To change it, stop go-live on the Go live page first, and "
    "wait until it has stopped. "
)
# What each page can change once Production is confirmed, as the page says it.
DATES = (
    "Once you confirm Production, the schedules and the end date can change again, "
    "but not the start date or the time zone."
)
CONTENT = (
    "Once you confirm Production, the pages and emails can change again, but not the "
    "“cannot” boxes or your own questions."
)
REPORTS = "Once you confirm Production, report emails can change again."
SAVE = {"action": "save"}
CHANGE = {"operation": "delete", "report": str(uuid4())}
# Each page and each change that is locked while going live: its URL name, its
# arguments, what it posts (None opens the page) and the page's own last words.
# This campaign has no Financial stewardship, so Share options is in
# test_campaign_direct_save_postgresql.py.
LOCKED = {
    "Dates and mail schedules": ("schedule_settings", (), None, DATES),
    "its calendar": ("schedule_calendar", (), None, DATES),
    "New scheduled email": ("schedule_new", (), None, DATES),
    "its Save": ("schedule_new", (), {"action": "preview"}, DATES),
    "Edit scheduled email": ("schedule_edit", (uuid4(),), None, DATES),
    "Delete schedules": ("schedule_delete", (), {"schedule_id": str(uuid4())}, DATES),
    "the suggested schedules": ("schedule_suggested", (), {}, DATES),
    "Pages and emails": ("content_catalog", (), None, CONTENT),
    "an editor": ("content_edit", ("email", "initial"), None, CONTENT),
    "the editor's Save": (
        "content_edit",
        ("email", "initial"),
        {"action": "preview"},
        CONTENT,
    ),
    "the editor's setup step": ("content_edit", ("email", "initial"), SAVE, CONTENT),
    "New report email": ("report_email_new", (), None, REPORTS),
    "Edit report email": ("report_email_edit", (uuid4(),), None, REPORTS),
    "Pause a report": (
        "report_email_changes",
        (),
        CHANGE | {"operation": "pause"},
        REPORTS,
    ),
    "Delete a report": ("report_email_changes", (), CHANGE, REPORTS),
}


def fetched(browser, path, values=None):
    """Open ``path`` or post ``values`` there, as a page's script does."""
    with web_login():
        if values is None:
            return browser.get(path, HTTP_X_REQUESTED_WITH="fetch")
        token = {"csrfmiddlewaretoken": browser.cookies["pk_admin_csrf"].value}
        return browser.post(path, values | token, HTTP_X_REQUESTED_WITH="fetch")


def test_every_locked_page_says_why_and_what_changes_after_confirm(confirmable):
    """One true reason on each, with the way to Go live; nothing is recorded."""
    browser, _, arguments, _ = confirmable
    digest = arguments[1].store.active().digest
    before = ConfigurationChangeRequest.objects.count()
    wrong = {}
    for name, (page, args, values, last) in LOCKED.items():
        if values is not None:
            values = values | {"base_digest": digest}
            if values.get("action") == "save" or page == "schedule_suggested":
                values |= {"request_key": str(uuid4())}
        answer = fetched(browser, reverse(f"admin:{page}", args=args), values)
        said = answer.json() if answer.status_code == 409 else answer.content[:300]
        expected = {
            "message": UNDER_WAY,
            "fix": STOP_FIRST + last,
            "link": {"url": reverse("admin:go_live"), "label": "Go live"},
        }
        if (
            answer.status_code != 409
            or said["refusal"] != expected
            or answer.stewardship_reason != "go_live_running"
        ):
            wrong[name] = (answer.status_code, said)
    assert wrong == {}
    assert ConfigurationChangeRequest.objects.count() == before


def test_a_locked_page_opened_in_the_browser_has_its_own_heading(confirmable):
    """Not "This information changed": nothing did."""
    browser = confirmable[0]
    with web_login():
        page = browser.get(reverse("admin:content_catalog"), **NAVIGATE)
    text = unescape(page.content.decode())
    assert page.status_code == 409 and UNDER_WAY in text
    assert "Going live is under way</h1>" in text
    assert "This information changed" not in text


def test_a_test_from_a_schedule_page_is_refused_as_a_test(confirmable):
    """Send test on Edit scheduled email changes nothing, so it says what every
    other test email says while going live."""
    browser = confirmable[0]
    answer = fetched(
        browser,
        reverse("admin:schedule_email_test"),
        {"template_version": str(uuid4())},
    )
    assert answer.status_code == 409, answer.content
    assert answer.json()["refusal"]["message"] == (
        "Go-live is in progress, so no test email can be sent."
    )


@pytest.mark.parametrize("page, args", [("new", ()), ("edit", (uuid4(),))])
def test_a_test_from_a_report_editor_is_refused_as_a_test(confirmable, page, args):
    """Send a test to me on New and Edit report email changes nothing either."""
    answer = fetched(
        confirmable[0],
        reverse(f"admin:report_email_{page}", args=args),
        {"action": "preview", "test": "yes"},
    )
    assert answer.status_code == 409, answer.content
    refusal = answer.json()["refusal"]
    assert refusal["message"] == "Go-live is in progress, so no test was sent."
    assert refusal["fix"] == "Try again once go-live has finished or been stopped."


def test_an_image_from_a_setup_step_is_not_locked(confirmable, tmp_path, settings):
    """A setup step left open since before Start: setup has ended, but an image
    can change while going live, so its own answer (make it again) is true."""
    browser, _, arguments, _ = confirmable
    settings.STEWARDSHIP_MEDIA_ROOT = media_root(tmp_path)
    store = arguments[1].store
    staged_image = carried(image_review(browser, store))
    answer = fetched(
        browser,
        reverse("admin:artwork_settings"),
        {
            "action": "save",
            "request_key": str(uuid4()),
            "base_digest": store.active().digest,
            "bundle_banner": staged_image["bundle"],
        },
    )
    assert answer.status_code == 409, answer.content
    assert answer.json()["refusal"]["message"] == (
        "Campaign setup has ended, so nothing was saved."
    )
    # And so it can: the page's own review is applied.
    applied(browser, store, image_review(browser, store))


# --------------------------------------- what a review says before Apply (#4302)


REFUSES = "Going live is under way. If you apply this, Confirm Production refuses until"
AGAIN = "stop go-live, send a new test email and start go-live again."


def media_root(tmp_path):
    """A private folder for uploads."""
    root = tmp_path / "uploads"
    root.mkdir(mode=0o700)
    return root


def image_review(browser, store, *, slot="banner", remove=False):
    """The review of an uploaded or removed image, as the dialog gets it."""
    digest = {"base_digest": store.active().digest}
    if remove:
        path = reverse("admin:artwork_settings")
        values = digest | {"action": "preview", "slot": slot}
    else:
        path = reverse("admin:artwork_upload", args=[slot])
        values = digest | {"image": image(1625, 345)}
    answer = fetched(browser, path, values)
    assert answer.status_code == 200, answer.content
    return answer


def applied(browser, store, review):
    """Apply an image's review."""
    with web_login():
        accepted = confirmed(browser, reverse("admin:artwork_settings"), review)
    install_change(store, accepted)


def words(answer):
    """The review's text on one line, without its markup."""
    return " ".join(re.sub(r"<[^>]+>", " ", unescape(answer.content.decode())).split())


def test_an_images_review_says_what_it_does_to_confirm(
    confirmable, tmp_path, settings, monkeypatch
):
    """Before Apply, and true: Confirm Production then refuses. A slot that was
    empty at Start can be emptied again; an image put back is another image."""
    browser, _, arguments, _ = confirmable
    settings.STEWARDSHIP_MEDIA_ROOT = media_root(tmp_path)
    store = arguments[1].store
    first = image_review(browser, store)
    assert f"{REFUSES} you remove this image again, or {AGAIN}" in words(first)
    assert shown(browser)[1].state == "ready"
    applied(browser, store, first)
    assert "go_live_settings_changed" in shown(browser)[1].preview.problems
    # Emptying it again is Start's own state, so there is nothing to say.
    emptied = image_review(browser, store, remove=True)
    assert "Going live" not in words(emptied)
    # As if that image had been there at Start: another one, or none.
    with monkeypatch.context() as earlier_start:
        earlier_start.setattr(
            going_live, "started", lambda _: store.active().document()
        )
        for remove in (False, True):
            answer = words(image_review(browser, store, remove=remove))
            assert (
                f"{REFUSES} you {AGAIN} Putting the old image back doesn't help."
                in answer
            )
    applied(browser, store, emptied)
    assert shown(browser)[1].state == "ready"
    # Once a stop was asked for, going live is no longer what the change harms.
    control = shown(browser)[1].prepare.controls["stop"]
    with web_login():
        post(browser, PREPARE, {"action": "stop", "control": control})
    assert "Going live" not in words(image_review(browser, store))


def test_an_images_review_goes_by_its_own_slot(confirmable, tmp_path, settings):
    """Something else changed too, so Confirm refuses either way: an image added to
    an empty slot can still be taken out again, which is half of the repair."""
    browser, _, arguments, _ = confirmable
    settings.STEWARDSHIP_MEDIA_ROOT = media_root(tmp_path)
    store = arguments[1].store
    reply_to(store, "another@example.org")
    added = image_review(browser, store)
    assert f"{REFUSES} you remove this image again, or {AGAIN}" in words(added)
    applied(browser, store, added)
    assert "Going live" not in words(image_review(browser, store, remove=True))


@pytest.mark.parametrize(
    "target, field",
    [
        ("google_workspace", "delegated_email"),
        ("email", "sender_name"),
        ("email", "sender"),
        ("email", "reply_to"),
    ],
)
def test_a_senders_review_says_what_it_does_to_confirm(confirmable, target, field):
    """The mailbox, the From name and both addresses: Confirm Production then
    refuses until the old value is back, which works."""
    browser, _, arguments, _ = confirmable
    store = arguments[1].store
    path = reverse("admin:integration_settings", args=[target])

    def reviewed(value):
        """The review of ``field`` changed to ``value``."""
        [now] = [
            record["values"]["settings"]
            for record in store.active().document()["sections"]["integrations"]
            if record["values"]["kind"] == target
        ]
        values = {name: now.get(name, "") for name in now} | {field: value}
        answer = fetched(
            browser,
            path,
            values | {"action": "preview", "base_digest": store.active().digest},
        )
        assert answer.status_code == 200, answer.content
        return answer, now.get(field, "")

    def install_it(answer):
        """Apply the review."""
        token = re.search(r'name="preview" value="([^"]+)"', answer.content.decode())
        accepted = fetched(
            browser, path, {"action": "confirm", "preview": unescape(token[1])}
        )
        assert accepted.status_code == 302, accepted.content
        install_change(store, accepted)

    changed, old = reviewed("Parish office" if "name" in field else "a@example.org")
    assert f"{REFUSES} you change this back, or {AGAIN}" in words(changed)
    install_it(changed)
    assert "go_live_settings_changed" in shown(browser)[1].preview.problems
    back, _ = reviewed(old)
    assert "Going live" not in words(back)
    install_it(back)
    assert shown(browser)[1].state == "ready"


def key_review(browser, store, target):
    """The review of a new key pasted on ``target``'s page, which never has the key."""
    path = reverse("admin:integration_settings", args=[target])
    page = fetched(browser, path).content.decode()
    now = [
        record["values"]["settings"]
        for record in store.active().document()["sections"]["integrations"]
        if record["values"]["kind"] == target
    ]
    form = {
        name: unescape(re.search(rf'name="{name}" value="([^"]+)"', page)[1])
        for name in ("base_digest", "intent")
    }
    asked = {"action": "preview", "key_review": "yes"}
    if target != "parishsoft" and now:
        form |= now[0]
    answer = fetched(browser, path, form | asked)
    assert answer.status_code == 200, answer.content
    assert "data-review-key " in answer.content.decode()
    return words(answer)


def test_a_new_mail_keys_review_says_what_it_does_to_confirm(confirmable):
    """Start's key can be pasted again, which puts it back: its fingerprint is the
    file's own. So once Confirm refuses already, the review says nothing."""
    browser, _, arguments, _ = confirmable
    store = arguments[1].store
    said = key_review(browser, store, "google_workspace")
    assert f"{REFUSES} you change this back, or {AGAIN}" in said
    [record] = [
        row
        for row in store.active().document()["sections"]["integrations"]
        if row["values"]["kind"] == "google_workspace"
    ]
    old = record["values"]["credential_fingerprint"]
    begun = store.active().document()

    def with_key(fingerprint):
        """Start's document, had it been this key's."""
        document = json.loads(json.dumps(begun))
        for row in document["sections"]["integrations"]:
            if row["id"] == record["id"]:
                row["values"]["credential_fingerprint"] = fingerprint
        return document

    configuration = SystemConfiguration.objects.get()
    assert going_live.outdates(configuration, with_key("b" * 64))
    assert not going_live.outdates(configuration, with_key(old))
    reply_to(store, "another@example.org")
    assert "Going live" not in key_review(browser, store, "google_workspace")


@pytest.mark.parametrize("target", ["parishsoft", "backup"])
def test_a_review_of_another_integration_says_nothing_of_going_live(
    confirmable, target
):
    """Start's test email shows nothing of them, so Confirm doesn't compare them: a
    new key (Slack's takes the same way) and other settings."""
    browser, _, arguments, _ = confirmable
    store = arguments[1].store
    if target == "backup":
        answer = fetched(
            browser,
            reverse("admin:integration_settings", args=[target]),
            {
                "action": "preview",
                "base_digest": store.active().digest,
                "target": "https://drive.google.com/drive/folders/1AbCdEfGhIjKlMnOpQrStUv",
            },
        )
        assert answer.status_code == 200, answer.content
        said = words(answer)
        assert "data-review-answer" in answer.content.decode()
    else:
        said = key_review(browser, store, target)
    assert "Going live" not in said


@pytest.mark.parametrize("attempts, ended", [(1, "retry_wait"), (5, "failed")])
def test_a_deletion_whose_worker_died_is_recovered(ready_cleanup, attempts, ended):
    """After a leader was added, a lost worker's deletion is tried again, and
    the fifth one fails as it always did."""
    status = begun(ready_cleanup)
    task = task_status(TaskRun.objects.get(pk=status.task_id))
    for attempt in range(1, attempts + 1):
        task = act(task, "claim", lease_seconds=1 if attempt == attempts else 60)
        if attempt < attempts:
            task = act(task, "retryable_failure")
            with connection.cursor() as cursor:
                cursor.execute("SELECT pg_sleep(1.05)")
    add_users(ready_cleanup[1].store, LEADER)
    expire(task)
    with task_login(ServiceRole.WORKER, exact=True, reconnect=True):
        assert recover_hint(
            status.task_id,
            queue=WorkQueue.GENERAL,
            worker_id=uuid4(),
            handlers={TASK_TYPE: cleanup_handler()},
        )
    assert TaskRun.objects.get(pk=status.task_id).state == ended
    row = ProductionTransitionRequest.objects.get(pk=status.request_id)
    assert (row.state == "cleanup_failed") is (ended == "failed")


def test_the_guard_compares_the_same_parts_as_the_page():
    """The guard's own question, asked about two documents that differ in one
    part, answers as ``sample_settings`` does, for every part there is."""
    begin = FROZEN.index("(SELECT count(DISTINCT shown.parts)")
    question = FROZEN[begin : FROZEN.index("<>1 THEN", begin) + 3]
    for name, value in (
        ("public.stewardship_configuration_version", "compared"),
        ("request.configuration_id", "1"),
        ("runtime.active_configuration_id", "2"),
    ):
        assert question.count(name) == 1
        question = question.replace(name, value)
    tables = (
        "WITH compared(id,canonical_document) AS"
        " (VALUES (1,%s::jsonb),(2,%s::jsonb)) SELECT "
    )
    wrong = []
    with connection.cursor() as cursor:
        for name, document, compared in [("nothing", example(), False), *variants()]:
            cursor.execute(
                tables + question, [json.dumps(example()), json.dumps(document)]
            )
            refused = cursor.fetchone()[0]
            page = sample_settings(document) != sample_settings(example())
            if not refused is page is compared:
                wrong.append((name, refused, page, compared))
    assert wrong == []


# ---------------------------------------------------------- an upgrade under way


def install(*statements):
    """Run each of ``statements`` in one committed transaction."""
    with transaction.atomic(), connection.cursor() as cursor:
        for statement in statements:
            cursor.execute(statement)


def test_a_confirmation_stopped_before_the_upgrade_goes_through_after_it(confirmable):
    """The earlier database refuses the version in use; 0285 lets it confirm."""
    browser, _, arguments, _ = confirmable
    install(earlier(GUARD), earlier(EFFECT))
    try:
        add_users(arguments[1].store, LEADER)
        refused = apply(browser, binding(review(browser)))
        assert refused.status_code != 303
        assert not ProductionConfirmation.objects.exists()
    finally:
        install(FROZEN)
    assert apply(browser, binding(review(browser))).status_code == 303


def test_a_deletion_stopped_before_the_upgrade_ends_after_it(
    ready_cleanup, monkeypatch
):
    """The earlier release leaves the deletion where it is; the new one ends it."""
    status = begun(ready_cleanup)
    eligible = cleanup_tasks.eligible
    install(earlier(CLAIM), earlier(RECOVERY))
    try:
        add_users(ready_cleanup[1].store, LEADER)
        with monkeypatch.context() as before:
            before.setattr(
                cleanup_tasks,
                "eligible",
                lambda request: (
                    eligible(request) and request.configuration_id == active()
                ),
            )
            with (
                task_login(ServiceRole.WORKER, exact=True, reconnect=True),
                pytest.raises(TaskNotAdmitted),
            ):
                run(status)
        row = ProductionTransitionRequest.objects.get(pk=status.request_id)
        assert row.state == "cleanup_queued"
    finally:
        install(FROZEN)
    with task_login(ServiceRole.WORKER, exact=True, reconnect=True):
        assert run(status)
    row.refresh_from_db()
    assert row.state == "cleanup_complete"


# ------------------------------------------------------------- the frozen file

RIGHTS = (
    "SELECT p.proname, p.proowner, p.proacl::text, p.proconfig, p.prosecdef,"
    " p.provolatile FROM pg_proc p WHERE p.proname=ANY(%s) ORDER BY 1"
)


@pytest.mark.parametrize("name", [CLAIM, RECOVERY, GUARD, EFFECT])
def test_the_closing_check_refuses_each_earlier_or_weaker_function(name):
    """It passes as installed, and refuses the earlier body, other rights and
    another search_path."""
    check = FROZEN[FROZEN.index("DO $check$") :]
    record = FROZEN[FROZEN.index("SELECT set_config(") : FROZEN.index(", true);") + 8]
    signature = f"public.{name}({'uuid' if name == CLAIM else ''})"
    rights = "DEFINER" if name == CLAIM else "INVOKER"
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(record)
        cursor.execute(check)
        for changed, message in (
            (earlier(name), "not installed as written"),
            (
                f"ALTER FUNCTION {signature} SECURITY {rights}",
                "not installed as written",
            ),
            (
                f"ALTER FUNCTION {signature} SET search_path TO public",
                "not installed as written",
            ),
            (f"GRANT EXECUTE ON FUNCTION {signature} TO PUBLIC", "changed its owner"),
        ):
            with (
                pytest.raises(DatabaseError, match=f"Migration 0285: .*{message}"),
                transaction.atomic(),
            ):
                cursor.execute(changed)
                cursor.execute(check)
        transaction.set_rollback(True)


def test_the_file_installs_over_the_earlier_functions_and_keeps_their_rights():
    """Run whole on a database that has the state before it."""
    names = [CLAIM, RECOVERY, GUARD, EFFECT]
    with transaction.atomic(), connection.cursor() as cursor:
        for name in names:
            cursor.execute(earlier(name))
        cursor.execute(RIGHTS, [names])
        before = cursor.fetchall()
        cursor.execute(FROZEN)
        cursor.execute(RIGHTS, [names])
        assert cursor.fetchall() == before and len(before) == 4
        transaction.set_rollback(True)
