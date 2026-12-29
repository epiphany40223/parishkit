"""A real initial setup, accepted test mail and restricted Admin cleanup intake."""

# ruff: noqa: F811 -- imported fixtures are injected by pytest name.

import copy
import sys
from types import SimpleNamespace

import pytest
from django.core import signing
from django.db import DatabaseError, connection
from django.db.models import F
from django.test import RequestFactory
from django.urls import reverse

from parishkit.stewardship.accounts import (
    campaign_mail,
    go_live_commands,
    go_live_progress,
)
from parishkit.stewardship.accounts.admin_session_store import (
    SessionStore as AdminSessionStore,
)
from parishkit.stewardship.accounts.authority import AuthorityStore
from parishkit.stewardship.accounts.campaign_mail_models import CampaignMailTest
from parishkit.stewardship.accounts.configuration_schema import validate_sections
from parishkit.stewardship.accounts.content_models import ContentVersion
from parishkit.stewardship.accounts.credential_files import CredentialFiles
from parishkit.stewardship.accounts.credential_installation import CredentialInstaller
from parishkit.stewardship.accounts.setup_completion import setup_is_complete
from parishkit.stewardship.campaigns.credential_models import (
    CampaignCredentialState,
    FamilyCampaign,
    FamilySession,
)
from parishkit.stewardship.campaigns.go_live_sequencing import attempts
from parishkit.stewardship.campaigns.models import Campaign
from parishkit.stewardship.campaigns.production_models import (
    ProductionCleanupCancellation,
    ProductionCleanupManifest,
    ProductionTransitionRequest,
)
from parishkit.stewardship.campaigns.work_locks import work_transaction
from parishkit.stewardship.readiness_delivery import DeliveryOutcome
from parishkit.stewardship.source.setup_completion import complete_setup

from . import test_setup_preview_postgresql as preview_inputs
from .campaign_builders import campaign_clock
from .credential_builders import keys, rehearse, sign_in_testing
from .dated_setup import PATCHES as DATED_PATCHES
from .dated_setup import dated_variant
from .preview_builders import previews_aged
from .role_grants import target_login
from .setup_builders import key, pages
from .setup_request_budgets import short_request_budgets
from .snapshots import (  # noqa: F401
    Pin,
    applied_patches,
    chain,
    db_snapshots,
    definition_key,
    earlier_patches,
)
from .source_builders import fake_provider
from .task_logins import web_login
from .test_admin_navigation_postgresql import flow_steps
from .test_bootstrap_postgresql import bootstrapped  # noqa: F401
from .test_campaign_mail_postgresql import deliver
from .test_configuration_service_postgresql import config_role  # noqa: F401
from .test_setup_credential_installation_postgresql import MATERIAL
from .test_setup_final_loading_postgresql import load, prepared, queued
from .test_setup_preview_postgresql import before_142
from .test_setup_staging_postgresql import setup_service  # noqa: F401

pytestmark = pytest.mark.django_db(transaction=True)


def send_sample(request, service, campaign, tmp_path):
    """Send and deliver a sample test of the invitation; return its result."""
    template = ContentVersion.objects.filter(slot="initial").latest("created_at")
    with web_login():
        preview = campaign_mail.prepare(
            request, service, campaign.pk, template.record_id
        )
        campaign_mail.request_sample(
            request,
            service,
            campaign.pk,
            template.record_id,
            preview_token=signing.dumps(preview.binding(), salt=campaign_mail.SALT),
        )
    return lambda: deliver(
        (service, None, None, tmp_path / "google_workspace" / "credential")
    )


def lasting_patches(monkeypatch, settings, *, mail=True, go_live=True):
    """The patches and settings ``ready_cleanup`` leaves for its tests.

    The build applies each group where its own steps first need it:
    ``mail`` (the provider accepts the test mail) before delivering that
    mail, and ``go_live`` (the public web address, the deployment profile
    and the address check) at the end, so the mail is rendered as before.
    A replay applies both. Build and replay share this one definition, so
    the values cannot drift apart.
    """
    if mail:
        monkeypatch.setattr(
            "parishkit.stewardship.accounts.campaign_mail_tasks.submit_sample",
            lambda *args, **kwargs: DeliveryOutcome.ACCEPTED,
        )
    if go_live:
        settings.STEWARDSHIP_PUBLIC_ORIGIN = "http://localhost:8000"
        settings.STEWARDSHIP_DEPLOYMENT_PROFILE = "test"
        monkeypatch.setattr(go_live_commands, "check_public_origin", lambda *args: True)


def build_ready_cleanup(setup_service, monkeypatch, tmp_path, settings):
    """Run a real setup; replace only external source/mail/DNS calls.

    The campaign comes from a setup confirmed before #142 (``before_142``),
    as Production's did: it has its Families and codes once setup finishes.
    Returns the Admin's login, the setup service, the campaign and the
    source provider's calls so far (``replay_ready_cleanup`` needs them).
    """
    before_142(monkeypatch)
    request, _, identifier = prepared(setup_service, monkeypatch, tmp_path)
    ring = keys()
    task = queued(setup_service, identifier)
    _, calls = fake_provider(monkeypatch, pages())
    load(
        setup_service,
        task,
        tmp_path / "parishsoft" / "credential",
        finalize=lambda execution, claim, snapshot: complete_setup(
            execution,
            claim,
            snapshot.pk,
            store=setup_service.store,
            general=ring.general,
            mac=ring.mac,
            public=ring.public,
        ),
    )
    setup_service.configured = setup_is_complete
    # Initial installers retain their rollback until the configured marker.
    # Let those real owners observe completion and settle their ACK receipts.
    for target in ("parishsoft", "google_workspace"):
        files = CredentialFiles(
            tmp_path / target / "credential", key(target, material=MATERIAL[target])
        )
        with target_login(target):
            assert (
                CredentialInstaller(files, validate=lambda value: True).run_once().state
                == "applied"
            )
    campaign = Campaign.objects.get()
    delivered = send_sample(request, setup_service, campaign, tmp_path)
    lasting_patches(monkeypatch, settings, go_live=False)
    assert delivered().state == "accepted"
    # Populate disposable rehearsal detail through its ordinary storage owner;
    # cleanup tests must delete real artifacts, not only traverse an empty gate.
    rehearse(campaign, actor_id=request.portal_session.principal_id)
    with campaign_clock(campaign.active_configuration.starts_at):
        sign_in_testing(
            ring,
            FamilyCampaign.objects.filter(campaign=campaign, portal_eligible=True)
            .order_by("family_duid")
            .first(),
        )
    assert FamilySession.objects.exists()
    lasting_patches(monkeypatch, settings, mail=False)
    return request, setup_service, campaign, calls


