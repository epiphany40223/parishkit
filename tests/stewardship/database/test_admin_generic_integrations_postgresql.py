"""Integrations' reads and their small actions through ``pk-admin`` (#2780).

The retired ``integration list``, ``show``, ``status``, ``schedule-preview``,
``backup-probe``, ``dismiss`` and ``key status`` commands read and acted on
the Integrations pages; ``pk-admin get``/``post`` now do it through the
pages themselves, on the web's restricted login
(``test_admin_generic_postgresql`` runs the dispatcher): ``get
integrations``, ``get integration_settings target=T`` (with the applied
refresh schedule in its editor) and ``get integration_status target=T``
(the status line its page follows, with a key change or an access check);
Save with a changed refresh schedule draws the page's review, which records
nothing; the Off-site backups page's Test access queues the page's
check; a finished key change's line is dismissed by its own form; a Slack
settings change and Slack's removal record the automation
``policy_change`` notice in the page's own path, which another
integration's settings change does not (#2779). Nothing here contacts
Google: a check is only queued. Key changes are proved in
test_admin_generic_keys_postgresql.py and the backup key change in
test_admin_generic_reviews_postgresql.py.
"""

import json
from uuid import uuid4

import pytest
from django.db import transaction

from parishkit.stewardship.accounts import integration_views
from parishkit.stewardship.accounts.automation_models import AutomationNotice
from parishkit.stewardship.accounts.request_models import ConfigurationChangeRequest
from parishkit.stewardship.accounts.secret_requests import (
    cancel_secret_request,
    clean_secret_request,
)
from parishkit.stewardship.admin_automation import StewardshipAdapter
from parishkit.stewardship.audit.models import AuditEvent
from parishkit.stewardship.jobs.backup_models import BackupDriveProbe
from parishkit.stewardship.jobs.operational_models import OperationalIncident
from parishkit.stewardship.jobs.ownership import database_now

from . import campaign_builders
from .admin_cli_helpers.generic import form, generic
from .admin_cli_helpers.integration_actions import staged
from .automation_builders import paired

pytestmark = pytest.mark.django_db(transaction=True)

FOLDER = "1AbCdEfGhIjKlMnOpQrStUv"
LINK = f"https://drive.google.com/drive/folders/{FOLDER}"
MAILBOX = "mail@example.org"


@pytest.fixture
def configured(monkeypatch, request, google):
    """Workspace mail, a saved off-site folder and Slack, over the pages' service.

    The configuration is patched before the service installs it.
    """
    original = campaign_builders.configuration_document

    def document():
        """The synthetic configuration, plus three integration records."""
        value = original()
        value["sections"]["integrations"] += [
            {
                "id": str(uuid4()),
                "values": {
                    "kind": kind,
                    "settings": settings,
                    "credential_fingerprint": fingerprint,
                },
            }
            for kind, settings, fingerprint in (
                ("google_workspace", {"delegated_email": MAILBOX}, "b" * 64),
                ("backup", {"target": LINK}, None),
                ("slack", {"channel_id": "C0123ABC"}, "c" * 64),
            )
        ]
        return value

    monkeypatch.setattr(campaign_builders, "configuration_document", document)
    return request.getfixturevalue("auth_service")


def events(kind):
    """How many audit events of ``kind`` are recorded."""
    return AuditEvent.objects.filter(event_type=kind).count()


def targeting(document, page):
    """The document's available forms that post to ``page``."""
    return [
        item
        for item in document["forms"]
        if item["available"] and (item["target"] or {}).get("page") == page
    ]


def policy_notices():
    """The automation ``policy_change`` notices and incidents recorded."""
    return (
        AutomationNotice.objects.filter(kind="policy_change").count(),
        OperationalIncident.objects.filter(kind="automation_policy_change").count(),
    )


def reviewed_apply(run, secret, target, form_id, *fields):
    """Post a settings page's form, then its review answer's Apply with --yes.

    Returns the Apply's landed document. Without ``--yes`` the privileged
    Apply is refused before anything is sent.
    """
    code, page, _ = run(
        "get", "integration_settings", f"target={target}", secret=secret
    )
    assert code == 0, page
    code, review, err = run(
        "post",
        "--from",
        run.save(page, target),
        "--form",
        form_id,
        *fields,
        secret=secret,
    )
    assert code == 0 and review["outcome"]["result"] == "none", (review, err)
    apply = form(review, "integration-review-apply")
    assert apply["confirm"] == "privileged", apply
    saved = run.save(review, f"{target}-review")
    code, refused, _ = run(
        "post", "--from", saved, "--form", "integration-review-apply", secret=secret
    )
    assert code == 4 and refused["error"]["code"] == "confirmation_required"
    code, landed, err = run(
        "post",
        "--from",
        saved,
        "--form",
        "integration-review-apply",
        "--yes",
        secret=secret,
    )
    assert code == 0 and landed["outcome"]["result"] == "saved", (landed, err)
    return landed


