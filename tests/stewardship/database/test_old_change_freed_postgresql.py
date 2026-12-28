"""A settings change that a release before #4091 left half applied (#4098).

That release recorded ``yaml_activated`` before it began the activation. Once
the settings file is right again, such a change is finished like any other; one
that can no longer be applied is failed with its reason, by the installer alone
(migration 0291), so that it no longer holds up every later change.
"""

from uuid import uuid4

import pytest
from django.db import (
    DatabaseError,
    IntegrityError,
    OperationalError,
    connection,
    transaction,
)

from parishkit.stewardship.accounts import configuration_installation as installer
from parishkit.stewardship.accounts.configuration_installation import (
    DatabaseMaterializer,
    coherent_configuration,
    install_request,
)
from parishkit.stewardship.accounts.configuration_requests import _status
from parishkit.stewardship.accounts.operator_recovery import recover_admin
from parishkit.stewardship.accounts.request_models import (
    ConfigurationChangeRequest,
    ConfigurationRequestCheckpoint,
)
from parishkit.stewardship.campaigns.lifecycle import Action
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.family_delivery import FamilyDeliveryStatus as Status
from parishkit.stewardship.runtime_process import next_configuration_request

from ..test_request_patch import parish_patch
from .auth_builders import signed_in
from .campaign_builders import (
    admit_test_work,
    campaign_clock,
    command,
    draft_campaign,
    end_request,
)
from .earlier_guards import FILES, definition_before
from .task_logins import task_login
from .test_activation_postgresql import (
    Killed,
    initialized,  # noqa: F401
    install,
    refusing_activations,
    stage,
)
from .test_bootstrap_postgresql import bootstrapped  # noqa: F401
from .test_change_waits_postgresql import recorded
from .test_change_waits_postgresql import status as change_status
from .test_family_auth_postgresql import family_service  # noqa: F401
from .test_family_mail_preparation_postgresql import family_mail  # noqa: F401
from .test_outbox_boundaries_postgresql import sealed_inputs  # noqa: F401
from .test_recovery_postgresql import arguments
from .test_setup_configuration_postgresql import selected as setup_selected
from .test_setup_staging_postgresql import setup_service  # noqa: F401
from .test_text_change_during_send_postgresql import (
    left_behind,
    prepare_first,
    sending,  # noqa: F401
)

pytestmark = pytest.mark.django_db(transaction=True)

GUARD = "stewardship_request_checkpoint_v2"
REFUSED = "Invalid configuration installer transition"


def as_installer(*args, **kwargs):
    """One pass of ``install_request`` as the installer's exact login."""
    with task_login(ServiceRole.CONFIG_INSTALLER, exact=True):
        return install_request(*args, correlation_id=uuid4(), **kwargs)


def outcome(request_id):
    """The newest checkpoint's state and failure code."""
    found = _status(ConfigurationChangeRequest.objects.get(pk=request_id))
    return found.state, found.failure_code


def left(store, run, **request):
    """Leave ``run``'s request as the older release did when its activation was
    refused: the file switched, and ``yaml_activated`` recorded on its own."""
    record = DatabaseMaterializer._record

    def as_before(self, state, failure_code):
        """That release committed the state before it began the activation."""
        if state == "yaml_activated":
            raise Killed
        record(self, state, failure_code)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(DatabaseMaterializer, "_record", as_before)
        with pytest.raises(Killed):
            run()
    row = ConfigurationChangeRequest.objects.get(**request)
    materializer = DatabaseMaterializer(
        store, actor_id=row.actor_id, correlation_id=uuid4(), request=row
    )
    with materializer.lock():
        materializer.checkpoint("yaml_activated")
    assert store.active().version_id == row.candidate_version_id
    return row


