"""The Response dashboard's Export form through ``pk-admin get``/``post``
(#2780).

#2780 retired ``export create``, whose PNG chart no page offers, with no
replacement (Administrator, 2026-12-07). The dashboard's own Export form
requests the participation export, proved here on the restricted web
login over the report workspace's complete census capture, whose
generation the dashboard shows under Including Families that left
(``scope=historical``). The export's own page, followed and saved through
``get`` and ``post``, is test_admin_generic_exports_postgresql.py's.
Process admission is replaced by the test's own Django assembly;
everything after it is real.
"""

# ruff: noqa: F811 -- imported pytest fixtures are injected by name.

import pytest

from parishkit.stewardship.audit.models import AuditContext
from parishkit.stewardship.reports.export_models import ExportRequest

from .admin_cli_helpers.generic import from_browser
from .test_admin_generic_postgresql import form
from .test_family_mail_preparation_postgresql import family_mail  # noqa: F401
from .test_report_selection_postgresql import pointer
from .test_report_workspace_postgresql import http_scenario  # noqa: F401

pytestmark = pytest.mark.django_db(transaction=True)


def test_the_dashboard_s_export_form_requests_a_participation_export(
    http_scenario, monkeypatch, tmp_path
):
    """The dashboard, read with ``get``, draws its Export form with the
    generation and a request key; posting it with a format requests the
    page's participation export, with the page's event, landing on the
    export's page, and the same drawn form again is that export."""
    setup, _ = http_scenario
    facts = setup[2]
    # The dashboard selects the scenario's generation, as the workspace
    # tests do.
    pointer(facts)
    run, secret = from_browser(monkeypatch, tmp_path)
    code, page, _ = run("get", "response_dashboard", "scope=historical", secret=secret)
    assert code == 0, page
    drawn = form(page, "participation-download")
    assert drawn["hidden"]["fact_set_id"] == str(facts.pk)
    assert {item["value"] for item in drawn["submitters"]} >= {"csv", "xlsx", "pdf"}
    argv = (
        "post",
        "--from",
        run.save(page, "dashboard"),
        "--form",
        "participation-download",
        "--submit",
        "format=csv",
    )
    code, landed, _ = run(*argv, secret=secret)
    assert code == 0 and landed["page"]["name"] == "report_export", landed
    [request] = ExportRequest.objects.all()
    assert (request.report, request.format, request.fact_set_id) == (
        "participation",
        "csv",
        facts.pk,
    )
    assert str(request.request_key) == drawn["hidden"]["request_key"]
    assert [
        context["outcome"]
        for context in AuditContext.objects.filter(
            event__event_type="export_requested"
        ).values_list("context", flat=True)
    ] == ["started"]
    code, again, _ = run(*argv, secret=secret)
    assert code == 0, again
    assert ExportRequest.objects.count() == 1
