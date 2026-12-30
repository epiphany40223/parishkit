"""Current-Admin delivery controls, without transport keys or provider effects."""

import json
from datetime import datetime, timedelta
from uuid import UUID, uuid4

from django.core import signing
from django.db import connection
from django.utils.translation import gettext_lazy as _

from parishkit.stewardship.campaigns.credential_models import CampaignCredentialState
from parishkit.stewardship.campaigns.delivery_control_models import (
    DeliveryControlCommand,
)
from parishkit.stewardship.campaigns.family_send_stop import stop_waits
from parishkit.stewardship.campaigns.models import Campaign
from parishkit.stewardship.campaigns.runtime import _now, campaign_transaction
from parishkit.stewardship.campaigns.work_locks import work_transaction
from parishkit.stewardship.jobs.delivery_reads import waiting_emails
from parishkit.stewardship.jobs.stuck_mail import STUCK_SQL
from parishkit.stewardship.observability import current_correlation
from parishkit.stewardship.storage import StaleRecordError
from parishkit.stewardship.web.refusals import (
    CONTROL_PREVIEW_MAX_AGE,
    UserFacingStale,
    UserFacingUnavailable,
    load_preview,
    return_link,
)

from .admin_editing import editable_configuration, principal
from .campaign_wizard import invitation_to_test
from .change_waits import mail_change, not_applied
from .delivery_forecast import next_due
from .sessions import sign_in_instant
from .templatetags.delivery import delivery_purpose_label

SALT = "stewardship-delivery-control-v1"
# The types Resolve held messages takes, in the form's display order, each
# named as everywhere else on the page (delivery_purpose_label, #3421).
# Report emails (#1786) replaced the two digests.
RESOLVABLE_ORDER = ("receipt", "daily_digest", "weekly_digest", "admin_report")
RESOLVABLE_TYPES = frozenset(RESOLVABLE_ORDER)
# The preview panels' cautions and a resolution's coverage labels, which the
# page draws (#463).
CAUTIONS = {
    "pause": _(
        "Email may keep going out while you read this. Confirming holds every "
        "unsent live email at that moment and records the counts. If the "
        "campaign settings or your permissions change first, you need a new "
        "preview."
    ),
    "resume": _(
        "When you confirm, the test email check, the email counts, the "
        "campaign dates and your sign-in are checked again. If any of them "
        "changed, nothing is released and you need a new preview."
    ),
    "resolve": _(
        "These counts are checked again when you confirm. Other held types "
        "and emails that may not have arrived stay as they are. The pause "
        "ends only when no email is held or waiting for a decision on "
        "whether it arrived."
    ),
    # A Testing pause and resume (#531): Testing email, no sender check.
    "testing_pause": _(
        "Email may keep going out while you read this. Confirming holds every "
        "unsent Testing email at that moment and records the counts. If the "
        "campaign settings or your permissions change first, you need a new "
        "preview."
    ),
    "testing_resume": _(
        "When you confirm, the email counts and your sign-in are checked "
        "again. If either changed, nothing is released and you need a new "
        "preview."
    ),
}
COVERAGE_LABELS = {
    "items": _("Follow-up items covered"),
    "daily_ranges": _("Daily report ranges covered"),
}
# Why held messages can't be resolved yet. Only the preview itself checks this, so
# the page says it when it refuses one, or a confirmation.
REPORT_NOT_READY = _(
    "A report is not ready yet. Wait until Background work shows it as done, "
    "or try it again there if it failed, then choose Preview held-message "
    "resolution again."
)
# The longest delivery-control reason, in characters.
REASON_LIMIT = 1024
# The count-only inventory, and by type how many of its queued emails failed
# before they were sent and how many of those are held (``read_inventory``).
# The same campaign, mode and purposes as the view: a type the view does not
# count is dropped by ``v.inventory->'types' ? purpose``.
_INVENTORY = (
    "SELECT v.inventory, (SELECT coalesce(jsonb_object_agg(f.purpose, "
    "jsonb_build_object('queued',f.queued,'held',f.held)),'{}'::jsonb) "
    "FROM (SELECT m.purpose, count(*) AS queued, "
    "count(*) FILTER (WHERE m.pause_hold_id IS NOT NULL) AS held "
    "FROM stewardship_outbox_message m WHERE m.campaign_id=v.campaign_id "
    "AND m.mode=(SELECT s.mode FROM stewardship_system_configuration s LIMIT 1) "
    "AND " + STUCK_SQL.format(m="m") + " GROUP BY m.purpose) f "
    "WHERE v.inventory->'types' ? f.purpose) "
    "FROM stewardship_delivery_control_inventory v WHERE v.campaign_id=%s"
)