def test_slack_changes_through_post_record_the_policy_notice(
    configured, monkeypatch, tmp_path
):
    """Slack's settings change and its removal are notification settings:
    each Apply through ``post`` records the policy notice and incident, as
    ``integration confirm`` did; Google Workspace's settings change does
    not."""
    run = generic(configured, monkeypatch, tmp_path)
    _, secret, row = paired(configured)
    reviewed_apply(
        run,
        secret,
        "google_workspace",
        "integration-form",
        "delegated_email=office@example.org",
    )
    assert policy_notices() == (0, 0)
    reviewed_apply(run, secret, "slack", "integration-form", "channel_id=C0456DEF")
    assert policy_notices() == (1, 1)
    [notice] = AutomationNotice.objects.filter(kind="policy_change")
    assert notice.automation_session_id == row.pk
    assert notice.command_type == "admin_cmd_post"
    reviewed_apply(run, secret, "slack", "integration-remove")
    # One per invocation: the removal is its own.
    assert AutomationNotice.objects.filter(kind="policy_change").count() == 2


def test_integrations_are_read_through_get(configured, monkeypatch, tmp_path):
    """The list, a settings page with its editor, and a status line, from
    a read-only session (none of them shows personal data)."""
    run = generic(configured, monkeypatch, tmp_path)
    _, secret, _ = paired(configured, scope="read-only")
    code, listing, _ = run("get", "integrations", secret=secret)
    assert code == 0, listing
    text = json.dumps(listing)
    for label in ("ParishSoft", "Slack", "Off-site backups"):
        assert label in text
    code, slack, _ = run("get", "integration_settings", "target=slack", secret=secret)
    assert code == 0, slack
    assert "C0123ABC" in json.dumps(slack)
    code, parishsoft, _ = run(
        "get", "integration_settings", "target=parishsoft", secret=secret
    )
    assert code == 0, parishsoft
    assert form(parishsoft, "integration-form")["available"]
    code, status, _ = run("get", "integration_status", "target=backup", secret=secret)
    assert code == 0, status
    assert status["page"]["name"] == "integration_status"


def test_a_proposed_refresh_schedule_is_reviewed_through_post(
    configured, monkeypatch, tmp_path
):
    """Save with a new schedule draws the page's review of its differences,
    and records nothing, as ``integration schedule-preview`` did."""
    run = generic(configured, monkeypatch, tmp_path)
    _, secret, _ = paired(configured)
    code, page, _ = run(
        "get", "integration_settings", "target=parishsoft", secret=secret
    )
    assert code == 0, page
    # The page's script writes Basic's choice into the rule rows; without
    # it, the drawn first rule's own fields are edited, as in Advanced.
    posted = {"refresh_schedule_mode": "advanced", "rules-0-at": "03:15"}
    code, review, _ = run(
        "post",
        "--from",
        run.save(page, "parishsoft"),
        "--form",
        "integration-form",
        *(f"{name}={value}" for name, value in posted.items()),
        secret=secret,
    )
    assert code == 0 and review["outcome"]["result"] == "none", review
    # The review's words are the rendered answer (--text): the new time.
    code, text, err = run.raw(
        "post",
        "--from",
        run.save(page, "parishsoft"),
        "--form",
        "integration-form",
        *(f"{name}={value}" for name, value in posted.items()),
        "--text",
        secret=secret,
    )
    assert code == 0, err
    assert "03:15" in text.decode()
    assert form(review, "integration-review-apply")["confirm"] == "privileged"
    assert not ConfigurationChangeRequest.objects.exists()


