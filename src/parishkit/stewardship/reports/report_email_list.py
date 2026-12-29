"""The Report emails page's rows, read once for the page and the command line.

The report-emails spec (#1786, "Report list" and "Past sends") lists each
report email of the current campaign: its name, its schedule in plain
words, its recipients in short, its next and last send, a status and the
actions its status allows (the spec's action matrix). Each report's past
sends are listed with it, newest first, and the deleted reports that sent
something are listed apart, so history is never lost.

Everything here is read from the applied configuration (the report values)
and from bindings only: preparations, snapshot and recipient bindings,
outbox states and task states, never a send's compiled content. The one
exception is a list block's count ("12 open requests"), read from the
snapshot's block data, which the saved copy page reads anyway.

Nothing here takes a request or checks authority; ``report_email_views``
admits first and calls ``listing`` inside its own read snapshot.
"""

import re
from dataclasses import replace
from datetime import UTC, date, datetime
from uuid import UUID

from django.db.models import (
    Case,
    CharField,
    Exists,
    OuterRef,
    Q,
    Subquery,
    Value,
    When,
)
from django.utils.translation import gettext_lazy as _
from django.utils.translation import ngettext

from parishkit.stewardship.accounts.models import AddressRule
from parishkit.stewardship.accounts.past_sends import (
    REPORT_MAY_BE_EMPTY,
    report_notice,
    report_past,
)
from parishkit.stewardship.accounts.past_sends import When as Mailed
from parishkit.stewardship.campaigns.models import ScheduleRevision
from parishkit.stewardship.campaigns.report_values import paused_since
from parishkit.stewardship.campaigns.schedule_evaluation import ReportPlan
from parishkit.stewardship.campaigns.schedule_models import (
    ScheduleDefinition,
    ScheduleOccurrence,
)
from parishkit.stewardship.jobs.delivery_metadata import OUTCOMES
from parishkit.stewardship.jobs.delivery_reads import (
    CHANGE_OVERDUE_TEXT,
    CHANGE_WAITING_TEXT,
    overtaken_change,
)
from parishkit.stewardship.jobs.models import TaskRun
from parishkit.stewardship.jobs.outbox_models import OutboxEvent
from parishkit.stewardship.jobs.stuck_mail import STUCK, shown_state, stuck
from parishkit.stewardship.wall_clock import WEEKDAYS
from parishkit.stewardship.web.tables import paginate

from .report_blocks import REGISTRY
from .report_blocks.registry import LIST
from .report_email_cohort import losing_recipients, resolve_cohort
from .report_email_manual import RECIPIENT_REMOVED_TEXT
from .report_email_models import (
    ReportEmailPreparation,
    ReportEmailRecipient,
    ReportEmailSnapshot,
)

# The command line's ``sends`` and ``show`` read this many newest sends.
SENDS_SHOWN = 20
# The pages' Past sends tables show this many sends per page by default
# (spec, "Past sends"), one of the shared navigator's sizes.
SENDS_PAGE = 25

UPCOMING, SENDING, PAUSED, DONE, ATTENTION = (
    "upcoming",
    "sending",
    "paused",
    "done",
    "attention",
)
STATUS_LABELS = {
    UPCOMING: _("Upcoming"),
    SENDING: _("Sending"),
    PAUSED: _("Paused"),
    DONE: _("Done"),
    ATTENTION: _("Needs attention"),
}
# A past send's result, in the spec's words.
SENT, NOTHING, NOBODY, CANCELLED, FAILED, UNCERTAIN, IN_PROGRESS = (
    "sent",
    "nothing",
    "nobody",
    "cancelled",
    "failed",
    "uncertain",
    "sending",
)
RESULT_LABELS = {
    SENT: _("Sent"),
    NOTHING: _("Not sent: nothing to report"),
    NOBODY: _("Not sent: no current recipients"),
    CANCELLED: _("Not sent: cancelled"),
    FAILED: _("Failed"),
    # Sent mail's own words. Staff can't open Sent mail, so the label doesn't
    # name it; an Administrator has its link beside the label (#4195).
    UNCERTAIN: OUTCOMES["delivery_unknown"],
    IN_PROGRESS: _("Sending"),
}
HOW_LABELS = {
    "scheduled": _("Scheduled"),
    "manual": _("Send now"),
    "recovery": _("Recovery"),
}

# Why an action of the matrix is unavailable, said beside the greyed icon.
IN_PROGRESS_REASON = _("A send of this report is in progress")
ATTENTION_REASON = _("A send needs attention on Sent mail first")
STUCK_REASON = _(
    "An email of one of its sends failed: choose Try again now on its Sent mail "
    "page first"
)
NOTHING_AHEAD = _("No send is ahead to pause")
ARCHIVED_REASON = _("The campaign is archived")