# The next reminder due within two days, while a resume would send an overdue
# invitation: the Families it reaches before the reminder's time get both
# (#4034). It reads the recovery plan's rules for such an invitation from the
# tables the web login may read (the plan itself, which it may not, stays
# ``stewardship_delivery_family_recovery``): the Family can be emailed and has
# not responded, its invitation is neither fulfilled nor held by a restore,
# and its newest occurrence, if any, still waits and is not stuck. Nor is it
# in the No-reminders WorkGroup, whose reminders the plan skips. A stopped
# send counts as neither invitation nor reminder.
_NOT_STOPPED = (
    "NOT EXISTS (SELECT 1 FROM stewardship_family_send_stop x "
    "WHERE x.definition_id={d}.id AND x.revision_id={d}.current_revision_id "
    "AND x.mode='production' AND x.production_cycle=c.production_cycle)"
)
_REMINDER_SOON = (
    "SELECT rv.due_at FROM stewardship_campaign c "
    "JOIN stewardship_campaign_configuration cc ON cc.id=c.active_configuration_id "
    "JOIN stewardship_schedule_definition r ON r.campaign_id=c.id "
    "AND r.kind='reminder' "
    "JOIN stewardship_schedule_revision rv ON rv.id=r.current_revision_id "
    "WHERE c.id=%s AND rv.due_at>public.stewardship_campaign_now_v1() "
    "AND rv.due_at<=public.stewardship_campaign_now_v1()+interval '2 days' "
    "AND rv.due_at<cc.ends_at AND " + _NOT_STOPPED.format(d="r") + " "
    "AND EXISTS (SELECT 1 FROM stewardship_schedule_definition i "
    "JOIN stewardship_schedule_revision iv ON iv.id=i.current_revision_id "
    "JOIN stewardship_family_campaign f ON f.campaign_id=c.id "
    "WHERE i.campaign_id=c.id AND i.kind='initial' "
    "AND iv.due_at<=public.stewardship_campaign_now_v1() "
    "AND " + _NOT_STOPPED.format(d="i") + " "
    "AND f.active AND f.email_eligible AND f.email_deliverable "
    "AND f.effective_submission_id IS NULL "
    "AND NOT EXISTS (SELECT 1 FROM stewardship_source_current sc "
    "JOIN stewardship_source_snapshot s ON s.id=sc.snapshot_id "
    "WHERE coalesce(cc.values->>'reminder_workgroup','')<>'' "
    "AND jsonb_typeof(s.cursor->'load'->'reminder_workgroup'->'name')='string' "
    "AND jsonb_typeof(s.cursor->'load'->'reminder_workgroup'->'family_duids')"
    "='array' AND s.cursor->'load'->'reminder_workgroup'->'family_duids' "
    "@> jsonb_build_array(f.family_duid)) "
    "AND NOT EXISTS (SELECT 1 FROM stewardship_schedule_fulfillment d "
    "WHERE d.definition_id=i.id AND d.mode='production' "
    "AND d.target='family:'||f.id::text AND d.slot='once') "
    "AND NOT EXISTS (SELECT 1 FROM stewardship_restore_delivery_hold h "
    "WHERE h.definition_id=i.id AND h.mode='production' "
    "AND h.target='family:'||f.id::text AND h.slot='once' "
    "AND h.state IN ('unreviewed','assumed_delivered')) "
    "AND coalesce((SELECT o.state IN ('pending','running') AND NOT EXISTS ("
    "SELECT 1 FROM stewardship_outbox_message m WHERE m.id=o.outbox_id "
    "AND " + STUCK_SQL.format(m="m") + ") "
    "FROM stewardship_schedule_occurrence o "
    "WHERE o.revision_id=i.current_revision_id AND o.mode='production' "
    "AND o.target='family:'||f.id::text AND o.slot='once' "
    "AND o.production_cycle=c.production_cycle "
    "ORDER BY o.recovery_generation DESC LIMIT 1),true)) "
    "ORDER BY rv.due_at LIMIT 1"
)


class SenderCheckRequired(StaleRecordError):
    """Resume or Release needs a sender check that has not passed (#1288).

    A sender check is required only after real sender or delivery trouble
    (``health``'s ``trouble``). The Pause and resume mail page catches this
    and draws itself again, with Resume or Release unavailable and the
    reason in place, instead of the generic "This information changed"
    refusal its parent class would get.
    """


class ResumeRefused(UserFacingUnavailable):
    """Resume waits for something that a person can see and act on (#4111), or a
    release of held messages does (#4122).

    ``blocks`` says what (``_resume_blocks``, ``_release_blocks``). The Pause and
    resume mail page catches this and draws itself again with those words, which its
    unavailable Preview resume has too, instead of "This information changed". Its
    own words are for the plain error page, when that page can't be drawn.
    """

    default_reason = "resume_refused"

    def __init__(self, blocks):
        """Keep what stands in the way beside the plain words."""
        release = any(block.get("release") for block in blocks)
        super().__init__(
            _("Nothing was released: something has to be done first.")
            if release
            else _("Mail was not resumed: something has to be done first."),
            fix=_("Open Pause and resume mail to see what."),
            title=_("Nothing was released") if release else _("Mail was not resumed"),
        )
        self.blocks = blocks


