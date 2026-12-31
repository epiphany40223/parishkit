"""The Go live page's Confirm Production step over HTTP (#1585 slice 4).

Two harnesses. ``confirm_page`` is the Prepare step's: a real
Administrator's go-live with attempt 1 begun and its refresh promoted, which
made the draft's Family links (#205); its campaign is not configured to go
live, so its step shows readiness problems, and it drives the states the
Prepare owners decide (a Family without a link, a stop by another
Administrator, the hold's end). ``confirmable`` is a real setup
whose readiness passes (``test_confirmation_readiness_postgresql``), with
an attempt whose refresh is the current full snapshot, so its dialog runs
the real final owner and the real SQL confirmation guard.

Each page assertion is a plain GET, as a browser reload is; every POST
answers the dialog's fragment or a redirect.
"""

# ruff: noqa: F811 -- imported fixture dependencies are injected by pytest name.

from contextlib import contextmanager
from dataclasses import replace
from datetime import timedelta
from hashlib import sha256
from time import time
from types import SimpleNamespace
from uuid import uuid4

import pytest
from django.core import signing
from django.db import DatabaseError, connection, connections
from django.db.models import F
from django.urls import reverse

from parishkit.stewardship.accounts import (
    campaign_setup_upload,
    confirmation_commands,
    go_live_commands,
)
from parishkit.stewardship.accounts.campaign_setup_upload_models import (
    CampaignSetupUpload,
)
from parishkit.stewardship.accounts.go_live_confirm_views import SALT
from parishkit.stewardship.accounts.runtime_models import SystemConfiguration
from parishkit.stewardship.accounts.sessions import database_now, issue_admin
from parishkit.stewardship.audit.models import AuditEvent
from parishkit.stewardship.campaigns.confirmation_models import ProductionConfirmation
from parishkit.stewardship.campaigns.credential_models import (
    FamilyAccessToken,
    FamilyCampaign,
)
from parishkit.stewardship.campaigns.go_live_sequencing import (
    attempts,
    refresh_command_id,
)
from parishkit.stewardship.campaigns.models import ScheduleRevision
from parishkit.stewardship.campaigns.production_models import (
    ProductionTransitionRequest,
)
from parishkit.stewardship.campaigns.schedule_models import ScheduleDefinition
from parishkit.stewardship.campaigns.work_locks import work_transaction
from parishkit.stewardship.source.refresh_models import SourceRefreshCommand
from parishkit.stewardship.source.snapshot_models import SourceSnapshot

from .activation_builders import activation_window, assert_site_busy, installer_busy
from .auth_builders import signed_in, unguarded
from .confirmation_builders import prepare
from .connection_cuts import cut_at
from .leader_builders import grant_role
from .snapshots import db_snapshots  # noqa: F401
from .task_logins import web_login
from .test_confirmation_readiness_postgresql import (  # noqa: F401
    bootstrapped,
    config_role,
    ready_cleanup,
    ready_links,
    setup_service,
)
from .test_go_live_prepare_postgresql import (  # noqa: F401
    CHECK,
    PREPARE,
    prepare_page,
    ready,
)
from .test_go_live_sequencing_postgresql import refreshed, start
from .test_setup_views_postgresql import post

pytestmark = pytest.mark.django_db(transaction=True)

CONFIRM = reverse("admin:go_live_confirm")
ACTIVATION = reverse("admin:production_progress")


def shown(browser, **headers):
    """GET the Confirm Production step; return its response and its state."""
    with web_login():
        page = browser.get(CONFIRM, **headers)
    assert page.status_code == 200, page.content
    return page, page.context["confirm"]


def review(browser):
    """The dialog's Review; return the answer."""
    with web_login():
        return post(browser, CONFIRM, {"action": "review"})


def binding(answer):
    """The signed Review binding the dialog's Apply posts."""
    text = answer.content.decode()
    return text.split('name="review" value="', 1)[1].split('"', 1)[0]


def apply(browser, token, typed="Production"):
    """The dialog's Apply with the typed word; return the answer."""
    with web_login():
        return post(
            browser, CONFIRM, {"action": "confirm", "review": token, "typed": typed}
        )


