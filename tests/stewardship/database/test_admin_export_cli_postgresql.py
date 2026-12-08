"""``export create``: the participation export's request (ADM-11 PR 8b).

Process admission is replaced by the test's own Django assembly (the runner
of test_admin_task_retry_cli_postgresql.py); everything after it is the
real command line on the restricted web login, requesting real exports
through the page's own functions, with the real worker rendering the
files. The command stays while its PNG chart is command only (#2780);
``export status``, ``cancel``, ``retry`` and ``download`` were retired,
since the export's own page does each (test_admin_generic_exports_postgresql.py),
and its Download saves the file here too.
"""

from uuid import UUID, uuid4

import pytest

from parishkit.stewardship.accounts import automation_sessions as automation
from parishkit.stewardship.accounts.automation_models import AutomationSession
from parishkit.stewardship.accounts.policy import current_principal
from parishkit.stewardship.audit.models import AuditContext, AuditEvent
from parishkit.stewardship.reports.export_models import ExportRequest

from .admin_cli_helpers.export import read_only_session
from .admin_cli_helpers.generic import generic
from .admin_cli_helpers.task_retry import approved_by_browser, runner
from .test_export_jobs_postgresql import run_export, scenario  # noqa: F401
from .test_export_views_postgresql import (  # noqa: F401
    create,
    http_scenario,
    post,
)

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture
def cli(http_scenario, settings, monkeypatch, tmp_path):  # noqa: F811
    """The command line over the export scenario, with a full-scope session.

    Returns (run, secret): ``run(*argv, secret=...)`` gives (exit code,
    document); the session was approved from the scenario's signed-in
    browser, so the command line acts as the page's own Administrator.
    ``run.download(export_id, secret)`` saves a ready export's file through
    its page's Download (``pk-admin post --out -``): (exit code, bytes).
    """
    service = settings.STEWARDSHIP_AUTH_RUNTIME
    admin = runner(service, monkeypatch)

    def run(*argv, secret):
        """One command that prints exactly one document."""
        code, document, _ = admin(*argv, secret=secret)
        return code, document

    def download(export_id, secret):
        """The export page's Download, posted through the generic verbs."""
        code, payload, _ = generic(service, monkeypatch, tmp_path).raw(
            "post",
            "report_export",
            "--arg",
            f"request_id={export_id}",
            "--form",
            "export-download",
            "--out",
            "-",
            secret=secret,
        )
        # The command runner's admission comes back for the next command.
        runner(service, monkeypatch)
        return code, payload

    run.service = admin.service
    run.download = download
    return run, approved_by_browser(admin.service)


def contexts(event_type):
    """The stored context of each event of this type, oldest first."""
    return [
        (event.actor_id, event.subject_id, event.campaign_reference, context)
        for event, context in (
            (row.event, row.context)
            for row in AuditContext.objects.filter(event__event_type=event_type)
            .select_related("event")
            .order_by("event__created_at", "event__id")
        )
    ]


def commands(verb):
    """The ``admin_cmd_export_<verb>`` events recorded so far."""
    return list(AuditEvent.objects.filter(event_type=f"admin_cmd_export_{verb}"))


def names_export(event, report="participation", format="csv"):
    """Whether a command's event names its export's report kind and format."""
    context = AuditContext.objects.get(event=event).context
    return (context.get("report"), context.get("format")) == (report, format)