def test_the_backup_folder_access_check_is_queued_through_post(
    configured, monkeypatch, tmp_path
):
    """Off-site backups' Test access queues the page's check as the
    delegated mailbox user; its status line then follows it, and once it has
    settled gives the tested folder's address (#4219)."""
    run = generic(configured, monkeypatch, tmp_path)
    _, secret, row = paired(configured)
    code, page, _ = run("get", "integration_settings", "target=backup", secret=secret)
    assert code == 0, page
    settings = form(page, "integration-form")
    code, landed, _ = run(
        "post",
        "--from",
        run.save(page, "backup"),
        "--form",
        settings["id"],
        "--submit",
        "action=test",
        secret=secret,
    )
    assert code == 0, landed
    queued = BackupDriveProbe.objects.get()
    assert (queued.requested_by_id, queued.folder_id, queued.subject) == (
        row.principal_id,
        FOLDER,
        MAILBOX,
    )
    assert queued.state == "pending"
    code, status, _ = run("get", "integration_status", "target=backup", secret=secret)
    assert code == 0, status
    assert status["live"], status
    with transaction.atomic():
        BackupDriveProbe.objects.update(
            state="failed", failure_kind="permission", completed_at=database_now()
        )
    code, status, _ = run("get", "integration_status", "target=backup", secret=secret)
    assert code == 0, status
    assert not status["live"], status
    assert FOLDER in json.dumps(status)


def test_a_key_change_is_followed_and_its_line_dismissed_through_post(
    configured, monkeypatch, tmp_path
):
    """A pending key change shows on its status line, and a watch follows it
    while it runs; once finished, a watch ends at once and the settings
    page's dismiss form clears the line, once."""
    run = generic(configured, monkeypatch, tmp_path)
    _, secret, row = paired(configured)
    request_id = staged(row)
    code, status, _ = run(
        "get", "integration_status", "target=parishsoft", secret=secret
    )
    assert code == 0, status
    assert "Installing the new key" in json.dumps(status)
    # While it runs, a watch of the status line or of the settings page
    # keeps reading (#2830): here it runs to its timeout with the last
    # document.
    for page in ("integration_status", "integration_settings"):
        code, watched, err = run.raw(
            "get",
            page,
            "target=parishsoft",
            "--watch",
            "2",
            "--timeout",
            "3",
            secret=secret,
        )
        lines = [json.loads(line) for line in watched.decode().splitlines()]
        assert code == 7 and lines[-1]["error"]["code"] == "watch_timeout", err
        assert lines[0]["live"] is True

    def finished():
        """The key change ends while the watch waits between two reads."""
        cancel_secret_request(
            request_id=request_id, actor_id=row.principal_id, correlation_id=uuid4()
        )
        # Nothing was staged (a synthetic reference), so cleanup removes
        # nothing.
        clean_secret_request(
            request_id=request_id,
            target="parishsoft",
            correlation_id=uuid4(),
            remove_payload=lambda reference: None,
        )

    # A watch that sees the key change finish ends then, with exit 0. The
    # watch's process runs on the web's login, which may not end a key
    # change, so between its reads the page is made to see it finished,
    # and the change is then ended for real.
    waited, shown = StewardshipAdapter.watch_wait, integration_views.summary

    def wait(adapter, invocation, seconds):
        """The key change has finished; wait no time at all."""
        monkeypatch.setattr(integration_views, "summary", lambda *args: None)
        waited(adapter, invocation, 0)

    monkeypatch.setattr(StewardshipAdapter, "watch_wait", wait)
    code, watched, err = run.raw(
        "get",
        "integration_settings",
        "target=parishsoft",
        "--watch",
        "2",
        secret=secret,
    )
    monkeypatch.setattr(StewardshipAdapter, "watch_wait", waited)
    monkeypatch.setattr(integration_views, "summary", shown)
    lines = [json.loads(line) for line in watched.decode().splitlines()]
    assert code == 0 and len(lines) == 2, err
    assert lines[0]["live"] and not lines[0]["final"]
    assert not lines[1]["live"] and lines[1]["final"]
    finished()
    # Once nothing runs, either watch ends after its one read.
    for page in ("integration_status", "integration_settings"):
        code, watched, err = run.raw(
            "get", page, "target=parishsoft", "--watch", "2", secret=secret
        )
        [once] = [json.loads(line) for line in watched.decode().splitlines()]
        assert code == 0 and once["final"] and once["live"] is False, err
    code, page, _ = run(
        "get", "integration_settings", "target=parishsoft", secret=secret
    )
    assert code == 0, page
    [dismiss] = targeting(page, "dismiss_credential_result")
    assert dismiss["hidden"]["request_id"] == str(request_id)
    saved = run.save(page, "parishsoft")
    code, landed, _ = run(
        "post", "--from", saved, "--form", dismiss["id"], secret=secret
    )
    assert code == 0, landed
    [event] = AuditEvent.objects.filter(event_type="credential_result_dismissed")
    assert event.subject_id == request_id and event.actor_id == row.principal_id
    code, again, _ = run(
        "post", "--from", saved, "--form", dismiss["id"], secret=secret
    )
    assert code == 0, again
    assert events("credential_result_dismissed") == 1
