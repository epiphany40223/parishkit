"""The financial and Family directory exports through ``pk-admin post`` (#2780).

#2780 retires ``export financial``, ``export directory`` and ``export
postal``. Each is its page's export form, and its whole flow works through
the generic interface (#2779), proved here end to end on the restricted web
login: the page read with ``--out`` (it shows Family rows), its filters
applied, and the export form posted, a privileged action (#547) that needs
``--yes`` and records the automation session's fresh-gate event and notice
in the export's own transaction (``reports.privileged_exports``); the
export's page then saves the file with ``post --out``. The Family codes
reach only the file. Process admission is replaced by the test's own Django
assembly; everything after it is real.
"""

# ruff: noqa: F811 -- imported pytest fixtures are injected by name.

import json
from dataclasses import asdict
from uuid import uuid4

import pytest

from parishkit.stewardship.accounts.automation_models import AutomationNotice
from parishkit.stewardship.audit.models import AuditEvent
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.jobs.dispatch import execute_hint
from parishkit.stewardship.jobs.queues import WorkQueue
from parishkit.stewardship.reports.export_models import ExportRequest
from parishkit.stewardship.reports.export_services import TASK_TYPE
from parishkit.stewardship.reports.export_tasks import export_handler

from ..test_financial_answers import CHECK, OPTIONS
from .admin_cli_helpers.family_export import render, reports_root  # noqa: F401
from .admin_cli_helpers.generic import form, generic, out
from .automation_builders import paired
from .response_builders import activate_response_service
from .test_background_grants_postgresql import task_login
from .test_financial_report_postgresql import pledge
from .test_financial_source_postgresql import financial_source
from .test_response_http_postgresql import load_form
from .test_runtime_auth_grants_postgresql import web_login

pytestmark = pytest.mark.django_db(transaction=True)


def count(event_type):
    """How many ``event_type`` events have been recorded."""
    return AuditEvent.objects.filter(event_type=event_type).count()


def exported(run, secret, page, *extra, name="page"):
    """Post a saved page's export form as CSV with ``--out -``.

    Returns (exit code, the page landed on or None, the summary); ``extra``
    holds ``--yes`` or nothing.
    """
    return out(
        run,
        "post",
        "--from",
        run.save(page, name),
        "--form",
        "table-export",
        "--submit",
        "format=csv",
        *extra,
        secret=secret,
    )


def filtered(run, secret, page, *fields):
    """Apply the page's filters: the page drawn again, read with ``--out``."""
    code, landed, summary = out(
        run,
        "post",
        "--from",
        run.save(page, "unfiltered"),
        "--form",
        "table-filters",
        *fields,
        secret=secret,
    )
    assert code == 0, summary
    return landed


def made(landed):
    """The export a posted export form landed on, from its page's arguments."""
    assert landed["page"]["name"] == "report_export", landed["page"]
    return ExportRequest.objects.get(pk=landed["page"]["args"]["request_id"])


def saved(run, secret, export):
    """The ready export's file, saved through its page's Download."""
    code, payload, err = run.raw(
        "post",
        "report_export",
        "--arg",
        f"request_id={export.pk}",
        "--form",
        "export-download",
        "--out",
        "-",
        secret=secret,
    )
    assert code == 0, err
    return payload


