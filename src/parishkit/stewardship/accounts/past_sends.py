"""What a schedule change's review says of an email whose send time has passed.

A change may leave an invitation or reminder with a send time already past
(#3740). Nothing refuses it: the applied change is a new revision that is due
at once, so Family planning (``family_schedule_planning.plan_family``) owes it
to every Family without a fulfillment of that schedule, but a reminder not to
one that a later reminder reached, or may have (#4145). ``past_sends`` is the
one place that says so. ``schedule_changes.build_preview`` calls it for every
schedule review, and Pages and emails' review (``content_views``) for a new
text of a passed email, so the pages and ``pk-admin post``, which posts the
same forms, say the same. ``report_past`` does it for report emails (#3776).

When it goes out follows the holds planning and dispatch keep
(``_planning_held``, ``_require_links`` and ``_scheduled_disposition``).
Three states need no words here:

- before the campaign's start no email's time can have passed, since every
  one must fall within the campaign's dates;
- while go-live's cleanup or a purge holds the campaign, and during a restore
  review, the schedule pages refuse every change.

When the review cannot be sure that the mail waits, it says that it goes out
at once: a warning too early does no harm, a wait that is not kept does. And
"cannot be recalled" stands wherever the mail then goes out with nobody doing
anything more.

This module only words the review. It never decides what is sent, or when.
"""

from enum import Enum

from django.utils.translation import gettext as _
from django.utils.translation import gettext_noop, ngettext

from parishkit.stewardship.campaigns.configuration import campaign_values

from . import schedule_local
from .content_forms import EMAIL_LABELS

FAMILY_MAIL = ("initial", "reminder")


# Said of a reminder, here and by Pages and emails' review of one that already
# sent, also when it is owed to nobody (#4145).
LATER_REMINDER_SKIPS = gettext_noop(
    "A reminder doesn't go to a Family that a later reminder has reached, or may have."
)


class When(Enum):
    """When an email whose time has passed goes out: one email, then several."""

    # Production, sending.
    NOW = (
        gettext_noop(
            "It goes out right after this change is applied, to the Families "
            "still owed it, and cannot be recalled."
        ),
        gettext_noop(
            "They go out right after this change is applied, to the Families "
            "still owed them, and cannot be recalled."
        ),
    )
    # Production, live delivery paused: resume's recovery plan sends it.
    RESUME = (
        gettext_noop(
            "Campaign email is paused, so it goes out when mail resumes, to "
            "the Families still owed it."
        ),
        gettext_noop(
            "Campaign email is paused, so they go out when mail resumes, to "
            "the Families still owed them."
        ),
    )
    # Production, go-live's catch-up not finished.
    PREPARING = (
        gettext_noop(
            "Go-live is still preparing the mail already due. It goes out once "
            "that is done, to the Families still owed it, and cannot be recalled."
        ),
        gettext_noop(
            "Go-live is still preparing the mail already due. They go out once "
            "that is done, to the Families still owed them, and cannot be recalled."
        ),
    )
    # Production, every mail sender held at a limit, after an outage or halted.
    HELD = (
        gettext_noop(
            "Mail sending is on hold (System health says why). It goes out "
            "once sending starts again, to the Families still owed it, and "
            "cannot be recalled."
        ),
        gettext_noop(
            "Mail sending is on hold (System health says why). They go out "
            "once sending starts again, to the Families still owed them, and "
            "cannot be recalled."
        ),
    )
    # Testing: a rehearsal may have sent some Families' email already.
    TESTING = (
        gettext_noop(
            "It goes out right after this change is applied, to the Testing "
            "recipient only, for the Families still owed it, and cannot be "
            "recalled."
        ),
        gettext_noop(
            "They go out right after this change is applied, to the Testing "
            "recipient only, for the Families still owed them, and cannot be "
            "recalled."
        ),
    )
    TESTING_PAUSED = (
        gettext_noop(
            "Testing email is paused, so it goes out when Testing email "
            "resumes, to the Testing recipient only, for the Families still "
            "owed it."
        ),
        gettext_noop(
            "Testing email is paused, so they go out when Testing email "
            "resumes, to the Testing recipient only, for the Families still "
            "owed them."
        ),
    )
    TESTING_HELD = (
        gettext_noop(
            "Mail sending is on hold (System health says why). It goes out "
            "once sending starts again, to the Testing recipient only, for "
            "the Families still owed it, and cannot be recalled."
        ),
        gettext_noop(
            "Mail sending is on hold (System health says why). They go out "
            "once sending starts again, to the Testing recipient only, for "
            "the Families still owed them, and cannot be recalled."
        ),
    )
    # A draft in setup: no Testing email goes out before the Family links,
    # which the next good ParishSoft refresh makes, a scheduled one included.
    TESTING_LINKS = (
        gettext_noop(
            "It goes out once the campaign's Family links are made, to the "
            "Testing recipient only, for the Families still owed it, and "
            "cannot be recalled."
        ),
        gettext_noop(
            "They go out once the campaign's Family links are made, to the "
            "Testing recipient only, for the Families still owed them, and "
            "cannot be recalled."
        ),
    )
    # A stopped Testing send whose email alone changes: the stop is carried.
    TESTING_STOPPED = (
        gettext_noop("Its Testing send was stopped and stays stopped."),
        gettext_noop("Their Testing sends were stopped and stay stopped."),
    )
    ENDED = (
        gettext_noop("The campaign has ended, so it is not sent."),
        gettext_noop("The campaign has ended, so they are not sent."),
    )


