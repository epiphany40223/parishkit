"""The form of the Updates page (*Proposed, #3214*; the admin-portal spec,
"Updates"): what it starts with, what a posted one means, and what its review
says. ``update_settings_views`` draws and answers it.

Times are typed and shown in the browser's time zone, as every Admin time is
(UI-R-018), and saved with that zone. The saved ones may be of another zone: the
page then carries the moments at which they next open and close, and ui-v1.js
fills the fields from them, as it does for a mail schedule. A save that leaves
the day and both times as shown keeps the stored times and zone exactly (P-6 in
the host-tooling spec), or a person elsewhere would move the hours by changing
something else.
"""

import dataclasses
from datetime import datetime, time, timedelta

from django import forms
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from parishkit.stewardship import update_policy
from parishkit.stewardship.audit.log_details import update_facts
from parishkit.stewardship.campaigns.intervals import resolve_local
from parishkit.stewardship.schema_primitives import canonical_timezone
from parishkit.stewardship.wall_clock import weekday_choices
from parishkit.stewardship.web.admin_forms import AdminForm
from parishkit.stewardship.web.dates import UnknownZone, browser_zone, parish_zone
from parishkit.stewardship.web.field_rules import ERROR_LINE_TEMPLATE
from parishkit.stewardship.web.time_entry_fields import FlexibleTimeField

# What the form starts with when there are no settings to start from: the
# updater's own default (``hosttools.policy``), in the parish's time zone.
USUAL = update_policy.Settings(
    check=True,
    install=True,
    cadence=update_policy.DAILY,
    start="02:00",
    end="05:00",
    time_zone="UTC",
    deferral_days=2,
    campaign_hold=False,
)
# How long ago a page may have been drawn for its own moment to be used.
OPEN_FOR = timedelta(days=14)
# Between these hours Families are likely to use the site, in minutes.
DAYTIME = (7 * 60, 21 * 60)
DAY = 24 * 60

CADENCES = (
    (update_policy.HOURLY, _("Every hour between From and To")),
    (update_policy.DAILY, _("Once a day")),
    (update_policy.WEEKLY, _("Once a week")),
)
# Monday is 0, as ui-v1.js fills it in the browser's time zone.
DAYS = (("", _("Choose a day")), *((str(day), name) for day, name in weekday_choices()))
NO_ZONE = _(
    "Your browser didn’t report a time zone, so these times can’t be read. Check "
    "your computer’s time zone setting, then reload this page."
)
TOO_SHORT = _("Leave at least an hour between From and To.")
# What to say beside a review that would leave the site worse protected, or
# closed when it is used (``warnings``).
WARNINGS = {
    "off": _(
        "The server will not look for new releases, so nothing is installed and "
        "nobody is told about security fixes."
    ),
    "by_hand": _(
        "Nothing will be installed, not even a security fix, until a person does "
        "it on the server."
    ),
    "held": _(
        "Nothing will be installed, not even a security fix, until somebody turns "
        "the hold off. It does not end with the campaign."
    ),
    "at_once": _(
        "A release may be installed on the day it is published, before any "
        "problem with it is known."
    ),
    "daytime": _(
        "These hours include the day, 7:00 AM to 9:00 PM. The site is closed for "
        "some minutes while an update goes in, and Families may be using it."
    ),
}


def _minutes(clock):
    """``HH:MM`` as minutes since midnight."""
    return int(clock[:2]) * 60 + int(clock[3:])


def moments(settings, at):
    """When the window of ``settings`` opens and closes, as two instants, on the
    first of its days from ``at`` on that is not near a change of its clocks.

    They only carry the hours to the browser's zone; the updater alone says when
    an update may really start. Near a change an hour may be skipped or come
    twice, and the page would show another time than the saved one."""
    name = canonical_timezone(settings.time_zone)
    zone = browser_zone(name)
    day, step = at.astimezone(zone).date(), timedelta(days=1)
    if settings.weekday is not None:
        wanted = update_policy.WEEKDAYS.index(settings.weekday)
        day += timedelta(days=(wanted - day.weekday()) % 7)
        step = timedelta(days=7)

    def offset(date):
        """The zone's distance from UTC as ``date`` begins."""
        return datetime.combine(date, time(), zone).utcoffset()

    for _again in range(4):
        if offset(day) == offset(day + timedelta(days=2)):
            break
        day += step
    start, end = (time.fromisoformat(v) for v in (settings.start, settings.end))
    opens = resolve_local(datetime.combine(day, start), name)
    if start == end:
        # The whole day; the two fields stay equal in every zone.
        return opens, opens
    last = day + timedelta(days=end < start)
    return opens, resolve_local(datetime.combine(last, end), name)


