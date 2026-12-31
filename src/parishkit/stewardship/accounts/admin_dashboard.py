"""Read-only campaign overview with role-appropriate aggregates and no credentials."""

import json
from datetime import timedelta
from uuid import uuid4

from django.db import connection
from django.db.models import Count, Exists, OuterRef, Q
from django.utils.translation import gettext as _

from parishkit.stewardship import update_notes, update_policy, update_status
from parishkit.stewardship.campaigns.credential_models import FamilyCampaign
from parishkit.stewardship.campaigns.domain import Percentage
from parishkit.stewardship.jobs.delivery_metadata import matching
from parishkit.stewardship.jobs.models import TaskRun
from parishkit.stewardship.source.refresh_status import (
    full_refresh_status,
    refresh_schedule,
)
from parishkit.stewardship.source.snapshot_names import current_data_time
from parishkit.stewardship.version import VERSION
from parishkit.stewardship.web.presentation import number, percentage
from parishkit.stewardship.web.stat_tiles import tile

from . import campaign_wizard
from .campaign_wizard import invitation_to_test
from .next_mail import held_since, next_family_mail, unsent_draft
from .policy import Capability, allows

# The last days of a running campaign, its last day included, in which
# Home says until when the end date can still be extended (#527).
LAST_DAYS = 7
# How many days before its start Home first says that a draft isn't live (#4019).
NOT_LIVE_DAYS = 3


def observe(actor, store):
    """Read Home's summary in one read-only snapshot.

    Returns ``(configuration, summary, now)``, or None while a restore is
    under review. A read-only snapshot, not the writers' work lock: the
    dashboard only observes, and must not wait behind a source promotion or
    installer. ``now`` is read inside the snapshot, so the page's chrome can
    reuse it instead of another clock query.
    """
    from parishkit.stewardship.campaigns.delivery_control_models import FamilySendStop
    from parishkit.stewardship.campaigns.models import Campaign
    from parishkit.stewardship.campaigns.work_locks import read_transaction
    from parishkit.stewardship.jobs.send_reads import read_stopped
    from parishkit.stewardship.system_health import offsite_set_up

    from .configuration_installation import coherent_configuration
    from .sessions import database_now

    with read_transaction():
        config = coherent_configuration(store)
        if config.restore_review_required:
            return None
        if config.current_campaign_id is not None:
            # The summary and the page both read the campaign's settings;
            # load them together once rather than lazily twice. Whether any
            # send of it was ever stopped rides on the same statement (#4051).
            config.current_campaign = (
                Campaign.objects.select_related("active_configuration")
                .annotate(
                    ever_stopped=Exists(
                        FamilySendStop.objects.filter(campaign_id=OuterRef("pk"))
                    )
                )
                .get(pk=config.current_campaign_id)
            )
        now = database_now()
        result = summary(actor, config, now)
        if (
            config.current_campaign_id is not None
            and config.current_campaign.ever_stopped
            and allows(actor, Capability.BACKGROUND_WORK)
        ):
            # A stopped send with Families left (#4051), for those who may
            # open Mail queue, which the line links. Mail queue's own rule
            # decides; only a campaign with a stop, past or present, pays for
            # its queries, so Home's query budget is unchanged for any other.
            result["stopped_send"] = read_stopped(config)
    if allows(actor, Capability.SYSTEM_LOGS):
        # What the server's updater last did (#3553), for those who may see
        # System health's facts, and whether it can use its settings (#3214).
        # Two small files, so read after the snapshot; whatever is wrong with
        # one is one of its answers, never an error.
        result["installed"] = VERSION
        result |= update_notes.home_facts(
            update_status.read(now),
            update_policy.read(),
            offsite_set_up(config),
            update_policy.writable(),
        )
    return config, result, now


