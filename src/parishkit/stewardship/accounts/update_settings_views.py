"""The Administrator-only Updates page (*Proposed, #3214*; the admin-portal
spec, "Updates"): whether and when the site updates itself.

Two files on the server say it all: the settings (``update_policy``) and what
the updater last reported (``update_status``), with the settings its last run
used. The page compares the two, since the updater reads a save only at its next
run, and may not take it at all. Both files are untrusted, and neither is ever
an error here: what is wrong with one is something the page says. Whether off-site
backup copies are set up, without which the updater installs nothing (#4014), is
the portal's own configuration.

live-status-v1.js re-reads the status fragment every 30 seconds while the page
is open. That read is passive (UI-R-012): it records nothing and never renews
the Administrator's idle time.
"""

from datetime import timedelta
from typing import NamedTuple

from django.core import signing
from django.db import DatabaseError
from django.http import HttpResponse
from django.shortcuts import render
from django.template.loader import render_to_string
from django.utils import timezone
from django.utils.translation import gettext_lazy as _
from django.views.decorators.http import require_http_methods, require_safe

from parishkit.config import ConfigError
from parishkit.stewardship import update_notes, update_policy, update_status
from parishkit.stewardship.audit.log_details import update_facts
from parishkit.stewardship.storage import StaleRecordError
from parishkit.stewardship.system_health import offsite_set_up
from parishkit.stewardship.version import VERSION
from parishkit.stewardship.web.contracts import filters
from parishkit.stewardship.web.refusals import with_default_code

from . import update_settings_change as change
from .admin_editing import error_response, principal, summary_errors
from .authentication import runtime
from .configuration_installation import coherent_configuration
from .limiting import LimiterUnavailable
from .schedule_local import instant
from .update_settings_form import UpdateSettingsForm

# How often the open page re-reads the status, in ms. The updater looks every
# 15 minutes, so nothing here changes faster than a reader would notice.
POLL_MILLISECONDS = 30_000
# How long ago the updater may have read its settings before the page says so:
# four of its runs. Each run reads them, whatever they are.
LATE = timedelta(hours=1)

# Whether the server goes by the saved settings (``_used``).
YES, WAITING, OVERDUE, OTHER, UNSAVED, UNKNOWN = (
    "yes",
    "waiting",
    "overdue",
    "other",
    "unsaved",
    "unknown",
)
# The state line's title and icon by what the settings do.
_MODES = {
    "on": (_("Automatic updates are on"), "ok"),
    "reporting": (_("Updates are not installed automatically"), "info"),
    "held": (_("All updates are held"), "warning"),
    "off": (_("Checks for updates are off"), "warning"),
}
_MODE_NOTES = {
    "on": _("The server installs updates by itself, by the saved settings."),
    "reporting": _(
        "The server looks once a day and installs nothing by itself. Home names a "
        "new version once it is old enough; a person installs it on the server."
    ),
    "held": _(
        "Nothing is installed, not even a security fix, until somebody turns the "
        "hold off. It does not end with the campaign."
    ),
    "off": _(
        "The server does not look for new releases, so nothing is installed and "
        "nobody is told about security fixes."
    ),
}


CANNOT_SHOW = _("The update settings can’t be shown")


class Status(NamedTuple):
    """What the status region says. ``title``, ``level`` (its icon) and
    ``note`` are the state line, ``offsite`` False where it is that updates wait for
    off-site backup copies; ``used`` is ``_used``'s answer; ``next`` says why
    no time is known for the next update, "" when ``updates.in_use`` has one."""

    title: str
    level: str
    note: str
    used: str
    next: str
    updates: update_status.Updates
    saved_at: object
    offsite: bool = True


def _same(one, other):
    """Whether two settings are the same once a save's tidying is done to both."""
    return update_policy.checked(one) == update_policy.checked(other)


def _used(found, in_use, now):
    """Whether the updater's last run used the saved settings.

    ``OVERDUE`` comes first: what a run of long ago used says nothing of now.
    "Used" means that the settings are equal, not only that the updater ran
    after the save: it goes by its last good copy when it cannot take the file.
    ``WAITING`` is a save that it has not read yet. (A clock put back can make
    ``OTHER`` read as that, until the clock passes the save's time.)"""
    if in_use is not None and now - in_use.read_at > LATE:
        return OVERDUE
    if found.settings is None:
        return UNSAVED
    if in_use is None:
        return UNKNOWN
    # Read from the file, but another content: that was before the last change.
    refused = in_use.read_at > found.saved_at and in_use.source != "file"
    if _same(found.settings, in_use.settings):
        # The default, though there is a file: it was not taken, equal or not.
        return OTHER if refused and in_use.source == "default" else YES
    return OTHER if refused else WAITING


