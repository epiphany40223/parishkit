"""Confirming a backup key change's proof (#2637).

An Administrator who opened the newest backup with the kept private key
says so on the **Backup encryption key** page (or with ``pk-admin
integration backup-key confirm-opened``): every key change up to that backup
then stops counting, whatever key it switched to, its incident resolves at
the next collection, silently, and is not opened again for those changes; a
later change opens a new episode.
These run the page, the collection and the scheduler's wake check on real
SQL, with the runtime logins' own grants.
"""

from datetime import timedelta
from uuid import uuid4

import pytest
from django.db import transaction

from parishkit.stewardship.accounts.backup_key import (
    confirm_opened,
    unconfirmed_change,
)
from parishkit.stewardship.audit.models import AuditEvent
from parishkit.stewardship.campaigns.work_locks import work_transaction
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.jobs import backup_health
from parishkit.stewardship.jobs.operational_content import IncidentKind
from parishkit.stewardship.jobs.operational_models import (
    OperationalIncident,
    OperationalNotice,
)

from .auth_builders import signed_in
from .test_admin_test_sample_cli_postgresql import runner
from .test_background_grants_postgresql import task_login
from .test_backup_key_postgresql import URL, field
from .test_backup_postgresql import key_episode, observe, recorded
from .test_integration_views_postgresql import post

pytestmark = pytest.mark.django_db(transaction=True)
OLD, NEW, LATER = "b" * 16, "c" * 16, "d" * 16


def changed():
    """An old key's backup three days ago, then the new key's an hour ago."""
    recorded(age=timedelta(days=3), recipient_fingerprint=OLD)
    return recorded(age=timedelta(hours=1), recipient_fingerprint=NEW)


def episodes():
    """Every key-change episode, oldest first."""
    return list(
        OperationalIncident.objects.filter(
            kind=IncidentKind.BACKUP_KEY_CHANGED
        ).order_by("first_seen")
    )


def phases():
    """Every key-change notice phase, in order."""
    return list(
        OperationalNotice.objects.filter(incident__kind=IncidentKind.BACKUP_KEY_CHANGED)
        .order_by("incident__first_seen", "incident_version")
        .values_list("phase", flat=True)
    )


def opened_events():
    """The recorded confirmations' subjects."""
    return list(
        AuditEvent.objects.filter(event_type="backup_key_opened").values_list(
            "subject_id", flat=True
        )
    )


def test_a_confirmed_change_resolves_silently_and_stays_resolved():
    """The confirmation ends the episode at the next collection, sends
    nothing, and the same change does not open it again; a later change to
    another key does."""
    newest = changed()
    observe()
    assert key_episode() is not None
    with transaction.atomic():
        assert unconfirmed_change() == (newest.pk, NEW)
    assert confirm_opened(uuid4(), None, str(newest.pk)) == NEW
    assert opened_events() == [newest.pk]
    with transaction.atomic():
        assert unconfirmed_change() is None
        assert backup_health.key_change() is None
    observe()
    assert key_episode() is None
    observe()
    assert key_episode() is None and len(episodes()) == 1
    # Only the opening notice: no resolved notice for a key change.
    assert phases() == ["opened"]
    # A later backup with the same key changes nothing.
    recorded(recipient_fingerprint=NEW)
    observe()
    assert key_episode() is None
    # A change to another key opens a new episode, announced once.
    recorded(recipient_fingerprint=LATER)
    observe()
    assert key_episode() is not None and len(episodes()) == 2
    assert phases() == ["opened", "opened"]


