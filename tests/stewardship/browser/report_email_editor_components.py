"""New and Edit report email (#1786, delivery plan item 6), drawn offline.

New, blank, and Edit of a converted Weekly report (with a past send), from
the real editor form and template with synthetic users; the Next sends
table is drawn from the report's values by the real table builder. The
live table's endpoint is not served here (a test routes it), so the table
keeps what the page drew. Edit is also served as the calendar opens it for
one send, with its second send skipped, and New as a refused Review draws
it, for a one-time send whose time has passed. Edit of a report choosing
two of the three Participation charts, in a campaign with financial
stewardship, draws its Charts boxes (#1956), and New as a Review refused
for a weekly rule with no day and a Charts block with no chart draws both
refusals at their groups (#2009). New embeds Start from's starting points
(#2037). New is also served refused for As of left unchosen, which marks
that binary choice (#2944). Edit of a report with every block, the one that
stays last among them, is the Blocks list's (#3279).
"""

import re
from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import UUID

from django.template.loader import render_to_string

from parishkit.stewardship.help import rendering
from parishkit.stewardship.reports import report_email_editor as editor

NEW = "/report-email-new"
EDIT = "/report-email-edit"
EDIT_SKIPPED = "/report-email-edit-skipped"
# New report email drawn with its Help control (#3196).
HELP_PAGE = "/page-help/report-email-entry"
NEW_REFUSED = "/report-email-new-refused"
EDIT_CHARTS = "/report-email-edit-charts"
# Edit of a report with every block (test_report_email_blocks.py).
EDIT_BLOCKS = "/report-email-edit-blocks"
NEW_GROUPS_REFUSED = "/report-email-new-groups-refused"
# New refused for As of left unchosen: a binary choice refused (#2944).
NEW_AS_OF_REFUSED = "/report-email-new-as-of-refused"
# New drawn from the Daily report starting point (``?start=daily``, #2779).
NEW_DAILY = "/report-email-new-daily"
# A refused Review of New: a one-time send whose time has passed, so the
# refusal concerns the date and the time together.
PASSED = {
    "action": "preview",
    "name": "Staff requests",
    "subject": "",
    "sends": "once",
    "once_date": "2054-10-19",
    "time": "07:00",
    "editor_mode": "basic",
    "as_of": "send_time",
    "recipient": ["group:administrators"],
    "block": ["campaign_totals"],
    "html": "",
    "text": "",
    "zone": "America/New_York",
}
# A refused Review of New posting none of the boxes of either group that
# needs one ticked: an Advanced weekly rule's days and the Charts.
NO_DAY_NO_CHART = PASSED | {
    "sends": "repeat",
    "editor_mode": "advanced",
    "frequency": "weekly",
    "from_kind": "campaign_start",
    "until_kind": "first_send_after_campaign_end",
    "time": "08:00",
    "block": ["participation_charts"],
}
# A refused Review of New: a one-time send still to come, with neither As
# of chosen.
NO_AS_OF = PASSED | {"once_date": "2054-10-25"}
del NO_AS_OF["as_of"]
NOW = datetime(2054, 10, 20, 12, 0, tzinfo=UTC)
CAMPAIGN = {
    "timezone": "America/New_York",
    "start_date": "2054-10-01",
    "end_date": "2054-10-31",
}
FINANCIAL = CAMPAIGN | {"modules": ["financial"]}
REPORT = UUID(int=301)
USERS = [
    {
        "id": str(UUID(int=11)),
        "name": "Pat Doe",
        "email": "pat@example.org",
        "role": "staff",
    },
    {
        "id": str(UUID(int=12)),
        "name": "Chris Admin",
        "email": "chris@example.org",
        "role": "administrator",
    },
]
WEEKLY = {
    "campaign_id": str(UUID(int=5)),
    "kind": "report",
    "name": "Weekly report",
    "subject": "",
    "intro_html": "",
    "intro_text": "",
    "recipients": [{"group": "administrators"}],
    "schedule": {
        "type": "repeat",
        "frequency": "weekly",
        "weekdays": [0],
        "from": "campaign_start",
        "until": "first_send_after_campaign_end",
        "time": "08:00:00",
    },
    "as_of": "send_time",
    "blocks": [
        {"block": "additional_information", "version": 1, "options": {}},
        {"block": "response_funnel", "version": 1, "options": {}},
    ],
    "content_required": True,
    "skip_dates": [],
    "paused_ranges": [],
    "slot_basis": "send_date",
}