@contextmanager
def other_session():
    """A cursor of another database session, in a transaction of its own."""
    other = connection.copy()
    try:
        other.set_autocommit(False)
        with other.cursor() as cursor:
            yield cursor
    finally:
        other.rollback()
        other.close()


def backdate(request, number, instant):
    """Move attempt ``number``'s start to ``instant`` (its refresh command's time).

    Raw SQL as only a superuser could: the command is a historical record,
    which its model and its guards never update.
    """
    with unguarded(), connection.cursor() as cursor:
        cursor.execute(
            f"UPDATE {SourceRefreshCommand._meta.db_table} SET created_at=%s"
            " WHERE id=%s",
            [instant, refresh_command_id(request.pk, number)],
        )


@pytest.fixture
def confirm_page(prepare_page):
    """Prepare's harness with the draft's Family links made by its refresh."""
    harness, browser, admin, request = prepare_page
    generation = ready(harness, request, admin)
    return harness, browser, admin, request, generation


@pytest.fixture
def confirmable(ready_links):
    """A setup whose readiness passes, its draft's links made, ready to confirm.

    Attempt 1 is begun now, then moved to just before the current full
    snapshot started, so that snapshot is the attempt's refresh and its
    hold runs from now. The Administrator signs in again after cleanup; a
    sign-in of any age confirms (#1547), as
    test_confirmation_readiness_postgresql.py shows.
    """
    browser = ready_links[0]
    row, arguments = prepare(ready_links)
    login, service = arguments[:2]
    start(row, login.portal_session.principal_id)
    full = (
        SourceSnapshot.objects.filter(kind="full", promoted_at__isnull=False)
        .order_by("-started_at")
        .first()
    )
    backdate(row, 1, full.started_at - timedelta(seconds=1))
    issue_admin(
        login,
        login.portal_session.principal_id,
        store=service.store,
        authenticated_at=database_now(),
    )
    browser.cookies["pk_admin"] = login.session.session_key
    # Open the step, as the dialog's page is open (its CSRF cookie too).
    assert shown(browser)[1].state == "ready"
    return browser, login, arguments, row


def test_a_readiness_problem_is_listed_with_no_primary(confirm_page):
    """Not configured to go live: the problems with their pages, no primary.

    Step 3 of 4 in the Go live step bar, the impact preview, Stop go-live as
    the one secondary; the step re-reads itself, and a Review is refused
    inside the dialog. The GET confirms nothing and leaves Testing mode.
    """
    _, browser, _, _, _ = confirm_page
    page, confirm = shown(browser)
    assert confirm.state == "problems"
    assert b"Something needs attention before going live." in page.content
    assert b"Step 3 of 4:" in page.content
    assert b"2 of 4 steps completed" in page.content
    assert b"data-go-live-primary" not in page.content
    assert b"data-go-live-stop" in page.content
    assert b"Family emails due at once" in page.content
    assert b"data-live-pending" in page.content
    assert b'data-live-interval="30000"' in page.content
    assert page["Cache-Control"] == "no-store"
    answer = review(browser)
    assert answer.status_code == 409
    assert b'data-go-live-confirm-refused="problems"' in answer.content
    assert not ProductionConfirmation.objects.exists()
    assert SystemConfiguration.objects.get().mode == "testing"


def test_a_family_without_a_link_moves_the_step_back_to_prepare(confirm_page):
    """Another refresh changes no link, and the step stays. If a Family has no
    link, Check Family links is not Done; the step says so, settles and leads
    to Prepare by itself, and a Review is refused."""
    harness, browser, _, _, generation = confirm_page
    refreshed(harness)
    assert shown(browser)[1].state == "problems"
    with unguarded():
        FamilyAccessToken.objects.filter(
            generation_id=generation, destroyed_at__isnull=True
        ).update(destroyed_at=database_now(), ciphertext=None, digest=None)
    page, confirm = shown(browser)
    assert confirm.state == "moved"
    assert b"data-live-pending" not in page.content
    assert page.content.count(b"data-live-follow") == 1
    assert b"Open Prepare" in page.content
    answer = review(browser)
    assert answer.status_code == 409
    assert b'data-go-live-confirm-refused="moved"' in answer.content


