"""An empty review worklist says so once and offers no export of nothing (#3427).

UI-R-031: the empty table's own row says why it is empty, so the count line
above it no longer also says "No rows". UI-R-013: while there is nothing to
export, Export XLSX, CSV and PDF are unavailable, focusable and described by
the reason "Nothing to export yet.", and they follow the list as it fills.
A direct or stale post of an empty export is still answered with a file
holding only the headings, as before.
"""

import csv
import io
from dataclasses import replace
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest
from django.template.loader import render_to_string

from parishkit.stewardship.accounts.policy import Principal
from parishkit.stewardship.pipeline import Stage
from parishkit.stewardship.reports import (
    census_change_views,
    information_worklist,
    limitation_views,
    ministry_followup_exports,
    pledge_review_views,
)
from parishkit.stewardship.reports.ministry_worklist import WorklistQuery
from parishkit.stewardship.web.tables import paginate

from .financial_factory import configuration as configuration_values
from .test_review_worklist import rows
from .test_roster import request_row, requests_worklist

NOW = datetime(2054, 10, 5, 12, tzinfo=UTC)
REASON = "Nothing to export yet."

# Each worklist's export pane, its row's name and the context that says
# whether its list is empty: a table (census, limitations, pledges) or the
# worklist's own export_empty (Additional information, Ministry requests).
PANES = [
    ("census-worklist-export.html", "census", "table"),
    ("limitations-worklist-export.html", "limitations", "table"),
    ("pledges-export.html", "pledges", "table"),
    ("information-worklist-export.html", "information", "worklist"),
    ("ministry-worklist-export.html", "followup", "worklist"),
]


def pane(template, kind, empty, **context):
    """``template`` rendered for a list that is ``empty`` or not."""
    worklist = SimpleNamespace(testing=False, export_empty=empty)
    values = {
        "csrf_token": "x",
        "w": worklist,
        "table": SimpleNamespace(empty=empty if kind == "table" else None),
        "mutable": True,
        "total": 0 if empty else 1,
        "export_pdf_limit": 1000,
    }
    return render_to_string(f"stewardship/{template}", values | context)


def buttons(html, name):
    """The export row's buttons: the data-table-sync node each view redraws."""
    start = html.index(f'id="{name}-export-buttons"')
    return html[start : html.index("</span>", start)]


@pytest.mark.parametrize("template,name,kind", PANES)
def test_an_empty_list_offers_no_export_and_says_why(template, name, kind):
    """Every button is drawn unavailable as UI-R-013 asks: a type="button"
    (it never posts) with aria-disabled (it stays in the tab order),
    described by the reason line under the row; both are data-table-sync
    nodes, so an in-place answer with rows brings the exports back."""
    html = pane(template, kind, True)
    row = buttons(html, name)
    assert row.startswith(f'id="{name}-export-buttons" data-table-sync>')
    assert row.count("<button") == 3
    assert row.count('type="button"') == 3 and 'type="submit"' not in row
    assert row.count('aria-disabled="true"') == 3
    assert row.count(f'aria-describedby="{name}-export-empty"') == 3
    assert 'name="format"' not in row and " disabled" not in row
    reason = f'<p class="help" id="{name}-export-empty" data-table-sync>{REASON}</p>'
    assert reason in html
    # The reason sits right under the row, before its reserved status line.
    assert html.index(reason) < html.index(f'id="{name}-export-status"')


@pytest.mark.parametrize("template,name,kind", PANES)
def test_a_list_with_rows_offers_its_exports(template, name, kind):
    """With rows, the buttons post their format and the reason line is drawn
    hidden and empty, ready for an in-place answer that empties the list."""
    html = pane(template, kind, False)
    row = buttons(html, name)
    assert row.count('type="submit"') == 3 and "aria-disabled" not in row
    assert row.count('name="format"') == 3
    hidden = f'<p class="help" id="{name}-export-empty" data-table-sync hidden></p>'
    assert hidden in html
    assert REASON not in html


@pytest.mark.parametrize("count,limited", [(1000, False), (1001, True)])
def test_census_changes_offers_no_pdf_it_would_refuse(count, limited):
    """From one change more than a PDF takes, Export PDF is drawn unavailable
    and the line under the row says why; CSV and XLSX stay (#4464)."""
    table = SimpleNamespace(empty=False, count=count)
    html = pane("census-worklist-export.html", "table", False, table=table)
    row = buttons(html, "census")
    assert row.count("<button") == 3
    pdf = next(part for part in row.split("<button") if 'value="pdf"' in part)
    assert (" disabled" in pdf) is limited
    assert ("census-export-pdf-limit" in pdf) is limited
    assert row.count(" disabled") == limited
    line = '<p class="help" id="census-export-pdf-limit" data-table-sync'
    words = (
        ">Export PDF is limited to 1,000 changes: choose CSV or XLSX, or narrow"
        " the filters.</p>"
    )
    assert line + (words if limited else " hidden></p>") in html


