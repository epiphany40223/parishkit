"""What happened with one Family: the Timeline page's reads (#477, #1570).

``reports/families/<family>/`` (the Timeline page, ``timeline_views``)
answers "what happened with this Family?" for Administrators and Staff.
Both see a summary: whether the Family submitted and when, the last email
sent to it (a cancelled email was never sent, so it is skipped) and whether
that email reached the mail service, and its Family code with Open form, and
the full timeline, newest first unless the reader sorts it the other way
(the Administrator's choice): each Family email and its outcome, the
invitation skipped because the Family had already responded (in place of its
cancelled email), each sign-in, sign-out and session end, each form open,
getting past the first step and the furthest step reached, each submission
with its receipt outcome, and each review action taken on the Family's
answers (``timeline_reviews``). Staff got the summary only until the
Administrator's decision of 2026-10-19 (#1774); the reduced view remains
for any other role that may open the page (none today), and the records
only the timeline needs are not even read for it.

The reads are of one Family in one scope (``ResponseScope``). The page reads
Production only since #1570 (the Administrator removed its Testing view), as
does the timeline export; the scope stays a parameter so the reads keep one
shape with the response lists. Family emails, submissions, form opens and
the engagement record carry their mode (and a Testing epoch); a sign-in is a
``family_login`` audit event, which carries neither, so it is attributed to
the runtime mode in force at its instant (``RuntimeTransition``). A sign-out
or session end is kept exactly when the sign-in of its Family session is, so
a Production session that the switch to Testing ended still shows its end.

Every line carries a ``kind`` (``KINDS``), which the page's Kind filter
narrows by, with ``narrow`` also applying its From and Through bounds.

Everything here except the ``read_*`` functions is pure, so the summary and
the event order are unit tested without a database. The reads are small, run
inside the report's read guard and take no lock. The emails, baselines and
submissions are read through their ``family_id`` indexes and the skips
through the campaign's invitation schedules. Family session events are not
indexed by Family: they are read in one statement through the audit's
``(event_type, created_at)`` index, which scans the three event types and
keeps this Family's (a few thousand rows per campaign at launch scale).
"""

from dataclasses import dataclass, replace
from datetime import datetime
from uuid import UUID

from django.db import connection
from django.utils.translation import gettext_lazy as _

from parishkit.stewardship.audit.models import AuditEvent
from parishkit.stewardship.campaigns.configuration import REMINDER_WORKGROUP_NAME
from parishkit.stewardship.campaigns.credential_models import RehearsalEpoch
from parishkit.stewardship.campaigns.engagement_models import FamilyEngagement
from parishkit.stewardship.campaigns.runtime_models import RuntimeTransition
from parishkit.stewardship.jobs.delivery_metadata import OUTCOMES
from parishkit.stewardship.jobs.send_history import reminder_numbers
from parishkit.stewardship.jobs.stuck_mail import SHOWN_STATE_SQL
from parishkit.stewardship.responses.models import FamilyFormBaseline
from parishkit.stewardship.web.presentation import number
from parishkit.stewardship.web.review_worklist import LATE
from parishkit.stewardship.web.tables import Sorting

from .response_metrics import MODES
from .timeline_reviews import read_reviews