class PreviewOutdated(UserFacingStale):
    """A confirmation whose preview no longer holds (#4296), or a preview that can't
    be made now (``previewing``, #4372). It did nothing.

    ``numbers`` is whether the emails it counted changed; otherwise it is too old,
    or something else changed. The Pause and resume mail page catches this and
    draws itself again with how mail stands then (``outdated_words``). Its own
    words, for when that page can't be drawn, don't say whether mail is paused.
    """

    default_reason = "expired_preview"

    def __init__(self, link=None, *, numbers=False, previewing=False):
        """Keep what changed beside the plain words."""
        super().__init__(
            _("Nothing was done: no preview could be made.")
            if previewing
            else _("Nothing was done: the preview is out of date."),
            fix=_(
                "Open Pause and resume mail to see how it stands, then preview again."
            ),
            link=link,
            link_label=_("Open Pause and resume mail") if link else None,
            title=_("No preview could be made")
            if previewing
            else _("This preview is out of date"),
        )
        self.numbers = numbers
        self.previewing = previewing


def _unpreviewed_words(shown, action):
    """What a refused preview of ``action`` says while mail is still paused (#4372).

    No preview was made, so it never speaks of one that is out of date, nor of a
    Confirm. ``shown`` is as in ``outdated_words``.
    """
    done = _("Mail is still paused, and no preview was made.")
    if action == "resume":
        if not (shown["resume_available"] or shown["resume_waits"]):
            return done, _("The campaign has ended, so mail can't be resumed.")
        if (
            shown["resume_available"]
            and shown["health"]["ready"]
            and not shown["resume_blocks"]
        ):
            return done, _("Choose Preview resume again.")
        return done, _("The page says below what has to be done first.")
    if not shown["resolve_available"]:
        return done, _("The campaign is no longer closed.")
    if not any(shown["resolution"][key] for key in ("release", "cancel", "clear")):
        return done, _("The page says below what has to be done first.")
    if shown["reports_preparing"]:
        return done, REPORT_NOT_READY
    return (
        done,
        _("The held messages changed after you opened this page."),
        _("Check your choices, then choose Preview held-message resolution again."),
    )


def outdated_words(shown, action, numbers, *, previewing=False):
    """What a refused confirmation of ``action`` says, from the page as it is now,
    or, with ``previewing``, a refused preview.

    ``shown`` is that page's context, read after the refusal: another Administrator
    may have paused or resumed mail meanwhile. ``numbers`` is
    ``PreviewOutdated``'s. It says to preview again only when that is possible now,
    else to do first what the page says.
    """
    paused = shown["campaign"].delivery_paused
    if not shown["available"]:
        return _("Nothing was changed.")
    if action == "pause":
        if paused:
            return _("Mail is already paused.")
        if previewing:
            return _("Mail was not paused. Choose Preview pause again.")
        return _("Mail was not paused. Choose Preview pause again, then confirm.")
    if not paused:
        return (
            _("Mail is no longer paused, so there is nothing to resume.")
            if action == "resume"
            else _("Mail is no longer paused, so nothing is left to resolve.")
        )
    if previewing:
        return " ".join(str(part) for part in _unpreviewed_words(shown, action))
    if action == "resume":
        # Only this Confirm: others may have resumed and paused meanwhile (#4332).
        done = _("Mail is still paused, and your Confirm sent nothing.")
        offered = shown["resume_available"] or shown["resume_waits"]
        ready = (
            shown["resume_available"]
            and shown["health"]["ready"]
            and not shown["resume_blocks"]
        )
        advice = _("Choose Preview resume again, then confirm soon.")
    else:
        # As above: another person may have settled some of them first.
        done = _("Your Confirm released and cancelled nothing.")
        offered = shown["resolve_available"]
        ready = any(shown["resolution"][key] for key in ("release", "cancel", "clear"))
        advice = _("Choose Preview held-message resolution again, then confirm.")
    if not numbers:
        cause = _("The preview is out of date.")
    elif action != "resume" or shown["before_start"]:
        cause = _("The numbers changed after the preview.")
    elif shown["testing"]:
        cause = _(
            "The numbers changed after the preview, for example because a send is "
            "still preparing its emails."
        )
        advice = _("Wait until it has finished, then choose Preview resume again.")
    else:
        cause = _(
            "The numbers changed after the preview, for example because a Family "
            "answered."
        )
    if not offered:
        # The campaign closed or opened again meanwhile: another action is offered.
        advice = None
    elif not ready:
        advice = _("The page says below what has to be done first.")
    elif action != "resume" and shown["reports_preparing"]:
        advice = REPORT_NOT_READY
    return " ".join(str(part) for part in (done, cause, advice) if part)


def _current(request, service, campaign_id, *, passive=False):
    """Recheck current scope/authority before private reads, including replay."""
    actor = principal(request, service, passive=passive)
    runtime = editable_configuration(service)
    if runtime.current_campaign_id != campaign_id:
        raise PermissionError("Delivery controls belong to the current campaign.")
    campaign = Campaign.objects.select_related("active_configuration").get(
        pk=campaign_id
    )
    return actor, runtime, campaign


def inventory(campaign_id):
    """Read count-only metadata; the SQL command rechecks the exact same snapshot."""
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT inventory FROM stewardship_delivery_control_inventory "
            "WHERE campaign_id=%s",
            [campaign_id],
        )
        row = cursor.fetchone()
    if row is None:
        raise PermissionError("Delivery controls are unavailable.")
    return json.loads(row[0]) if isinstance(row[0], str) else row[0]


