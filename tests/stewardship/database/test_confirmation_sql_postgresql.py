"""Restricted SQL and competing connections enforce the final confirmation boundary."""

# ruff: noqa: F811 -- imported fixture dependencies are injected by pytest name.

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from queue import Queue
from uuid import uuid4

import pytest
from django.core import signing
from django.db import DatabaseError, connection
from django.db.models import F
from django.test import RequestFactory
from django.urls import reverse

from parishkit.stewardship.accounts.admin_session_store import SessionStore
from parishkit.stewardship.accounts.confirmation_commands import (
    SALT,
    confirm,
    verify_preview,
)
from parishkit.stewardship.accounts.installation_lock import (
    ConfigurationBusy,
    installation_lock,
)
from parishkit.stewardship.accounts.sessions import database_now, issue_admin
from parishkit.stewardship.campaigns.confirmation_models import ProductionConfirmation
from parishkit.stewardship.campaigns.credential_models import (
    CampaignCredentialState,
    FamilyAccessToken,
    FamilyAccessTokenGeneration,
    FamilyCampaign,
    RehearsalCredential,
    RehearsalEpoch,
)
from parishkit.stewardship.campaigns.runtime import campaign_transaction
from parishkit.stewardship.campaigns.work_locks import work_transaction
from parishkit.stewardship.responses.models import FamilyFormBaseline, Submission
from parishkit.stewardship.storage import StaleRecordError

from .auth_builders import unguarded
from .test_activation_sql_races_postgresql import wait_for_work_lock
from .test_confirmation_readiness_postgresql import (  # noqa: F401
    bootstrapped,
    config_role,
    prepare,
    ready_cleanup,
    ready_links,
    setup_service,
)
from .test_setup_mail_views_postgresql import web_login

pytestmark = pytest.mark.django_db(transaction=True)


def fresh(arguments):
    """Use the actual session issuer, then obtain current signed preview evidence."""
    login, service = arguments[:2]
    issue_admin(
        login,
        login.portal_session.principal_id,
        store=service.store,
        authenticated_at=database_now(),
    )
    return verify_preview(*arguments)


def confirmation_values(transition, login, preview, token):
    """The confirmation row the owner would insert for ``preview``, as sent."""
    state = preview.readiness
    return dict(
        request_id=transition.pk,
        activation_id=uuid4(),
        generation_id=state.generation_id,
        request_key=uuid4(),
        session_id=login.portal_session.pk,
        actor_id=login.portal_session.principal_id,
        correlation_id=uuid4(),
        authenticated_at=login.portal_session.authenticated_at,
        expires_at=preview.expires_at,
        preview_at=state.observed_at,
        preview_counts=signing.loads(token, salt=SALT)["counts"],
        readiness_digest=state.digest,
        impact_revision=state.impact_revision,
        target_state=state.target_state,
        expected_request_version=state.transition.version,
        expected_campaign_version=state.campaign.version,
        expected_runtime_version=state.campaign.systemconfiguration_set.get().version,
    )


def test_sql_refuses_links_short_of_the_population_or_leftover_testing_data(
    ready_links,
):
    """The guard's own checks (#205): the active link set, and cleaned data.

    Each change is a superuser's, outside every guard, and put back: another
    or a pending generation, an older credential epoch, a Family without its
    link, a dirty population; then each kind of Testing record cleanup must
    have deleted. Nothing is confirmed until every one is put back.
    """
    transition, arguments = prepare(ready_links)
    login, campaign = arguments[0], transition.campaign
    with web_login():
        preview, _, token = fresh(arguments)
        values = confirmation_values(transition, login, preview, token)
    generation = FamilyAccessTokenGeneration.objects.get(pk=arguments[-1])
    family = FamilyCampaign.objects.filter(campaign=campaign).first()
    link = FamilyAccessToken.objects.filter(
        generation=generation, destroyed_at__isnull=True, family__portal_eligible=True
    ).first()
    epoch = RehearsalEpoch(
        campaign=campaign, state="invalidated", invalidated_at=database_now()
    )
    with unguarded():
        RehearsalEpoch.objects.bulk_create([epoch])
    described = dict(form_schema="synthetic", source_id=uuid4())
    baseline = FamilyFormBaseline(
        **described,
        family=family,
        family_session_id=uuid4(),
        mode="test",
        rehearsal_epoch_id=epoch.pk,
        configuration_id=uuid4(),
        projection_version="synthetic",
        projection_digest="a" * 64,
        definition_digest="b" * 64,
        expires_at=database_now() + timedelta(hours=1),
    )
    submission = Submission(
        family=family,
        campaign=campaign,
        campaign_sequence=1,
        baseline_id=uuid4(),
        reviewed_source_id=uuid4(),
        validation_source_id=uuid4(),
        configuration_id=uuid4(),
        mode="test",
        rehearsal_epoch_id=epoch.pk,
        family_version=1,
        submitted_at=database_now(),
        submitted_on=database_now().date(),
        form_schema="synthetic",
        answers={},
    )
    credential = RehearsalCredential(
        epoch=epoch,
        family=family,
        code_ciphertext="synthetic",
        token_ciphertext="synthetic",
        token_digest="c" * 64,
    )

    def replaced(row, **changes):
        """Change ``row`` now; the returned function puts it back."""
        rows = type(row).objects.filter(pk=row.pk)
        (before,) = rows.values(*changes)
        rows.update(**changes)
        return lambda: rows.update(**before)

    def added(row):
        """Insert ``row`` now; the returned function deletes it."""
        type(row).objects.bulk_create([row])
        return lambda: type(row).objects.filter(pk=row.pk)._raw_delete("default")

    credentials = CampaignCredentialState.objects.get(campaign=campaign)
    destroyed = dict(ciphertext=None, digest=None, destroyed_at=database_now())
    changed, leftover = "inputs changed", "requires rehearsal cleanup"
    cases = (
        (changed, replaced, generation, {"state": "ready"}),
        (changed, replaced, generation, {"credential_epoch": uuid4()}),
        (changed, replaced, link, destroyed),
        (changed, replaced, credentials, {"population_dirty": True}),
        (leftover, replaced, credentials, {"rehearsal_epoch": epoch.pk}),
        (leftover, added, credential, {}),
        (leftover, added, baseline, {}),
        (leftover, added, submission, {}),
    )
    for message, change, row, changes in cases:
        with unguarded():
            put_back = change(row, **changes)
        with (
            web_login(),
            pytest.raises(DatabaseError, match=message) as failure,
            campaign_transaction(campaign.pk, correlation_id=uuid4()),
        ):
            ProductionConfirmation.objects.create(**values)
        assert failure.value.__cause__.sqlstate == "23514"
        with unguarded():
            put_back()
    assert not ProductionConfirmation.objects.exists()
    with web_login(), campaign_transaction(campaign.pk, correlation_id=uuid4()):
        ProductionConfirmation.objects.create(**values)


