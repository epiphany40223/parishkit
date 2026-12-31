"""Last year's mail schedules and report emails, for a campaign made from the file.

While the campaign wizard proposes schedules on Dates and mail schedules, a campaign
that was created from last year's starting file (#527) gets last year's instead of the
usual set. ``last_year`` finds them, ``schedules`` and ``reports`` move them to this
campaign, and ``schedule_suggestions`` and ``suggested_reports`` offer what is left.

**Days from the start.** Each date keeps its distance in days from the campaign's
first day, so it follows a start that is changed later. A time of day stays as it was,
in the campaign's time zone.

**Nothing is stored here.** The page and its save both work the set out again. What
doesn't fit this campaign is a line for the page, never a silent gap. The page of the
kept file has the same lines (``left_over``) until the campaign goes live, and is linked
only while it has something to say (``to_read``). Go live's Check step recalls how many
things to check it has (``to_check``).
"""

import logging
from copy import deepcopy
from dataclasses import dataclass
from datetime import date
from functools import lru_cache

from django.db import transaction
from django.utils.translation import gettext as _

from parishkit.stewardship.campaigns.configuration import schedule_values
from parishkit.stewardship.campaigns.report_values import (
    REPORT_LIMIT,
    name_key,
    refused_parts,
)
from parishkit.stewardship.observability import Event, emit_failure
from parishkit.stewardship.web import dates

from . import campaign_setup_upload as files
from .campaign_setup_create import made_from_file, text_id
from .campaign_setup_reader import Line, SetupFileRefused, mailings, shown_name
from .campaign_setup_upload_models import CampaignSetupUpload
from .email_order import first_written, latest_first, schedulable
from .request_patch import MAX_OPERATIONS

# One save is one change, with every report email that a campaign can have beside them.
SCHEDULE_LIMIT = MAX_OPERATIONS - REPORT_LIMIT
# Any ID will do to try a schedule on: only its dates are asked.
_NIL = "00000000-0000-4000-8000-000000000000"


@dataclass(frozen=True)
class LastYear:
    """What the file has: the reader's ``Mailings``, and ``emails``, the record that
    each of its invitations and reminders is now, by its key in the file."""

    mailings: object
    emails: dict

    def moved(self, day, campaign):
        """Last year's ISO ``day`` as many days from this campaign's first day.

        Raises ``ValueError`` without last year's first day, or where the calendar
        ends.
        """
        if self.mailings.start_date is None:
            raise ValueError("The file has no usable dates.")
        away = date.fromisoformat(day) - date.fromisoformat(self.mailings.start_date)
        try:
            return (date.fromisoformat(campaign["start_date"]) + away).isoformat()
        except OverflowError:
            raise ValueError("No calendar has that day.") from None


@lru_cache(maxsize=1)
def _read(sha256):
    """The ``Mailings`` of the kept file with this digest, or None if this release
    refuses it.

    Kept for the process, since the page and its stepper both ask on every load and the
    file may have 28 MB. The digest says all: the same bytes give the same answer.

    On purpose without ``READ_LOCK``, which other reads of the bytes wait for: this
    happens once in a web process, decodes no picture, and the page has to be drawn.
    Raises ``LookupError``, which isn't kept, for a file that is gone by now.
    """
    rows = CampaignSetupUpload.objects.filter(sha256=sha256)
    data = rows.values_list("data", flat=True).first()
    if data is None:
        raise LookupError("The starting file was deleted just now.")
    try:
        return mailings(bytes(data))
    except SetupFileRefused:
        return None


@lru_cache(maxsize=1)
def _notes(sha256):
    """What the reader has to say of the kept file: ``(things to check, whether the
    page has any line)``. A file that is refused has a line and nothing to check.

    That reads all of the file, so it is kept as ``_read`` is, and done under
    ``READ_LOCK`` without waiting: ``FileBusy`` isn't kept. What the database
    refuses is undone inside the lock, which can then be given back.
    """
    with files.FileLock(files.READ_LOCK), transaction.atomic():
        rows = CampaignSetupUpload.objects.filter(sha256=sha256)
        data = rows.values_list("data", flat=True).first()
        if data is None:
            return 0, False
        try:
            checked = files.check(bytes(data))
        except SetupFileRefused:
            return 0, True
        # Counted as the page lists them.
        return len(files.groups(checked.check)), bool(checked.check or checked.left)


def _kept(campaign):
    """The digest of the kept file that ``campaign`` is a draft from, or None."""
    kept = files.waiting()
    return kept.sha256 if kept is not None and made_from_file(campaign) else None


def refused(campaign):
    """Whether ``campaign`` came from the kept file and this release refuses it."""
    sha256 = _kept(campaign)
    try:
        return sha256 is not None and _read(sha256) is None
    except LookupError:
        return False


