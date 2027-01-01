"""Report emails (#1786, delivery plan item 5) with synthetic rows.

Three reports in the statuses the action matrix tells apart: an Upcoming
converted Weekly (with past sends, one before the conversion), a Paused
Daily, and one whose send is in progress, so its actions are unavailable;
and one deleted report with a past send. The page shows names, schedules,
times and results only, never report data.
"""

import re
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from urllib.parse import urlencode
from uuid import UUID

from django.template.loader import render_to_string

from parishkit.stewardship.accounts.change_waits import EarlierChange, MailWait
from parishkit.stewardship.accounts.past_sends import When, report_notice
from parishkit.stewardship.help import rendering
from parishkit.stewardship.jobs.delivery_reads import (
    CHANGE_OVERDUE_TEXT,
    CHANGE_WAITING_TEXT,
)
from parishkit.stewardship.reports.report_email_list import (
    ATTENTION_REASON,
    IN_PROGRESS_REASON,
    RESULT_LABELS,
    STATUS_LABELS,
    resume_caution,
    sends_prefix,
)
from parishkit.stewardship.web.tables import paginate

PAGE = "/report-emails"
# The Administrator's page drawn with its Help control (#3196).
HELP_PAGE = "/page-help/report-emails"
STAFF = "/report-emails-staff"
LONG = "/report-emails-long"
# A report in each status, the past sends of one holding every result
# (#3419), for an Administrator and for Staff.
STATES = "/report-emails-states"
STAFF_STATES = "/report-emails-staff-states"
# Paused reports that owe an email from before the pause (#3779).
OWED = "/report-emails-owed"
# A change to the campaign's email waits to be applied, and is overdue (#4129).
WAITS = "/report-emails-waits"
LATE = "/report-emails-late"
NOW = datetime(2054, 10, 20, 12, 0, tzinfo=UTC)
WEEKLY, DAILY, BUSY, GONE = (UUID(int=index) for index in (101, 102, 103, 104))


def _send(index, *, result="sent", kind="report", how="scheduled", count=None):
    """One past send, made ``index`` days before the newest."""
    made = datetime(2054, 10, 19, 12, tzinfo=UTC) - timedelta(days=index)
    return {
        "id": UUID(int=900 + index),
        "kind": kind,
        "made_at": made,
        "how": how,
        "as_of": made,
        "recipients": 3,
        "result": result,
        "count": count,
        "name": None,
        "copy": result == "sent",
    }


def _past(identifier, sends):
    """A report's first page of past sends, as ``paged_sends`` draws it."""
    return paginate(sends, {}, prefix=sends_prefix(identifier), default=25)


def _row(identifier, name, status, *, actions, sends, schedule, paused=None, **extra):
    """One report's row, as ``report_email_list.report_rows`` draws it."""
    return {
        "id": str(identifier),
        "name": name,
        "schedule": schedule,
        "recipients": "All Administrators and 2 others",
        "next": SimpleNamespace(due_at=datetime(2054, 10, 21, 12, tzinfo=UTC))
        if status not in {"paused", "done"}
        else None,
        "last": sends[0] if sends else None,
        "status": status,
        "status_label": STATUS_LABELS[status],
        "paused_since": paused,
        "past": _past(identifier, sends),
        "sends": sends,
        "actions": actions,
        "revision": UUID(int=7),
        "command_id": UUID(int=9),
        "send_body": "It is sent now to its 3 recipients, outside its schedule.",
        "resume_body": None,
        "resume_day": None,
        "resume_sends": False,
        "resume_waits_caution": False,
    } | extra


def rows():
    """The three reports in the page's order."""
    weekly_words = [
        ("text", "Every Wednesday at "),
        ("time", datetime(2054, 10, 21, 12, tzinfo=UTC)),
        ("text", ", from the campaign's first day until the first send after it ends."),
    ]
    daily_words = [
        ("text", "Every day at "),
        ("time", datetime(2054, 10, 21, 11, tzinfo=UTC)),
        ("text", ", from the day after the campaign starts until "),
        ("date", date(2054, 11, 1)),
        ("text", "."),
    ]
    return [
        _row(
            WEEKLY,
            "Weekly report",
            "upcoming",
            actions={
                "edit": None,
                "preview": None,
                "test": None,
                "send_now": None,
                "pause": None,
                "delete": None,
            },
            sends=[
                _send(0, count=12),
                _send(1, how="manual", count=0),
                _send(2, kind="weekly"),
            ],
            schedule=weekly_words,
        ),
        _row(
            BUSY,
            "Finance council report",
            "sending",
            actions={
                "preview": None,
                "test": None,
                "send_now": IN_PROGRESS_REASON,
                "pause": IN_PROGRESS_REASON,
                "delete": IN_PROGRESS_REASON,
            },
            sends=[_send(0, result="sending")],
            schedule=[("text", "Once, "), ("instant", NOW)],
            # A long outside address, which must not widen the table past
            # a laptop's width (#2771).
            recipients="stewardship.committee.chair@example.org and 2 others",
        ),
        _row(
            DAILY,
            "Daily report",
            "paused",
            # The longest group words: one with nobody in it now (#4227).
            recipients="All Administrators and 1 other (All Staff: 0 people now)",
            actions={
                "edit": None,
                "preview": None,
                "test": None,
                "send_now": None,
                "resume": None,
                "delete": None,
            },
            sends=[_send(3, result="failed")],
            schedule=daily_words,
            paused=datetime(2054, 10, 18, 13, tzinfo=UTC),
            resume_body="Its next scheduled send is on 2054-10-21T11:00:00+00:00. "
            "Sends missed while it was paused are not made.",
            resume_day="2054-10-21T11:00:00+00:00",
        ),
    ]