def replay_ready_cleanup(recipe, monkeypatch, tmp_path, settings, since):
    """Rebuild a restored ``ready_cleanup``'s Python state from its recipe.

    The snapshot already holds the build's rows and files. This applies the
    patches and settings the build leaves for the test, in their final form,
    and fails the test if their names (and the settings' values) differ
    from the build's, since they can no longer be built. It then rebuilds
    the login (the same Admin session, loaded), the service over this
    test's ``tmp_path`` and the build's campaign object. Returns those and
    the source provider's calls, as ``build_ready_cleanup`` does.

    A recipe of a chained level above (``current_recipe``) holds the login
    and the calls as they stood at that level's snapshot, so this rebuilds
    them in that state.
    """
    before_142(monkeypatch)
    short_request_budgets(monkeypatch)
    # The build's provider has served these calls; a later call gets the
    # pages that remain, exactly as after a build.
    remaining, calls = fake_provider(monkeypatch, pages())
    del remaining[: len(recipe["calls"])]
    calls.extend(recipe["calls"])
    lasting_patches(monkeypatch, settings)
    _, replayed = applied_patches(monkeypatch, settings, since)
    assert replayed == recipe["patches"], (replayed, recipe["patches"])
    session_key, modified = recipe["session"]
    login = RequestFactory().post("/admin/setup")
    login.session = AdminSessionStore(session_key=session_key)
    login.session.items()  # Loaded, as the build's session was.
    login.session.modified = modified
    login.portal_session = recipe["portal_session"]
    login.principal = recipe["principal"]
    service = SimpleNamespace(
        store=AuthorityStore(tmp_path, validate_sections),
        configured=setup_is_complete,
    )
    return login, service, recipe["campaign"], calls


# The build inputs that wrapper fixtures patch before they request
# ``ready_cleanup`` (``delivery_scheduled``, ``two_families`` and the
# reference load inputs). Any of them patched, or any other earlier patch,
# means a normal build (#2742). setup's first_campaign and schedule are
# checked by ``dated_variant``: dated by ``dated_setup``, they name a key.
CLEANUP_PINS = (
    Pin(sys.modules[__name__], "keys", keys),
    Pin(sys.modules[__name__], "pages", pages),
    Pin(preview_inputs, "with_schedules", preview_inputs.with_schedules),
)
# The fixtures a build of ``ready_cleanup`` uses that a test module could
# define its own version of.
CLEANUP_FIXTURES = ("bootstrapped", "config_role", "setup_service")
# The same for each level of the chain: the fixtures its own build uses
# and those of every level below it (``ready_links`` and the confirmed
# campaign, #2742).
LEVEL_FIXTURES = {
    "ready_cleanup": CLEANUP_FIXTURES,
    "ready_links": (*CLEANUP_FIXTURES, "ready_cleanup", "real_limiter"),
    "confirmed": (*CLEANUP_FIXTURES, "ready_cleanup", "real_limiter", "ready_links"),
}


@pytest.fixture
def ready_cleanup(request, monkeypatch, tmp_path, config_role, settings, db_snapshots):
    """Reuse real setup once per case, from a database snapshot when one fits.

    The first test in a session builds it (``build_ready_cleanup``) and
    snapshots the database and ``tmp_path``; later tests restore a copy and
    replay the build's Python state (``replay_ready_cleanup``), #2742.
    ``setup_service`` (and with it ``bootstrapped``) is requested only for
    a build: a restore needs an empty ``tmp_path``, and the snapshot holds
    those rows and files. Returns the Admin's login, the setup service and
    the campaign.

    This is the bottom of a ``Chain``: ``ready_links`` and the confirmed
    campaign build on it and snapshot their own levels. It restores the
    highest of those levels that has a snapshot, works out every level's
    key (the dated setup's start, ``dated_variant``, then a digest of the
    level's ``LEVEL_FIXTURES`` definitions) and records the chain's state
    for the levels above. It snapshots only in a test's setup phase.
    """
    state = chain(request.node)
    state.ran = True
    state.wanted.append("ready_cleanup")
    suffix, reason = dated_variant()
    earlier = [
        change
        for change in earlier_patches(monkeypatch, settings)
        if not (suffix and change in DATED_PATCHES)
    ]
    bypass = [reason] if reason else []
    if earlier:
        bypass.append(f"patched first: {', '.join(earlier)}")
    patched = [pin.name for pin in CLEANUP_PINS if pin.patched()]
    if patched:
        bypass.append(f"{', '.join(patched)} patched")
    since, _ = applied_patches(monkeypatch, settings)
    built = []

    def build():
        """Build for real and return what a restoring test needs to replay."""
        service = request.getfixturevalue("setup_service")
        built.extend(build_ready_cleanup(service, monkeypatch, tmp_path, settings))
        login, _, campaign, calls = built
        return {
            "session": (login.session.session_key, login.session.modified),
            "portal_session": login.portal_session,
            "principal": login.principal,
            "campaign": campaign,
            "calls": list(calls),
            "patches": applied_patches(monkeypatch, settings, since)[1],
        }

    if bypass:
        if db_snapshots.enabled:
            db_snapshots.say(f"snapshot ready_cleanup: building, {'; '.join(bypass)}")
        recipe = build()
    else:
        # The fixtures each level uses resolve in each test's module, so its
        # key names the definitions it got here, after the dated start.
        state.usable = True
        state.keys = {
            level: definition_key(f"{level}{suffix}", request, LEVEL_FIXTURES[level])
            for level in state.wanted
        }
        # The outermost level first: the more a snapshot holds, the less
        # this test builds.
        for level in state.wanted:
            snapshot = db_snapshots.restore(state.keys[level], files=tmp_path)
            if snapshot is not None:
                state.restored = level
                recipe = copy.deepcopy(snapshot.recipe)
                break
        else:
            recipe = build()
            if db_snapshots.in_setup():
                db_snapshots.freeze(
                    state.keys["ready_cleanup"], recipe=recipe, files=tmp_path
                )
    state.recipe = recipe
    if built:
        login, service, campaign, calls = built
    else:
        login, service, campaign, calls = replay_ready_cleanup(
            recipe, monkeypatch, tmp_path, settings, since
        )
    state.live.update(login=login, calls=calls)
    return login, service, campaign


def test_ready_admin_creates_exact_sealed_cleanup_and_replays(ready_cleanup):
    """No fabricated receipt, unrestricted runtime role or signed-only admission."""
    request, service, campaign = ready_cleanup
    with web_login():
        inputs, verified, token = go_live_commands.verify_preview(
            request, service, campaign.pk
        )
        assert not inputs.problems, inputs.problems
        assert verified and token
        result = go_live_commands.start_cleanup(
            request, service, campaign.pk, preview_token=token, acknowledge=True
        )
        replay = go_live_commands.start_cleanup(
            request, service, campaign.pk, preview_token=token, acknowledge=True
        )
        assert replay == result
        assert result.state == "cleanup_queued"
        assert ProductionCleanupManifest.objects.filter(
            request_id=result.request_id
        ).exists()
        assert CampaignCredentialState.objects.get(campaign=campaign).go_live_gate
    assert ProductionTransitionRequest.objects.count() == 1
    assert CampaignMailTest.objects.get().state == "accepted"