# Task states of a send still being prepared, and those that stopped it.
_ACTIVE_TASKS = frozenset({"queued", "running", "retry_wait"})
_STOPPED_TASKS = frozenset({"abandoned", "failed"})
_FINAL_MESSAGES = frozenset({"delivered", "permanent_failure", "cancelled"})
# What a report's stuck emails (``stuck_mail``, #3734: nothing sends them
# without a person) let a change do (``open_sends``). RELEASABLE: the mail
# service certainly has none of them, so Edit and Delete may cancel them for
# good (``stewardship_schedule_cancel_v1``). UNRELEASABLE: a try of one may
# have reached the mail service, so it must be tried again or settled first.
RELEASABLE, UNRELEASABLE = "releasable", "unreleasable"
# ``open_sends``: a send is being prepared, on its way or uncertain.
IN_FLIGHT = "in_flight"
# What an email cancelled for its send's sake reads as here, in place of
# ``cancelled``: a change to its report, a recovery or the campaign's close
# cancelled it. The one other reason is the recipient's own: a user who no
# longer receives the report (``recipient_revoked``).
WITHDRAWN = "withdrawn"
_OPEN_PHASES = frozenset({"dates", "cover", "inputs", "capture", "fanout"})

GROUP_LABELS = {
    "administrators": _("All Administrators"),
    "staff": _("All Staff"),
}
FROM_LABELS = {
    "campaign_start": _("from the campaign's first day"),
    "day_after_campaign_start": _("from the day after the campaign starts"),
}
UNTIL_LABELS = {
    "campaign_end": _("until the campaign's last day"),
    "day_after_campaign_end": _("until the day after it ends"),
    "first_send_after_campaign_end": _("until the first send after it ends"),
    "archive": _("until the site is taken down"),
}


def report_records(configuration, campaign_id):
    """The campaign's report emails in the applied configuration, by name.

    Each is ``{"id", "values"}``, ``id`` the record's (and its schedule
    definition's) stable UUID as text.
    """
    rows = [
        {"id": row["id"], "values": row["values"]}
        for row in configuration.active_configuration.canonical_document[
            "sections"
        ].get("schedules", [])
        if row["values"].get("kind") == "report"
        and row["values"]["campaign_id"] == str(campaign_id)
    ]
    return sorted(rows, key=lambda row: (row["values"]["name"].casefold(), row["id"]))


def user_names(configuration):
    """Each Admin portal user's name (or address), by record id."""
    return version_user_names(configuration.active_configuration)


def version_user_names(version):
    """Each Admin portal user's name (or address) in one applied version."""
    return {
        row["id"]: row["values"].get("name") or row["values"].get("email", "")
        for row in version.canonical_document["sections"].get("login_rules", [])
        if row["values"].get("kind") == "user"
    }


def plan(values, campaign):
    """The report's schedule evaluator against the campaign's values."""
    return ReportPlan.from_values(values, campaign)


def next_send(values, campaign, now):
    """The report's next send after ``now`` (a ``ScheduleSlot``), or None.

    A paused report has none: its sends stay off until Resume.
    """
    return plan(values, campaign).next_slot(after=now)


def resumed_values(values, now):
    """The report's values as a Resume applied at ``now`` leaves them.

    The open pause is closed at ``now``, as Resume closes it (spec, "Pause
    and resume"), so a send due inside the pause is never one.
    """
    ranges = list(values["paused_ranges"])
    if ranges and ranges[-1]["end"] is None:
        if now <= datetime.fromisoformat(ranges[-1]["start"]):
            # Paused this very moment: nothing fell inside the pause yet.
            ranges.pop()
        else:
            ranges[-1] = ranges[-1] | {"end": now.astimezone(UTC).isoformat()}
    return values | {"paused_ranges": ranges}


def resumed_send(values, campaign, now):
    """The send a Resume applied now would make next, or None."""
    return next_send(resumed_values(values, now), campaign, now)


def schedule_words(values, campaign, now):
    """The report's schedule in plain words, as ordered segments.

    Each segment is ``("text", words)``, ``("date", date)`` (a calendar
    date, drawn in the parish's format), ``("time", instant)`` (an instant
    drawn as this browser's clock time) or ``("instant", instant)`` (drawn
    as this browser's date and time); text segments carry their own
    spacing, so the segments are drawn side by side. The time is that of
    the report's next send (else its first), so it reads in the reader's
    zone. "Every day at 7:00 AM, from the day after the campaign starts
    until the day after it ends."; "Once, <date and time>".
    """
    schedule = values["schedule"]
    evaluator = plan(values, campaign)
    if schedule["type"] == "once":
        return [("text", f"{_('Once')}, "), ("instant", evaluator.one_time_due)]
    # Any send's time will do to write the clock time; skipped and paused
    # sends count too, so a paused report still names its time.
    unpaused = plan(values | {"paused_ranges": [], "skip_dates": []}, campaign)
    upcoming = unpaused.next_slot(after=now) or next(
        iter(unpaused.page(through=datetime.max.replace(tzinfo=UTC), limit=1).slots),
        None,
    )
    if schedule["frequency"] == "daily":
        lead = _("Every day at")
    else:
        days = [str(WEEKDAYS[day]) for day in schedule["weekdays"]]
        lead = _("Every %(days)s at") % {"days": _join(days)}
    segments = [("text", f"{lead} ")]
    if upcoming is not None:
        segments.append(("time", upcoming.due_at))
    else:
        segments.append(("text", schedule["time"][:5]))
    segments += _bound(schedule["from"], FROM_LABELS, _("from"), ", ")
    segments += _bound(schedule["until"], UNTIL_LABELS, _("until"), " ")
    segments.append(("text", "."))
    return segments


