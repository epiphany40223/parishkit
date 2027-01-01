"""The System health page's read model (ADM-13 PR 2, #530).

One read answers "is the system healthy, and what is running?" for the
Administrator-only System health page (admin-portal spec, "System health"):
the problems list and its six panels (why sends are waiting, mail sender,
ParishSoft refresh, backups, debug logging and version). It reads one
read-only snapshot, takes no lock (in particular not the work-order lock that
sending takes) and reads only small rows and indexed counts: the service
status records, open incidents, the refresh outcomes that Home already reads,
the newest backup and off-site copy, the waiting retries, the 24-hour send
count (through its definer function) and the applied migrations. It never
calls ParishSoft, Google or Slack.

``SystemHealth`` is the read model, which the page renders in words
(``pk-admin get system_health`` reads that page, #2780). The actions
(take a backup now, clear a halt, accept a large change, turn off debug
logging) come with ADM-13 PR 3 to PR 6, each with its own
service function here; Take a backup now (PR 3), Accept this change once
(PR 5b) and Turn off debug logging (PR 6b) have landed, and share
``_record_action_row``. Allow debug logging again (PR 6c), Testing's clear of the
debug-off switch, has its own (``allow_debug``), since it updates the switch
instead of recording a row.

Pure helpers (``group_processes``, ``find_problems``) take every input as an
argument, so they are unit tested without a database. So does the dashboard
(#1214): ``REGISTRY`` gives each problem kind its home tile and severity,
and ``dashboard`` turns a read into the overall status line and the seven
tiles the page shows.
"""

import logging
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta
from functools import cache
from time import time

from . import update_notes, update_policy, update_status
from .disk_space import LOW, NEARLY_FULL, DiskSpace
from .runtime_health import (
    FAMILY_LAG_MINUTES,
    FAMILY_SLOW_SECONDS,
    FAMILY_STEPS,
    FAMILY_WINDOW_MINUTES,
    RuntimeHealth,
    family_speed,
)
from .service_boundaries import ROTATING_TARGETS
from .service_status import NOT_RUNNING_SECONDS

# A process whose record is older than this is shown as not running.
NOT_RUNNING = timedelta(seconds=NOT_RUNNING_SECONDS)
# The services every deployment runs; one that never reported is a problem.
# The installers are shown when they report, but a deployment can run
# without a credential installer for a target, so their absence is not. The
# nine that are never started (#3901) are not shown at all (``_processes``).
CORE_SERVICES = ("web", "worker", "scheduler", "mail-dispatch")
# Those that work unseen: /status asks after them (``failing_services``). A web
# that answers it is running.
BACKGROUND_SERVICES = CORE_SERVICES[1:]
# A background process that started this often within this time, the last time
# less than NOT_RUNNING ago, keeps restarting: each start writes a new record
# before the process does any work, so its record alone always looks current.
# An update starts each once, an abandoned one twice.
RESTART_STARTS = 4
RESTART_WINDOW = timedelta(minutes=10)
# Display order of the services, matching the deployment's own list.
SERVICE_ORDER = (
    "web",
    "worker",
    "scheduler",
    "mail-dispatch",
    "config-installer",
    "credential-installer",
)
PROCESS_ORDER = ("main", "source", "mail")
# Open incidents the page names, by the panel that shows them. Every one of
# them is also a problem at the top of the page.
MAIL_INCIDENTS = (
    "mail_provider_unavailable",
    "mail_preparation_failed",
    "send_emails_failed",
)
SOURCE_INCIDENTS = (
    "source_destructive_change",
    "source_tenant_mismatch",
    "source_retention_failing",
)
BACKUP_INCIDENTS = ("backup_rpo_breach", "backup_offsite_failed", "backup_key_changed")
INCIDENTS = MAIL_INCIDENTS + SOURCE_INCIDENTS + BACKUP_INCIDENTS
# Read with the incidents above but not listed as a problem of its own (the
# refresh status already says it): a provider failure opened it, which tells
# a real outage from an organization mismatch (#1492).
PROVIDER_FAILURE_INCIDENT = "source_refresh_failed"
# Read with them too: its problem is listed only with its counts, which are
# read while it is open (``_families_lost``, #4052).
FAMILIES_LOST_INCIDENT = "families_lost"
# Likewise: by how much and until when is read while it is open
# (``_clock_set_back``, #4141).
CLOCK_INCIDENT = "clock_set_back"
# The operator runbooks the page links, in the public repository's guides.
RUNBOOKS = {
    "deployment": (
        "https://github.com/epiphany40223/parishkit/blob/main/docs/guides/"
        "stewardship-deployment-runbook.md"
    ),
    "backup_checking": (
        "https://github.com/epiphany40223/parishkit/blob/main/docs/guides/"
        "stewardship-backup-runbook.md#checking"
    ),
    "backup_schedule": (
        "https://github.com/epiphany40223/parishkit/blob/main/docs/guides/"
        "stewardship-backup-runbook.md#the-nightly-backup"
    ),
    "mail_outage": (
        "https://github.com/epiphany40223/parishkit/blob/main/docs/guides/"
        "stewardship-launch-runbooks.md#mail-provider-outage"
    ),
    "source_outage": (
        "https://github.com/epiphany40223/parishkit/blob/main/docs/guides/"
        "stewardship-launch-runbooks.md#parishsoft-outage"
    ),
}
# Family email purposes, whose waiting retries the page counts.
FAMILY_PURPOSES = ("initial", "reminder")

# The dashboard's tiles (admin-portal spec, "Health tiles", #1214), in their
# fixed page order. Mail comes first: it is what an Administrator watches
# during a send.
TILES = ("mail", "source", "backups", "debug", "source-form", "resave", "version")
# The two tiles read only when the page opens, never by the poll; the page
# passes their states to the status fragment (``?loaded=``).
LOADED_TILES = ("source-form", "resave")
# Each problem kind's home tile and severity: the spec's "Health problem
# registry". A not-running or not-reported problem has no single home; the
# page splits its subjects between Mail and Version and services
# (``tile_parts``). Its entry is the severity of the Version and services
# part; an installer that stopped is only a warning there.
REGISTRY = {
    "sender_halted": ("mail", "error"),
    "sender_outage": ("mail", "warning"),
    "mail_provider_unavailable": ("mail", "error"),
    # No scheduled mail goes out until somebody retries it (#3724).
    "mail_preparation_failed": ("mail", "error"),
    # A warning: it holds back no other Family's email (#3734).
    "send_emails_failed": ("mail", "warning"),
    # A CRITICAL entry: later emails still go to the refused address (#1201).
    "refusal_unrecorded": ("mail", "error"),
    # The server's disk (#3768), before the services that a full one stops.
    NEARLY_FULL: ("version", "error"),
    LOW: ("version", "warning"),
    # The server's clock was set back, so queued work and email wait (#4141).
    CLOCK_INCIDENT: ("version", "error"),
    "not_running": ("version", "error"),
    "not_reported": ("version", "error"),
    # A Family's submit ended in an internal error (#3317).
    "submit_failed": ("version", "error"),
    # A warning: alerts are also sent by email, which has problems of its
    # own (#3457).
    "slack_alert_failed": ("version", "warning"),
    # Opening the form or Submit takes long for most Families (#3802).
    "family_pages_slow": ("version", "warning"),
    "source_failing": ("source", "warning"),
    "source_failed": ("source", "warning"),
    "source_late": ("source", "warning"),
    "source_destructive_change": ("source", "error"),
    "source_tenant_mismatch": ("source", "error"),
    "source_retention_failing": ("source", "warning"),
    # An accepted refresh left many fewer Families in the campaign (#4052).
    "families_lost": ("source", "warning"),
    # An error while the campaign has Reminders still scheduled (#861),
    # which ``tile_parts`` decides from the problem's ``detail``.
    "workgroup_missing": ("source", "warning"),
    "backup_rpo_breach": ("backups", "error"),
    # A backup refused for want of an admitted key (#2548): its CRITICAL
    # entry is newer than the newest completed backup.
    "backup_key_unusable": ("backups", "error"),
    "backup_offsite_failed": ("backups", "warning"),
    "backup_key_changed": ("backups", "warning"),
    "backup_key_mismatch": ("backups", "warning"),
    # Home's alone: the System health page answers 503 instead while the
    # configured backup key cannot be read (``home_problems``).
    "backup_key_unchecked": ("backups", "warning"),
    "backup_request_failed": ("backups", "warning"),
    # In Production only (decision 5 of 2026-10-13).
    "offsite_missing": ("backups", "warning"),
    "debug_logging": ("debug", "warning"),
    "versions_differ": ("version", "error"),
    "schema_mismatch": ("version", "error"),
}
PROCESS_KINDS = frozenset({"not_running", "not_reported"})
INSTALLERS = frozenset({"config-installer", "credential-installer"})
# The CRITICAL banner event each problem kind accounts for (the spec's
# "Health problems on Home and in the banner"). The other CRITICAL events
# have no problem kind, so their banner groups keep only the System logs
# link; ``web_unhealthy`` is left out on purpose (while it is current the
# page cannot be shown at all).
BANNER_PROBLEMS = {
    "source_destructive_change": "source_destructive_change",
    "source_tenant_mismatch": "source_tenant_mismatch",
    # Event.SOURCE_INVALID; the spec calls it `source_invalid`.
    "source_refresh_invalid": "source_failed",
    "source_provider_failed": "source_failing",
    "source_credential_failed": "source_failing",
    "mail_provider_failed": "sender_halted",
    "retry_refusal_unrecorded": "refusal_unrecorded",
    "backup_key_unusable": "backup_key_unusable",
    "family_submit_failed": "submit_failed",
}
# Mapped events whose banner group links no tile. "Email sending failed"
# is also recorded for failures that halt nothing, so it should link the
# Mail tile only while a halt is current; the banner's one query cannot tell
# that, and reading the halt records (ADM-13 PR 4a) would add a query to
# every Admin page.
UNLINKED_EVENTS = frozenset({"mail_provider_failed"})
# Kinds that keep the System health page from opening: while the
# configured backup key cannot be read, the page answers 503. Home counts
# the other problems with a link to System health (#1673), so it shows
# these by their own sentence instead, with no link
# (system-health-home-line.html), and its count line then links nothing.
BLOCKS_PAGE = frozenset({"backup_key_unchecked"})
# The numbers in the words about the Family form's speed (#3802).
SPEED_WORDS = {
    "seconds": FAMILY_SLOW_SECONDS,
    "minutes": FAMILY_WINDOW_MINUTES,
    "lag": FAMILY_LAG_MINUTES,
}
# How bad each tile state is, for "worst of".
RANK = {"working": 0, "warning": 1, "error": 2}


def process_label(service, process, target=None):
    """A process's name in plain words, for the page.

    Mail dispatch runs two mail consumers by default; the page calls them
    mail sender 1 and 2. Without ``process`` it names the whole service.
    """
    from django.utils.translation import gettext as _

    if process is None:
        return {
            "web": _("Web portal"),
            "worker": _("Background worker"),
            "scheduler": _("Scheduler"),
            "mail-dispatch": _("Mail sender"),
        }.get(service, service)
    if service == "credential-installer":
        return _("Key installer (%(target)s)") % {"target": target}
    return {
        ("web", "main"): _("Web portal"),
        ("worker", "main"): _("Background worker"),
        ("worker", "source"): _("ParishSoft refresh worker"),
        ("scheduler", "main"): _("Scheduler"),
        ("mail-dispatch", "main"): _("Mail sender 1"),
        ("mail-dispatch", "mail"): _("Mail sender 2"),
        ("config-installer", "main"): _("Settings installer"),
    }.get((service, process), service)


def process_phrase(service, process, target=None, *, start=False):
    """A process's name as it reads inside a sentence, or at its start.

    Each form is written out whole for translators ("the web portal",
    "The web portal", "mail sender 1"), never derived by changing a label's
    case or adding an article in code, so names such as "ParishSoft" keep
    their spelling wherever they fall in a list.
    """
    from django.utils.translation import gettext as _

    if service == "credential-installer":
        form = (
            _("The key installer (%(target)s)")
            if start
            else _("the key installer (%(target)s)")
        )
        return form % {"target": target}
    phrases = {
        ("web", None): (_("The web portal"), _("the web portal")),
        ("worker", None): (_("The background worker"), _("the background worker")),
        ("scheduler", None): (_("The scheduler"), _("the scheduler")),
        ("mail-dispatch", None): (_("The mail sender"), _("the mail sender")),
        ("web", "main"): (_("The web portal"), _("the web portal")),
        ("worker", "main"): (_("The background worker"), _("the background worker")),
        ("worker", "source"): (
            _("The ParishSoft refresh worker"),
            _("the ParishSoft refresh worker"),
        ),
        ("scheduler", "main"): (_("The scheduler"), _("the scheduler")),
        ("mail-dispatch", "main"): (_("Mail sender 1"), _("mail sender 1")),
        ("mail-dispatch", "mail"): (_("Mail sender 2"), _("mail sender 2")),
        ("config-installer", "main"): (
            _("The settings installer"),
            _("the settings installer"),
        ),
    }
    pair = phrases.get((service, process))
    if pair is None:
        return service
    return pair[0] if start else pair[1]


@dataclass(frozen=True)
class ProcessLine:
    """One process the page lists: a (service, process, target) group's state.

    Every restart writes a new status row under a new identity, and the old
    row stays until housekeeping removes it a day later, so rows are grouped
    by (service, process, target) and the newest live row stands for the
    group. ``live`` counts the rows that reported within ``NOT_RUNNING``:
    several web worker processes share (web, main), so for web it is how
    many are running. ``debug_logging`` is true when any live row of the
    group has it in effect.

    Two limits of that rule, accepted because the record is for display:
    for up to ``NOT_RUNNING`` after the web service restarts, the replaced
    processes' rows still count as live, so ``live`` over-counts; and a
    group shows only its standing row's version, so different versions
    among live web processes during a rolling restart are not reported as
    ``versions_differ``.
    """

    service: str
    process: str
    target: str | None
    running: bool
    live: int
    version: str
    started_at: datetime
    reported_at: datetime
    debug_logging: bool
    sender_state: str | None = None
    sender_since: datetime | None = None
    sender_until: datetime | None = None

    @property
    def sender(self):
        """Whether this is a mail consumer, which reports a sender state."""
        return self.service == "mail-dispatch"

    @property
    def label(self):
        """The process's name in plain words."""
        return process_label(self.service, self.process, self.target)


@dataclass(frozen=True)
class Subject:
    """A process (or, without ``process``, a whole service) a problem is about."""

    service: str
    process: str | None = None
    target: str | None = None

    @property
    def label(self):
        """Its name in plain words."""
        return process_label(self.service, self.process, self.target)


def _names(subjects, *, start):
    """The subjects' names as one phrase for a sentence.

    "The web portal, the scheduler and mail sender 1" when the sentence
    begins with them (``start``), "the web portal, the scheduler and mail
    sender 1" in its middle; each name is its own translated phrase
    (``process_phrase``). The mail-dispatch service runs exactly two mail
    senders (main and mail), so when both are named they read "both mail
    senders"; with a third consumer this would need another phrase.
    """
    from django.utils.text import get_text_list
    from django.utils.translation import gettext as _

    senders = [subject for subject in subjects if subject.service == "mail-dispatch"]
    both = len(senders) == 2 and all(subject.process for subject in senders)
    phrases, said = [], False
    for subject in subjects:
        first = start and not phrases
        if both and subject in senders:
            if not said:
                phrases.append(
                    _("Both mail senders") if first else _("both mail senders")
                )
                said = True
            continue
        phrases.append(
            process_phrase(
                subject.service, subject.process, subject.target, start=first
            )
        )
    return get_text_list(phrases, _("and"))


