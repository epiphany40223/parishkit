"""Post-cleanup readiness uses real setup, cleanup, links and web roles."""

# ruff: noqa: F811 -- imported fixture dependencies are injected by pytest name.

from contextlib import contextmanager
from datetime import timedelta
from time import time
from types import SimpleNamespace
from uuid import uuid4

import pytest
from django.core import signing
from django.db import connection
from django.db.models import F
from django.test import override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from parishkit.stewardship.accounts.authentication import runtime
from parishkit.stewardship.accounts.confirmation_commands import confirm, verify_preview
from parishkit.stewardship.accounts.confirmation_preview import collect_preview
from parishkit.stewardship.accounts.confirmation_progress import PAGE_SALT
from parishkit.stewardship.accounts.confirmation_readiness import collect_readiness
from parishkit.stewardship.accounts.models import PortalUser
from parishkit.stewardship.accounts.runtime_models import SystemConfiguration
from parishkit.stewardship.accounts.sessions import database_now
from parishkit.stewardship.campaigns.catchup_tasks import catchup_handler
from parishkit.stewardship.campaigns.confirmation_models import ProductionConfirmation
from parishkit.stewardship.campaigns.credential_models import (
    CampaignCredentialState,
    FamilyAccessTokenGeneration,
    FamilyCampaign,
)
from parishkit.stewardship.campaigns.models import ActivationCatchUpDemand, Campaign
from parishkit.stewardship.campaigns.production_models import (
    ProductionTransitionEvent,
    ProductionTransitionRequest,
)
from parishkit.stewardship.campaigns.work_locks import work_transaction
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.jobs.dispatch import execute_hint
from parishkit.stewardship.jobs.models import TaskRun
from parishkit.stewardship.jobs.queues import WorkQueue
from parishkit.stewardship.jobs.storage import _status
from parishkit.stewardship.storage import StaleRecordError

from . import test_setup_preparation_postgresql as setup_inputs
from .auth_builders import unguarded
from .preview_builders import previews_aged
from .refresh_harness import refresh_configured
from .test_activation_views_postgresql import (  # noqa: F401
    bootstrapped,
    config_role,
    db_snapshots,
    ready_cleanup,
    ready_links,
    setup_service,
)
from .test_admin_navigation_postgresql import flow_steps
from .test_background_grants_postgresql import task_login
from .test_setup_mail_views_postgresql import web_login
from .test_setup_views_postgresql import post
from .test_taskrun_postgresql import act

pytestmark = pytest.mark.django_db(transaction=True)


def prepare(ready_links):
    """The newest go-live request and its final owners' arguments.

    The draft's links are the ones setup's own promotion made (#205):
    nothing prepares them for go-live.
    """
    login = ready_links[3]
    transition = ProductionTransitionRequest.objects.select_related("campaign").latest(
        "created_at"
    )
    generation = transition.campaign.active_token_generation_id
    assert generation is not None
    return transition, (
        login,
        runtime(),
        transition.campaign_id,
        transition.pk,
        generation,
    )


@contextmanager
def completion_hidden(request_id):
    """Hide cleanup's completion event of ``request_id``, then restore it.

    Only a superuser could (the events are append-only): a test then sees a
    confirmation refused while cleanup is incomplete, with every other input
    current. Run it outside ``web_login()``, which cannot set replica mode.
    """
    statement = (
        "UPDATE public.stewardship_production_event SET action=%s"
        " WHERE request_id=%s AND action=%s"
    )
    with unguarded(), connection.cursor() as cursor:
        cursor.execute(statement, ["hidden", request_id, "complete"])
        assert cursor.rowcount == 1
    try:
        yield
    finally:
        with unguarded(), connection.cursor() as cursor:
            cursor.execute(statement, ["complete", request_id, "hidden"])


def test_current_post_cleanup_readiness_is_bounded_and_detects_impact_changes(
    ready_links,
):
    """Enumeration is a preview operation, not part of final readiness rechecks."""
    transition, arguments = prepare(ready_links)
    campaign = transition.campaign
    # A draft whose links are not its active set is refused: without the
    # pointer (a superuser's edit here) there is nothing to confirm.
    with unguarded():
        Campaign.objects.filter(pk=campaign.pk).update(active_token_generation_id=None)
    with web_login(), work_transaction(), pytest.raises(StaleRecordError):
        collect_readiness(*arguments)
    with unguarded():
        Campaign.objects.filter(pk=campaign.pk).update(
            active_token_generation_id=arguments[-1]
        )
    with web_login():
        with work_transaction(), CaptureQueriesContext(connection) as queries:
            first = collect_readiness(*arguments)
        assert not first.problems
        assert not any(
            'FROM "stewardship_family_campaign"' in row["sql"]
            or 'FROM "stewardship_schedule_occurrence"' in row["sql"]
            for row in queries
        )
        preview = collect_preview(*arguments)
        assert not preview.problems
        assert preview.expires_at > first.observed_at
        assert preview.readiness.digest == first.digest
        assert preview.families.counts.active >= 1
    with work_transaction():
        FamilyCampaign.objects.update(email_deliverable=False, version=F("version") + 1)
    with web_login(), work_transaction():
        changed = collect_readiness(*arguments)
        assert changed.impact_revision > first.impact_revision
        assert changed.digest != first.digest
    campaign.refresh_from_db()
    assert campaign.state == "draft"
    assert campaign.active_token_generation_id == arguments[-1]