def _bound(value, labels, word, before):
    """One repeat bound's segments: its words, or the word and a chosen date."""
    if value in labels:
        return [("text", f"{before}{labels[value]}")]
    return [("text", f"{before}{word} "), ("date", date.fromisoformat(value))]


def _join(names):
    """Names joined in plain English: one alone, two with "and", more with commas."""
    if len(names) < 3:
        return " and ".join(names)
    return ", ".join(names[:-1]) + ", and " + names[-1]


def entry_label(entry, names):
    """How one recipient entry is named: a group, a user or an address."""
    ((kind, value),) = entry.items()
    if kind == "group":
        return str(GROUP_LABELS[value])
    if kind == "user":
        return names.get(value) or str(_("a removed user"))
    return value


def empty_groups(values, rules):
    """The recipient entries that are a group nobody is in now (#4227).

    ``rules`` are ``resolve_cohort``'s, which decides who is in a group.
    """
    return [
        entry
        for entry in values["recipients"]
        if "group" in entry and not resolve_cohort({"recipients": [entry]}, rules)
    ]


def recipients_short(values, names, empty=()):
    """The recipients in short: "All Administrators and 2 others".

    A group in ``empty`` (``empty_groups``) says so, also one that the short
    form leaves to the others: "All Administrators and 1 other (All Staff: 0
    people now)". Its report reaches fewer people than it seems to, or nobody.
    """
    entries = values["recipients"]
    first = entry_label(entries[0], names)
    if entries[0] in empty:
        first = _("%(group)s (0 people now)") % {"group": first}
    others = len(entries) - 1
    if not others:
        return first
    words = ngettext(
        "%(first)s and %(count)s other", "%(first)s and %(count)s others", others
    ) % {"first": first, "count": others}
    hidden = [entry_label(entry, names) for entry in entries[1:] if entry in empty]
    if hidden:
        words = _("%(recipients)s (%(groups)s: 0 people now)") % {
            "recipients": words,
            "groups": _join(hidden),
        }
    return words


def _how(slot):
    """How a send was made, from its occurrence's slot.

    A manual send has its ``manual:`` occurrence from the moment it is
    requested; a scheduled send has none while it is still finding its
    slots, so no slot means scheduled.
    """
    if slot is None:
        return "scheduled"
    if slot.startswith("manual:"):
        return "manual"
    if slot.startswith("recovery:"):
        return "recovery"
    return "scheduled"


def _list_items(blocks):
    """A list block's kept items in a snapshot's block data, or None."""
    for entry in blocks or ():
        block = REGISTRY.get(entry.get("block"))
        if block is not None and block.kind == LIST and entry.get("data"):
            return entry["data"].get("items", [])
    return None


def _list_count(blocks):
    """A list block's item count in a snapshot's block data, or None."""
    items = _list_items(blocks)
    return None if items is None else len(items)


def _list_stages(blocks):
    """The email's requests heading for a send that kept their stages, or None.

    A send captured since #2331 keeps each request's stage, and its email
    named them ("To review 10 · To handle 3"); an earlier send's count is
    shown as its email said it ("N open requests").
    """
    from .report_blocks.additional_information import stage_heading

    items = _list_items(blocks)
    if not items or any(len(item) != 6 for item in items):
        return None
    return stage_heading([item[5] for item in items])


def _result(phase, task_state, skipped, messages):
    """One send's result from its phase, task and message states.

    ``skipped`` says the send completed with nothing to report (no block
    had content and the report sends only then); a completed send that
    made no message otherwise had no current recipient. ``messages`` are the
    states its emails read as (``sent_messages``): a stuck one is Failed,
    and a send of which none went out is cancelled, not without recipients,
    when one was cancelled for the send's sake (``WITHDRAWN``, #3734).
    """
    if phase in _OPEN_PHASES:
        return FAILED if task_state in _STOPPED_TASKS else IN_PROGRESS
    if not messages:
        return NOTHING if skipped else NOBODY
    states = set(messages)
    if states - _FINAL_MESSAGES - {STUCK, WITHDRAWN}:
        return UNCERTAIN if "delivery_unknown" in states else IN_PROGRESS
    if states & {"permanent_failure", STUCK}:
        return FAILED
    if "delivered" in states:
        return SENT
    return CANCELLED if WITHDRAWN in states else NOBODY