@dataclass(frozen=True)
class Problem:
    """One current problem: its stable kind, and what it names.

    ``subjects`` are the processes (or services) it is about; a condition
    that affects several of them at once (debug logging, a stopped or
    silent service, a halted mail sender) is one problem naming them all,
    so it is listed and announced once (#686). ``at`` is the time the
    sentence states (when it began, or until when). ``count`` and
    ``message_id`` belong to ``refusal_unrecorded`` (#1201): how many
    addresses were not set aside, and the newest entry's email, which the
    sentence links. ``submit_failed`` (#3317) counts Families, and names the
    newest one by ``family_duid`` and, for its link, ``family_id``; ``kept``
    says that only its Ministry changes were lost (#3307), and ``also_kept``
    that an earlier response was kept without them too.
    ``detail`` is a stored enumeration value some kinds need: a failed
    backup request's page status (``request_status``), or
    "reminders_scheduled" for an unknown No-reminders WorkGroup while the
    campaign still has Reminders to send, the newest failed submit's
    mode, "key_refused" or "invalid_data" when ParishSoft refused the key or
    sent data the site can't use rather than gave no answer
    (``source_failing``, ``SourceFault``), "refused" for a full refresh refused
    because some counts fell too far (``source_failed``, #4451, on System health
    only), or, for an unavailable email provider, why
    nothing is tried by itself: "halted" while a mail sender is halted, or
    "stopped" while none is running (#3765). ``workgroup`` is that
    WorkGroup's name, as an Administrator typed it, so it is never part of
    the document.``organization`` is the loaded ParishSoft organization, named
    "Name (ID)" (#1554), which a refused organization's
    (``source_tenant_mismatch``) words name. ``task_id`` is the failed
    Slack alert's task (``slack_alert_failed``, #3457), which its sentence
    links. For ``family_pages_slow`` (#3802) ``detail`` is the slow step,
    "form" or "submit", or "both". ``disk`` is the ``DiskSpace`` whose
    figures the disk's two sentences state (#3768). ``lost`` is the
    ``FamiliesLost`` whose counts ``families_lost``'s sentence states (#4052),
    and ``clock`` the ``ClockSetBack`` of ``clock_set_back``'s (#4141).
    """

    kind: str
    subjects: tuple = ()
    at: datetime | None = None
    count: int = 0
    message_id: str | None = None
    detail: str | None = None
    workgroup: str | None = None
    organization: str | None = None
    family_duid: int | None = None
    family_id: str | None = None
    kept: bool = False
    also_kept: bool = False
    task_id: str | None = None
    disk: DiskSpace | None = None
    lost: object = None
    clock: object = None

    @property
    def names(self):
        """The subjects' names, for a sentence that begins with them."""
        return _names(self.subjects, start=True)

    @property
    def names_inline(self):
        """The subjects' names, for the middle of a sentence."""
        return _names(self.subjects, start=False)

    @property
    def several(self):
        """Whether the problem is about more than one process."""
        return len(self.subjects) > 1

    @property
    def severity(self):
        """The registry's severity: the worst of the parts the page shows."""
        return max(
            (severity for _, severity, _ in tile_parts(self)), key=RANK.__getitem__
        )

    @property
    def tiles(self):
        """The tiles that show this problem, in page order."""
        return tuple(tile for tile, _, _ in tile_parts(self))

    @property
    def runbooks(self):
        """The operator runbooks a sentence links, on the page and Home alike."""
        return RUNBOOKS

    @property
    def speed_words(self):
        """The numbers that ``family_pages_slow``'s sentence says."""
        return SPEED_WORDS

    @property
    def summary(self):
        """A few plain words naming the problem, for a tile and the announcement."""
        from django.utils.translation import gettext as _

        words = {
            "sender_halted": _("%(name)s halted"),
            "sender_outage": _("%(name)s paused after an outage"),
            "mail_provider_unavailable": _("email sending failed"),
            "mail_preparation_failed": _("preparing mail failed"),
            "send_emails_failed": _("email failed before it was sent"),
            NEARLY_FULL: _("The server's disk is nearly full"),
            LOW: _("The server's disk is filling up"),
            CLOCK_INCIDENT: _("The server's clock was set back"),
            "not_running": _("%(name)s not running"),
            "not_reported": _("%(name)s not reporting"),
            "source_failing": _("ParishSoft refresh did not finish"),
            "source_failed": _("ParishSoft refresh failed"),
            "source_late": _("ParishSoft refresh late"),
            "source_destructive_change": _(
                "ParishSoft refresh refused: too large a change"
            ),
            "source_tenant_mismatch": _("ParishSoft organization does not match"),
            "source_retention_failing": _("old ParishSoft copies kept"),
            "families_lost": _("fewer Families in the campaign"),
            "backup_rpo_breach": _("backup overdue"),
            # The critical-problems banner's words too (#2548).
            "backup_key_unusable": _("Backup refused: no usable backup encryption key"),
            "backup_offsite_failed": _("off-site copy failed"),
            "backup_key_changed": _("backup key changed"),
            "backup_key_mismatch": _("last backup sealed to a different key"),
            "backup_key_unchecked": _("backup key could not be checked"),
            "backup_request_failed": _("requested backup did not complete"),
            "offsite_missing": _("off-site copies not set up"),
            "debug_logging": _("debug logging on in %(name)s"),
            "refusal_unrecorded": _("refused address not set aside"),
            # The critical-problems banner's words too (#3317).
            "submit_failed": _("A Family's response was not saved in full"),
            "slack_alert_failed": _("Slack alert failed"),
            "family_pages_slow": _("The Family form is slow"),
            "versions_differ": _("versions differ"),
            "schema_mismatch": _("database does not match"),
        }.get(self.kind, self.kind)
        if self.kind == "source_tenant_mismatch" and self.organization:
            # The banner keeps the shared words above, which name no
            # organization; the tile names it (#1554).
            return _("The ParishSoft key does not reach %(organization)s") % {
                "organization": self.organization
            }
        if self.kind == "workgroup_missing":
            from .campaigns.configuration import REMINDER_WORKGROUP_NAME

            return _("%(workgroup)s not found in ParishSoft") % {
                "workgroup": _(REMINDER_WORKGROUP_NAME)
            }
        if self.kind == "source_failing" and self.detail == "key_refused":
            # The banner's words for a key fault (#3765): ParishSoft was
            # reached, and waiting for it would not help.
            return _("ParishSoft API key was refused")
        if self.kind == "source_failing" and self.detail == "invalid_data":
            # ParishSoft was reached here too (#4438).
            return _("ParishSoft sent data this site can't use")
        if "%(name)s" not in words:
            return words
        name = self.names if words.startswith("%(name)s") else self.names_inline
        return words % {"name": name}


def _sender_shown(line):
    """What a mail consumer's panel line shows, so equal lines can be one.

    A running consumer shows its state and the one time that state names
    (when a halt began; until when an outage pause or Gmail's limit holds).
    A stopped one shows when it last reported, and is always its own line,
    so its key names it.
    """
    if not line.running:
        return (False, line.process)
    when = {
        "halted": line.sender_since,
        "outage_paused": line.sender_until,
        "gmail_held": line.sender_until,
    }.get(line.sender_state)
    return (True, line.sender_state, when)


@dataclass(frozen=True)
class SenderGroup:
    """One line of the Mail tile: a mail consumer, or both when they agree.

    The mail sender panel gives each consumer its own line only when the
    two differ (admin-portal spec, "Mail sender panel"); two consumers in
    the same state read as one "Both mail senders" line, and "Why sends are
    waiting" names their reason once.
    """

    lines: tuple

    @property
    def line(self):
        """The line whose state the group shows (they all show the same)."""
        return self.lines[0]

    @property
    def label(self):
        """The group's name at the start of its line."""
        from django.utils.translation import gettext as _

        return _("Both mail senders") if len(self.lines) > 1 else self.line.label

    @property
    def key(self):
        """The consumers' process names ("main", or "main-mail" for both),
        for the line's data attribute and its toggletips' ids."""
        return "-".join(line.process for line in self.lines)


@dataclass(frozen=True)
class MailSummary:
    """What the Mail tile's Working summary names (``SystemHealth.mail_summary``).

    ``kind`` is one of ``MAIL_SUMMARIES``; ``at`` is the time it states
    (since when mail is paused, until when a limit holds), and ``count`` the
    emails waiting to retry, or only to be cancelled.
    """

    kind: str
    at: datetime | None = None
    count: int = 0


# The Mail tile's Working summaries, in the order the first that holds is
# named (admin-portal spec, "Why sends are waiting"): a deliberate wait
# says why nothing is sent before Sending does, an Administrator's pause
# first because it holds everything else back. A stopped scheduler comes next:
# nothing goes on at the time a limit names without it. A stopped worker holds
# back no prepared email, so a limit's time still holds (#4494).
MAIL_SUMMARIES = (
    "paused",
    "scheduler",
    "daily_limit",
    "gmail_held",
    "worker",
    "links_missing",
    "preparation_failed",
    "planning_held",
    "retry",
    "cancel",
    "sending",
    "idle",
)


@dataclass(frozen=True)
class SourceSummary:
    """What the ParishSoft refresh tile's Working summary names
    (``SystemHealth.source_summary``).

    ``kind`` is one of ``SOURCE_SUMMARIES``; ``at`` is the time it states
    (until when a send holds refreshes, or what "data as of" is, for the
    ``data`` and ``go_live`` kinds), and ``connection`` the refresh status's
    ``Connection`` (or None) for the ``data`` kind.
    """

    kind: str
    at: datetime | None = None
    connection: object = None


# The ParishSoft refresh tile's Working summaries, in the order the first
# that holds is named (admin-portal spec, "ParishSoft refresh panel"): a
# refusal the Administrator already accepted is what the tile is waiting
# on, a held refresh catching up once its send ended (its resume time
# passed, so it is not named), then a hold during a send says why the data
# is not moving, and a running refresh says it is about to; then a go-live's
# hold (#3793), after a running refresh because the go-live's own refresh
# runs during it, and with the data's age, which confirms that it finished;
# otherwise the data's age and the connection. Neither of the send's two is
# named while a go-live holds the refresh as well: it waits for the go-live.
SOURCE_SUMMARIES = (
    "accepted",
    "catching_up",
    "held",
    "running",
    "go_live",
    "data",
    "none",
)


@dataclass(frozen=True)
class BackupSummary:
    """What the Backups tile's Working summary names
    (``SystemHealth.backup_summary``).

    ``kind`` is one of ``BACKUP_SUMMARIES``; ``at`` is the time it states
    (when a live request was made, or when the newest backup finished), and
    ``offsite`` the off-site part of the ``backup`` kind: ``copied`` (with
    ``offsite_at``), ``not_yet`` (set up, no copy made yet) or
    ``not_set_up``.
    """

    kind: str
    at: datetime | None = None
    offsite: str | None = None
    offsite_at: datetime | None = None


# The Backups tile's Working summaries, in the order the first that holds
# is named (admin-portal spec, "Backups panel"): a live request is what the
# Administrator is waiting on, and a running one outranks one held or still
# waiting; otherwise the newest backup's age with its off-site copy.
BACKUP_SUMMARIES = ("running", "held", "waiting", "backup", "none")


@dataclass(frozen=True)
class DebugSummary:
    """What the Debug logging tile's Working summary names
    (``SystemHealth.debug_summary``): ``kind`` is one of
    ``DEBUG_SUMMARIES``, ``at`` when the debug-off switch was set, and
    ``count`` the services with debug logging in effect."""

    kind: str
    at: datetime | None = None
    count: int = 0


# The Debug logging tile's Working summaries, in the order the first that
# holds is named (admin-portal spec, "Debug logging panel"): a set switch
# says debug logging was turned off from the page, then Testing's deliberate
# debug logging, then Off.
DEBUG_SUMMARIES = ("switch", "testing", "off")


@dataclass(frozen=True)
class VersionSummary:
    """What the Version and services tile's Working summary names
    (``SystemHealth.version_summary``): ``kind`` is one of
    ``VERSION_SUMMARIES``, ``version`` the one version every running service
    reports, and ``mode`` the deployment mode."""

    kind: str
    version: str | None = None
    mode: str | None = None


# The Version and services tile's Working summaries, in the order the first
# that holds is named (admin-portal spec, "Version panel"): the one version
# with the mode, else that no service has reported one. A stopped core
# service or different versions are errors, so they never reach it.
VERSION_SUMMARIES = ("version", "none")


@dataclass(frozen=True)
class LoadedSummary:
    """A page-load tile's summary and state (``source_form_tile`` and
    ``resave_tile``), chosen in one place so the words and the state agree.

    ``kind`` is one of the tile's summaries (``SOURCE_FORM_SUMMARIES`` or
    ``RESAVE_SUMMARIES``), ``state`` the tile's state, ``count`` the number
    the words state, and ``more`` how many other items to re-save follow
    the blocked ones ("and 2 more").
    """

    kind: str
    state: str = "working"
    count: int = 0
    more: int = 0


# Families the form cannot open's summaries, in the order the first that
# holds is named: a check that could not run and Families listed are
# warnings; then the Working reasons the list has nothing to show.
SOURCE_FORM_SUMMARIES = ("unchecked", "families", "no_data", "no_campaign", "none")
# Pages and emails to re-save's summaries, likewise: a blocked email (an
# error) outranks items only recommended for re-saving (a warning).
RESAVE_SUMMARIES = ("unchecked", "blocked", "recommended", "no_campaign", "none")


