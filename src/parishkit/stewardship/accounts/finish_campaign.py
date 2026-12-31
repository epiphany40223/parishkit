"""Finish the campaign: what is left before the site can be taken down (#527).

The page (admin-portal spec, "Finish the campaign") reads, links and gives one
file, next year's starting file (``campaign_setup_file``); it stores nothing and
changes nothing. ``checklist`` builds its rows from two
sources, and no count has a query of its own here:

- The review rows are the cards of Home's Review work (``review_work.
  panels``), so each count is the number its worklist shows at that Stage.
  They come with the Admin chrome, which is read while the page is drawn.
- The rest are ``read_facts`` and ``read_renewals``, which call what the
  linked page itself calls.

Each read stands alone: one that fails is logged and its row says Could not
check. A row is Done only when the page can be sure of it; one that depends
on something the page can't see stays at Look and says on what. So the
sentence at the top never says that everything is done.
"""

import contextlib
import logging
from dataclasses import dataclass, replace
from datetime import date, timedelta
from zoneinfo import ZoneInfo

from django.db import connection, transaction
from django.urls import reverse
from django.utils.text import capfirst
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy, ngettext

from parishkit.stewardship.observability import Event, emit_failure
from parishkit.stewardship.pipeline import Stage
from parishkit.stewardship.web.review_worklist import AMOUNT_CHANGED, FLAGS, NOT_SEEN

from . import admin_navigation, review_work

# A row's state (UI-R-022): its badge's look (components/state-badge.html)
# and its word. "To do" must reach nothing before the site is taken down (but
# for Off-site backup without copies to Google Drive, whose last backup is
# copied by hand); "Look" is for a person to judge, and may stay.
TODO, LOOK, DONE, UNKNOWN, LEFT_OUT = "todo", "look", "done", "unknown", "unset"
STATES = {
    TODO: gettext_lazy("To do"),
    LOOK: gettext_lazy("Look"),
    DONE: gettext_lazy("Done"),
    UNKNOWN: gettext_lazy("Could not check"),
    LEFT_OUT: gettext_lazy("Not in this campaign"),
}
# The Stage choices each review row adds up (review pipeline spec), so every
# stage that still waits for a person is in exactly one row. A Conflict is
# back in review, its earlier decision no longer in force, so it waits with To
# review, as the menu and Home count it. Updating ends by itself, but until it
# does the change is not in ParishSoft; no card shows it (``_updating``).
TO_REVIEW = (Stage.TO_REVIEW.value, Stage.CONFLICT.value)
ACCEPTED = (
    Stage.READY_TO_UPDATE.value,
    Stage.TO_ENTER_BY_HAND.value,
    Stage.TO_HANDLE.value,
)
MISMATCHED = (Stage.ENTERED_INCORRECTLY.value, NOT_SEEN)
# A pledge decision is stamped before it commits, so one stamped this long
# before an archive's request may still be missing from the file. As long as
# a web request may run; too long only asks for one download too many.
COMMIT_SLACK = timedelta(minutes=1)
# The menu's reasons for a page this campaign never has.
MODULE_MISSING = (
    admin_navigation.CENSUS_MISSING,
    admin_navigation.MINISTRY_MISSING,
    admin_navigation.FINANCIAL_MISSING,
)
# The lists that answer a Family's question once the site is gone, the filters
# that open each one whole, and their words for the link: a review list opens at To
# review, which is empty once the work is done, and other rows link that. Additional
# information's History file is the one that holds every request.
EVERY_STAGE = gettext_lazy("Every stage")
LISTS = (
    ("census_changes", "?stage=all", EVERY_STAGE),
    ("ministry_report", "?stage=all", EVERY_STAGE),
    ("pledges_to_enter", "?stage=all", EVERY_STAGE),
    ("information_queue", "?stage=history", Stage.HISTORY.label),
    ("limitations_report", "?stage=all", EVERY_STAGE),
    ("question_answers", "", None),
    ("memberships_to_renew", "?status=all", gettext_lazy("Every status")),
    ("family_directory", "?responses=yes", None),
)