def shown_in(settings, zone, at):
    """``settings`` as a page drawn at ``at`` shows them in the browser's
    ``zone``: other hours, and it may be another day, for the same window."""
    there = browser_zone(zone)
    opens, closes = (moment.astimezone(there) for moment in moments(settings, at))
    weekday = settings.weekday and update_policy.WEEKDAYS[opens.weekday()]
    return dataclasses.replace(
        settings,
        start=f"{opens:%H:%M}",
        end=f"{closes:%H:%M}",
        time_zone=zone,
        weekday=weekday,
    )


def _drawn(text, now):
    """The moment a page says it was drawn at, or ``now`` for any other text. It
    decides only how the saved hours looked there."""
    try:
        at = datetime.fromisoformat(text)
        return at if now - OPEN_FOR < at <= now else now
    except (TypeError, ValueError):
        return now


def chosen_settings(found, updates):
    """The settings whose hours and zone a person chose: the saved ones, or, when
    those can't be used, the ones the server still goes by from an earlier save.
    None for the server's own default."""
    if found.settings is not None:
        return found.settings
    in_use = updates.in_use
    return in_use.settings if in_use and in_use.source != "default" else None


class UpdateSettingsForm(AdminForm):
    """The update settings. A field that does not apply is not sent, and its saved
    value is kept; ``settings`` is what a valid form means."""

    check = forms.BooleanField(
        label=_("Check for new releases"),
        required=False,
        help_text=_(
            "When off, nothing is installed and nobody is told about security fixes."
        ),
    )
    install = forms.BooleanField(
        label=_("Install updates automatically"),
        required=False,
        help_text=_(
            "When off, Home names a new version once it is old enough to install, "
            "and a person installs it on the server."
        ),
    )
    cadence = forms.ChoiceField(label=_("How often"), choices=CADENCES, required=False)
    weekday = forms.ChoiceField(
        label=_("Day"),
        choices=DAYS,
        required=False,
        help_text=_("Only for once a week."),
    )
    start = FlexibleTimeField(label=_("From"), required=False)
    end = FlexibleTimeField(label=_("To"), required=False)
    deferral_days = forms.IntegerField(
        label=_("Wait after a release is published (days)"),
        min_value=0,
        max_value=update_policy.MOST_DAYS,
        required=False,
        help_text=_("0 to 30. Waiting leaves time for a problem to be found."),
    )
    campaign_hold = forms.BooleanField(
        label=_("Hold all updates during the campaign"),
        required=False,
        help_text=_(
            "Starts as soon as you save, and holds security fixes too. It does not "
            "end by itself: turn it off after the campaign."
        ),
    )
    zone = forms.CharField(max_length=64, required=False, widget=forms.HiddenInput)
    drawn = forms.CharField(max_length=40, required=False, widget=forms.HiddenInput)
    reviewed = forms.CharField(max_length=64, widget=forms.HiddenInput)

    def __init__(self, *args, chosen, base, **kwargs):
        """``base`` is what the form starts from: the saved settings, or without
        them what the server goes by, or None for neither (``USUAL``).
        ``chosen`` is ``base`` when a person chose it (``chosen_settings``)."""
        super().__init__(*args, label_suffix="", **kwargs)
        self.chosen, self.base, self.settings = chosen, base, None
        hints = {
            "cadence": _("Choose how often to save."),
            "weekday": _("Choose the day to save."),
            "start": _("Enter the From time to save."),
            "end": _("Enter the To time to save."),
            "deferral_days": _("Enter 0 to 30 days to save."),
        }
        for name, hint in hints.items():
            field = self.fields[name]
            field.template_name = ERROR_LINE_TEMPLATE
            field.widget.attrs["data-missing-hint"] = hint
            # Asked for only while the field applies (``clean``), so not
            # Django's to ask.
            if name not in ("cadence", "weekday"):
                field.widget.attrs["required"] = True
        # Its options are never empty, so it reserves no line for a refusal.
        self.fields["cadence"].template_name = None
        self.fields["weekday"].widget.attrs["data-required-when"] = "cadence=weekly"
        self.fields["zone"].widget.attrs["data-browser-zone"] = True
        # Greyed by the first switch, it says why in the line after it.
        self.fields["install"].widget.attrs["aria-describedby"] = (
            "id_install_helptext updates-why"
        )

    @classmethod
    def drawn_from(cls, found, base, now):
        """The form as it opens, and the moments of its hours for the browser to
        show in its own zone; None when there are none to convert."""
        start = base or dataclasses.replace(USUAL, time_zone=parish_zone())
        initial = {
            **dataclasses.asdict(start),
            "weekday": str(update_policy.WEEKDAYS.index(start.weekday))
            if start.weekday
            else "",
            "zone": start.time_zone,
            "drawn": now.isoformat(),
            "reviewed": found.mark,
        }
        form = cls(initial=initial, chosen=None, base=base)
        return form, base and moments(base, now)

    def clean(self):
        """Read the settings, each field only when it applies."""
        data = super().clean()
        if data.get("check") and data.get("install"):
            self._require(data)
        if self.errors:
            return data
        try:
            self.settings = update_policy.checked(self._read(data))
        except UnknownZone:
            self.add_error(None, forms.ValidationError(NO_ZONE, code="unknown_zone"))
        except update_policy.InvalidSettings as error:
            if error.field != "window":
                raise
            self.add_error("end", forms.ValidationError(TOO_SHORT, code="too_short"))
        return data

    def _require(self, data):
        """Ask for each field that applies and is empty."""
        needed = ["cadence", "start", "end", "deferral_days"]
        if data.get("cadence") == update_policy.WEEKLY:
            needed.append("weekday")
        for name in needed:
            if name not in self.errors and data.get(name) in (None, ""):
                hint = self.fields[name].widget.attrs["data-missing-hint"]
                self.add_error(name, forms.ValidationError(hint, code="required"))

    def _read(self, data):
        """The ``Settings`` that the fields mean."""
        zone = data["zone"]
        browser_zone(zone)
        at = _drawn(data["drawn"], timezone.now())
        if self.base is None:
            shown = dataclasses.replace(USUAL, time_zone=zone)
        else:
            shown = shown_in(self.base, zone, at)
        # Nobody has chosen the server's own hours yet, so whoever saves them
        # first saves them for their own zone.
        kept = self.chosen or shown
        if not data["check"]:
            return dataclasses.replace(kept, check=False)
        if not data["install"]:
            return dataclasses.replace(kept, check=True, install=False)
        weekly = data["cadence"] == update_policy.WEEKLY
        typed = {
            "start": f"{data['start']:%H:%M}",
            "end": f"{data['end']:%H:%M}",
            "weekday": update_policy.WEEKDAYS[int(data["weekday"])] if weekly else None,
        }
        same = all(
            value == getattr(shown, name)
            for name, value in typed.items()
            if weekly or name != "weekday"
        )
        hours = (
            {"weekday": kept.weekday if weekly else None}
            if same
            else {**typed, "time_zone": zone}
        )
        return dataclasses.replace(
            kept,
            check=True,
            install=True,
            cadence=data["cadence"],
            deferral_days=data["deferral_days"],
            campaign_hold=data["campaign_hold"],
            **hours,
        )