# The Family form's steps (``PRESENCE_SECTIONS``), as a reader names them.
STEPS = {
    "welcome": _("Welcome"),
    "own": _("Own page"),
    "census": _("Census"),
    "members": _("Family Members"),
    "ministry": _("Ministry stewardship"),
    "financial": _("Financial stewardship"),
    "closing": _("Closing page"),
    "additional": _("Additional information"),
    "review": _("Review"),
}
# The form's first step. The form page's script reports it as soon as the
# page loads, with no choice made, so reaching it is no portal action.
FIRST_STEP = next(iter(STEPS))
# The timeline is a shared Admin table with one sortable column, When:
# newest first by default (the Administrator's decision on #590), and the
# heading reverses it in place. Rows at the same instant sort by their
# ``Event.rank``, their place in the oldest-first order ``events`` builds,
# so newest first is exactly that order reversed: a line built first at an
# instant (an earlier session's end before the new sign-in, a sign-in
# before its sign-out) is listed below the other newest first and above it
# oldest first, and always reads as happening first. The request lines of one
# response share a rank, so they keep their order in both directions.
TIMELINE_SORTING = Sorting.by_column(
    {"when": lambda event: (event.at, event.rank)},
    default="-when",
    descending_first={"when"},
)
# Whether campaign email can reach the Family, by the campaign record's
# ``deliverability_reason`` (``source/families.py`` and the refusal trigger).
REACH = {
    "deliverable": _("Yes"),
    "no_eligible_email": _("No: no usable email address for a Family head"),
    "provider_suppressed": _("No: the mail service refused every address"),
    "ineligible": _("No: not in this campaign"),
    "population_pending": _("Not known yet: ParishSoft data is still loading"),
}
# The Kind filter's choices for a Family's timeline (#1570), in menu order;
# "all" shows every line. A person's timeline (a later slice) adds its own.
KINDS = {
    "all": _("All"),
    "form": _("Family form activity"),
    "emails": _("Emails"),
    "sessions": _("Sign-ins and sign-outs"),
    # What each response asked the parish to change (#2023): census
    # changes and Ministry joins and leaves (``timeline_reviews.ASKED``).
    "requests": _("Census and Ministry requests"),
    # Review actions on the Family's answers (#1774, ``timeline_reviews``).
    "reviews": _("Reviews"),
}
# The audit events of a Family session: its start and its two ends.
SESSION_EVENTS = ("family_login", "family_logout", "family_session_ended")

# The Family's invitation, reminder and chosen-Family test emails in the mode
# (a Testing email names its rehearsal epoch; Production ones none), each with
# its occurrence and the schedule it belongs to (an invitation or reminder's
# outbox identity is its occurrence), plus the receipts of the Family's
# submissions in the mode, found through the submissions (a receipt carries
# no epoch). Read by the outbox's and the submissions' family_id indexes. The
# state is the one the email reads as: Failed for one that nothing will send
# without a person (``stuck_mail``, #3734).
_EMAILS = f"""
SELECT m.id, m.purpose, {SHOWN_STATE_SQL.format(m="m")}, m.created_at,
    m.finished_at, o.definition_id, o.id
FROM stewardship_outbox_message m
LEFT JOIN stewardship_schedule_occurrence o
    ON o.id=m.semantic_key AND m.purpose IN ('initial','reminder')
WHERE m.family_id=%(family)s AND m.campaign_id=%(campaign)s
  AND m.mode=%(mail_mode)s AND m.purpose IN ('initial','reminder','family_test')
  AND m.rehearsal_epoch_id IS NOT DISTINCT FROM %(epoch)s
UNION ALL
SELECT m.id, m.purpose, {SHOWN_STATE_SQL.format(m="m")}, m.created_at,
    m.finished_at, NULL, NULL
FROM stewardship_submission s
JOIN stewardship_submission_receipt r ON r.submission_id=s.id
JOIN stewardship_outbox_message m ON m.id=r.outbox_id
WHERE s.family_id=%(family)s AND s.campaign_id=%(campaign)s
  AND s.mode=%(response_mode)s
  AND s.rehearsal_epoch_id IS NOT DISTINCT FROM %(epoch)s
"""
# The Family's submissions in the mode, oldest first, each with its receipt
# outcome: queued (the receipt email is among _EMAILS) or no deliverable
# recipient (no receipt was sent), whether Staff entered it (#529) and
# whether it came after the campaign's end (late, #2294: only Open form can
# submit then).
_SUBMISSIONS = """
SELECT s.id, s.submitted_at, r.disposition, r.outbox_id,
    s.entered_by_id IS NOT NULL, s.submitted_at>=cc.ends_at
FROM stewardship_submission s
JOIN stewardship_campaign c ON c.id=s.campaign_id
JOIN stewardship_campaign_configuration cc ON cc.id=c.active_configuration_id
LEFT JOIN stewardship_submission_receipt r ON r.submission_id=s.id
WHERE s.family_id=%(family)s AND s.campaign_id=%(campaign)s
  AND s.mode=%(response_mode)s
  AND s.rehearsal_epoch_id IS NOT DISTINCT FROM %(epoch)s
ORDER BY s.submitted_at, s.id
"""
# When a planned invitation to the Family was skipped because it had already
# responded, as the funnel counts it: the immutable occurrence transition,
# within the scope's lifetime (occurrences carry no epoch). Read through the
# campaign's invitation schedules, as the funnel's ``skipped`` is. The
# occurrence names the cancelled email the skip stands for.
_SKIPS = """
SELECT t.created_at, o.id
FROM stewardship_schedule_definition d
JOIN stewardship_schedule_occurrence o ON o.definition_id=d.id
JOIN stewardship_occurrence_transition t ON t.occurrence_id=o.id
WHERE d.campaign_id=%(campaign)s AND d.kind='initial'
  AND o.mode=%(mail_mode)s AND o.target=%(target)s
  AND t.after_state='skipped' AND t.reason='family_responded'
  AND (%(started)s::timestamptz IS NULL OR t.created_at>=%(started)s)
  AND (%(ended)s::timestamptz IS NULL OR t.created_at<%(ended)s)
ORDER BY t.created_at
"""
# When a planned reminder to the Family was skipped because the Family is in
# the campaign's Reminder WorkGroup (#861), read like ``_SKIPS``.
_WORKGROUP_SKIPS = """
SELECT t.created_at, o.id
FROM stewardship_schedule_definition d
JOIN stewardship_schedule_occurrence o ON o.definition_id=d.id
JOIN stewardship_occurrence_transition t ON t.occurrence_id=o.id
WHERE d.campaign_id=%(campaign)s AND d.kind='reminder'
  AND o.mode=%(mail_mode)s AND o.target=%(target)s
  AND t.after_state='skipped' AND t.reason='workgroup_excluded'
  AND (%(started)s::timestamptz IS NULL OR t.created_at>=%(started)s)
  AND (%(ended)s::timestamptz IS NULL OR t.created_at<%(ended)s)
ORDER BY t.created_at
"""
# When a planned invitation or reminder to the Family was skipped because an
# Administrator stopped its send (#531), read like ``_SKIPS``, with the
# schedule's kind.
_STOPPED_SKIPS = """
SELECT t.created_at, o.id, d.kind
FROM stewardship_schedule_definition d
JOIN stewardship_schedule_occurrence o ON o.definition_id=d.id
JOIN stewardship_occurrence_transition t ON t.occurrence_id=o.id
WHERE d.campaign_id=%(campaign)s
  AND o.mode=%(mail_mode)s AND o.target=%(target)s
  AND t.after_state='skipped' AND t.reason='send_stopped'
  AND (%(started)s::timestamptz IS NULL OR t.created_at>=%(started)s)
  AND (%(ended)s::timestamptz IS NULL OR t.created_at<%(ended)s)
ORDER BY t.created_at
"""