@dataclass(frozen=True, slots=True)
class Part:
    """One link of a row, and the count of what waits on the page it opens.

    ``count`` is None when it could not be read, unless ``counted`` is
    False: that link never has one. ``url`` is None while the menu greys
    the page out, and ``reason`` is then the menu's reason (UI-R-013).
    """

    label: str
    url: str | None
    count: int | None = None
    counted: bool = True
    reason: str | None = None

    @property
    def unread(self):
        """Whether this link should have a count and has none."""
        return self.counted and self.count is None


@dataclass(frozen=True, slots=True)
class Row:
    """One thing to finish: its state, its links and what else it says.

    ``found`` holds the values of the row's own line (an end date, who
    downloaded the archive), which the template words by ``key``.
    ``setup_file`` has a download button beside its links.
    """

    key: str
    title: str
    state: str
    parts: tuple = ()
    found: object = None

    @property
    def word(self):
        """The state in words."""
        return STATES[self.state]

    @property
    def unread(self):
        """Whether any part of this row could not be read."""
        return self.state == UNKNOWN or any(part.unread for part in self.parts)


@dataclass(frozen=True, slots=True)
class Group:
    """One group of rows, under its heading."""

    key: str
    title: str
    rows: tuple


@dataclass(frozen=True, slots=True)
class Checklist:
    """The page's groups, and the one sentence that sums them up."""

    groups: tuple

    @property
    def sentence(self):
        """How many things are left and unread; never that everything is done.

        While memberships wait to be renewed it says to start there: their
        row is at Look, but it is the only one with a deadline.
        """
        rows = [row for group in self.groups for row in group.rows]
        renew = any(row.key == "renewals" and row.state == LOOK for row in rows)
        left = sum(row.state == TODO for row in rows)
        unread = sum(row.unread for row in rows)
        words = []
        if left:
            words.append(
                ngettext(
                    "%(count)d thing is left before this site can be taken down.",
                    "%(count)d things are left before this site can be taken down.",
                    left,
                )
                % {"count": left}
            )
            words.append(
                _("Start with Memberships to renew, then do the rows marked To do.")
                if renew
                else _("Start with the rows marked To do.")
            )
        if unread:
            words.append(
                ngettext(
                    "%(count)d thing could not be checked.",
                    "%(count)d things could not be checked.",
                    unread,
                )
                % {"count": unread}
            )
        if words:
            return " ".join(words)
        if renew:
            return _(
                "No row is marked To do. Start with Memberships to renew, then "
                "look at the other rows marked Look before the site is taken down."
            )
        return _(
            "No row is marked To do. Look at each row marked Look before the "
            "site is taken down."
        )


def _attempt(key, read):
    """``read()``, or None when it fails, logged as a failed display step.

    Inside the view's snapshot the read gets a savepoint, so one that fails
    leaves the others readable.
    """
    isolate = (
        transaction.atomic if connection.in_atomic_block else contextlib.nullcontext
    )
    try:
        with isolate():
            return read()
    except Exception as error:
        # A refusal, an outage or an unexpected fault: the other rows still
        # count, and this one says that it could not be checked.
        emit_failure(
            error,
            event=Event.REPORT_SHAPING_FAILED,
            level=logging.WARNING,
            shaping=f"finish_{key}",
            name_class=True,
        )
        return None


def _refreshed(configuration, campaign, now):
    """When the newest full refresh began to read ParishSoft, or None.

    Whether an entry is in ParishSoft is known only from a refresh that read
    it afterwards, so that is the time the mismatched row speaks for.
    """
    from parishkit.stewardship.source.data_age import last_full_started_at

    return last_full_started_at()


def _changed_pledges(configuration, campaign, now):
    """How many Confirmed pledges have another amount in ParishSoft now (#4459).

    None are checked again, so no stage and no card counts them. Pledges works
    them out alike, for its list and for its Stage choice, which the row links.
    None, which reads Could not check, when there are Confirmed pledges and the
    last refresh couldn't read all giving: then none could be compared.
    """
    from parishkit.stewardship.reports.financial import giving_proof
    from parishkit.stewardship.reports.pledge_review import (
        changed_since_confirmed,
        confirmed_pledges,
        read_items,
    )
    from parishkit.stewardship.reports.response_dashboard import counted_now

    items = read_items(campaign.pk, scope=counted_now(campaign.pk)).values()
    if confirmed_pledges(items) and giving_proof(campaign) is None:
        return None
    return len(changed_since_confirmed(campaign, items))


