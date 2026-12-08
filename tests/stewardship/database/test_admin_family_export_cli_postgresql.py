"""The Ministry list and Additional information export commands (ADM-11 PR 8e).

Process admission is replaced by the test's own Django assembly; everything
after it is the real command line on the restricted web login. Each command
creates the export record its page's form creates, through the page's own
service, with the same ``export_requested`` event; its rows reach only the
file, which the real worker renders and the export's own page saves
(``pk-admin post --out``). One Ministry's join or leave list, and the
information export's submitted-date filters, are command only until the
Administrator decides (#2780); ``export financial``, ``export directory``
and ``export postal`` were retired, since their pages' forms do each
(test_admin_generic_family_exports_postgresql.py).
"""

from uuid import uuid4

import pytest
from django.urls import reverse

from parishkit.stewardship.audit.models import AuditContext
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.reports.export_models import ExportRequest

from .admin_cli_helpers.family_export import render, reports_root  # noqa: F401
from .admin_cli_helpers.generic import form, generic
from .admin_cli_helpers.report import cli  # noqa: F401
from .auth_builders import signed_in
from .test_background_grants_postgresql import task_login
from .test_export_views_postgresql import post
from .test_ministry_reports_postgresql import setup as ministry_setup

pytestmark = pytest.mark.django_db(transaction=True)


def requested():
    """Each ``export_requested`` event's context members, in order."""
    return [
        frozenset(context)
        for context in AuditContext.objects.filter(event__event_type="export_requested")
        .order_by("event__created_at")
        .values_list("context", flat=True)
    ]


def count(event_type):
    """How many ``event_type`` events have been recorded."""
    from parishkit.stewardship.audit.models import AuditEvent

    return AuditEvent.objects.filter(event_type=event_type).count()


def test_ministry_and_information_exports(
    response_service,
    google,
    cli,  # noqa: F811
    reports_root,  # noqa: F811
    settings,
    monkeypatch,
    tmp_path,
):
    """A Ministry list and the information queue."""
    from parishkit.stewardship.reports.information import InformationQuery
    from parishkit.stewardship.reports.information_worklist import WorklistQuery

    harness = ministry_setup(response_service)
    browser, _ = signed_in()
    run = cli()
    base = ("--format", "csv", "--timezone", "UTC")
    cases = {
        "join": (
            "export",
            "ministry",
            *base,
            "--ministry",
            "9",
            "--requests",
            "join",
            "--filter",
            "history=all",
        ),
        "information": ("export", "information", *base, "--history"),
    }
    made = {}
    for name, argv in cases.items():
        code, document = run(*argv)
        assert code == 0, (name, document)
        assert document["result"]["created"], name
        made[name] = ExportRequest.objects.get(pk=document["result"]["export"]["id"])
        assert made[name].campaign_id == harness.campaign.pk
    assert len(requested()) == 2
    # The pages' forms for the same selections make the same records: the
    # same parameters, and the same export_requested context members.
    # (One Ministry's join list has no page form since #1157.)
    forms = {
        "information": (
            reverse("admin:information_export"),
            InformationQuery().form_values() | {"history": "yes"},
        ),
    }
    for name, (route, fields) in forms.items():
        fields = fields | dict(
            format="csv", browser_timezone="UTC", request_key=str(uuid4())
        )
        with task_login(ServiceRole.WEB, exact=True, reconnect=True):
            assert post(browser, route, fields).status_code == 302, name
        page = ExportRequest.objects.get(request_key=fields["request_key"])
        for field in ("report", "campaign_id", "parameters", "format"):
            assert getattr(page, field) == getattr(made[name], field), (name, field)
        contexts = requested()
        assert contexts[-1] == contexts[list(cases).index(name)], name
    assert len(requested()) == 3
    assert count("admin_cmd_export_ministry") == 1
    assert count("admin_cmd_export_information") == 1

    # The worklist's Stage (#1735) is the export pane's follow-up filters:
    # To handle exports the requests whose follow-up is needed, not done.
    code, document = run("export", "information", *base, "--stage", "to_handle")
    assert code == 0 and document["result"]["created"], document
    staged = ExportRequest.objects.get(pk=document["result"]["export"]["id"])
    # What the worklist's export pane posts for To handle, unsorted.
    pane = WorklistQuery.parse({"stage": "to_handle"}).export_values("")
    fields = pane | dict(
        format="csv",
        browser_timezone="UTC",
        request_key=str(uuid4()),
    )
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        assert (
            post(browser, reverse("admin:information_export"), fields).status_code
            == 302
        )
    page = ExportRequest.objects.get(request_key=fields["request_key"])
    assert page.parameters == staged.parameters
    assert len(requested()) == 5

    # The join list's file: rendered, then saved through the export's page
    # (``pk-admin post --out``), never printed.
    render(run.service, reports_root, made["join"].pk)
    pages = generic(settings.STEWARDSHIP_AUTH_RUNTIME, monkeypatch, tmp_path)
    code, page, _ = pages(
        "get", "report_export", f"request_id={made['join'].pk}", secret=run.secret
    )
    assert code == 0 and form(page, "export-download")["available"], page
    assert "Example" not in str(page) and "@" not in str(page)
    code, body, err = pages.raw(
        "post",
        "--from",
        pages.save(page, "join"),
        "--form",
        "export-download",
        "--out",
        "-",
        secret=run.secret,
    )
    assert code == 0 and body, err
    # The command line runner's admission comes back for the commands below.
    cli()

    # The pages' refusals: the removed summary export (no Ministry, #1126),
    # a lone --requests or --ministry, a Ministry outside the page's range,
    # a search.
    for argv in (
        ("export", "ministry", *base),
        ("export", "ministry", *base, "--requests", "join"),
        ("export", "ministry", *base, "--ministry", "9"),
        ("export", "ministry", *base, "--ministry", "0", "--requests", "join"),
        (
            "export",
            "ministry",
            *base,
            "--ministry",
            "9",
            "--requests",
            "join",
            "--filter",
            "size=25",
        ),
        ("export", "information", *base, "--filter", "search=Example"),
        # A worklist Stage stands for the follow-up filters (#1735).
        (
            "export",
            "information",
            *base,
            "--stage",
            "to_review",
            "--filter",
            "needed=yes",
        ),
    ):
        code, document = run(*argv)
        assert code == 1 and document["error"]["code"] == "invalid", argv
    # A Ministry the campaign does not offer: a bad selection, and nothing
    # is created.
    code, document = run(
        "export", "ministry", *base, "--ministry", "123", "--requests", "join"
    )
    assert code == 1 and document["error"]["code"] == "invalid"
    assert len(requested()) == 5