def fail(row, code):
    """Record ``row`` failed directly, as whichever login is connected."""
    with transaction.atomic():
        latest = _status(row)
        ConfigurationRequestCheckpoint.objects.create(
            request=row,
            sequence=latest.sequence + 1,
            state="failed",
            failure_code=code,
            actor_id=row.actor_id,
            correlation_id=uuid4(),
        )


def test_a_change_whose_base_has_changed_lets_the_next_one_through(
    sending,  # noqa: F811
    monkeypatch,
):
    """The whole way: the older release's change stopped the site during a send,
    and this release put the file back. While the email's result is unknown, the
    operator restores an Administrator, which changes the base."""
    prepare_first(sending, monkeypatch)
    sending.finish(Status.UNKNOWN)
    left_behind(sending)
    with pytest.raises(DatabaseError, match="In-flight schedule work"):
        as_installer(sending.store, request_id=sending.request_id)
    sending.goes_on()
    assert sending.state() == "yaml_activated"
    assert recover_admin(sending.store, **arguments()).state == "applied"
    now = sending.store.active()

    browser, _ = signed_in()
    later = recorded(sending.store, parish_patch(now, name="Later"))
    assert next_configuration_request() == sending.request_id
    as_installer(sending.store, request_id=sending.request_id)
    assert outcome(sending.request_id) == ("failed", "stale_base")
    assert sending.store.active() == now and coherent_configuration(sending.store)
    assert "The settings changed after you reviewed this change" in change_status(
        browser, sending.request_id
    )
    assert next_configuration_request() == later
    assert as_installer(sending.store, request_id=later).state == "applied"


def test_a_change_that_no_longer_passes_its_checks_is_failed(tmp_path):
    """A live campaign's new end date. A deadlock stopped this release's first
    pass, which put the file back, and the campaign ended before the next one.
    (A refusal by the database would have been journaled, and failed at once.)"""
    store, campaign, actor = draft_campaign(tmp_path)
    before = store.active()
    with campaign_clock(campaign.active_configuration.starts_at):
        command(campaign, actor, Action.ACTIVATE)
        request, _ = end_request(store, campaign, actor, "edit_end")

        def run():
            """One pass, with the change's own admission."""
            return install_request(
                store,
                request_id=request.request_id,
                correlation_id=uuid4(),
                admit_campaign=admit_test_work,
            )

        left(store, run, pk=request.request_id)

        def deadlock(*args):
            """An error that says nothing about the change, so none is recorded."""
            raise OperationalError("synthetic deadlock")

        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(DatabaseMaterializer, "_apply", deadlock)
            with pytest.raises(OperationalError, match="synthetic deadlock"):
                run()
        assert store.active() == before
        assert outcome(request.request_id) == ("yaml_activated", "")
    with campaign_clock(campaign.active_configuration.ends_at):
        as_installer(
            store, request_id=request.request_id, admit_campaign=admit_test_work
        )
    assert outcome(request.request_id) == ("failed", "invalid_candidate")
    assert store.active() == before and next_configuration_request() is None


def test_a_change_the_database_goes_on_refusing_is_failed(
    initialized,  # noqa: F811
    monkeypatch,
):
    """Every check passes, but the database refuses it for 15 minutes: failed
    like a change of this release, and finished if the refusals end before."""
    store, root, actor = initialized
    now = [0.0]
    monkeypatch.setattr(installer, "monotonic", lambda: now[0])
    first, second = stage(root, actor), stage(root, actor, "Second")
    left(store, lambda: install(store, first), pk=first.request_id)
    with refusing_activations():
        for minute in range(16):  # The first pass only puts the file back.
            now[0] = minute * 60.0
            with pytest.raises(IntegrityError, match="no_activation_audit"):
                as_installer(store, request_id=first.request_id)
            assert store.active() == root
        now[0] = 16 * 60.0
        as_installer(store, request_id=first.request_id)
    assert outcome(first.request_id) == ("failed", "invalid_candidate")
    left(store, lambda: install(store, second), pk=second.request_id)
    with refusing_activations(), pytest.raises(IntegrityError):
        as_installer(store, request_id=second.request_id)
    assert as_installer(store, request_id=second.request_id).state == "applied"


