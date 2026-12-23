"""Render the real Family email history page with sample sends (#432)."""

from dataclasses import replace
from datetime import timedelta
from types import SimpleNamespace
from uuid import UUID

from django.template.loader import render_to_string

from parishkit.stewardship.help import rendering
from parishkit.stewardship.jobs.send_history import ListedSend, SendKey, SendRow
from parishkit.stewardship.jobs.send_progress import RATE_WINDOW, SendCounts, progress
from parishkit.stewardship.web.tables import paginate

PAGE = "/family-email-sends"
# #3196: the page drawn with its Help control.
HELP_PAGE = "/page-help/family-email-sends"


def _row(now, definition, kind, mode, *, number=None, live=False, **values):
    """One counted send observed at ``now``; a finished send by default."""
    counts = SendCounts(
        **{
            "kind": kind,
            "sent": 1087,
            "failed": 4,
            "prepare_failed": 1,
            "uncertain": 0,
            "remaining": 0,
            "waiting": 0,
            "unreachable": 3,
            "not_needed": 12,
            "started_at": now - timedelta(hours=2),
            "last_settled_at": now - timedelta(hours=1, minutes=34),
            "recent": 0,
            "since": now - RATE_WINDOW,
            "now": now,
        }
        | values
    )
    key = SendKey(
        UUID(int=definition),
        UUID(int=definition + 100),
        mode,
        1 if mode == "production" else 0,
    )
    return SendRow(
        listed=ListedSend(
            key, kind, now - timedelta(hours=2, minutes=5), number, mode == "testing"
        ),
        current=True,
        live=live,
        earlier=False,
        send=progress(counts),
        emails={
            "delivered": counts.sent,
            "permanent_failure": counts.outbox_failed,
            "cancelled": 9,
        },
    )


def components(context, admin):
    """The history with a reminder in progress, a stopped reminder (#3741)
    and two finished invitations."""
    now = context["server_now"]
    rows = [
        _row(
            now,
            2,
            "reminder",
            "production",
            number=1,
            live=True,
            sent=480,
            remaining=600,
            last_settled_at=None,
        ),
        replace(
            _row(
                now,
                3,
                "reminder",
                "production",
                number=2,
                stopped=1200,
                stopped_at=now - timedelta(hours=1),
                stop_unreached=34,
            ),
            rest=SimpleNamespace(state="ready", families=1234),
        ),
        _row(now, 1, "initial", "production"),
        _row(now, 1, "initial", "testing", sent=5, failed=0, prepare_failed=0),
    ]
    chrome = admin | {
        "sections": [
            {
                "key": "mail",
                "label": "Mail and Family portal",
                "current": True,
                "items": [
                    {"url": PAGE, "label": "Family email history", "current": "page"}
                ],
            }
        ],
        "breadcrumbs": [
            {"label": "Home", "url": "/home"},
            {"label": "Mail and Family portal", "url": PAGE},
            {"label": "Family email history", "url": None},
        ],
    }

    def page(chrome):
        """The page in the Admin chrome ``chrome``."""
        return (
            "text/html",
            render_to_string(
                "stewardship/family-email-sends.html",
                context
                | {
                    "admin_chrome": chrome,
                    "campaign": SimpleNamespace(pk=UUID(int=432)),
                    "table": paginate(rows, {}),
                },
            ),
        )

    helped = chrome | {"page_help": rendering.topic_url("family-email-history")}
    return {PAGE: page(chrome), HELP_PAGE: page(helped)}