def test_steps_before_the_links_are_ready_and_after_a_stop(prepare_page, google):
    """Not reachable yet: the step bar and the reason; then another
    Administrator's stop, which a watching page follows to Check."""
    harness, browser, admin, request = prepare_page
    page, confirm = shown(browser)
    assert confirm.state == "moved"
    assert b"Not available yet: the Family links are not checked yet." in (page.content)
    start(request, admin)
    grant_role(harness.service.store, "other@example.org", "administrator")
    google[0].update(email="other@example.org", sub="another-google-subject")
    other, login = signed_in()
    assert login.status_code == 302
    with web_login():
        control = other.get(PREPARE).context["stage"].controls["stop"]
        answer = post(other, PREPARE, {"action": "stop", "control": control})
    assert answer.status_code == 303 and answer["Location"] == CHECK
    page, confirm = shown(browser)
    assert confirm.state == "stopped" and confirm.prepare.stopped_by_other
    assert b"Another Administrator stopped go-live." in page.content
    assert b"data-live-pending" not in page.content
    assert b"Open Check" in page.content
    refused = review(browser)
    assert refused.status_code == 409
    assert b'data-go-live-confirm-refused="stopped"' in refused.content
    assert b"Another Administrator stopped go-live." in refused.content


def test_hold_ended_offers_refresh_and_check_again(confirm_page):
    """The hold ended before confirming: Prepare's own Refresh and check
    again, posted from here, begins attempt 2 and opens Prepare."""
    _, browser, _, request, _ = confirm_page
    backdate(request, 1, database_now() - timedelta(hours=4))
    page, confirm = shown(browser)
    assert confirm.state == "hold_ended"
    assert b"ParishSoft refreshes resumed while this waited." in page.content
    assert page.content.count(b"data-go-live-primary") == 1
    control = confirm.prepare.controls["again"]
    assert f'value="{control}"'.encode() in page.content
    refused = review(browser)
    assert b'data-go-live-confirm-refused="hold_ended"' in refused.content
    with web_login():
        answer = post(browser, PREPARE, {"action": "again", "control": control})
    assert answer.status_code == 303 and answer["Location"] == PREPARE
    assert len(attempts(request)) == 2
    assert shown(browser)[1].state == "moved"


def test_review_then_apply_mints_the_token_at_apply(confirmable, monkeypatch):
    """Review holds no confirmation token; Apply mints it and confirms.

    Without the typed word Apply is refused (400) and nothing is
    confirmed. The Review binding has no age: an Apply long after the
    Review still confirms, because the token's five minutes start at Apply.
    A resend of the same Apply, or another tab's Apply, opens Activation
    and confirms nothing more.
    """
    browser = confirmable[0]
    minted = []
    original = confirmation_commands.verify_preview

    def counted(*args, **kwargs):
        """Count every token mint (the old page's Verify did it per click)."""
        minted.append(kwargs.get("key"))
        return original(*args, **kwargs)

    monkeypatch.setattr(confirmation_commands, "verify_preview", counted)
    page, confirm = shown(browser)
    assert confirm.state == "ready", confirm.preview.problems
    # The invitation's send is said while it is still ahead (#4019).
    due = ScheduleRevision.objects.get(
        kind="initial",
        configuration=SystemConfiguration.objects.get().active_configuration_id,
    ).due_at
    ahead = due > confirm.preview.readiness.observed_at
    assert confirm.invitation_at == (due if ahead else None)
    assert (b"data-planned-invitation" in page.content) is ahead
    assert page.content.count(b"data-go-live-primary") == 1
    assert b"Confirm Production</button>" in page.content

    first, second = review(browser), review(browser)
    assert first.status_code == 200, first.content
    assert b"data-review-answer" in first.content
    assert b'data-review-title="' in first.content
    assert b'form="go-live-confirm-review-apply"' in first.content
    assert b"Type Production to confirm" in first.content
    assert minted == [] and not ProductionConfirmation.objects.exists()
    token = binding(first)
    for typed in ("", "production"):
        refused = apply(browser, token, typed)
        assert refused.status_code == 400
        assert b'data-go-live-confirm-refused="typed"' in refused.content
    assert minted == [] and not ProductionConfirmation.objects.exists()
    # A forged binding, or another sign-in's, is refused outright.
    assert apply(browser, token + "x").status_code == 400
    # An hour after the Review (as signatures tell time): the binding has
    # no age, and the token minted at Apply is new, so its five minutes
    # never reach the Administrator.
    with monkeypatch.context() as patch:
        patch.setattr(signing, "time", SimpleNamespace(time=lambda: time() + 3600))
        answer = apply(browser, token, "  Production ")
    assert answer.status_code == 303, answer.content
    assert answer["Location"] == ACTIVATION
    assert len(minted) == 1
    assert ProductionConfirmation.objects.count() == 1
    # The same Apply again, and the other tab's Apply: Activation, no more.
    assert apply(browser, token)["Location"] == ACTIVATION
    assert apply(browser, binding(second))["Location"] == ACTIVATION
    assert ProductionConfirmation.objects.count() == 1 and len(minted) == 1
    assert SystemConfiguration.objects.get().mode == "production"
    assert ProductionTransitionRequest.objects.get().state == "activated"
    page, confirm = shown(browser)
    assert confirm.state == "confirmed" and not confirm.confirmed_by_other
    assert b"Production is confirmed." in page.content
    assert b"Open Production activation" in page.content
    assert b"3 of 4 steps completed" in page.content
    assert b"Start go-live on the Check step first" not in page.content