@pytest.mark.parametrize("code", ["stale_base", "invalid_candidate"])
def test_only_the_installer_may_fail_it(initialized, code):  # noqa: F811
    """Neither the web login, which writes checkpoints, nor the owner may."""
    store, root, actor = initialized
    receipt = stage(root, actor)
    row = left(store, lambda: install(store, receipt), pk=receipt.request_id)
    store.select(root)
    with pytest.raises(IntegrityError, match=REFUSED):
        fail(row, code)
    with (
        task_login(ServiceRole.WEB, exact=True),
        pytest.raises(IntegrityError, match=REFUSED),
    ):
        fail(row, code)
    assert outcome(row.pk) == ("yaml_activated", "")
    with task_login(ServiceRole.CONFIG_INSTALLER, exact=True):
        fail(row, code)
    assert outcome(row.pk) == ("failed", code)


def test_the_installer_may_not_fail_an_operators_change(auth_service):
    """An offline recovery is resumed by its own command alone."""
    store = auth_service.store
    details = arguments()
    recovery = left(
        store,
        lambda: recover_admin(store, **details),
        authority="operator_recovery",
    )
    with (
        task_login(ServiceRole.CONFIG_INSTALLER, exact=True),
        pytest.raises(IntegrityError, match=REFUSED),
    ):
        fail(recovery, "stale_base")
    assert recover_admin(store, **details).state == "applied"


def test_the_installer_may_not_fail_a_setups_change(setup_service):  # noqa: F811
    """Initial setup's change stands at ``yaml_activated`` by design until the
    setup commits or is cancelled through its own journal."""
    _, _, intent, _ = setup_selected(setup_service)
    with (
        task_login(ServiceRole.CONFIG_INSTALLER, exact=True),
        pytest.raises(IntegrityError, match=REFUSED),
    ):
        fail(intent.request, "invalid_candidate")


def migration():
    """Migration 0291's frozen SQL."""
    return (FILES / "migrations/0291_free_old_change.sql").read_text(encoding="utf-8")


def installed(cursor):
    """The guard's text as it is installed now."""
    cursor.execute("SELECT prosrc FROM pg_proc WHERE proname=%s", [GUARD])
    [(text,)] = cursor.fetchall()
    return text


def test_the_migration_replaces_the_earlier_guard():
    """On the earlier release's guard the file installs its own and checks it;
    rolled back here."""
    with transaction.atomic(), connection.cursor() as cursor:
        after = installed(cursor)
        cursor.execute(definition_before("0291", GUARD))
        assert "#4098" in after and "#4098" not in installed(cursor)
        cursor.execute(migration())
        assert installed(cursor) == after
        transaction.set_rollback(True)


CHECK = "DO $check$"


@pytest.mark.parametrize(
    "old,new,message",
    [
        (
            "current_user='pk_stewardship_config_installer'",
            "current_user IS NOT NULL",
            "not installed as written",
        ),
        (CHECK, f"ALTER FUNCTION {GUARD}() STRICT;\n{CHECK}", "owner or settings"),
        (
            CHECK,
            f"ALTER TABLE stewardship_config_checkpoint DISABLE TRIGGER {GUARD};\n"
            f"{CHECK}",
            "not attached",
        ),
    ],
    ids=["body", "settings", "trigger"],
)
def test_the_migration_refuses_a_guard_it_does_not_know(old, new, message):
    """Its closing check fails when the guard isn't installed as written, has
    other rights or settings than before, or is switched off."""
    assert migration().count(old) == 1
    text = migration().replace(old, new)
    with (
        pytest.raises(DatabaseError, match=message),
        transaction.atomic(),
        connection.cursor() as cursor,
    ):
        cursor.execute(text)