def last_year(configuration, campaign):
    """The ``LastYear`` of a draft created from the kept file, or None.

    An email is followed through every edit since (``email_order.first_written``), so
    a schedule sends the text that came along with it as it is now. An invitation
    written since the campaign was created corrects last year's, so it is sent instead,
    as Home opens it (#4189). A reminder written since is not: nothing says which of
    several it corrects.
    """
    sha256 = _kept(campaign)
    try:
        found = None if sha256 is None else _read(sha256)
    except LookupError:
        found = None
    if found is None:
        return None
    version = configuration.active_configuration
    now = {
        row["id"]: row
        for row in version.canonical_document["sections"].get("content", [])
        if row["values"]["campaign_id"] == str(campaign.pk)
    }
    places = first_written(version.pk, campaign.pk)
    first = {
        written: record for record, (_, written) in places.items() if record in now
    }
    keys = {row["text"] for row in found.schedules} - {None}
    emails = {key: first.get(text_id(campaign.pk, key)) for key in keys}
    invitations = [
        row for row in schedulable(now.values()) if row["values"]["slot"] == "initial"
    ]
    if invitations:
        newest = latest_first(version, campaign.pk, invitations, places)[0]["id"]
        # Every campaign's first emails are written by the change that creates it.
        if places[newest][0] > min(position for position, _ in places.values()):
            emails |= {key: newest for key in keys if key.startswith("email.initial.")}
    return LastYear(found, emails)


def schedules(last, campaign, now):
    """``(entries, left)``: last year's invitation and reminders for this campaign.

    ``entries`` are those of ``schedule_suggestions.entries``, the invitation first.
    They are None when there is no invitation to offer, so that the usual set takes
    their place, and empty once the invitation's time has passed: then nothing may be
    suggested at all. ``left`` has a line for each one that isn't offered.
    """
    entries, left, moments, invited = [], [], set(), None
    # The invitation first: every reminder is held against it.
    rows = sorted(
        last.mailings.schedules,
        key=lambda row: (row["kind"] != "initial", row["date"], row["time"]),
    )
    for row in rows:
        entry = {
            "kind": row["kind"],
            "date": None,
            "time": row["time"][:5],
            "template_version": last.emails.get(row["text"]),
        }
        why = due = None
        try:
            entry["date"] = last.moved(row["date"], campaign)
            due = _due(entry, campaign)
        except ValueError:
            why = _("It falls outside this campaign's dates.")
        if entry["template_version"] is None:
            why = _("Its email isn't there.")
        elif why is None and row["kind"] == "initial" and invited is not None:
            why = _("A campaign has one invitation.")
        elif why is None and row["kind"] == "reminder":
            if invited is None:
                why = _("Last year's invitation isn't suggested.")
            elif due <= invited:
                why = _("It isn't after the invitation.")
            elif due in moments:
                why = _("Another reminder is sent at the same time.")
        if why is None and len(entries) == SCHEDULE_LIMIT:
            why = _("At most %(most)s schedules can be added at once.") % {
                "most": SCHEDULE_LIMIT
            }
        if why is not None:
            left.append(Line(_label(entry, row), (why,)))
            continue
        if row["kind"] == "initial":
            invited = due
        moments.add(due)
        entries.append(entry)
    if invited is None:
        return None, left
    return (entries if invited > now else []), left


def _due(entry, campaign):
    """When a schedule is sent, or ``ValueError`` if it isn't one of this campaign."""
    return schedule_values(
        {
            "campaign_id": _NIL,
            "kind": entry["kind"],
            "date": entry["date"],
            "time": f"{entry['time']}:00",
            "weekday": None,
            "template_version": _NIL,
            "subject": "-",
        },
        campaign,
    )


def _label(entry, row):
    """How a schedule that isn't offered is named: by the day it would have now, or
    by last year's where none can be worked out."""
    moved, first = entry["date"] is not None, row["kind"] == "initial"
    if moved and first:
        words = _("Invitation that would be sent on %(day)s")
    elif moved:
        words = _("Reminder that would be sent on %(day)s")
    elif first:
        words = _("Last year's invitation of %(day)s")
    else:
        words = _("Last year's reminder of %(day)s")
    day = date.fromisoformat(entry["date"] or row["date"])
    return words % {"day": dates.format_date(day)}


def _report_label(name):
    """How a report email is named in a line, as the reader names it."""
    return _("Report email: %(name)s") % {"name": shown_name(name)}