def test_an_empty_list_held_by_other_work_gives_both_reasons():
    """Additional information's exports while other campaign work holds them
    and nothing is listed name both reasons."""
    html = pane("information-worklist-export.html", "worklist", True, mutable=False)
    row = buttons(html, "information")
    describedby = 'aria-describedby="information-locked information-export-empty"'
    assert row.count(describedby) == 3


@pytest.mark.parametrize(
    "empty,mutable,unavailable,described",
    [
        (True, True, True, True),
        (False, True, False, False),
        (False, False, True, False),
        (True, False, True, True),
    ],
)
def test_the_history_box_follows_the_exports(empty, mutable, unavailable, described):
    """Additional information's history box changes nothing while the list
    is empty, so it stays in place, unavailable and described by the same
    reason (UI-R-014); data-sync-disabled lets an in-place answer change
    that without losing the reader's tick."""
    html = pane("information-worklist-export.html", "worklist", empty, mutable=mutable)
    start = html.index('id="information-export-history"')
    box = html[start : html.index(">", start)]
    assert "data-sync-disabled" in box
    assert (" disabled" in box) is unavailable
    assert ('aria-describedby="information-export-empty"' in box) is described


def test_a_row_without_empty_draws_no_reason_line():
    """An export row that never follows a list (every other export) keeps its
    old markup: no reason line, no sync of its own."""
    html = render_to_string(
        "stewardship/census-worklist-export.html",
        {"csrf_token": "x", "table": SimpleNamespace(empty=None)},
    )
    assert "census-export-empty" not in html
    assert 'id="census-export-buttons">' in html


def test_only_a_first_page_with_no_rows_is_empty():
    """A page past the end of a list with rows is not an empty list."""
    first = paginate([], {"size": "25"})
    assert first.empty
    # A windowed table's page past its end: no rows here, rows before it.
    assert not replace(first, number=2).empty
    assert not paginate(rows(), {"size": "25"}).empty


@pytest.mark.parametrize(
    "stage,counts,shown,empty",
    [
        # To review and Ignored export both, so either is empty only when
        # both stages are.
        (Stage.TO_REVIEW.value, {Stage.IGNORED.value: 2}, [], False),
        (Stage.IGNORED.value, {Stage.TO_REVIEW.value: 1}, [], False),
        (Stage.TO_REVIEW.value, {Stage.TO_HANDLE.value: 4}, [], True),
        # Any other Stage exports exactly the rows it lists.
        (Stage.TO_HANDLE.value, {Stage.TO_REVIEW.value: 1}, [], True),
        (Stage.TO_HANDLE.value, {Stage.TO_HANDLE.value: 1}, [{"id": "1"}], False),
        # History exports every request, current or not, though its table
        # lists only the ones no longer current.
        (Stage.HISTORY.value, {Stage.TO_REVIEW.value: 1}, [], False),
        (Stage.HISTORY.value, {Stage.HISTORY.value: 2}, [{"id": "1"}], False),
        (Stage.HISTORY.value, {}, [], True),
    ],
)
def test_additional_information_follows_what_its_file_holds(
    stage, counts, shown, empty
):
    """Additional information's file is empty when its export filters
    (EXPORT_FILTERS) select nothing, not only when the table is."""
    table = paginate(shown, {"size": "25"})
    assert information_worklist.nothing_to_export(stage, counts, table) is empty


def test_ministry_requests_follow_the_whole_selection():
    """Ministry requests' file is the view's whole selection: nothing at
    the Stage chosen is nothing to export."""
    assert requests_worklist([]).export_empty is True
    assert requests_worklist([request_row()]).export_empty is False


def headings_only(body):
    """The CSV's rows, which must be the heading row alone."""
    lines = list(csv.reader(io.StringIO(body.decode("utf-8-sig"))))
    return [line for line in lines if line]


def stub_reads(monkeypatch, module, *, date_format="us_long"):
    """Stand in for the database reads a file's frame makes; the campaign's
    commitment period is the year 2055."""
    parish = SimpleNamespace(name="Sample Parish", date_format=date_format)
    configuration = Mock()
    chosen = configuration.objects.select_related.return_value.get.return_value
    chosen.active_configuration.parish = parish
    campaign = Mock()
    found = campaign.objects.select_related.return_value.get.return_value
    found.active_configuration.name = "Renewal"
    found.active_configuration.values = configuration_values()
    monkeypatch.setattr(module, "SystemConfiguration", configuration)
    if hasattr(module, "Campaign"):
        monkeypatch.setattr(module, "Campaign", campaign)
    monkeypatch.setattr(module, "database_now", lambda: NOW)
    if hasattr(module, "link_families"):
        monkeypatch.setattr(module, "link_families", lambda *args: None)
    if hasattr(module, "with_data_time"):
        monkeypatch.setattr(module, "with_data_time", lambda metadata: metadata)