def read_inventory(campaign_id):
    """``(inventory, failed)``: the inventory and which of it failed for good.

    ``failed`` gives, for each type of email that has any, how many queued
    emails nothing will send without a person (``stuck_mail``, #3734), and
    how many of those are held. The inventory counts them as queued, and must
    stay as it is: a preview binds it and the SQL command compares it. So the
    pages subtract them for display only (``shown_inventory``). One
    statement, which reads the same emails the inventory view does.
    """
    with connection.cursor() as cursor:
        cursor.execute(_INVENTORY, [campaign_id])
        row = cursor.fetchone()
    if row is None:
        raise PermissionError("Delivery controls are unavailable.")
    return tuple(
        json.loads(value) if isinstance(value, str) else value for value in row
    )


def shown_inventory(current, failed):
    """``current`` as a page shows it: an email that failed for good is Failed.

    Those emails (``read_inventory``'s ``failed``) leave ``queued`` and
    ``held``, in total and by type, and are counted as ``failed`` and
    ``failed_held`` instead (#3741). Never bind the result: a preview and the
    resolution choices use the inventory itself, since a release or a
    cancellation acts on every held email.
    """

    def split(counts, gone):
        """One set of counts with its failed emails counted apart."""
        return counts | {
            "queued": max(counts.get("queued", 0) - gone["queued"], 0),
            "held": max(counts.get("held", 0) - gone["held"], 0),
            "failed": gone["queued"],
            "failed_held": gone["held"],
        }

    none = {"queued": 0, "held": 0}
    total = {name: sum(row[name] for row in failed.values()) for name in none}
    return split(current, total) | {
        "types": {
            kind: split(counts, failed.get(kind, none))
            for kind, counts in current["types"].items()
        }
    }


def shown_preview(campaign_id, preview):
    """A signed ``preview`` with its counts as the page words them.

    For drawing only: the signed token keeps the inventory it was made from.
    A resume that sends overdue Family email also gets ``reminder``, the time
    of a reminder that soon follows a held invitation (``reminder_soon``).
    """
    _, failed = read_inventory(campaign_id)
    shown = {"inventory": shown_inventory(preview["inventory"], failed)}
    if preview["selection"].get("family", {}).get("selected"):
        shown["reminder"] = reminder_soon(campaign_id)
    return preview | shown


def reminder_soon(campaign_id):
    """When a reminder follows invitations a resume would send now, or None.

    Only an overdue reminder is combined with an overdue invitation; one
    still to come goes out at its own time, however soon that is (#4034).
    """
    with connection.cursor() as cursor:
        cursor.execute(_REMINDER_SOON, [campaign_id])
        row = cursor.fetchone()
    return row[0].isoformat() if row else None


def _available(campaign, runtime):
    """Whether Pause and resume mail serves this campaign now.

    Production's scheduled, active or closed campaign, independent of its
    lifecycle; or in Testing the current draft until go-live starts (#531),
    since a pause must never cross into Production. Never changes routing.
    """
    if runtime.mode == "testing":
        return (
            campaign.state == "draft"
            and not CampaignCredentialState.objects.filter(
                campaign=campaign, go_live_gate=True
            ).exists()
        )
    return runtime.mode == "production" and campaign.state in {
        "scheduled",
        "active",
        "closed",
    }


def _testing(campaign):
    """A Testing pause's campaign: the current draft (``_available`` admits it).

    A draft is current only in Testing, so its state alone tells the two
    modes' pause and resume apart once ``_available`` has passed.
    """
    return campaign.state == "draft"


def health(campaign_id):
    """Whether held mail may go to the current sender, as count-only metadata.

    ``ready`` is true while paused when no sender check is required, or when
    the required one has passed; ``required`` and ``trouble`` (a code such
    as ``provider_failure``) say whether and why one is required. See the
    ``stewardship_delivery_control_health`` view for the rule. Never exposes
    provider responses or recipients.
    """
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT health FROM stewardship_delivery_control_health "
            "WHERE campaign_id=%s",
            [campaign_id],
        )
        row = cursor.fetchone()
    if row is None:
        return {
            "ready": False,
            "required": False,
            "trouble": None,
            "proof": None,
            "checked_at": None,
            "expires_at": None,
        }
    return json.loads(row[0]) if isinstance(row[0], str) else row[0]


def _prestart_resume(campaign):
    """Distinguish an empty pre-start plan from ordinary overdue recovery."""
    return (
        campaign.delivery_paused
        and campaign.state == "scheduled"
        and _now() < campaign.active_configuration.starts_at
    )


def _paused_while_open(campaign):
    """A pause between the start and the end, which an ordinary Resume ends."""
    return (
        campaign.delivery_paused
        and campaign.state in {"scheduled", "active"}
        and campaign.active_configuration.starts_at
        <= _now()
        < campaign.active_configuration.ends_at
    )


def _family_resume(campaign):
    """Ordinary overdue recovery never substitutes for post-close resolution.

    It waits, as a stop does (``stop_waits``), for go-live's catch-up.
    """
    return _paused_while_open(campaign) and not stop_waits(campaign.pk, "production")


def _resume_waits(campaign):
    """Whether only go-live's unfinished catch-up keeps Resume from being offered.

    The page then draws Resume unavailable with that reason (UI-R-013, #3722).
    """
    return (
        not _testing(campaign)
        and _paused_while_open(campaign)
        and stop_waits(campaign.pk, "production")
    )