def reports(last, campaign, campaign_id, now, there=()):
    """``(values, left)``: last year's report emails for this campaign.

    ``values`` are complete report values by the key ``last_1``, ``last_2`` and so on:
    a key is the report's place among those that the reader kept, so it means the same
    report on the page and in its save. The file has groups alone, and no paused or
    skipped send. A report whose name is in ``there`` (``name_key``) is in the campaign
    already, so ``left`` doesn't say why it would not be offered.
    """
    from parishkit.stewardship.reports.report_email_list import next_send

    offered, left = {}, []
    for number, row in enumerate(last.mailings.reports, 1):
        values = deepcopy(row) | {
            "campaign_id": str(campaign_id),
            "kind": "report",
            "recipients": [{"group": group} for group in row["recipients"]],
            "skip_dates": [],
            "paused_ranges": [],
            "slot_basis": "send_date",
        }
        values, gone = _with_offered_charts(values, campaign)
        why = None
        try:
            values["schedule"] = _moved_rule(last, row["schedule"], campaign)
            if refused_parts(values):
                raise ValueError("Its moved dates are refused.")
        except ValueError:
            why = _("Its dates don't fit this campaign.")
        else:
            if next_send(values, campaign, now) is None:
                why = _("Its last send would be in the past.")
        if not values["blocks"]:
            why = _("All it shows needs Financial stewardship.")
        if why is None:
            offered[f"last_{number}"] = values
        elif name_key(row["name"]) in there:
            continue
        if words := [why] if why else gone:
            left.append(Line(_report_label(row["name"]), tuple(words)))
    return offered, left


def _with_offered_charts(values, campaign):
    """``(values, words)``: a report whose chosen charts are those that this campaign
    has, and a sentence about each one that it lost.

    Only the pledges chart depends on the campaign. A block that chose nothing else
    goes, since it would draw all the other charts instead.
    """
    from parishkit.stewardship.reports.report_email_editor import (
        CHART_LABELS,
        chart_choice,
        offered_charts,
        stored_charts,
        with_charts,
    )

    choice, offered = chart_choice(values), offered_charts(campaign)
    gone = [key for key in choice or () if key not in offered]
    if not gone:
        return values, []
    kept = [key for key in choice if key in offered]
    if kept:
        values = with_charts(values, stored_charts(kept, None, campaign))
    else:
        blocks = values["blocks"]
        values = values | {
            "blocks": [one for one in blocks if one["block"] != "participation_charts"]
        }
    words = _("Its chart “%(chart)s” is left out: it needs Financial stewardship.")
    return values, [words % {"chart": CHART_LABELS[key]} for key in gone]


def _moved_rule(last, schedule, campaign):
    """A report's schedule with each of its calendar dates moved. Bounds that name the
    campaign's own days ("campaign_start") follow it by themselves."""
    moved = dict(schedule)
    for part in ("date", "from", "until"):
        value = moved.get(part)
        if value is not None and value[:1].isdigit():
            moved[part] = last.moved(value, campaign)
    return moved


def not_offered(last, campaign, campaign_id, now, saved=(), *, added=False):
    """Everything of last year's that isn't suggested, as the pages list it.

    ``saved`` are the names of the campaign's report emails. One of last year's with
    such a name isn't suggested either. Once schedules are ``added`` nobody can tell
    it from a report that was, so nothing is said of it.
    """
    there = {name_key(name) for name in saved}
    _entries, mail = schedules(last, campaign, now)
    _values, report = reports(last, campaign, campaign_id, now, there)
    taken = [
        Line(
            _report_label(row["name"]),
            (_("This campaign already has a report email with this name."),),
        )
        for row in last.mailings.reports
        if not added and name_key(row["name"]) in there
    ]
    return files.groups((*last.mailings.left, *mail, *report, *taken))


def left_over(last, configuration, campaign, now):
    """``not_offered`` for the campaign as it is applied."""
    from parishkit.stewardship.reports.report_email_list import report_records

    from .schedule_reads import campaign_schedules

    rows = report_records(configuration, campaign.pk)
    return not_offered(
        last,
        campaign.active_configuration.values,
        campaign.pk,
        now,
        [row["values"]["name"] for row in rows],
        added=bool(campaign_schedules(configuration, campaign.pk)),
    )


def to_check():
    """How many things the kept file has under Please check, for a campaign that is
    known to come from a file (``made_from_file``).

    None once the file is gone, or this release refuses it, and "some" while another
    file is read. One small query, and the reading of the file once in a web process.

    Go live's Check step must open whatever the file does to the reader, so any
    other failure is logged by its kind and counts as nothing to check.
    """
    try:
        kept = files.waiting()
        return None if kept is None else _notes(kept.sha256)[0] or None
    except files.FileBusy:
        return "some"
    except Exception as error:
        emit_failure(
            error,
            event=Event.REPORT_SHAPING_FAILED,
            level=logging.WARNING,
            name_class=True,
        )
        return None


def to_read(configuration, campaign, now):
    """Whether the page of the kept file has something to say about ``campaign``.

    Pages link it only then. While another file is read it counts as having something.
    """
    sha256 = _kept(campaign)
    if sha256 is None:
        return False
    try:
        if _notes(sha256)[1]:
            return True
    except files.FileBusy:
        return True
    last = last_year(configuration, campaign)
    return last is not None and bool(left_over(last, configuration, campaign, now))