def test_web_cannot_acquire_unjournaled_gate(ready_cleanup):
    """A direct column write cannot strand rehearsal access without owned intent."""
    _, _, campaign = ready_cleanup
    with web_login(), pytest.raises(DatabaseError) as error, work_transaction():
        CampaignCredentialState.objects.filter(campaign=campaign).update(
            go_live_gate=True, rehearsal_epoch_id=None, version=F("version") + 1
        )
    assert error.value.__cause__.sqlstate == "23514"
    assert not CampaignCredentialState.objects.get(campaign=campaign).go_live_gate
    with (
        web_login(),
        pytest.raises(DatabaseError) as error,
        connection.cursor() as cursor,
    ):
        cursor.execute("DELETE FROM stewardship_outbox_message")
    assert error.value.__cause__.sqlstate == "42501"


@pytest.mark.parametrize("complete", [False, True])
def test_admin_cancels_queued_or_completed_cleanup_without_activation(
    ready_cleanup, complete
):
    """A web request never impersonates a worker; finished deletions stay finished."""
    from parishkit.stewardship.deployment import ServiceRole

    from .cleanup_builders import run
    from .task_logins import task_login

    request, service, campaign = ready_cleanup
    with web_login():
        _, _, token = go_live_commands.verify_preview(request, service, campaign.pk)
        status = go_live_commands.start_cleanup(
            request, service, campaign.pk, preview_token=token, acknowledge=True
        )
    if complete:
        with task_login(ServiceRole.WORKER, exact=True, reconnect=True):
            assert run(status)
        assert not FamilySession.objects.exists()
    with web_login():
        preview = go_live_progress.progress(
            request, service, campaign.pk, status.request_id
        )
        cancelled = go_live_progress.control(
            request,
            service,
            campaign.pk,
            status.request_id,
            token=preview["controls"]["cancel"],
        )
        assert cancelled.state == "cancelled"
        assert (
            go_live_progress.control(
                request,
                service,
                campaign.pk,
                status.request_id,
                token=preview["controls"]["cancel"],
            )
            == cancelled
        )
        assert not CampaignCredentialState.objects.get(campaign=campaign).go_live_gate
        assert not go_live_progress.progress(
            request, service, campaign.pk, status.request_id
        )["controls"]
    assert FamilySession.objects.exists() is not complete
    if not complete:
        # A historical cancellation must neither reacquire the old gate nor
        # authorize releasing a subsequent request's gate.
        with web_login(), pytest.raises(DatabaseError), work_transaction():
            CampaignCredentialState.objects.filter(campaign=campaign).update(
                go_live_gate=True, version=F("version") + 1
            )
        with web_login():
            _, _, token = go_live_commands.verify_preview(request, service, campaign.pk)
            following = go_live_commands.start_cleanup(
                request, service, campaign.pk, preview_token=token, acknowledge=True
            )
        assert following.request_id != status.request_id
        with web_login(), pytest.raises(DatabaseError), work_transaction():
            CampaignCredentialState.objects.filter(campaign=campaign).update(
                go_live_gate=False, version=F("version") + 1
            )
        assert CampaignCredentialState.objects.get(campaign=campaign).go_live_gate


def test_http_acknowledgement_progress_and_cancel_are_private_and_passive(
    ready_cleanup, settings, real_limiter, monkeypatch
):
    """Actual HTTP/CSRF/session checks wrap the same admitted command owners."""
    from django.test import Client

    from parishkit.stewardship.accounts.authentication import AuthRuntime
    from parishkit.stewardship.accounts.models import PortalSession

    from .test_setup_views_postgresql import post

    request, service, campaign = ready_cleanup
    settings.STEWARDSHIP_AUTH_RUNTIME = AuthRuntime(
        service.store, real_limiter, setup_is_complete
    )
    browser = Client(enforce_csrf_checks=True)
    browser.cookies["pk_admin"] = request.session.session_key
    path = reverse("admin:go_live")
    with web_login():
        assert browser.get(path).status_code == 200
        assert post(browser, path, {"action": "verify"}).status_code == 303
        # The passing check is kept for a reload: Start go-live is the one
        # primary, opening the shared review dialog (#1585).
        page = browser.get(path)
        assert page.context["state"] == "passed", page.context["problems"]
        assert b'data-review-open="go-live-start-review"' in page.content
        assert b"Check readiness and public web address</button>" not in page.content
        review = post(browser, path, {"action": "review"})
        assert review.status_code == 200, review.content
        assert b"data-review-answer" in review.content
        assert b"Deleted Testing data cannot be restored" in review.content
        token = review.context["start"]["token"]
        values = {"action": "confirm", "preview_token": token}
        assert browser.post(path, values).status_code == 403
        assert post(browser, path, values | {"acknowledge": "yes"}).status_code == 400
        assert post(browser, path, values | {"actor": "other"}).status_code == 400
        assert post(browser, path, values | {"preview_token": "x"}).status_code == 400
        assert not ProductionTransitionRequest.objects.exists()
        # The dialog may stay open: a preview older than five minutes still
        # starts go-live once, because Apply re-checks the inputs instead of
        # the preview's age (admin-portal spec, "Go live page").
        with previews_aged(monkeypatch):
            started = post(browser, path, values)
        assert started.status_code == 303, started.content
        location = started["Location"]
        # The same Apply again (a lost answer resent) is the same request.
        again = post(browser, path, values)
        assert again.status_code == 303 and again["Location"] == location
        assert ProductionTransitionRequest.objects.count() == 1
        # Check now says go-live started; a second Start by the same
        # Administrator (another tab) just opens the step in progress.
        check = browser.get(path)
        assert check.context["state"] == "started"
        assert b"Continue to Prepare" in check.content
        assert b"1 of 4 steps completed" in check.content
        reopened = post(browser, path, {"action": "review"})
        assert reopened.status_code == 303 and reopened["Location"] == location
        assert ProductionTransitionRequest.objects.count() == 1
        # Apply opened the Prepare step, and began attempt 1 in the same
        # transaction, so the go-live producer has work (#1585 slice 3).
        assert location == reverse("admin:go_live_prepare")
        (transition,) = ProductionTransitionRequest.objects.all()
        assert len(attempts(transition)) == 1
        activity = PortalSession.objects.get(
            pk=request.portal_session.pk
        ).last_activity_at
        progress = browser.get(location)
        assert progress.status_code == 200, progress.content
        assert progress["Cache-Control"] == "no-store"
        assert b"<h1>Go live</h1>" in progress.content
        assert progress.context["stage"].state == "running"
        assert b"Step 2 of 4:" in progress.content
        assert flow_steps(progress.content) is None
        assert (
            PortalSession.objects.get(pk=request.portal_session.pk).last_activity_at
            == activity
        )
        assert Client().get(location).status_code in {302, 403}
        controls = progress.context["stage"].controls
        assert set(controls) == {"stop"}
        stop = {"action": "stop", "control": controls["stop"]}
        assert browser.post(location, stop).status_code == 403
        assert browser.get(location).context["stage"].state == "running"
        stopped = post(browser, location, stop)
        assert stopped.status_code == 303 and stopped["Location"] == path
        assert ProductionCleanupCancellation.objects.filter(request=transition).exists()
        assert browser.get(location).context["stage"].state == "stopped"