@dataclass(frozen=True)
class Email:
    """One email to the Family: what it was, how it ended, and when.

    ``name`` is its plain name (Invitation, Reminder N, Submission receipt,
    Test email with real Families). ``created_at`` is when it was planned and
    ``finished_at`` when it got its final outcome (None while it is still on
    its way). ``occurrence`` is an invitation or reminder's schedule
    occurrence (None for a receipt or a test email).
    """

    id: UUID
    purpose: str
    name: str
    state: str
    created_at: datetime
    finished_at: datetime | None = None
    occurrence: UUID | None = None

    @property
    def at(self):
        """When it last changed: its outcome, or when it was planned."""
        return self.finished_at or self.created_at

    @property
    def outcome(self):
        """Its outcome in plain words."""
        return OUTCOMES.get(self.state, _("Unknown status"))


# A submission's line, and the detail of one that Staff entered (#529). The
# Timeline's file counts those by these words (``timeline_documents``).
SUBMITTED = _("Submitted a response")
BY_STAFF = _("Entered by Staff")
DETAILS = "; "


@dataclass(frozen=True)
class Submitted:
    """One submission and its receipt.

    ``receipt`` is the receipt email when one was queued; ``no_receipt`` says
    the Family had no email address to send one to; ``by_staff`` that Staff
    entered it for the Family through Open form (#529). Who did is in the
    System logs, not here. ``late`` that it was submitted at or after the
    campaign's end, which only Open form can do (#2294).
    """

    id: UUID
    at: datetime
    receipt: Email | None = None
    no_receipt: bool = False
    by_staff: bool = False
    late: bool = False