def _resume_selection(campaign):
    """Bind the same complete count-only plan which the SQL effect will recheck.

    A Testing resume (#531) releases every held Testing message to the
    Testing recipient: no sender check and no overdue recovery to plan.
    """
    if _testing(campaign):
        return {"plan": "testing"}
    proof = health(campaign.pk)
    if _prestart_resume(campaign):
        return {"plan": "before_start", "health": proof}
    return {
        "plan": "family",
        "health": proof,
        "family": family_recovery_impact(campaign.pk),
        "digests": digest_recovery_impact(campaign.pk),
    }


def _resume_available(campaign):
    """Resume is offered while paused: in Testing always, in Production per plan."""
    if _testing(campaign):
        return campaign.delivery_paused
    return _prestart_resume(campaign) or _family_resume(campaign)


# What ends by itself, so that the page says to wait a minute.
_PASSING = frozenset({"submitting", "family"})


def _resume_blocks(campaign, current, reader_id, recovery=None):
    """What stands in the way of Resume now, and the waiting change if any.

    Each block is a ``kind`` that ``resume-blocks.html`` has the words for, with
    their values. ``current`` is the inventory: Production waits for every email
    still being sent or Not sure it arrived. A confirmed change to the campaign's
    email that is not applied yet is one too, also in Testing: the held email
    would go out without it. One that is ``overdue`` may never be applied, so it
    blocks nothing; the page warns of it instead. ``recovery`` holds the overdue
    plans' impacts (``family``, ``digests``), which wait while an email or a report
    is still being prepared; an email named already explains theirs. The reports'
    block has its own words for how long (#4132): its ``waits`` are the earlier
    emails that a report waits for until a person settles them. ``minute``
    marks the last block to wait a minute for, so the page says that once: also a
    change whose status this reader can't watch.
    """
    blocks = []
    if not _testing(campaign):
        blocks = [
            {"kind": kind, "count": current[kind]}
            for kind in ("submitting", "unknown")
            if current[kind]
        ]
    settled = not blocks
    change = mail_change(campaign, reader_id)
    if change is not None and not change.overdue:
        # An email that is counted above needs no second sentence.
        blocks.append({"kind": "change", "wait": change, "alone": settled})
    if settled:
        blocks += [
            {"kind": kind, "count": impact["blocked"]}
            for kind, impact in (recovery or {}).items()
            if impact["blocked"]
        ]
        if blocks and blocks[-1]["kind"] == "digests" and reader_id is not None:
            blocks[-1]["waits"] = waiting_emails(reader_id)
    passing = [
        block
        for block in blocks
        if block["kind"] in _PASSING
        or (block["kind"] == "change" and not block["wait"].earlier.url)
    ]
    if passing:
        passing[-1]["minute"] = True
    return blocks, change


def _release_blocks(campaign, reader_id):
    """``_resume_blocks`` for the release of a closed campaign's held messages:
    only a confirmed change to its email, which they would go out without (#4122)."""
    change = mail_change(campaign, reader_id)
    if change is None or change.overdue:
        return [], change
    return [{"kind": "change", "wait": change, "alone": True, "release": True}], change


def _recovery(selection):
    """The overdue plans' impacts in a resume's ``selection``, if it has any."""
    return {
        name: selection[name] for name in ("family", "digests") if name in selection
    }


def _refuse_blocked(blocks):
    """Refuse a preview or a confirmation of Resume, or of a release, while
    something blocks it."""
    if blocks:
        raise ResumeRefused(blocks)


def _action_available(campaign, action):
    """Keep post-close resolution separate from ordinary live resume."""
    if action == "pause":
        return not campaign.delivery_paused
    if action == "resume":
        return _resume_available(campaign)
    return (
        action == "resolve" and campaign.delivery_paused and campaign.state == "closed"
    )


def _clears_pause(current, types):
    """Selected held rows are released/cancelled; uncertainty cannot be cleared.

    Stranded Family rows (held on the closed campaign with no task left) are
    cancelled by every closed resolution, so they never block the clear.
    """
    selected = sum(current["types"].get(kind, {}).get("held", 0) for kind in types)
    return (
        current["held"] == selected + current["stranded"]
        and not current["submitting"]
        and not current["unknown"]
    )


def resolution_choices(current, proof, failed=None, waits=False):
    """The held-message resolutions the page offers, as the server decides them.

    The Resolve held messages form offers only what ``_closed_selection``
    would accept for this inventory (#563), so an available Preview means
    the server accepts the choice: a type is listed only while it holds
    messages; Release needs a passed provider and sender check, and no change
    to the campaign's email that ``waits`` to be applied (#4122); Cancel
    leaves out types with mail still being handed to the mail service or
    not sure it arrived (``cancellable``); Clear needs a pause that clears
    with no type selected (``_clears_pause``). Report preparation is known
    only when the preview is built, so the server still checks it, along
    with everything else, on every preview and confirmation.
    ``uncancellable`` names the listed types Cancel cannot take yet.

    ``held`` counts every held message, as the resolution acts on them all;
    ``failed_held`` says how many of them failed before they were sent
    (``read_inventory``'s ``failed``), which the page's Held leaves out.
    """
    failed = failed or {}
    types = []
    for kind in RESOLVABLE_ORDER:
        counts = current["types"].get(kind, {})
        if counts.get("held", 0):
            types.append(
                {
                    "kind": kind,
                    "label": delivery_purpose_label(kind),
                    "held": counts["held"],
                    "failed_held": failed.get(kind, {}).get("held", 0),
                    "cancellable": not (
                        counts.get("submitting", 0) or counts.get("unknown", 0)
                    ),
                }
            )
    return {
        "types": types,
        "release": bool(types) and bool(proof and proof.get("ready")) and not waits,
        "waits": waits,
        "cancel": any(item["cancellable"] for item in types),
        "uncancellable": [item["label"] for item in types if not item["cancellable"]],
        "clear": _clears_pause(current, []),
    }


