"""Past campaigns (#1018, slice 4), as its view renders it.

Every figure is invented. ``/past-campaigns`` lists a final 2026 and a
partial 2025; its Review posts to the real ``review/`` address, which the
fixture server answers as the view does, with the review dialog's card (a
Review card that replaces 2025, #750); the dialog's Apply posts to
``imports/``, which redirects to ``-done`` (2025 replaced). Its Remove
dialog posts to ``removal/`` and redraws from a page without 2025; on
``-apply`` both regions redraw from ``-done`` instead. ``-already`` answers
its Review with a file already imported (Apply unavailable, with the reason),
``-long-name`` with the Review card of a file whose long name has no space
to break at (#3072), ``-refused`` with the located problems as the
dialog's refusal, ``-too-large`` with the page again, its file field
marked too large (the server's own size check, 400), ``-year`` has Review
unavailable for an unresolvable year, and ``-empty`` has nothing imported.
Every page offers a partial campaign archive download (#1018 part (a))
except ``-archive-closed``, which offers a campaign closed before its end
date its final archive at once, ``-archive-unavailable``, which says why it
cannot be made yet, and ``-archive-tomorrow``, a campaign closed today with a
response today, and ``-archive-late``, a final archive that runs past the
end date to the newest response Staff entered after the close (#2298).
``CLASSIC`` is the imported years' action table alone on the classic base
(admin-base.html, ``CLASSIC_PAGE``), for tests of a classic table since the
page itself converted (#3072): one icon button a row, and columns that never
wrap, so at 320 px it scrolls sideways with its Actions column pinned.
``POSTS`` lists the POST answers, filled in by ``components``.
"""

from dataclasses import replace
from datetime import UTC, date, datetime
from decimal import Decimal
from types import SimpleNamespace
from uuid import UUID

from django.template import engines
from django.template.loader import render_to_string
from django.urls import reverse

from parishkit.stewardship.reports import past_campaign_views as views
from parishkit.stewardship.reports.archive_exports import (
    CLOSED_TODAY,
    NO_RESPONSE,
    ArchiveOffer,
)
from parishkit.stewardship.web.tables import whole_table