def test_apply_is_refused_when_the_web_address_or_readiness_fails_after_review(
    ready_cleanup, settings, real_limiter, monkeypatch
):
    """Apply re-reads readiness and runs the public web address check again.

    The check kept in the session only redraws the page: a DNS failure after
    Review refuses Apply in the dialog with the check's reason, and the
    reloaded step offers the check again; a readiness problem that appears
    after Review refuses Apply as changed. Nothing starts either time.
    """
    from django.test import Client

    from parishkit.stewardship.accounts.authentication import AuthRuntime
    from parishkit.stewardship.accounts.runtime_models import SystemConfiguration

    from .campaign_builders import change
    from .test_setup_views_postgresql import post

    request, service, campaign = ready_cleanup
    settings.STEWARDSHIP_AUTH_RUNTIME = AuthRuntime(
        service.store, real_limiter, setup_is_complete
    )
    browser = Client(enforce_csrf_checks=True)
    browser.cookies["pk_admin"] = request.session.session_key
    path = reverse("admin:go_live")

    def reviewed():
        """Check, then Review: Apply's fields for the passing state."""
        assert post(browser, path, {"action": "verify"}).status_code == 303
        assert browser.get(path).context["state"] == "passed"
        review = post(browser, path, {"action": "review"})
        assert review.status_code == 200, review.content
        return {"action": "confirm", "preview_token": review.context["start"]["token"]}

    with web_login():
        assert browser.get(path).status_code == 200
        values = reviewed()
        monkeypatch.setattr(go_live_commands, "check_public_origin", lambda *a: False)
        refused = post(browser, path, values)
        assert refused.status_code == 409, refused.content
        assert b'data-go-live-start-refused="origin_unverified"' in refused.content
        assert b"The public web address check failed or timed out" in refused.content
        page = browser.get(path)
        assert page.context["state"] == "unchecked"
        assert page.context["origin_verified"] is False
        monkeypatch.setattr(go_live_commands, "check_public_origin", lambda *a: True)
        values = reviewed()
    # A configuration change after Review: the test email no longer covers
    # the current configuration, a readiness problem.
    configuration = SystemConfiguration.objects.select_related(
        "active_configuration"
    ).get()
    parish = configuration.active_configuration.canonical_document["sections"][
        "parish"
    ][0]
    assert (
        change(
            service.store,
            service.store.active(),
            request.portal_session.principal_id,
            [
                {
                    "operation": "update",
                    "section": "parish",
                    "id": parish["id"],
                    "values": parish["values"] | {"name": "Changed Parish"},
                }
            ],
        ).state
        == "applied"
    )
    with web_login():
        refused = post(browser, path, values)
        assert refused.status_code == 409, refused.content
        assert b'data-go-live-start-refused="changed"' in refused.content
        page = browser.get(path)
        assert page.context["state"] == "not_ready"
        assert "family_test_mail_required" in page.context["preview"].problems
    assert not ProductionTransitionRequest.objects.exists()
    assert not CampaignCredentialState.objects.get(campaign=campaign).go_live_gate


def test_adding_a_user_asks_for_a_test_again_everywhere(
    ready_cleanup, settings, real_limiter, tmp_path
):
    """Home, the setup step and Check judge a test by one rule (#4020).

    An accepted sample completes the step and nothing asks for it. A user
    added afterwards makes all three say that something changed since, with
    the way to send it; a new sample settles all three again.
    """
    from django.test import Client

    from parishkit.stewardship.accounts.authentication import AuthRuntime
    from parishkit.stewardship.accounts.campaign_mail import mail_test_standing

    from .test_leader_emails_postgresql import add_users

    request, service, campaign = ready_cleanup
    settings.STEWARDSHIP_AUTH_RUNTIME = AuthRuntime(
        service.store, real_limiter, setup_is_complete
    )
    browser = Client(enforce_csrf_checks=True)
    browser.cookies["pk_admin"] = request.session.session_key
    words = (
        "People or settings changed, or go-live was stopped, since the test email: "
        "send one again, last of all."
    )
    template = ContentVersion.objects.get(slot="initial")
    sample = reverse("admin:campaign_mail", args=[template.record_id])

    def told():
        """Whether Home, the step and Check ask for the sample again, and
        whether the step is done; each that asks links where it is sent."""
        with web_login():
            home = browser.get(reverse("admin:index"))
            step_page = browser.get(sample)
            check = browser.get(reverse("admin:go_live"))
        pages = [home, step_page, check]
        assert [page.status_code for page in pages] == [200] * 3
        asks = [words in page.content.decode() for page in pages]
        if any(asks):
            assert f'href="{sample}"' in home.content.decode()
            assert f'href="{sample}"' in check.content.decode()
        missing = "family_test_mail_required" in check.context["preview"].problems
        assert missing is asks[2]
        stepper = step_page.context["admin_chrome"]["campaign_wizard"]
        (step,) = [step for step in stepper.steps if step.key == "mail_test"]
        return asks, step.state

    assert told() == ([False] * 3, "done")
    # Were no schedule to send that email, its sample would not count, but
    # nothing changed since it was sent.
    version = template.configuration
    document = copy.deepcopy(version.canonical_document)
    document["sections"]["schedules"] = []
    unscheduled = SimpleNamespace(pk=version.pk, canonical_document=document)
    assert mail_test_standing(version, campaign.pk) == "counts"
    assert mail_test_standing(unscheduled, campaign.pk) == "never"
    add_users(service.store, ("office@example.org", "Office", "staff"))
    assert told() == ([True] * 3, "todo")
    assert send_sample(request, service, campaign, tmp_path)().state == "accepted"
    assert told() == ([False] * 3, "done")


