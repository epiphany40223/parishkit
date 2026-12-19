"""Integrations' states from the stored health facts, as the web login (#3419).

The list reads System health's problems, the off-site copies, the newest
backup's key and the newest Slack alert through the web's own grants. These
open the real page, so a fact that no longer reaches it fails here.
"""

import re
from datetime import timedelta
from uuid import uuid4

import pytest
from django.db import DatabaseError

from parishkit.stewardship.accounts import integration_views
from parishkit.stewardship.jobs.backup_models import BackupUpload
from parishkit.stewardship.jobs.models import TaskRun
from parishkit.stewardship.jobs.operational_models import OperationalIncident

from . import campaign_builders
from .auth_builders import signed_in, unguarded
from .campaign_builders import change
from .task_logins import web_login
from .test_system_health_postgresql import (
    backup_run,
    configure_backup_key,
    insert_row,
    running_services,
)
from .test_system_health_records_postgresql import raw

pytestmark = pytest.mark.django_db(transaction=True)
LIST = "/admin/system/integrations/"
HEALTH = "/admin/system/health/#health-"
FOLDERS = "https://drive.google.com/drive/folders/"
OLD, NEW = "folder-old-synthetic", "folder-new-synthetic"


def record(kind, settings, fingerprint=None):
    """One integration's record, as the configuration document holds it."""
    return {
        "id": str(uuid4()),
        "values": {
            "kind": kind,
            "settings": settings,
            "credential_fingerprint": fingerprint,
        },
    }


@pytest.fixture
def store(monkeypatch, request):
    """Every integration set up but the portal's own backup key, all healthy."""
    original = campaign_builders.configuration_document

    def document():
        """The shared document with the other integrations added."""
        value = original()
        value["sections"]["integrations"] += [
            record(
                "google_workspace", {"delegated_email": "mail@example.org"}, "b" * 64
            ),
            record("slack", {"channel_id": "C123"}, "c" * 64),
            record("backup", {"target": FOLDERS + OLD}),
        ]
        return value

    monkeypatch.setattr(campaign_builders, "configuration_document", document)
    request.getfixturevalue("google")
    service = request.getfixturevalue("auth_service")
    running_services()
    copied(OLD)
    backup_run(fingerprint="d" * 16)
    return service.store


def copied(folder, state="uploaded", *, day=27):
    """Record one set's copy to ``folder``, or its failure."""
    BackupUpload.objects.create(
        state=state,
        set_name=f"202609{day}T020000Z",
        manifest_digest=f"{day:064x}",
        folder_id=folder,
        failure_kind="not_found" if state == "failed" else None,
    )


def incident(kind):
    """Open one incident, as its collector does."""
    OperationalIncident.objects.create(
        kind=kind,
        signal_level="WARNING",
        suppression_seconds=900,
        escalation_seconds=900,
    )


def rows(browser):
    """Each integration's state and the address that explains it, if any."""
    with web_login():
        response = browser.get(LIST)
    assert response.status_code == 200, response.content
    found = {}
    for row in re.findall(
        r"<tr>\s*<th scope=.row.*?</tr>", response.content.decode(), re.S
    ):
        name = re.sub(r"<[^>]+>", "", row[: row.index("</th>")]).strip()
        why = re.search(r'<a href="([^"]+)">Check it', row)
        found[name] = (
            re.search(r'data-state-badge="(\w+)"', row)[1],
            why and why[1],
        )
    targets = {str(label): key for key, label in integration_views.LABELS.items()}
    return {targets[name]: value for name, value in found.items()}


HEALTHY = {
    "parishsoft": ("configured", None),
    "google_workspace": ("configured", None),
    "slack": ("configured", None),
    "backup": ("configured", None),
    "backup_key": ("installed", None),
}


def changed(browser):
    """The rows that differ from a healthy site's, and how."""
    found = rows(browser)
    return {key: found[key] for key in HEALTHY if found[key] != HEALTHY[key]}