# A report email's one email for its passed send times (#3776): the same states
# and holds, its own recipients. ``%(email)s`` is ``REPORT_EMAIL``'s phrase.
REPORT_WHEN = {
    When.NOW: gettext_noop(
        "%(email)s goes out right after this change is applied, to the "
        "recipients still owed it, and cannot be recalled."
    ),
    When.RESUME: gettext_noop(
        "Campaign email is paused. %(email)s goes out when mail resumes, to the "
        "recipients still owed it."
    ),
    When.PREPARING: gettext_noop(
        "Go-live is still preparing the mail already due. %(email)s goes out "
        "once that is done, to the recipients still owed it, and cannot be "
        "recalled."
    ),
    When.HELD: gettext_noop(
        "Mail sending is on hold (System health says why). %(email)s goes out "
        "once sending starts again, to the recipients still owed it, and cannot "
        "be recalled."
    ),
    When.TESTING: gettext_noop(
        "%(email)s goes out right after this change is applied, to the Testing "
        "recipient only, and cannot be recalled."
    ),
    When.TESTING_PAUSED: gettext_noop(
        "Testing email is paused. %(email)s goes out when Testing email "
        "resumes, to the Testing recipient only."
    ),
    When.TESTING_HELD: gettext_noop(
        "Mail sending is on hold (System health says why). %(email)s goes out "
        "once sending starts again, to the Testing recipient only, and cannot "
        "be recalled."
    ),
}
# Said too when a report owed one sends only with something to report.
REPORT_MAY_BE_EMPTY = gettext_noop(
    "A report set to send only when there is something to report is not sent "
    "if there is nothing."
)
# A paused report makes no email until Resume, whatever else holds it (#3779).
REPORT_PAUSED = gettext_noop(
    "%(email)s waits while the report is paused, and goes out after Resume, to "
    "the recipients still owed it."
)
REPORT_PAUSED_TESTING = gettext_noop(
    "%(email)s waits while the report is paused, and goes out after Resume, to "
    "the Testing recipient only."
)
# A Testing draft's scheduled reports wait for the campaign's start
# (``report_email_ownership.waits_for_start``), whatever else holds them.
REPORT_WAITS_FOR_START = gettext_noop(
    "%(email)s goes out once the campaign starts, to the Testing recipient "
    "only, and cannot be recalled."
)
# Resume's own words for an email that waits and then goes out by itself: its
# dialog says that it cannot be recalled in the irreversible caution (UI-R-024),
# not in the body these are part of. None is a Testing draft's start.
REPORT_RESUMED = {
    When.PREPARING: gettext_noop(
        "Go-live is still preparing the mail already due. %(email)s goes out "
        "once that is done, to the recipients still owed it."
    ),
    When.HELD: gettext_noop(
        "Mail sending is on hold (System health says why). %(email)s goes out "
        "once sending starts again, to the recipients still owed it."
    ),
    When.TESTING_HELD: gettext_noop(
        "Mail sending is on hold (System health says why). %(email)s goes out "
        "once sending starts again, to the Testing recipient only."
    ),
    None: gettext_noop(
        "%(email)s goes out once the campaign starts, to the Testing recipient only."
    ),
}

# The states in which Apply itself sends the email.
SENDS_NOW = frozenset({When.NOW, When.TESTING})
# Those in which it goes out with nobody doing anything after Apply, at once
# or when a wait ends by itself: their words say it cannot be recalled. A
# halted sender may need a person, but the words cover every hold alike.
UNRECALLABLE = SENDS_NOW | {
    When.PREPARING,
    When.HELD,
    When.TESTING_HELD,
    When.TESTING_LINKS,
}
IN_TESTING = frozenset(
    {
        When.TESTING,
        When.TESTING_PAUSED,
        When.TESTING_HELD,
        When.TESTING_LINKS,
        When.TESTING_STOPPED,
    }
)