def test_admin_retry_resumes_failed_cleanup_without_recreating_inventory(
    ready_cleanup, monkeypatch
):
    """Exhausted real worker attempts retain their gate and exact manifest."""
    from parishkit.stewardship.campaigns import cleanup_tasks
    from parishkit.stewardship.deployment import ServiceRole
    from parishkit.stewardship.jobs.models import TaskRun
    from parishkit.stewardship.jobs.storage import _status

    from .cleanup_builders import run
    from .task_logins import task_login
    from .taskrun_builders import act

    request, service, campaign = ready_cleanup
    with web_login():
        _, _, token = go_live_commands.verify_preview(request, service, campaign.pk)
        status = go_live_commands.start_cleanup(
            request, service, campaign.pk, preview_token=token, acknowledge=True
        )
    task = _status(TaskRun.objects.get(pk=status.task_id))
    for _ in range(4):
        task = act(task, "claim", lease_seconds=60)
        task = act(task, "retryable_failure")
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_sleep(1.05)")

    def failure(*args, **kwargs):
        """Inject one application batch failure, retaining all real worker fences."""
        raise DatabaseError("synthetic private database failure")

    with monkeypatch.context() as patch:
        patch.setattr(cleanup_tasks, "apply_checkpoint", failure)
        with task_login(ServiceRole.WORKER, exact=True, reconnect=True):
            assert run(status)
    with web_login():
        page = go_live_progress.progress(
            request, service, campaign.pk, status.request_id
        )
        assert page["status"].state == "cleanup_failed"
        assert set(page["controls"]) == {"cancel", "retry"}
        retry_token = page["controls"]["retry"]
        retried = go_live_progress.control(
            request, service, campaign.pk, status.request_id, token=retry_token
        )
        assert retried.state == "cleanup_queued"
        assert (
            go_live_progress.control(
                request, service, campaign.pk, status.request_id, token=retry_token
            )
            == retried
        )
        assert ProductionCleanupManifest.objects.count() == 1
        assert CampaignCredentialState.objects.get(campaign=campaign).go_live_gate
    child = TaskRun.objects.filter(root_id=status.task_id).latest("retry_sequence")
    from dataclasses import replace

    with task_login(ServiceRole.WORKER, exact=True, reconnect=True):
        assert run(replace(retried, task_id=child.pk))
    assert (
        ProductionTransitionRequest.objects.get(pk=status.request_id).state
        == "cleanup_complete"
    )
    assert not FamilySession.objects.exists()


def test_readiness_confirmation_rechecks_actor_expiry_close_and_changed_configuration(
    ready_cleanup, monkeypatch
):
    """Even a real ready preview is only intent, never cached authorization."""
    from time import time
    from uuid import uuid4

    from django.db import transaction

    from parishkit.stewardship.accounts.models import PortalUser
    from parishkit.stewardship.accounts.runtime_models import SystemConfiguration
    from parishkit.stewardship.storage import StaleRecordError

    from .campaign_builders import change

    request, service, campaign = ready_cleanup
    with web_login():
        _, _, token = go_live_commands.verify_preview(request, service, campaign.pk)
    options = {"preview_token": token, "acknowledge": True}
    binding = signing.loads(token, salt=go_live_commands.SALT)
    other = signing.dumps(binding | {"actor": str(uuid4())}, salt=go_live_commands.SALT)
    with web_login(), pytest.raises(PermissionError):
        go_live_commands.start_cleanup(
            request, service, campaign.pk, **(options | {"preview_token": other})
        )
    with monkeypatch.context() as patch:
        patch.setattr(
            signing.TimestampSigner,
            "timestamp",
            lambda self: signing.b62_encode(int(time()) - 301),
        )
        expired = signing.dumps(binding, salt=go_live_commands.SALT)
    with web_login(), pytest.raises(StaleRecordError, match="out of date"):
        go_live_commands.start_cleanup(
            request, service, campaign.pk, **(options | {"preview_token": expired})
        )
    with transaction.atomic():
        PortalUser.objects.filter(pk=request.portal_session.principal_id).update(
            disabled=True, version=F("version") + 1
        )
        with web_login(), pytest.raises(PermissionError):
            go_live_commands.start_cleanup(request, service, campaign.pk, **options)
        transaction.set_rollback(True)  # Isolate revocation; never bypass its guard.
    with (
        campaign_clock(campaign.active_configuration.ends_at),
        web_login(),
        pytest.raises(StaleRecordError),
    ):
        go_live_commands.start_cleanup(request, service, campaign.pk, **options)
    configuration = SystemConfiguration.objects.select_related(
        "active_configuration"
    ).get()
    parish = configuration.active_configuration.canonical_document["sections"][
        "parish"
    ][0]
    assert (
        change(
            service.store,
            service.store.active(),
            request.portal_session.principal_id,
            [
                {
                    "operation": "update",
                    "section": "parish",
                    "id": parish["id"],
                    "values": parish["values"] | {"name": "Changed Parish"},
                }
            ],
        ).state
        == "applied"
    )
    with web_login(), pytest.raises(StaleRecordError):
        go_live_commands.start_cleanup(request, service, campaign.pk, **options)
    assert not ProductionTransitionRequest.objects.exists()
    assert FamilySession.objects.exists()
    assert not CampaignCredentialState.objects.get(campaign=campaign).go_live_gate


def test_concurrent_same_confirmation_creates_one_cleanup_request(ready_cleanup):
    """Independent real web connections serialize one immutable acknowledgement."""
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from django.db import connections
    from django.test import RequestFactory

    from parishkit.stewardship.accounts.admin_session_store import SessionStore

    request, service, campaign = ready_cleanup
    with web_login():
        _, _, token = go_live_commands.verify_preview(request, service, campaign.pk)
        barrier = Barrier(2)

        def confirm():
            """Each request gets its own session object and restricted connection."""
            browser = RequestFactory().post(reverse("admin:go_live"))
            browser.session = SessionStore(session_key=request.session.session_key)
            try:
                barrier.wait(timeout=10)
                return go_live_commands.start_cleanup(
                    browser, service, campaign.pk, preview_token=token, acknowledge=True
                )
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as executor:
            first, second = [
                future.result(timeout=30)
                for future in (executor.submit(confirm), executor.submit(confirm))
            ]
        assert first == second
        assert ProductionTransitionRequest.objects.count() == 1
        assert ProductionCleanupManifest.objects.count() == 1