def sent_messages(recipients):
    """Annotate a report's recipient rows with how their emails stand (#3734).

    ``shown`` is the state each email reads as (``stuck_mail.shown_state``,
    or ``WITHDRAWN`` when it was cancelled for its send's sake; the reason is
    read from its journal, as the Web login may not read it on the message) and
    ``releasable`` whether a stuck one may be cancelled for good, because
    the mail service certainly never took it.

    An email handed to the mail service (``submitting``) leaves that state
    only as accepted, refused, uncertain (``delivery_unknown``) or, for an
    idempotent provider, tried again though the answer was lost
    (``retry_idempotent``); each step is journalled. So a waiting email with
    neither of the last two in its journal was never taken, however often it
    was tried. One that was ever uncertain stays held even after an
    Administrator resent it: the earlier try may have arrived, and
    cancelling the email would leave later sends waiting for a decision on
    it (#1872).
    """
    journal = OutboxEvent.objects.filter(message_id=OuterRef("outbox_id"))
    doubtful = journal.filter(
        Q(state="delivery_unknown") | Q(action="retry_idempotent")
    )
    withdrawn = journal.filter(action="cancel_unsent").exclude(
        reason="recipient_revoked"
    )
    return recipients.annotate(
        shown=Case(
            When(
                Q(outbox__state="cancelled") & Exists(withdrawn), then=Value(WITHDRAWN)
            ),
            default=shown_state("outbox__"),
            output_field=CharField(),
        ),
        releasable=Case(
            When(stuck("outbox__") & ~Exists(doubtful), then=Value(True)),
            default=Value(False),
        ),
    )


def stuck_kind(messages):
    """``RELEASABLE``, ``UNRELEASABLE`` or None (none stuck) for some emails.

    ``messages`` are ``(shown, releasable)`` pairs (``sent_messages``).
    """
    kinds = [releasable for shown, releasable in messages if shown == STUCK]
    if not kinds:
        return None
    return RELEASABLE if all(kinds) else UNRELEASABLE


def open_sends(mode, **reports):
    """What each report's open sends hold a change for, by definition id (text).

    ``reports`` filters the preparations read: ``definition_id`` for one
    report, ``campaign_id`` for the campaign's. A report without an open send
    is absent. ``IN_FLIGHT`` while a send is being prepared, or an email of
    one is on its way or uncertain; else, when emails failed before they were
    sent and nothing sends them without a person (#3734), their
    ``stuck_kind``. Every send of a report counts, not only its last. Two
    queries, whatever the number of reports.
    """
    found = {
        str(definition): IN_FLIGHT
        for definition in ReportEmailPreparation.objects.filter(mode=mode, **reports)
        .exclude(phase__in=("complete", "cancelled"))
        .values_list("definition_id", flat=True)
    }
    unsettled = {}
    for definition, *message in sent_messages(
        ReportEmailRecipient.objects.filter(
            snapshot__preparation__mode=mode,
            outbox_id__isnull=False,
            **{f"snapshot__preparation__{key}": reports[key] for key in reports},
        ).exclude(outbox__state__in=_FINAL_MESSAGES)
    ).values_list("snapshot__preparation__definition_id", "shown", "releasable"):
        unsettled.setdefault(str(definition), []).append(tuple(message))
    for definition, emails in unsettled.items():
        moving = any(shown != STUCK for shown, _releasable in emails)
        found.setdefault(definition, IN_FLIGHT if moving else stuck_kind(emails))
    return found


def report_sends(campaign_id, mode, definition_ids=None, *, limit=SENDS_SHOWN):
    """Each report's newest sends, by definition id (text), newest first.

    ``definition_ids`` limits the reports read (None: every report of the
    campaign). A send is ``{"id", "kind", "made_at", "how", "as_of",
    "recipients", "result", "count", "stages", "name"}``: ``kind`` is ``report`` for
    a report email send (``id`` its preparation's, which names its saved
    copy) and ``daily``/``weekly`` for a digest the report was converted
    from (``id`` the digest snapshot's); ``recipients`` counts the
    messages made; ``count`` is a list block's item count (None without
    one) and ``stages`` its email's heading naming their stages (None for
    a send made before #2331 kept them); ``name`` is the report's name as
    the send's revision had it. A cancelled preparation is no send and is
    left out. Only ``mode``'s
    sends are listed: a Testing rehearsal's are not Production history.
    """
    listed = _listed(campaign_id, mode, definition_ids)
    return _hydrated({definition: kept[:limit] for definition, kept in listed.items()})


def sends_prefix(report_id):
    """The query-parameter prefix of one report's Past sends navigator.

    It is the report's UUID without dashes (``s<32 hex>_``), so each
    report's past sends page on their own on one page, as the UX
    conventions' prefixed tables do, and its anchor (``s<hex>-table``) is
    a valid element id.
    """
    return f"s{UUID(str(report_id)).hex}_"