@pytest.mark.parametrize("outcome", ["deleted", "held", "refused"])
def test_going_live_forgets_last_years_file(confirmable, monkeypatch, outcome):
    """The kept starting file (#527) goes with the same Apply, with its audit entry.

    Going live never waits or fails because of it: a row that another session holds
    stays, and so does one whose deletion the database refuses, with nothing half done.
    """
    data = b"{}"
    with unguarded():
        CampaignSetupUpload.objects.create(
            name="last-year.json",
            data=data,
            sha256=sha256(data).hexdigest(),
            uploaded_by=uuid4(),
        )
    browser = confirmable[0]
    token = binding(review(browser))
    if outcome == "refused":

        def refuse(*args, **kwargs):
            """What the database answers to a refused statement."""
            raise DatabaseError("refused")

        monkeypatch.setattr(campaign_setup_upload, "_record", refuse)
    if outcome == "held":
        with other_session() as cursor:
            cursor.execute(
                "SELECT 1 FROM stewardship_campaign_setup_file WHERE id=1 FOR UPDATE"
            )
            answer = apply(browser, token)
    else:
        answer = apply(browser, token)
    assert answer.status_code == 303, answer.content
    assert SystemConfiguration.objects.get().mode == "production"
    forgotten = AuditEvent.objects.filter(event_type="campaign_setup_file_discarded")
    assert CampaignSetupUpload.objects.exists() == (outcome != "deleted")
    assert forgotten.count() == (outcome == "deleted")
    # The same Apply again changes nothing more.
    assert apply(browser, token)["Location"] == ACTIVATION
    assert forgotten.count() == (outcome == "deleted")


def test_a_cut_in_the_last_step_is_no_success(confirmable, monkeypatch):
    """The connection ends while last year's file is deleted, after everything.

    Nothing is stored then, so the answer mustn't lead on to Production
    activation (#4097). The same Apply again goes live.
    """
    with unguarded():
        CampaignSetupUpload.objects.create(
            name="last-year.json",
            data=b"{}",
            sha256=sha256(b"{}").hexdigest(),
            uploaded_by=uuid4(),
        )
    browser = confirmable[0]
    token = binding(review(browser))
    with monkeypatch.context() as patch:
        cuts = cut_at(patch, campaign_setup_upload, "_record")
        answer = apply(browser, token)
    connections.close_all()
    assert cuts and answer.status_code == 503, answer.content
    assert SystemConfiguration.objects.get().mode == "testing"
    assert not ProductionConfirmation.objects.exists()
    assert CampaignSetupUpload.objects.exists()
    assert apply(browser, token)["Location"] == ACTIVATION
    assert SystemConfiguration.objects.get().mode == "production"
    assert ProductionConfirmation.objects.count() == 1