@dataclass(frozen=True)
class Engagement:
    """The engagement record's values the full view shows.

    ``progress_at`` is when the Family got past the first step; ``furthest`` the
    furthest step reached (a ``STEPS`` key, or "") and ``furthest_at`` when;
    ``last_seen_at`` the latest instant the Family was seen on the form.
    """

    progress_at: datetime | None = None
    furthest: str = ""
    furthest_at: datetime | None = None
    last_seen_at: datetime | None = None

    @property
    def furthest_label(self):
        """The furthest step reached, in words, or "" when none was recorded."""
        return STEPS.get(self.furthest, "") if self.furthest else ""


@dataclass(frozen=True)
class Event:
    """One line of the timeline: when, what happened and any detail.

    ``message_id`` names the email a line is about, so the page can link its
    Mail message page. ``kind`` is its ``KINDS`` key (never "all"), for the
    page's Kind filter. ``rank`` is the line's place in the oldest-first
    order ``events`` returns, which ``TIMELINE_SORTING`` uses to order lines
    at the same instant, so both sort directions read the same way.
    ``portal`` marks a line that only the Family itself can cause on the
    parishioner portal, the candidates for the hub's Last portal action
    (``Timeline.last_action``). ``tag`` names the Family a line is about on
    a user's Timeline, where a Family member's Family lines join the user's
    own (#1867); a Family's own Timeline leaves it blank. ``family_duid`` is
    that Family's DUID, for the command line.
    """

    at: datetime
    what: str
    detail: str = ""
    message_id: UUID | None = None
    kind: str = "form"
    rank: int = 0
    portal: bool = False
    tag: str = ""
    family_duid: int | None = None

    @property
    def cell(self):
        """The detail as the page's table cell shows it (#2198).

        A pledge line's share methods are named by short label there, with the
        full label as tooltip (``timeline_reviews.Detail``); the PDF and
        ``pk-admin`` use ``detail``, which is in full labels. A line that
        names an Admin user (``actor_names.ActorSentence``) is its own cell:
        its ``before`` and ``after`` hold that markup (#2259) around the
        actor, which ``{% actor_sentence %}`` draws.
        """
        return getattr(self.detail, "html", None) or self.detail


@dataclass(frozen=True)
class Summary:
    """What both roles see: submitted or not and when, and the last email."""

    submissions: tuple
    last_email: Email | None

    @property
    def count(self):
        """How many times the Family submitted in this mode."""
        return len(self.submissions)

    @property
    def first_at(self):
        """When the Family first submitted, or None."""
        return self.submissions[0].at if self.submissions else None

    @property
    def last_at(self):
        """When the Family last submitted, or None."""
        return self.submissions[-1].at if self.submissions else None

    @property
    def by_staff(self):
        """How many of the submissions Staff entered for the Family (#529)."""
        return sum(1 for submission in self.submissions if submission.by_staff)

    @property
    def staff_text(self):
        """How the Submitted line ends (``staff_words``)."""
        return staff_words(self.by_staff, self.count)


def staff_words(by_staff, count):
    """The end of the Submitted line, on the page and in its file (#4329).

    "Entered by Staff" when Staff entered all ``count`` submissions, how many
    when only some, nothing when none.
    """
    if not by_staff:
        return ""
    if by_staff == count:
        return str(BY_STAFF)
    return _("%(number)s entered by Staff") % {"number": number(by_staff)}


def email_name(purpose, number=None):
    """An email's plain name; ``number`` is a reminder's (None: removed)."""
    if purpose == "initial":
        return _("Invitation")
    if purpose == "reminder":
        if number is None:
            return _("Reminder")
        return _("Reminder %(number)s") % {"number": number}
    if purpose == "receipt":
        return _("Submission receipt")
    return _("Test email with real Families")


def summary(emails, submissions):
    """The summary: the submissions as given and the last email sent.

    ``emails`` is any iterable of ``Email``; the last email is the one
    planned last (ties broken by id, so the choice is stable) among those not
    cancelled: a cancelled email was never sent (the decision of 2026-10-04
    names the "last email sent"). The timeline still lists it.
    """
    emails = sorted(
        (email for email in emails if email.state != "cancelled"),
        key=lambda email: (email.created_at, str(email.id)),
    )
    return Summary(tuple(submissions), emails[-1] if emails else None)


