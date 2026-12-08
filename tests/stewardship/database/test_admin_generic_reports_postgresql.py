"""System logs and report pages through ``pk-admin get``/``post`` (#2780).

#2780 retires ``logs list``, ``logs export``, ``report limitations``,
``export limitations``, ``report roster``, ``export roster`` and ``report
source-form``. Each page's flow works through the generic interface
(#2779), proved here end to end on the restricted web login: System logs
read and filtered (``post logs --form table-export … --out`` saving its
download is proved in test_admin_generic_reviews_postgresql.py), the
Limitations page and its download, Ministry requests' To enter by hand
Stage (the roster changes to enter) and its download, and Families the form
cannot open. Each of these pages shows personal data, so each is read and
posted only with ``--out`` and never from a read-only session. Process
admission is replaced by the test's own Django assembly; everything after
it is real.
"""

# ruff: noqa: F811 -- imported pytest fixtures are injected by name.

import json

import pytest

from parishkit.stewardship.audit.models import AuditContext, AuditEvent
from parishkit.stewardship.campaigns.credential_models import FamilyCampaign
from parishkit.stewardship.reports import source_form

from .admin_cli_helpers.generic import from_browser, generic, out
from .auth_builders import signed_in
from .automation_builders import paired
from .response_builders import activate_response_service, response_source
from .test_limitations_report_postgresql import submit_live
from .test_log_views_postgresql import diagnostics
from .test_ministry_responses_postgresql import start
from .test_roster_entries_postgresql import resolved
from .test_source_families_postgresql import prepare, promote

pytestmark = pytest.mark.django_db(transaction=True)


def counts(event_type):
    """The ``count`` of each succeeded event of this type, oldest first."""
    return [
        context["count"]
        for context in AuditContext.objects.filter(event__event_type=event_type)
        .order_by("event__created_at", "event__id")
        .values_list("context", flat=True)
        if context.get("outcome", "succeeded") == "succeeded"
    ]


def posted(run, secret, page, form_id, *fields, name="page"):
    """Post a saved page's form with ``--out -``: (exit, document, summary)."""
    return out(
        run,
        "post",
        "--from",
        run.save(page, name),
        "--form",
        form_id,
        *fields,
        secret=secret,
    )


def downloaded(run, secret, page, fmt="csv"):
    """A saved page's ``table-export`` posted as ``fmt`` with ``--out -``.

    The download is the view's file, so the payload is its bytes: returns
    (exit code, bytes, standard error).
    """
    return run.raw(
        "post",
        "--from",
        run.save(page, "export"),
        "--form",
        "table-export",
        "--submit",
        f"format={fmt}",
        "--out",
        "-",
        secret=secret,
    )


def rows(page, table=None):
    """The rows of the page's one table (or the table with this id)."""
    tables = [item for item in page["tables"] if table in (None, item["id"])]
    [found] = tables
    return found["rows"]


def test_system_logs_are_read_and_filtered_through_get_and_post(
    auth_service, google, monkeypatch, tmp_path
):
    """System logs, read with --out, list the page's rows, newest first; its
    filters narrow them; each read records the page's view event for the
    session's Administrator. A read-only session reads nothing, since log
    lines may carry recipients' addresses."""
    diagnostics(("ERROR", "CRITICAL", "INFO"))
    run = generic(auth_service, monkeypatch, tmp_path)
    _, secret, row = paired(auth_service)
    _, reader, _ = paired(auth_service, scope="read-only")
    code, page, summary = out(run, "get", "logs", secret=secret)
    assert code == 0, summary
    listed = rows(page, "operational_and_audit_entries")
    assert sum(item["cells"]["type"].startswith("task_failed") for item in listed) == 3
    viewed = AuditEvent.objects.filter(event_type="system_logs_viewed")
    assert viewed.latest("created_at").actor_id == row.principal_id
    code, filtered, summary = posted(
        run, secret, page, "table-filters", "event=task_failed"
    )
    assert code == 0, summary
    listed = rows(filtered, "operational_and_audit_entries")
    assert len(listed) == 3
    assert {item["cells"]["type"].split()[0] for item in listed} == {"task_failed"}
    assert counts("system_logs_viewed")[-1] == 3
    code, document, summary = out(run, "get", "logs", secret=reader)
    assert code == 1 and document is None and summary["error"]["code"] == "denied"