def when_sent(
    *, mode, state, ended, paused=False, preparing=False, held=False, links=True
):
    """The ``When`` of a campaign's emails whose time has passed.

    ``mode`` and ``state`` are the system's and the campaign's, ``ended``
    whether the campaign's end has passed, ``paused`` its delivery pause (in
    either mode), ``preparing`` whether go-live's catch-up is unfinished,
    ``held`` whether every mail sender holds its email, and ``links`` whether
    the campaign has its Family links, which Testing email waits for. The hold
    named is the one an Administrator ends last or by hand.
    """
    if ended or state not in {"draft", "scheduled", "active"}:
        return When.ENDED
    if mode == "testing":
        if not links:
            return When.TESTING_LINKS
        if paused:
            return When.TESTING_PAUSED
        return When.TESTING_HELD if held else When.TESTING
    if paused:
        return When.RESUME
    if preparing:
        return When.PREPARING
    return When.HELD if held else When.NOW


def _holds(line, now, purpose):
    """Whether one mail sender's status record shows that it now holds email.

    A record can outlive its hold: a sender notices the end of an outage
    pause, or of the daily limit, only when it next handles mail. So a hold
    with an end time counts until then, and the daily limit only while the
    count behind it is still over it. ``purpose`` is the email's: the limit
    keeps some sends in reserve for mail other than Family mail.
    """
    from parishkit.stewardship.jobs.family_mail_dispatch import (
        daily_sends,
        over_daily_limit,
    )
    from parishkit.stewardship.jobs.service_status_models import TIMED_SENDER_STATES

    if not line.running:
        return False
    if line.sender_state in TIMED_SENDER_STATES:
        return line.sender_until is not None and line.sender_until > now
    if line.sender_state == "daily_limit":
        return over_daily_limit(purpose, daily_sends())
    return line.sender_state == "halted"


def _sender_held(now, purpose="initial"):
    """Whether every mail sender holds its email.

    Mail dispatch runs two senders, each with its own outage pause and Gmail
    hold, so while one still sends, the email goes out. The rows are grouped
    as System health groups them.
    """
    from parishkit.stewardship.jobs.service_status_models import ServiceStatus
    from parishkit.stewardship.system_health import group_processes

    rows = ServiceStatus.objects.filter(service="mail-dispatch").values()
    senders = group_processes(list(rows), now)
    return bool(senders) and all(_holds(line, now, purpose) for line in senders)


def _read_when(mode, campaign, window, now):
    """``when_sent`` for ``campaign`` with the dates ``window``, read now."""
    from parishkit.stewardship.campaigns.family_send_stop import stop_waits

    return when_sent(
        mode=mode,
        state=campaign.state,
        ended=now >= campaign_values(window).end,
        paused=campaign.delivery_paused,
        preparing=stop_waits(campaign.pk, mode),
        held=_sender_held(now),
        links=campaign.active_token_generation_id is not None,
    )


def _stopped(identifiers, mode, campaign):
    """The ids among ``identifiers`` whose current send is stopped (#531)."""
    from parishkit.stewardship.campaigns.family_send_stop import stopped_definitions
    from parishkit.stewardship.campaigns.schedule_models import ScheduleDefinition

    if not identifiers:
        return set()
    cycle = campaign.production_cycle if mode == "production" else 0
    rows = list(ScheduleDefinition.objects.filter(pk__in=identifiers))
    return {str(key) for key in stopped_definitions(rows, mode, cycle)}


def time_passed(values, zone, now):
    """Whether ``values`` is Family mail whose send time is not after ``now``."""
    return (
        bool(values)
        and values.get("kind") in FAMILY_MAIL
        and schedule_local.instant(values, zone, now) <= now
    )


def _same_time(row, prior, before_zone, after_zone, now):
    """Whether a changed schedule keeps its saved send time and time zone.

    Then a stop of its send is carried to the new revision (#2553).
    """
    saved = prior.get(row["id"])
    return (
        saved is not None
        and before_zone == after_zone
        and schedule_local.instant(saved, before_zone, now)
        == schedule_local.instant(row["values"], after_zone, now)
    )