def summary(actor, configuration, now):
    """Home's figures, read under the caller's work lock or read snapshot.

    The lock or snapshot pins source and configuration promotion. Only what
    Home shows is read; the retired status command's extra figures went
    with it (#2780).
    """
    campaign = configuration.current_campaign
    refreshed_at = current_data_time()
    result = {
        "campaign": campaign,
        "refreshed_at": refreshed_at,
        # System health's facts ride on the same statement for those who
        # may open that page (ADM-13), for Home's problem lines below.
        "full_refresh": full_refresh_status(
            refresh_schedule(configuration),
            now,
            health=allows(actor, Capability.SYSTEM_LOGS),
        ),
        # Only an Administrator may request a manual refresh; the link is
        # offered to nobody else.
        "can_refresh": allows(actor, Capability.CONFIGURE),
        # A fresh key for the one-click full refresh button (no query).
        "refresh_key": uuid4() if allows(actor, Capability.CONFIGURE) else None,
        # The failure notice links to the failed task only for users who may
        # open background task pages; others see the notice alone.
        "can_view_task": allows(actor, Capability.BACKGROUND_WORK),
    }
    if campaign is None and allows(actor, Capability.CONFIGURE):
        # Just after system setup there is no campaign yet; Home's next step
        # for an Administrator is Create the campaign (#142). It is offered
        # only while the deployment has never had one, after ParishSoft data
        # is loaded, and is shown unavailable while campaign work holds it.
        from parishkit.stewardship.campaigns.single_campaign import (
            first_campaign_offer,
        )

        result["first_campaign"] = first_campaign_offer(configuration)
    if campaign is not None:
        # The campaign panel's days left (#1673): the snapshot's clock and
        # the campaign's own dates, so no query.
        result["campaign_facts"] = campaign_facts(campaign, now)
    if campaign is not None:
        result["next_mail"] = next_family_mail(
            configuration.active_configuration_id,
            campaign.pk,
            now,
            paused_at=held_since(campaign),
            unsent=unsent_draft(campaign, now),
            live=campaign.state == "active",
        )
        if allows(actor, Capability.CAMPAIGN_REPORT):
            from parishkit.stewardship.reports.responded import answers, responded
            from parishkit.stewardship.reports.response_dashboard import counted_now

            # Home's Responses tiles count the answers that count now
            # (#3151): the current rehearsal's Testing answers while the site
            # is in Testing mode with one, the live ones otherwise, as every
            # report page does. (One small epoch read, in Testing mode only.)
            scope = counted_now(campaign.pk, configuration.mode)
            answered = answers(scope)
            # Home's one response population (#1673) is the campaign
            # Families, the rule's ``portal_eligible`` rows: "eligible" and
            # "eligible_responded" (#2331). (The row's ``active`` column is
            # ParishSoft's active flag OR the rule, so it also holds Families
            # the rule does not select.) The 24-hour tile counts those of them
            # with a response saved in the past 24 hours (#1673, #4311).
            # Filters on this one statement, so they add no query; the
            # submission index on (family, mode, submitted_at) serves both.
            counts = FamilyCampaign.objects.filter(campaign=campaign).aggregate(
                recent=Count(
                    "id",
                    filter=Q(portal_eligible=True)
                    & Q(
                        Exists(
                            answered.filter(submitted_at__gte=now - timedelta(hours=24))
                        )
                    ),
                ),
                eligible=Count("id", filter=Q(portal_eligible=True)),
                # The rule the emails' {{ families_responded }} shares (#3261).
                eligible_responded=Count("id", filter=responded(scope)),
            )
            result["families"] = counts
            result["family_tiles"] = family_tiles(
                counts,
                recent=counts["recent"],
                testing=scope.mode == "testing",
            )
        if (
            campaign.state == "draft"
            and configuration.mode == "testing"
            and allows(actor, Capability.CONFIGURE)
        ):
            # Home's Next steps offer Preview and test email for the
            # initial invitation's current revision while a Testing draft
            # admits test mail (NAV-18); the same row Pause and resume mail
            # links. From the applied document, so no query, unless several
            # invitations are saved and no schedule names one: two (#4189).
            result["test_email"] = invitation_to_test(configuration, campaign.pk)
            # Home's Continue campaign setup (#1404): the first step of the
            # Campaign setup stepper not done yet, while the stepper applies.
            # It reuses the revision just read, in this same snapshot.
            wizard = campaign_wizard.current_wizard(
                configuration, revision=result["test_email"]
            )
            result["setup_next"] = campaign_wizard.resume(wizard) if wizard else None
            # A test email counted until people or settings changed (#4020).
            result["test_resend"] = bool(wizard and wizard.resend)
    if allows(actor, Capability.CONFIGURE):
        from .integration_credentials import STOPPED, unfinished_switches
        from .integration_forms import LABELS

        # A new key installed but not selected stops its integration (and
        # holds email) until an Administrator finishes the switch (#307), and
        # so does one whose change was given up on, until it is undone (#3795).
        result["unfinished_keys"] = [
            {
                "target": target,
                "label": LABELS[target],
                "stopped": STOPPED[target],
                "kind": kind,
            }
            for target, kind in unfinished_switches(configuration).items()
        ]
        from parishkit.stewardship.source.ministry_catalog import catalog_notice

        # Ministries ParishSoft added, removed or renamed recently, and the
        # current campaign's Ministries that are gone from it (#342), which
        # Needs attention counts while the campaign can change (#3885).
        # Those who may change campaign settings see it. One query, and one
        # more while a missing Ministry has no recent record to name it (#3774).
        result["ministry_catalog"] = catalog_notice(
            configuration, campaign, now, promoted=refreshed_at is not None
        )
        if refreshed_at is not None and allows(actor, Capability.MANAGE_USERS):
            from .ministries_without_leader import home_leader_counts

            # The campaign's Ministries nobody leads in ParishSoft (#3801), and
            # the new leaders there who aren't users yet (#4064), for those who
            # may open Leaders by Ministry and import on Leaders to add, which
            # the two link. One query for both, and none without a campaign
            # that asks about Ministries.
            result |= home_leader_counts(campaign, now)._asdict()
        if refreshed_at is not None:
            from .memberships_ending import ending_memberships

            # Ministry memberships that end before the campaign does (#4152), for
            # those who may refresh ParishSoft's data. One query, only while the
            # campaign is scheduled, active or a draft near its start (#4170).
            result["memberships_ending"] = ending_memberships(campaign, now)
        # A hold exists only after a restore, which leaves its id on the
        # runtime row already loaded; a deployment never restored skips the
        # query, so Home's query budget is unchanged for it.
        if campaign is not None and configuration.restore_id is not None:
            from parishkit.stewardship.campaigns.restore_review import (
                undecided_emails,
            )

            # Held emails a restore left undecided at release (#757) are
            # never sent, and a held invitation keeps its Family's
            # reminders back, so Home links to Held emails until each is
            # decided. One count, of emails (two restores can hold one).
            result["held_emails"] = undecided_emails(campaign.pk)
    if allows(actor, Capability.SYSTEM_LOGS):
        from parishkit.stewardship.system_health import BLOCKS_PAGE, home_problems

        # System health's problems, for those who may open that page
        # (ADM-13); others see none. Home counts them in one line linking
        # the page (#1673), except a problem that keeps the page from
        # opening: Home shows its own sentence instead (``health_lines``).
        problems = home_problems(configuration, now, result["full_refresh"])
        result["health_lines"] = [p for p in problems if p.kind in BLOCKS_PAGE]
        result["health_problems"] = [p for p in problems if p.kind not in BLOCKS_PAGE]
        # The count line takes the error look when any counted problem is
        # an error, else the warning look.
        result["health_severity"] = (
            "error"
            if any(problem.severity == "error" for problem in result["health_problems"])
            else "warning"
        )
    if campaign is not None and "administrator" in actor.roles:
        from .review_work import read_flags

        # Home's Review work panel: the panels Staff and Ministry leaders see
        # on My review work (#1690), plus Ready to update. Home is the
        # Administrator's alone (#1726), so this is the only role that
        # reaches it. The counts are read at render time inside the menu's
        # open-count statement (review_work.with_counts), so the panel adds
        # no statement.
        result["review"] = {"campaign": campaign, "flags": read_flags(actor)}
    if "administrator" in actor.roles:
        from .security_events import open_events

        # Every Administrator's dashboard shows an expansion of who may sign
        # in until an Administrator acknowledges it.
        result["security_events"] = open_events(actor)
        from .automation_sessions import pending_count

        # Automation notices (ADM-11) stay counted on each Administrator's
        # Home until that Administrator acknowledges them; the list itself
        # is on Automation access (#1673).
        result["automation_pending"] = pending_count(actor)
    if allows(actor, Capability.BACKGROUND_WORK):
        # Home counts them in one line linking Background work (#1673), and
        # Sent mail too when failed emails are among them (#4415). Both pages
        # are the Administrator's alone, as this capability is.
        result |= failed_work(configuration.mode, now)
    return result