def _held(configuration, campaign, now):
    """The emails not sent yet, each counted as its own page counts it.

    ``held`` by the pause, ``queued`` for the rest of the Mail queue (mail is
    held only as a worker reaches it, so a pause may still have unheld mail
    there), and ``undecided`` since a restore. An email that failed before it
    was sent is in none of them (#3734): it is Failed, so ``_uncertain`` has it.
    """
    from parishkit.stewardship.campaigns.restore_review import undecided_emails
    from parishkit.stewardship.jobs.mail_queue import read_queue

    from .delivery_control_commands import read_inventory, shown_inventory

    queue = read_queue(configuration.mode)
    return {
        "held": shown_inventory(*read_inventory(campaign.pk))["held"],
        "queued": queue.total - queue.column("paused"),
        "undecided": undecided_emails(campaign.pk),
    }


def _uncertain(configuration, campaign, now):
    """Sent mail's Needs attention in the site's mode: its count and mode.

    Failed emails that nobody settled count too, which the outgoing-mail
    warning on every page leaves out.
    """
    from parishkit.stewardship.jobs.delivery_metadata import by_mode

    mode = configuration.mode
    return {"count": dict(by_mode("needs_attention")).get(mode, 0), "mode": mode}


def _reports(configuration, campaign, now):
    """The report emails with a next send, as Report emails lists them.

    A paused report has none, so pausing one takes it off this count.
    """
    from parishkit.stewardship.reports.report_email_list import (
        next_send,
        report_records,
    )

    values = campaign.active_configuration.values
    return sum(
        next_send(record["values"], values, now) is not None
        for record in report_records(configuration, campaign.pk)
    )


def _archive(configuration, campaign, now):
    """The final archive: downloaded or not, and whether it is out of date.

    ``answered`` is False when no Family answered, so there is no file.
    ``at`` and ``by`` are when and by whom the newest file was downloaded, or
    None. A recorded use says that it was fetched, never that it was saved.
    ``changed`` says that a new file may differ from it (``_changed``).
    ``offer`` is what Past campaigns offers now, when it must be downloaded.
    """
    from django.db.models import OuterRef, Subquery

    from parishkit.stewardship.reports.archive_exports import (
        REPORT,
        archive_offer,
        campaign_now,
    )
    from parishkit.stewardship.reports.export_models import (
        ExportDownloadUse,
        ExportPublication,
        ExportRequest,
    )
    from parishkit.stewardship.reports.inputs import newest_response

    from .actor_names import actor_names

    newest = newest_response(campaign.pk)
    if newest is None:
        return {"answered": False}
    files = ExportPublication.objects.filter(
        request__report=REPORT,
        request__campaign_id=campaign.pk,
        request__parameters__final=True,
    )
    made = files.filter(pk=OuterRef("grant__publication_id"))
    use = (
        ExportDownloadUse.objects.filter(grant__publication_id__in=files.values("pk"))
        # The file asked for last, not the newest download of an older one.
        .annotate(asked=Subquery(made.values("request__created_at")[:1]))
        .order_by("-asked", "-created_at")
        .values("created_at", "grant__requester_id", "grant__publication_id")
        .first()
    )
    found = {"answered": True, "at": None, "by": None, "changed": False, "offer": None}
    if use is not None:
        who = use["grant__requester_id"]
        request = ExportRequest.objects.get(
            exportpublication=use["grant__publication_id"]
        )
        found |= {
            "at": use["created_at"],
            "by": actor_names([who]).get(str(who)),
            "changed": _changed(campaign, request, newest),
        }
    if use is None or found["changed"]:
        found["offer"] = archive_offer(campaign.pk, now=campaign_now())
    return found


def _changed(campaign, request, newest):
    """Whether an archive made for ``request`` now may differ from its file.

    The file's figures are discarded, but its request keeps its cutoff day
    and its time. A final file holds every answer before the end of that day,
    so ``newest``, the newest live answer, is in it or came after it. A
    pledge's value in force also changes with a decision on Pledges, whose
    rows are never changed or removed: any made after the request counts,
    though many change no value, but not a mark Entered by hand, which never
    does.
    """
    from parishkit.stewardship.campaigns.intervals import local_day
    from parishkit.stewardship.reports.pledge_models import PledgeReview

    cutoff = local_day(
        date.fromisoformat(request.parameters["cutoff_date"]),
        campaign.active_configuration.timezone,
    )
    return (
        newest >= cutoff.interval.end
        or PledgeReview.objects.filter(
            family__campaign_id=campaign.pk,
            created_at__gt=request.created_at - COMMIT_SLACK,
        )
        .exclude(action="entered_by_hand")
        .exists()
    )