def mode(settings):
    """What ``settings`` make the updater do, a key of ``_MODES``."""
    if not settings.check:
        return "off"
    if not settings.install:
        return "reporting"
    return "held" if settings.campaign_hold else "on"


def shown_settings(found, updates):
    """The settings the page shows: the saved ones; or, when there are none that
    can be used, those the updater says it goes by; or None. Not its default
    beside a file: it then installs nothing, whatever the default says."""
    if found.settings is not None:
        return found.settings
    in_use = updates.in_use
    if in_use and in_use.source == "default" and found.state != update_policy.MISSING:
        return None
    return in_use and in_use.settings


def _next(in_use, offsite):
    """``Status.next`` while the server goes by the settings on the page;
    ``offsite`` is whether off-site backup copies are set up."""
    if in_use is not None and mode(in_use.settings) != "on":
        return _("none, by these settings")
    if not offsite:
        return _("not until off-site copies are set up")
    return "" if in_use and in_use.opens else _("not known")


def status(found, updates, now, beside_form=False, *, offsite=True):
    """The status region's ``Status``: the first of these that holds. With the
    settings form below it (``beside_form``), damaged settings are put right there.
    ``offsite`` is whether off-site backup copies are set up.

    This is the page's one order of precedence. A title says what the settings do
    only once the server is known to go by them."""
    in_use, trouble = updates.in_use, updates.trouble
    used = _used(found, in_use, now)
    source = in_use and in_use.source
    damaged = found.state == update_policy.DAMAGED
    unknown = _("not known")

    def said(title, level, note, reason=unknown):
        """One ``Status`` of these words."""
        return Status(title, level, note, used, reason, updates, found.saved_at)

    if updates.state == "missing":
        return said(
            _("Automatic updates are not set up"),
            "info",
            _(
                "The site stays on this version until a person updates it. Your IT "
                "person can set up automatic updates on the server."
            ),
            _("none"),
        )
    if trouble and trouble.kind == "held":
        return said(
            _("Updates have stopped"),
            "error",
            _(
                "An update did not finish, and nothing more is installed until a "
                "person settles it. Home says what to do."
            ),
            _("not until the problem is settled"),
        )
    if used == OVERDUE:
        return said(
            _("The server has not looked at its update settings for over an hour"),
            "warning",
            _(
                "It may have been off, an update may be running, or the updater’s "
                "timer may be off. If this stays, ask your IT person."
            ),
        )
    if damaged and source == "file":
        return said(
            _("This page can’t read the saved settings"),
            "warning",
            _(
                "The server could, and uses them. Ask your IT person to let the "
                "site read them too."
            ),
        )
    # ``read`` gives this mark for a directory that the updater does not trust.
    if damaged and found.mark == update_policy.DAMAGED:
        return said(
            _("The server’s update settings need attention"),
            "error",
            _(
                "The folder they are in is not one that the server can rely on, so "
                "it may not use them. Ask your IT person to put the folder right."
            ),
        )
    if source == "default" and (
        used == OTHER or found.state in {update_policy.DAMAGED, update_policy.NEWER}
    ):
        # The updater then installs nothing, though its default says it may.
        note = _(
            "Nothing is installed until they are put right. Ask your IT person "
            "to look at the update log on the server."
        )
        if damaged and beside_form:
            note = _(
                "Nothing is installed until good settings are saved. Save them "
                "below. If this stays, ask your IT person to look at the update log "
                "on the server."
            )
        return said(
            _("The server can’t use the saved settings"),
            "error",
            note,
            _("not until the settings are put right"),
        )
    if used == OTHER:
        return said(
            _("The server does not use the saved settings"),
            "error",
            _(
                "It could not take them, and goes by earlier ones. Ask your IT "
                "person to look at the update log on the server."
            ),
        )
    if trouble and trouble.kind != "unreadable":
        return said(
            _("Updates have a problem"),
            "warning",
            _("Home says what it is and what to do."),
            _next(in_use, offsite) if used in {YES, UNSAVED} else unknown,
        )
    if found.state == update_policy.NEWER:
        return said(
            CANNOT_SHOW,
            "unknown",
            _(
                "They were saved by a newer version of this site, so this version "
                "can’t show or change them."
            ),
        )
    if used == WAITING:
        return said(
            _("The server has not used the saved settings yet"),
            "info",
            _(
                "It looks every 15 minutes, and goes by its earlier settings until "
                "then."
            ),
            _("known once the server has read the saved settings"),
        )
    if in_use is None:
        note = _("The server has not said which settings it uses.")
        if found.state == update_policy.MISSING:
            note = _(
                "Nobody has saved settings, and the server has not said which it uses."
            )
        elif damaged and beside_form:
            note = _(
                "The saved settings are damaged, and the server has not said which "
                "it uses. Save good ones below."
            )
        elif damaged:
            note = _(
                "The saved settings are damaged, and the server has not said which "
                "it uses. Ask your IT person to look at them."
            )
        return said(_("Can’t tell whether automatic updates are on"), "unknown", note)

    # The server goes by these: the saved ones, or without them its own.
    now_mode = mode(in_use.settings)
    if now_mode == "on" and not offsite:
        # The updater refuses every update until then, as Home says too (#4014).
        return said(
            _("Updates wait for off-site backup copies"),
            "warning",
            _(
                "The server installs none, not even a security fix, until they are "
                "set up."
            ),
            _next(in_use, offsite),
        )._replace(offsite=False)
    title, level = _MODES[now_mode]
    note = _MODE_NOTES[now_mode]
    if used == UNSAVED and source == "default":
        note = _("Nobody has saved settings yet, so the server uses its own.")
    elif used == UNSAVED:
        level = "warning"
        note = _(
            "The saved settings are damaged or gone, so the server uses the last "
            "ones that worked."
        )
    return said(title, level, note, _next(in_use, offsite))