def failed_work(mode, now):
    """The background tasks that failed in the past 24 hours, for Home's line.

    ``failed_tasks`` counts them. ``failed_emails`` is whether one of them was
    to send an email that Sent mail lists as Failed in the site's own ``mode``,
    where the line's link opens it (#4415): not one that is Not sure it
    arrived, nor one tried again or delivered since. It is Sent mail's own
    filter, so the link never opens a list without that email. The second
    query runs only when a task failed.
    """
    failed = TaskRun.objects.filter(
        state="failed", updated_at__gte=now - timedelta(hours=24)
    )
    count = failed.count()
    # An email names the first run of its task; a later try is a newer run
    # with the same root.
    emails = count > 0 and (
        matching(state="permanent_failure", mode=mode)
        .filter(Exists(failed.filter(root_id=OuterRef("task_id"))))
        .exists()
    )
    return {"failed_tasks": count, "failed_emails": emails}


def leads_ministries(actor):
    """Whether My review work counts the requests of this person's Ministries.

    Only a Ministry leader whose follow-up access is scoped to particular
    Ministries (``review_work.read_counts``): someone with campaign-wide
    follow-up (Administrator, Staff) gets the queue's one count instead.
    """
    return (
        "ministry_leader" in actor.roles
        and bool(actor.ministries)
        and not allows(actor, Capability.MINISTRY_FOLLOWUP)
    )