def test_create_follows_the_pages_form_and_repeats_safely(cli, http_scenario):  # noqa: F811
    """The page's request and its event; the same key returns the export,
    whose file the export page's Download saves (``pk-admin post --out``)."""
    run, secret = cli
    setup, _ = http_scenario
    facts = setup[2]
    page_request = create(http_scenario)
    key = uuid4()
    argv = (
        "export",
        "create",
        "--fact-set",
        str(facts.pk),
        "--format",
        "csv",
        "--timezone",
        "UTC",
        "--request-key",
        str(key),
    )
    code, document = run(*argv, secret=secret)
    assert code == 0, document
    result = document["result"]
    assert result["created"] and result["request_key"] == str(key)
    export = ExportRequest.objects.get(pk=result["export"]["id"])
    assert export.request_key == key and export.fact_set_id == facts.pk
    assert result["export"]["state"] == "queued" and result["export"]["can_cancel"]
    # The page's request and the command's: same event, same context.
    requested = contexts("export_requested")
    # Each names its report kind and format (#1398).
    named = {"report": "participation", "format": "csv"}
    assert [entry[3] for entry in requested] == [{"outcome": "started"} | named] * 2
    assert requested[0][0] == requested[1][0]  # the same Administrator
    assert requested[1][1] == export.pk
    [event] = commands("create")
    assert event.subject_id == UUID(document["session"]["id"])
    # The command's own event names the export too (#1398).
    assert names_export(event)
    code, again = run(*argv, secret=secret)
    assert code == 0 and not again["result"]["created"]
    assert again["result"]["export"]["id"] == str(export.pk)
    assert len(commands("create")) == 1 and len(contexts("export_requested")) == 2
    assert ExportRequest.objects.exclude(pk=page_request.pk).count() == 1
    # The same key for another format is the page's bound key: invalid.
    bound = list(argv)
    bound[bound.index("csv")] = "pdf"
    code, document = run(*bound, secret=secret)
    assert code == 1 and document["error"]["code"] == "invalid"
    # The worker renders it; the export's page saves its file.
    run_export(setup, export)
    code, body = run.download(export.pk, secret)
    # The header block (R59 on #2324), then the table.
    assert code == 0 and body.startswith(b"Report,Family participation\r\n")
    assert b"\r\n\r\nSection,Group,Figure," in body


def test_the_png_chart_only_the_command_requests(cli, http_scenario):  # noqa: F811
    """``--format png``, which no page offers (command only until the
    Administrator decides, #2780), is the chart alone, saved from the
    export's page like any other file."""
    run, secret = cli
    setup, _ = http_scenario
    code, document = run(
        "export",
        "create",
        "--fact-set",
        str(setup[2].pk),
        "--format",
        "png",
        "--timezone",
        "UTC",
        secret=secret,
    )
    assert code == 0, document
    export = ExportRequest.objects.get(pk=document["result"]["export"]["id"])
    assert export.format == "png" and names_export(commands("create")[0], format="png")
    run_export(setup, export)
    code, body = run.download(export.pk, secret)
    assert code == 0 and body.startswith(b"\x89PNG\r\n\x1a\n")


def test_refusals_change_nothing(cli, http_scenario):  # noqa: F811
    """Read-only scope, an unknown fact set, an unknown zone and an ended
    session request nothing."""
    run, secret = cli
    setup, _ = http_scenario
    argv = ("export", "create", "--fact-set", str(setup[2].pk), "--format", "csv")
    reader = read_only_session(run.service)
    code, document = run(*argv, "--timezone", "UTC", secret=reader)
    assert code == 1 and document["error"]["code"] == "denied"
    code, document = run(
        "export",
        "create",
        "--fact-set",
        str(uuid4()),
        "--format",
        "csv",
        "--timezone",
        "UTC",
        secret=secret,
    )
    assert code == 1 and document["error"]["code"] == "not_available"
    code, document = run(*argv, "--timezone", "Mars/Olympus", secret=secret)
    assert code == 1 and document["error"]["code"] == "invalid"
    assert not AuditEvent.objects.filter(event_type__startswith="admin_cmd_").exists()
    assert not ExportRequest.objects.exists()
    # An ended session: exit 5, nothing recorded.
    row = AutomationSession.objects.get(secret_digest=automation.secret_digest(secret))
    actor = current_principal(run.service.store, row.principal_id)
    automation.revoke(row.pk, actor, reason="revoked_by_owner")
    code, document = run(*argv, "--timezone", "UTC", secret=secret)
    assert code == 5 and document["error"]["code"] == "session_ended"
    assert not ExportRequest.objects.exists()