# The page and size keys of every report's Past sends navigator.
_SENDS_PARAMETER = re.compile(r"s[0-9a-f]{32}_(?:page|size)")


def sends_parameters(parameters):
    """The Past sends navigators' page and size keys among ``parameters``."""
    return {key for key in parameters if _SENDS_PARAMETER.fullmatch(key)}


def paged_sends(campaign_id, mode, parameters, definition_ids=None, *, carry=()):
    """Each report's past sends as one page of its Past sends table.

    ``parameters`` are the page's validated single values (``filters``):
    each report reads its own ``<prefix>page`` and ``<prefix>size``
    (``sends_prefix``), and a key naming a report not listed is ignored.
    Every navigator keeps the other reports' keys and ``carry`` (the Edit
    page's ``send`` and ``calendar``), never a one-time notice such as Send
    now's ``requested``. A malformed page or size is refused (ValueError);
    a page past the end shows the last page. Returns, by definition id,
    ``{"table", "newest", "name"}``: the ``TablePage`` of the sends shown
    (``report_sends``' shape), the newest send, which gives the report its
    status and last send, and the name the newest named send's revision
    had (a deleted report's name). Only the sends shown are read in full.
    """
    listed = _listed(campaign_id, mode, definition_ids)
    paging = {key: parameters[key] for key in sorted(sends_parameters(parameters))}
    tables = {}
    for definition, kept in listed.items():
        prefix = sends_prefix(definition)
        tables[definition] = paginate(
            kept,
            paging,
            prefix=prefix,
            default=SENDS_PAGE,
            carry=[
                *carry,
                *(
                    (key, value)
                    for key, value in paging.items()
                    if not key.startswith(prefix)
                ),
            ],
        )
    # The newest send leads each list, so one read serves both its status
    # and the page shown (which may be page 1 and repeat it).
    full = _hydrated(
        {
            definition: [kept[0], *tables[definition].rows]
            for definition, kept in listed.items()
        }
    )
    return {
        definition: {
            "table": replace(tables[definition], rows=full[definition][1:]),
            "newest": full[definition][0],
            "name": next((row["name"] for row in kept if row.get("name")), None),
        }
        for definition, kept in listed.items()
    }


def _listed(campaign_id, mode, definition_ids):
    """Every send of each report, by definition id (text), newest first.

    A report email send is still its preparation's row here: ``_hydrated``
    makes it a send once its snapshot and messages are read, so a page
    reads only the sends it shows in full, never every snapshot's blocks.
    A converted digest's send (``kind`` set) is already whole; digests
    are older than every report send, so they follow them.
    """
    query = ReportEmailPreparation.objects.filter(campaign_id=campaign_id, mode=mode)
    if definition_ids is not None:
        query = query.filter(definition_id__in=list(definition_ids))
    # A cancelled preparation is no send, and neither is one that completed
    # without an occurrence: it found no slot to cover (after a revision
    # change, say).
    rows = list(
        query.exclude(phase="cancelled")
        .exclude(phase="complete", occurrence_id__isnull=True)
        .annotate(
            slot=Subquery(
                ScheduleOccurrence.objects.filter(pk=OuterRef("occurrence_id")).values(
                    "slot"
                )[:1]
            ),
            # The newest run of the send's task chain: a retry is a new run
            # of the same root (the Send now guard reads it the same way).
            task_state=Subquery(
                TaskRun.objects.filter(root_id=OuterRef("task_id"))
                .order_by("-retry_sequence")
                .values("state")[:1]
            ),
            name=Subquery(
                ScheduleRevision.objects.filter(pk=OuterRef("revision_id")).values(
                    "values__name"
                )[:1]
            ),
            content_required=Subquery(
                ScheduleRevision.objects.filter(pk=OuterRef("revision_id")).values(
                    "values__content_required"
                )[:1]
            ),
        )
        .order_by("-created_at", "-id")
        .values(
            "id",
            "definition_id",
            "phase",
            "created_at",
            "as_of",
            "slot",
            "task_state",
            "name",
            "content_required",
        )
    )
    listed = {}
    for row in rows:
        listed.setdefault(str(row["definition_id"]), []).append(row)
    for definition, send in _digest_sends(campaign_id, definition_ids):
        listed.setdefault(str(definition), []).append(send)
    return listed


def _hydrated(chosen):
    """Each list of ``chosen`` (``_listed`` rows) with its report sends read whole.

    Two reads serve every list: the snapshots and the message states of the
    report sends named, which ``_send`` turns into their rows.
    """
    ids = [row["id"] for kept in chosen.values() for row in kept if "kind" not in row]
    snapshots = {
        row["preparation_id"]: row
        for row in ReportEmailSnapshot.objects.filter(preparation_id__in=ids).values(
            "preparation_id", "has_content", "created_at", "blocks"
        )
    }
    messages = {}
    for preparation, shown in sent_messages(
        ReportEmailRecipient.objects.filter(
            snapshot__preparation_id__in=ids, outbox_id__isnull=False
        )
    ).values_list("snapshot__preparation_id", "shown"):
        messages.setdefault(preparation, []).append(shown)
    return {
        definition: [
            row
            if "kind" in row
            else _send(row, snapshots.get(row["id"]), messages.get(row["id"], []))
            for row in kept
        ]
        for definition, kept in chosen.items()
    }