def test_sql_cannot_borrow_session_scope_versions_or_unordered_activation(ready_links):
    """Even direct INSERT with web grants must pass the independent SQL boundary."""
    transition, arguments = prepare(ready_links)
    login = arguments[0]
    with web_login():
        preview, _, token = fresh(arguments)
        state = preview.readiness
        bound = signing.loads(token, salt=SALT)
        values = confirmation_values(transition, login, preview, token)
        with pytest.raises(DatabaseError) as failure:
            ProductionConfirmation.objects.create(**values)
        assert failure.value.__cause__.sqlstate == "42501"
        for patch in (
            {"actor_id": uuid4()},
            {"session_id": uuid4()},
            {"authenticated_at": values["authenticated_at"] - timedelta(minutes=6)},
            {"expected_request_version": values["expected_request_version"] + 1},
            {"expected_campaign_version": values["expected_campaign_version"] + 1},
            {"expected_runtime_version": values["expected_runtime_version"] + 1},
            {"impact_revision": state.impact_revision + 1},
            {"generation_id": uuid4()},
            {"preparation_id": uuid4()},
            {"expires_at": state.observed_at},
            {"preview_counts": bound["counts"] | {"unknown": 1}},
            {
                "target_state": "active"
                if state.target_state == "scheduled"
                else "scheduled"
            },
        ):
            with (
                pytest.raises(DatabaseError) as failure,
                campaign_transaction(state.campaign.pk, correlation_id=uuid4()),
            ):
                ProductionConfirmation.objects.create(**(values | patch))
            assert failure.value.__cause__.sqlstate in {"42501", "23514"}, patch
    assert not ProductionConfirmation.objects.exists()


def test_waiting_confirmation_rechecks_changed_impact_and_busy_http_is_retryable(
    ready_links,
):
    """Prove an actual lock wait, then reject the newly committed eligibility change."""
    _, arguments = prepare(ready_links)
    login, service = arguments[:2]
    with web_login():
        _, _, token = fresh(arguments)
    path = reverse("admin:go_live_confirm")
    started = Queue()

    def competing():
        """Use a separate web connection and cookie, never shared request state."""
        connection.close()
        try:
            with connection.cursor() as cursor:
                cursor.execute("SET SESSION AUTHORIZATION pk_stewardship_web")
                cursor.execute("SET statement_timeout='5s'")
                cursor.execute("SELECT pg_backend_pid()")
                started.put(cursor.fetchone()[0])
            request = RequestFactory().post(path)
            request.session = SessionStore(login.session.session_key)
            try:
                confirm(
                    request, service, *arguments[2:], token=token, typed="Production"
                )
            except StaleRecordError:
                return "stale"
            return "committed"
        finally:
            connection.close()

    with web_login(), ThreadPoolExecutor(max_workers=1) as pool:
        with connection.cursor() as cursor:
            cursor.execute("RESET SESSION AUTHORIZATION")
        with work_transaction():
            FamilyCampaign.objects.update(
                email_deliverable=False, version=F("version") + 1
            )
            result = pool.submit(competing)
            wait_for_work_lock(started.get(timeout=3))
        assert result.result(timeout=5) == "stale"
    assert not ProductionConfirmation.objects.exists()
    # Nonblocking installer admission is a recoverable refusal (the Confirm
    # Production dialog answers it with a 409; test_go_live_confirm), never
    # a confirmation made around another installer.
    with installation_lock(), ThreadPoolExecutor(max_workers=1) as pool:

        def submit():
            """Own the database handle solely within this competing thread."""
            connection.close()
            try:
                with web_login():
                    request = RequestFactory().post(path)
                    request.session = SessionStore(login.session.session_key)
                    confirm(
                        request,
                        service,
                        *arguments[2:],
                        token=token,
                        typed="Production",
                    )
            except ConfigurationBusy:
                return "busy"
            finally:
                connection.close()
            return "committed"

        assert pool.submit(submit).result(timeout=5) == "busy"
    assert not ProductionConfirmation.objects.exists()