@pytest.mark.parametrize(
    ("active", "refreshed"), [(False, False), (True, False), (True, True)]
)
def test_confirmation_atomically_activates_and_replays(
    request, monkeypatch, tmp_path, active, refreshed
):
    """Use real restricted SQL; no direct runtime or campaign update grant is added.

    The Admin signed in before cleanup completed and confirms with that
    sign-in (#1547); with cleanup's completion hidden, nothing is confirmed.
    When a refresh promoted after the draft's links were made (as go-live's
    own does, ``refreshed``), catch-up is bound to the population's current
    snapshot, not the one the links were first made on (#205).
    """
    start = database_now().date() + timedelta(days=-2 if active else 2)
    original_campaign, original_schedule = (
        setup_inputs.first_campaign,
        setup_inputs.schedule,
    )

    def dated_campaign(*args, **kwargs):
        """Stage an actually current or future campaign through original setup."""
        return original_campaign(
            *args,
            **(
                kwargs
                | {
                    "start_date": start.isoformat(),
                    "end_date": (start + timedelta(days=30)).isoformat(),
                }
            ),
        )

    def dated_schedule(*args, **kwargs):
        """Keep the genuine initial invitation inside that configured interval."""
        return original_schedule(*args, **(kwargs | {"date": start.isoformat()}))

    monkeypatch.setattr(setup_inputs, "first_campaign", dated_campaign)
    monkeypatch.setattr(setup_inputs, "schedule", dated_schedule)
    links = request.getfixturevalue("ready_links")
    browser = links[0]
    transition, arguments = prepare(links)
    login = arguments[0]
    campaign = transition.campaign
    request_id = transition.pk
    generation = FamilyAccessTokenGeneration.objects.get(pk=arguments[-1])
    if refreshed:
        snapshot = refresh_configured(arguments[1], links[2], monkeypatch, tmp_path)
        assert snapshot.pk != generation.source_snapshot_id
    population = CampaignCredentialState.objects.get(campaign=campaign)
    assert (population.source_snapshot_id != generation.source_snapshot_id) == refreshed
    # The owner the Go live page's Confirm Production dialog calls (#1585
    # slice 4; its HTTP flow is test_go_live_confirm_postgresql.py).
    with web_login():
        settings_path = "/admin/campaign/settings/"
        # The menu offers Production activation only once Production is
        # confirmed; Campaign settings' body no longer links it (#1118).
        progress_href = f'href="{reverse("admin:production_progress")}"'.encode()
        assert progress_href not in browser.get(settings_path).content
        preview, verified, token = verify_preview(*arguments)
        assert verified and token and not preview.problems
    # The Admin's only sign-in predates cleanup's completion, which no longer
    # matters (#1547); completed cleanup still does.
    completed = ProductionTransitionEvent.objects.get(
        request_id=request_id, action="complete"
    ).created_at
    assert login.portal_session.authenticated_at < completed
    with (
        completion_hidden(request_id),
        web_login(),
        pytest.raises(ProductionTransitionEvent.DoesNotExist),
    ):
        confirm(*arguments, token=token, typed="Production")
    assert not ProductionConfirmation.objects.exists()
    with web_login():
        _, _, token = verify_preview(*arguments)
        with pytest.raises(ValueError, match="Type Production"):
            confirm(*arguments, token=token, typed="Testing")
        # An expired token is the plain out-of-date refusal (#398).
        with previews_aged(monkeypatch), pytest.raises(StaleRecordError):
            confirm(*arguments, token=token, typed="Production")
        assert not ProductionConfirmation.objects.exists()
        receipt = confirm(*arguments, token=token, typed="Production")
        assert receipt.authenticated_at == login.portal_session.authenticated_at
        assert confirm(*arguments, token=token, typed="Production").pk == receipt.pk
        with monkeypatch.context() as patch:
            patch.setattr(signing, "time", SimpleNamespace(time=lambda: time() + 301))
            with pytest.raises(signing.SignatureExpired):
                signing.loads(
                    token, salt="stewardship-production-confirmation-v1", max_age=300
                )
            # A committed replay needs no unexpired token.
            assert confirm(*arguments, token=token, typed="Production").pk == (
                receipt.pk
            )
            assert ProductionConfirmation.objects.count() == 1
        with override_settings(STEWARDSHIP_PUBLIC_ORIGIN="http://localhost:8001"):
            assert confirm(*arguments, token=token, typed="Production").pk == receipt.pk
        progress_path = reverse("admin:production_progress")
        page = browser.get(progress_path)
        assert page.status_code == 200, page.content
        assert page["Cache-Control"] == "no-store"
        assert (b"Campaign active" if active else b"Campaign scheduled") in page.content
        # The Go live step bar only while a direct activation's initial
        # mail is being prepared (#1585 slice 5); no numbered flow list.
        assert flow_steps(page.content) is None
        assert (b"Step 4 of 4:" in page.content) == active
        # Preparing runs by itself; a scheduled campaign waits for its
        # time, so pk-admin's --watch follows only the first (#2830).
        assert (b"data-live-running" in page.content) == active
        assert b"Refresh Production progress" not in page.content
        assert progress_href in browser.get(settings_path).content
    campaign.refresh_from_db()
    transition.refresh_from_db()
    assert campaign.state == ("active" if active else "scheduled")
    # The draft's own links went live, unchanged (#205); go-live made none.
    assert receipt.generation_id == arguments[-1] and receipt.preparation_id is None
    assert campaign.active_token_generation_id == receipt.generation_id
    assert campaign.structural_locked
    assert SystemConfiguration.objects.get().mode == "production"
    assert transition.state == "activated"
    demands = ActivationCatchUpDemand.objects.filter(campaign=campaign)
    assert demands.count() == int(active)
    if active:
        assert demands.get().task_root_id is not None
        demand = demands.get()
        assert demand.source_snapshot_id == population.source_snapshot_id
        with work_transaction():
            act(
                act(_status(TaskRun.objects.get(pk=demand.task_root_id)), "claim"),
                "permanent_failure",
            )
        with web_login():
            page = browser.get(progress_path)
            assert b"Initial campaign mail failed." in page.content
            retry = {"action": "retry", "control": page.context["control"]}
            assert retry["control"]
            # Signed without a time: every read of one failure draws the
            # same control, so the self-updating region stays unchanged.
            assert browser.get(progress_path).context["control"] == retry["control"]
            runs = TaskRun.objects.filter(root_id=demand.task_root_id).count()
            forged = retry | {"control": retry["control"] + "x"}
            assert post(browser, progress_path, forged).status_code == 400
            assert post(browser, progress_path, {"action": "retry"}).status_code == 400
            # Another sign-in's control (signed for another Administrator).
            other = signing.Signer(salt=PAGE_SALT).unsign_object(retry["control"])
            other["actor"] = str(uuid4())
            stolen = retry | {
                "control": signing.Signer(salt=PAGE_SALT).sign_object(other)
            }
            assert post(browser, progress_path, stolen).status_code == 403
            # No page age reaches the Administrator: the owner's own
            # 5-minute control is minted at the click (#1585 slice 5).
            with previews_aged(monkeypatch):
                response = post(browser, progress_path, retry)
            assert response.status_code == 303, response.content
            assert response["Location"] == progress_path
            count = TaskRun.objects.filter(root_id=demand.task_root_id).count()
            assert count == runs + 1
            # A resend after the retry no longer names the failure shown: no-op.
            assert post(browser, progress_path, retry).status_code == 303
            assert TaskRun.objects.filter(root_id=demand.task_root_id).count() == count
            assert not browser.get(progress_path).context["complete"]
        # Current eligibility can change after confirmation. Freeze the group's
        # actual result, not a later recomputation against mutable Family data.
        with work_transaction():
            FamilyCampaign.objects.filter(campaign=campaign).update(
                email_deliverable=False, version=F("version") + 1
            )
        latest = TaskRun.objects.filter(root_id=demand.task_root_id).latest(
            "retry_sequence"
        )
        with task_login(ServiceRole.WORKER, exact=True, reconnect=True):
            assert execute_hint(
                latest.pk,
                queue=WorkQueue.GENERAL,
                worker_id=uuid4(),
                handlers={"activation_catchup": catchup_handler()},
            )
        with web_login():
            page = browser.get(progress_path)
            assert page.context["complete"]
            family_outcome = page.context["outcomes"][0]
            assert family_outcome["preview"] > 0
            assert family_outcome["actual"] == 0
            assert family_outcome["difference"] == -family_outcome["preview"]
            assert b"Differences so far are not final reductions" not in page.content
        with work_transaction():
            FamilyCampaign.objects.filter(campaign=campaign).update(
                email_deliverable=True, version=F("version") + 1
            )
        with web_login():
            assert browser.get(progress_path).context["outcomes"][0] == family_outcome
    PortalUser.objects.update(disabled=True, version=F("version") + 1)
    with web_login():
        assert browser.get(progress_path).status_code == 403