def _send(row, snapshot, states):
    """One report email send's row (``report_sends``).

    ``states`` are what its emails read as (``sent_messages``' ``shown``).
    """
    return {
        "id": row["id"],
        "kind": "report",
        "made_at": snapshot["created_at"] if snapshot else row["created_at"],
        "how": _how(row["slot"]),
        "as_of": row["as_of"],
        "recipients": len(states),
        "result": _result(
            row["phase"],
            row["task_state"],
            # Send now always sends, so only a scheduled send is skipped.
            bool(
                snapshot
                and not snapshot["has_content"]
                and row["content_required"]
                and _how(row["slot"]) != "manual"
            ),
            states,
        ),
        "count": _list_count(snapshot["blocks"]) if snapshot else None,
        "stages": _list_stages(snapshot["blocks"]) if snapshot else None,
        "name": row["name"],
        "copy": snapshot is not None and bool(states),
    }


def _digest_sends(campaign_id, definition_ids):
    """The Daily and Weekly digests converted reports sent before they were ones.

    Each is ``(definition id, send)``, newest first. The conversion kept
    each digest's definition UUID (spec, "Conversion"), so a digest
    snapshot names its report through its preparation.
    """
    from .digest_models import DailyDigestReady, DailyDigestSnapshot
    from .weekly_models import WeeklyDigestSnapshot, WeeklyManualRequest

    daily = DailyDigestSnapshot.objects.filter(
        campaign_id=campaign_id,
        pk__in=DailyDigestReady.objects.values("snapshot_id"),
    )
    weekly = WeeklyDigestSnapshot.objects.filter(campaign_id=campaign_id)
    if definition_ids is not None:
        daily = daily.filter(preparation__definition_id__in=list(definition_ids))
        weekly = weekly.filter(preparation__definition_id__in=list(definition_ids))
    manual = set(
        WeeklyManualRequest.objects.filter(campaign_id=campaign_id).values_list(
            "pk", flat=True
        )
    )
    old = [
        (
            row["preparation__definition_id"],
            {
                "id": row["pk"],
                "kind": "daily",
                "made_at": row["observed_at"],
                "how": "recovery" if len(row["covered_dates"]) > 1 else "scheduled",
                "as_of": None,
                "through_date": row["through_date"],
                "recipients": None,
                "result": SENT,
                "count": None,
                "stages": None,
                "name": None,
                "copy": True,
            },
        )
        for row in daily.values(
            "pk",
            "observed_at",
            "through_date",
            "covered_dates",
            "preparation__definition_id",
        )
    ] + [
        (
            row["preparation__definition_id"],
            {
                "id": row["pk"],
                "kind": "weekly",
                "made_at": row["observed_at"],
                "how": "manual" if row["preparation_id"] in manual else "scheduled",
                "as_of": row["observed_at"],
                "recipients": None,
                "result": SENT,
                "count": None,
                "stages": None,
                "name": None,
                "copy": True,
            },
        )
        for row in weekly.values(
            "pk", "observed_at", "preparation_id", "preparation__definition_id"
        )
    ]
    old.sort(key=lambda item: item[1]["made_at"], reverse=True)
    return old


def _open_send(sends):
    """The status a report's newest send gives it, or None when it is settled."""
    if not sends:
        return None
    result = sends[0]["result"]
    if result == IN_PROGRESS:
        return SENDING
    if result in (FAILED, UNCERTAIN):
        return ATTENTION
    return None


def status(values, sends, upcoming, *, stuck=None):
    """A report's status (spec, "Report list"), most pressing first.

    ``sends`` are its past sends (``report_sends``), newest first, and
    ``upcoming`` its next send or None. ``stuck`` is what its emails that
    failed before they were sent let a change do (``open_sends``): with one
    in any of its sends, however old, the report needs attention.
    """
    pressing = _open_send(sends)
    if pressing is not None:
        return pressing
    if stuck:
        return ATTENTION
    if paused_since(values) is not None:
        return PAUSED
    return UPCOMING if upcoming is not None else DONE