# Weekly with the Participation charts block choosing two of its charts.
CHARTED = WEEKLY | {
    "name": "Charted report",
    "blocks": [
        {
            "block": "participation_charts",
            "version": 1,
            "options": {"charts": ["first_submissions", "pledges"]},
        },
        {"block": "response_funnel", "version": 1, "options": {}},
    ],
}

# Every block, in order; Compared with past campaigns stays last.
BLOCKS = [
    "campaign_totals",
    "response_funnel",
    "participation_charts",
    "day_by_day",
    "additional_information",
    "compared_with_past_campaigns",
]
BLOCK_OPTIONS = {
    "participation_charts": {"charts": ["first_submissions", "pledges"]},
    "day_by_day": {"days": 7},
}
FULL = WEEKLY | {
    "name": "Full report",
    "blocks": [
        {"block": key, "version": 1, "options": BLOCK_OPTIONS.get(key, {})}
        for key in BLOCKS
    ],
}


def _page(context, admin, saved, data=None, campaign=CAMPAIGN, start=None):
    """The editor for ``saved`` (None: New), refused for ``data`` if given;
    New drawn from starting point ``start`` (a key) as the view draws it."""
    from django.http import QueryDict

    from parishkit.stewardship.campaigns.report_presets import starting_point
    from parishkit.stewardship.reports.report_email_editor_views import (
        ERROR_TARGETS,
        _block_templates,
        _blocks,
        _date_time_error,
    )

    posted = None
    if data is not None:
        posted = QueryDict(mutable=True)
        for name, value in data.items():
            posted.setlist(name, value if isinstance(value, list) else [value])
    form = editor.EditorForm(
        posted,
        campaign=campaign,
        campaign_id=UUID(int=5),
        saved=saved,
        others=[],
        users=USERS,
        now=NOW,
    )
    started = None
    if start is not None:
        started = starting_point(start, UUID(int=5))
        started["schedule"]["time"] = ""
    if posted is None:
        form.initial = (
            editor.start_initial(started, CAMPAIGN)
            if started
            else editor.initial(saved, CAMPAIGN, NOW)
        )
    else:
        assert not form.is_valid()
    choices = editor.recipient_choices(USERS)
    rows, available = _blocks(form, saved or started, campaign)
    chips = [
        {
            "value": editor.entry_value(entry),
            "label": editor.chip_label(editor.entry_value(entry), choices),
        }
        for entry in (saved or started or {}).get("recipients", [])
    ]
    values = saved or editor.blank_values(CAMPAIGN, UUID(int=5))
    # The view's own choice of what Next sends draws: nothing on New's
    # blank form (#1972).
    drawn = editor.drawn_values(form, saved, CAMPAIGN, UUID(int=5))
    moment = editor.moment(saved, CAMPAIGN, NOW) if saved else None
    return render_to_string(
        "stewardship/report-email-entry.html",
        context
        | {
            "admin_chrome": admin,
            "campaign": SimpleNamespace(
                active_configuration=SimpleNamespace(name="2054 Stewardship")
            ),
            "values": CAMPAIGN,
            "new": saved is None,
            "report_id": REPORT if saved else None,
            "saved": saved,
            "form": form,
            "choices": choices,
            "leader_addresses": ["lee@example.org"],
            "chips": chips,
            "blocks": rows,
            "available_blocks": available,
            "block_templates": _block_templates(campaign),
            "base_digest": "0" * 64,
            "campaign_zone": CAMPAIGN["timezone"],
            "post_url": "/admin/reports/report-emails/new/",
            "list_url": "/admin/reports/report-emails/",
            "cancel_url": "/admin/reports/report-emails/",
            "preview_url": "/admin/reports/report-emails/schedule-preview/",
            "drawn_at": moment.isoformat() if moment else None,
            # Edit's Next sends table takes boxes for Skip and Send selected
            # sends; no send has Production work here.
            "sends_table": drawn
            and editor.sends_table(
                drawn,
                CAMPAIGN,
                NOW,
                bulk=saved is not None,
                worked=(lambda key: False) if saved else None,
            ),
            "as_of_labels": editor.AS_OF_LABELS,
            "visual": values["intro_html"],
            "date_time_error": _date_time_error(form),
            "sent": False,
            "open_send": None,
            "editor_mode": form["editor_mode"].value() or "basic",
            "past": None,
            # The view's error summary for a refused Review, linking each
            # refusal to its field.
            "errors": [
                {
                    "message": message,
                    "field_id": ERROR_TARGETS.get(field, f"report-{field}"),
                }
                for field, messages in form.errors.items()
                for message in messages
            ]
            if posted is not None
            else None,
            # New's Start from (#2037), as the view embeds it.
            "starting_points": None
            if saved
            else editor.starting_points(campaign, UUID(int=5), choices),
            "start": start or "blank",
        },
    )