def test_web_cancellation_waits_for_running_worker_safe_boundary(ready_cleanup):
    """Admin intent does not cancel another service's active ownership claim."""
    from uuid import uuid4

    from parishkit.stewardship.campaigns.cleanup_tasks import TASK_TYPE, cleanup_handler
    from parishkit.stewardship.deployment import ServiceRole
    from parishkit.stewardship.jobs.dispatch import claim_hint
    from parishkit.stewardship.jobs.lifetime import maintain_execution
    from parishkit.stewardship.jobs.models import TaskRun
    from parishkit.stewardship.jobs.queues import WorkQueue

    from .task_logins import task_login

    request, service, campaign = ready_cleanup
    with web_login():
        _, _, token = go_live_commands.verify_preview(request, service, campaign.pk)
        status = go_live_commands.start_cleanup(
            request, service, campaign.pk, preview_token=token, acknowledge=True
        )
    with task_login(ServiceRole.WORKER, exact=True):
        execution = claim_hint(
            status.task_id,
            queue=WorkQueue.GENERAL,
            worker_id=uuid4(),
            handlers={TASK_TYPE: cleanup_handler()},
        )
    assert execution is not None
    with web_login():
        page = go_live_progress.progress(
            request, service, campaign.pk, status.request_id
        )
        pending = go_live_progress.control(
            request,
            service,
            campaign.pk,
            status.request_id,
            token=page["controls"]["cancel"],
        )
        assert pending.state == "cleanup_queued"
        assert TaskRun.objects.get(pk=status.task_id).state == "running"
        assert CampaignCredentialState.objects.get(campaign=campaign).go_live_gate
        assert go_live_progress.progress(
            request, service, campaign.pk, status.request_id
        )["cancelling"]
    with (
        task_login(ServiceRole.WORKER, exact=True, reconnect=True),
        maintain_execution(execution),
    ):
        execution.handler.execute(execution)
    with web_login():
        page = go_live_progress.progress(
            request, service, campaign.pk, status.request_id
        )
        assert page["status"].state == "cancelled"
        assert not CampaignCredentialState.objects.get(campaign=campaign).go_live_gate
    assert FamilySession.objects.exists()  # No batch had committed.


def test_cancel_control_survives_committed_worker_progress(ready_cleanup):
    """A displayed stop intent still works after actual deletion advances versions."""
    from uuid import uuid4

    from parishkit.stewardship.campaigns import cleanup_tasks
    from parishkit.stewardship.campaigns.cleanup_batches import apply_checkpoint
    from parishkit.stewardship.campaigns.production_states import ProductionAction
    from parishkit.stewardship.deployment import ServiceRole
    from parishkit.stewardship.jobs.dispatch import claim_hint
    from parishkit.stewardship.jobs.lifetime import maintain_execution
    from parishkit.stewardship.jobs.queues import WorkQueue

    from .task_logins import task_login

    request, service, campaign = ready_cleanup
    with web_login():
        _, _, token = go_live_commands.verify_preview(request, service, campaign.pk)
        status = go_live_commands.start_cleanup(
            request, service, campaign.pk, preview_token=token, acknowledge=True
        )
        page = go_live_progress.progress(
            request, service, campaign.pk, status.request_id
        )
    with task_login(ServiceRole.WORKER, exact=True, reconnect=True):
        execution = claim_hint(
            status.task_id,
            queue=WorkQueue.GENERAL,
            worker_id=uuid4(),
            handlers={cleanup_tasks.TASK_TYPE: cleanup_tasks.cleanup_handler()},
        )
        with maintain_execution(execution):
            with execution.effect():
                row = ProductionTransitionRequest.objects.get(pk=status.request_id)
                cleanup_tasks._change(execution, row, ProductionAction.START)
            with execution.effect():
                advanced = apply_checkpoint(status.request_id, execution.claim)
        assert advanced.version > page["status"].version
        assert advanced.processed_count > 0
    with web_login():
        pending = go_live_progress.control(
            request,
            service,
            campaign.pk,
            status.request_id,
            token=page["controls"]["cancel"],
        )
        assert pending.state == "cleanup_running"
        assert CampaignCredentialState.objects.get(campaign=campaign).go_live_gate
        assert (
            go_live_progress.control(
                request,
                service,
                campaign.pk,
                status.request_id,
                token=page["controls"]["cancel"],
            )
            == pending
        )
    assert (
        ProductionTransitionRequest.objects.get(pk=status.request_id).processed_count
        == advanced.processed_count
    )  # Cancellation cannot rewind the committed deletion checkpoint.


def test_chosen_family_test_blocks_cleanup_until_settled_then_is_deleted(
    ready_cleanup,
):
    """A real Family test is Testing mail: unresolved it blocks, settled it is cleaned.

    The ticket outlives cleanup with no Family link; the message and the
    Family's Testing credential do not.
    """
    from django.core import signing

    from parishkit.stewardship.accounts import campaign_family_test as intake
    from parishkit.stewardship.accounts.runtime_models import SystemConfiguration
    from parishkit.stewardship.campaigns.credential_keys import (
        initialize_key_inventories,
    )
    from parishkit.stewardship.deployment import ServiceRole
    from parishkit.stewardship.family_delivery import FamilyDeliveryResult
    from parishkit.stewardship.family_delivery import FamilyDeliveryStatus as Status
    from parishkit.stewardship.jobs.family_mail_dispatch import (
        begin_submission,
        finish_submission,
    )
    from parishkit.stewardship.jobs.family_mail_models import FamilyMailTest
    from parishkit.stewardship.jobs.outbox_models import OutboxMessage

    from .cleanup_builders import run
    from .family_mail_builders import claim
    from .task_logins import task_login
    from .test_family_mail_test_postgresql import ORIGIN, prepare_tests

    request, service, campaign = ready_cleanup
    template = ContentVersion.objects.get(slot="initial")
    family = FamilyCampaign.objects.filter(
        campaign=campaign, portal_eligible=True, email_deliverable=True
    ).order_by("family_duid")[0]
    with web_login():
        preview = intake.prepare(
            request, service, campaign.pk, template.record_id, (family.family_duid,)
        )
        assert preview.epoch_id is not None
        tickets = intake.request_tests(
            request,
            service,
            campaign.pk,
            template.record_id,
            preview_token=signing.dumps(preview.binding(), salt=intake.SALT),
        )
    assert len(tickets) == 1
    rings = keys()
    initialize_key_inventories(rings.private)
    harness = type("Harness", (), {"rings": rings})()
    (message,) = prepare_tests(harness)
    session = FamilySession.objects.get(family=family)
    with web_login():
        inputs, verified, token = go_live_commands.verify_preview(
            request, service, campaign.pk
        )
    assert "testing_delivery_unresolved" in inputs.problems and not token
    with task_login(ServiceRole.MAIL_DISPATCH, exact=True):
        execution = claim(message)
        mail, *_ = begin_submission(
            message.pk, execution.claim, private=rings.private, public_origin=ORIGIN
        )
        assert mail.recipients == (SystemConfiguration.objects.get().testing_recipient,)
        finish_submission(
            message.pk, execution.claim, FamilyDeliveryResult(Status.ACCEPTED, 1)
        )
    with web_login():
        inputs, verified, token = go_live_commands.verify_preview(
            request, service, campaign.pk
        )
        assert not inputs.problems, inputs.problems
        status = go_live_commands.start_cleanup(
            request, service, campaign.pk, preview_token=token, acknowledge=True
        )
    with task_login(ServiceRole.WORKER, exact=True, reconnect=True):
        assert run(status)
    assert not OutboxMessage.objects.filter(pk=message.pk).exists()
    assert not FamilySession.objects.filter(pk=session.pk).exists()
    ticket = FamilyMailTest.objects.get(pk=tickets[0].pk)
    assert ticket.state == "prepared" and ticket.family_id is None
    assert ticket.outbox_id == message.pk
    assert not FamilyMailTest.objects.filter(family_id__isnull=False).exists()