def _closed_coverage(campaign):
    """The held reports' coverage, and how many reports are still being prepared."""
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT coverage,preparing "
            "FROM stewardship_delivery_closed_coverage_summary "
            "WHERE campaign_id=%s",
            [campaign.pk],
        )
        return cursor.fetchone()


def _closed_selection(campaign, current, *, decision, types):
    """Bind only selected held types; cancellation never requires provider health."""
    if (
        type(decision) is not str
        or decision not in {"release", "cancel", "clear"}
        or type(types) is not list
        or any(type(kind) is not str or kind not in RESOLVABLE_TYPES for kind in types)
        or types != sorted(set(types))
    ):
        raise ValueError("Select valid held-message types and a resolution.")
    count = sum(current["types"].get(kind, {}).get("held", 0) for kind in types)
    if (decision == "clear" and (types or not _clears_pause(current, types))) or (
        decision != "clear" and count == 0
    ):
        raise StaleRecordError("Select held messages, or clear a fully resolved pause.")
    proof = health(campaign.pk) if decision == "release" else None
    if proof is not None and not proof["ready"]:
        raise SenderCheckRequired(
            "Releasing held messages requires a current sender check."
        )
    coverage, preparing = _closed_coverage(campaign)
    if preparing or (
        decision == "cancel"
        and any(
            current["types"].get(kind, {}).get("submitting", 0)
            or current["types"].get(kind, {}).get("unknown", 0)
            for kind in types
        )
    ):
        raise StaleRecordError(
            "Wait for report preparation and reconcile selected uncertain mail first."
        )
    coverage = json.loads(coverage) if isinstance(coverage, str) else coverage
    return {
        "plan": "closed",
        "decision": decision,
        "types": types,
        "health": proof,
        "coverage": {kind: coverage[kind] for kind in types if kind in coverage},
    }


def _same_resolution(campaign, binding):
    """Whether a previewed resolution would be selected the same way now.

    Not when it could not be previewed any more, such as while a report is being
    prepared. A missing sender check still raises its own refusal.
    """
    selection = binding["selection"]
    try:
        return selection == _closed_selection(
            campaign,
            binding["inventory"],
            decision=selection.get("decision"),
            types=selection.get("types"),
        )
    except SenderCheckRequired:
        raise
    except StaleRecordError:
        return False


def family_recovery_impact(campaign_id):
    """Count complete due groups, including obligations not yet in the outbox."""
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT impact FROM stewardship_delivery_family_recovery_summary "
            "WHERE campaign_id=%s",
            [campaign_id],
        )
        row = cursor.fetchone()
    if row is None:
        raise PermissionError("Delivery recovery is unavailable.")
    return json.loads(row[0]) if isinstance(row[0], str) else row[0]


def digest_recovery_impact(campaign_id):
    """Count complete original-day/aggregate groups without exposing reports."""
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT impact FROM stewardship_delivery_digest_recovery_summary "
            "WHERE campaign_id=%s",
            [campaign_id],
        )
        row = cursor.fetchone()
    if row is None:
        raise PermissionError("Digest recovery is unavailable.")
    return json.loads(row[0]) if isinstance(row[0], str) else row[0]


def page(request, service, campaign_id):
    """Passive status does not refresh idle expiry or perform provider requests."""
    with work_transaction():
        actor, runtime, campaign = _current(request, service, campaign_id, passive=True)
        return {
            "campaign": campaign,
            "cautions": CAUTIONS,
            "coverage_labels": COVERAGE_LABELS,
            **controls(campaign, runtime, actor.identity),
            "test_template": invitation_to_test(runtime, campaign_id),
        }