PAGE = "/past-campaigns"
REVIEW = reverse("admin:past_campaign_review")
APPLY = reverse("admin:past_campaign_import")
REMOVE = reverse("admin:past_campaign_removal")
REFUSED_REVIEW = REVIEW + "?refused"
ALREADY_REVIEW = REVIEW + "?already"
TOO_LARGE_REVIEW = REVIEW + "?too-large"
LONG_NAME_REVIEW = REVIEW + "?long-name"
# A file name as long as an old system's export can make one, with no space
# for a line to break at.
LONG_NAME = (
    "Stewardship_Archive_2025_FINAL_corrected_v3_exported_from_the_old_system.xlsx"
)
PREVIEW = UUID(int=1)
APPLIED = UUID(int=2)
ADMIN = UUID(int=3)
DONE = f"{PAGE}-done"
REMOVED = f"{PAGE}-removed"
# The fixtures' file limit, so a small test file counts as too large.
MAX_BYTES = 2048
POSTS = {}
CLASSIC = f"{PAGE}-classic"
# The imported years and their Remove dialog on admin-base.html. Every cell
# is .nowrap (the classic main breaks words anywhere), so the table stays
# wider than a phone's box.
CLASSIC_PAGE = (
    "{% extends 'stewardship/admin-base.html' %}{% load stewardship %}"
    "{% block title %}Past campaigns{% endblock %}{% block content %}"
    "<h1>Past campaigns</h1>"
    '<div id="classic-years" data-table-region data-refresh-url="{{ page }}">'
    '<form method="post" action="{{ removal }}" id="classic-actions"'
    " data-row-actions>{% csrf_token %}</form>"
    '<div class="table-scroll" tabindex="0" role="region"'
    ' aria-labelledby="classic-caption"><table class="data-table">'
    '<caption id="classic-caption">Imported campaigns</caption><thead><tr>'
    '<th scope="col" class="nowrap">Year</th>'
    '<th scope="col" class="nowrap">Campaign</th>'
    '<th scope="col" class="nowrap">Day 1</th>'
    '<th scope="col" class="nowrap">Families responded</th>'
    '<th scope="col" class="nowrap">Annual pledges</th>'
    '<th scope="col">Actions</th></tr></thead><tbody>'
    "{% for row in table.rows %}<tr>"
    '<th scope="row" class="nowrap">{{ row.label }}</th>'
    '<td class="nowrap">{{ row.archive.campaign_name }}</td>'
    '<td class="nowrap">{{ row.day_1 }}</td>'
    '<td class="numeric nowrap">{{ row.families }}</td>'
    '<td class="numeric nowrap">{{ row.pledged }}</td>'
    # A Django tag must stay on one line, so each is one string.
    "{% table_actions name=row.label delete=row.remove_value"
    ' confirm="classic-remove" field="archive" verb="remove" post=removal %}'
    "</tr>{% endfor %}</tbody></table></div>"
    '{% include "stewardship/components/confirm-dialog.html"'
    ' with dialog_id="classic-remove" form_id="classic-actions"'
    ' fallback="classic-caption" title_one="Remove {name}?"'
    ' title_many="Remove {count} years?"'
    ' body="Its figures are deleted." accept="Remove"'
    ' done_one="Removed {name}." done_many="Removed {count} years." %}'
    "</div>{% endblock %}"
)
# This campaign's archive: a partial download through day 9; a campaign
# closed before its end date, final at once through its last full day
# (Administrator decision, 2026-10-13); and one no Family has answered.
OFFER = ArchiveOffer(
    None,
    campaign_id=UUID(int=4),
    campaign_name="Stewardship 2027",
    year=2027,
    cutoff_date=date(2026, 10, 12),
    day=9,
    end_date=date(2026, 11, 30),
    fact_set_id=UUID(int=5),
)
CLOSED = replace(OFFER, final=True)
UNAVAILABLE = replace(OFFER, reason=NO_RESPONSE, fact_set_id=None)
# Closed today with a response today: final only tomorrow (review, 2026-10-13).
TOMORROW = replace(CLOSED, reason=CLOSED_TODAY, fact_set_id=None)
# Responses entered after the close (#2298): through the newest one's day,
# past the end date.
LATE = replace(CLOSED, cutoff_date=date(2026, 12, 3), day=61)


def archive(year, *, final=True, pk=None, state="active", **fields):
    """One import as the page reads it."""
    values = {
        "pk": pk or UUID(int=year),
        "campaign_year": year,
        "campaign_name": f"Stewardship {year}",
        "file_name": f"stewardship-{year}.xlsx",
        "checksum": f"{year:x}".rjust(64, "a"),
        "state": state,
        "version": 2,
        "is_final": final,
        "start_date": date(year - 1, 9, 14),
        "last_submission_date": date(year - 1, 11, 30),
        "days": 78,
        "families_responded": 812,
        "annual_pledged": Decimal("1234567.50"),
        "active_families": 1480,
        "active_families_provenance": (
            "Families issued <campaign> codes, from an invented snapshot"
        ),
        "source_system": "An invented old system",
        "dedup_rule": "Each Family's last submission",
        "notes": {"note.01": "Converted from invented exports"},
        "family_rows_kept": True,
        "imported_by_id": ADMIN,
        "imported_at": datetime(2026, 10, 1, 14, 5, tzinfo=UTC),
        "removed_by_id": None,
        "removed_at": None,
        "created_at": datetime(2026, 10, 11, 14, tzinfo=UTC),
    }
    return SimpleNamespace(**(values | fields))


def context_for(active, **extra):
    """The template's context for these imports, as ``views._render`` builds it."""
    emails = {ADMIN: "admin@example.org"}
    rows = [views._row(row, emails) for row in active]
    return {
        "table": whole_table(rows, sorting=views.SORTING, sort="-year"),
        "refresh_url": REMOVED,
        "year_problem": None,
        "max_bytes": MAX_BYTES,
        "archive": OFFER,
        "request_key": UUID(int=6),
    } | extra