def test_system_healths_problems_reach_their_own_rows(store):
    """A halted sender and a refused organization mark mail and ParishSoft,
    each linked to System health's tile, and no other row."""
    browser, _ = signed_in()
    assert changed(browser) == {}
    insert_row("mail-dispatch", sender="halted")
    incident("source_tenant_mismatch")
    assert changed(browser) == {
        "google_workspace": ("attention", HEALTH + "mail"),
        "parishsoft": ("attention", HEALTH + "source"),
    }


def test_a_mail_sender_that_stopped_is_never_configured(store):
    """Its last report is ten minutes old: no mail is sent."""
    browser, _ = signed_in()
    raw("DELETE FROM stewardship_service_status WHERE service='mail-dispatch'")
    insert_row("mail-dispatch", sender="halted", age=timedelta(minutes=10))
    assert changed(browser) == {"google_workspace": ("attention", HEALTH + "mail")}


def test_a_changed_folder_is_unused_until_a_copy_reaches_it(store):
    """The old folder's copies, and its failure, are not the new one's."""
    browser, _ = signed_in()
    (saved,) = [
        item
        for item in store.active().document()["sections"]["integrations"]
        if item["values"]["kind"] == "backup"
    ]
    change(
        store,
        store.active(),
        uuid4(),
        [
            {
                "operation": "update",
                "section": "integrations",
                "id": saved["id"],
                "values": {"settings": {"target": FOLDERS + NEW}},
            }
        ],
    )
    assert changed(browser) == {"backup": ("unused", None)}
    copied(OLD, "failed", day=28)
    assert changed(browser) == {"backup": ("unused", None)}
    copied(NEW, "failed", day=29)
    assert changed(browser) == {"backup": ("attention", LIST + "backup/")}
    for day in (28, 29):
        copied(NEW, day=day)
    assert changed(browser) == {}
    incident("backup_offsite_failed")
    assert changed(browser) == {"backup": ("attention", HEALTH + "backups")}


def test_a_key_set_in_the_portal_is_unused_until_a_backup_uses_it(store):
    """The newest backup is still sealed to the operator's key."""
    browser, _ = signed_in()
    fingerprint = configure_backup_key(store)
    assert changed(browser) == {"backup_key": ("unused", None)}
    backup_run(fingerprint=fingerprint)
    assert changed(browser) == {"backup_key": ("configured", None)}


def alert(state):
    """One finished Slack alert's task; only a superuser may seed one."""
    identifier = uuid4()
    with unguarded():
        TaskRun.objects.create(
            id=identifier,
            root_id=identifier,
            task_type="operational_slack",
            domain_request_id=uuid4(),
            state=state,
        )
    return identifier


def test_slack_needs_attention_while_its_newest_alert_failed(store):
    """Linked to that alert's task, until a later alert arrives."""
    browser, _ = signed_in()
    alert("succeeded")
    assert changed(browser) == {}
    failed = alert("failed")
    page = f"/admin/system/background/{failed}/"
    assert changed(browser) == {"slack": ("attention", page)}
    with web_login():
        explained = browser.get(page)
    assert b"Posting system alerts to Slack" in explained.content
    assert b"This task failed" in explained.content
    # One still on its way has not settled it.
    alert("queued")
    assert changed(browser) == {"slack": ("attention", page)}
    alert("succeeded")
    assert changed(browser) == {}


def test_the_list_opens_when_the_health_facts_cannot_be_read(store, monkeypatch):
    """It is the way to the pages where a key is fixed, and claims nothing."""

    def unreadable(*_args, **_kwargs):
        """The health statement fails, as on a schema that does not match."""
        raise DatabaseError("synthetic")

    logged = []
    monkeypatch.setattr(integration_views, "full_refresh_status", unreadable)
    monkeypatch.setattr(
        integration_views, "emit_failure", lambda error, **_: logged.append(error)
    )
    browser, _ = signed_in()
    found = rows(browser)
    assert {key: found[key] for key in HEALTHY} == dict.fromkeys(
        HEALTHY, ("unknown", None)
    )
    assert [str(error) for error in logged] == ["synthetic"]