def mode_at(transitions, at, current):
    """The runtime mode (``production`` or ``testing``) in force at ``at``.

    ``transitions`` are ``(created_at, before_mode, after_mode)`` in time
    order; ``current`` is the mode now, used when there are none. Before
    the first transition the mode was that transition's ``before_mode``.
    A transition at the very instant of ``at`` counts as already made.
    """
    mode = transitions[0][1] if transitions else current
    for created_at, _before, after in transitions:
        if created_at > at:
            break
        mode = after
    return mode


def scope_sign_ins(instants, transitions, current, mode, lifetime):
    """The sign-ins of one mode: those made while the system was in ``mode``.

    ``lifetime`` is ``(started, ended)`` for a Testing epoch (``ended`` None
    while it is still active) or ``(None, None)`` for Production, which keeps
    every Production sign-in.
    """
    started, ended = lifetime
    return [
        at
        for at in instants
        if mode_at(transitions, at, current) == mode
        and (started is None or at >= started)
        and (ended is None or at < ended)
    ]


def events(
    emails,
    submissions,
    *,
    skips=(),
    sign_ins=(),
    forms=(),
    engagement=None,
    workgroup_skips=(),
    session_ends=(),
    reviews=(),
    requests=(),
    stopped_skips=(),
):
    """The full timeline: every line, oldest first.

    The page shows it newest first (``TIMELINE_SORTING``); this order is the
    tie order the shared table keeps for equal instants.

    Lines at the same instant keep the order they are built in (sign-in
    before form open before progress before submission), so a Family's own
    steps read in the order it took them. ``skips`` are ``(instant,
    occurrence)`` pairs; a skip's line replaces the cancelled email of the
    same occurrence, so one planned invitation is not listed twice.
    ``workgroup_skips`` are the same pairs for reminders skipped because the
    Family is in the campaign's Reminder WorkGroup (#861), and
    ``stopped_skips`` ``(instant, occurrence, kind)`` triples for
    invitations and reminders an Administrator's stop skipped (#531).

    ``sign_ins`` are instants, or ``(instant, by_staff)`` pairs: a sign-in
    Staff started through Open form (#795) reads "Staff opened the form",
    since no link was followed, and never names who did.

    ``session_ends`` are ``(instant, event_type)`` pairs, or ``(instant,
    event_type, by_staff)`` triples, ``family_logout`` (Sign out was chosen,
    or the form signed out by itself at the idle limit, #4242) or
    ``family_session_ended`` (the system ended the session); ``by_staff``
    says the session was one Staff opened through Open form, whose Sign out
    is not the Family's portal action. They are built after the Family's own
    steps, so a sign-in, a submission and the sign-out at one instant read
    in that order. The
    exception is a system end at the same instant as a sign-in: a new
    sign-in in the same browser ends the earlier session in its own
    transaction, so that end reads "Earlier session ended" and is built
    before the sign-in, so the page shows it as happening first in both
    sort directions (each line's ``rank`` is its place in this order),
    never as if the new session had ended.
    The audit links neither session to the other (the end's subject is the
    earlier session), so the match is by instant: the login path writes both
    events with one transaction's time, and other system ends run in other
    transactions.

    ``reviews`` are ``(instant, what, detail)`` review lines
    (``timeline_reviews.steps``), built last: a reviewer acts after the
    Family's step at the same instant, never before it. ``requests`` are
    the ``(instant, what, detail)`` request lines (#2023,
    ``timeline_reviews.requests``), built right after the submissions, so
    each reads just after the response that asked for it.
    """

    def sign_in(value):
        """One sign-in line, from an instant or an (instant, by_staff) pair."""
        at, by_staff = value if isinstance(value, tuple) else (value, False)
        if by_staff:
            return Event(
                at,
                _("Staff opened the form"),
                _("through Open form, signed in as the Family"),
                kind="sessions",
            )
        return Event(
            at,
            _("Signed in"),
            _("or a mail scanner checked the link"),
            kind="sessions",
        )

    def session_end(at, event_type, by_staff=False):
        """One sign-out or session-end line."""
        if event_type == "family_logout":
            return Event(at, _("Signed out"), kind="sessions", portal=not by_staff)
        return Event(
            at,
            _("Session ended"),
            _(
                "ended by the system, for example after a submission or when "
                "the campaign or mode changed"
            ),
            kind="sessions",
        )

    sign_in_at = {value[0] if isinstance(value, tuple) else value for value in sign_ins}
    # Every end as a triple: a pair is a session the Family opened itself.
    session_ends = [(*end, False)[:3] for end in session_ends]
    replaced = [
        (at, event_type)
        for at, event_type, _by_staff in session_ends
        if event_type == "family_session_ended" and at in sign_in_at
    ]
    lines = [
        Event(
            at,
            _("Earlier session ended"),
            _("replaced by a new sign-in"),
            kind="sessions",
        )
        for at, _event_type in replaced
    ]
    lines += [sign_in(value) for value in sign_ins]
    lines += [Event(at, _("Opened the form")) for at in forms]
    if engagement is not None and engagement.progress_at is not None:
        lines.append(
            Event(engagement.progress_at, _("Got past the first step"), portal=True)
        )
    if engagement is not None and engagement.furthest_at is not None:
        # Only a step past the first is the Family's action: the first is
        # reported when the form page loads (a script-running mail scanner
        # too), with nothing chosen.
        lines.append(
            Event(
                engagement.furthest_at,
                _("Reached the furthest step so far"),
                engagement.furthest_label,
                portal=engagement.furthest != FIRST_STEP,
            )
        )
    for submission in submissions:
        details = []
        if submission.by_staff:
            details.append(str(BY_STAFF))
        if submission.late:
            details.append(str(LATE))
        if submission.no_receipt:
            details.append(str(_("No receipt: no email address")))
        # A response Staff entered through Open form is not the Family's
        # own portal action.
        lines.append(
            Event(
                submission.at,
                SUBMITTED,
                DETAILS.join(details),
                portal=not submission.by_staff,
            )
        )
    lines += [Event(at, what, detail, kind="requests") for at, what, detail in requests]
    lines += [
        session_end(at, event_type, by_staff)
        for at, event_type, by_staff in session_ends
        if (at, event_type) not in replaced
    ]
    lines += [
        Event(at, _("Invitation not sent"), _("already responded"), kind="emails")
        for at, _occurrence in skips
    ]
    lines += [
        Event(
            at,
            _("Reminder not sent"),
            _("in the ParishSoft %(name)s") % {"name": _(REMINDER_WORKGROUP_NAME)},
            kind="emails",
        )
        for at, _occurrence in workgroup_skips
    ]
    lines += [
        Event(
            at,
            _("Invitation not sent") if kind == "initial" else _("Reminder not sent"),
            _("stopped by an Administrator"),
            kind="emails",
        )
        for at, _occurrence, kind in stopped_skips
    ]
    skipped = {occurrence for _at, occurrence in (*skips, *workgroup_skips)} | {
        occurrence for _at, occurrence, _kind in stopped_skips
    }
    lines += [
        Event(email.at, email.name, email.outcome, email.id, kind="emails")
        for email in emails
        if not (email.state == "cancelled" and email.occurrence in skipped)
    ]
    lines += [Event(at, what, detail, kind="reviews") for at, what, detail in reviews]
    return oldest_first(lines)


