"""The real Updates templates with made-up settings and reports (#3214)."""

import dataclasses
from datetime import UTC, datetime, timedelta
from unittest import mock

from django.template.loader import render_to_string

from parishkit.stewardship import update_policy, update_status
from parishkit.stewardship.accounts import update_settings_form
from parishkit.stewardship.accounts.admin_editing import summary_errors
from parishkit.stewardship.accounts.update_settings_change import form_context
from parishkit.stewardship.accounts.update_settings_views import (
    page_context,
    said_once,
    shown_settings,
)

from .finish_campaign_components import _chrome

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


def _report(settings=SETTINGS, source="file", minutes=5, barred=False, **values):
    """An updater's report whose last run used ``settings``."""
    in_use = settings and update_status.InUse(
        source,
        settings,
        NOW - timedelta(minutes=minutes),
        OPENS,
        OPENS + timedelta(hours=3),
        barred,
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
    "gone": (
        update_policy.Found("missing", "missing"),
        _report(source="default", barred=True),
    ),
    # What only the IT person can put right (#4058).
    "refused": (_found(), _report(source="default", barred=True)),
    "newer": (
        update_policy.Found("newer", "mark"),
        _report(source="default", barred=True),
    ),
    "folder": (update_policy.Found("damaged", "damaged"), _report(None)),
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


# Where the server is not ready for a save, so there is no form.
UNREADY = {name: STATES[name] for name in ("attention", "folder")} | {
    f"{name}-unready": STATES[name]
    for name in ("on", "waiting", "copy", "damaged", "barred", "gone")
}
# The settings form (update_settings_change): Review posts to ``FORM``, which a
# test answers with ``REVIEW`` (or ``REFUSED``, status 400), and its Apply is
# redirected to ``SAVED``.
FORM = PAGE + "form"
REVIEW = PAGE + "form-review"
REFUSED = PAGE + "form-refused"
SAVED = PAGE + "form-saved"
FORMS = {
    "form": STATES["on"],
    "form-weekly": (_found(cadence="weekly", weekday="sunday"), _report(WEEKLY)),
    "form-reporting": (_found(install=False), _report(_found(install=False).settings)),
    "form-first": (update_policy.Found("missing", "missing"), _report(None)),
}
AFTER = dataclasses.replace(SETTINGS, start="22:00", deferral_days=0)
POSTS = {FORM: (303, SAVED, "")}


def _drawn(admin, name, file, report, form=None):
    """The whole page in one state, its form posting to the fixture's address."""
    ready, base = name not in UNREADY, shown_settings(file, report)
    with mock.patch.object(update_settings_form, "parish_zone", lambda: "UTC"):
        part = form_context(file, report, base, NOW, ready, form)
    status = page_context(
        file, report, NOW, name not in WITHOUT_COPIES, part["form"] is not None
    )
    values = said_once({"admin_chrome": admin, **status, **part})
    if name.startswith("form") and part["form"]:
        values["page_url"] = FORM
    if form is not None:
        values["errors"] = summary_errors(form)
    return ("text/html", render_to_string("stewardship/updates.html", values))


def _refused():
    """What a Review of hours under an hour apart is refused with."""
    form = update_settings_form.UpdateSettingsForm(
        {
            "check": "on",
            "install": "on",
            "cadence": "daily",
            "start": "2:00 AM",
            "end": "2:30 AM",
            "deferral_days": "2",
            "zone": "America/New_York",
            "reviewed": "mark",
        },
        chosen=SETTINGS,
        base=SETTINGS,
    )
    form.is_valid()
    return form


def components(context, admin):
    """The page in each state, the status its poll brings, and the form's
    answers."""
    del context
    admin = _chrome(admin, "active", page="updates")
    pages = {
        PAGE + name: _drawn(admin, name, *state)
        for name, state in (STATES | UNREADY | FORMS).items()
    }
    pages[REFUSED] = _drawn(admin, "form", *STATES["on"], form=_refused())
    saved = update_policy.Found(update_policy.KNOWN, "mark2", AFTER, NOW)
    pages[SAVED] = _drawn(admin, "form", saved, _report())
    pages[REVIEW] = (
        "text/html",
        render_to_string(
            "stewardship/updates-review.html",
            {**update_settings_form.review(SETTINGS, AFTER), "preview": "signed"},
        ),
    )
    for query, beside in (("", False), ("?form=yes", True)):
        pages[STATUS + query] = (
            "text/html",
            render_to_string(
                "stewardship/updates-status.html",
                page_context(*STATES["trouble"], NOW, True, beside),
            ),
        )
    return pages