def actions(row_status, *, archived, editable, stuck=None, waits=None):
    """Each row action's availability: ``{action: None or why not}``.

    The spec's action matrix. ``editable`` says whether the row offers
    Edit (every report does since the report editor, delivery plan item
    6). An absent key is an action the row does not offer at all.
    ``stuck`` is the ``stuck_kind`` of the report's emails when only those
    hold a change (``open_sends``, #3734): Edit and Delete cancel a ``RELEASABLE`` email
    for good, so they are offered; Send now is refused by its database guard
    while the email waits, and Pause would cancel the email without saying
    so, so both ask for Try again now first. ``waits`` is why Send now waits for a
    change that is not applied yet (``_send_waits``, #4129).
    """
    if archived:
        return {}
    blocked = {
        SENDING: IN_PROGRESS_REASON,
        ATTENTION: STUCK_REASON if stuck else ATTENTION_REASON,
    }.get(row_status)
    changed = None if stuck == RELEASABLE and row_status == ATTENTION else blocked
    offered = {
        # Preview reads only, so it is offered in every status (#2035), and
        # Send a test to me sends only to the Administrator, never counting
        # as a send, so it is too (#2036).
        "preview": None,
        "test": None,
        "send_now": blocked or waits,
        "resume" if row_status == PAUSED else "pause": blocked
        or (NOTHING_AHEAD if row_status == DONE else None),
        "delete": changed,
    }
    if editable:
        offered["edit"] = changed
    return offered


def _send_waits(change, removes):
    """Why a report can't be sent now for a change that is not applied yet, or None
    (#4129), as ``request_send_now`` refuses it: ``change`` is the campaign's
    ``MailWait``, and ``removes`` says that one takes a recipient of this report."""
    if change is not None and not change.overdue:
        return CHANGE_WAITING_TEXT
    return RECIPIENT_REMOVED_TEXT if removes else None


def _dialog_text(values, revision, recipients, resumes, past=None):
    """What a row's Send now and Resume dialogs say and post.

    Send now posts the revision the page drew (``revision``, a hidden field
    of the report's own Send now form; a changed report is refused as
    stale) and names how many emails it makes and,
    with the open requests block, that it lists requests earlier sends
    listed (spec, "Send now"). Resume names the day of the send it makes
    next: the instant in ``resume_body`` is written as this browser's day
    (``data-local-day``, date-format-v1.js). ``past`` is what Resume makes up
    for from before the pause (``past_sends.report_past``, #3779), or None.
    An email that waits is said first in ``resume_body``, and
    ``resume_waits_caution`` marks the button of one that then goes out by
    itself, so the dialog cautions that it cannot be recalled. For one that
    Resume itself sends, ``resume_sends`` picks the page's Resume and send form
    and dialog, whose own caution says it (``resume_caution``).
    """
    listed = any(
        entry["block"] == "additional_information" for entry in values["blocks"]
    )
    body = ngettext(
        "It is sent now to its %(count)s recipient, outside its schedule, and "
        "recorded as a Send now, not a scheduled send. Its schedule is "
        "unchanged.",
        "It is sent now to its %(count)s recipients, outside its schedule, and "
        "recorded as a Send now, not a scheduled send. Its schedule is "
        "unchanged.",
        recipients,
    ) % {"count": recipients}
    if listed:
        body += " " + str(
            _(
                "It lists every open additional information request, including "
                "requests earlier sends listed."
            )
        )
    text = {
        "revision": revision,
        "send_body": body,
        "resume_body": None,
        "resume_day": None,
        "resume_sends": bool(past) and past["sends"] == "now",
        "resume_waits_caution": False,
    }
    if resumes is not None:
        stamp = resumes.due_at.astimezone(UTC).isoformat()
        text["resume_day"] = stamp
        text["resume_body"] = str(
            _(
                "Its next scheduled send is on %(day)s. Sends missed while it "
                "was paused are not made."
            )
            % {"day": stamp}
        )
    elif paused_since(values) is not None:
        text["resume_body"] = str(
            _("No later send is ahead. Sends missed while it was paused are not made.")
        )
    if past and text["resume_sends"]:
        if values["content_required"]:
            text["resume_body"] += " " + str(_(REPORT_MAY_BE_EMPTY))
    elif past:
        notices = [item["text"] for item in past["notices"]]
        text["resume_body"] = " ".join([*notices, text["resume_body"]])
        text["resume_waits_caution"] = any(item["caution"] for item in past["notices"])
    return text


def resume_caution(mode):
    """What the Resume and send dialog cautions, in ``mode`` (#3779).

    One dialog serves every row, so its words are those of the only state in
    which Resume itself sends; what differs by row is in its body.
    """
    when = Mailed.TESTING if mode == "testing" else Mailed.NOW
    return report_notice(when, resuming=True)["text"]