@dataclass(frozen=True)
class DropCount:
    """One count a refused ParishSoft load was checked on."""

    measure: str
    before: int | None
    after: int
    limit_percent: int
    failed: bool

    @property
    def fell_percent(self):
        """The share the count fell by, in whole percent rounded up (so a
        count that fell by more than the limit never reads as the limit
        itself), or None when it did not fall or had no before value."""
        if not self.before or self.after >= self.before:
            return None
        return -(-(self.before - self.after) * 100 // self.before)

    @property
    def label(self):
        """What the count counts, in plain words."""
        from django.utils.translation import gettext as _

        return {
            "family": _("Families"),
            "member": _("Members"),
            "ministry": _("Ministries"),
            "roster": _("Ministry roster entries"),
            "fund": _("Funds"),
            "portal_eligible_families": _("Campaign Families"),
            "email_eligible_families": _("Families with an email address"),
            "active_head_families": _("Families with an active head of household"),
            "valid_email_contacts": _("Valid email addresses"),
        }.get(self.measure, self.measure)


def tile_parts(problem, processes=()):
    """The ``(tile, severity, problem)`` parts the page shows ``problem`` as.

    One part, from the registry, for most kinds. A not-running or
    not-reported problem names several services at once (#686); the page
    splits it by subject, so the mail senders' part shows in the Mail tile
    and the rest in Version and services, each part naming only its own
    subjects. A stopped mail sender is an error; in Version and services a
    part that names only installers is a warning, any other an error. Home
    and the command keep the one grouped problem.

    ``processes`` are the page's ``ProcessLine`` values: a split not-running
    part's time is then its own subjects' most recent report rather than the
    whole group's. Without them the group's time stays.
    """
    tile, severity = REGISTRY[problem.kind]
    if problem.kind == "workgroup_missing" and problem.detail == "reminders_scheduled":
        # Families who should be skipped would get the next Reminder (#861).
        severity = "error"
    if problem.kind not in PROCESS_KINDS:
        return ((tile, severity, problem),)
    mail = tuple(s for s in problem.subjects if s.service == "mail-dispatch")
    rest = tuple(s for s in problem.subjects if s.service != "mail-dispatch")
    split = bool(mail and rest)
    parts = []
    for tile, subjects in (("mail", mail), ("version", rest)):
        if not subjects:
            continue
        if tile == "version" and all(s.service in INSTALLERS for s in subjects):
            severity = "warning"
        else:
            severity = "error"
        at = problem.at
        if split and problem.kind == "not_running":
            times = [
                line.reported_at
                for line in processes
                if Subject(line.service, line.process, line.target) in subjects
            ]
            at = max(times, default=at)
        parts.append((tile, severity, replace(problem, subjects=subjects, at=at)))
    return tuple(parts)


def _order(line):
    """Sort processes in the deployment's service and process order."""
    return (
        SERVICE_ORDER.index(line.service),
        PROCESS_ORDER.index(line.process),
        line.target or "",
    )


def group_processes(rows, now):
    """Group status rows into ``ProcessLine`` values, one per process.

    ``rows`` are mappings with the ``stewardship_service_status`` columns.
    In each (service, process, target) group the newest-started live row
    stands for it; with no live row the newest-started row does, shown as
    not running. An older row whose process was replaced by a restart is
    therefore never shown as not running.
    """
    groups = {}
    for row in rows:
        key = (row["service"], row["process"], row["target"])
        groups.setdefault(key, []).append(row)
    lines = []
    for (service, process, target), members in groups.items():
        live = [row for row in members if now - row["reported_at"] <= NOT_RUNNING]
        current = max(live or members, key=lambda row: row["started_at"])
        lines.append(
            ProcessLine(
                service=service,
                process=process,
                target=target,
                running=bool(live),
                live=len(live),
                version=current["application_version"],
                started_at=current["started_at"],
                reported_at=current["reported_at"],
                debug_logging=any(row["debug_logging"] for row in live or [current]),
                sender_state=current["sender_state"],
                sender_since=current["sender_since"],
                sender_until=current["sender_until"],
            )
        )
    return tuple(sorted(lines, key=_order))


def _grouped(kind, lines, at=None):
    """One problem about every line in ``lines``, or none when there are none.

    ``at`` picks the time the sentence states from the lines' times.
    """
    if not lines:
        return []
    subjects = tuple(Subject(line.service, line.process, line.target) for line in lines)
    return [Problem(kind, subjects, at(lines) if at else None)]


def find_problems(
    *,
    mode,
    processes,
    missing,
    schema_current,
    incidents,
    refresh,
    backup_at,
    unrecorded=None,
    workgroup_missing=None,
    reminders_scheduled=False,
    backup_key="matches",
    backup_request=None,
    offsite_set_up=True,
    organization=None,
    key_unusable_at=None,
    submit_failures=None,
    slack_failure=None,
    source_fault=None,
    speed=None,
    disk=None,
    backup_bytes=None,
    families_lost=None,
    clock_set_back=None,
):
    """Every current problem, in the order the page lists them.

    Mail first (what an Administrator watches during a send), then the
    services, ParishSoft, backups, debug logging and the version, the order
    of the panels. ``refresh`` is a ``FullRefreshStatus`` (or None),
    ``incidents`` maps each open incident kind to when it began, and
    ``backup_at`` is when the newest backup finished. ``unrecorded`` is
    ``HealthFacts.unrecorded``: the address follow-up refusals that could
    not be set aside and are not yet acknowledged (#1201). A pause an
    Administrator chose, Gmail's own limit and the daily limit are reasons
    sends wait, shown in their panel, not problems.

    The rest are ``shared_inputs``'s answers. ``workgroup_missing`` is the
    campaign's No-reminders WorkGroup name when ParishSoft has none by it
    (#861), and ``reminders_scheduled`` whether the campaign still has a
    Reminder to send, which makes that an error. ``backup_key`` is
    "matches", "mismatch" (``key_mismatch``) or "unchecked" (Home only).
    ``backup_request`` is the newest Take a backup now request's
    ``BackupRequestStatus`` (or None), and ``offsite_set_up`` whether
    off-site copies are set up, which only Production needs.
    ``organization`` names the loaded ParishSoft organization (#1554) for
    a refused organization's problem, None when none is open.
    ``key_unusable_at`` is when a backup was last refused for want of a
    usable key (#2548), while that is newer than the newest backup, else
    None. ``submit_failures`` is ``HealthFacts.submit_failures``: the
    Families whose submit failed and has not been settled (#3317).
    ``slack_failure`` is ``HealthFacts.slack_failure``: the newest Slack
    alert while it failed and nothing has settled that (#3457), else None.
    ``source_fault`` is ``HealthFacts.source_fault``: that ParishSoft refused
    the key (#3765) or sent data the site can't use (#4438), while that is the
    newest refresh failure, else None.
    ``speed`` is ``family_speed``'s answer (#3802), None when it is not known,
    which is no problem. ``disk`` is the server's ``DiskSpace`` (#3768), None or
    without figures when it could not be read, which is no problem either, and
    ``backup_bytes`` the newest backup's size, which an update needs room for.
    ``families_lost`` is the ``FamiliesLost`` while its incident is open (#4052),
    and ``clock_set_back`` likewise the ``ClockSetBack`` (#4141).
    """
    running = [line for line in processes if line.running]
    senders = [line for line in running if line.sender]
    # A halt is stated from when the first sender halted; an outage pause
    # until the last sender tries again.
    problems = _grouped(
        "sender_halted",
        [line for line in senders if line.sender_state == "halted"],
        lambda lines: min(
            (line.sender_since for line in lines if line.sender_since),
            default=None,
        ),
    )
    problems += _grouped(
        "sender_outage",
        [line for line in senders if line.sender_state == "outage_paused"],
        lambda lines: max(
            (line.sender_until for line in lines if line.sender_until),
            default=None,
        ),
    )
    # A halted sender tries nothing by itself, nor does one that is not
    # running, so the provider's sentence must not say that it does (#3765).
    # ``senders`` holds only the running ones.
    halted = any(problem.kind == "sender_halted" for problem in problems)
    untried = "halted" if halted else None if senders else "stopped"
    problems.extend(
        Problem(
            kind,
            at=incidents[kind],
            detail=untried if kind == "mail_provider_unavailable" else None,
        )
        for kind in MAIL_INCIDENTS
        if kind in incidents
    )
    if unrecorded is not None and unrecorded.count:
        problems.append(
            Problem(
                "refusal_unrecorded",
                at=unrecorded.since,
                count=unrecorded.count,
                message_id=unrecorded.message_id,
            )
        )
    # Before the stopped processes: a full disk may be why they stopped.
    disk_kind = None if disk is None else disk.state(backup_bytes)
    if disk_kind is not None:
        problems.append(Problem(disk_kind, disk=disk))
    if clock_set_back is not None:
        problems.append(
            Problem(CLOCK_INCIDENT, at=clock_set_back.until, clock=clock_set_back)
        )
    # Stopped processes are stated from the most recent report among them.
    problems += _grouped(
        "not_running",
        [line for line in processes if not line.running],
        lambda lines: max(line.reported_at for line in lines),
    )
    if missing:
        problems.append(
            Problem("not_reported", tuple(Subject(service) for service in missing))
        )
    if submit_failures is not None and submit_failures.count:
        problems.append(
            Problem(
                "submit_failed",
                at=submit_failures.since,
                count=submit_failures.count,
                detail=submit_failures.mode,
                family_duid=submit_failures.family_duid,
                family_id=submit_failures.family_id,
                kept=submit_failures.kept,
                also_kept=submit_failures.also_kept,
            )
        )
    if slack_failure is not None:
        problems.append(
            Problem(
                "slack_alert_failed",
                at=slack_failure.at,
                task_id=slack_failure.task_id,
            )
        )
    slow = [step.step for step in speed or () if step.mostly_slow]
    if slow:
        detail = slow[0] if len(slow) == 1 else "both"
        problems.append(Problem("family_pages_slow", detail=detail))
    if refresh is not None:
        connection = refresh.connection
        # A refresh refused because the key sees another organization did
        # reach ParishSoft: the mismatch says so itself, and "may not be
        # answering" would send the Administrator after a network fault (#1492).
        # A mismatch alone opens no provider-failure incident, so a real
        # outage after the key is fixed (that incident opens, the mismatch
        # one waits for the next good refresh) is still said.
        # A refused large change needs no such rule: it is an answer to the
        # connection itself (data_age.FACTS_SQL, #4152).
        unreachable = (
            "source_tenant_mismatch" not in incidents
            or PROVIDER_FAILURE_INCIDENT in incidents
        )
        if connection is not None and connection.state == "failing" and unreachable:
            # A refused key is an answer (#3765), and so is data the site can't
            # use (#4438). An entry from before the failures now shown (a success
            # came between) says nothing of them.
            if source_fault is not None and source_fault.at >= connection.at:
                problems.append(
                    Problem(
                        "source_failing",
                        at=source_fault.at,
                        detail=source_fault.detail,
                    )
                )
            else:
                problems.append(Problem("source_failing", at=connection.at))
        elif refresh.failed_at is not None:
            refused = "refused" if refresh.failed_refused else None
            problems.append(
                Problem("source_failed", at=refresh.failed_at, detail=refused)
            )
        if refresh.out_of_date and not refresh.held_for_send:
            problems.append(Problem("source_late", at=refresh.overdue_at))
    problems.extend(
        Problem(
            kind,
            at=incidents[kind],
            organization=organization if kind == "source_tenant_mismatch" else None,
        )
        for kind in SOURCE_INCIDENTS
        if kind in incidents
    )
    if families_lost is not None:
        problems.append(
            Problem("families_lost", at=families_lost.since, lost=families_lost)
        )
    if workgroup_missing is not None:
        problems.append(
            Problem(
                "workgroup_missing",
                workgroup=workgroup_missing,
                detail="reminders_scheduled" if reminders_scheduled else None,
            )
        )
    for kind in BACKUP_INCIDENTS:
        # One cause, one warning: a newest backup sealed to another key than
        # the configured one also explains the changed-key incident, so only
        # the mismatch is listed while both hold.
        if kind in incidents and not (
            kind == "backup_key_changed" and backup_key == "mismatch"
        ):
            # The overdue backup's sentence states when the newest one finished.
            at = backup_at if kind == "backup_rpo_breach" else incidents[kind]
            problems.append(Problem(kind, at=at))
        if kind == "backup_rpo_breach" and key_unusable_at is not None:
            # Right after the overdue backup, in the registry's order.
            problems.append(Problem("backup_key_unusable", at=key_unusable_at))
    if backup_key != "matches":
        problems.append(Problem(f"backup_key_{backup_key}"))
    if _request_failed(backup_request, backup_at):
        problems.append(
            Problem(
                "backup_request_failed",
                at=backup_request.created_at,
                detail=backup_request.status,
            )
        )
    if mode == "production" and not offsite_set_up:
        problems.append(Problem("offsite_missing"))
    if mode == "production":
        problems += _grouped(
            "debug_logging", [line for line in running if line.debug_logging]
        )
    if len({line.version for line in processes if line.running}) > 1:
        problems.append(Problem("versions_differ"))
    if not schema_current:
        problems.append(Problem("schema_mismatch"))
    return tuple(problems)


def attention(problems, *, accepted):
    """The ``problems`` that need the Administrator, which both pages count.

    Every problem, except a refused large change while its one-time
    acceptance is live (``accepted``, #530): the Administrator has handled
    it, and it waits for the next full refresh. System health
    (``SystemHealth.attention``) and Home (``home_problems``) both count
    with this, so they cannot disagree (#3765).
    """
    if not accepted:
        return tuple(problems)
    return tuple(
        problem for problem in problems if problem.kind != "source_destructive_change"
    )


@dataclass(frozen=True)
class SystemHealth:
    """Everything the System health page shows, read in one snapshot.

    ``refresh`` is the ``FullRefreshStatus`` Home and the refresh page show;
    ``offsite`` the ``OffsiteStatus`` Home shows (None when off-site copies
    are not set up). ``refused_at`` and ``refused_counts`` describe the
    newest refused ParishSoft load, when no full refresh has promoted since.
    ``backup_key_matches`` is None when no backup key is configured or no
    backup has finished; ``backup_bytes`` and ``backup_version`` are the
    newest backup's size and the version that took it, and
    ``backup_request`` the newest Take a backup now request (ADM-13 PR 3).
    ``debug_switch`` is the newest debug-off switch (ADM-13 PR 6), or None
    when none was ever set; who set it is the page's alone (``read_health``).
    ``drop_acceptance`` is the Administrator's one-time acceptance of the
    refusal shown (ADM-13 PR 5b), or None while it has none; who gave it is
    the page's alone too. ``delivery_paused`` is the current campaign's
    delivery pause (Testing email's too in Testing, #531); ``send_active``
    and ``planning_held`` come from Family email progress. ``daily_sent`` is
    the 24-hour recipient count the mail senders compare with the daily
    limit, and ``daily_limit`` the share of it Family invitations, reminders
    and Family tests may use (ADM-13 PR 2c); ``daily_resume_at`` is when that
    count falls below ``daily_limit`` again, or None while it is below
    (#530). ``links_missing`` is whether the Testing draft has its Families
    but not their links, which its Testing email carries (#205), and
    ``preparation_failed`` whether preparing go-live's mail has failed, which
    holds all scheduled mail until it is retried (#3724). ``rolled_back`` is
    the release a person went back from (``update_status.RolledBack``,
    #3835), or None, ``update_choice`` the ``update_notes.Choice`` that
    keeps the server from installing updates (#3214), or None,
    ``new_version`` the ``update_notes.NewVersion`` that waits, and
    ``settings_fault`` the ``update_notes.Fault`` of update settings that the
    updater can't use (#4058), or None. ``speed`` is
    how long the Family form took lately (``family_speed``, #3802), or None
    when that is not known. ``disk`` is the server's ``DiskSpace`` (#3768),
    without figures when it could not be read. ``fell_since`` names the counts
    that fell further than the newest acceptance let through and so ended it,
    each with the value accepted (``_fell_since``, #4463).
    """

    checked_at: datetime
    mode: str
    problems: tuple
    processes: tuple
    missing_services: tuple
    versions: tuple
    schema_current: bool
    delivery_paused: bool
    paused_at: datetime | None
    send_active: bool
    planning_held: bool
    retry_waiting: int
    retry_waiting_other: int
    next_retry_at: datetime | None
    daily_sent: int
    daily_limit: int
    daily_resume_at: datetime | None
    incidents: dict
    refresh: object
    refused_at: datetime | None
    refused_counts: tuple
    backup_at: datetime | None
    backup_key_matches: bool | None
    backup_bytes: int | None
    backup_version: str | None
    backup_request: object
    offsite: object
    debug_switch: object
    # Last, with a default, so a model built before it existed still builds.
    drop_acceptance: object = None
    links_missing: bool = False
    preparation_failed: bool = False
    rolled_back: object = None
    update_choice: object = None
    new_version: object = None
    settings_fault: object = None
    speed: tuple | None = None
    disk: DiskSpace = DiskSpace()
    fell_since: tuple = ()

    @property
    def speed_words(self):
        """The numbers in the words around the speed table."""
        return SPEED_WORDS

    @property
    def speed_rows(self):
        """The speed table's rows as ``(label, StepSpeed or None)``.

        Always both steps, also while the speed is not known, so the table
        keeps its height as polls come in (UI-R-011).
        """
        from django.utils.translation import gettext as _

        labels = {"form": _("Opening the form"), "submit": _("Submit")}
        found = {step.step: step for step in self.speed or ()}
        return tuple((labels[step], found.get(step)) for step in FAMILY_STEPS.values())

    @property
    def running(self):
        """Whether work the page follows is in flight on the server.

        A Take a backup now request that is waiting, held or running, or a
        full ParishSoft refresh that is running. The page then draws its
        status region marked ``data-live-running``, which ``pk-admin get
        system_health --watch`` follows; with none, a watch ends after one
        read, since the page's own periodic checks wait for nothing (#2830).
        """
        request = self.backup_request
        backing_up = request is not None and request.status in LIVE_REQUEST
        return backing_up or bool(getattr(self.refresh, "running", False))

    @property
    def runbooks(self):
        """The runbook links the page shows (not part of the document)."""
        return RUNBOOKS

    @property
    def senders(self):
        """The mail consumers' lines."""
        return tuple(line for line in self.processes if line.sender)

    @property
    def only_cancelling(self):
        """Whether every email counted as waiting to retry is only cancelled,
        because the campaign has closed (#4426).

        Every such email has a due time, and ``_retries`` leaves out only
        the times of those the close ended, so no time means just this.
        """
        return self.retry_waiting > 0 and self.next_retry_at is None

    @property
    def waiting(self):
        """Whether anything is holding Family email back right now."""
        return bool(
            self.delivery_paused
            or self.preparation_failed
            or self.planning_held
            or self.links_missing
            or self.retry_waiting
            or self.retry_waiting_other
            or any(
                not line.running or line.sender_state != "running"
                for line in self.senders
            )
            or "mail-dispatch" in self.missing_services
            or self.stopped_parts
        )

    @property
    def stopped_parts(self):
        """Those of the scheduler and the background worker that Family email
        waits for, each as ``(service, whether it ever reported)`` (#4494).

        The scheduler plans invitations and reminders and is the only part
        that wakes the others, so confirmation emails wait for it too. The
        worker prepares invitations and reminders; a confirmation is queued by
        the submit itself and never waits for it. The worker's second process
        only refreshes from ParishSoft. The lines are the ones
        ``find_problems`` lists, so this names a part exactly while the
        problems do.
        """
        stopped = {
            line.service
            for line in self.processes
            if line.process == "main" and not line.running
        }
        return tuple(
            (service, service in stopped)
            for service in ("scheduler", "worker")
            if service in stopped or service in self.missing_services
        )

    @property
    def accept_state(self):
        """Whether the refusal shown can be accepted once, or why not.

        ``none`` while no refusal is shown; ``accepted`` while its acceptance
        is live and ``lapsed`` once that ended unused (a refusal is accepted
        at most once, so **Refresh now** gives a new one to accept);
        ``empty`` for a load with no Families or no Members, which is
        refused at any setting and so can never be accepted; otherwise
        ``open``. Only a hint for the page: the service function and the
        acceptance's SQL guard decide.
        """
        return accept_state(self.refused_counts, self.drop_acceptance)

    @property
    def accept_unavailable(self):
        """Whether a refusal is shown that can never be accepted now.

        True for ``lapsed`` and ``empty``. System health then draws no
        Accept this change once section, and the refusal's problem line
        says why instead (Administrator, 2026-10-15, the conditional-fields
        rule: a control is drawn only while it is relevant).
        """
        return self.accept_state in {"lapsed", "empty"}

    @property
    def attention(self):
        """The problems the page counts (``attention``). A refused large
        change already accepted once is listed, saying so, not counted."""
        return attention(self.problems, accepted=self.accept_state == "accepted")

    @property
    def sender_groups(self):
        """The mail consumers' lines, as the Mail tile shows them: one line
        for both while they show the same (``_sender_shown``), otherwise one
        line each."""
        senders = self.senders
        if len(senders) == 2 and len({_sender_shown(line) for line in senders}) == 1:
            return (SenderGroup(senders),)
        return tuple(SenderGroup((line,)) for line in senders)

    @property
    def mail_summary(self):
        """The Mail tile's Working summary: the first of ``MAIL_SUMMARIES``
        that holds.

        A deliberate wait is named, not counted as a warning (decision 3 of
        2026-10-13). A limit is named only while a running consumer is held
        at it; the daily limit's time is when the 24-hour count falls below
        it again, Gmail's the earliest time a held consumer waits until,
        when sending resumes.
        """
        held = {
            state: [
                line
                for line in self.senders
                if line.running and line.sender_state == state
            ]
            for state in ("daily_limit", "gmail_held")
        }
        if self.delivery_paused:
            return MailSummary("paused", self.paused_at)
        stopped = [service for service, _ in self.stopped_parts]
        if "scheduler" in stopped:
            return MailSummary("scheduler")
        if held["daily_limit"]:
            return MailSummary("daily_limit", self.daily_resume_at)
        if held["gmail_held"]:
            times = [
                line.sender_until for line in held["gmail_held"] if line.sender_until
            ]
            return MailSummary("gmail_held", min(times, default=None))
        if "worker" in stopped:
            return MailSummary("worker")
        if self.links_missing:
            return MailSummary("links_missing")
        if self.preparation_failed:
            return MailSummary("preparation_failed")
        if self.planning_held:
            return MailSummary("planning_held")
        if self.retry_waiting:
            kind = "cancel" if self.only_cancelling else "retry"
            return MailSummary(kind, count=self.retry_waiting)
        return MailSummary("sending" if self.send_active else "idle")

    @property
    def source_summary(self):
        """The ParishSoft refresh tile's Working summary: the first of
        ``SOURCE_SUMMARIES`` that holds.

        Only shown while the tile is Working, so a failing connection or a
        late refresh (each a problem) never reaches it in practice; the
        ``data`` kind still carries the connection whatever its state, so
        the words stay true if it does.
        """
        status = self.refresh
        refused = any(
            problem.kind == "source_destructive_change" for problem in self.problems
        )
        if refused and self.accept_state == "accepted":
            return SourceSummary("accepted")
        if status is None:
            return SourceSummary("none")
        going_live = status.go_live_hold_end is not None
        if status.held_for_send and not going_live:
            if status.catching_up:
                return SourceSummary("catching_up")
            return SourceSummary("held", status.resume_at)
        if status.running:
            return SourceSummary("running")
        if going_live:
            return SourceSummary("go_live", status.data_as_of)
        if status.data_as_of is not None:
            return SourceSummary("data", status.data_as_of, status.connection)
        return SourceSummary("none")

    @property
    def failed_listed(self):
        """Whether a failed full refresh is among the problems.

        A failing connection is listed instead of the failure
        (``find_problems``), so the ParishSoft refresh tile's panel keeps
        the failure's own notice then (``failed_listed`` in
        full-refresh-status.html).
        """
        return any(problem.kind == "source_failed" for problem in self.problems)

    @property
    def invalid_data_listed(self):
        """Whether data the site can't use is among the problems (#4438): its
        words name the runbook that the ParishSoft refresh panel then links."""
        return any(
            problem.kind == "source_failing" and problem.detail == "invalid_data"
            for problem in self.problems
        )

    @property
    def backup_summary(self):
        """The Backups tile's Working summary: the first of
        ``BACKUP_SUMMARIES`` that holds.

        Only a live request (waiting, held or running) is named here. One
        that failed, did not finish or was not picked up is the
        ``backup_request_failed`` problem while it is listed, and once a
        newer backup clears it the summary names that backup. In
        Production, off-site copies that are not set up are the
        ``offsite_missing`` problem (decision 5 of 2026-10-13), but the
        words stay true if a tile is Working with them.
        """
        request = self.backup_request
        if request is not None and request.status in LIVE_REQUEST:
            return BackupSummary(request.status, request.created_at)
        if self.backup_at is None:
            return BackupSummary("none")
        offsite = self.offsite
        if offsite is None:
            return BackupSummary("backup", self.backup_at, "not_set_up")
        if offsite.last_copy_at is None:
            return BackupSummary("backup", self.backup_at, "not_yet")
        return BackupSummary("backup", self.backup_at, "copied", offsite.last_copy_at)

    @property
    def debug_summary(self):
        """The Debug logging tile's Working summary: the first of
        ``DEBUG_SUMMARIES`` that holds.

        In Production, debug logging in effect is the ``debug_logging``
        problem, whose words the tile shows instead; a set switch keeps it
        out of effect (``debug_lines``).
        """
        switch = self.debug_switch
        if switch is not None and switch.active:
            return DebugSummary("switch", switch.set_at)
        if self.debug_lines:
            return DebugSummary("testing", count=len(self.debug_lines))
        return DebugSummary("off")

    @property
    def version_summary(self):
        """The Version and services tile's Working summary: the first of
        ``VERSION_SUMMARIES`` that holds."""
        if len(self.versions) == 1:
            return VersionSummary("version", self.versions[0], self.mode)
        return VersionSummary("none", mode=self.mode)

    @property
    def live_request(self):
        """Whether a requested backup is waiting, held or running."""
        request = self.backup_request
        return bool(request and request.status in LIVE_REQUEST)

    @property
    def debug_lines(self):
        """The running processes with debug logging in effect."""
        return tuple(
            line for line in self.processes if line.running and line.debug_logging
        )


# ------------------------------------------------------------ the dashboard

# A requested backup in these page statuses ended without a backup: the
# ``backup_request_failed`` problem (``_request_failed`` says until when).
FAILED_REQUESTS = frozenset({"failed", "did_not_finish", "not_picked_up"})


def _request_failed(request, backup_at):
    """Whether ``request`` (a ``BackupRequestStatus``, or None) is the
    ``backup_request_failed`` problem, with ``backup_at`` the newest
    backup's finish.

    A newer request replaces it (only the newest is read). A newer finished
    backup clears a request that failed or did not finish, since backups
    work again. A request never picked up stays: a good nightly backup does
    not prove the server checks for requests at all.
    """
    if request is None or request.status not in FAILED_REQUESTS:
        return False
    if request.status == "not_picked_up":
        return True
    return backup_at is None or backup_at <= request.created_at


def source_form_tile(answer):
    """Families the form cannot open's summary: the first of
    ``SOURCE_FORM_SUMMARIES`` that holds.

    ``answer`` is ``source_form_summary``'s: a count, None when the check
    could not run, or "no_data" / "no_campaign". A Family that cannot open
    the form, or a check that could not run, is a warning.
    """
    if answer is None:
        return LoadedSummary("unchecked", "warning")
    if answer in {"no_data", "no_campaign"}:
        return LoadedSummary(answer)
    if answer:
        return LoadedSummary("families", "warning", count=answer)
    return LoadedSummary("none")


def resave_tile(answer):
    """Pages and emails to re-save's summary: the first of
    ``RESAVE_SUMMARIES`` that holds.

    ``answer`` is ``resave_summary``'s: the flagged items, None when the
    read could not run, or "no_campaign". An email that cannot be sent
    until it is fixed (``blocked``) is an error, named with how many other
    items follow it; any other item to re-save, or a read that could not
    run, is a warning.
    """
    if answer is None:
        return LoadedSummary("unchecked", "warning")
    if answer == "no_campaign":
        return LoadedSummary("no_campaign")
    if not answer:
        return LoadedSummary("none")
    blocked = sum(1 for item in answer if item["blocked"])
    if blocked:
        return LoadedSummary("blocked", "error", blocked, len(answer) - blocked)
    return LoadedSummary("recommended", "warning", len(answer))


def loaded_states(source_form, resave):
    """The page-load tiles' states that are not Working, by tile.

    ``source_form`` and ``resave`` are the page's reads, as
    ``source_form_tile`` and ``resave_tile`` take them, so a tile's state
    always matches its summary.
    """
    summaries = {"source-form": source_form_tile(source_form)}
    summaries["resave"] = resave_tile(resave)
    return {
        tile: summary.state
        for tile, summary in summaries.items()
        if summary.state != "working"
    }


def parse_loaded(value):
    """The page-load tiles' states the page passed the fragment (``?loaded=``).

    ``value`` is "source-form:warning,resave:error" or empty. Anything
    outside the two tiles and their two non-Working states is ignored: the
    fragment records and changes nothing, so a forged value can only
    mislabel the requester's own page.
    """
    states = {}
    for item in (value or "").split(","):
        tile, _, state = item.partition(":")
        if tile in LOADED_TILES and state in {"warning", "error"}:
            states[tile] = state
    return states


def loaded_query(states):
    """``parse_loaded``'s input for ``states``, in tile order."""
    return ",".join(f"{tile}:{states[tile]}" for tile in LOADED_TILES if tile in states)


def tile_name(key):
    """A tile's area name, as its heading and the announcement say it."""
    from django.utils.translation import gettext as _

    return {
        "mail": _("Mail"),
        "source": _("ParishSoft refresh"),
        "backups": _("Backups"),
        "debug": _("Debug logging"),
        "source-form": _("Families the form cannot open"),
        "resave": _("Pages and emails to re-save"),
        "version": _("Version and services"),
    }[key]


def banner_tile(event, ended):
    """The tile a critical-problems banner group links, or None.

    A group links its mapped problem's tile while that problem is current.
    "Current" is read as the banner already reads it (#633): the group has
    not ended. That keeps the banner at its one query, and once the group
    has ended it reads "ended" instead. Unmapped events, and the mapped ones
    in ``UNLINKED_EVENTS``, keep only the System logs link.

    The tile is the registry's (``REGISTRY[kind][0]``), not a
    ``Problem.tiles[0]`` as Home's line uses: the banner has only the
    event, no problem with subjects to split. The two agree for every
    mapped kind, because none is a process kind (``PROCESS_KINDS``), the
    only kinds ``tile_parts`` splits across tiles; a test holds that.
    """
    kind = BANNER_PROBLEMS.get(event)
    if kind is None or ended or event in UNLINKED_EVENTS:
        return None
    return REGISTRY[kind][0]


def banner_events(kind):
    """The banner events problem ``kind`` accounts for, so an action that
    resolves the problem acknowledges those events' entries."""
    return tuple(event for event, mapped in BANNER_PROBLEMS.items() if mapped == kind)


@dataclass(frozen=True)
class Tile:
    """One dashboard tile: its area, its state, and what it shows.

    ``problems`` are the problem parts the tile shows (``tile_parts``), in
    page order; ``counted`` those that set its state (a refused change
    already accepted once is shown but not counted, as ``attention``
    says). A page-load tile (``loaded``) has neither: its state comes from
    the page's own read (``loaded_states``).
    """

    key: str
    state: str = "working"
    problems: tuple = ()
    counted: tuple = ()
    loaded: bool = False

    @property
    def name(self):
        """The area's name."""
        return tile_name(self.key)

    @property
    def anchor(self):
        """The tile's fixed anchor ("health-mail"), which Home's links use."""
        return f"health-{self.key}"

    @property
    def details_id(self):
        """The id of the tile's details band."""
        return f"health-{self.key}-details"

    @property
    def panel(self):
        """The template of the tile's panel content."""
        return f"stewardship/system-health-panel-{self.key}.html"

    @property
    def word(self):
        """The state word the tile shows beside its icon."""
        from django.utils.translation import gettext as _

        return {
            "working": _("Working"),
            "warning": _("Warning"),
            "error": _("Error"),
        }[self.state]

    @property
    def details_label(self):
        """The details band's accessible name."""
        from django.utils.translation import gettext as _

        return _("%(name)s details") % {"name": self.name}

    @property
    def details_label_not_current(self):
        """The details band's accessible name while the page is not current."""
        from django.utils.translation import gettext as _

        return _("%(name)s details, not current") % {"name": self.name}

    @property
    def icon(self):
        """The status indicator icon for its state."""
        return {"working": "ok"}.get(self.state, self.state)

    @property
    def top(self):
        """The counted part its summary names: the most severe (the first in
        page order when several tie), or None while it is Working."""
        return next(
            (part for part in self.counted if part.severity == self.state), None
        )

    @property
    def more(self):
        """How many more counted problems the summary has."""
        return max(len(self.counted) - 1, 0)

    @property
    def listed(self):
        """Its problem parts that its details list first, in registry order:
        every part but a refused large change (``refusal``)."""
        return tuple(
            part
            for part in self.problems
            if part.problem.kind != "source_destructive_change"
        )

    @property
    def refusal(self):
        """A refused large change's part, which ends the tile's problems.

        Its block holds the refused counts, and Accept this change once,
        which follows the problems, must sit directly under them
        (admin-portal spec, "Health tiles"), so it is listed after the
        other problems; None when there is none.
        """
        return next(
            (
                part
                for part in self.problems
                if part.problem.kind == "source_destructive_change"
            ),
            None,
        )

    @property
    def open(self):
        """Whether the tile starts open: only Warning and Error tiles do."""
        return self.state != "working"


@dataclass(frozen=True)
class TilePart:
    """A problem as one tile shows it, with that tile's severity for it."""

    problem: Problem
    severity: str


@dataclass(frozen=True)
class Dashboard:
    """The overall status line and the seven tiles (admin-portal spec,
    "Health dashboard")."""

    tiles: tuple

    @property
    def errors(self):
        """The tiles in the Error state, in page order."""
        return tuple(tile for tile in self.tiles if tile.state == "error")

    @property
    def warnings(self):
        """The tiles in the Warning state, in page order."""
        return tuple(tile for tile in self.tiles if tile.state == "warning")

    @property
    def state(self):
        """The overall line's state: the worst tile's."""
        return max((tile.state for tile in self.tiles), key=RANK.__getitem__)

    @property
    def icon(self):
        """The status indicator icon for the overall state."""
        return {"working": "ok"}.get(self.state, self.state)

    @property
    def announcement(self):
        """The sentence screen readers hear when the line's tiles change.

        "System health: 1 error (Backups) and 2 warnings (Mail, ParishSoft
        refresh)." It names the tiles, so it changes whenever the set of
        tiles it counts does, not only when the numbers do.
        """
        from django.utils.translation import gettext, ngettext

        def counted(tiles, one, many):
            """ "2 warnings (Mail, ParishSoft refresh)"."""
            return ngettext(one, many, len(tiles)) % {
                "count": len(tiles),
                "names": ", ".join(str(tile.name) for tile in tiles),
            }

        errors = counted(
            self.errors, "%(count)d error (%(names)s)", "%(count)d errors (%(names)s)"
        )
        warnings = counted(
            self.warnings,
            "%(count)d warning (%(names)s)",
            "%(count)d warnings (%(names)s)",
        )
        if self.errors and self.warnings:
            return gettext("System health: %(errors)s and %(warnings)s.") % {
                "errors": errors,
                "warnings": warnings,
            }
        if self.errors or self.warnings:
            return gettext("System health: %(counted)s.") % {
                "counted": errors if self.errors else warnings
            }
        return gettext("System health: all working.")


def dashboard(health, *, loaded=None):
    """The dashboard for ``health``: every tile, in the fixed order.

    ``loaded`` holds the page-load tiles' states (``loaded_states`` on the
    page, ``parse_loaded`` in the fragment). A tile's state is the worst of
    its counted problems' severities; a tile with nothing to report is
    Working.
    """
    loaded = loaded or {}
    attention = set(health.attention)
    shown = {key: [] for key in TILES}
    counted = {key: [] for key in TILES}
    for problem in health.problems:
        for tile, severity, part in tile_parts(problem, health.processes):
            entry = TilePart(part, severity)
            shown[tile].append(entry)
            if problem in attention:
                counted[tile].append(entry)
    tiles = []
    for key in TILES:
        if key in LOADED_TILES:
            tiles.append(Tile(key, loaded.get(key, "working"), loaded=True))
            continue
        states = [entry.severity for entry in counted[key]]
        state = max(states, key=RANK.__getitem__, default="working")
        tiles.append(Tile(key, state, tuple(shown[key]), tuple(counted[key])))
    return Dashboard(tuple(tiles))


@cache
def _image_migrations():
    """Every (app, name) migration this image ships, read once per process."""
    from .upgrade_check import disk_migrations

    return frozenset(disk_migrations())


# The status records, the open incidents the page names, the applied
# migrations, when the newest backup finished, and the facts the shared
# backup and No-reminders WorkGroup problems need (#1214), as one derived
# row: Home
# has a fixed query budget, so ``refresh_status.full_refresh_status`` joins
# this row into the statement Home already runs, and the page runs it alone.
# Every column is read whatever the data, so Home's query count never
# depends on which problems are open. Times travel as JSON and are parsed.
#
# The failed Family submits (#3317) that are still a problem, each with its
# family_duid, mode and created_at. The rule itself is SQL (frozen migration
# 0248), so System health, the incident (``jobs.submit_health``) and the
# once-per-Family entry (``responses.submit_failures``) share it, and the
# worker login needs no read of the log's context.
CURRENT_SUBMIT_FAILURES = (
    "public.stewardship_current_submit_failures_v1(%(critical_window)s)"
)


# What each of them was: the entry's route, which the function doesn't give, since
# only web may read the log's context. ``c`` is the function's row.
SUBMIT_FAILURE_ROUTE = (
    "(SELECT l.context->>'route' FROM public.stewardship_operational_log l "
    "WHERE l.level='CRITICAL' AND l.event='family_submit_failed' "
    "AND l.created_at=c.created_at AND l.context->>'mode'=c.mode "
    "AND l.context->>'family_duid'=c.family_duid::text LIMIT 1)"
)


def submit_failure_params():
    """The named parameter ``CURRENT_SUBMIT_FAILURES`` takes."""
    from .audit.critical_events import WINDOW

    return {"critical_window": int(WINDOW.total_seconds())}


# The newest finished Slack alert's task and end while it failed with the
# channel and bot token now in use, else NULL (#3457). The web login reads no
# Slack result row, and the task's end says the same, whether Slack refused
# the alert, gave no answer, or it failed before anything was sent. An alert
# still on its way, or cancelled, settles nothing. ``OFFSET 0`` keeps the
# planner from walking every finished task, newest first, to the last alert,
# which may be months old: Home runs this on every view. ``used`` is the
# configuration applied when the alert's last try began, so a setting changed
# during that try isn't blamed for it: once another channel or token is in
# use, or Slack is removed, the failure says nothing of it.
SLACK_FAILURE = (
    "(SELECT json_build_array(alert.id,alert.updated_at) "
    "FROM (SELECT * FROM (SELECT id,state,updated_at "
    "FROM public.stewardship_task_run WHERE task_type='operational_slack' "
    "AND state IN ('succeeded','failed') OFFSET 0) finished "
    "ORDER BY updated_at DESC,id DESC LIMIT 1) alert "
    "CROSS JOIN LATERAL (SELECT configuration_id "
    "FROM public.stewardship_config_activation "
    "WHERE created_at<=coalesce((SELECT max(e.created_at) "
    "FROM public.stewardship_task_event e "
    "WHERE e.run_id=alert.id AND e.action='claim'),alert.updated_at) "
    "ORDER BY sequence DESC LIMIT 1) used "
    "JOIN public.stewardship_applied_integration was "
    "ON was.configuration_id=used.configuration_id AND was.kind='slack' "
    "JOIN public.stewardship_applied_integration in_use ON in_use.kind='slack' "
    "AND in_use.configuration_id=(SELECT active_configuration_id "
    "FROM public.stewardship_system_configuration) "
    "WHERE alert.state='failed' "
    "AND (in_use.settings->>'channel_id',in_use.credential_fingerprint) "
    "IS NOT DISTINCT FROM (was.settings->>'channel_id',was.credential_fingerprint))"
)


# What the newest refresh failure says ParishSoft answered, with when, else
# NULL: "key_refused" when it refused the key (HTTP 401 or 403, #3765), and
# "invalid_data" when it sent a record the site can't use (#4438). A refused key
# is logged as ``source_provider_failed`` with its status;
# ``source_credential_failed`` is a key this system could not read. Of the
# failures logged as ``source_refresh_invalid``, only ``invalid_payload`` counts:
# an answer cut short or damaged on its way may be whole the next time. The
# collector's own checks are logged by that event too, once a minute while they
# fail; they are no refresh, so they don't hide what the newest refresh met.
# ``OFFSET 0`` keeps the planner from walking the whole log, newest first, where
# no refresh ever failed.
SOURCE_FAULT = (
    "(SELECT CASE WHEN newest.context->>'failure'='provider_status' "
    "AND newest.context->>'status'=ANY(%(refused_statuses)s) "
    "THEN json_build_array('key_refused',newest.created_at) "
    "WHEN newest.context->>'failure'='invalid_payload' "
    "THEN json_build_array('invalid_data',newest.created_at) END "
    "FROM (SELECT * FROM (SELECT id,created_at,context "
    "FROM public.stewardship_operational_log "
    "WHERE event=ANY(%(source_failures)s) "
    "AND coalesce(context->>'failure','') "
    "NOT IN ('source_configuration','source_health_check') OFFSET 0) failures "
    "ORDER BY created_at DESC,id DESC LIMIT 1) newest)"
)


# A record's ``debug_logging`` is the process's effective state, except that
# a record written before the debug-off switch now set no longer counts as
# debug logging in effect: the process applies the switch before its next
# record (``service_status``), so only a record written after the switch
# can say whether it did. Without this, the Debug logging tile and Home
# kept naming every service for up to a minute after Turn off debug logging
# (an idle web worker until it stopped counting as running), although the
# switch had been set. A process that cannot apply the switch reports debug
# logging again in its next record, and is named again.
HEALTH_SQL = (
    "SELECT (SELECT coalesce(json_agg(json_build_object("
    "'service',service,'process',process,'target',target,"
    "'started_at',started_at,'reported_at',reported_at,"
    "'application_version',application_version,"
    "'debug_logging',debug_logging AND NOT EXISTS(SELECT 1 "
    "FROM public.stewardship_debug_off_switch d "
    "WHERE d.cleared_at IS NULL AND d.set_at>reported_at),"
    "'sender_state',sender_state,'sender_since',sender_since,"
    "'sender_until',sender_until)),'[]'::json) "
    "FROM public.stewardship_service_status),"
    "(SELECT coalesce(json_agg(json_build_array(kind,first_seen)),'[]'::json) "
    "FROM public.stewardship_ops_incident "
    "WHERE resolved_at IS NULL AND kind=ANY(%(health_incidents)s)),"
    "(SELECT array_agg(app||' '||name) FROM public.django_migrations),"
    "(SELECT completed_at FROM public.stewardship_backup_run "
    "ORDER BY completed_at DESC,id DESC LIMIT 1),"
    # The address follow-up refusals not set aside (#1201) that the
    # critical-problems banner still shows: inside its window and not
    # acknowledged. How many addresses, since when, and the newest one's
    # email.
    "(SELECT json_build_array(coalesce(sum((l.context->>'count')::int),0),"
    "min(l.created_at),"
    "(array_agg(l.context->>'message_id' ORDER BY l.created_at DESC,l.id DESC))[1]) "
    "FROM public.stewardship_operational_log l "
    "WHERE l.level='CRITICAL' AND l.event='retry_refusal_unrecorded' "
    "AND l.created_at>=statement_timestamp()-make_interval(secs=>%(critical_window)s) "
    "AND NOT EXISTS(SELECT 1 FROM public.stewardship_critical_event_ack a "
    "WHERE a.log_id=l.id)),"
    # The key the newest backup was sealed to, and when the configured key
    # was activated: every activation that sets a different key records a
    # ``backup_key_replaced`` security event at the activation's own time
    # (schema/functions.sql), so the newest such event is the one that set
    # the key configured now (``key_mismatch``).
    "(SELECT recipient_fingerprint FROM public.stewardship_backup_run "
    "ORDER BY completed_at DESC,id DESC LIMIT 1),"
    "(SELECT started_at FROM public.stewardship_backup_run "
    "ORDER BY completed_at DESC,id DESC LIMIT 1),"
    "(SELECT max(created_at) FROM public.stewardship_policy_security_event "
    "WHERE kind='backup_key_replaced'),"
    # The newest Take a backup now request, as ``request_status`` words it.
    "(SELECT json_build_object('state',state,'created_at',created_at,"
    "'held_at',held_at,'claimed_at',claimed_at,'finished_at',finished_at,"
    "'failure_kind',failure_kind) FROM public.stewardship_backup_request "
    "ORDER BY created_at DESC,id DESC LIMIT 1),"
    # The No-reminders WorkGroup evidence the current snapshot recorded
    # (``workgroups.valid_evidence`` checks its shape; as json, which
    # psycopg decodes, where Django leaves jsonb a string), and whether the
    # current campaign has a Reminder still to come on the campaign clock
    # (#861).
    "(SELECT (s.cursor->'load'->%(workgroup_key)s)::json "
    "FROM public.stewardship_source_current c "
    "JOIN public.stewardship_source_snapshot s ON s.id=c.snapshot_id),"
    "EXISTS(SELECT 1 FROM public.stewardship_schedule_revision r "
    "JOIN public.stewardship_system_configuration g "
    "ON r.configuration_id=g.active_configuration_id "
    "AND r.campaign_id=g.current_campaign_id "
    "WHERE r.kind='reminder' AND r.due_at>public.stewardship_campaign_now_v1()),"
    # When a backup was last refused for want of a usable key (#2548):
    # the backup worker's CRITICAL ``backup_key_unusable`` entry.
    "(SELECT max(created_at) FROM public.stewardship_operational_log "
    "WHERE level='CRITICAL' AND event='backup_key_unusable'),"
    # The Families whose submit failed (#3317): how many, since when, and the
    # newest one's DUID, mode and record in the current campaign, with every
    # entry's route, newest first.
    "(SELECT json_build_array(n.total,n.since,n.duid,n.mode,n.routes,"
    "(SELECT f.id FROM public.stewardship_family_campaign f "
    "JOIN public.stewardship_system_configuration g "
    "ON g.current_campaign_id=f.campaign_id WHERE f.family_duid=n.duid)) "
    "FROM (SELECT count(DISTINCT c.family_duid) AS total,min(c.created_at) AS since,"
    "(array_agg(c.family_duid ORDER BY c.created_at DESC,c.family_duid))[1] AS duid,"
    "(array_agg(c.mode ORDER BY c.created_at DESC,c.family_duid))[1] AS mode,"
    f"array_agg({SUBMIT_FAILURE_ROUTE} "
    "ORDER BY c.created_at DESC,c.family_duid) AS routes "
    f"FROM {CURRENT_SUBMIT_FAILURES} c) n),"
    # The newest Slack alert, while it failed (#3457).
    f"{SLACK_FAILURE},"
    # What ParishSoft answered at the newest failure, and whether a refused
    # large change's one-time acceptance is live (#3765). The function answers
    # only for the newest refusal with no full refresh promoted since, the one
    # the page shows, so this is the page's own ``accept_state`` of "accepted".
    f"{SOURCE_FAULT},"
    "(public.stewardship_source_drop_acceptance_active_v1() IS NOT NULL),"
    # The newest backup's size: an update needs room for two (#3768).
    "(SELECT database_bytes+files_bytes FROM public.stewardship_backup_run "
    "ORDER BY completed_at DESC,id DESC LIMIT 1)"
)
HEALTH_COLUMNS = 17
_TIMES = ("started_at", "reported_at", "sender_since", "sender_until")


def health_params():
    """The named parameters ``HEALTH_SQL`` takes."""
    from .accounts.setup_finishing import REFUSED_STATUSES
    from .source.health import FAILURE_EVENTS
    from .source.workgroups import EVIDENCE_KEY

    return {
        "health_incidents": [
            *INCIDENTS,
            PROVIDER_FAILURE_INCIDENT,
            FAMILIES_LOST_INCIDENT,
            CLOCK_INCIDENT,
        ],
        "workgroup_key": EVIDENCE_KEY,
        "source_failures": [event.value for event in FAILURE_EVENTS],
        "refused_statuses": [str(status) for status in sorted(REFUSED_STATUSES)],
        **submit_failure_params(),
    }


@dataclass(frozen=True)
class Unrecorded:
    """The unacknowledged ``retry_refusal_unrecorded`` entries (#1201).

    ``count`` is how many addresses they name, ``since`` when the oldest was
    recorded and ``message_id`` the newest one's email (its Mail message
    page labels the address refused permanently).
    """

    count: int
    since: datetime | None
    message_id: str | None


@dataclass(frozen=True)
class SubmitFailures:
    """The Families whose submit failed and is not settled (#3317).

    ``count`` is how many Families, ``since`` when the oldest entry was
    recorded, and the rest the newest one's Family DUID, mode ("testing" or
    "production") and ``FamilyCampaign`` id in the current campaign. ``kept``
    is whether only that one's Ministry changes were lost (#3307), and
    ``also_kept`` whether, when it was lost whole, an older entry is of a
    response kept without them.
    """

    count: int = 0
    since: datetime | None = None
    family_duid: int | None = None
    mode: str | None = None
    family_id: str | None = None
    kept: bool = False
    also_kept: bool = False


@dataclass(frozen=True)
class SlackFailure:
    """The newest Slack alert, which failed (``SLACK_FAILURE``, #3457): its
    task's id and when it ended."""

    task_id: str
    at: datetime


@dataclass(frozen=True)
class SourceFault:
    """What the newest refresh failure says ParishSoft answered
    (``SOURCE_FAULT``): "key_refused" (#3765) or "invalid_data" (#4438), and
    when that failure was logged."""

    detail: str
    at: datetime


@dataclass(frozen=True)
class HealthFacts:
    """What ``HEALTH_SQL`` read, parsed.

    ``rows`` are mappings with the ``stewardship_service_status`` columns;
    ``incidents`` maps each open kind the page names to when it began;
    ``schema_current`` is whether the applied migrations are exactly the
    ones this version ships; ``backup_at`` is when the newest backup
    finished; ``unrecorded`` is an ``Unrecorded``. ``backup_fingerprint`` is
    the key the newest backup was sealed to, ``backup_started_at`` when it
    started, and ``key_set_at`` when the
    configured key was activated (None before any was set on the page);
    ``request`` is the newest backup request's row (times parsed), or None;
    ``workgroup`` is the current snapshot's No-reminders WorkGroup evidence
    as recorded (not yet checked), or None; ``reminders_scheduled`` whether
    the current campaign has a Reminder still to come; ``key_unusable_at``
    when a backup was last refused for want of a usable key (#2548);
    ``submit_failures`` is a ``SubmitFailures``, and ``slack_failure`` a
    ``SlackFailure`` or None; ``source_fault`` a ``SourceFault`` while the
    newest refresh failure is one, or None; and
    ``change_accepted`` whether the refused large change was accepted once
    and still waits for its full refresh (#3765). ``backup_bytes`` is the
    newest backup's size (#3768).
    """

    rows: list
    incidents: dict
    schema_current: bool
    backup_at: datetime | None
    unrecorded: Unrecorded
    backup_fingerprint: str | None
    backup_started_at: datetime | None
    key_set_at: datetime | None
    request: dict | None
    workgroup: object
    reminders_scheduled: bool
    key_unusable_at: datetime | None = None
    submit_failures: SubmitFailures = SubmitFailures()
    slack_failure: SlackFailure | None = None
    source_fault: SourceFault | None = None
    change_accepted: bool = False
    backup_bytes: int | None = None


def _instant(value):
    """A JSON timestamp from PostgreSQL as an aware datetime (None stays None)."""
    return None if value is None else datetime.fromisoformat(value)


def health_facts(columns):
    """Parse the ``HEALTH_COLUMNS`` columns ``HEALTH_SQL`` selects.

    psycopg decodes the JSON columns already.
    """
    (rows, incidents, applied, backup_at, unrecorded, *rest) = columns
    fingerprint, started_at, key_set_at, request, workgroup, scheduled, *rest = rest
    refused, (failed, since, duid, mode, routes, family_id), *rest = rest
    slack, fault, change_accepted, backup_bytes = rest
    kept = [route == "family:submit:ministry" for route in routes or ()]
    for row in rows:
        for name in _TIMES:
            row[name] = _instant(row[name])
    if request is not None:
        for name in ("created_at", "held_at", "claimed_at", "finished_at"):
            request[name] = _instant(request[name])
    applied = frozenset(tuple(item.split(" ", 1)) for item in applied or ())
    return HealthFacts(
        rows,
        {kind: _instant(since) for kind, since in incidents},
        applied == _image_migrations(),
        backup_at,
        Unrecorded(unrecorded[0], _instant(unrecorded[1]), unrecorded[2]),
        fingerprint,
        started_at,
        key_set_at,
        request,
        workgroup,
        scheduled,
        refused,
        SubmitFailures(
            failed,
            _instant(since),
            duid,
            mode,
            family_id,
            kept=kept[:1] == [True],
            also_kept=kept[:1] == [False] and any(kept),
        ),
        None if slack is None else SlackFailure(slack[0], _instant(slack[1])),
        None if fault is None else SourceFault(fault[0], _instant(fault[1])),
        change_accepted,
        backup_bytes,
    )


def _facts():
    """Run ``HEALTH_SQL`` alone (the page's read) and parse it."""
    from django.db import connection

    with connection.cursor() as cursor:
        cursor.execute(HEALTH_SQL, health_params())
        return health_facts(cursor.fetchone())


def _send_facts(progress):
    """What ``send_reads.read_progress``'s answer (or None) says of sending.

    A send held by a failed go-live preparation isn't in progress: nothing
    goes out until somebody retries it (#3724).
    """
    from .jobs.send_progress import PREPARATION_FAILED

    send = progress["send"] if progress else None
    failed = bool(progress and progress["preparation"] == PREPARATION_FAILED)
    active = bool(send and send.active)
    return {
        "send_active": active and not failed,
        "planning_held": active and send.counts.held,
        "preparation_failed": failed,
    }


def _retries(mode):
    """How many Family emails wait to retry, by mode, and when the next is due.

    Returns ``(count, other, due)``: the operating mode ``mode``'s count,
    the other mode's, and when ``mode``'s next retry is due (None without
    one). Each count gets its own Sent mail link in its mode, so a count is
    never shown against a list of the other mode's emails (#1576). Both read
    Sent mail's own filter (``matching``) for Family email waiting to retry,
    which the links open (``state=retry_wait&purpose=family``), so a count
    is exactly the rows its link lists (#1632). An email that the close only
    left to cancel has no next retry (``closed_mail``, #4426). One grouped query.
    """
    from django.db.models import Count, Min

    from .jobs.closed_mail import closed_unsent
    from .jobs.delivery_metadata import matching, mode_split

    # Sent mail's Family group is FAMILY_PURPOSES (test_system_health pins it).
    found = {
        row[0]: row[1:]
        for row in matching(state="retry_wait", purpose="family")
        .order_by()
        .values_list("mode")
        .annotate(count=Count("id"), due=Min("not_before", filter=~closed_unsent()))
    }
    split = mode_split({key: value[0] for key, value in found.items()}, mode)
    return split["count"], split["other"], found.get(mode, (0, None))[1]


def _drop_counts(attempt_id):
    """The counts recorded with ``attempt_id``'s refusal, in the shown order."""
    from .source.drop_models import DROP_MEASURES, SourceDropCount

    rows = SourceDropCount.objects.filter(attempt_id=attempt_id).values(
        "measure", "before", "after", "limit_percent", "failed"
    )
    return tuple(
        sorted(
            (DropCount(**row) for row in rows),
            key=lambda count: DROP_MEASURES.index(count.measure),
        )
    )


def _refused(succeeded_at):
    """The newest refused load's time, counts and attempt, unless a full
    refresh followed: ``(None, (), None)`` then.

    A full refresh that promoted after the refusal settles it, so the panel
    no longer shows it.
    """
    from .source.drop_models import SourceDropCount

    newest = (
        SourceDropCount.objects.order_by("-created_at", "-id")
        .values("attempt_id", "created_at")
        .first()
    )
    if newest is None or (
        succeeded_at is not None and succeeded_at >= newest["created_at"]
    ):
        return None, (), None
    attempt = newest["attempt_id"]
    return newest["created_at"], _drop_counts(attempt), attempt


def _fell_since(succeeded_at):
    """What ended the newest acceptance unused: ``(DropCount, the value
    accepted)`` pairs (#4463).

    The counts are those of the first refusal after it, which ended it; a later
    refusal's may differ. Empty when no refusal followed before it expired (the
    refusal shown may be the very one accepted), or when a full refresh has
    finished since (``succeeded_at``), which settles what it was given for.
    """
    from .source.drop_acceptance import fell_since
    from .source.drop_models import SourceDropAcceptance, SourceDropCount

    accepted = (
        SourceDropAcceptance.objects.order_by("-created_at")
        .values("created_at", "expires_at", "counts")
        .first()
    )
    if accepted is None or (
        succeeded_at is not None and succeeded_at >= accepted["created_at"]
    ):
        return ()
    ended_by = (
        SourceDropCount.objects.filter(
            created_at__gt=accepted["created_at"],
            created_at__lt=accepted["expires_at"],
        )
        .order_by("created_at", "id")
        .values_list("attempt_id", flat=True)
        .first()
    )
    if ended_by is None:
        return ()
    return fell_since(_drop_counts(ended_by), accepted["counts"])


@dataclass(frozen=True)
class DropAcceptanceStatus:
    """The one-time acceptance of the refusal System health shows (ADM-13 PR
    5b, #530): its identity, when it was given, when it expires, and whether
    it is still live (``stewardship_source_drop_acceptance_active_v1()``).

    Who gave it is not part of the read model's document: the page shows the
    Administrator's address from ``read_health``'s page values.
    """

    id: object
    created_at: datetime
    expires_at: datetime
    live: bool


def _drop_acceptance(attempt_id):
    """The acceptance of ``attempt_id``'s refusal and who gave it.

    ``(None, None)`` when the refusal has none. The address is read only
    while the acceptance is live, the only time the page names who gave it.
    Whether it is live is the SQL lifetime check's answer, the one the guard
    and the worker use, so the page cannot disagree with them.
    """
    from django.db import connection

    from .accounts.actor_names import actor_names
    from .source.drop_models import SourceDropAcceptance

    if attempt_id is None:
        return None, None
    row = (
        SourceDropAcceptance.objects.filter(attempt_id=attempt_id)
        .values("id", "created_at", "expires_at", "actor_id")
        .first()
    )
    if row is None:
        return None, None
    with connection.cursor() as cursor:
        cursor.execute("SELECT public.stewardship_source_drop_acceptance_active_v1()")
        (live,) = cursor.fetchone()
    actor_id = row.pop("actor_id")
    status = DropAcceptanceStatus(**row, live=live == row["id"])
    if not status.live:
        return status, None
    # By name, linked to the user's Timeline (#2259); one query, as before.
    actor = actor_names([actor_id]).get(str(actor_id))
    return status, actor


def configured_fingerprint(configuration):
    """The configured backup key's fingerprint, or None when none is set.

    Raises ``ConfigError`` when the configured key cannot be read.
    """
    from parishkit.config import ConfigError

    from .accounts.backup_key import configured_key
    from .backup_sealing import SealError, parse_stored_key

    record = configured_key(configuration)
    if record is None:
        return None
    try:
        return parse_stored_key(record["values"]["settings"]["public_key"]).fingerprint
    except (SealError, KeyError, TypeError):
        # The applied configuration was validated when it was saved, so a key
        # that cannot be read is a damaged configuration: the page answers
        # 503 (a ConfigError), never 400, which would blame the request.
        raise ConfigError("The configured backup key cannot be read.") from None


def key_mismatch(configured, facts):
    """Whether ``backup_key_mismatch`` holds (admin-portal spec, "Backup key,
    one warning per cause").

    ``configured`` is ``configured_fingerprint``'s answer and ``facts`` a
    ``HealthFacts``. It holds only when the newest backup started after
    the configured key was activated and was sealed to another key. A
    backup reads its key as it starts (``backup.configured_recipient``), so
    the ordinary day between a key change and the next backup, and a
    backup already running when the key changed, are no problem.
    """
    return (
        configured is not None
        and facts.backup_fingerprint is not None
        and facts.backup_fingerprint != configured
        and (facts.key_set_at is None or facts.backup_started_at > facts.key_set_at)
    )


def _backup(configuration):
    """The newest backup: when it finished, whether it used the configured key,
    its size in bytes (database and files) and the version that took it."""
    from .jobs.backup_models import BackupRun

    newest = (
        BackupRun.objects.order_by("-completed_at", "-id")
        .values_list(
            "completed_at",
            "recipient_fingerprint",
            "database_bytes",
            "files_bytes",
            "application_version",
        )
        .first()
    )
    if newest is None:
        return None, None, None, None
    size, version = newest[2] + newest[3], newest[4]
    configured = configured_fingerprint(configuration)
    if configured is None:
        return newest[0], None, size, version
    return newest[0], configured == newest[1], size, version


@dataclass(frozen=True)
class BackupRequestStatus:
    """The newest Take a backup now request, and how the page words it.

    ``status`` is ``waiting``, ``held`` (a bulk Family send holds it),
    ``not_picked_up`` (it waited 30 minutes without being claimed),
    ``running``, ``did_not_finish`` (running for more than two hours, or
    settled so), ``finished``, ``failed`` or ``restored`` (expired by a
    restore): the stored state, read with the lapse rules request mode
    applies, so the page is right even before the next poll records them.
    """

    state: str
    status: str
    created_at: datetime
    held_at: datetime | None
    claimed_at: datetime | None
    finished_at: datetime | None
    failure_kind: str | None


def request_status(row, now):
    """Word a request row's state as the page shows it, at ``now``."""
    state = row["state"]
    if state == "waiting":
        since = max(row["created_at"], row["held_at"] or row["created_at"])
        if now - since > timedelta(minutes=30):
            return "not_picked_up"
        return "held" if row["held_at"] else "waiting"
    if state == "running" and now - row["claimed_at"] > timedelta(hours=2):
        return "did_not_finish"
    if state == "failed" and row["failure_kind"] == "did_not_finish":
        return "did_not_finish"
    if state == "expired":
        # A restore marks requests expired as of their own creation (the
        # backup runbook's restore step); request mode expires one only once
        # it has waited 30 minutes, which the page words as not picked up.
        if row["finished_at"] <= row["created_at"]:
            return "restored"
        return "not_picked_up"
    return state


def _backup_request(now):
    """The newest backup request's status, or None when there is none."""
    from .jobs.backup_models import BackupRequest

    row = (
        BackupRequest.objects.order_by("-created_at", "-id")
        .values(
            "state",
            "created_at",
            "held_at",
            "claimed_at",
            "finished_at",
            "failure_kind",
        )
        .first()
    )
    return request_from_row(row, now)


def request_from_row(row, now):
    """A request row's ``BackupRequestStatus`` at ``now`` (None stays None)."""
    if row is None:
        return None
    return BackupRequestStatus(status=request_status(row, now), **row)


@dataclass(frozen=True)
class DebugSwitchStatus:
    """The newest debug-off switch (ADM-13 PR 6, #530): when it was set, and
    when and by whom (``operator`` or ``administrator``) it was cleared.

    Who set it is not part of the read model's document: the page shows the
    Administrator's address from ``read_health``'s page values.
    """

    set_at: datetime
    cleared_at: datetime | None
    cleared_by: str | None

    @property
    def active(self):
        """Whether the switch is set now (not yet cleared)."""
        return self.cleared_at is None


def _debug_switch():
    """The newest debug-off switch and the address of who set it.

    ``(None, None)`` when no switch was ever set. The address is read only
    while the switch is set, the only time the page names who set it.
    """
    from .accounts.actor_names import actor_names
    from .jobs.debug_switch_models import DebugOffSwitch

    row = (
        DebugOffSwitch.objects.order_by("-set_at", "-id")
        .values("set_at", "cleared_at", "cleared_by", "actor_id")
        .first()
    )
    if row is None:
        return None, None
    actor_id = row.pop("actor_id")
    status = DebugSwitchStatus(**row)
    if not status.active:
        return status, None
    # By name, linked to the user's Timeline (#2259); one query, as before.
    actor = actor_names([actor_id]).get(str(actor_id))
    return status, actor


def offsite_copies(configuration):
    """The off-site copy status Home shows, or None when copies are not set up."""
    from .accounts.backup_destination import offsite_status

    return offsite_status() if offsite_set_up(configuration) else None


def _pause(campaign):
    """Who paused the campaign's email and why, for the page only.

    The reason is what an Administrator typed and the actor is a portal
    user, so neither is part of the read model's document.
    """
    from .accounts.actor_names import actor_names

    return {
        "reason": campaign.pause_reason,
        # By name, linked to the user's Timeline (#2259).
        "actor": actor_names([campaign.pause_actor_id]).get(
            str(campaign.pause_actor_id)
        ),
    }


def workgroup_missing(campaign, recorded_value):
    """The campaign's No-reminders WorkGroup name when ParishSoft has none by it.

    ``recorded_value`` is ``HealthFacts.workgroup``, the current snapshot's
    evidence as recorded. None when the campaign names no WorkGroup, when
    the newest refresh found it, or when no refresh has read the current
    name yet (#861): ``current_evidence``'s rule, on evidence already read.
    """
    from .source.workgroups import configured_name, evidence_for, valid_evidence

    if campaign is None:
        return None
    name = configured_name(campaign.active_configuration.values)
    if name is None:
        return None
    evidence = evidence_for(name, valid_evidence(recorded_value))
    return name if evidence is not None and not evidence["found"] else None


def _processes(rows, now):
    """The process lines, and the core services that have not reported.

    Two corrections to ``group_processes``, for the page, Home and /status
    alike (#3764): a background process that keeps restarting is not running,
    and a second process that its service no longer starts is left out. The
    page and Home also leave out a credential installer that this release does
    not start (#3901): its last record stays for a day after the upgrade.
    """
    rows = [
        row
        for row in rows
        if row["service"] != "credential-installer" or row["target"] in ROTATING_TARGETS
    ]
    lines = group_processes(rows, now)
    mains = {line.service: line for line in lines if line.process == "main"}
    processes = tuple(
        replace(line, running=False) if _keeps_restarting(line, rows, now) else line
        for line in lines
        if not _given_up(line, mains.get(line.service), now)
    )
    reported = {line.service for line in processes}
    return processes, tuple(
        service for service in CORE_SERVICES if service not in reported
    )


def _keeps_restarting(line, rows, now):
    """Whether a background process starts again and again (RESTART_STARTS)."""
    if line.service not in BACKGROUND_SERVICES or now - line.started_at > NOT_RUNNING:
        return False
    starts = sum(
        (row["service"], row["process"]) == (line.service, line.process)
        and now - row["started_at"] <= RESTART_WINDOW
        for row in rows
    )
    return starts >= RESTART_STARTS


def _given_up(line, main, now):
    """Whether a service's second process is one it no longer starts.

    Its last report is older than the service's main process, which has run
    long enough for a second one to have reported: the service was set to one
    process (``mail_consumers``). A main process ends itself when a second one
    that it did start exits or falls silent (``SiblingConsumer.check``), so
    this hides no fault.
    """
    return (
        line.process != "main"
        and main is not None
        and main.running
        and now - main.started_at > NOT_RUNNING
        and line.reported_at < main.started_at
    )


def failing_services(rows, now):
    """The background services with a process not running, or none that reported,
    and ``mail-halted`` while a running mail sender says that it is halted.

    The page's own rules, for /status (``outside_status``, #3764), so that the
    two cannot disagree. The sender's other waits end by themselves.
    """
    processes, missing = _processes(rows, now)
    stopped = {line.service for line in processes if not line.running} | set(missing)
    halted = any(line.running and line.sender_state == "halted" for line in processes)
    names = tuple(name for name in BACKGROUND_SERVICES if name in stopped)
    return names + (("mail-halted",) if halted else ())


def _runtime():
    """The web process's ``RuntimeHealth``, else None.

    The Admin command line runs these views without one, so there neither the
    Family form's speed nor the disk is known.
    """
    from django.conf import settings

    runtime = getattr(settings, "STEWARDSHIP_HEALTH_RUNTIME", None)
    return runtime if isinstance(runtime, RuntimeHealth) else None


def _speed():
    """How long the Family form took lately (``family_speed``), else None.

    One Valkey round trip within the counters' own 50 ms limits, and no SQL.
    """
    runtime = _runtime()
    return None if runtime is None else family_speed(runtime.counters, time())


def _disk():
    """The server's ``DiskSpace`` (#3768), without figures when not known."""
    runtime = _runtime()
    return DiskSpace() if runtime is None else runtime.disk_space()


def shared_inputs(configuration, facts, now, *, key_fallback=False):
    """``find_problems``'s inputs from ``HEALTH_SQL``'s facts, but ``refresh``.

    Home and the page both take them from here, so they cannot disagree.
    ``configuration`` carries the current campaign (``current_campaign``),
    already loaded with its settings. Every input comes from the facts or
    from the applied configuration, so none costs a query, but the loaded
    ParishSoft organization's name, read only while a refused organization
    is open (#1554), the counts of Families lost in a refresh, read only while
    that is (#4052), by how much the clock was set back, likewise (#4141), and
    the Family form's speed and the server's disk, which
    are not in the database (``_speed``, ``_disk``). A configured
    backup key that cannot be read raises ``ConfigError`` (the page's 503),
    unless ``key_fallback``: Home then lists ``backup_key_unchecked``.
    """
    from parishkit.config import ConfigError

    processes, missing = _processes(facts.rows, now)
    try:
        configured = configured_fingerprint(configuration)
        backup_key = "mismatch" if key_mismatch(configured, facts) else "matches"
    except ConfigError:
        if not key_fallback:
            raise
        backup_key = "unchecked"
    return {
        "mode": configuration.mode,
        "processes": processes,
        "missing": missing,
        "schema_current": facts.schema_current,
        "incidents": facts.incidents,
        "backup_at": facts.backup_at,
        "unrecorded": facts.unrecorded,
        "workgroup_missing": workgroup_missing(
            getattr(configuration, "current_campaign", None), facts.workgroup
        ),
        "reminders_scheduled": facts.reminders_scheduled,
        "backup_key": backup_key,
        "backup_request": request_from_row(facts.request, now),
        "offsite_set_up": offsite_set_up(configuration),
        "organization": _tenant_organization(facts.incidents),
        "key_unusable_at": _key_unusable(facts),
        "submit_failures": facts.submit_failures,
        "slack_failure": facts.slack_failure,
        "source_fault": facts.source_fault,
        "speed": _speed(),
        "disk": _disk(),
        "backup_bytes": facts.backup_bytes,
        "families_lost": _families_lost(facts.incidents, now),
        "clock_set_back": _clock_set_back(facts.incidents, now),
    }


def _key_unusable(facts):
    """When a backup was refused for its key, while no backup has finished
    since (admin-portal spec, Backups tile, #2548); else None."""
    refused = facts.key_unusable_at
    if refused is None or (facts.backup_at is not None and facts.backup_at >= refused):
        return None
    return refused


def _tenant_organization(incidents):
    """The loaded organization's name while its refusal is open, else None.

    One query, and only while ``source_tenant_mismatch`` is open, so a
    healthy page costs nothing more (#1554).
    """
    from .source.organization_names import loaded_organization_label

    if "source_tenant_mismatch" not in incidents:
        return None
    return loaded_organization_label()


def _families_lost(incidents, now):
    """The counts of Families lost while that incident is open, else None.

    One query, and only then (#4052). None too in the minute until the
    collector ends an incident whose Families are back.
    """
    from .source.families_lost import current_loss

    if FAMILIES_LOST_INCIDENT not in incidents:
        return None
    return current_loss(now)


def _clock_set_back(incidents, now):
    """By how much the clock was set back and until when, while that incident is
    open, else None (#4141). One query, and only then."""
    from .jobs.clock_health import shown_step

    if CLOCK_INCIDENT not in incidents:
        return None
    return shown_step(incidents[CLOCK_INCIDENT], now)


def offsite_set_up(configuration):
    """Whether off-site copies are set up (a ``backup`` integration exists)."""
    return any(
        record["values"]["kind"] == "backup"
        for record in configuration.active_configuration.canonical_document[
            "sections"
        ].get("integrations", [])
    )


def home_problems(configuration, now, refresh):
    """The System health problems Home counts (ADM-13 PR 2b).

    ``refresh`` is the ``FullRefreshStatus`` Home read with ``health=True``,
    which carries ``HEALTH_SQL``'s facts from the same statement, so the
    lines cost Home no query of their own. Returns the same ``Problem``
    values the page counts (``attention``), in its order. Unlike the page, Home does not
    fail when the configured backup key cannot be read; it lists that as a
    warning instead (``backup_key_unchecked``).
    """
    inputs = shared_inputs(configuration, refresh.health, now, key_fallback=True)
    return attention(
        find_problems(refresh=refresh, **inputs),
        accepted=refresh.health.change_accepted,
    )


def _clear_state(processes, now):
    """Clear the halt's state (``mail_halt_clear.ClearState``) while a running
    mail consumer reports Halted, else None (no section is drawn)."""
    if not any(line.running and line.sender_state == "halted" for line in processes):
        return None
    from .mail_halt_clear import clear_state

    return clear_state(now)


def _links_missing(configuration, campaign):
    """Whether the current Testing draft's Family links were not made (#205).

    Source promotion makes them in the run that records the draft's
    Families. Families recorded with no link generation means that step
    failed (its failure is in the logs), or that no refresh has promoted
    since the upgrade that brought it. Testing email waits until the next
    refresh that promotes makes them.
    """
    from .campaigns.credential_models import CampaignCredentialState

    return (
        configuration.mode == "testing"
        and campaign is not None
        and campaign.state == "draft"
        and campaign.active_token_generation_id is None
        and CampaignCredentialState.objects.filter(
            campaign=campaign,
            source_snapshot_id__isnull=False,
            population_dirty=False,
        ).exists()
    )


def read_health(store):
    """Read the System health model in one read-only snapshot.

    Returns ``(model, page)``, where ``page`` holds what only the page shows
    (the current campaign's identifier for its links, who paused delivery
    and why, who set the debug-off switch, which refusal the panel shows
    and who accepted it), or None while a restore is
    under review, when the page is withheld. The caller authorizes the
    reader before and after (the page's views).
    """
    from .accounts.configuration_installation import coherent_configuration
    from .accounts.sessions import database_now
    from .campaigns.models import Campaign
    from .campaigns.work_locks import read_transaction
    from .jobs.family_mail_dispatch import (
        DAILY_SEND_LIMIT,
        RESERVED_SENDS,
        daily_resume,
        daily_sends,
    )
    from .jobs.send_reads import read_progress
    from .source.loading import (
        snapshot_doubled_memberships,
        snapshot_organizations,
        snapshot_unlisted_giving,
    )
    from .source.refresh_status import full_refresh_status, refresh_schedule

    with read_transaction():
        configuration = coherent_configuration(store)
        if configuration.restore_review_required:
            return None
        campaign = None
        if configuration.current_campaign_id is not None:
            # refresh_schedule reads the campaign's zone from its settings.
            campaign = Campaign.objects.select_related("active_configuration").get(
                pk=configuration.current_campaign_id
            )
            configuration.current_campaign = campaign
        now = database_now()
        facts = _facts()
        inputs = shared_inputs(configuration, facts, now)
        processes, missing = inputs["processes"], inputs["missing"]
        refresh = full_refresh_status(refresh_schedule(configuration), now, notice=True)
        refused_at, refused_counts, refused_attempt = _refused(refresh.succeeded_at)
        drop_acceptance, accept_actor = _drop_acceptance(refused_attempt)
        fell_since = _fell_since(refresh.succeeded_at) if refused_attempt else ()
        backup_at, key_matches, backup_bytes, backup_version = _backup(configuration)
        retry_waiting, retry_waiting_other, next_retry_at = _retries(configuration.mode)
        daily_sent = daily_sends()
        daily_resume_at = daily_resume()
        progress = read_progress()
        # The campaign's pause, in either mode: Testing email can be paused
        # too (#531).
        paused = bool(campaign and campaign.delivery_paused)
        links_missing = _links_missing(configuration, campaign)
        offsite = offsite_copies(configuration)
        debug_switch, debug_actor = _debug_switch()
        page = {
            "campaign_id": None if campaign is None else campaign.pk,
            "pause": _pause(campaign) if paused else None,
            "debug_actor": debug_actor,
            "accept_actor": accept_actor,
            # Which refusal the panel shows, so an open Accept this change
            # once preview of another one is marked changed (live-status).
            "refused_attempt": refused_attempt,
            # Clear the halt (ADM-13 PR 4b): read only while a running mail
            # consumer reports Halted, so every other read adds no query.
            "clear_halt": _clear_state(processes, now),
            # A key that reaches several ParishSoft organizations (#1554):
            # the current snapshot's counts, for the ParishSoft panel only.
            "organizations": snapshot_organizations(),
            # Giving the current snapshot's load left out for a Member or
            # Family ParishSoft does not list (#2921), for the same panel.
            "unlisted_giving": snapshot_unlisted_giving(),
            # Ministry memberships ParishSoft holds more than once, which
            # that load joined into one (#4157), for the same panel.
            "doubled_memberships": snapshot_doubled_memberships(),
        }
    updates = update_status.read(now)
    update_facts = update_notes.home_facts(
        updates,
        update_policy.read(),
        offsite_set_up(configuration),
        update_policy.writable(),
    )
    model = SystemHealth(
        checked_at=now,
        mode=configuration.mode,
        problems=find_problems(refresh=refresh, **inputs),
        processes=processes,
        missing_services=missing,
        versions=tuple(sorted({line.version for line in processes if line.running})),
        schema_current=facts.schema_current,
        delivery_paused=paused,
        paused_at=campaign.paused_at if paused else None,
        **_send_facts(progress),
        retry_waiting=retry_waiting,
        retry_waiting_other=retry_waiting_other,
        next_retry_at=next_retry_at,
        daily_sent=daily_sent,
        # The share Family invitations, reminders and tests may use: the daily
        # limit less the sends kept for receipts, reports and alerts, as
        # family_mail_dispatch.over_daily_limit compares it.
        daily_limit=DAILY_SEND_LIMIT - RESERVED_SENDS,
        daily_resume_at=daily_resume_at,
        incidents=facts.incidents,
        refresh=refresh,
        refused_at=refused_at,
        refused_counts=refused_counts,
        backup_at=backup_at,
        backup_key_matches=key_matches,
        backup_bytes=backup_bytes,
        backup_version=backup_version,
        backup_request=inputs["backup_request"],
        offsite=offsite,
        debug_switch=debug_switch,
        drop_acceptance=drop_acceptance,
        links_missing=links_missing,
        rolled_back=updates.rolled_back,
        update_choice=update_facts["update_choice"],
        new_version=update_facts["new_version"],
        settings_fault=update_facts["settings_fault"],
        speed=inputs["speed"],
        disk=inputs["disk"],
        fell_since=fell_since,
    )
    return model, page


# ------------------------------------------------------- take a backup now

# A request in these page statuses is live: another cannot be made.
LIVE_REQUEST = frozenset({"waiting", "held", "running"})


@dataclass(frozen=True)
class BackupPreview:
    """What Take a backup now's preview states before the Administrator confirms.

    ``key`` becomes the request's identity, so a repeated confirmation
    returns the first request instead of making a second. ``backup_at`` and
    ``backup_bytes`` describe the newest backup, ``offsite`` whether
    off-site copies are set up, and ``held`` whether a bulk Family send is
    in progress, so the backup would wait for it.
    """

    key: object
    backup_at: datetime | None
    backup_bytes: int | None
    offsite: bool
    held: bool


def _admit_preview(caller, store):
    """An enabled Administrator who may view System health and configure,
    for an action's preview.

    Returns ``(principal, signed-in instant)``: the session's sign-in
    instant, of any age (``sessions.sign_in_instant``, #1547). The session
    is checked as the action will check it (for the command line, a live,
    full-scope automation session, which needs a transaction), but not
    recorded: a preview changes nothing, so it neither asks for ``--yes``
    nor reports a privileged use (#2779). The confirmation records both
    (``_record_action_row``).
    """
    from django.db import transaction

    from .accounts.sessions import sign_in_instant

    actor = _admit_requester(caller, store)
    with transaction.atomic():
        return actor, sign_in_instant(caller, record=False)


def _refusal(now):
    """Why a backup cannot be requested now, as a stored request, or None."""
    request = _backup_request(now)
    if request is not None and request.status in LIVE_REQUEST:
        return request
    return None


def preview_backup(caller, store):
    """Take a backup now's preview, for a signed-in Administrator.

    Refused (``StaleRecordError``) while a request is waiting or running.
    Reads only what the page reads; changes nothing.
    """
    from uuid import uuid4

    from .accounts.configuration_installation import coherent_configuration
    from .accounts.sessions import database_now
    from .campaigns.work_locks import read_transaction
    from .source.send_hold import family_send_active
    from .storage import StaleRecordError

    _admit_preview(caller, store)
    with read_transaction():
        configuration = coherent_configuration(store)
        if configuration.restore_review_required:
            raise StaleRecordError("No backup request during a restore review.")
        now = database_now()
        if _refusal(now) is not None:
            raise StaleRecordError("A backup request is already waiting or running.")
        backup_at, _, backup_bytes, _ = _backup(configuration)
        return BackupPreview(
            key=uuid4(),
            backup_at=backup_at,
            backup_bytes=backup_bytes,
            offsite=offsite_copies(configuration) is not None,
            held=family_send_active(),
        )


class ActionRefused(PermissionError):
    """The database refused a System health action for a reason other than an
    ended session (a missing grant, another login): the reader is told
    plainly, and the System logs record why."""


class BackupRequestRefused(ActionRefused):
    """The database refused a backup request (see ``ActionRefused``)."""


class DebugOffRefused(ActionRefused):
    """The database refused to set the debug-off switch (see ``ActionRefused``)."""


# The guards' words (0124, #1762) for a session that is no longer live at
# the write; since #1547 they no longer check its age.
SIGNED_OUT_REFUSAL = "requires a live Administrator session"


def _admit_requester(caller, store):
    """An enabled Administrator who may view System health and configure."""
    from .accounts.policy import Capability, allows
    from .accounts.sessions import authenticated_admin

    actor = authenticated_admin(caller, store=store, activity=True)
    if not (
        allows(actor, Capability.SYSTEM_LOGS) and allows(actor, Capability.CONFIGURE)
    ):
        raise PermissionError("System health's actions require an Administrator.")
    return actor


@dataclass(frozen=True)
class _ActionRow:
    """What differs between the guarded actions ``_record_action_row`` records:
    the row's model, its audit event and the words of each refusal."""

    model: object
    action: object
    other_actor: str
    busy: str
    refused: type


def _record_action_row(caller, store, kind, *, key, values=None, then=None):
    """Record one guarded action row; return ``(row, created)``.

    Shared by Take a backup now, Accept this change once and Turn off debug
    logging, whose rows' SQL guards make the same checks. The sign-in
    instant is read inside the row's transaction, so an automation
    session's check (``sessions.sign_in_instant``, which locks the session
    row and records its event) commits or rolls back with the row. The
    guard checks again, in the same transaction, that the session is live
    and bound to that instant, and its own one-at-a-time rule. A repeated
    confirmation with the same ``key`` returns the first row (``created``
    false). ``kind.action`` is recorded with the row as its subject.
    ``values`` are the row's own further columns
    (an acceptance's refusal and reviewed counts). ``then(row, actor)``,
    when given, runs after those events in the same transaction, only for a
    new row, so whatever it records commits or rolls back with the row (an
    acceptance acknowledges its refusal's critical problem).
    """
    from django.db import DatabaseError, IntegrityError, transaction

    from .accounts.sessions import SignInEnded, sign_in_instant
    from .audit.schemas import ActorKind, Outcome
    from .audit.services import record_action
    from .observability import emit_failure
    from .storage import StaleRecordError

    actor = _admit_requester(caller, store)
    session = caller.portal_session

    def first():
        """The row already recorded with this key, or None."""
        previous = kind.model.objects.filter(pk=key).first()
        if previous is not None and previous.actor_id != actor.identity:
            raise PermissionError(kind.other_actor)
        return previous

    try:
        with transaction.atomic():
            previous = first()
            if previous is not None:
                return previous, False
            signed_in = sign_in_instant(caller)
            row = kind.model.objects.create(
                id=key,
                actor_id=actor.identity,
                session_id=session.pk,
                authenticated_at=signed_in,
                **(values or {}),
            )
            record_action(
                kind.action,
                actor_kind=ActorKind.PORTAL_USER,
                actor_id=actor.identity,
                subject_id=row.pk,
                context={"outcome": Outcome.SUCCEEDED},
            )
            if then is not None:
                then(row, actor)
            return row, True
    except IntegrityError as error:
        # A simultaneous second click with the same key lost the race: it
        # returns the first row. Otherwise the guard's one-at-a-time (or,
        # for a backup, restore-review) refusal.
        previous = first()
        if previous is not None:
            return previous, False
        raise StaleRecordError(kind.busy) from error
    except DatabaseError as error:
        if getattr(error.__cause__, "sqlstate", None) != "42501":
            raise
        if SIGNED_OUT_REFUSAL in str(error):
            # The session ended since the check above: signing in helps.
            raise SignInEnded("Your sign-in has ended.") from error
        # Any other permission refusal (a missing grant, the wrong login)
        # is not the reader's to fix by signing in again: log it and say so.
        emit_failure(error)
        raise kind.refused(
            "The server refused this action; the System logs say why."
        ) from error


def _backup_kind():
    """Take a backup now's row, events and refusals, for ``_record_action_row``."""
    from .audit.schemas import Action
    from .jobs.backup_models import BackupRequest

    return _ActionRow(
        model=BackupRequest,
        action=Action.BACKUP_REQUESTED,
        other_actor="This backup request was made by another Administrator.",
        busy="A backup request is already waiting or running.",
        refused=BackupRequestRefused,
    )


def request_backup(caller, store, *, key):
    """Record one Take a backup now request; return ``(row, created)``.

    ``_record_action_row`` reads the sign-in in the request's transaction
    and records ``backup_requested``. The request's guard
    also refuses one while another is live or a restore is under review.
    """
    return _record_action_row(caller, store, _backup_kind(), key=key)


# ------------------------------------------------- turn off debug logging


@dataclass(frozen=True)
class DebugOffPreview:
    """What Turn off debug logging's preview states before the Administrator
    confirms (ADM-13 PR 6b).

    ``key`` becomes the switch's identity, so a repeated confirmation
    returns the first switch instead of being refused as already set.
    ``processes`` names the running processes with debug logging in effect.
    """

    key: object
    processes: tuple


def _debug_processes():
    """The running processes with debug logging in effect, in page order."""
    from .accounts.sessions import database_now

    processes, _ = _processes(_facts().rows, database_now())
    return tuple(line for line in processes if line.running and line.debug_logging)


def _switch_set():
    """Whether a debug-off switch is set now."""
    from .jobs.debug_switch_models import DebugOffSwitch

    return DebugOffSwitch.objects.filter(cleared_at__isnull=True).exists()


# The words of the refusal while a switch is set, from the page and the
# command line alike.
SWITCH_SET = "The debug-off switch is already set."


def preview_debug_off(caller, store):
    """Turn off debug logging's preview, for a signed-in Administrator.

    Refused (``StaleRecordError``) while the switch is set. Reads only what
    the page reads; changes nothing. Offered in Testing and Production
    alike (System health decision 3).
    """
    from uuid import uuid4

    from .campaigns.work_locks import read_transaction
    from .storage import StaleRecordError

    _admit_preview(caller, store)
    with read_transaction():
        if _switch_set():
            raise StaleRecordError(SWITCH_SET)
        return DebugOffPreview(
            key=uuid4(), processes=tuple(line.label for line in _debug_processes())
        )


def _debug_kind():
    """Turn off debug logging's row, events and refusals, for ``_record_action_row``."""
    from .audit.schemas import Action
    from .jobs.debug_switch_models import DebugOffSwitch

    return _ActionRow(
        model=DebugOffSwitch,
        action=Action.DEBUG_LOGGING_TURNED_OFF,
        other_actor="This debug-off switch was set by another Administrator.",
        busy=SWITCH_SET,
        refused=DebugOffRefused,
    )


def turn_off_debug(caller, store, *, key):
    """Set the debug-off switch; return ``(row, created)``.

    ``_record_action_row`` reads the sign-in in the switch's transaction
    and records ``debug_logging_turned_off``. The switch's guard
    (0078) also refuses one while another is set. Every process that
    reaches the database then turns its own debug logging off
    (``debug_switch``) on its next connection or status record.
    """
    return _record_action_row(caller, store, _debug_kind(), key=key)


# ------------------------------------------------- accept this change once

# The signed preview binding's salt and lifetime. The binding names the
# refusal and its counts as reviewed, so a confirmation can only accept
# what the Administrator saw; an older one is reviewed again. Its lifetime
# is the shared preview lifetime (admin-portal spec, "Preview lifetimes"):
# web.refusals.PREVIEW_MAX_AGE, not imported here because this module must
# stay importable before Django is set up; a test pins the two together.
ACCEPT_SALT = "parishkit.stewardship.system_health.accept"
ACCEPT_MAX_AGE = 15 * 60
# What a step answers while the refusal shown cannot be accepted any more
# (another refusal arrived, a full refresh promoted, it was accepted): the
# page says "This changed since you looked; review it again".
ACCEPT_CHANGED = "The refusal changed since it was reviewed."


@dataclass(frozen=True)
class AcceptPreview:
    """What Accept this change once's preview states before the Administrator
    ticks the box and confirms (ADM-13 PR 5b).

    ``token`` is the signed binding the confirmation posts: the new
    acceptance's key, the refused attempt and every recorded count as
    reviewed. ``counts`` are the refusal's ``DropCount`` values, in the
    panel's order; counts only. ``examples`` maps a failing count's measure
    to its example Families, ``(family_duid, family_name)`` pairs (ADM-13 PR
    5c): parish data, shown only to the Administrator on the page and never
    logged. The binding does not cover them: they only help the
    Administrator check the change. Nor does it cover ``ended``, the
    ``EndedMemberships`` to compare After with when only memberships fell
    (``only_memberships``), else None.
    """

    token: str
    attempt_id: object
    refused_at: datetime
    counts: tuple
    examples: dict = field(default_factory=dict)
    ended: object = None

    @property
    def failed(self):
        """The counts that fell too far."""
        return tuple(count for count in self.counts if count.failed)

    @property
    def rows(self):
        """Each count with what the page lists under it: ``(count, examples,
        expected)``. ``expected`` is whether a failing count gets examples at
        all (Families, Members and contacts do; ministries, rosters and funds
        do not), so the page can say when none are available."""
        from .source.drop_examples import EXAMPLE_MEASURES

        return tuple(
            (
                count,
                self.examples.get(count.measure, ()),
                count.failed and count.measure in EXAMPLE_MEASURES,
            )
            for count in self.counts
        )

    @property
    def expects_examples(self):
        """Whether any count that fell too far gets example Families, so
        the page explains them only when it can list some."""
        return any(expected for _, _, expected in self.rows)

    @property
    def only_memberships(self):
        """Whether the Ministry memberships alone fell too far, as they do the
        day after many end (#4239); the page then says what to compare. A count
        with nothing to compare can't fail, so it proves nothing: no sentence."""
        return [count.measure for count in self.failed] == ["roster"] and all(
            count.before is not None for count in self.counts
        )


class AcceptanceRefused(ActionRefused):
    """The database refused an acceptance (see ``ActionRefused``)."""


def _open_refusal():
    """The newest refusal, when it can be accepted now: ``(attempt, at,
    counts)``. Raises ``StaleRecordError`` (``ACCEPT_CHANGED``) when there
    is none, or it was accepted, or its acceptance lapsed, or it was an
    empty load. Runs in the caller's read snapshot; the guard checks again.

    "The newest refusal" is ``_refused``'s, as the page's panel shows it:
    the newest recorded drop count's attempt, unless a full refresh was
    promoted at or after it. The page passes the refresh status's last full
    success, which is that same promotion; here it is read directly
    (``_last_full_promotion``), so the preview needs no refresh status. The
    SQL lifetime check and guard use the same rule.
    """
    from .storage import StaleRecordError

    refused_at, counts, attempt = _refused(_last_full_promotion())
    acceptance, _ = _drop_acceptance(attempt)
    if accept_state(counts, acceptance) != "open":
        raise StaleRecordError(ACCEPT_CHANGED)
    return attempt, refused_at, counts


def _last_full_promotion():
    """When the newest full refresh was promoted, or None."""
    from django.db.models import Max

    from .source.snapshot_models import SourceSnapshot

    return SourceSnapshot.objects.filter(kind="full", state="promoted").aggregate(
        at=Max("promoted_at")
    )["at"]


def refused_run(task_id):
    """How the refused large change of the full refresh run ``task_id`` stands,
    or None when that run was not refused for one.

    Whether it was is the counts its attempt recorded with the refusal; what
    became of it is what this page shows (``_refused``, ``accept_state``), so
    the pages about a run (jobs.views, source.refresh_status) agree with the
    ParishSoft refresh panel they link (refresh-refused.html, #4451):
    ``settled`` once a full refresh finished after the newest refusal,
    ``newer`` when a later run was refused, ``accepted`` while this change is
    accepted, else ``open``.
    """
    from .source.drop_models import SourceDropCount

    mine = SourceDropCount.objects.filter(attempt__task_id=task_id, failed=True)
    attempts = set(mine.values_list("attempt_id", flat=True))
    if not attempts:
        return None
    _, counts, newest = _refused(_last_full_promotion())
    if newest is None:
        return "settled"
    if newest not in attempts:
        return "newer"
    acceptance, _ = _drop_acceptance(newest)
    return "accepted" if accept_state(counts, acceptance) == "accepted" else "open"


def accept_state(counts, acceptance):
    """Whether a refusal with these recorded ``counts`` and ``acceptance``
    (a ``DropAcceptanceStatus`` or None) can be accepted once, or why not;
    see ``SystemHealth.accept_state``. The page's button and the preview's
    check share it."""
    if not any(count.failed for count in counts):
        return "none"
    if acceptance is not None:
        return "accepted" if acceptance.live else "lapsed"
    if any(
        count.measure in {"family", "member"} and count.after == 0 for count in counts
    ):
        return "empty"
    return "open"


def _sign(actor, key, attempt, counts):
    """The preview binding for ``actor``'s acceptance ``key`` of ``attempt``."""
    from django.core import signing

    from .source.drop_acceptance import reviewed_counts

    return signing.dumps(
        {
            "key": str(key),
            "actor": str(actor.identity),
            "attempt": str(attempt),
            "counts": reviewed_counts(counts),
        },
        salt=ACCEPT_SALT,
    )


def _signer(caller, store):
    """Who is confirming, read only to check the binding is theirs; the
    action's own admission (``_record_action_row``) checks the Administrator."""
    from .accounts.sessions import authenticated_admin

    return authenticated_admin(caller, store=store, read_only=True)


def _unsign(actor, token):
    """The binding's ``(key, attempt, counts)``, for ``actor`` only.

    An expired binding is ``StaleRecordError`` (review it again); an altered
    one, or another Administrator's, is ``ValueError``.
    """
    from uuid import UUID

    from django.core import signing

    from .storage import StaleRecordError

    try:
        value = signing.loads(token, salt=ACCEPT_SALT, max_age=ACCEPT_MAX_AGE)
    except signing.SignatureExpired:
        raise StaleRecordError(ACCEPT_CHANGED) from None
    except (signing.BadSignature, TypeError, ValueError):
        raise ValueError("The preview token is not valid.") from None
    try:
        key, attempt = UUID(value["key"]), UUID(value["attempt"])
        if value["actor"] != str(actor.identity) or type(value["counts"]) is not dict:
            raise ValueError
    except (KeyError, TypeError, ValueError):
        raise ValueError("The preview token is not valid.") from None
    return key, attempt, value["counts"]


@dataclass(frozen=True)
class EndedMemberships:
    """The Ministry roster entries of the data in use, and how many of them had
    an end date that had passed on ``day``, when the refresh was refused
    (#4463)."""

    total: int
    passed: int
    day: date

    @property
    def left(self):
        """About how many a refresh should still find."""
        return self.total - self.passed


# Each entry's own end date; its last day still counts, as on Memberships to
# renew and Finish the campaign.
ENDED_SQL = """
SELECT count(*),
    count(*) FILTER (WHERE (payload.canonical::jsonb->>'endDate')::date<%s)
FROM public.stewardship_source_current pointer
JOIN public.stewardship_snapshot_roster rm ON rm.snapshot_id=pointer.snapshot_id
JOIN public.stewardship_source_roster payload ON payload.id=rm.payload_id
WHERE pointer.singleton
"""


def _ended_memberships(refused_at):
    """The ``EndedMemberships`` by the day of ``refused_at`` in the campaign's
    time zone (the parish's without a campaign).

    ParishSoft stops sending a membership once its end date has passed, so
    ``left`` is what After should be about: the page itself gave no number to
    compare it with. The refused load isn't kept, so nobody can say which
    entries it missed.
    """
    from zoneinfo import ZoneInfo

    from django.db import connection

    from .accounts.runtime_models import SystemConfiguration
    from .web.dates import parish_zone

    zone = SystemConfiguration.objects.values_list(
        "current_campaign__active_configuration__timezone", flat=True
    ).first()
    day = refused_at.astimezone(ZoneInfo(zone or parish_zone())).date()
    with connection.cursor() as cursor:
        cursor.execute(ENDED_SQL, [day])
        return EndedMemberships(*cursor.fetchone(), day)


def _accept_preview(actor):
    """The preview of accepting the newest refusal, in one read snapshot."""
    from uuid import uuid4

    from .campaigns.work_locks import read_transaction
    from .source.drop_examples import shown_examples

    with read_transaction():
        attempt, refused_at, counts = _open_refusal()
        preview = AcceptPreview(
            token=_sign(actor, uuid4(), attempt, counts),
            attempt_id=attempt,
            refused_at=refused_at,
            counts=counts,
            examples=shown_examples(attempt),
        )
        if preview.only_memberships:
            ended = _ended_memberships(refused_at)
            preview = replace(preview, ended=ended)
    return preview


def preview_acceptance(caller, store):
    """Accept this change once's preview, for a signed-in Administrator
    (the page's step). Changes nothing.

    Refused (``StaleRecordError``) while the newest refusal cannot be
    accepted: none is shown, it was accepted already (live or lapsed), or
    it was a load with no Families or no Members.
    """
    actor, _ = _admit_preview(caller, store)
    return _accept_preview(actor)


def _accept_kind():
    """Accept this change once's row, events and refusals (``_record_action_row``)."""
    from .audit.schemas import Action
    from .source.drop_models import SourceDropAcceptance

    return _ActionRow(
        model=SourceDropAcceptance,
        action=Action.SOURCE_DROP_ACCEPTED,
        other_actor="This change was accepted by another Administrator.",
        # Every guard refusal that is not about the sign-in (the refusal is
        # no longer the newest, a full refresh promoted, the counts differ,
        # another acceptance is live, this refusal was accepted before).
        busy=ACCEPT_CHANGED,
        refused=AcceptanceRefused,
    )


def _request_refresh(caller, service, key):
    """Ask for a full refresh after an acceptance, as **Refresh now** does.

    The command is keyed by the acceptance's own key, so a repeated
    confirmation joins the same request. Returns the run's root task, or
    None when the request could not be recorded now, for any reason (the
    ParishSoft settings, the Administrator's access, the database): it runs
    only after the acceptance committed, which stands either way, and the
    next full refresh, scheduled or asked for, uses it. So every failure is
    logged and absorbed here, and the page and the command report the
    acceptance instead of a refusal that would read as "nothing accepted".
    """
    from .accounts.refresh_views import request_manual_refresh
    from .accounts.sessions import authenticated_admin
    from .observability import emit_failure

    try:
        actor = authenticated_admin(caller, store=service.store, read_only=True)
        receipt = request_manual_refresh(caller, service, actor, key)
    except Exception as error:  # noqa: BLE001 - the acceptance already stands
        emit_failure(error, level=logging.WARNING, name_class=True)
        return None
    return receipt.task_root_id


def _refusal_events(attempt_id):
    """The CRITICAL log entries the refusal of ``attempt_id`` recorded for
    its problem: the events the registry maps to
    ``source_destructive_change`` (``banner_events``). The worker writes one,
    naming the refused task, in the refusal's own transaction
    (``source.failures``), so they are exactly the entries any preview of
    that refusal could show. Ids only; whether each is still inside the
    banner's window and unacknowledged is ``critical_events.acknowledge``'s
    to check."""
    from .audit.models import OperationalLog
    from .source.refresh_models import SourceRefreshAttempt

    task = (
        SourceRefreshAttempt.objects.filter(pk=attempt_id)
        .values_list("task_id", flat=True)
        .first()
    )
    if task is None:
        return []
    return list(
        OperationalLog.objects.filter(
            level="CRITICAL",
            event__in=banner_events("source_destructive_change"),
            context__task_id=str(task),
        ).values_list("id", flat=True)
    )


def _acknowledge_refusal(service, actor, row):
    """Acknowledge, for ``actor``, the critical problem the accepted refusal
    raised, inside the acceptance's transaction (``_record_action_row``'s
    ``then``).

    Accepting the change once is the Administrator's answer to that
    problem, so the critical-problems banner should not ask for it again.
    Only that refusal's own entries are acknowledged, through the banner's
    shared ``acknowledge_now`` with its ``critical_events_acknowledged``
    event, whose subject is the acceptance; any other critical problem,
    an earlier refusal's included, stays until it is acknowledged itself.

    The acknowledgement is a courtesy to the banner, never a condition of
    the acceptance: a configuration refusal (a restore under review) or a
    permission refusal (SQLSTATE 42501, a missing grant) is logged and the
    acceptance stands. ``acknowledge_now`` runs in its own savepoint, so
    the failure leaves the acceptance's transaction usable; the banner
    keeps the entry for an Administrator to acknowledge by hand.
    """
    from django.db import DatabaseError

    from parishkit.config import ConfigError

    from .accounts.critical_event_views import acknowledge_now
    from .observability import emit_failure

    ids = _refusal_events(row.attempt_id)
    if not ids:
        return
    try:
        acknowledge_now(service, actor, ids, subject_id=row.pk)
    except ConfigError as error:
        emit_failure(error, level=logging.WARNING, name_class=True)
    except DatabaseError as error:
        if getattr(error.__cause__, "sqlstate", None) != "42501":
            raise
        emit_failure(error, level=logging.WARNING, name_class=True)


def accept_change(caller, service, *, token):
    """Record one acceptance of the reviewed refusal and ask for a full
    refresh; return ``(row, created, refresh)``.

    ``token`` is the preview's signed binding (``_unsign``): its key becomes
    the acceptance's identity, so a repeated confirmation returns the first
    acceptance (``created`` false) and joins the same refresh. The counts
    copied are the ones the Administrator reviewed; the acceptance's guard
    (0080) refuses them unless they still equal the recorded ones and the
    refusal is still the newest with nothing accepted, which this answers
    as ``StaleRecordError`` (``ACCEPT_CHANGED``). ``_record_action_row`` reads
    the sign-in in the row's transaction and records
    ``source_drop_accepted``. ``refresh`` is the requested full refresh's
    root task, or None (``_request_refresh``); nothing after the acceptance
    commits raises. A new acceptance also acknowledges its refusal's
    critical problem in its own transaction (``_acknowledge_refusal``); a
    repeat, or a refused or expired confirmation, acknowledges nothing.
    """
    key, attempt, counts = _unsign(_signer(caller, service.store), token)
    row, created = _record_action_row(
        caller,
        service.store,
        _accept_kind(),
        key=key,
        values={"attempt_id": attempt, "counts": counts},
        then=lambda row, actor: _acknowledge_refusal(service, actor, row),
    )
    return row, created, _request_refresh(caller, service, key)


# ------------------------------------------------- allow debug logging again


# The words of the refusal in Production, where only the server operator
# clears the switch (System health decision 3), from the page and the
# command line alike; the switch's guard (0088) says the same.
TESTING_ONLY = "Only the server operator clears the debug-off switch in Production."
# The words of the refusal while no switch is set (or another Administrator,
# or the server operator, has already cleared the one named).
SWITCH_CLEARED = "The debug-off switch is not set."


class DebugAllowProduction(ActionRefused):
    """Allow debug logging again outside Testing mode: only the server
    operator clears the debug-off switch there (decision 3)."""


class DebugAllowRefused(ActionRefused):
    """The database refused to clear the debug-off switch for another
    reason (see ``ActionRefused``)."""


@dataclass(frozen=True)
class DebugAllowPreview:
    """What Allow debug logging again's preview states before the
    Administrator confirms (ADM-13 PR 6c).

    ``key`` is the set switch's identity, which the confirmation clears,
    so a repeated confirmation returns that switch instead of being
    refused; ``set_at`` is when it was set.
    """

    key: object
    set_at: datetime


def _require_testing(store):
    """Refuse (``DebugAllowProduction``) unless the global mode is Testing."""
    from .accounts.configuration_installation import coherent_configuration

    if coherent_configuration(store).mode != "testing":
        raise DebugAllowProduction(TESTING_ONLY)


def _set_switch():
    """The debug-off switch set now, or None."""
    from .jobs.debug_switch_models import DebugOffSwitch

    return DebugOffSwitch.objects.filter(cleared_at__isnull=True).first()


def preview_debug_allow(caller, store):
    """Allow debug logging again's preview, for a signed-in Administrator
    in Testing mode.

    Refused in Production (``DebugAllowProduction``) and while no switch is
    set (``StaleRecordError``). Reads only; changes nothing.
    """
    from .campaigns.work_locks import read_transaction
    from .storage import StaleRecordError

    _admit_preview(caller, store)
    with read_transaction():
        _require_testing(store)
        switch = _set_switch()
        if switch is None:
            raise StaleRecordError(SWITCH_CLEARED)
        return DebugAllowPreview(key=switch.pk, set_at=switch.set_at)


def allow_debug(caller, store, *, key):
    """Clear the debug-off switch ``key`` in Testing; return ``(row, created)``.

    The Administrator's clear (``cleared_by`` ``administrator``) is one
    UPDATE of the switch, in a transaction that also reads the sign-in
    (``sessions.sign_in_instant``, whose automation-session check commits
    or rolls back with it) and records ``debug_logging_allowed``
    naming the switch. The
    switch's guard (0088, 0114) checks again that the mode is Testing, the
    Administrator has a live session and the switch is cleared once. A repeat
    for a switch this Administrator already cleared returns it (``created`` false); one
    cleared by someone else, or a race lost to another clear, is refused
    as stale. An unknown ``key`` is a ``ValueError``.
    """
    from django.db import DatabaseError, transaction
    from django.db.models.functions import Now

    from .accounts.sessions import SignInEnded, sign_in_instant
    from .audit.schemas import Action, ActorKind, Outcome
    from .audit.services import record_action
    from .jobs.debug_switch_models import DebugOffSwitch
    from .observability import emit_failure
    from .storage import StaleRecordError

    actor = _admit_requester(caller, store)

    def cleared():
        """The switch if this Administrator already cleared it, None while
        it is still set; refused when unknown or cleared by another."""
        row = DebugOffSwitch.objects.filter(pk=key).first()
        if row is None:
            raise ValueError("No debug-off switch has this key.")
        if row.cleared_at is None:
            return None
        if row.cleared_by == "administrator" and row.cleared_actor_id == actor.identity:
            return row
        raise StaleRecordError(SWITCH_CLEARED)

    try:
        with transaction.atomic():
            _require_testing(store)
            row = cleared()
            if row is not None:
                return row, False
            sign_in_instant(caller)
            # The guard sets the clear time from the database clock.
            changed = DebugOffSwitch.objects.filter(
                pk=key, cleared_at__isnull=True
            ).update(
                cleared_at=Now(),
                cleared_by="administrator",
                cleared_actor_id=actor.identity,
            )
            if not changed:
                # Another clear committed first (READ COMMITTED re-reads it).
                row = cleared()
                if row is None:
                    raise StaleRecordError(SWITCH_CLEARED)
                return row, False
            record_action(
                Action.DEBUG_LOGGING_ALLOWED,
                actor_kind=ActorKind.PORTAL_USER,
                actor_id=actor.identity,
                subject_id=key,
                context={"outcome": Outcome.SUCCEEDED},
            )
            return DebugOffSwitch.objects.get(pk=key), True
    except DatabaseError as error:
        if getattr(error.__cause__, "sqlstate", None) != "42501":
            raise
        if SIGNED_OUT_REFUSAL in str(error):
            # The session ended since the check above: signing in helps.
            raise SignInEnded("Your sign-in has ended.") from error
        if "in Production" in str(error):
            # The mode changed since the check above.
            raise DebugAllowProduction(TESTING_ONLY) from error
        emit_failure(error)
        raise DebugAllowRefused(
            "The server refused this action; the System logs say why."
        ) from error