def notice(
    when, emails, *, one_each=False, uninvited=False, families=None, reminder=False
):
    """One notice: which emails, that their time has passed, and when they go.

    ``emails`` are the emails' names. ``one_each`` adds that a Family owed
    several gets one (``schedule_recovery.plan_recovery``), and ``uninvited``
    that the invitation's send was stopped, so the Families it did not reach
    are sent no reminder (its ``initial_stopped``). ``families`` is how many
    Families are owed the one email now, when that is known. ``reminder`` adds
    which Families a reminder among them skips. ``caution`` marks the
    notice that says an email cannot be recalled, which is drawn as the
    family's irreversible caution (UI-R-024); any other is a plain notice.
    """
    count = len(emails)
    text = [
        ngettext(
            "This email's send time has passed: %(emails)s.",
            "These emails' send times have passed: %(emails)s.",
            count,
        )
        % {"emails": ", ".join(emails)},
        _(when.value[0 if count == 1 else 1]),
    ]
    if families is not None and when is not When.ENDED:
        text.append(
            ngettext(
                "Right now that is %(families)s Family.",
                "Right now that is %(families)s Families.",
                families,
            )
            % {"families": f"{families:,}"}
        )
    if reminder:
        text.append(_(LATER_REMINDER_SKIPS))
    if uninvited and when in IN_TESTING:
        # Before go-live's words: a Testing stop does not cover Production.
        text.append(
            _(
                "The Initial invitation's Testing send was stopped, so in "
                "Testing no reminder goes out for Families it did not reach."
            )
        )
    elif uninvited:
        text.append(
            _(
                "The Initial invitation was stopped, so Families it did not "
                "reach get no reminder."
            )
        )
    if when in IN_TESTING:
        text.append(
            ngettext(
                "Once you go live, it goes out at once to the Families.",
                "Once you go live, they go out at once to the Families.",
                count,
            )
        )
    if one_each and when is not When.ENDED:
        text.append(
            _(
                "A Family owed more than one email whose time has passed gets "
                "only one: the Initial invitation, or else the latest reminder."
            )
        )
    return {"text": " ".join(text), "caution": when in UNRECALLABLE}


def past_sends(
    changes,
    prior,
    *,
    mode,
    campaign,
    window,
    now,
    names=None,
    sent=frozenset(),
    families=None,
):
    """What the review of ``changes`` says of emails whose time has passed.

    ``changes`` are the change's schedule rows and ``prior`` every saved
    schedule's values by id; ``window`` is the campaign's dates and time zone
    after the change and ``now`` the review's clock. ``names`` are the
    emails' names by id, and ``sent`` the ids of schedules that have already
    settled some Family's email. ``families`` maps a schedule's id to how many
    Families are owed it now, where the caller counted them; the notice of one
    email names the count (several may be owed to the same Family, so theirs
    does not). Returns None when the change leaves no email
    with a passed time, else ``notices`` and ``sends``: ``now`` when Apply
    sends one, ``later`` when one goes out later, ``never`` otherwise. A
    stopped Production send whose email alone changes stays stopped, so it is
    left out.
    """
    before_zone = campaign.active_configuration.values["timezone"]
    zone = window["timezone"]
    passed = [row for row in changes if time_passed(row.get("values"), zone, now)]
    if not passed:
        return None
    kept = {
        row["id"] for row in passed if _same_time(row, prior, before_zone, zone, now)
    }
    # An unchanged schedule's stop counts too: a stopped invitation is owed to
    # nobody, and keeps the reminders from the Families it did not reach.
    changed = {row["id"] for row in changes}
    unchanged = {
        key
        for key, values in prior.items()
        if key not in changed and time_passed(values, zone, now)
    }
    stopped = _stopped(kept | unchanged, mode, campaign)
    if mode == "production":
        passed = [row for row in passed if row["id"] not in stopped]
        if not passed:
            return None
    after = dict(prior)
    for row in changes:
        after[row["id"]] = row.get("values")
    # In Testing this counts what go-live then owes, whatever was rehearsed.
    owed = [
        key
        for key, values in after.items()
        if time_passed(values, zone, now)
        and (mode == "testing" or key not in sent | stopped)
    ]
    uninvited = any(after[key]["kind"] == "initial" for key in stopped)
    state = _read_when(mode, campaign, window, now)
    groups, counts, reminding = {}, {}, set()
    for row in passed:
        own = state
        if row["id"] in stopped and state is not When.ENDED:
            own = When.TESTING_STOPPED
        values = row["values"]
        if values["kind"] == "reminder" and own not in {
            When.ENDED,
            When.TESTING_STOPPED,
        }:
            reminding.add(own)
        name = (names or {}).get(values["template_version"], values["subject"])
        groups.setdefault(own, []).append(f"{EMAIL_LABELS[values['kind']]} ({name})")
        counts[own] = (families or {}).get(row["id"])
    return {
        "notices": [
            notice(
                when,
                emails,
                one_each=len(owed) > 1,
                uninvited=uninvited and when in reminding,
                families=counts[when] if len(emails) == 1 else None,
                reminder=when in reminding,
            )
            for when, emails in groups.items()
        ],
        "sends": "now"
        if SENDS_NOW & set(groups)
        else "never"
        if set(groups) == {When.ENDED}
        else "later",
    }