def state_rows():
    """A report in each status, each with the newest send that gives it one;
    the Done report's past sends hold every result. Needs attention is drawn
    twice, after a failed send and after an uncertain one."""
    words = [("text", "Every day at "), ("time", NOW), ("text", ".")]
    newest = {
        "upcoming": "sent",
        "sending": "sending",
        "paused": "nothing",
        "attention": "failed",
        "done": "nobody",
    }
    drawn = [(status, newest[status]) for status in STATUS_LABELS]
    drawn.append(("attention", "uncertain"))
    offered = ("edit", "preview", "test", "send_now", "pause", "delete")
    return [
        _row(
            UUID(int=200 + index),
            f"{STATUS_LABELS[status]} report",
            status,
            actions=dict.fromkeys(offered),
            sends=[_send(0, result=result)]
            + (
                [_send(1 + n, result=each) for n, each in enumerate(RESULT_LABELS)]
                if status == "done"
                else []
            ),
            schedule=words,
            paused=NOW if status == "paused" else None,
        )
        for index, (status, result) in enumerate(drawn)
    ]


def owed_rows():
    """Two paused reports that each owe an email from before the pause
    (#3779): Resume sends the first one's; the second one's waits and then
    goes out by itself."""
    shown = rows()[2:] * 2
    waiting = report_notice(When.HELD, resuming=True)["text"]
    return [
        shown[0] | {"resume_sends": True},
        shown[1]
        | {
            "id": str(WEEKLY),
            "name": "Weekly report",
            "resume_body": f"{waiting} {shown[1]['resume_body']}",
            "resume_waits_caution": True,
        },
    ]


CHANGE = MailWait(
    known=False,
    earlier=EarlierChange(NOW, url="/admin/changes/1/"),
    request_id=UUID(int=6),
)


def waiting_rows():
    """The three reports while Send now waits for a change (#4129)."""
    shown = rows()
    for row in shown:
        if row["actions"]["send_now"] is None:
            row["actions"]["send_now"] = CHANGE_WAITING_TEXT
    return shown


def _page(context, admin, *, administrator, paging=None, url=None, shown=None, **more):
    """The page for an Administrator, or for Staff (no recipients or actions).

    ``url`` is the address of a page whose Weekly report has 60 past sends,
    too many for one page of them, so they have paging controls (#3147).
    ``paging`` is their navigator's choice (``WEEKLY_50``'s), drawn as
    ``paged_sends`` draws it. ``shown`` replaces the three rows, and
    ``more`` is added to the context.
    """
    shown = shown or rows()
    if url:
        weekly = next(row for row in shown if row["id"] == str(WEEKLY))
        weekly["sends"] = [_send(index) for index in range(60)]
        weekly["past"] = _past(WEEKLY, weekly["sends"])
    if not administrator:
        for row in shown:
            row |= {"recipients": None, "actions": {}}
    if paging:
        weekly = next(row for row in shown if row["id"] == str(WEEKLY))
        weekly["past"] = paginate(
            weekly["sends"], paging, prefix=sends_prefix(WEEKLY), default=25
        )
    return render_to_string(
        "stewardship/report-emails.html",
        context
        | {
            "admin_chrome": admin,
            "campaign": SimpleNamespace(pk=UUID(int=5)),
            "administrator": administrator,
            "refresh_url": (url or "/admin/reports/report-emails/")
            + (f"?{urlencode(sorted(paging.items()))}" if paging else ""),
            "rows": shown,
            "deleted": [
                {
                    "id": str(GONE),
                    "name": "Old report",
                    "past": _past(GONE, [_send(4)]),
                    "sends": [_send(4)],
                }
            ],
            "archived": False,
            "requested": None,
            "base_digest": "0" * 64,
            "configuration_id": UUID(int=8),
            "change_url": "/admin/reports/report-emails/changes/",
            "resume_mode": "production",
            "resume_caution": resume_caution("production"),
            "send_now_url": "/admin/reports/report-emails/manual-sends/",
            "render_url": RENDER,
            "test_url": TEST,
        }
        | more,
    )


# The Weekly report's Past sends at 50 rows per page, as its navigator's
# Rows per page choice reads them (the size, then page 1).
WEEKLY_50 = {f"{sends_prefix(WEEKLY)}size": "50", f"{sends_prefix(WEEKLY)}page": "1"}