def test_stop_go_live_blames_no_change_and_no_missing_family(
    ready_cleanup, settings, real_limiter
):
    """After Stop go-live, its deletion having taken the Family's test (#4186).

    An older sample is the newest test kept, though nothing changed since the
    Family's: Home, the setup step and Check name the stop beside a change, and the
    list does not say that the tested Family isn't in ParishSoft. While go-live runs,
    the test's page says so, and opening it changes nothing.
    """
    from django.test import Client

    from parishkit.stewardship.accounts.authentication import AuthRuntime
    from parishkit.stewardship.accounts.campaign_wizard import TEST_CHANGED
    from parishkit.stewardship.accounts.runtime_models import SystemConfiguration
    from parishkit.stewardship.deployment import ServiceRole

    from .cleanup_builders import run
    from .task_logins import task_login
    from .test_family_mail_test_postgresql import send_family_test
    from .test_leader_emails_postgresql import add_users

    request, service, campaign = ready_cleanup
    settings.STEWARDSHIP_AUTH_RUNTIME = AuthRuntime(
        service.store, real_limiter, setup_is_complete
    )
    browser = Client(enforce_csrf_checks=True, headers={"accept": "text/html"})
    browser.cookies["pk_admin"] = request.session.session_key
    # The setup's own sample counts no more once a user is added.
    add_users(service.store, ("office@example.org", "Office", "staff"))
    send_family_test(request, service, campaign.pk, keys())
    applied = SystemConfiguration.objects.get().active_configuration
    template = ContentVersion.objects.get(slot="initial", configuration=applied)
    tested = reverse("admin:campaign_mail", args=[template.record_id])
    with web_login():
        inputs, _, token = go_live_commands.verify_preview(
            request, service, campaign.pk
        )
        assert not inputs.problems, inputs.problems
        status = go_live_commands.start_cleanup(
            request, service, campaign.pk, preview_token=token, acknowledge=True
        )
        started = CampaignCredentialState.objects.filter(campaign=campaign).values()[0]
        refused = browser.get(tested)
    assert refused.status_code == 409
    words = refused.content.decode()
    assert "Go-live is in progress, so no test email can be sent." in words
    assert "This information changed" not in words
    assert (
        started
        == (CampaignCredentialState.objects.filter(campaign=campaign).values()[0])
    )
    with task_login(ServiceRole.WORKER, exact=True, reconnect=True):
        assert run(status)
    with web_login():
        preview = go_live_progress.progress(
            request, service, campaign.pk, status.request_id
        )
        go_live_progress.control(
            request,
            service,
            campaign.pk,
            status.request_id,
            token=preview["controls"]["cancel"],
        )
        pages = [
            browser.get(path)
            for path in (reverse("admin:index"), tested, reverse("admin:go_live"))
        ]
    assert SystemConfiguration.objects.get().active_configuration_id == applied.pk
    assert [page.status_code for page in pages] == [200] * 3
    assert [str(TEST_CHANGED) in page.content.decode() for page in pages] == [True] * 3
    listed = pages[1].content.decode().replace("&#x27;", "'")
    assert "A Family's test" in listed and "Removed by Testing cleanup" in listed
    assert "Not in ParishSoft" not in listed


def test_a_sample_still_counts_after_stop_go_live(ready_cleanup):
    """The deletion takes no sample, so after a finished one and Stop go-live, with
    nothing changed, the setup's sample still counts and Check asks for none (#4186).
    """
    from parishkit.stewardship.accounts.campaign_mail import mail_test_standing
    from parishkit.stewardship.accounts.runtime_models import SystemConfiguration
    from parishkit.stewardship.deployment import ServiceRole

    from .cleanup_builders import run
    from .task_logins import task_login

    request, service, campaign = ready_cleanup
    with web_login():
        _, _, token = go_live_commands.verify_preview(request, service, campaign.pk)
        status = go_live_commands.start_cleanup(
            request, service, campaign.pk, preview_token=token, acknowledge=True
        )
    with task_login(ServiceRole.WORKER, exact=True, reconnect=True):
        assert run(status)
    with web_login():
        preview = go_live_progress.progress(
            request, service, campaign.pk, status.request_id
        )
        go_live_progress.control(
            request,
            service,
            campaign.pk,
            status.request_id,
            token=preview["controls"]["cancel"],
        )
        inputs, _, _ = go_live_commands.verify_preview(request, service, campaign.pk)
    assert not CampaignCredentialState.objects.get(campaign=campaign).go_live_gate
    applied = SystemConfiguration.objects.get().active_configuration
    assert mail_test_standing(applied, campaign.pk) == "counts"
    assert "family_test_mail_required" not in inputs.problems


def test_an_old_sign_in_starts_cleanup_and_records_it(
    ready_cleanup, settings, real_limiter
):
    """A sign-in older than five minutes starts go-live from Check (#1547).

    Start go-live's review and Apply ask for no recent sign-in; the same
    Apply posted again returns the one request it started, which records the
    session's Google sign-in instant.
    """
    from django.test import Client

    from parishkit.stewardship.accounts.authentication import AuthRuntime
    from parishkit.stewardship.accounts.models import PortalSession

    from .auth_builders import stale_sign_in
    from .test_setup_views_postgresql import post

    request, service, campaign = ready_cleanup
    settings.STEWARDSHIP_AUTH_RUNTIME = AuthRuntime(
        service.store, real_limiter, setup_is_complete
    )
    browser = Client(enforce_csrf_checks=True)
    browser.cookies["pk_admin"] = request.session.session_key
    path = reverse("admin:go_live")
    stale_sign_in()
    with web_login():
        assert browser.get(path).status_code == 200
        assert post(browser, path, {"action": "verify"}).status_code == 303
        review = post(browser, path, {"action": "review"})
        assert review.status_code == 200
        assert b"step-up" not in review.content
        token = review.context["start"]["token"]
        values = {"action": "confirm", "preview_token": token}
        assert post(browser, path, values).status_code == 303
        # The same Apply posted again returns the one request it started.
        assert post(browser, path, values).status_code == 303
    started = ProductionTransitionRequest.objects.get()
    assert (
        started.reauthenticated_at
        == PortalSession.objects.get(pk=request.portal_session.pk).authenticated_at
    )


