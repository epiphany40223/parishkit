"""The real Updates templates with made-up settings and reports (#3214)."""

import dataclasses
from datetime import UTC, datetime, timedelta

from django.template.loader import render_to_string

from parishkit.stewardship import update_policy, update_status
from parishkit.stewardship.accounts.update_settings_views import page_context

NOW = datetime(2054, 10, 2, 12, tzinfo=UTC)
PAGE = "/updates/"
STATUS = "/admin/system/updates/status/"
SETTINGS = update_policy.Settings(
    check=True,
    install=True,
    cadence="daily",
    start="02:00",
    end="05:00",
    time_zone="America/New_York",
    deferral_days=2,
    campaign_hold=False,
)
OPENS = datetime(2054, 10, 3, 6, tzinfo=UTC)


def _found(saved_at=NOW - timedelta(days=20), **changes):
    """A saved file."""
    settings = dataclasses.replace(SETTINGS, **changes)
    return update_policy.Found(update_policy.KNOWN, "mark", settings, saved_at)


def _report(settings=SETTINGS, source="file", minutes=5, **values):
    """An updater's report whose last run used ``settings``."""
    in_use = settings and update_status.InUse(
        source,
        settings,
        NOW - timedelta(minutes=minutes),
        OPENS,
        OPENS + timedelta(hours=3),
    )
    return update_status.Updates(
        "known",
        checked=NOW - timedelta(hours=9),
        updated=NOW - timedelta(days=12),
        done=True,
        in_use=in_use,
        **values,
    )


OFF = _found(check=False)
WEEKLY = dataclasses.replace(SETTINGS, cadence="weekly", weekday="sunday")
BY_HAND = _found(install=False)
WAITS = update_status.Available("1.62.0", NOW - timedelta(days=3), None)
# The states of a server without off-site backup copies.
WITHOUT_COPIES = {"offsite", "found"}
# Each state's file and report, by the end of its address.
STATES = {
    "on": (_found(), _report()),
    "off": (OFF, _report(OFF.settings, allowed=None)),
    "ready": (BY_HAND, _report(BY_HAND.settings, available=WAITS)),
    "found": (BY_HAND, _report(BY_HAND.settings, available=WAITS)),
    "offsite": (_found(), _report()),
    "waiting": (_found(NOW - timedelta(minutes=2)), _report(WEEKLY)),
    "overdue": (_found(NOW - timedelta(hours=3)), _report(WEEKLY, minutes=200)),
    "other": (_found(), _report(WEEKLY, "last good copy")),
    "trouble": (_found(), _report(trouble=update_status.Trouble("held"))),
    "unknown": (_found(), _report(None)),
    "damaged": (update_policy.Found("damaged", "mark"), _report(None)),
    "barred": (update_policy.Found("damaged", "mark"), _report(source="default")),
    "copy": (update_policy.Found("damaged", "mark"), _report(source="last good copy")),
    "problem": (_found(), _report(trouble=update_status.Trouble("failed"))),
    "attention": (
        update_policy.Found("damaged", "damaged"),
        _report(source="last good copy"),
    ),
    "missing": (
        update_policy.Found("missing", "missing"),
        update_status.Updates("missing"),
    ),
}


def components(context, admin):
    """The page in each state, and the status its poll brings."""
    del context
    pages = {}
    for name, (file, report) in STATES.items():
        values = {
            **admin,
            **page_context(file, report, NOW, name not in WITHOUT_COPIES),
        }
        pages[PAGE + name] = (
            "text/html",
            render_to_string("stewardship/updates.html", values),
        )
    values = page_context(*STATES["trouble"], NOW, True)
    pages[STATUS] = (
        "text/html",
        render_to_string("stewardship/updates-status.html", values),
    )
    return pages