def components(context, admin):
    """The Report emails page for an Administrator and for Staff, and the
    Administrator's page with many past sends, as it opens and at 50 a page."""
    return {
        PAGE: ("text/html", _page(context, admin, administrator=True)),
        LONG: ("text/html", _page(context, admin, administrator=True, url=LONG)),
        f"{LONG}?{urlencode(sorted(WEEKLY_50.items()))}": (
            "text/html",
            _page(context, admin, administrator=True, paging=WEEKLY_50, url=LONG),
        ),
        STAFF: ("text/html", _page(context, admin, administrator=False)),
        STATES: (
            "text/html",
            _page(context, admin, administrator=True, shown=state_rows()),
        ),
        OWED: (
            "text/html",
            _page(context, admin, administrator=True, shown=owed_rows()),
        ),
        WAITS: (
            "text/html",
            _page(
                context,
                admin,
                administrator=True,
                shown=waiting_rows(),
                send_change=CHANGE,
            ),
        ),
        LATE: (
            "text/html",
            _page(
                context,
                admin,
                administrator=True,
                send_change=replace(CHANGE, overdue=True),
                send_warning=CHANGE_OVERDUE_TEXT,
                despite=CHANGE.request_id,
            ),
        ),
        STAFF_STATES: (
            "text/html",
            _page(context, admin, administrator=False, shown=state_rows()),
        ),
        HELP_PAGE: (
            "text/html",
            _page(
                context,
                admin | {"page_help": rendering.topic_url("report-emails")},
                administrator=True,
            ),
        ),
    }


# Kept beside the components so the tests name the reasons the rows show.
REASONS = (IN_PROGRESS_REASON, ATTENTION_REASON)


# Where a row's Preview posts (#2035); the test routes its answer.
RENDER = "/admin/reports/report-emails/previews/"
# Where a row's Send a test to me posts (#2036); the test routes its answer.
TEST = "/admin/reports/report-emails/tests/"
# The synthetic preview's chart image address, which the test routes too.
PREVIEW_IMAGE = "/admin/reports/report-emails/previews/synthetic/participation.png"


def _weekly_email(mode):
    """A Weekly-shaped email: one request to review and the Response funnel.

    Its request row and closing button link where a preview links them (the
    live request, the Report emails page), as ``preview_report`` draws them.
    """
    from parishkit.stewardship.reports.report_blocks.compiler import compile_report
    from parishkit.stewardship.reports.report_document import (
        OpenRequest,
        ReportDocument,
    )

    from ..digest_samples import funnel_metrics

    document = ReportDocument(
        send_id=UUID(int=77),
        name="Weekly report",
        as_of="send_time",
        as_of_at=NOW,
        campaign_timezone="America/New_York",
        mode=mode,
        covered_dates=(date(2054, 10, 20),),
        # The sample funnel is Production's; a Testing report draws none.
        funnel=funnel_metrics() if mode == "production" else None,
        information=(OpenRequest(UUID(int=3), 1234, "A & B", NOW, "Please call us."),),
    )
    report = compile_report(
        document,
        ["additional_information", "response_funnel"],
        public_origin="https://parish.example",
        copy_path="/admin/reports/report-emails/",
        requests_path="/admin/reports/information/",
    )
    return report.html, report.text


def _daily_email(mode):
    """A Daily-shaped email: every fact block but the server-drawn comparison.

    The opening line's dashboard link, the section headings, the totals'
    bars, the funnel's and day-by-day tables' headers and the chart, whose
    image is pointed at ``PREVIEW_IMAGE`` as the view points it.
    """
    from parishkit.stewardship.reports.daily_digest import DAILY_BLOCKS
    from parishkit.stewardship.reports.report_blocks.compiler import compile_report

    from ..digest_samples import document, funnel_metrics

    value = replace(document(), funnel=funnel_metrics(), mode=mode)
    keys = [key for key in DAILY_BLOCKS if key != "compared_with_past_campaigns"]
    report = compile_report(value, keys, public_origin="https://parish.example")
    html = re.sub(r'src="cid:[^"]+"', f'src="{PREVIEW_IMAGE}"', report.html)
    return html, report.text


def preview_answer(*, shape="weekly", updating=False, testing=False):
    """The Preview dialog's answer, from the real template and compiler.

    ``shape`` is "weekly" (``_weekly_email``) or "daily" (``_daily_email``):
    a real report email compiled by the one report compiler, so the page's
    styles meet its real headings, links and tables.
    """
    from django.utils.safestring import mark_safe

    mode = "testing" if testing else "production"
    html, text = (_daily_email if shape == "daily" else _weekly_email)(mode)
    name = "Daily report" if shape == "daily" else "Weekly report"
    preview = SimpleNamespace(
        subject=f"{name} — October 20, 2054 (Annual campaign, Example Parish)",
        text=text,
        updating=updating,
        fact_set_id=None,
        mode=mode,
    )
    return render_to_string(
        "stewardship/report-email-preview.html",
        {
            "preview": preview,
            "name": name,
            "recipients": {
                "users": ["Pat Doe"],
                "groups": [{"name": "All Administrators", "people": 2}],
                "outside": ["council@example.org"],
                "outside_count": 1,
            },
            "email": mark_safe(html),
        },
    )