def report_notice(when, names=(), *, may_be_empty=False, resuming=False):
    """One notice of report emails whose send times have passed (#3776).

    ``when`` is a ``REPORT_WHEN`` state, None while a Testing draft's reports
    wait for the campaign's start, or the words themselves (``REPORT_PAUSED``)
    of reports that wait for their own Resume. ``names`` are the reports' names, or
    empty in a review of one report, which names it already. ``may_be_empty``
    adds that a report with nothing to report may not be sent. ``resuming`` is
    for Resume of one report, which says beside this that the sends missed
    during the pause are not made, so its words name the earlier ones, and one
    that waits leaves its caution to the dialog (``REPORT_RESUMED``).
    """
    if resuming:
        first = _(
            "Send times of this report from before the pause have already passed."
        )
    elif names:
        first = ngettext(
            "Send times of this report email have already passed: %(names)s.",
            "Send times of these report emails have already passed: %(names)s.",
            len(names),
        ) % {"names": ", ".join(names)}
    else:
        first = _("Send times of this report have already passed.")
    email = _("One email for each") if len(names) > 1 else _("One email for them")
    words = REPORT_WAITS_FOR_START if when is None else REPORT_WHEN.get(when, when)
    if resuming:
        words = REPORT_RESUMED.get(when, words)
    text = f"{first} {_(words) % {'email': email}}"
    if may_be_empty:
        text += " " + _(REPORT_MAY_BE_EMPTY)
    return {
        "text": text,
        "caution": when is None or when in UNRECALLABLE,
    }


def _report_when(mode, campaign, window, now):
    """The ``When`` of a report email's passed sends, or None for the start.

    As Family mail's, but a report still sends after the campaign's end, never
    waits for the Family links, and in a Testing draft waits for the start.
    """
    from parishkit.stewardship.campaigns.family_send_stop import stop_waits

    if mode == "testing" and now < campaign_values(window).start:
        return None
    return when_sent(
        mode=mode,
        state="active",
        ended=False,
        paused=campaign.delivery_paused,
        preparing=stop_waits(campaign.pk, mode),
        held=_sender_held(now, "report"),
    )


def report_past(reports, *, mode, campaign, window, now, named=True, resuming=False):
    """What a review says of report emails the change leaves owing an email.

    ``reports`` are ``(id, values)`` as the change leaves them, and ``window``
    the campaign's values after it. Every change of a report is a new
    revision, so a past send time that nothing settled is made up for at once,
    with one email a report (``report_email_ownership.owes_send``), unless the
    change leaves the report paused: then it waits for Resume (#3779). Returns
    None when none is owed, else ``past_sends``'s answer, with
    ``waits_for_resume`` when a paused report owes one. ``named`` is off in a
    review of one report, and ``resuming`` on for its Resume.
    """
    from parishkit.stewardship.campaigns.report_values import paused_since
    from parishkit.stewardship.reports.report_email_ownership import owes_send

    owed = [
        values
        for identifier, values in reports
        if owes_send(identifier, values, window, mode, now)
    ]
    if not owed:
        return None
    paused = [values for values in owed if paused_since(values) is not None]
    due = [values for values in owed if paused_since(values) is None]
    groups = []
    if due:
        groups.append((_report_when(mode, campaign, window, now), due))
    if paused:
        words = REPORT_PAUSED_TESTING if mode == "testing" else REPORT_PAUSED
        groups.append((words, paused))
    return {
        "notices": [
            report_notice(
                when,
                [values["name"] for values in group] if named else (),
                may_be_empty=any(values.get("content_required") for values in group),
                resuming=resuming,
            )
            for when, group in groups
        ],
        "sends": "now" if groups[0][0] in SENDS_NOW else "later",
        "waits_for_resume": bool(paused),
    }


def together(*answers):
    """One answer of several (``past_sends``, ``report_past``), or None."""
    found = [answer for answer in answers if answer]
    if not found:
        return None
    sends = {answer["sends"] for answer in found}
    return {
        "notices": [item for answer in found for item in answer["notices"]],
        "sends": next(name for name in ("now", "later", "never") if name in sends),
    }