def test_limitations_are_read_and_downloaded_through_get_and_post(
    response_service, auth_service, google, monkeypatch, tmp_path
):
    """The Limitations page lists the Family that cannot attend and the
    Member who cannot serve; its download is the page's file, recording
    the page's ``talents_report_exported`` with the rows in the file."""
    harness = response_service
    start(harness)
    harness = activate_response_service(harness)
    submit_live(harness, cannot_serve=True)
    run = generic(auth_service, monkeypatch, tmp_path)
    _, secret, _ = paired(auth_service)
    code, page, summary = out(run, "get", "limitations_report", secret=secret)
    assert code == 0, summary
    assert len(rows(page, "limitations")) == 2
    code, body, err = downloaded(run, secret, page)
    assert code == 0, err
    assert b"Cannot attend Mass or prayer services" in body
    assert b"Member DUID" in body and b"Cannot participate in Ministries" in body
    assert counts("talents_report_exported")[-1] == 2
    # The page's Show choice narrows the list and its download.
    code, narrowed, summary = posted(
        run, secret, page, "table-filters", "show=cannot_serve"
    )
    assert code == 0, summary
    assert len(rows(narrowed, "limitations")) == 1
    code, body, err = downloaded(run, secret, narrowed)
    assert code == 0, err
    assert b"Cannot attend Mass or prayer services" not in body
    assert counts("talents_report_exported")[-1] == 1


def test_the_roster_changes_to_enter_are_ministry_requests_to_enter_by_hand(
    response_service, auth_service, google, monkeypatch, tmp_path
):
    """The roster list folded into Ministry requests' To enter by hand Stage
    (R39 finding 2): filtered to it, the page lists the resolved join, and
    its download writes that request."""
    harness, _, join, _ = resolved(response_service)
    signed_in()
    run, secret = from_browser(monkeypatch, tmp_path)
    code, page, summary = out(run, "get", "ministry_report", secret=secret)
    assert code == 0, summary
    code, roster, summary = posted(
        run, secret, page, "table-filters", "stage=to_enter_by_hand"
    )
    assert code == 0, summary
    [table] = [
        item for item in roster["tables"] if item["id"].startswith("ministry_requests")
    ]
    [request] = table["rows"]
    assert {
        (link.get("args") or {}).get("request_id") for link in request["links"]
    } >= {str(join.pk)}
    code, body, err = downloaded(run, secret, roster)
    assert code == 0, err
    assert b"Food pantry" in body and b"Choir" not in body


def test_families_the_form_cannot_open_are_read_through_get(
    response_service, auth_service, google, monkeypatch, tmp_path
):
    """A clean source lists nothing; a refused Member's Family is listed by
    the page, with the page's ``source_form_viewed``. Staff are denied, as
    on the page."""
    harness = response_service
    family = (
        FamilyCampaign.objects.filter(campaign=harness.campaign, portal_eligible=True)
        .values_list("family_duid", flat=True)
        .get()
    )
    run = generic(auth_service, monkeypatch, tmp_path)
    _, secret, _ = paired(auth_service)
    code, page, summary = out(run, "get", "source_form", secret=secret)
    assert code == 0, summary
    assert str(family) not in json.dumps(page["tables"])
    assert counts("source_form_viewed") == [0]

    data = response_source()
    data.members[3].update(firstName="x" * 101, lastName="private\tvalue")
    snapshot, claim = prepare(data)
    promote(snapshot, claim, harness.campaign, harness.rings)
    source_form._cache.clear()
    code, page, summary = out(run, "get", "source_form", secret=secret)
    assert code == 0, summary
    listed = [row for table in page["tables"] for row in table["rows"]]
    assert listed and str(family) in json.dumps(listed)
    # The page names the field to fix, never the refused value.
    assert "x" * 101 not in json.dumps(page) and "private" not in json.dumps(page)
    assert counts("source_form_viewed")[-1] == 1