def controls(campaign, runtime, reader_id=None):
    """The page's count-only status of the current campaign's mail.

    Request-free: the page (``page``) reads the inventory, sender check,
    availability, resolution choices, next send and recovery impacts
    through it. The caller has admitted the reader and holds
    the transaction; the recovery impacts are read only while paused, as the
    page shows them only then. ``inventory`` is the shown one
    (``shown_inventory``); the choices come from the inventory itself.
    ``resume_blocks`` and ``resume_change`` are ``_resume_blocks`` for
    ``reader_id``, read only while Resume is offered; ``release_change`` is the
    change that a release of held messages would miss, read only while they can be
    resolved; ``lost_changes`` are those that ended Not applied since the pause
    (``not_applied``, #4122).
    """
    current, failed = read_inventory(campaign.pk)
    # Testing (#531) has no sender check and no overdue recovery: its resume
    # is ready exactly while paused and releases every held message.
    testing = runtime.mode == "testing"
    proof = _testing_health(campaign) if testing else health(campaign.pk)
    recovery = {}
    if campaign.delivery_paused and not testing:
        recovery = {
            "family": family_recovery_impact(campaign.pk),
            "digests": digest_recovery_impact(campaign.pk),
        }
    resume, blocks, change = _resume_available(campaign), [], None
    before_start = resume and _prestart_resume(campaign)
    if resume:
        # Before the start nothing is overdue, so no plan can wait.
        plans = {} if before_start else recovery
        blocks, change = _resume_blocks(campaign, current, reader_id, plans)
    resolve, waits, release_change = _action_available(campaign, "resolve"), [], None
    if resolve:
        waits, release_change = _release_blocks(campaign, reader_id)
    return {
        "available": _available(campaign, runtime),
        "testing": testing,
        "resume_available": resume,
        "resume_blocks": blocks,
        # The same reason for the page's "Overdue report emails" (#4132).
        "report_block": next(
            (block for block in blocks if block["kind"] == "digests"), None
        ),
        "resume_change": change,
        "resume_waits": _resume_waits(campaign),
        # For a refused confirmation's words (``outdated_words``, #4296).
        "before_start": before_start,
        "reports_preparing": resolve and bool(_closed_coverage(campaign)[1]),
        "resolve_available": resolve,
        "release_change": release_change,
        "lost_changes": not_applied(campaign, reader_id)
        if campaign.delivery_paused
        else [],
        "inventory": shown_inventory(current, failed),
        "resolution": resolution_choices(current, proof, failed, bool(waits)),
        "next_due": next_due(campaign, _now()),
        "health": proof,
        "family_recovery": recovery.get("family"),
        "digest_recovery": recovery.get("digests"),
    }


def _testing_health(campaign):
    """``health``'s shape in Testing: ready exactly while paused, never required.

    The sender check guards live email only; Testing email goes to the
    Testing recipient (#531).
    """
    return {
        "ready": campaign.delivery_paused,
        "required": False,
        "trouble": None,
        "proof": None,
        "checked_at": None,
        "expires_at": None,
    }


def preview_pause(request, service, campaign_id, *, reason):
    """Sign the exact affected work, not permission to change a later inventory."""
    return _preview(request, service, campaign_id, reason=reason, action="pause")


def preview_resume(request, service, campaign_id, *, reason):
    """Select the complete supported recovery plan without changing any work."""
    return _preview(request, service, campaign_id, reason=reason, action="resume")


def preview_resolution(request, service, campaign_id, *, reason, decision, types):
    """Preview selected closed-campaign mail without changing Family access."""
    return _preview(
        request,
        service,
        campaign_id,
        reason=reason,
        action="resolve",
        decision=decision,
        types=types,
    )


def _preview(
    request, service, campaign_id, *, reason, action, decision=None, types=None
):
    """Bind current health when release is requested; pause never requires it."""
    if (
        type(reason) is not str
        or not reason.strip()
        or len(reason) > REASON_LIMIT
        or "\x00" in reason
    ):
        raise ValueError("Enter a delivery-control reason of at most 1,024 characters.")
    with work_transaction():
        actor, runtime, campaign = _current(request, service, campaign_id)
        if action == "resume" and _resume_waits(campaign):
            raise ResumeRefused([{"kind": "catchup"}])
        if not _available(campaign, runtime) or not _action_available(campaign, action):
            # Another Administrator was first, or the campaign ended (#4372).
            raise PreviewOutdated(return_link(request), previewing=True)
        selected = {}
        current = inventory(campaign_id)
        if action == "resume":
            selected = _resume_selection(campaign)
            _refuse_blocked(
                _resume_blocks(campaign, current, actor.identity, _recovery(selected))[
                    0
                ]
            )
            # A Testing resume (#531) needs no sender check, and email still
            # being sent or not sure it arrived keeps its own handling.
            if not _testing(campaign) and not selected["health"]["ready"]:
                raise SenderCheckRequired("Send a test email first.")
        elif action == "resolve":
            try:
                selected = _closed_selection(
                    campaign, current, decision=decision, types=types
                )
            except SenderCheckRequired:
                raise
            except StaleRecordError:
                raise PreviewOutdated(return_link(request), previewing=True) from None
            if decision == "release":
                _refuse_blocked(_release_blocks(campaign, actor.identity)[0])
        now = _now()
        binding = {
            "key": str(uuid4()),
            "actor": str(actor.identity),
            "campaign": str(campaign_id),
            "action": action,
            "campaign_version": campaign.version,
            "runtime_version": runtime.version,
            "observed": now.isoformat(),
            "expires": (now + timedelta(minutes=5)).isoformat(),
            "inventory": current,
            "selection": selected,
            "reason": reason.strip(),
        }
        return binding, signing.dumps(binding, salt=SALT)