def test_a_refused_attempt_start_rolls_back_start_go_live_entirely(
    ready_cleanup, monkeypatch
):
    """Start go-live begins attempt 1 in the transaction that starts cleanup.

    When the attempt's refresh admission refuses at Apply (the Administrator
    is no longer the one signed in, rechecked under the refresh's lock),
    nothing of Start remains: no request, no go-live gate, no cleanup task
    and no refresh. Start then succeeds once the admission passes.
    """
    from parishkit.stewardship.campaigns.cleanup_tasks import TASK_TYPE as CLEANUP
    from parishkit.stewardship.jobs.models import TaskRun
    from parishkit.stewardship.source.refresh_models import SourceRefreshCommand

    request, service, campaign = ready_cleanup
    real = go_live_commands.begin_attempt
    refreshes = SourceRefreshCommand.objects.count()

    def refused(row, **values):
        """The real attempt start, with an admission that refuses."""
        return real(row, **values | {"authorize": lambda scope: False})

    with monkeypatch.context() as patch:
        patch.setattr(go_live_commands, "begin_attempt", refused)
        with web_login():
            _, _, token = go_live_commands.verify_preview(request, service, campaign.pk)
            with pytest.raises(PermissionError):
                go_live_commands.start_cleanup(
                    request,
                    service,
                    campaign.pk,
                    preview_token=token,
                    acknowledge=True,
                    attempt=True,
                )
    assert not ProductionTransitionRequest.objects.exists()
    assert not CampaignCredentialState.objects.get(campaign=campaign).go_live_gate
    assert not TaskRun.objects.filter(task_type=CLEANUP).exists()
    assert SourceRefreshCommand.objects.count() == refreshes
    with web_login():
        _, _, token = go_live_commands.verify_preview(request, service, campaign.pk)
        go_live_commands.start_cleanup(
            request,
            service,
            campaign.pk,
            preview_token=token,
            acknowledge=True,
            attempt=True,
        )
    (transition,) = ProductionTransitionRequest.objects.all()
    assert len(attempts(transition)) == 1
    assert CampaignCredentialState.objects.get(campaign=campaign).go_live_gate


def _stale_source(monkeypatch):
    """Make the current full refresh older than ``source_stale_seconds``.

    The policy allows no window under 60 seconds, so readiness sees a
    zero-second window instead: every full refresh is then merely stale.
    """
    from types import SimpleNamespace

    monkeypatch.setattr(
        "parishkit.stewardship.source.readiness.configured_policy",
        lambda: SimpleNamespace(source_stale_seconds=0),
    )


def test_start_go_live_waives_a_merely_stale_full_refresh(
    ready_cleanup, settings, real_limiter, monkeypatch
):
    """A stale full refresh neither blocks Check nor Start's Apply (#1812).

    Start queues the go-live's own full refresh with attempt 1, so Check
    offers Start go-live and Apply starts the request, attempt 1 and its
    refresh. The refresh's age is not in the inputs digest, so a refresh
    turning stale while Check is open needs no new check.
    """
    from django.test import Client

    from parishkit.stewardship.accounts.authentication import AuthRuntime
    from parishkit.stewardship.source.refresh_models import SourceRefreshCommand

    from .test_setup_views_postgresql import post

    request, service, campaign = ready_cleanup
    settings.STEWARDSHIP_AUTH_RUNTIME = AuthRuntime(
        service.store, real_limiter, setup_is_complete
    )
    browser = Client(enforce_csrf_checks=True)
    browser.cookies["pk_admin"] = request.session.session_key
    path = reverse("admin:go_live")
    refreshes = SourceRefreshCommand.objects.count()
    with web_login():
        fresh, _, _ = go_live_commands.verify_preview(request, service, campaign.pk)
        assert fresh.source.reason == "ready"
        assert browser.get(path).status_code == 200
        assert post(browser, path, {"action": "verify"}).status_code == 303
    _stale_source(monkeypatch)
    with web_login():
        stale, verified, token = go_live_commands.verify_preview(
            request, service, campaign.pk
        )
        assert stale.source.reason == "full_refresh_stale"
        assert not stale.problems, stale.problems
        assert verified and token
        assert stale.digest == fresh.digest
        # The check kept before the refresh turned stale still counts.
        check = browser.get(path)
        assert check.status_code == 200
        assert check.context["state"] == "passed"
        review = post(browser, path, {"action": "review"})
        assert review.status_code == 200
        values = {
            "action": "confirm",
            "preview_token": review.context["start"]["token"],
        }
        assert post(browser, path, values).status_code == 303
    (transition,) = ProductionTransitionRequest.objects.all()
    assert len(attempts(transition)) == 1
    assert SourceRefreshCommand.objects.count() == refreshes + 1
    assert CampaignCredentialState.objects.get(campaign=campaign).go_live_gate


def test_a_stale_full_refresh_still_refuses_cleanup_without_an_attempt(
    ready_cleanup, monkeypatch
):
    """Only Start go-live's own refresh replaces the freshness rule (#1812).

    Cleanup started without an attempt (the local seeding tool) queues no
    refresh, so a stale full refresh still refuses it, changing nothing.
    """
    from parishkit.stewardship.storage import StaleRecordError

    request, service, campaign = ready_cleanup
    _stale_source(monkeypatch)
    with web_login():
        _, _, token = go_live_commands.verify_preview(request, service, campaign.pk)
        with pytest.raises(StaleRecordError, match="expired during preview"):
            go_live_commands.start_cleanup(
                request, service, campaign.pk, preview_token=token, acknowledge=True
            )
    assert not ProductionTransitionRequest.objects.exists()
    assert not CampaignCredentialState.objects.get(campaign=campaign).go_live_gate


@pytest.mark.parametrize(
    "reason", ["full_refresh_required", "source_scope_changed", "tenant_unavailable"]
)
def test_a_missing_refresh_or_scope_change_still_refuses_start(
    ready_cleanup, monkeypatch, reason
):
    """Only a merely stale refresh is waived: these still block (#1812).

    Check lists the problem and offers no Start, and an Apply prepared
    before the source changed is refused, changing nothing.
    """
    from dataclasses import replace

    from parishkit.stewardship.accounts import go_live_inputs
    from parishkit.stewardship.source.refresh_models import SourceRefreshCommand
    from parishkit.stewardship.storage import StaleRecordError

    request, service, campaign = ready_cleanup
    refreshes = SourceRefreshCommand.objects.count()
    with web_login():
        _, _, token = go_live_commands.verify_preview(request, service, campaign.pk)
    real = go_live_inputs.source_readiness
    monkeypatch.setattr(
        go_live_inputs,
        "source_readiness",
        lambda scope: replace(real(scope), reason=reason),
    )
    with web_login():
        inputs, _, refused = go_live_commands.verify_preview(
            request, service, campaign.pk
        )
        assert reason in inputs.problems
        assert refused is None
        with pytest.raises(StaleRecordError, match="Review current readiness"):
            go_live_commands.start_cleanup(
                request,
                service,
                campaign.pk,
                preview_token=token,
                acknowledge=True,
                attempt=True,
            )
    assert not ProductionTransitionRequest.objects.exists()
    assert not CampaignCredentialState.objects.get(campaign=campaign).go_live_gate
    assert SourceRefreshCommand.objects.count() == refreshes