def report_rows(
    configuration, campaign, now, sends, opened, *, administrator, change=None
):
    """The page's rows for ``campaign`` in its order: next send, then name.

    Each row holds the report's id, name, values, schedule words, recipients
    in short (Administrators only), next send, last send, status, paused
    instant, the next send a Resume would make, its past sends (``past``,
    the page of them shown, and ``sends``, that page's rows) and its
    actions (Administrators only). Reports with no send ahead come last.
    ``sends`` are the campaign's past sends by report (``paged_sends``) and
    ``opened`` what its open sends hold a change for (``open_sends``). ``change`` is
    the ``MailWait`` of a change to the campaign's email not applied yet (#4129).
    """
    values_of = campaign.active_configuration.values
    archived = campaign.state == "archived"
    records = report_records(configuration, campaign.pk)
    names = user_names(configuration) if administrator else {}
    revisions = dict(
        ScheduleDefinition.objects.filter(
            pk__in=[row["id"] for row in records]
        ).values_list("pk", "current_revision_id")
    )
    rules = (
        list(
            AddressRule.objects.filter(
                configuration_id=configuration.active_configuration_id
            ).values_list("record_id", "email", "roles")
        )
        if administrator
        else []
    )
    losing = losing_recipients() if administrator and not archived else {}
    rows = []
    for record in records:
        values = record["values"]
        upcoming = next_send(values, values_of, now)
        paged = sends.get(record["id"])
        newest = paged["newest"] if paged else None
        # An email on its way, uncertain or being prepared is settled first.
        held = opened.get(record["id"])
        stuck = None if held == IN_FLIGHT else held
        row_status = status(values, [newest] if newest else [], upcoming, stuck=stuck)
        resumes = resumed_send(values, values_of, now) if row_status == PAUSED else None
        # Asked only for a paused report, so the page's usual reads stay.
        past = (
            report_past(
                [(record["id"], resumed_values(values, now))],
                mode=configuration.mode,
                campaign=campaign,
                window=values_of,
                now=now,
                named=False,
                resuming=True,
            )
            if administrator and not archived and row_status == PAUSED
            else None
        )
        dialogs = (
            _dialog_text(
                values,
                revisions.get(UUID(record["id"])),
                len(resolve_cohort(values, rules)),
                resumes,
                past,
            )
            if administrator
            else {}
        )
        rows.append(
            {
                "id": record["id"],
                "name": values["name"],
                "values": values,
                "schedule": schedule_words(values, values_of, now),
                "recipients": recipients_short(
                    values, names, empty_groups(values, rules)
                )
                if administrator
                else None,
                "recipient_count": len(values["recipients"]),
                "next": upcoming,
                "last": newest,
                "status": row_status,
                "status_label": STATUS_LABELS[row_status],
                "paused_since": paused_since(values),
                "resumes": resumes,
                "past": paged["table"] if paged else None,
                "sends": paged["table"].rows if paged else [],
                "has_list_block": any(
                    REGISTRY[entry["block"]].kind == LIST for entry in values["blocks"]
                ),
                "actions": actions(
                    row_status,
                    archived=archived,
                    editable=True,
                    stuck=stuck,
                    waits=_send_waits(change, record["id"] in losing),
                )
                if administrator
                else {},
            }
            | dialogs
        )
    far = datetime.max.replace(tzinfo=UTC)
    rows.sort(
        key=lambda row: (
            row["next"].due_at if row["next"] else far,
            row["name"].casefold(),
        )
    )
    return rows


def deleted_reports(sends, kept_ids):
    """The deleted reports that sent something, each with its past sends.

    ``sends`` are the campaign's past sends by report (``paged_sends``)
    and ``kept_ids`` the reports still in the configuration. A deleted
    report is named as its newest named send's revision named it; it has
    ``past`` (the page of its sends shown) and ``sends`` (that page's rows).
    """
    rows = []
    for definition, paged in sends.items():
        if definition in kept_ids:
            continue
        table = paged["table"]
        rows.append(
            {
                "id": definition,
                "name": paged["name"] or "",
                "past": table,
                "sends": table.rows,
            }
        )
    return sorted(rows, key=lambda row: (row["name"].casefold(), row["id"]))


def listing(
    configuration,
    campaign,
    mode,
    now,
    *,
    administrator,
    parameters=None,
    reader_id=None,
):
    """The page's whole view of ``campaign``: its reports and deleted ones.

    ``reader_id`` is the Administrator who is told of a change to the campaign's
    email that is not applied yet (#4129): whether they made it, and its status.
    ``parameters`` are the page's Past sends navigator choices
    (``paged_sends``); without them every report shows its first page.
    """
    sends = paged_sends(campaign.pk, mode, parameters or {})
    archived = campaign.state == "archived"
    change = (
        overtaken_change(campaign.pk, reader_id)
        if administrator and not archived
        else None
    )
    overdue = change is not None and change.overdue
    rows = report_rows(
        configuration,
        campaign,
        now,
        sends,
        open_sends(mode, campaign_id=campaign.pk),
        administrator=administrator,
        change=change,
    )
    return {
        "rows": rows,
        # What Send now waits for, named under the list; once it is overdue, every
        # Send now form names it, and the dialog warns (#4129).
        "send_change": change,
        "despite": change.request_id if overdue else None,
        "send_warning": CHANGE_OVERDUE_TEXT if overdue else "",
        "deleted": deleted_reports(sends, {row["id"] for row in rows}),
        "archived": archived,
    }