# Each stream's file writer, the empty list it is given and its CSV's
# heading rows (Limitations' file holds its two tables, each headed).
EMPTY_FILES = [
    (census_change_views, {"rows": []}, 1),
    (limitation_views, {"members": [], "families": [], "contributions": []}, 2),
    (pledge_review_views, [], 1),
]


@pytest.mark.parametrize("module,nothing,headed", EMPTY_FILES)
def test_an_empty_list_posted_anyway_downloads_its_headings(
    monkeypatch, module, nothing, headed
):
    """A stale page or hand-made post for an empty list (the page offers no
    export then) still gets a well-formed file in every format: the CSV is
    its heading rows alone, the XLSX a workbook and the PDF a document."""
    stub_reads(monkeypatch, module)

    def arguments(fmt):
        """``export_body``'s arguments for the empty list in ``fmt``."""
        return uuid4(), nothing, fmt, ZoneInfo("UTC")

    lines = headings_only(module.export_body(*arguments("csv")))
    assert len(lines) == headed and all(all(line) for line in lines)
    assert module.export_body(*arguments("xlsx")).startswith(b"PK")
    assert module.export_body(*arguments("pdf")).startswith(b"%PDF-")


def test_an_empty_ministry_selection_downloads_its_headings(monkeypatch):
    """Ministry requests' file for an empty selection is its headings alone
    in the CSV, and a well-formed XLSX and PDF."""
    patch = monkeypatch.setattr
    metadata = {"name": "Renewal", "source_as_of": NOW}
    selection = {"rows": [], "total": 0, "metadata": metadata}
    patch(ministry_followup_exports, "read_rows", lambda *args, **kw: selection)
    patch(ministry_followup_exports, "request_contacts", lambda *a, **kw: {})
    patch(ministry_followup_exports, "family_keys", lambda rows: None)
    stub_reads(monkeypatch, ministry_followup_exports)
    principal = Principal(uuid4(), frozenset({"staff"}), frozenset())
    query = WorklistQuery(stage="all")

    def body(fmt):
        """The file in ``fmt``, with its progress."""
        progress = {}
        made = ministry_followup_exports.export_body(
            uuid4(), query, principal, fmt, ZoneInfo("UTC"), progress
        )
        assert progress["count"] == 0
        return made

    lines = headings_only(body("csv"))
    assert len(lines) == 1 and all(lines[0])
    assert body("xlsx").startswith(b"PK")
    assert body("pdf").startswith(b"%PDF-")


def test_an_empty_ministry_export_post_answers_with_its_headings(monkeypatch):
    """The export address itself, posted for a view that selects nothing
    (a stale page, ``pk-admin post`` or a hand-made form), answers 200
    with the CSV's heading row: never an error, never a broken download."""
    from django.http import HttpResponse
    from django.test import RequestFactory

    from parishkit.stewardship.reports.ministry_followup import FollowupQuery
    from parishkit.stewardship.reports.response_metrics import ResponseScope

    patch = monkeypatch.setattr
    metadata = {"name": "Renewal", "source_as_of": NOW}
    selection = {"rows": [], "total": 0, "metadata": metadata}
    for name in ("runtime", "_principal", "admit_report_read", "_audit"):
        patch(ministry_followup_exports, name, Mock())
    patch(ministry_followup_exports, "counted_now", ResponseScope)
    patch(ministry_followup_exports, "followup_page", lambda *a, **kw: selection)
    patch(ministry_followup_exports, "place", lambda found, principal: found)
    patch(ministry_followup_exports, "request_contacts", lambda *a, **kw: {})
    patch(ministry_followup_exports, "family_keys", lambda rows: None)
    stub_reads(monkeypatch, ministry_followup_exports)
    patch(
        ministry_followup_exports,
        "campaign_response",
        lambda request, campaigns, **options: HttpResponse(
            b"".join(options["open_content"]())
        ),
    )
    values = FollowupQuery().form_values() | {"format": "csv", "timezone": "UTC"}
    response = ministry_followup_exports.export(
        RequestFactory().post("/", values), uuid4()
    )
    assert response.status_code == 200
    lines = headings_only(response.content)
    assert len(lines) == 1 and lines[0][0]