def oldest_first(lines):
    """``lines`` oldest first, each ranked by its place in that order.

    ``sorted`` is stable, so lines at one instant keep the order they were
    built in, and the rank lets the When sort reverse it exactly. One
    response's request lines happened together, not one after another: they
    share a rank, so both directions list its Members alike, heads of
    household first (#3259).
    """
    ranked = []
    for rank, line in enumerate(sorted(lines, key=lambda line: line.at)):
        last = ranked[-1] if ranked else None
        if last and (last.at, last.kind, line.kind) == (line.at, *["requests"] * 2):
            rank = last.rank
        ranked.append(replace(line, rank=rank))
    return tuple(ranked)


# Kinds All leaves out: a user's Pages viewed lines (#2006) are listed only
# while chosen, since a busy Administrator's page views would drown the
# rest. A Family's Timeline has none.
NOT_UNDER_ALL = frozenset({"views"})


def narrow(lines, kind="all", bounds=(None, None)):
    """The lines the page's filters keep: of ``kind`` and within ``bounds``.

    ``kind`` is a ``KINDS`` key ("all" keeps every kind but those of
    ``NOT_UNDER_ALL``); ``bounds`` is the
    From and Through days as a half-open UTC interval ``(start, end)``,
    either None when unset (``TimelineQuery.bounds``). The order is kept.
    """
    start, end = bounds
    return tuple(
        line
        for line in lines
        if (kind == line.kind or (kind == "all" and line.kind not in NOT_UNDER_ALL))
        and (start is None or line.at >= start)
        and (end is None or line.at < end)
    )