def test_apply_runs_the_public_web_address_check_again(confirmable, monkeypatch):
    """Apply re-runs the DNS and origin check before anything reaches Families."""
    browser = confirmable[0]
    token = binding(review(browser))
    monkeypatch.setattr(go_live_commands, "check_public_origin", lambda *a: False)
    refused = apply(browser, token)
    assert refused.status_code == 409
    assert b'data-go-live-confirm-refused="origin_unverified"' in refused.content
    assert not ProductionConfirmation.objects.exists()
    assert SystemConfiguration.objects.get().mode == "testing"


def test_apply_refuses_a_preview_whose_inputs_changed(confirmable):
    """Mail impact changed since the Review: refused in the dialog, naming it.

    A new Review shows the updated preview and its Apply confirms.
    """
    browser = confirmable[0]
    token = binding(review(browser))
    with work_transaction():
        FamilyCampaign.objects.update(email_deliverable=False, version=F("version") + 1)
    refused = apply(browser, token)
    assert refused.status_code == 409
    assert b'data-go-live-confirm-refused="changed"' in refused.content
    assert b"ParishSoft data changed since this preview" in refused.content
    assert not ProductionConfirmation.objects.exists()
    assert apply(browser, binding(review(browser))).status_code == 303
    assert ProductionConfirmation.objects.count() == 1


def test_a_send_falling_due_after_the_review_refuses_apply(confirmable, monkeypatch):
    """A send fell due between Review and Apply: the counts shown are not
    the ones Apply would confirm, so it is refused as "due", naming it.

    The preview's inputs digest does not cover time: only the counts, which
    the Review binding signs, tell. Moving the campaign clock past the
    initial invitation (in 2054) would also end the attempt's hold, so the
    preview's instant alone moves there, as it would have once that time
    came. A new Review shows the updated count, and its Apply confirms it.
    """
    from parishkit.stewardship.accounts import confirmation_preview

    browser = confirmable[0]
    token = binding(review(browser))
    due = ScheduleDefinition.objects.get(kind="initial").current_revision.due_at
    original = confirmation_preview.family_impact

    def later(campaign, *, cutoff):
        """Family impact as of just after the initial invitation fell due."""
        return original(campaign, cutoff=max(cutoff, due + timedelta(seconds=1)))

    monkeypatch.setattr(confirmation_preview, "family_impact", later)
    refused = apply(browser, token)
    assert refused.status_code == 409
    assert b'data-go-live-confirm-refused="due"' in refused.content
    assert b"Emails fell due since this preview" in refused.content
    assert not ProductionConfirmation.objects.exists()
    assert SystemConfiguration.objects.get().mode == "testing"
    again = review(browser)
    assert again.status_code == 200
    counts = signing.Signer(salt=SALT).unsign_object(binding(again))["counts"]
    assert counts["family_messages"] == 1
    assert apply(browser, binding(again)).status_code == 303
    assert ProductionConfirmation.objects.get().preview_counts == counts


def readiness_at(monkeypatch, instant):
    """Re-check readiness as of ``instant``, a campaign date in 2054.

    Readiness reads the campaign clock from its work scope; moving that
    instant alone stands for the time passing. The attempt's hold, and the
    preview's deadline that it bounds, are still judged by the real clock:
    the fixture campaign starts in 2054, and a real start or end can pass
    while a hold still runs.
    """
    from parishkit.stewardship.accounts import (
        confirmation_preview,
        confirmation_readiness,
    )

    scope, source = confirmation_readiness._scope, confirmation_readiness.go_live_source
    monkeypatch.setattr(
        confirmation_readiness,
        "_scope",
        lambda campaign_id: replace(scope(campaign_id), instant=instant),
    )
    monkeypatch.setattr(
        confirmation_readiness,
        "go_live_source",
        lambda readiness, transition, _: source(readiness, transition, database_now()),
    )
    deadline = confirmation_preview.confirmation_deadline
    monkeypatch.setattr(
        confirmation_preview,
        "confirmation_deadline",
        lambda **values: deadline(**values | {"observed_at": database_now()}),
    )