def test_a_stale_confirmation_records_nothing():
    """Another backup than the newest, or no change waiting, records nothing."""
    older = recorded(age=timedelta(days=3), recipient_fingerprint=OLD)
    assert confirm_opened(uuid4(), None, str(older.pk)) is None
    newest = recorded(age=timedelta(hours=1), recipient_fingerprint=NEW)
    assert confirm_opened(uuid4(), None, str(older.pk)) is None
    assert confirm_opened(uuid4(), None, str(uuid4())) is None
    assert opened_events() == []
    assert confirm_opened(uuid4(), None, str(newest.pk)) == NEW
    # Confirmed already: every change up to the newest backup is covered,
    # so nothing waits and a second confirmation is refused (with several
    # changes too: test_a_confirmation_covers_an_intermediate_key).
    assert confirm_opened(uuid4(), None, str(newest.pk)) is None
    assert opened_events() == [newest.pk]


def test_a_confirmation_covers_an_intermediate_key():
    """A to X to P, confirmed at P, ends the incident: the key in use opens
    with the kept key, so the intermediate key no longer matters. Once it
    is covered nothing waits, so a repeated confirmation records nothing."""
    recorded(age=timedelta(days=3), recipient_fingerprint=OLD)
    recorded(age=timedelta(hours=2), recipient_fingerprint=NEW)
    newest = recorded(age=timedelta(hours=1), recipient_fingerprint=LATER)
    observe()
    assert key_episode() is not None
    assert confirm_opened(uuid4(), None, str(newest.pk)) == LATER
    with transaction.atomic():
        assert backup_health.key_change() is None
        assert unconfirmed_change() is None
    observe()
    assert key_episode() is None and phases() == ["opened"]
    assert confirm_opened(uuid4(), None, str(newest.pk)) is None
    assert opened_events() == [newest.pk]


def test_a_change_after_a_confirmation_still_counts():
    """A later change is never hidden by an earlier confirmation, and it
    waits for its own: the page offers it again for the new newest backup."""
    first = changed()
    observe()
    assert confirm_opened(uuid4(), None, str(first.pk)) == NEW
    observe()
    assert key_episode() is None
    later = recorded(recipient_fingerprint=LATER)
    with transaction.atomic():
        assert backup_health.key_change() == "unexpected"
        assert unconfirmed_change() == (later.pk, LATER)
    observe()
    assert key_episode() is not None and phases() == ["opened", "opened"]
    assert confirm_opened(uuid4(), None, str(later.pk)) == LATER
    observe()
    assert key_episode() is None
    assert set(opened_events()) == {first.pk, later.pk}


def test_a_confirmation_does_not_cover_a_change_back_to_that_key():
    """A confirmed key changed away and back is a new change."""
    first = changed()
    assert confirm_opened(uuid4(), None, str(first.pk)) == NEW
    recorded(age=timedelta(minutes=30), recipient_fingerprint=OLD)
    recorded(age=timedelta(minutes=10), recipient_fingerprint=NEW)
    with transaction.atomic():
        assert backup_health.key_change() == "unexpected"


def test_the_runtime_logins_read_the_confirmation_with_their_grants():
    """Web (the page), the worker (collection) and the scheduler (its wake
    check) each read what they need, and nothing more is granted."""
    newest = changed()
    with task_login(ServiceRole.WEB, exact=True), transaction.atomic():
        assert unconfirmed_change() == (newest.pk, NEW)
    confirm_opened(uuid4(), None, str(newest.pk))
    with task_login(ServiceRole.SCHEDULER, exact=True), work_transaction():
        assert backup_health.needs_backup_observation() is False
    observe()
    assert key_episode() is None