def scope_values(scope, family_id):
    """The statements' parameters for one Family in ``scope``."""
    return {
        "campaign": scope.campaign_id,
        "family": family_id,
        "target": f"family:{family_id}",
        "epoch": scope.rehearsal_epoch_id,
        "response_mode": MODES[scope.mode][0],
        "mail_mode": MODES[scope.mode][1],
    }


def read_emails(cursor, values):
    """The Family's emails in the scope, named; receipts keyed by outbox id."""
    cursor.execute(_EMAILS, values)
    found = cursor.fetchall()
    numbers = (
        reminder_numbers(cursor, values["campaign"])
        if any(row[1] == "reminder" for row in found)
        else {}
    )
    emails = []
    for message, purpose, state, created_at, finished, definition, occurrence in found:
        name = email_name(purpose, numbers.get(definition))
        emails.append(
            Email(message, purpose, name, state, created_at, finished, occurrence)
        )
    return emails


def read_submissions(cursor, values, emails):
    """The Family's submissions in the scope, oldest first, with their receipts."""
    by_id = {email.id: email for email in emails}
    cursor.execute(_SUBMISSIONS, values)
    return [
        Submitted(
            submission,
            at,
            by_id.get(outbox),
            disposition == "no_deliverable_recipient",
            by_staff,
            bool(late),
        )
        for submission, at, disposition, outbox, by_staff, late in cursor.fetchall()
    ]


def lifetime(scope):
    """``(started, ended)`` of a Testing scope's epoch; Production is unbounded."""
    if scope.rehearsal_epoch_id is None:
        return None, None
    epoch = RehearsalEpoch.objects.values("created_at", "invalidated_at").get(
        pk=scope.rehearsal_epoch_id
    )
    return epoch["created_at"], epoch["invalidated_at"]


def read_sessions(family_id, scope, current_mode, bounds):
    """The Family's sign-ins and session ends in the scope, oldest first.

    Returns ``(sign_ins, session_ends)``: sign-ins as ``(instant, by_staff)``
    and ends as ``(instant, event_type, by_staff)``, the ``events``
    arguments.
    ``by_staff`` says the sign-in's Family session was started by Staff
    through Open form; it is decided per session, so two sign-ins at the
    same instant are never confused. Sign-in audit events carry no mode, so
    each one is attributed to the runtime mode in force when it happened. A
    ``family_login`` event's subject is the new Family session, and so is a
    ``family_logout`` or ``family_session_ended`` event's; an end is kept
    exactly when its session's sign-in is, since the switch to Testing ends
    Production sessions at the instant that already counts as Testing. An
    Open form sign-in also records ``family_assisted_login`` with the same
    subject (#529). The session events are one read through the audit's
    ``(event_type, created_at)`` index, filtered by this Family, which is
    negligible at parish scale.
    """
    rows = list(
        AuditEvent.objects.filter(event_type__in=SESSION_EVENTS, actor_id=family_id)
        .order_by("created_at", "id")
        .values_list("created_at", "subject_id", "event_type")
    )
    logins = [(at, subject) for at, subject, kind in rows if kind == "family_login"]
    if not logins:
        return [], []
    transitions = list(
        RuntimeTransition.objects.order_by("created_at", "id").values_list(
            "created_at", "before_mode", "after_mode"
        )
    )
    kept = set(
        scope_sign_ins(
            [at for at, _subject in logins],
            transitions,
            current_mode,
            scope.mode,
            bounds,
        )
    )
    sessions = {subject for at, subject in logins if at in kept and subject}
    assisted = set(
        AuditEvent.objects.filter(
            event_type="family_assisted_login",
            subject_id__in=[subject for _at, subject in logins if subject],
        ).values_list("subject_id", flat=True)
    )
    sign_ins = [(at, subject in assisted) for at, subject in logins if at in kept]
    ends = [
        (at, kind, subject in assisted)
        for at, subject, kind in rows
        if kind != "family_login" and subject in sessions
    ]
    return sign_ins, ends