def review_answer(before=None):
    """Review's answer for a new report that sends after the campaign ends.

    The real review template, from the real description of the Weekly
    report, with the after-campaign question and its tick; with ``before``
    (saved report values) it is a change's review, Now beside After.
    """
    choices = editor.recipient_choices(USERS)
    return render_to_string(
        "stewardship/report-email-review.html",
        {
            "kind": "write",
            "change": {"dropped_skips": []},
            "before": before and editor.describe(before, CAMPAIGN, NOW, choices),
            "after": editor.describe(WEEKLY, CAMPAIGN, NOW, choices),
            "preview": "synthetic-preview",
            "after_campaign": datetime(2054, 11, 2, 12, 0, tzinfo=UTC),
            "end_date": CAMPAIGN["end_date"],
        },
    )


def slots(saved=WEEKLY):
    """The slot keys of the report's next sends, in order."""
    table = editor.sends_table(saved, CAMPAIGN, NOW)
    return [row["slot"] for row in table["rows"]]


def named_send(page):
    """The slot key of Edit's second Next sends box, as the calendar names it."""
    return re.findall(r'name="send" value="([^"]+)"', page)[1]


def skipped():
    """A daily report (five sends ahead) with its second send skipped."""
    daily = WEEKLY | {
        "name": "Daily report",
        "schedule": {"type": "repeat", **editor.PRESETS["daily"], "time": "07:00:00"},
        "as_of": "previous_day_end",
    }
    return daily | {"skip_dates": [slots(daily)[1]]}


def changed_table():
    """The live table's answer on Edit once the schedule differs from the
    saved one: the selection column, but no boxes."""
    return render_to_string(
        "stewardship/report-email-schedule-preview.html",
        {
            "sends_table": editor.sends_table(
                WEEKLY | {"schedule": WEEKLY["schedule"] | {"time": "09:00:00"}},
                CAMPAIGN,
                NOW,
                bulk=True,
            )
        },
    )


def skip_answer(kind, sends):
    """Review's answer for Skip (or, with ``kind`` "unskip", Send) selected
    sends: the real review template, naming each ``(slot key, ISO
    instant)`` of ``sends``."""
    return render_to_string(
        "stewardship/report-email-review.html",
        {
            "kind": kind,
            "change": {
                "name": "Daily report",
                "sends": [
                    {"send": key, "due_at": datetime.fromisoformat(at)}
                    for key, at in sends
                ],
            },
            "preview": "synthetic-preview",
        },
    )


def components(context, admin):
    """The editor's New and Edit pages, Edit opened from the calendar for
    its second send (``?send=``, served as its own exact address), Edit with
    a skipped send, New drawn from the Daily report starting point, and New
    refused for a passed one-time send, for As of unchosen or for no day
    and no chart ticked."""
    edit = _page(context, admin, WEEKLY)
    return {
        NEW: ("text/html", _page(context, admin, None)),
        HELP_PAGE: (
            "text/html",
            _page(
                context,
                admin | {"page_help": rendering.topic_url("report-email-entry")},
                None,
            ),
        ),
        NEW_DAILY: ("text/html", _page(context, admin, None, start="daily")),
        NEW_REFUSED: ("text/html", _page(context, admin, None, PASSED)),
        NEW_GROUPS_REFUSED: (
            "text/html",
            _page(context, admin, None, NO_DAY_NO_CHART),
        ),
        NEW_AS_OF_REFUSED: ("text/html", _page(context, admin, None, NO_AS_OF)),
        EDIT: ("text/html", edit),
        EDIT_SKIPPED: ("text/html", _page(context, admin, skipped())),
        EDIT_CHARTS: ("text/html", _page(context, admin, CHARTED, campaign=FINANCIAL)),
        EDIT_BLOCKS: ("text/html", _page(context, admin, FULL, campaign=FINANCIAL)),
        f"{EDIT}?send={named_send(edit)}": ("text/html", edit),
    }