def components(context, admin):
    """The page in each state its tests need."""
    final = archive(2026)
    partial = archive(2025, final=False)
    reviewed = archive(2025, pk=PREVIEW, state="pending", file_name="corrected.xlsx")
    replaced = archive(2025, pk=APPLIED, imported_at=datetime(2026, 10, 11, tzinfo=UTC))

    def page(values, action=None):
        """Render the page; ``action`` replaces the Review form's address."""
        html = render_to_string(
            "stewardship/past-campaigns.html",
            context | {"admin_chrome": admin} | values,
        )
        if action:
            html = html.replace(f'action="{REVIEW}"', f'action="{action}"')
        return "text/html", html

    def answer(**values):
        """The Review's answer in the dialog, as ``views._answer`` draws it."""
        return render_to_string(
            "stewardship/past-campaigns-review.html",
            {"card": None, "problems": [], "more_problems": 0} | values,
        )

    card = {
        "archive": reviewed,
        "action": "replace",
        "current": partial,
        "current_by": "admin@example.org",
        "replace_blocked": False,
        "day_1": "September 14, 2024",
        "last_day": "November 30, 2024",
        "families": "812",
        "pledged": "$1,234,567.50",
        "active": "1,480",
        "notes": views.note_rows(reviewed)
        + [("note.02", "Envelope 12345 was merged into another", True)],
        "family_rows": "790",
        "expires_at": datetime(2026, 10, 11, 14, 15, tzinfo=UTC),
    }
    problems = [
        {
            "code": "formula",
            "place": "families!J2",
            "rule": "a formula is not allowed; enter the value itself",
        },
        {
            "code": "header",
            "place": "daily!A1",
            "rule": "expected the column campaign_day",
        },
    ]
    already = card | {
        "archive": archive(2026, pk=PREVIEW, state="pending"),
        "action": "already",
        "current": final,
    }
    long_name = card | {
        "archive": archive(2025, pk=PREVIEW, state="pending", file_name=LONG_NAME)
    }
    too_large = {
        "file_error": views.TOO_LARGE,
        "errors": [{"field_id": "archive-file", "message": views.TOO_LARGE}],
    }
    POSTS.update(
        {
            REVIEW: (200, None, answer(card=card)),
            ALREADY_REVIEW: (200, None, answer(card=already)),
            LONG_NAME_REVIEW: (200, None, answer(card=long_name)),
            APPLY: (303, DONE, ""),
            REMOVE: (303, PAGE, ""),
            REFUSED_REVIEW: (
                400,
                None,
                answer(problems=problems, more_problems=3),
            ),
            TOO_LARGE_REVIEW: (
                400,
                None,
                page(context_for([final, partial]) | too_large)[1],
            ),
        }
    )
    return {
        PAGE: page(context_for([final, partial])),
        f"{PAGE}-apply": page(context_for([final, partial], refresh_url=DONE)),
        DONE: page(context_for([final, replaced], refresh_url=DONE)),
        REMOVED: page(context_for([final])),
        f"{PAGE}-already": page(context_for([final, partial]), action=ALREADY_REVIEW),
        f"{PAGE}-long-name": page(
            context_for([final, partial]), action=LONG_NAME_REVIEW
        ),
        f"{PAGE}-refused": page(context_for([final, partial]), action=REFUSED_REVIEW),
        f"{PAGE}-too-large": page(
            context_for([final, partial]), action=TOO_LARGE_REVIEW
        ),
        f"{PAGE}-year": page(
            context_for(
                [final],
                year_problem={"code": "year_unresolved", "rule": "cannot be resolved"},
            )
        ),
        f"{PAGE}-empty": page(context_for([])),
        CLASSIC: (
            "text/html",
            engines["django"]
            .from_string(CLASSIC_PAGE)
            .render(
                context
                | context_for([final, partial])
                | {"admin_chrome": admin, "page": CLASSIC, "removal": REMOVE}
            ),
        ),
        f"{PAGE}-archive-closed": page(context_for([final], archive=CLOSED)),
        f"{PAGE}-archive-unavailable": page(context_for([final], archive=UNAVAILABLE)),
        f"{PAGE}-archive-tomorrow": page(context_for([final], archive=TOMORROW)),
        f"{PAGE}-archive-late": page(context_for([final], archive=LATE)),
    }