def read_engagement(family_id, scope):
    """The Family's engagement record in the scope, or None."""
    row = (
        FamilyEngagement.objects.filter(
            family_id=family_id,
            mode=MODES[scope.mode][0],
            rehearsal_epoch_id=scope.rehearsal_epoch_id,
        )
        .values("first_progress_at", "furthest_section", "furthest_at", "last_seen_at")
        .first()
    )
    if row is None:
        return None
    return Engagement(
        row["first_progress_at"],
        row["furthest_section"],
        row["furthest_at"],
        row["last_seen_at"],
    )


@dataclass(frozen=True)
class Timeline:
    """One Family's records in one scope: the summary, and the full view's extras.

    ``engagement`` is only kept for the full view. For the reduced
    view it stays None and ``events`` holds only the ``portal`` lines, which
    ``last_action`` needs, never the rest of the full timeline.
    """

    summary: Summary
    events: tuple = ()
    engagement: Engagement | None = None

    @property
    def last_action(self):
        """The Family's newest portal action (an ``Event``), or None.

        The hub's Last portal action (#1678): the newest line marked
        ``portal`` (a submission of the Family's own, a sign-out, or a form
        step), the latest built when two share an instant. Sign-ins and form
        opens never count: a mail scanner fetching the Family's personal
        link makes both exactly as the Family would. Both views read these
        lines: Staff see the Last portal action too (Administrator decision,
        2026-10-18), and since #1774 the full timeline as well.
        """
        return max(
            (line for line in self.events if line.portal),
            key=lambda line: (line.at, line.rank),
            default=None,
        )


def read_timeline(
    scope, family_id, *, full, current_mode="production", reviews=False, reader=None
):
    """Read one Family's records in ``scope``; ``full`` adds the timeline.

    Runs inside the report's read guard and read-only transaction. Both
    views read the emails and submissions the summary needs, and the
    sign-ins, session ends (``current_mode`` is the runtime mode now, for
    attributing them) and engagement record the Last portal action comes
    from. The reduced view keeps only the portal lines; the full view
    (Administrators and Staff) adds the skips and form opens and keeps every
    line, and with ``reviews`` the review lines too (``timeline_reviews``,
    read only while the hub's Timeline tab is chosen, and by the export),
    worded for ``reader``, the principal they are read for (only the Back to
    review notes depend on it, #1893).
    """
    values = scope_values(scope, family_id)
    bounds = lifetime(scope)
    with connection.cursor() as cursor:
        emails = read_emails(cursor, values)
        submissions = read_submissions(cursor, values, emails)
        if full:
            window = values | {"started": bounds[0], "ended": bounds[1]}
            cursor.execute(_SKIPS, window)
            skips = cursor.fetchall()
            cursor.execute(_WORKGROUP_SKIPS, window)
            workgroup_skips = cursor.fetchall()
            cursor.execute(_STOPPED_SKIPS, window)
            stopped_skips = cursor.fetchall()
    engagement = read_engagement(family_id, scope)
    sign_ins, ends = read_sessions(family_id, scope, current_mode, bounds)
    if not full:
        # A role that may open the page without seeing its timeline (none
        # since Staff got the full view, #1774) still gets the Last portal
        # action: build the lines from what the action can come from and
        # keep only the portal ones, so no email, sign-in or form open
        # reaches its page through ``events``.
        lines = events(
            emails,
            submissions,
            sign_ins=sign_ins,
            engagement=engagement,
            session_ends=ends,
        )
        return Timeline(
            summary(emails, submissions), tuple(line for line in lines if line.portal)
        )
    forms = FamilyFormBaseline.objects.filter(
        family_id=family_id,
        mode=values["response_mode"],
        rehearsal_epoch_id=scope.rehearsal_epoch_id,
    ).values_list("created_at", flat=True)
    review_lines, request_lines = read_reviews(values, reader) if reviews else ((), ())
    return Timeline(
        summary(emails, submissions),
        events(
            emails,
            submissions,
            skips=skips,
            sign_ins=sign_ins,
            # One form put onto the current one (#3371) has the same time twice.
            forms=sorted(set(forms)),
            engagement=engagement,
            workgroup_skips=workgroup_skips,
            session_ends=ends,
            reviews=review_lines,
            requests=request_lines,
            stopped_skips=stopped_skips,
        ),
        engagement,
    )