def _lists(configuration, campaign, now):
    """The pages of ``LISTS`` that this campaign asked nothing for.

    The menu offers both whatever the campaign asks. Additional information and
    the "cannot" boxes are locked once it is live, so none has an answer.
    """
    from parishkit.stewardship.campaigns.family_pages import boxes_off

    from .page_boxes import asked_boxes

    values = campaign.active_configuration.values
    asked = {
        "information_queue": values["additional_information"],
        "limitations_report": set(asked_boxes(values)) - boxes_off(values),
    }
    return frozenset(page for page, found in asked.items() if not found)


def _backup(configuration, campaign, now):
    """The off-site copy, judged as System health's Backups tile judges it.

    ``problem`` is that tile's own words for its first problem, or None;
    ``kind``, ``message`` and ``at`` are the newest copy's outcome, its words
    and the newest successful copy's time (``OffsiteStatus``), None while
    copies are not set up. A key that cannot be read keeps System health
    itself from opening, so it is an unread row here.
    """
    from parishkit.config import ConfigError
    from parishkit.stewardship.source.refresh_status import (
        full_refresh_status,
        refresh_schedule,
    )
    from parishkit.stewardship.system_health import (
        BLOCKS_PAGE,
        REGISTRY,
        home_problems,
        offsite_copies,
    )

    refresh = full_refresh_status(refresh_schedule(configuration), now, health=True)
    problems = [
        problem
        for problem in home_problems(configuration, now, refresh)
        if REGISTRY[problem.kind][0] == "backups"
    ]
    if any(problem.kind in BLOCKS_PAGE for problem in problems):
        raise ConfigError("The configured backup key cannot be read.")
    offsite = offsite_copies(configuration)
    return {
        "problem": capfirst(str(problems[0].summary)) if problems else None,
        "kind": offsite.kind if offsite else None,
        "message": offsite.message if offsite else None,
        "at": offsite.last_copy_at if offsite else None,
    }


def _setup_file(configuration, campaign, now):
    """Next year's starting file: when and by whom it was last downloaded, and
    whether the setup has changed since.

    Told from the newest download's own event, which keeps the digest of the
    setup it wrote. ``no_room`` and ``missing`` are the pictures and documents
    that aren't in the file now, each ``(name, size in words)``; ``unused`` is
    how many hosted files no text uses, ``people`` how many people and addresses
    its report emails leave out, and ``notices`` the texts to check for next
    year. All of it is worked out again here, so the page says it before a
    download as well as after. ``lost`` is what only a download can find: how
    many could not be read then, when that is more than are missing now.
    """
    from parishkit.stewardship.audit.models import AuditContext
    from parishkit.stewardship.audit.schemas import Action

    from . import campaign_setup_file as files
    from .actor_names import actor_names
    from .artwork_views import SLOT_LABELS
    from .branding_slots import SLOTS, file_size

    setup = files.current_setup(configuration, campaign)
    last = (
        AuditContext.objects.filter(
            event__event_type=Action.CAMPAIGN_SETUP_FILE_DOWNLOADED.value,
            event__subject_id=campaign.pk,
        )
        .order_by("-event__created_at")
        .values("event__created_at", "event__actor_id", "context")
        .first()
    )
    look = {f"logo.{size}": slot.title for size, slot in SLOTS.items()}
    look |= {f"artwork.{slot}": label for slot, label in SLOT_LABELS.items()}

    def dropped(reason):
        """What is left out for ``reason``, named as the portal names it."""
        return [
            (
                str(picture.name or look.get(picture.key) or picture.key),
                file_size(picture.size) if picture.size else None,
            )
            for picture, why in setup.dropped
            if why == reason
        ]

    who = last and last["event__actor_id"]
    lost = last["context"].get("count", 0) if last else 0
    people = setup.content["left_out"]["report_recipients"]
    return {
        "at": last and last["event__created_at"],
        "by": actor_names([who]).get(str(who)) if who else None,
        "changed": bool(last)
        and last["context"].get("file_fingerprint") != setup.fingerprint,
        "no_room": dropped(files.NO_ROOM),
        "missing": dropped(files.MISSING),
        "lost": lost if lost > setup.missing else 0,
        "unused": setup.unused,
        "people": sum(row["count"] for row in people),
        "notices": [(name, ", ".join(words)) for name, words in setup.notices],
    }