def test_apply_refuses_once_the_campaign_closed(confirmable, monkeypatch):
    """The campaign ended between Review and Apply: refused, nothing confirmed."""
    browser, _, _, row = confirmable
    token = binding(review(browser))
    interval = row.campaign.active_configuration
    readiness_at(monkeypatch, interval.ends_at + timedelta(minutes=1))
    refused = apply(browser, token)
    assert refused.status_code == 409
    assert b'data-go-live-confirm-refused="closed"' in refused.content
    assert not ProductionConfirmation.objects.exists()
    assert SystemConfiguration.objects.get().mode == "testing"


def test_apply_refuses_once_the_campaign_start_passed(confirmable, monkeypatch):
    """The campaign start passed between Review and Apply: confirming would
    now make it active at once, not schedule it, so Apply is refused as
    "target", and a new Review asks to go live now."""
    browser, _, _, row = confirmable
    first = review(browser)
    assert b"Schedule the campaign?" in first.content
    # When Families can open the form, in the caution too (#4443).
    assert b"From the campaign start, Families can open the form" in first.content
    interval = row.campaign.active_configuration
    readiness_at(monkeypatch, interval.starts_at + timedelta(minutes=1))
    refused = apply(browser, binding(first))
    assert refused.status_code == 409
    assert b'data-go-live-confirm-refused="target"' in refused.content
    assert not ProductionConfirmation.objects.exists()
    now = review(browser).content
    assert b"Go live now?" in now
    assert b"Families can open the form and emails start being sent." in now


def test_a_stop_after_the_review_refuses_apply(confirmable):
    """Stop go-live (here, another tab) after the Review: nothing confirmed."""
    browser = confirmable[0]
    token = binding(review(browser))
    with web_login():
        control = browser.get(PREPARE).context["stage"].controls["stop"]
        assert post(browser, PREPARE, {"action": "stop", "control": control})[
            "Location"
        ] == (CHECK)
    refused = apply(browser, token)
    assert refused.status_code == 409
    assert b'data-go-live-confirm-refused="stopped"' in refused.content
    assert not ProductionConfirmation.objects.exists()
    assert SystemConfiguration.objects.get().mode == "testing"


def test_a_testing_record_made_after_cleanup_refuses_production(confirmable):
    """The final Testing check (#3151): a Testing record made after cleanup
    finished (here a ParishSoft update plan made in Testing mode, as only the
    schema owner could) is a readiness problem with no link. A Review made
    before it is refused at Apply, and so is a new Review; nothing is
    confirmed and the site stays in Testing."""
    from parishkit.stewardship.responses.publication_models import PublicationPlan

    browser, _, _, row = confirmable
    token = binding(review(browser))
    with unguarded():
        PublicationPlan.objects.create(
            campaign_id=row.campaign_id,
            source_snapshot=SourceSnapshot.objects.filter(promoted_at__isnull=False)
            .order_by("-started_at")
            .first(),
            organization_id=1,
            testing=True,
            request_key=uuid4(),
            actor_id=uuid4(),
        )
    page, confirm = shown(browser)
    assert confirm.state == "problems"
    assert b"Testing records were made after the Testing data was deleted." in (
        page.content
    )
    assert b"data-go-live-primary" not in page.content
    refused = apply(browser, token)
    assert refused.status_code == 409
    answer = review(browser)
    assert answer.status_code == 409
    assert b'data-go-live-confirm-refused="problems"' in answer.content
    assert not ProductionConfirmation.objects.exists()
    assert SystemConfiguration.objects.get().mode == "testing"