def _binding(token):
    """Reject open-ended command envelopes even when signed by this service."""
    if type(token) is not str or len(token) > 16384:
        raise ValueError("Invalid delivery-control preview.")
    value = signing.loads(token, salt=SALT)
    fields = {
        "key",
        "actor",
        "campaign",
        "action",
        "campaign_version",
        "runtime_version",
        "observed",
        "expires",
        "inventory",
        "selection",
        "reason",
    }
    if type(value) is not dict or set(value) != fields:
        raise ValueError("Invalid delivery-control preview.")
    for name, item in value.items():
        valid = (
            type(item) is dict
            if name in {"inventory", "selection"}
            else type(item) is int and item > 0
            if name in {"campaign_version", "runtime_version"}
            else type(item) is str
        )
        if not valid:
            raise ValueError("Invalid delivery-control preview.")
    return value


def previewed(request, service, token):
    """The preview ``token``'s action and the form it was made from.

    ``(action, {"reason", "decision", "types"})``, so the form can be drawn
    with them again; ``(None, {})`` for another Administrator's preview, whose
    confirmation would be refused.
    """
    binding = _binding(token)
    if binding["actor"] != str(principal(request, service, passive=True).identity):
        return None, {}
    selection = binding["selection"]
    return binding["action"], {
        "reason": binding["reason"],
        "decision": selection.get("decision"),
        "types": selection.get("types"),
    }


def confirm(request, service, campaign_id, *, token):
    """Commit control and holds together; current authority still gates exact replay.

    An exact replay returns the original control.
    """
    binding = _binding(token)
    with campaign_transaction(campaign_id, correlation_id=current_correlation()) as (
        campaign,
        runtime,
    ):
        actor, _, _ = _current(request, service, campaign_id)
        if (binding["actor"], binding["campaign"]) != (
            str(actor.identity),
            str(campaign_id),
        ):
            raise PermissionError("Delivery preview belongs to another scope.")
        values = {
            "campaign_id": campaign_id,
            "actor_id": actor.identity,
            "action": binding["action"],
            "preview_at": datetime.fromisoformat(binding["observed"]),
            "expires_at": datetime.fromisoformat(binding["expires"]),
            "expected_campaign_version": binding["campaign_version"],
            "expected_runtime_version": binding["runtime_version"],
            "inventory": binding["inventory"],
            "selection": binding["selection"],
            "reason": binding["reason"],
        }
        key = UUID(binding["key"])
        previous = DeliveryControlCommand.objects.filter(pk=key).first()
        if previous:
            if binding["action"] == "pause":
                # Pause captures the live inventory at commit, not the earlier
                # informational counts. All other signed intent stays exact.
                values["inventory"] = previous.inventory
            if any(getattr(previous, name) != value for name, value in values.items()):
                raise PermissionError("Delivery command belongs to another intent.")
            return previous
        # The parse above has no lifetime so an identical replay still
        # finds its receipt; a new intent must be under five minutes old.
        try:
            load_preview(token, salt=SALT, max_age=CONTROL_PREVIEW_MAX_AGE)
        except UserFacingStale:
            raise PreviewOutdated(return_link(request)) from None
        current_inventory = inventory(campaign_id)
        # Under the work order, which recording and applying a change take too:
        # one confirmed since the preview is seen here, and none can follow
        # before this commits (#4111).
        if binding["action"] == "resume" and _resume_available(campaign):
            _refuse_blocked(
                _resume_blocks(campaign, current_inventory, actor.identity)[0]
            )
        released = (
            binding["action"] == "resolve"
            and binding["selection"].get("decision") == "release"
        )
        if released and _action_available(campaign, "resolve"):
            _refuse_blocked(_release_blocks(campaign, actor.identity)[0])
        # A sender check that expired or was overtaken by new trouble since
        # the preview is said in place, not as a changed preview (#1288).
        releases = binding["action"] == "resume" or released
        if (
            releases
            and campaign.delivery_paused
            and not _testing(campaign)
            and not health(campaign_id)["ready"]
        ):
            raise SenderCheckRequired("Send a test email first.")
        if (
            not _action_available(campaign, binding["action"])
            or not _available(campaign, runtime)
            or campaign.version != binding["campaign_version"]
            or runtime.version != binding["runtime_version"]
            or _now() >= values["expires_at"]
            or any(
                values[name].utcoffset() != timedelta(0)
                for name in ("preview_at", "expires_at")
            )
            or (
                binding["action"] != "pause"
                and current_inventory != binding["inventory"]
            )
            or (
                binding["action"] == "resume"
                and (
                    binding["selection"] != _resume_selection(campaign)
                    or not (
                        _testing(campaign)
                        or binding["selection"].get("health", {}).get("ready")
                    )
                )
            )
            or (
                binding["action"] == "resolve"
                and not _same_resolution(campaign, binding)
            )
        ):
            raise PreviewOutdated(
                return_link(request),
                numbers=current_inventory != binding["inventory"],
            )
        if binding["action"] == "pause":
            values["inventory"] = current_inventory
        command = DeliveryControlCommand.objects.create(
            id=key,
            **values,
            control_id=(
                None
                if binding["action"] == "resolve"
                and not _clears_pause(
                    binding["inventory"], binding["selection"]["types"]
                )
                else uuid4()
            ),
            session_id=request.portal_session.pk,
            authenticated_at=sign_in_instant(request),
            correlation_id=current_correlation(),
        )
        return command