READS = {
    "mismatched": _refreshed,
    "changed_pledges": _changed_pledges,
    "held": _held,
    "uncertain": _uncertain,
    "reports": _reports,
    "archive": _archive,
    "lists": _lists,
    "backup": _backup,
    "setup_file": _setup_file,
}


def read_facts(configuration, campaign, now):
    """Each of ``READS``' answers by name, None for one that failed.

    Runs inside the view's snapshot. ``configuration`` carries ``campaign``
    as its ``current_campaign``, loaded with its settings.
    """
    return {
        key: _attempt(key, lambda read=read: read(configuration, campaign, now))
        for key, read in READS.items()
    }


def _no_abort():
    """A page-load count has no transport to terminate on a deadline."""


def read_renewals(campaign, now):
    """How many memberships are To renew and when they end, or None.

    ``ended`` of the ``count`` have ended: ParishSoft stops sending a
    membership once its end date has passed or somebody ended it, so those have
    no date, but the last refresh may still hold one whose date has passed
    since (#4460). ``ends`` is the earliest end date of the others: today, in
    the campaign's time zone, is still ahead, as a membership lasts through its
    last day.
    ``undecided`` more are at Leave to review: some of their requests are in no
    review count, such as an entered leave the Family took back since (#4029).
    ``others`` says how many memberships end and aren't on that list, and
    before when (#4462); None when only that could not be read. It is
    information: ``_answers`` never judges the row by it.
    Memberships to renew's own rows at its default Status, read under its
    own guard and admission, so it must run outside any transaction. It
    reads whole rosters, so the page reads it when it is opened or shown
    again, never on a timer.
    """
    from parishkit.stewardship.campaigns.read_guards import CampaignReadGuard
    from parishkit.stewardship.reports import unlisted_memberships
    from parishkit.stewardship.reports.read_admission import admit_report_read
    from parishkit.stewardship.reports.renewals import (
        LEAVE_TO_REVIEW,
        Reading,
        RenewalQuery,
        choose,
        read_rows,
    )
    from parishkit.stewardship.reports.response_dashboard import counted_now

    campaign_id = campaign.pk
    zone = ZoneInfo(campaign.active_configuration.timezone)
    today = now.astimezone(zone).date()

    def read():
        """The default list's rows, counted, with their first end date."""
        with CampaignReadGuard(
            [campaign_id],
            authorize=lambda guard: admit_report_read(campaign_id),
            abort=_no_abort,
        ):
            reading = Reading()
            rows, _ministries, as_of = read_rows(
                campaign_id, counted_now(campaign_id), reading
            )
            others = _attempt(
                "renewals", lambda: unlisted_memberships.find(rows, reading)
            )
        if as_of is None:
            # No ParishSoft data: an empty list would say nothing is left.
            return None
        shown, counts = choose(rows, RenewalQuery())
        dates = [row["end_date"] for row in shown if row["end_date"] is not None]
        ends = [end for end in dates if end >= today]
        return {
            "count": len(shown),
            "ended": sum(
                not row["in_parishsoft"]
                or (row["end_date"] is not None and row["end_date"] < today)
                for row in shown
            ),
            "ends": min(ends, default=None),
            "undecided": counts[LEAVE_TO_REVIEW],
            "others": others and {"count": others.count, "before": others.before},
        }

    return _attempt("renewals", read)


def _judged(key, title, parts, over, found=None, *, readable=True, none=DONE):
    """A row whose state follows its counts: ``over`` while any is above zero.

    ``readable`` is False when what the parts come from was itself not read,
    so having none says nothing. ``none`` is the state with nothing counted:
    Look when that is no proof that nothing is left.
    """
    if any(part.count for part in parts):
        state = over
    elif not readable or any(part.unread for part in parts):
        state = UNKNOWN
    else:
        state = none if parts else LEFT_OUT
    return Row(key, title, state, tuple(parts), found)