def test_confirmation_readiness_follows_the_attempt_hold(confirmable, monkeypatch):
    """After Start, the source is ready until the attempt's hold end, however
    old its full refresh (``source_stale_seconds`` governs only before
    Start); once the hold has ended, readiness says so and Apply refuses."""
    from parishkit.stewardship.accounts.confirmation_readiness import (
        collect_readiness,
    )
    from parishkit.stewardship.source import readiness as source_readiness

    browser, _, arguments, row = confirmable
    token = binding(review(browser))
    monkeypatch.setattr(
        source_readiness,
        "configured_policy",
        lambda: SimpleNamespace(source_stale_seconds=1),
    )
    with web_login(), work_transaction():
        state = collect_readiness(*arguments)
    (attempt,) = attempts(row)
    assert state.source.reason == "ready" and not state.problems
    assert state.source.expires_at == attempt.hold_end
    backdate(row, 1, database_now() - timedelta(hours=4))
    with web_login(), work_transaction():
        state = collect_readiness(*arguments)
    assert state.source.reason == "go_live_hold_ended"
    assert "go_live_hold_ended" in state.problems
    refused = apply(browser, token)
    assert refused.status_code == 409
    assert b'data-go-live-confirm-refused="hold_ended"' in refused.content
    assert not ProductionConfirmation.objects.exists()


def test_confirm_production_beside_another_change_says_so(confirmable):
    """The installer's lock is taken, or the settings file is ahead of the
    database (#4099): nothing is confirmed, and the same Apply then works."""
    browser, _, arguments, _ = confirmable
    token = binding(review(browser))
    with installer_busy():
        assert_site_busy(apply(browser, token))
    with activation_window(arguments[1].store):
        assert_site_busy(review(browser))
        assert_site_busy(apply(browser, token))
    assert not ProductionConfirmation.objects.exists()
    assert apply(browser, token).status_code == 303
    assert ProductionConfirmation.objects.count() == 1


def waiting(pid):
    """Observe backend ``pid`` waiting on a lock the winner holds (any kind:
    the shared sign-in's row or the work order), never infer it from a sleep."""
    from threading import Event
    from time import monotonic

    deadline = monotonic() + 10
    while monotonic() < deadline:
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT EXISTS(SELECT 1 FROM pg_locks WHERE pid=%s AND NOT granted)",
                [pid],
            )
            if cursor.fetchone()[0]:
                return
        Event().wait(0.01)
    pytest.fail("The second Apply never waited for the first")


def test_an_apply_waiting_on_another_confirmation_opens_activation(confirmable):
    """Two tabs apply at once: the first wins under the final locks; the
    second waits for it, finds Production confirmed and opens Activation,
    confirming nothing more."""
    from concurrent.futures import ThreadPoolExecutor
    from queue import Queue
    from threading import Event

    browser = confirmable[0]
    first, second = binding(review(browser)), binding(review(browser))
    entered, release, started = Event(), Event(), Queue()

    def after_effect(execute, sql, params, many, context):
        """Pause the winner after its SQL effect, before its commit."""
        result = execute(sql, params, many, context)
        if isinstance(sql, str) and sql.startswith(
            'INSERT INTO "stewardship_production_confirmation"'
        ):
            entered.set()
            assert release.wait(10), "The competing Apply never waited"
        return result

    def tab(token, wrapper=None):
        """One tab's Apply as the web login, on this thread's own connection."""
        connection.close()
        try:
            with connection.cursor() as cursor:
                cursor.execute("SET SESSION AUTHORIZATION pk_stewardship_web")
                cursor.execute("SELECT pg_backend_pid()")
                if wrapper is None:
                    started.put(cursor.fetchone()[0])
            values = {"action": "confirm", "review": token, "typed": "Production"}
            if wrapper is None:
                return post(browser, CONFIRM, values)
            with connection.execute_wrapper(wrapper):
                return post(browser, CONFIRM, values)
        finally:
            connection.close()

    with web_login(), ThreadPoolExecutor(max_workers=2) as pool:
        won = pool.submit(tab, first, after_effect)
        if not entered.wait(30):
            release.set()
            pytest.fail(f"The first Apply never reached its SQL effect: {won.result()}")
        lost = pool.submit(tab, second)
        try:
            waiting(started.get(timeout=30))
        finally:
            release.set()
        assert won.result(timeout=30)["Location"] == ACTIVATION
        answer = lost.result(timeout=30)
    assert answer.status_code == 303 and answer["Location"] == ACTIVATION
    assert ProductionConfirmation.objects.count() == 1