def test_a_financial_export_through_post_needs_yes(
    response_service, auth_service, google, reports_root, monkeypatch, tmp_path
):
    """The Financial stewardship page's export form is privileged: without
    --yes nothing is made; with it the page's export is made once, with the
    fresh-gate event and notice; its filters narrow the capture; its file is
    the page's. A read-only session reads nothing and makes nothing."""
    harness = response_service
    financial_source(harness, modules=["financial"], options=map(asdict, OPTIONS))
    harness = activate_response_service(harness)
    with web_login():
        pledge(harness, load_form(harness), shares={CHECK: ""})
    run = generic(auth_service, monkeypatch, tmp_path)
    _, secret, _ = paired(auth_service)
    _, reader, _ = paired(auth_service, scope="read-only")
    code, page, summary = out(run, "get", "financial_report", secret=secret)
    assert code == 0, summary
    assert form(page, "table-export")["confirm"] == "privileged"

    code, landed, summary = exported(run, secret, page)
    assert code == 4 and summary["error"]["code"] == "confirmation_required"
    assert not ExportRequest.objects.exists()
    assert count("automation_fresh_gate") == 0
    code, landed, summary = exported(run, secret, page, "--yes")
    assert code == 0 and summary["outcome"]["result"] == "saved", summary
    export = made(landed)
    assert (export.report, export.format) == ("financial", "csv")
    assert count("export_requested") == 1
    # The session's use is recorded once, in the export's transaction, and
    # its notice names the campaign.
    assert count("automation_fresh_gate") == 1
    assert AutomationNotice.objects.filter(
        kind="fresh_gated", campaign_id=harness.campaign.pk
    ).exists()
    # The same page posted again sends the same request key: the same export.
    code, again, _ = exported(run, secret, page, "--yes")
    assert code == 0 and made(again).pk == export.pk
    assert ExportRequest.objects.count() == 1

    # A filter the page offers narrows the capture as on the page.
    zero = filtered(run, secret, page, "amount=zero")
    code, landed, summary = exported(run, secret, zero, "--yes", name="zero")
    assert code == 0, summary
    assert made(landed).parameters["filters"]["amount"] == "zero"

    # The file: rendered by the real worker, saved through the export's page.
    render(auth_service, reports_root, export.pk)
    body = saved(run, secret, export)
    assert body.startswith(
        b"Report,Financial stewardship detail\r\n"
        b"Families counted,In this campaign today\r\n"
    )

    # A read-only session reads no Family rows and requests nothing.
    gates = count("automation_fresh_gate")
    code, document, summary = out(run, "get", "financial_report", secret=reader)
    assert code == 1 and document is None and summary["error"]["code"] == "denied"
    code, _, summary = exported(run, reader, page, "--yes")
    assert code == 1 and summary["error"]["code"] == "denied"
    assert count("automation_fresh_gate") == gates


def test_the_directory_and_its_mail_merge_through_post_need_yes(
    live_response_service, auth_service, google, reports_root, monkeypatch, tmp_path
):
    """The Campaign Family directory's export form is privileged: the code
    list, and with Include mailing columns the postal mail merge, each made
    with --yes and its fresh-gate event; the Family code reaches only the
    file. A request key used for one export refuses another."""
    harness = live_response_service
    run = generic(auth_service, monkeypatch, tmp_path, harness.rings)
    _, secret, _ = paired(auth_service)
    code, page, summary = out(run, "get", "family_directory", secret=secret)
    assert code == 0, summary
    code, _, summary = exported(run, secret, page)
    assert code == 4 and not ExportRequest.objects.exists()
    code, landed, summary = exported(run, secret, page, "--yes")
    assert code == 0, summary
    directory = made(landed)
    assert directory.report == "family_directory"
    assert harness.code not in json.dumps(landed)
    assert count("automation_fresh_gate") == 1

    # Include mailing columns: the same form posts the mail merge, which
    # lists only Families reached by postal mail (#951).
    mailing = filtered(run, secret, page, "mailing=yes")
    assert form(mailing, "table-export")["hidden"]["mailing"] == "yes"
    code, landed, summary = exported(run, secret, mailing, "--yes", name="mailing")
    assert code == 0, summary
    postal = made(landed)
    assert postal.report == "postal_outreach"
    assert postal.parameters["filters"]["reach"] == "mail"
    assert count("automation_fresh_gate") == 2
    # The directory's request key, posted with the mail merge's filters, is
    # the page's 409: nothing more is made.
    reused = json.loads(json.dumps(mailing))
    form(reused, "table-export")["hidden"]["request_key"] = form(page, "table-export")[
        "hidden"
    ]["request_key"]
    code, _, summary = exported(run, secret, reused, "--yes", name="reused")
    assert code == 1, summary
    assert ExportRequest.objects.count() == 2
    # The refusal comes inside the export's transaction, so the session's
    # use and its notice roll back with it.
    assert count("automation_fresh_gate") == 2
    assert (
        AutomationNotice.objects.filter(
            kind="fresh_gated", campaign_id=harness.campaign.pk
        ).count()
        == 2
    )

    # The codes reach only the file: the worker decrypts them.
    with task_login(ServiceRole.WORKER, exact=True, reconnect=True):
        assert execute_hint(
            directory.task_id,
            queue=WorkQueue.GENERAL,
            worker_id=uuid4(),
            handlers={
                TASK_TYPE: export_handler(
                    store=auth_service.store,
                    root=reports_root,
                    general=harness.rings.general,
                )
            },
        )
    assert harness.code.encode() in saved(run, secret, directory)