def _review_parts(panels, choices):
    """One part per stream and stage of ``choices``, zero or not.

    Every one is always there, so the page keeps its shape when it reads
    itself again (UI-R-011); a stream this campaign leaves out has none.
    The counts are never added up: a Cannot contribute answer is on both
    Pledges and Limitations.
    """
    return [
        Part(
            _at_stage(panel.title, card.label),
            card.url,
            card.count,
            reason=card.reason,
        )
        for panel in panels
        for card in panel.cards
        if card.choice in choices and card.reason not in MODULE_MISSING
    ]


def _at_stage(page, stage):
    """The label of a link to ``page`` at one Stage."""
    return _("%(page)s: %(stage)s") % {"page": page, "stage": stage}


def _updating(entries, chrome):
    """The census changes an update run still has to send, as a list of parts.

    No card of Review work shows them, but the menu's count by stage has
    them, and Census changes lists them at that Stage. Only census changes
    are ever Updating (``pipeline``).
    """
    entry = entries.get("census_changes")
    if entry is None or entry.reason in MODULE_MISSING:
        return []
    stages = next(
        (
            item.get("stages")
            for section in chrome.get("sections") or ()
            for item in section["items"]
            if item["name"] == entry.name
        ),
        None,
    )
    stage = Stage.UPDATING
    return [
        Part(
            _at_stage(entry.label, stage.label),
            entry.url and f"{entry.url}?stage={stage.value}",
            None if stages is None else stages.get(stage.value, 0),
            reason=entry.reason,
        )
    ]


def _page(entries, name, count=None, *, query="", counted=True):
    """A part that opens menu page ``name``, named and greyed as the menu does."""
    entry = entries.get(name)
    label = str(admin_navigation.PAGES[name].label)
    url = entry.url + query if entry and entry.url else None
    return Part(label, url, count, counted, entry.reason if entry else None)


def checklist(chrome, review, facts):
    """The page's rows, from the Admin chrome, the review counts and ``facts``.

    ``review`` is ``review_work.with_counts``'s value; ``facts`` is
    ``read_facts``'s with ``renewals`` (``read_renewals``) added. No query.
    """
    entries = chrome.get("entries") or {}
    panels = review_work.panels(chrome, review, every=True)
    return Checklist(
        (
            Group(
                "answers",
                _("Finish the answers"),
                _answers(entries, chrome, panels, facts),
            ),
            Group("mail", _("Finish the mail"), _mail(entries, facts)),
            Group("keep", _("Keep a copy"), _keep(entries, facts)),
        )
    )


def _answers(entries, chrome, panels, facts):
    """Group 1: the memberships to renew, then the review work.

    The memberships come first because only they have a deadline: ParishSoft
    stops sending one once its end date has passed.

    ParishSoft doesn't match stays at Look with nothing counted: an entry is
    not compared until a refresh has read ParishSoft after it, and is called
    Not seen only after more than one. The row says when that was. A Confirmed
    pledge whose amount changed since is there too (#4459): no card counts it.
    """
    renewals, refreshed = facts["renewals"], facts["mismatched"]
    listed = entries.get("memberships_to_renew")
    left_out = listed is not None and listed.reason in MODULE_MISSING
    counted = _page(entries, "memberships_to_renew", renewals and renewals["count"])
    undecided = replace(
        _page(
            entries,
            "memberships_to_renew",
            renewals and renewals["undecided"],
            query="?status=leave_to_review",
        ),
        label=_at_stage(counted.label, _("Leave to review")),
    )
    # Always here, like the review parts, but for a campaign without pledges.
    pledges = _page(
        entries,
        "pledges_to_enter",
        facts["changed_pledges"],
        query=f"?stage={AMOUNT_CHANGED}",
    )
    changed = (
        []
        if pledges.reason in MODULE_MISSING
        else [replace(pledges, label=_at_stage(pledges.label, FLAGS[AMOUNT_CHANGED]))]
    )
    # An Administrator's menu has every stream, greyed when the campaign
    # leaves it out; one that is missing was not read, so nothing is Done.
    readable = len(panels) == len(review_work.STREAMS)
    return (
        _judged(
            "renewals",
            _("Memberships to renew"),
            [] if left_out else [counted, undecided],
            LOOK,
            renewals,
        ),
        _judged(
            "review",
            _("Answers to review"),
            [
                _page(entries, "review_wizard", counted=False),
                *_review_parts(panels, TO_REVIEW),
            ],
            TODO,
            readable=readable,
        ),
        _judged(
            "accepted",
            _("Accepted, still to enter or handle"),
            [*_review_parts(panels, ACCEPTED), *_updating(entries, chrome)],
            TODO,
            readable=readable,
        ),
        _judged(
            "mismatched",
            _("ParishSoft doesn't match"),
            [*_review_parts(panels, MISMATCHED), *changed],
            LOOK,
            refreshed,
            readable=readable and refreshed is not None,
            none=LOOK,
        ),
    )