def test_the_page_offers_the_confirmation_only_while_a_change_waits(
    auth_service, google
):
    """The button shows while a change waits; it records in place."""
    browser, _ = signed_in()
    recorded(age=timedelta(days=3), recipient_fingerprint=OLD)
    page = browser.get(URL)
    assert b'id="backup-key-opened"' not in page.content
    newest = recorded(age=timedelta(hours=1), recipient_fingerprint=NEW)
    page = browser.get(URL)
    assert b"I opened the newest backup with the kept private key" in page.content
    assert field(page, "backup") == str(newest.pk)
    # A stale page records nothing and says so.
    stale = post(browser, URL, {"action": "opened", "backup": str(uuid4())})
    assert stale.status_code == 200
    assert b"Nothing was recorded" in stale.content
    assert opened_events() == []
    done = post(browser, URL, {"action": "opened", "backup": str(newest.pk)})
    assert done.status_code == 200
    assert f"sealed to key {NEW}".encode() in done.content
    assert b'id="backup-key-opened"' not in done.content
    [event] = AuditEvent.objects.filter(event_type="backup_key_opened")
    assert event.subject_id == newest.pk and event.actor_id is not None
    # Unknown fields are refused.
    extra = post(browser, URL, {"action": "opened", "backup": str(newest.pk), "x": "1"})
    assert extra.status_code == 400


@pytest.mark.parametrize("role", ["staff", "ministry_leader"])
def test_only_an_administrator_confirms(auth_service, google, role):
    """Readers can neither see the page nor post the confirmation."""
    from ..policy_factory import address
    from .campaign_builders import change

    newest = changed()
    change(
        auth_service.store,
        auth_service.store.active(),
        uuid4(),
        [
            {
                "operation": "add",
                "section": "login_rules",
                **address("reader@example.org", roles=(role,)),
            }
        ],
    )
    google[0]["email"] = "reader@example.org"
    browser, _ = signed_in()
    response = post(browser, URL, {"action": "opened", "backup": str(newest.pk)})
    assert response.status_code == 403
    assert opened_events() == []


COMMAND_EVENT = "admin_cmd_integration_backup_key_confirm_opened"


@pytest.fixture
def admin(auth_service, google, monkeypatch):
    """Commands over the authentication service the pages run on (no mail)."""
    return runner(auth_service, monkeypatch)


def confirm_cli(admin, secret, fingerprint):
    """Run ``integration backup-key confirm-opened --fingerprint FP``."""
    return admin(
        "integration",
        "backup-key",
        "confirm-opened",
        "--fingerprint",
        fingerprint,
        secret=secret,
    )


def test_pk_admin_confirms_as_the_page_does(admin):
    """The newest backup's key is confirmed with both events; another key,
    or a second confirmation, records nothing."""
    from .automation_builders import paired

    _, secret, _ = paired(admin.service)
    newest = changed()
    observe()
    assert key_episode() is not None
    code, document, _ = confirm_cli(admin, secret, LATER)
    assert code == 0, document
    assert document["result"] == {
        "fingerprint": LATER,
        "backup": None,
        "recorded": False,
    }
    assert opened_events() == []
    code, document, _ = confirm_cli(admin, secret, NEW)
    assert code == 0, document
    assert document["result"] == {
        "fingerprint": NEW,
        "backup": str(newest.pk),
        "recorded": True,
    }
    assert opened_events() == [newest.pk]
    assert AuditEvent.objects.filter(event_type=COMMAND_EVENT).count() == 1
    code, document, _ = confirm_cli(admin, secret, NEW)
    assert code == 0 and document["result"]["recorded"] is False
    assert AuditEvent.objects.filter(event_type=COMMAND_EVENT).count() == 1
    observe()
    assert key_episode() is None and phases() == ["opened"]


def test_pk_admin_refuses_readers(admin, monkeypatch):
    """A read-only session and Staff are denied; nothing is recorded."""
    from .automation_builders import as_staff, paired

    changed()
    _, reader, _ = paired(admin.service, scope="read-only")
    code, document, _ = confirm_cli(admin, reader, NEW)
    assert code == 1 and document["error"]["code"] == "denied"
    _, staff, _ = paired(admin.service)
    as_staff(monkeypatch)
    code, document, _ = confirm_cli(admin, staff, NEW)
    assert code == 1 and document["error"]["code"] == "denied"
    assert opened_events() == []
    assert not AuditEvent.objects.filter(event_type=COMMAND_EVENT).exists()