def _hours(settings, now):
    """The next moments at which the window's start and end come, for the reader's
    own clock beside the saved one, or None for a whole day."""
    settings = update_policy.checked(settings)
    if settings.start == settings.end:
        return None
    day = settings.weekday and update_policy.WEEKDAYS.index(settings.weekday)
    opens, closes = (
        instant({"time": clock, "weekday": day}, settings.time_zone, now)
        for clock in (settings.start, settings.end)
    )
    return {"opens": opens, "closes": closes, "zone": settings.time_zone}


def page_context(found, updates, now, offsite, beside_form=False):
    """Both files, read at ``now``, in the page's words (``status``), and the
    version that waits, by the one rule for every page (``update_notes``).
    ``offsite`` is whether off-site backup copies are set up."""
    settings = shown_settings(found, updates)
    values = settings and update_policy.line_values(update_policy.line(settings))
    return {
        "status": status(found, updates, now, beside_form, offsite=offsite),
        "new_version": update_notes.home_facts(updates, found, offsite)["new_version"],
        "beside_form": beside_form,
        "saved": found.settings is not None,
        "never_saved": found.state == update_policy.MISSING,
        "installed": VERSION,
        "facts": values and update_facts(values),
        "hours": settings and _hours(settings, now),
        "hours_label": _("Start between"),
        "poll_interval": POLL_MILLISECONDS,
    }


def _page(request, context, refused):
    """The whole page; with ``refused``, the form refused for what was typed (400),
    whose errors the page script marks on the form that is open."""
    if refused is None:
        return render(request, "stewardship/updates.html", context)
    context["errors"] = summary_errors(refused)
    response = render(request, "stewardship/updates.html", context, status=400)
    response.stewardship_safe_error = True
    return with_default_code(response)


def _read(request, *, page):
    """Admit an Administrator, read both files and draw the page or its status, or
    answer the page's form."""
    try:
        # The status is read for a page that may have the settings form.
        asked = filters(request.GET, allowed=set() if page else {"form"})
        service = runtime()
        actor = principal(request, service, passive=not page)
        now = timezone.now()
        offsite = offsite_set_up(coherent_configuration(service.store))
        seen = (update_policy.read(), update_status.read(now))
        ready = page and update_policy.writable()
        beside_form = "form" in asked
        if page:
            beside_form = change.why_no_form(*seen, ready) is None
        context = page_context(*seen, now, offsite, beside_form)
        if page:
            base = shown_settings(*seen)
            form = response = None
            if request.method == "POST":
                response = change.answer(request, service, actor, *seen, base, ready)
                if isinstance(response, UpdateSettingsForm):
                    form, response = response, None
            if response is None:
                context |= change.form_context(*seen, base, now, ready, form)
                if context["status"].title is CANNOT_SHOW:
                    # The status says why already.
                    context["no_form"] = ""
                response = _page(request, context, form)
        else:
            response = HttpResponse(
                render_to_string("stewardship/updates-status.html", context)
            )
        # Asked again: a sign-in that ended meanwhile gets nothing (UI-S-003).
        principal(request, service, read_only=True)
        response["Cache-Control"] = "no-store"
        return response
    except (
        ConfigError,
        DatabaseError,
        LimiterUnavailable,
        LookupError,
        PermissionError,
        StaleRecordError,
        ValueError,
        signing.BadSignature,
    ) as error:
        return error_response(error)


@require_http_methods(["GET", "HEAD", "POST"])
def updates(request):
    """The Updates page: its form's Review and Apply post here."""
    return _read(request, page=True)


@require_safe
def updates_status(request):
    """The passive status fragment that the open page polls."""
    return _read(request, page=False)