def family_tiles(counts, *, recent=None, testing=False):
    """Home's Responses tiles in the campaign panel (#720, #1540, #1673).

    One population, the campaign Families (the Families rule's
    ``eligible`` count, the Response dashboard's "In this campaign today",
    #2331): how many there are; how many of them have a response
    (``eligible_responded``), with its share bar; and, when ``recent`` is
    given, how many of them responded in the past 24 hours. Both response
    tiles count the answers that count now (#3151): the rehearsal's Testing
    answers while ``testing``, as each tile's explanation then says.
    """
    # The same words on both response tiles, so neither reads as live.
    testing_note = (_("Testing responses, while in Testing mode"),) if testing else ()
    tiles = [
        tile("active", _("Campaign Families"), counts["eligible"]),
        tile(
            "responded",
            _("Campaign Families responded"),
            counts["eligible_responded"],
            details=(
                _("out of %(total)s (%(share)s)")
                % {
                    "total": number(counts["eligible"]),
                    "share": percentage(
                        Percentage(counts["eligible_responded"], counts["eligible"])
                    ),
                },
                *testing_note,
            ),
            share=(counts["eligible_responded"], counts["eligible"]),
        ),
    ]
    if recent is not None:
        tiles.append(
            tile(
                "recent",
                # The campaign Families with any submission in the rolling 24
                # hours, a resubmission too, so the label says submitted (#2331).
                _("Families who submitted in the past 24 hours"),
                recent,
                details=testing_note,
            )
        )
    return tiles


def campaign_facts(campaign, now):
    """The campaign panel's countdown on Home (#1673), or an empty dict.

    Today is the campaign's own date (its time zone), so the count matches
    the dates the strip shows. Before the start date it is ``opens_in``
    days; from then until the end date, ``days_left`` (0 on the last day);
    after the end date, or for a closed campaign, nothing.

    In an active campaign's last ``LAST_DAYS`` days, ``extend_until`` is its
    end date: the campaign closes at the midnight that ends that day, the
    end date can be extended only before then
    (``campaigns.live_end_date.live_end_editable``), and the close can't be
    undone (#527). It is a calendar date, so no browser's zone shifts it, and
    the days are calendar days, so a daylight-saving change never moves the
    day the line first shows.

    From ``NOT_LIVE_DAYS`` days before the start until the end date, a draft
    has ``not_live`` (#4019): its start date, and whether that has come.
    ``home_steps.not_live`` words it.
    """
    from zoneinfo import ZoneInfo

    settings = campaign.active_configuration
    start, end = settings.start_date, settings.end_date
    if (
        start is None
        or end is None
        or campaign.state
        not in {
            "draft",
            "scheduled",
            "active",
        }
    ):
        return {}
    today = now.astimezone(ZoneInfo(settings.timezone)).date()
    facts = {}
    if campaign.state == "draft" and start - timedelta(NOT_LIVE_DAYS) <= today <= end:
        facts["not_live"] = {"start": start, "come": today >= start}
    if today < start:
        return facts | {"opens_in": (start - today).days}
    if today <= end:
        facts["days_left"] = (end - today).days
        if campaign.state == "active" and facts["days_left"] < LAST_DAYS:
            facts["extend_until"] = end
        return facts
    return {}


def unreachable_families(campaign_id):
    """Count Families no campaign mail can reach: no email and no mailing address.

    A readiness figure, from the same SQL selection the Family-code
    directory uses (its "neither" reach filter), so the number matches the list
    its link opens. None when there is no promoted source to count from.
    """
    from parishkit.stewardship.reports.directory_query import DIRECTORY

    parameters = {
        "filters": {
            "search": "",
            "reason": "any",
            "phone": "any",
            "response": "any",
            "sort": "name",
            "reach": "neither",
        },
        "postal": False,
        "exact": False,
        "family_id": None,
    }
    # One statement; the dashboard's own error handling covers a failure.
    with connection.cursor() as cursor:
        cursor.execute(DIRECTORY, (campaign_id, json.dumps(parameters), 1))
        row = cursor.fetchone()
    if row is None or row[0] is None:
        return None
    return json.loads(row[0])["unreachable_total"]