def warnings(settings):
    """What to warn of in what ``settings`` make the server do, by a key of
    ``WARNINGS``, with whatever makes it another warning."""
    if not settings.check:
        return {"off": None}
    if not settings.install:
        return {"by_hand": None}
    if settings.campaign_hold:
        return {"held": None}
    found = {}
    if settings.deferral_days == 0:
        found["at_once"] = None
    start = _minutes(settings.start)
    # Equal times are the whole day.
    ends = start + ((_minutes(settings.end) - start) % DAY or DAY)
    first, last = DAYTIME
    if any(start < last + day and first + day < ends for day in (0, DAY)):
        found["daytime"] = (settings.start, settings.end, settings.time_zone)
    return found


def review(before, after):
    """What the review dialog says of a change from ``before`` (None: nothing
    usable was saved) to ``after``: a line for each setting that changes, in
    System logs' words, and the warnings that the change brings."""

    def words(settings):
        """The settings by their labels."""
        return update_facts(update_policy.line_values(update_policy.line(settings)))

    old = words(before) if before else {}
    known = warnings(before) if before else {}
    return {
        "changes": [
            {"label": label, "before": old.get(label), "after": value}
            for label, value in words(after).items()
            if value != old.get(label)
        ],
        "warnings": [
            WARNINGS[key]
            for key, detail in warnings(after).items()
            if key not in known or known[key] != detail
        ],
    }