def _mail(entries, facts):
    """Group 2: unsent, undelivered and still scheduled email."""
    unsent, unsure = facts["held"] or {}, facts["uncertain"]
    # Sent mail with the filters that were counted.
    query = f"?state=needs_attention&mode={unsure['mode']}" if unsure else ""
    return (
        _judged(
            "held",
            _("Email not sent yet"),
            [
                _page(entries, "delivery_control", unsent.get("held")),
                _page(entries, "mail_queue", unsent.get("queued")),
                # Not in the menu: Home links it while any is undecided.
                Part(
                    str(admin_navigation.PAGES["held_emails"].label),
                    reverse("admin:held_emails"),
                    unsent.get("undecided"),
                ),
            ],
            TODO,
        ),
        _judged(
            "uncertain",
            _("Email that failed or may not have arrived"),
            [_page(entries, "deliveries", unsure and unsure["count"], query=query)],
            LOOK,
        ),
        _judged(
            "reports",
            _("Report emails still scheduled"),
            [_page(entries, "report_emails", facts["reports"])],
            LOOK,
        ),
    )


def _kept_lists(entries, unasked):
    """A link to each of ``LISTS`` that this campaign uses, already whole.

    ``unasked`` is ``_lists``'s answer, or None when it wasn't read: then those
    pages stay. A page that isn't in a menu that was read has nothing to list.
    """
    return tuple(
        replace(part, label=_at_stage(part.label, shown)) if shown else part
        for name, query, shown in LISTS
        if name not in (unasked or ()) and (name in entries or not entries)
        for part in [_page(entries, name, query=query, counted=False)]
        if part.reason not in MODULE_MISSING
    )


def _keep(entries, facts):
    """Group 3: the archive file, the lists, the off-site backup and next year's file.

    None is Done at its best: only a person can say whether a downloaded file
    was kept, and a copy never holds what changed after it was made. The lists
    are never To do: which were downloaded isn't looked up.
    """
    archive, backup = facts["archive"], facts["backup"]
    setup = facts["setup_file"]
    if archive is None:
        archived = UNKNOWN
    elif not archive["answered"]:
        archived = DONE
    elif archive["at"] and not archive["changed"]:
        archived = LOOK
    else:
        archived = TODO
    if backup is None:
        copied = UNKNOWN
    elif backup["kind"] == "uploaded" and not backup["problem"]:
        copied = LOOK
    else:
        copied = TODO
    if setup is None:
        started = UNKNOWN
    else:
        # A file that lacks a picture is not the one to keep.
        short = setup["changed"] or setup["missing"] or setup["lost"]
        started = LOOK if setup["at"] and not short else TODO
    health = Part(
        str(admin_navigation.PAGES["system_health"].label),
        f"{reverse('admin:system_health')}#health-backups",
        counted=False,
    )
    past = _page(
        entries, "past_campaigns", query="#campaign-archive-heading", counted=False
    )
    return (
        Row("archive", _("Final archive file"), archived, (past,), archive),
        Row(
            "lists",
            _("Lists for questions later"),
            UNKNOWN if facts["lists"] is None else LOOK,
            _kept_lists(entries, facts["lists"]),
        ),
        Row("backup", _("Off-site backup"), copied, (health,), backup),
        # Where its texts can be read.
        Row(
            "setup_file",
            _("Next year's starting file"),
            started,
            (_page(entries, "content_catalog", counted=False),),
            setup,
        ),
    )
