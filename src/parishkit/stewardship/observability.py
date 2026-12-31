"""Redacted operational logging before campaign-specific audit schemas land."""

import copy
import logging
import os
import re
import sys
import traceback
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime
from enum import StrEnum
from urllib.parse import parse_qsl
from uuid import UUID, uuid4

from parishkit.logging import JsonLogFormatter, log_extra, setup_logging
from parishkit.stewardship.audit.refusal_context import is_clean


class Event(StrEnum):
    """Reviewed event names; arbitrary user text is never an operational message."""

    CONFIG_REJECTED = "configuration_rejected"
    CONFIG_MISMATCH = "configuration_digest_mismatch"
    STARTUP_REJECTED = "startup_rejected"
    STARTUP_VALIDATED = "startup_validated"
    # An online service began waiting at startup for its database (#541):
    # logged once per process at INFO, with the limit and the seconds already
    # spent, and the line that ends the wait says how long it took. Process
    # log only. A wait that runs out is a task_timed_out line instead. The
    # scheduler logs the same pair, with a ``reason`` and no limit, while a
    # new site's setup is not finished (#3826).
    STARTUP_WAITING = "startup_waiting"
    STARTUP_WAIT_ENDED = "startup_wait_ended"
    # A process started with debug logging on (#546): its lines keep free
    # text and tracebacks, which can hold personal data. Logged at WARNING
    # next to startup_validated, fixed text only; the System health page's
    # debug logging panel is where an Administrator sees it (ADM-13).
    DEBUG_LOGGING_ENABLED = "debug_logging_enabled"
    # System health's debug-off switch turned this process's debug logging
    # off (ADM-13, #530; see debug_switch). WARNING, process log only.
    DEBUG_LOGGING_SWITCHED_OFF = "debug_logging_switched_off"
    # A scheduled full ParishSoft refresh falls inside a Production
    # reminder's lead window (#584; see FailureKind.REFRESH_IN_LEAD_WINDOW,
    # which it carries). Configuration advice at WARNING, process log only;
    # never an operational incident.
    REFRESH_LEAD_WINDOW_CONFLICT = "refresh_lead_window_conflict"
    REQUEST_COMPLETED = "request_completed"
    REPORT_AUDIT_FAILED = "report_audit_failed"
    REPORT_SHAPING_FAILED = "report_shaping_failed"
    TASK_STARTED = "task_started"
    TASK_COMPLETED = "task_completed"
    TASK_FAILED = "task_failed"
    FACT_DRIFT = "fact_drift"
    DELIVERY_UNKNOWN = "delivery_unknown"
    BOUNDARY_LAG = "campaign_boundary_lag"
    DUE_WORK_LAG = "due_work_lag"
    PRODUCTION_CLEANUP_FAILED = "production_cleanup_failed"
    SOURCE_INVALID = "source_refresh_invalid"
    SOURCE_RETENTION_SKIPPED = "source_retention_skipped"
    SOURCE_TENANT_MISMATCH = "source_tenant_mismatch"
    SOURCE_DESTRUCTIVE_CHANGE = "source_destructive_change"
    SOURCE_MEMBER_UNUSABLE = "source_member_unusable"
    # A ParishSoft Ministry name had to be repaired for display (#341); the
    # line carries the Ministry's DUID only, never the name itself.
    SOURCE_MINISTRY_NAME_REPAIRED = "source_ministry_name_repaired"
    SOURCE_HELD = "source_refresh_held"
    # A scheduled ParishSoft refresh waits for a go-live attempt (#462). Its
    # own name, so the bulk-send hold's evidence never counts it.
    GO_LIVE_REFRESH_HELD = "go_live_refresh_held"
    # The go-live producer's request was refused for lack of authority (#462).
    GO_LIVE_STEP_REFUSED = "go_live_step_refused"
    # The go-live producer stopped for an attempt: its preparations ran out or
    # its refresh hold ended (#462).
    GO_LIVE_SEQUENCING_STOPPED = "go_live_sequencing_stopped"
    SOURCE_CREDENTIAL_FAILED = "source_credential_failed"
    SOURCE_PROVIDER_FAILED = "source_provider_failed"
    MAIL_PROVIDER_FAILED = "mail_provider_failed"
    INSTALLER_REQUEST_FAILED = "installer_request_failed"
    # A worker or mail-dispatch admitted without a setup credential drains and
    # exits once setup completes, so Compose restarts it with every handler
    # (#2228); INFO, process log only, with its ``reason``.
    CONSUMER_READMISSION = "consumer_readmission"
    HANDOFF_KEY_MISMATCH = "credential_handoff_key_mismatch"
    AUTHENTICATION_LIMITS_WEAKENED = "authentication_limits_weakened"
    AUTH_HEALTH_FAILED = "authentication_health_observation_failed"
    # Work stopped by a time limit (#293): what was stopped, after how long.
    TASK_TIMED_OUT = "task_timed_out"
    HELPER_TIMED_OUT = "helper_timed_out"
    WORK_BUDGET_REACHED = "work_budget_reached"
    TASK_LEASE_LOST = "task_lease_lost"
    # A Family sign-in or form issuance could not record its engagement row
    # (#477); the request itself went ahead and the funnel undercounts it.
    FAMILY_ENGAGEMENT_FAILED = "family_engagement_failed"
    # A process could not write its service status record (ADM-13); it goes
    # on working, and the System health page shows it as out of date.
    SERVICE_STATUS_FAILED = "service_status_failed"
    # A problem that had opened an operational incident has ended (#633):
    # written by the database when the incident resolves, linking back to the
    # entry that opened it. Durable log only.
    INCIDENT_RECOVERED = "incident_recovered"
    # Web has not answered three liveness checks in a row, a minute apart
    # (#392 L1): written by the web health trigger from the scheduler's
    # probe, CRITICAL, once per failed minute; opens the web_unhealthy
    # incident.
    WEB_UNHEALTHY = "web_unhealthy"
    # An Admin command-line command failed unexpectedly after admission
    # (#617): one durable ERROR entry with what failed, its category and the
    # command's catalog name, written by admin_cli on the web login.
    ADMIN_COMMAND_FAILED = "admin_command_failed"
    # An address follow-up recorded an address refused permanently in its
    # outcome but could not set it aside as a recipient refusal (#1201): one
    # durable CRITICAL entry, written by mail dispatch, naming only the
    # email and how many addresses. The critical-problems banner and System
    # health show it until an Administrator acknowledges it.
    RETRY_REFUSAL_UNRECORDED = "retry_refusal_unrecorded"
    # A backup refused because no admitted backup encryption key is
    # installed (#2548; operations "Sealed backup files"): one durable
    # CRITICAL entry, written best-effort by the backup worker, so an
    # incident opens at once rather than a day later as overdue.
    BACKUP_KEY_UNUSABLE = "backup_key_unusable"
    # A Family's submit ended in an internal error (#3317): one process-log
    # ERROR line for each, and one durable CRITICAL entry for each Family
    # while its failure is current, written by web (responses.
    # submit_failures); opens the family_submit_failed incident.
    FAMILY_SUBMIT_FAILED = "family_submit_failed"
    # An Admin page request or pk-admin command whose input was refused
    # (#1403): one process-log line for every refusal, and a durable entry
    # at INFO or WARNING naming the signed-in user, under a per-actor cap
    # (audit.refusals). Its context is closed (audit.refusal_context).
    ADMIN_INPUT_REFUSED = "admin_input_refused"
    UNSTRUCTURED = "unstructured_log_suppressed"


class FailureKind(StrEnum):
    """Safe operational categories, never exception text or credential values."""

    # How a web liveness probe failed (#392 L1, jobs.web_health): no answer
    # in time, no connection (or no such host), or an answer other than 200
    # "ok".
    WEB_PROBE_TIMEOUT = "web_probe_timeout"
    WEB_UNREACHABLE = "web_unreachable"
    WEB_BAD_RESPONSE = "web_bad_response"
    # Which part made /status answer "not ok", that it could not tell of a
    # mail outage (which leaves the answer as it is), or that all is well again
    # (#3764, outside_status): process log only, once for each change, riding
    # on request_completed because event names are mirrored in SQL.
    STATUS_DATABASE = "outside_status_database_unavailable"
    STATUS_VALKEY = "outside_status_valkey_unavailable"
    STATUS_WORKER = "outside_status_worker_stopped"
    STATUS_SCHEDULER = "outside_status_scheduler_stopped"
    STATUS_MAIL_SENDER = "outside_status_mail_sender_stopped"
    STATUS_MAIL_HALTED = "outside_status_mail_sender_halted"
    STATUS_MAIL_OUTAGE = "outside_status_mail_outage_lasts"
    STATUS_OUTAGE_UNREAD = "outside_status_mail_outage_unread"
    STATUS_DISK = "outside_status_disk_nearly_full"
    STATUS_HUNG = "outside_status_check_hung"
    STATUS_OK_AGAIN = "outside_status_ok_again"
    # Web could not read the server's free disk space, or can again (#3768,
    # disk_space): process log only, once for each change, like the above.
    DISK_UNREAD = "disk_space_unread"
    DISK_READ_AGAIN = "disk_space_read_again"

    DATABASE = "database_unavailable"
    # The database answered but a constraint or guard refused the statement
    # (see _GUARD_REFUSALS); not an outage. It may clear on retry (an expired
    # lease, an unreleased gate) or need a look at the data or the code.
    DATABASE_REFUSED = "database_write_refused"
    LIMITER = "authentication_limiter_unavailable"
    CREDENTIAL = "credential_unavailable"
    CONFIGURATION = "configuration_unavailable"
    FILESYSTEM = "filesystem_unavailable"
    # A handler's admission refused a task's claim or effect on purpose
    # (#1659), such as while Family mail is paused or stopped: an expected
    # state logged at INFO, never a failure of the filesystem or anything
    # else. See jobs.storage.TaskNotAdmitted.
    TASK_NOT_ADMITTED = "task_not_admitted"
    # A handler's admission refused any other task transition (complete,
    # fail, retry, cancel, lease expiry, recovery): an invariant violation
    # still logged at ERROR. See jobs.storage.TransitionNotAdmitted.
    TASK_TRANSITION_REFUSED = "task_transition_refused"
    UNEXPECTED = "unexpected_failure"
    # Operator refusals the runbooks name. The formatter drops free text, and
    # Event names are mirrored by a SQL constraint, so these ride on the
    # reviewed startup_rejected event as categories instead.
    BACKUP_DUMP = "backup_dump_failed"
    BACKUP_REQUIRED = "upgrade_backup_required"
    # pk-restore step 7's database-grants --after-restore (#235): the
    # restored set's load evidence stood in for the recent-backup rule.
    # WARNING, process log only (the set's name is in the result).
    BACKUP_WAIVED_AFTER_RESTORE = "upgrade_backup_waived_after_restore"
    # A set was taken but not copied to the off-site Drive folder.
    BACKUP_OFFSITE = "backup_offsite_failed"
    # The off-site uploader (#235) found a copy on record named more than
    # CLOCK_SKEW after the database's time (a clock that jumped) and left it
    # out of "newer than the newest copy"; its output names the set.
    BACKUP_OFFSITE_FUTURE_COPY = "backup_offsite_future_copy"
    # A backup sealed to a different public key than the previous run did.
    BACKUP_RECIPIENT_CHANGED = "backup_recipient_changed"
    # A backup refused before writing anything: the configured key, or the
    # installed backup_data file, holds no admitted ML-KEM-1024 key (#2548).
    BACKUP_KEY_UNUSABLE = "backup_key_unusable"
    # A local set's sealed file no longer matches the SHA-256 its manifest
    # recorded, so it is not copied off-site.
    BACKUP_SET_MISMATCH = "backup_set_mismatch"
    # Backup retention skipped a run because the clock looked wrong: the
    # newest set is days after the one before it, or a set is dated after
    # the clock.
    BACKUP_RETENTION_GAP = "backup_retention_paused_gap"
    BACKUP_RETENTION_FUTURE = "backup_retention_paused_future_set"
    # Backup retention skipped a run because an off-site copy held the copy
    # lock (#235): INFO, or WARNING once four or more complete sets are
    # already past the prune point. Process log only.
    BACKUP_RETENTION_PAUSED_COPY = "backup_retention_paused_copy"
    # A scheduled backup did not start because an upgrade held the upgrade
    # lock (#3622): the upgrade had just taken its own backup. INFO, process
    # log only. Request mode stays silent: its request waits for a poll
    # after the upgrade, as it does for any held lock.
    BACKUP_SKIPPED_UPGRADE = "backup_skipped_upgrade"
    # A backup run, as it started, removed one directory an earlier failed
    # run left without a manifest (#2704): INFO, one line per directory,
    # process log only.
    BACKUP_FAILED_SET_REMOVED = "backup_failed_set_removed"
    # A backup run started its dump and archive again because a file in the
    # configuration or the credentials tree disappeared or changed, or the
    # database's active configuration version did, before the archive was
    # whole (#3805): INFO, one line per restart, process log only.
    BACKUP_RESTARTED_CONFIG = "backup_restarted_config_changed"
    BACKUP_RESTARTED_CREDENTIALS = "backup_restarted_credentials_changed"
    # A new integration key has been installed for a while but not selected,
    # so its consumers hold their work (#307 M1); it needs an Administrator.
    CREDENTIAL_SWITCH_UNFINISHED = "credential_switch_unfinished"
    # A consumer still cannot pick up a credential installed for it 10
    # minutes ago (#2228, operations "Setup credential pickup"): its mounted
    # file is missing, unreadable, different or would fail re-admission.
    CREDENTIAL_PICKUP_OVERDUE = "credential_pickup_overdue"
    # A refused Admin automation session use (ADM-11): an unknown secret, a
    # host mismatch or a command session's key presented to the web. The
    # detail is the automation notice and audit event, never the secret.
    AUTOMATION_REFUSED = "automation_session_refused"
    # No ParishSoft data was left to read Family head emails from (#604): the
    # directory's or an export's captured source was compacted and, for an
    # export, there is no current promoted source either.
    HEAD_EMAILS_UNAVAILABLE = "directory_head_emails_unavailable"
    # A scheduled ParishSoft full refresh falls inside the lead window in
    # which the bulk Family send prepares a Production reminder (BG-12,
    # #447): its promotion would pause that preparation until the Family
    # population is rebuilt. Warned once per scheduler process for each
    # campaign and configuration on refresh_lead_window_conflict (#584).
    REFRESH_IN_LEAD_WINDOW = "full_refresh_in_lead_window"
    # The database's refresh-tick guard refused the schedule-change catch-up
    # full refresh (#632): only that request was rolled back, and the
    # scheduler's other refreshes still run. Logged once per scheduler
    # process for each catch-up slot, riding on startup_validated; not a
    # failed refresh.
    REFRESH_CATCH_UP_REFUSED = "refresh_catch_up_refused"
    # The database's slot decision guard refused a scheduler's skip or hold
    # record (#632): only that record was rolled back. Logged once per
    # scheduler process for each slot, like a refused catch-up.
    REFRESH_DECISION_REFUSED = "refresh_decision_refused"
    # The campaign's Reminder WorkGroup (#861) names no ParishSoft Family
    # WorkGroup, so no Family's Reminders are skipped. Warned on each refresh
    # that reads it, riding on the refresh's reviewed task_started event.
    REMINDER_WORKGROUP_MISSING = "reminder_workgroup_missing"
    # The campaign's Families rule (#1393) chose a Family group the refresh's
    # ParishSoft group lookup does not have, so that group matches no Family.
    # Warned on each refresh that applies the rule, riding on the refresh's
    # reviewed task_started event; the group's name stays in the load
    # evidence, never in the log line.
    CAMPAIGN_FAMILY_GROUP_MISSING = "campaign_family_group_missing"
    # A full load could not read the Families' Registration dates (#3306), so
    # each Family keeps the one it had. The load goes on; the line rides on
    # its reviewed task_started event and names the error's type.
    REGISTRATION_DATES_UNREAD = "registration_dates_unread"
    # ``pk-stewardship load-check`` stopped because something it measures
    # changed under it (#633): the ParishSoft data, the Testing Family
    # portal, or the campaign. Each says to run the check again.
    LOAD_CHECK_SOURCE_CHANGED = "load_check_source_changed"
    # A WARNING-or-above operational entry lacked the context its event must
    # carry (audit.log_contract, #633); it was written anyway. Logged on the
    # entry's own event so the line names it.
    LOG_CONTRACT_INCOMPLETE = "log_contract_incomplete"
    LOAD_CHECK_PORTAL_CLOSED = "load_check_portal_closed"
    LOAD_CHECK_CAMPAIGN_UNAVAILABLE = "load_check_campaign_unavailable"
    # The database doesn't take this release's mail send statistics (#3791),
    # which hold the codes of refused emails: they can't be counted, so the
    # automatic stop may not work (jobs/refused_row.py). WARNING, process log
    # only: once per process, and once for each refusal, with its code.
    MAIL_REFUSALS_NOT_COUNTED = "mail_refusals_not_counted"
    # System logs has as many of the updater's runs as it takes in 24 hours
    # (#3214, jobs/update_runs.py). WARNING, process log only, once for each
    # record that reaches the limit.
    UPDATE_RUNS_LIMITED = "update_runs_limited"
    # An Admin sign-in was refused because the times in Google's identity token
    # don't fit this server's clock (#4066, accounts/authentication.py).
    # WARNING, process log only; ``error_class`` says which way it is off.
    SIGN_IN_CLOCK = "sign_in_refused_for_clock"
    # An Admin sign-in didn't finish because Google didn't answer, or answered
    # with a failure of its own (#4105, accounts/authentication.py), or because
    # too many sign-ins were waiting for it (#4109: at most one line a minute
    # from each web process). WARNING, process log only; ``error_class`` names
    # the error's type.
    SIGN_IN_GOOGLE = "sign_in_failed_at_google"
    # Google refused a service account's token request for the times in it
    # (#4066, google.auth.refused_request_times): this server's clock is wrong.
    # WARNING, process log only, for each email or Drive request refused so.
    GOOGLE_CLOCK = "google_refused_for_clock"
    # The secure connection to Google's token address or mail relay failed, for
    # example because a router presented its own certificate (#4267,
    # family_delivery_process.LOGGED_CAUSES). WARNING, process log only, for each
    # email that could not be handed over so.
    GOOGLE_TLS = "google_tls_failed"
    # The server's clock was set back (#4141, jobs/clock_health.py). WARNING,
    # process log only, once for each alert; ``elapsed_seconds`` is by how much.
    CLOCK_SET_BACK = "server_clock_set_back"


# The off-site copy's Drive failure categories, mirroring
# jobs.backup_models.FAILURE_KINDS, so a backup_offsite_failed line names why.
# Which display-only comparison a report_shaping_failed line came from, when
# one refresh can log it for more than one step. Event names are mirrored by
# a SQL constraint, so the step rides on the reviewed event instead.
SHAPING_STEPS = frozenset(
    {
        # A refresh's changed-record counts against its base (#242).
        "source_changes",
        # A full refresh's Ministry catalog differences (#342).
        "ministry_catalog",
        # One Data to fix in ParishSoft section's page-load count (#1011).
        "data_to_fix_form_cannot_open",
        "data_to_fix_refused_addresses",
        "data_to_fix_unreachable_families",
        "data_to_fix_census_changes",
        "data_to_fix_roster_changes",
        # One row's read on Finish the campaign (#527, finish_campaign.READS).
        "finish_mismatched",
        "finish_changed_pledges",
        "finish_renewals",
        "finish_held",
        "finish_uncertain",
        "finish_reports",
        "finish_archive",
        "finish_lists",
        "finish_backup",
        "finish_setup_file",
        # A Family hub census change whose stored state has no stage (#1678).
        "hub_census_stage",
        # A hub Ministry request or Additional information item whose
        # stored state has no stage (#1678 slice 4).
        "hub_ministry_stage",
        "hub_information_stage",
        # The upcoming pledge a Family submit records, absorbed as none
        # (#1753, reports.pledge_refresh.answered_pledge).
        "answered_pledge",
        # The amounts of Confirmed pledges in ParishSoft now, left out of the
        # list (#4459, reports.pledge_review_views.pledge_rows).
        "pledges_now",
        # A submitted Ministry choice left with no request (#3307,
        # responses.ministry_requests).
        "ministry_submit",
        # An Admin error page drawn without its menu because the menu's
        # reads failed (#3382, web.error_pages.error_page).
        "error_page_menu",
        # A refused form's page that could not be drawn, answered with the
        # plain refusal instead (#3456, web.error_pages.refused_form_page).
        "refused_form_page",
        # An internal error's page that could not be drawn, answered with the
        # plain error instead (#4293, web.error_pages.internal_error_page).
        "internal_error_page",
        # The same for an unknown address outside both portals, which stays the
        # plain 404 (#4293, web.error_pages.BrowserErrorMiddleware).
        "not_found_page",
        # Why a change is not applied yet, on Change status (#4055,
        # accounts.change_waits.mail_wait), left out as unread.
        "change_wait",
    }
)
# The closed ``reason`` words, by the event that may carry them. A consumer
# drained and exited to be admitted again (#2228): setup completed after it
# started without a setup credential. The scheduler waits for a new site's
# setup, and goes on once it is completed (#3826).
EVENT_REASONS = {
    Event.CONSUMER_READMISSION: frozenset({"setup_completed"}),
    Event.STARTUP_WAITING: frozenset({"initial_setup"}),
    Event.STARTUP_WAIT_ENDED: frozenset({"setup_completed"}),
}
DRIVE_FAILURES = frozenset(
    {
        "authorization",
        "api_disabled",
        "not_found",
        "permission",
        "not_folder",
        "credential",
        "verification",
        "unavailable",
        "unexpected",
        "unanswered",
    }
)
# What became of one message of the server's own notice of a failed update
# that was not accepted (#3590, update_notice): its channel and the private
# helper's closed word.
NOTICE_FAILURES = frozenset(
    {
        "email_transient",
        "email_unavailable",
        "email_permanent",
        "email_delivery_unknown",
        "email_systemic",
        "slack_not_sent",
        "slack_delivery_unknown",
    }
)
# The time limits named in the process log with the limit and the elapsed
# seconds (the timeout-logging rule). The off-site backup's own: the whole
# copy's budget, a retry refused because it would pass that budget, one
# Drive request's own timeout, and a "Test access" check closed unanswered
# after waiting too long. Every durable timeout entry's ``what``
# (audit.schemas.TIMEOUT_KINDS, pinned by a test), so its process-log line
# carries the same facts when the durable write fails. And
# ``timeout_log_slot``: a timeout entry that gave up waiting for its
# process's one timeout-log connection (audit.timeouts). And
# ``family_sweep_budget``: the scheduler's Family schedule sweep ended a page
# at its time budget (pacing only; it resumes on the next loop, #394). And
# ``configuration_activation``: work that stopped waiting for a configuration
# change to finish activating (activation_hold, #429). And
# ``startup_database_wait``: an online service that stopped waiting at startup
# for its database to accept a connection (runtime_database.await_database,
# #453); process log only, since the database is what is unavailable.
TIMEOUT_LIMITS = frozenset(
    {
        "drive_copy_budget",
        "drive_retry_budget",
        "drive_request",
        "drive_probe_wait",
        "read_guard",
        "lease",
        "retention_budget",
        "statement_timeout",
        "lock_timeout",
        "transaction_timeout",
        "mail_helper",
        "source_helper",
        "provider_check",
        "renewal_drain",
        "control_lock",
        "web_drain",
        "web_heartbeat",
        "timeout_log_slot",
        "family_sweep_budget",
        "configuration_activation",
        "startup_database_wait",
        # ``pk-stewardship admin login wait`` stopped waiting for the
        # Administrator to approve a pairing (ADM-11); process log only.
        "automation_pairing_wait",
        # A ``pk-stewardship admin`` ``--watch`` reached its ``--timeout``
        # before the read finished (ADM-11); process log only.
        "automation_watch",
        # ``pk-stewardship restore-check`` killed pg_restore while it read a
        # dump's migration records (#608); process log only.
        "restore_check_dump",
        # ``pk-stewardship restore-compare`` killed pg_restore while it
        # loaded a dump into its scratch database (#608); process log only.
        "restore_compare_load",
        # The archive workbook check's helper was killed at its time limit
        # (#1018): a durable timeout kind for an import's Review
        # (audit.schemas.TIMEOUT_KINDS); process log only from the offline
        # archive-check command.
        "archive_check",
        # The chart engine's server renderer was killed at its time limit
        # while drawing a daily digest's comparison charts (#1018 slice 7):
        # a durable timeout kind (audit.schemas.TIMEOUT_KINDS).
        "digest_chart",
        # The go-live public web address check's DNS helper was killed at
        # its five-second limit (#2671 H2, origin_check): a durable timeout
        # kind (audit.schemas.TIMEOUT_KINDS).
        "origin_check",
        # The scheduler's web liveness probe (#392 L1, jobs.web_health): one
        # request's socket timeout, or a probe thread still running past
        # its limit.
        "web_probe",
        # A full ParishSoft load stopped at its own time bound (#834); also
        # a durable timeout kind (audit.schemas.TIMEOUT_KINDS).
        "source_load_budget",
        # A refused Admin input's durable entry stopped by its own
        # statement or lock limit (#1403, audit.refusals); process log only.
        "refusal_log_write",
        # A failed Family submit's durable entry stopped by its own statement
        # or lock limit (#3317, responses.submit_failures); process log only.
        "submit_log_write",
        # A Family's request to open the form, or a Submit, that stopped
        # waiting for the work lock (#3753, family_waits); process log only.
        # Its durable entry is a ``lock_timeout``, at most one a minute.
        "family_form_lock",
        "family_submit_lock",
        # The backup stopped pg_dump at its time limit (#2671 H6,
        # backup.DUMP_SECONDS): a durable timeout kind
        # (audit.schemas.TIMEOUT_KINDS, frozen migration 0221, #2889).
        "backup_dump",
        # ``pk-stewardship update-notice`` stopped at its own time limit
        # (#3590, update_notice.LIMIT_SECONDS); process log only.
        "update_notice",
    }
)


def _seconds(value):
    """Whether a value is whole, non-negative seconds (a bool is not)."""
    return type(value) is int and value >= 0


# A generic automation invocation's closed facts (#2779, AUTO-R-020): the
# verb, the route, form and submitter names (identifiers the server drew),
# the outcome word and the exit code; never a field value or page text.
AUTOMATION_VERBS = frozenset({"get", "post"})
AUTOMATION_OUTCOMES = frozenset({"saved", "refused", "invalid", "none", "unknown"})
_AUTOMATION_NAME = re.compile(r"[A-Za-z0-9_-]{1,64}")


def _safe_automation(value):
    """Whether ``value`` is an automation invocation's closed facts only."""
    if not isinstance(value, dict) or set(value) - {
        "verb",
        "route",
        "form",
        "submitter",
        "outcome",
        "exit",
    }:
        return False
    names = (value.get(key) for key in ("route", "form", "submitter"))
    return (
        value.get("verb") in AUTOMATION_VERBS
        and all(
            name is None or (isinstance(name, str) and _AUTOMATION_NAME.fullmatch(name))
            for name in names
        )
        and value.get("outcome") in AUTOMATION_OUTCOMES | {None}
        and type(value.get("exit")) is int
        and 0 <= value["exit"] <= 7
    )


# A failure line's ``error_class`` (#612): the ``module.qualname`` of the
# exception's type, which code controls, never its message. Only dotted
# identifiers pass (a class defined inside a function has a ``<locals>``
# segment), so nothing an exception's text or arguments hold can get through.
_CLASS_NAME = re.compile(r"[A-Za-z_]\w*(?:\.(?:[A-Za-z_]\w*|<locals>))*", re.ASCII)
CLASS_NAME_LIMIT = 200


def class_name_of(error):
    """The ``module.qualname`` of an exception's type, for an ``error_class``."""
    kind = type(error)
    return f"{kind.__module__}.{kind.__qualname__}"


def is_class_name(value):
    """Whether a value is a bounded dotted class name, nothing else."""
    return (
        type(value) is str
        and len(value) <= CLASS_NAME_LIMIT
        and _CLASS_NAME.fullmatch(value) is not None
    )


# A failed Family submit's own facts (#3317): the route, the database's error
# code, the Family's DUID and the mode; closed shapes, never a value.
_SQLSTATE = re.compile(r"[0-9A-Z]{5}")
# A mail service's refusal code (#3744): "554" or "550 5.7.1", never its words.
_SMTP_REFUSAL = re.compile(r"5[0-9]{2}(?: 5\.[0-9]{1,3}\.[0-9]{1,3})?")
# A submit that failed whole, and one kept without its Ministry changes (#3307).
SUBMIT_ROUTES = ("family:submit", "family:submit:ministry")


def _safe_submit(value):
    """Whether ``value`` is a failed Family submit's facts and nothing else.

    ``sqlstate`` is absent when the database raised no error, and
    ``family_duid`` and ``mode`` when they could not be read.
    """
    if type(value) is not dict or value.get("route") not in SUBMIT_ROUTES:
        return False
    state = value.get("sqlstate", "00000")
    return (
        not value.keys() - {"route", "sqlstate", "family_duid", "mode"}
        and type(state) is str
        and _SQLSTATE.fullmatch(state) is not None
        and _duid(value.get("family_duid", 1))
        and value.get("mode", "testing") in ("testing", "production")
    )


def _safe_refusal_code(value):
    """A mail service's code for a refused email, such as "550 5.7.1"."""
    return type(value) is str and _SMTP_REFUSAL.fullmatch(value) is not None


def _safe_mail_refused(value):
    """A halt's (Families refused in a row, provider code), and nothing else."""
    return (
        type(value) is tuple
        and len(value) == 2
        and type(value[0]) is int
        and 1 <= value[0] <= 100
        and _safe_refusal_code(value[1])
    )


_correlation: ContextVar[UUID | None] = ContextVar(
    "stewardship_correlation", default=None
)


def current_correlation() -> UUID:
    """Reuse the bound request/task ID; create an ID for an unscoped operation."""
    return _correlation.get() or uuid4()


def bound_correlation() -> UUID | None:
    """The bound request/task ID, or None outside any correlation scope."""
    return _correlation.get()


_task: ContextVar[UUID | None] = ContextVar("stewardship_task", default=None)


def current_task() -> UUID | None:
    """The background task this code runs for, when a worker bound one."""
    return _task.get()


@contextmanager
def task_scope(identifier: UUID):
    """Bind the running task so deep helpers (mail, provider checks) can name it."""
    if not isinstance(identifier, UUID):
        raise ValueError("task scope must be an internal UUID")
    token = _task.set(identifier)
    try:
        yield identifier
    finally:
        _task.reset(token)


@contextmanager
def correlation(identifier: UUID | None = None):
    """Bind an internal correlation UUID, restoring the caller's scope on exit."""
    if identifier is not None and not isinstance(identifier, UUID):
        raise ValueError("correlation must be an internal UUID")
    value = uuid4() if identifier is None else identifier
    token = _correlation.set(value)
    try:
        yield value
    finally:
        _correlation.reset(token)


def emit(
    event: Event,
    *,
    level: int = logging.INFO,
    task_id: UUID | None = None,
    authentication_limits: tuple[str, ...] = (),
    failure_kind: FailureKind | None = None,
    source_loss: tuple | None = None,
    source_max_drop_percent: int | None = None,
    source_drop_acceptance: UUID | None = None,
    source_acceptance_lapsed: UUID | None = None,
    source_contact_coverage: tuple | None = None,
    source_shift: tuple | None = None,
    source_reread: tuple | None = None,
    source_reread_stop: tuple | None = None,
    source_organizations: dict | None = None,
    source_unlisted_giving: dict | None = None,
    source_doubled_memberships: dict | None = None,
    source_adjusted_giving: dict | None = None,
    source_refused_record: tuple | None = None,
    source_giving_disagreement: tuple | None = None,
    drive_failure: str | None = None,
    notice_failure: str | None = None,
    timeout: str | None = None,
    limit_seconds: int | None = None,
    elapsed_seconds: int | None = None,
    ministry_duid: int | None = None,
    shaping: str | None = None,
    error_class: str | None = None,
    watched_page: str | None = None,
    subject_id: UUID | None = None,
    confirmation: str | None = None,
    automation: dict | None = None,
    refusal: dict | None = None,
    actor_id: UUID | None = None,
    reason: str | None = None,
    submit: dict | None = None,
    mail_refused: tuple | None = None,
) -> None:
    """Emit only typed identifiers and an allowlisted event; accept no free text.

    ``source_loss`` is a refused source refresh's (closed measure name, count
    before, count after), only with ``SOURCE_DESTRUCTIVE_CHANGE``.
    ``source_max_drop_percent`` is a source refresh's overridden loss limit,
    only with ``TASK_STARTED``. Event names are mirrored by a SQL constraint,
    so the override rides on that reviewed event rather than a new one.
    ``source_drop_acceptance`` is the UUID of the Administrator's one-time
    acceptance under which a full refresh's refused counts were honored
    (``source.drop_acceptance``), only with ``TASK_STARTED``, for the same
    reason. ``source_acceptance_lapsed`` is the UUID of such an acceptance
    that had lapsed by the time its refresh would have been promoted, the
    reason that refresh was refused, only with ``SOURCE_DESTRUCTIVE_CHANGE``.
    ``source_contact_coverage`` is a full refresh's contact list counts
    refused as cut short (``source.loading.ShortContactList``), only with
    ``SOURCE_PROVIDER_FAILED``, which carries it for the same reason.
    ``source_shift`` is a shifted read's (check, collection), closed words
    (``parishsoft_pagination.SHIFT_CHECKS``, ``SOURCE_COLLECTIONS``) or None,
    only with ``SOURCE_PROVIDER_FAILED`` (#2911); a dangling reference's
    adds the record it names, (kind, numeric source ID)
    (``source.canonical.RECORD_KINDS``).
    ``source_reread`` is (check, collection, re-read n, of m) for one
    collection read again in place because its scan shifted (#2910;
    ``parishsoft_source.CoherentParishSoftClient._read_whole``): the same
    closed check word (or None) and collection name as ``source_shift``,
    and two small whole numbers, only with ``SOURCE_PROVIDER_FAILED``, for
    the same reason. ``source_reread_stop`` is (check, collection, stop,
    re-reads made) for a shifted scan that was not read again: the same
    closed words, a closed stop word (``parishsoft_source.REREAD_STOPS``)
    and a small whole number, only with ``SOURCE_PROVIDER_FAILED``; a time
    stop also gives ``limit_seconds`` and ``elapsed_seconds``.
    ``source_organizations`` is a load's counts for a ParishSoft key that
    reaches several organizations (#1554), exactly its evidence
    (``source.loading.valid_organizations``: closed collection names and
    counts), only with ``TASK_STARTED``, for the same reason.
    ``source_unlisted_giving`` is a load's giving left out because it names
    a Member or Family the load does not hold (#2921), in its evidence's
    log form (``source.loading.logged_unlisted_giving``: counts, and each
    record's id, date, fund ID and Family and Member DUIDs; never a name or
    an amount), only with ``TASK_STARTED``, for the same reason.
    ``source_doubled_memberships`` is a load's Ministry memberships that
    ParishSoft holds more than once (#4157), in its evidence's log form
    (``source.loading.logged_doubled_memberships``: the count, and Member
    DUIDs and Ministry IDs; never a name), only with ``TASK_STARTED``, for
    the same reason. ``source_adjusted_giving`` is a load's gifts and
    pledges kept although ParishSoft holds them oddly (#4166), exactly its
    evidence (``source.loading.valid_adjusted_giving``: counts and record
    ids), only with ``TASK_STARTED``, for the same reason.
    ``source_refused_record`` is the gift or pledge a load was refused for,
    (kind, numeric source ID, fund ID, date or None)
    (``source.canonical.valid_refused_record``), and
    ``source_giving_disagreement`` how many of how many gifts and pledges name
    a Member of another Family, when a load is refused for that
    (``source.canonical.valid_disagreement``); both only with
    ``SOURCE_INVALID`` (#4166).

    ``drive_failure`` is an off-site copy's Drive category; ``timeout`` names
    the limit that stopped work, with that limit and the elapsed time in
    whole seconds; ``notice_failure`` is what became of one message of the
    notice of a failed update (``NOTICE_FAILURES``), with the time it took.
    Each is a closed word or a number, never provider text.
    ``ministry_duid`` is a source Ministry's positive integer DUID, only with
    ``SOURCE_MINISTRY_NAME_REPAIRED``. ``shaping`` names the display-only
    comparison (``SHAPING_STEPS``), only with ``REPORT_SHAPING_FAILED``.
    ``error_class`` names a failure's exception type (see ``class_name_of``),
    only with a ``failure_kind``. ``watched_page`` (the ``admin:`` route a
    generic ``get --watch`` re-read, #2779) and ``subject_id`` (the UUID of
    the record it followed) say what an ``automation_watch`` timeout was
    waiting for (#807), only with that timeout. ``confirmation`` is how an
    Admin automation command was confirmed (``yes``: the generic ``post``'s
    ``--yes``), only with ``TASK_STARTED``.
    ``refusal`` is a refused Admin input's closed context, exactly as
    ``audit.refusal_context.clean`` builds it, and ``actor_id`` the signed-in
    user it refused, both only with ``ADMIN_INPUT_REFUSED`` (#1403).
    ``submit`` is a failed Family submit's facts (``_safe_submit``), only
    with ``FAMILY_SUBMIT_FAILED`` (#3317). ``mail_refused`` is why Family
    mail halted (#3744): how many Families in a row had their email refused
    and the mail service's code, only with ``MAIL_PROVIDER_FAILED``.
    """
    if not isinstance(event, Event) or level not in {
        logging.DEBUG,
        logging.INFO,
        logging.WARNING,
        logging.ERROR,
        logging.CRITICAL,
    }:
        raise ValueError("event and severity must be recognized logging values")
    if task_id is not None and not isinstance(task_id, UUID):
        raise ValueError("task_id must be an internal UUID")
    if failure_kind is not None and not isinstance(failure_kind, FailureKind):
        raise ValueError("Failure categories must be reviewed values.")
    if authentication_limits and (
        event is not Event.AUTHENTICATION_LIMITS_WEAKENED
        or not _safe_thresholds(authentication_limits)
    ):
        raise ValueError("Authentication threshold names must be reviewed fields.")
    if source_loss is not None and (
        event is not Event.SOURCE_DESTRUCTIVE_CHANGE or not _safe_loss(source_loss)
    ):
        raise ValueError("Source loss detail must be a reviewed measure and counts.")
    if source_max_drop_percent is not None and (
        event is not Event.TASK_STARTED or not _safe_percent(source_max_drop_percent)
    ):
        raise ValueError("A source loss limit must be a whole percent.")
    if source_drop_acceptance is not None and (
        event is not Event.TASK_STARTED or not isinstance(source_drop_acceptance, UUID)
    ):
        raise ValueError("A large-change acceptance is named by its UUID.")
    if source_acceptance_lapsed is not None and (
        event is not Event.SOURCE_DESTRUCTIVE_CHANGE
        or not isinstance(source_acceptance_lapsed, UUID)
    ):
        raise ValueError("A lapsed acceptance is named by its UUID, on its refusal.")
    if source_contact_coverage is not None and (
        event is not Event.SOURCE_PROVIDER_FAILED
        or not _safe_coverage(source_contact_coverage)
    ):
        raise ValueError("Contact list coverage must be its named counts.")
    if source_shift is not None and (
        event is not Event.SOURCE_PROVIDER_FAILED or not _safe_shift(source_shift)
    ):
        raise ValueError("A source shift must be its closed check and collection.")
    if source_reread is not None and (
        event is not Event.SOURCE_PROVIDER_FAILED or not _safe_reread(source_reread)
    ):
        raise ValueError("A source re-read must be its collection and re-read count.")
    if source_reread_stop is not None and (
        event is not Event.SOURCE_PROVIDER_FAILED
        or not _safe_reread_stop(source_reread_stop)
    ):
        raise ValueError("A re-read stop must be its collection, reason and count.")
    if source_organizations is not None and (
        event is not Event.TASK_STARTED or not _safe_organizations(source_organizations)
    ):
        raise ValueError("Other-organization detail must be its named counts.")
    if source_unlisted_giving is not None and (
        event is not Event.TASK_STARTED
        or not _safe_unlisted_giving(source_unlisted_giving)
    ):
        raise ValueError("Unlisted giving detail must be its numbers and dates.")
    if source_doubled_memberships is not None and (
        event is not Event.TASK_STARTED
        or not _safe_doubled_memberships(source_doubled_memberships)
    ):
        raise ValueError("A doubled membership's detail must be its numbers.")
    if source_adjusted_giving is not None and (
        event is not Event.TASK_STARTED
        or not _safe_adjusted_giving(source_adjusted_giving)
    ):
        raise ValueError("Adjusted giving detail must be its counts and record ids.")
    if source_refused_record is not None and (
        event is not Event.SOURCE_INVALID
        or not _safe_refused_record(source_refused_record)
    ):
        raise ValueError("A refused record is named by its kind, ID, fund and date.")
    if source_giving_disagreement is not None and (
        event is not Event.SOURCE_INVALID
        or not _safe_giving_disagreement(source_giving_disagreement)
    ):
        raise ValueError("A giving disagreement must be its two counts.")
    if drive_failure is not None and drive_failure not in DRIVE_FAILURES:
        raise ValueError("Drive failure categories must be reviewed values.")
    if notice_failure is not None and notice_failure not in NOTICE_FAILURES:
        raise ValueError("Notice failures must be reviewed words.")
    if timeout is not None and timeout not in TIMEOUT_LIMITS:
        raise ValueError("Timeout limits must be reviewed names.")
    if any(
        value is not None and not _seconds(value)
        for value in (limit_seconds, elapsed_seconds)
    ):
        raise ValueError("Timeout durations must be whole seconds.")
    if ministry_duid is not None and (
        event is not Event.SOURCE_MINISTRY_NAME_REPAIRED or not _duid(ministry_duid)
    ):
        raise ValueError("A Ministry DUID must be a positive source identity.")
    if shaping is not None and (
        event is not Event.REPORT_SHAPING_FAILED or shaping not in SHAPING_STEPS
    ):
        raise ValueError("A shaping step must be a reviewed name.")
    if error_class is not None and (
        failure_kind is None or not is_class_name(error_class)
    ):
        raise ValueError("An error class must be a failure's dotted class name.")
    if (watched_page is not None or subject_id is not None) and (
        timeout != "automation_watch"
    ):
        raise ValueError("A watched page belongs only to a watch's timeout.")
    if watched_page is not None and not (
        isinstance(watched_page, str) and _AUTOMATION_NAME.fullmatch(watched_page)
    ):
        raise ValueError("A watched page is a route name.")
    if subject_id is not None and not isinstance(subject_id, UUID):
        raise ValueError("A watched record is named by its UUID.")
    if confirmation is not None and (
        event is not Event.TASK_STARTED or confirmation != "yes"
    ):
        raise ValueError("A confirmation is yes, as a command starts.")
    if automation is not None and (
        event is not Event.TASK_COMPLETED or not _safe_automation(automation)
    ):
        raise ValueError("Automation facts are closed names, on a completed command.")
    if (refusal is not None or actor_id is not None) and (
        event is not Event.ADMIN_INPUT_REFUSED
    ):
        raise ValueError("A refusal context belongs only to a refused input.")
    if refusal is not None and not is_clean(refusal):
        raise ValueError("A refusal context must be its own cleaned values.")
    if refusal is not None and "page" in refusal:
        # ``is_clean`` checks only the page's shape; the line, like the
        # entry, names only a registered Admin page (#2892). Imported
        # here: audit.schemas imports this module.
        from parishkit.stewardship.audit.schemas import registered_page

        if not registered_page(refusal["page"]):
            raise ValueError("A refusal's page must be a registered Admin page.")
    if actor_id is not None and not isinstance(actor_id, UUID):
        raise ValueError("A refused user is named by their internal UUID.")
    if reason is not None and reason not in EVENT_REASONS.get(event, ()):
        raise ValueError("A reason must be a reviewed name of its event.")
    if submit is not None and (
        event is not Event.FAMILY_SUBMIT_FAILED or not _safe_submit(submit)
    ):
        raise ValueError("A failed submit is named by its closed facts only.")
    if mail_refused is not None and (
        event is not Event.MAIL_PROVIDER_FAILED or not _safe_mail_refused(mail_refused)
    ):
        raise ValueError("A mail refusal is a count of Families and a reply code.")
    logging.getLogger("parishkit.stewardship").log(
        level,
        event,
        extra=log_extra(
            {
                "correlation_id": _correlation.get(),
                "task_id": task_id,
                "authentication_limits": authentication_limits,
                "failure_kind": failure_kind,
                "source_loss": source_loss,
                "source_max_drop_percent": source_max_drop_percent,
                "source_drop_acceptance": source_drop_acceptance,
                "source_acceptance_lapsed": source_acceptance_lapsed,
                "source_contact_coverage": source_contact_coverage,
                "source_shift": source_shift,
                "source_reread": source_reread,
                "source_reread_stop": source_reread_stop,
                "source_organizations": source_organizations,
                "source_unlisted_giving": source_unlisted_giving,
                "source_doubled_memberships": source_doubled_memberships,
                "source_adjusted_giving": source_adjusted_giving,
                "source_refused_record": source_refused_record,
                "source_giving_disagreement": source_giving_disagreement,
                "drive_failure": drive_failure,
                "notice_failure": notice_failure,
                "timeout": timeout,
                "limit_seconds": limit_seconds,
                "elapsed_seconds": elapsed_seconds,
                "ministry_duid": ministry_duid,
                "shaping": shaping,
                "error_class": error_class,
                "watched_page": watched_page,
                "subject_id": subject_id,
                "confirmation": confirmation,
                "automation": automation,
                "refusal": refusal,
                "actor_id": actor_id,
                "reason": reason,
                "submit": submit,
                "mail_refused": mail_refused,
            }
        ),
    )


# SQLSTATEs that mean the database answered and refused: an integrity
# constraint or a guard trigger's ERRCODE='23514' (class 23), a guard's
# ERRCODE='42501', or a guard's RAISE without an ERRCODE (P0001).
_GUARD_REFUSALS = ("23", "42501", "P0001")


def _guard_refusal(error):
    """Tell whether a database error is a refusal rather than an outage."""
    from django.db import DatabaseError

    state = getattr(error.__cause__, "sqlstate", None) or ""
    return isinstance(error, DatabaseError) and state.startswith(_GUARD_REFUSALS)


def failure_kind_of(error):
    """The closed ``FailureKind`` of an exception, never its text (#633).

    Shared by ``emit_failure`` and the durable entries that record a failure's
    category (audit ``failure_kind``), so both name a failure the same way.
    """
    from django.db import DatabaseError, IntegrityError

    from parishkit.config import ConfigError

    from .accounts.credential_errors import CredentialValidationUnavailable
    from .accounts.cryptography import CryptographicError
    from .accounts.limiting import LimiterUnavailable

    kind = FailureKind.DATABASE_REFUSED if _guard_refusal(error) else None
    # A reviewed class attribute (never instance data) can name its own kind.
    declared = getattr(type(error), "failure_kind", None)
    kind = kind or (declared if isinstance(declared, FailureKind) else None)
    kind = kind or next(
        (
            kind
            for cls, kind in (
                (LimiterUnavailable, FailureKind.LIMITER),
                # Before DatabaseError, its base class: first match wins.
                (IntegrityError, FailureKind.DATABASE_REFUSED),
                (DatabaseError, FailureKind.DATABASE),
                (CredentialValidationUnavailable, FailureKind.CREDENTIAL),
                (CryptographicError, FailureKind.CREDENTIAL),
                (ConfigError, FailureKind.CONFIGURATION),
                (OSError, FailureKind.FILESYSTEM),
            )
            if isinstance(error, cls)
        ),
        FailureKind.UNEXPECTED,
    )
    return kind


def emit_failure(
    error,
    *,
    event=Event.TASK_FAILED,
    level=logging.ERROR,
    task_id=None,
    shaping=None,
    name_class=False,
    submit=None,
):
    """Classify a failure without serializing any exception-controlled field.

    ``level`` lowers the severity for a best-effort step whose failure the
    caller absorbs; ``task_id`` names the task it happened in; ``shaping``
    names which display-only comparison failed (see ``emit``). ``name_class``
    adds the exception type's ``error_class``, for a caller whose failure
    has no other trace (the admin command line, #612). ``submit`` is a
    failed Family submit's facts (#3317; see ``emit``).
    """
    kind = failure_kind_of(error)
    # A name the allowlist refuses (non-ASCII, overlong, or a type() name
    # such as "bad-name") is left out rather than refused: emit would raise,
    # and the failure would lose its only line.
    name = class_name_of(error) if name_class else None
    emit(
        event,
        level=level,
        task_id=task_id,
        failure_kind=kind,
        shaping=shaping,
        error_class=name if is_class_name(name) else None,
        submit=submit,
    )
    if debug_logging_enabled():
        # The reviewed event above carries only the category; say what failed.
        logging.getLogger("parishkit.stewardship.debug").debug(
            "failure detail for %s", event.value, exc_info=error
        )


@contextmanager
def installer_request(identifier):
    """Correlate a selected durable request's failures before unwinding its scope."""
    with correlation(identifier):
        try:
            yield
        except Exception as error:
            emit_failure(error, event=Event.INSTALLER_REQUEST_FAILED)
            raise


def _duid(value):
    """Whether a value is a positive signed-32-bit source identity (not a bool)."""
    return type(value) is int and 0 < value < 2**31


def _safe_percent(value):
    """A whole percent from 0 to 100."""
    return type(value) is int and 0 <= value <= 100


def _safe_loss(value):
    """A (measure, before, after) triple: a closed name and non-negative counts.

    ``before`` is ``None`` only for an empty load, which has no comparison.
    """
    from .source.loading import LOSS_MEASURES

    return (
        type(value) is tuple
        and len(value) == 3
        and type(value[0]) is str
        and value[0] in LOSS_MEASURES
        and all(item is None or (type(item) is int and item >= 0) for item in value[1:])
        and type(value[2]) is int
    )


def _safe_coverage(value):
    """A contact list refusal's counts: one non-negative int per named field."""
    from .source.loading import CONTACT_COVERAGE_FIELDS

    return (
        type(value) is tuple
        and len(value) == len(CONTACT_COVERAGE_FIELDS)
        and all(type(item) is int and item >= 0 for item in value)
    )


def _safe_shift(value):
    """A shifted read's (check, collection): closed words, at least one set.

    A dangling reference's may add (kind, ID), the record it names
    (#2911): a closed kind and a positive integer, never a name.
    """
    from parishkit.parishsoft_pagination import SHIFT_CHECKS, SOURCE_COLLECTIONS

    from .source.canonical import RECORD_KINDS

    return (
        type(value) is tuple
        and len(value) in (2, 4)
        and value[:2] != (None, None)
        and (value[0] is None or value[0] in SHIFT_CHECKS)
        and (value[1] is None or value[1] in SOURCE_COLLECTIONS)
        and (
            len(value) == 2
            or value[0] == "dangling_reference"
            and value[2] in RECORD_KINDS
            and type(value[3]) is int
            and 1 <= value[3] < 2**63
        )
    )


def _safe_shifted(check, collection):
    """A re-read's check (closed word or None) and collection (closed word)."""
    from parishkit.parishsoft_pagination import SHIFT_CHECKS, SOURCE_COLLECTIONS

    # Type checks first: an unhashable value must be refused, not raise.
    return (
        (check is None or type(check) is str and check in SHIFT_CHECKS)
        and type(collection) is str
        and collection in SOURCE_COLLECTIONS
    )


def _safe_reread(value):
    """A shifted collection's re-read: (check, collection, n, m), 1 <= n <= m <= 10."""
    return (
        type(value) is tuple
        and len(value) == 4
        and _safe_shifted(value[0], value[1])
        and type(value[2]) is int
        and type(value[3]) is int
        and 1 <= value[2] <= value[3] <= 10
    )


def _safe_reread_stop(value):
    """A shifted collection not read again: (check, collection, stop, 0..10)."""
    from parishkit.parishsoft_source import REREAD_STOPS

    return (
        type(value) is tuple
        and len(value) == 4
        and _safe_shifted(value[0], value[1])
        and type(value[2]) is str
        and value[2] in REREAD_STOPS
        and type(value[3]) is int
        and 0 <= value[3] <= 10
    )


def _safe_organizations(value):
    """A load's other-organization counts, in their exact evidence shape."""
    from .source.loading import valid_organizations

    return valid_organizations(value) is not None


def _safe_unlisted_giving(value):
    """A load's unlisted-owner giving, in its exact log form (#2921)."""
    from .source.loading import valid_unlisted_giving

    return valid_unlisted_giving(value, logged=True) is not None


def _safe_doubled_memberships(value):
    """A load's doubled Ministry memberships, in their exact log form (#4157)."""
    from .source.loading import valid_doubled_memberships

    return valid_doubled_memberships(value, logged=True) is not None


def _safe_adjusted_giving(value):
    """A load's odd gifts and pledges it kept, in their evidence's shape (#4166)."""
    from .source.loading import valid_adjusted_giving

    return valid_adjusted_giving(value) is not None


def _safe_refused_record(value):
    """The record a load was refused for: kind, ID, fund ID and date (#4166)."""
    from .source.canonical import valid_refused_record

    return valid_refused_record(value)


def _safe_giving_disagreement(value):
    """How many of how many gifts and pledges a load was refused for (#4166)."""
    from .source.canonical import valid_disagreement

    return valid_disagreement(value)


def _safe_thresholds(value):
    """Accept only names from the typed policy, never arbitrary metadata strings."""
    from dataclasses import fields

    from .authentication_policy import AuthenticationLimits

    names = {item.name for item in fields(AuthenticationLimits)}
    return (
        type(value) is tuple
        and 0 < len(value) <= len(names)
        and all(type(item) is str and item in names for item in value)
    )


# Pre-launch debugging switch. Deliberately not PARISHKIT_STEWARDSHIP_*: the
# deployment loader refuses unknown variables with that prefix.
DEBUG_LOGGING_VARIABLE = "PARISHKIT_DEBUG_LOGGING"


def debug_logging_enabled() -> bool:
    """Whether this process may log messages and tracebacks the formatter drops.

    Debug logs can carry personal data, provider responses and secrets from
    exception text, so this is for a pre-launch deployment holding disposable
    data only; it is off unless the variable is exactly "1". System health's
    debug-off switch turns it off by removing the variable from this
    process's environment (``debug_switch``).
    """
    return os.environ.get(DEBUG_LOGGING_VARIABLE) == "1"


def emit_started() -> None:
    """Log that a process passed its startup checks, and its debug logging.

    The ``startup_validated`` line, followed, only while debug logging is on,
    by a WARNING ``debug_logging_enabled`` line (#546), once per process
    (each web worker logs it), so someone reading the logs sees that this
    process's lines can hold personal data. The event is its whole detail:
    it carries no free text. The System health debug-off switch (ADM-13,
    #530) is honored too: each process's startup admission connects to the
    database first, and a set switch has already taken the setting out of
    this process's environment (``debug_switch``).
    """
    emit(Event.STARTUP_VALIDATED)
    if debug_logging_enabled():
        emit(Event.DEBUG_LOGGING_ENABLED, level=logging.WARNING)


def debug_swallowed(message: str) -> None:
    """Debug-log the exception being handled where a view hides its detail.

    Views that turn a failure into a closed, generic response (a denial or a
    "temporarily unavailable" page) otherwise leave no trace of what failed.
    Call this from inside the ``except`` block; outside one, or with debug
    logging off, it does nothing.
    """
    error = sys.exc_info()[1]
    if error is not None and debug_logging_enabled():
        logging.getLogger("parishkit.stewardship.debug").debug(message, exc_info=error)


def _debug_details(record: logging.LogRecord) -> dict:
    """The original logger, message and traceback, for debug logging only."""
    try:
        message = record.getMessage()
    except Exception:  # A broken format string must not lose the record.
        message = repr(record.msg)
    details = {"logger": record.name, "message": message}
    if record.exc_info:
        details["exception"] = "".join(traceback.format_exception(*record.exc_info))
    return details


# Secret-bearing URL parts (#311). A Family personal link carries a working
# sign-in token in its path ("/access/<token>"), and the Admin OAuth callback
# carries its one-time "code" and "state" in the query string. Debug logging
# keeps free text (Django's "Service Unavailable: /access/<token>" record, the
# runserver request line, exception messages), so the formatter scrubs every
# record here rather than trusting each log call to remember.
REDACTED = "[redacted]"
# Query parameters whose values are credentials, scrubbed wherever they appear.
SECRET_QUERY_NAMES = ("code", "state", "token")
# Literal scrubbing accepts only credential-shaped values: at least eight
# URL-safe characters. Shorter values are not credentials, and scrubbing them
# would only mangle the log.
_SECRET_SHAPE = re.compile(r"[\w\-.~%+/=]{8,}", re.ASCII)


def _encoded(text: str) -> str:
    """A pattern matching ``text`` with any character optionally %-encoded.

    Raw request URIs (gunicorn's "Error handling request", the runserver
    request line) are logged undecoded, and Django routes ``/access%2F<t>``
    and ``/%61ccess/<t>`` to the same personal-link view.
    """
    return "".join(f"(?:{re.escape(char)}|%{ord(char):02x})" for char in text)


# Values stop at quotes and backslashes so a match never spans a JSON escape,
# which keeps a redacted JSONL line valid.
_ACCESS_TOKEN = re.compile(rf"({_encoded('/access/')})[^/?#&\s\"'\\]+", re.IGNORECASE)
_QUERY_VALUE = re.compile(r"([?&][^=?&#\s\"'\\]+=)[^&#\s\"'\\]+")
_REQUEST_SECRETS: ContextVar[tuple[str, ...]] = ContextVar(
    "stewardship_request_secrets", default=()
)


def request_secrets(request) -> tuple[str, ...]:
    """The literal secret values one request carries, longest first.

    These are the personal-link token from an ``/access/`` path and the values
    of ``SECRET_QUERY_NAMES``. Scrubbing them literally also catches a token
    that reaches a log outside URL form, such as inside an exception message.
    Anything that is not a Django request yields nothing.
    """
    path = getattr(request, "path_info", None)
    values = []
    if isinstance(path, str) and path.startswith("/access/"):
        values.append(path.removeprefix("/access/").split("/")[0])
    # Parse the raw query string rather than touching request.GET, whose
    # field-count limit could raise here, ahead of the view's own handling.
    meta = getattr(request, "META", None)
    query = meta.get("QUERY_STRING", "") if isinstance(meta, dict) else ""
    values.extend(
        value for name, value in parse_qsl(query) if name in SECRET_QUERY_NAMES
    )
    return tuple(
        sorted(
            {value for value in values if _SECRET_SHAPE.fullmatch(value)},
            key=len,
            reverse=True,
        )
    )


def redact_secrets(text: str, secrets: tuple[str, ...] = ()) -> str:
    """Remove secret path segments and query values from free log text.

    Replaces each literal ``secrets`` value, the segment after ``/access/``
    (also when %-encoded) and every query-string value, keeping the route and
    parameter names so the log still shows what was hit (``/access/[redacted]``,
    ``/admin/oauth/callback?code=[redacted]&state=[redacted]``). All query
    values are redacted, not just known names, so a future secret-bearing
    parameter cannot leak by default.
    """
    # Literal values are attacker-chosen (any query value of the right shape),
    # so only ever apply them to raw text, never to a serialized JSON line:
    # there they could split an escape or rename a field.
    for secret in secrets:
        text = text.replace(secret, REDACTED)
    text = _ACCESS_TOKEN.sub(r"\g<1>" + REDACTED, text)
    return _QUERY_VALUE.sub(r"\g<1>" + REDACTED, text)


class SafeJsonFormatter(JsonLogFormatter):
    """Reuse ParishKit JSONL shape while dropping unsafe messages and context.

    Copy the record so redaction does not mutate what another handler receives.
    A safe formatting boundary is necessary even for third-party request errors:
    URLs, query strings, exception messages, and stack locals may hold secrets.
    """

    def formatTime(self, record: logging.LogRecord, datefmt: str | None = None) -> str:
        """Record an explicit UTC instant rather than inheriting the host timezone."""
        return datetime.fromtimestamp(record.created, UTC).isoformat()

    def format(self, record: logging.LogRecord) -> str:
        """Keep only reviewed event enums and strictly typed safe extra fields."""
        safe = copy.copy(record)
        safe.name = "parishkit.stewardship"
        safe.msg = (
            record.msg.value
            if isinstance(record.msg, Event)
            else Event.UNSTRUCTURED.value
        )
        safe.args = ()
        safe.exc_info = None
        safe.exc_text = None
        safe.stack_info = None
        context = getattr(record, "extra", {})
        safe.extra = {
            key: str(context[key])
            for key in ("correlation_id", "task_id")
            if isinstance(context, dict) and isinstance(context.get(key), UUID)
        }
        if isinstance(context, dict) and isinstance(
            context.get("failure_kind"), FailureKind
        ):
            kind = context["failure_kind"]
            safe.extra["failure_kind"] = kind.value
            # Re-checked like the other fields: a dotted class name, and only
            # beside the failure category it explains.
            if is_class_name(context.get("error_class")):
                safe.extra["error_class"] = context["error_class"]
            code = context.get("mail_refusal_code")
            if kind is FailureKind.MAIL_REFUSALS_NOT_COUNTED and (
                _safe_refusal_code(code)
            ):
                safe.extra["mail_refusal_code"] = code
        if isinstance(context, dict):
            # Closed words and whole seconds only, re-checked here like the
            # other fields so a hand-built record cannot smuggle text through.
            if context.get("drive_failure") in DRIVE_FAILURES:
                safe.extra["drive_failure"] = context["drive_failure"]
            if context.get("notice_failure") in NOTICE_FAILURES:
                safe.extra["notice_failure"] = context["notice_failure"]
            if context.get("timeout") in TIMEOUT_LIMITS:
                safe.extra["timeout"] = context["timeout"]
                # What a watch was waiting for (#807): re-checked, and only
                # beside a watch's own timeout.
                if context["timeout"] == "automation_watch":
                    page = context.get("watched_page")
                    if isinstance(page, str) and _AUTOMATION_NAME.fullmatch(page):
                        safe.extra["watched_page"] = page
                    if isinstance(context.get("subject_id"), UUID):
                        safe.extra["subject_id"] = str(context["subject_id"])
            if isinstance(record.msg, Event) and (
                context.get("reason") in EVENT_REASONS.get(record.msg, ())
            ):
                safe.extra["reason"] = context["reason"]
            if (
                record.msg is Event.TASK_STARTED
                and context.get("confirmation") == "yes"
            ):
                safe.extra["confirmation"] = context["confirmation"]
            for key in ("limit_seconds", "elapsed_seconds"):
                if _seconds(context.get(key)):
                    safe.extra[key] = context[key]
            if record.msg is Event.TASK_COMPLETED and _safe_automation(
                context.get("automation")
            ):
                safe.extra["automation"] = dict(context["automation"])
        if (
            record.msg is Event.AUTHENTICATION_LIMITS_WEAKENED
            and isinstance(context, dict)
            and _safe_thresholds(context.get("authentication_limits"))
        ):
            safe.extra["authentication_limits"] = list(context["authentication_limits"])
        if (
            record.msg is Event.SOURCE_DESTRUCTIVE_CHANGE
            and isinstance(context, dict)
            and _safe_loss(context.get("source_loss"))
        ):
            measure, before, after = context["source_loss"]
            safe.extra["source_loss"] = {
                "measure": measure,
                "before": before,
                "after": after,
            }
        if (
            record.msg is Event.TASK_STARTED
            and isinstance(context, dict)
            and _safe_percent(context.get("source_max_drop_percent"))
        ):
            safe.extra["source_max_drop_percent"] = context["source_max_drop_percent"]
        if (
            record.msg is Event.TASK_STARTED
            and isinstance(context, dict)
            and isinstance(context.get("source_drop_acceptance"), UUID)
        ):
            safe.extra["source_drop_acceptance"] = str(
                context["source_drop_acceptance"]
            )
        if (
            record.msg is Event.SOURCE_DESTRUCTIVE_CHANGE
            and isinstance(context, dict)
            and isinstance(context.get("source_acceptance_lapsed"), UUID)
        ):
            safe.extra["source_acceptance_lapsed"] = str(
                context["source_acceptance_lapsed"]
            )
        if (
            record.msg is Event.SOURCE_PROVIDER_FAILED
            and isinstance(context, dict)
            and _safe_coverage(context.get("source_contact_coverage"))
        ):
            from .source.loading import CONTACT_COVERAGE_FIELDS

            safe.extra["source_contact_coverage"] = dict(
                zip(
                    CONTACT_COVERAGE_FIELDS,
                    context["source_contact_coverage"],
                    strict=True,
                )
            )
        if (
            record.msg is Event.SOURCE_PROVIDER_FAILED
            and isinstance(context, dict)
            and _safe_shift(context.get("source_shift"))
        ):
            safe.extra["source_shift"] = {
                key: value
                for key, value in zip(
                    ("check", "collection", "record_kind", "record"),
                    context["source_shift"],
                    strict=False,
                )
                if value is not None
            }
        if (
            record.msg is Event.SOURCE_PROVIDER_FAILED
            and isinstance(context, dict)
            and _safe_reread(context.get("source_reread"))
        ):
            # One collection's data changed while it was being read, and it
            # is read again whole (#2910): the same failure word the refresh
            # logs once its retries are spent, so one search finds both, and
            # the same check and collection words as its source_shift (#2911).
            check, collection, reread, rereads = context["source_reread"]
            safe.extra["source_reread"] = {
                "failure": "shifted_scan",
                **({} if check is None else {"check": check}),
                "collection": collection,
                "reread": reread,
                "of": rereads,
            }
        if (
            record.msg is Event.SOURCE_PROVIDER_FAILED
            and isinstance(context, dict)
            and _safe_reread_stop(context.get("source_reread_stop"))
        ):
            # A shifted collection that was not read again, and why (#2910);
            # a time stop's limit and elapsed seconds are logged above.
            check, collection, stop, rereads = context["source_reread_stop"]
            safe.extra["source_reread_stop"] = {
                "failure": "shifted_scan",
                **({} if check is None else {"check": check}),
                "collection": collection,
                "stopped": stop,
                "rereads": rereads,
            }
        if (
            record.msg is Event.TASK_STARTED
            and isinstance(context, dict)
            and _safe_organizations(context.get("source_organizations"))
        ):
            value = context["source_organizations"]
            safe.extra["source_organizations"] = {
                "reached": value["reached"],
                "skipped": dict(value["skipped"]),
                "families_without_members": value["families_without_members"],
            }
        if (
            record.msg is Event.TASK_STARTED
            and isinstance(context, dict)
            and _safe_unlisted_giving(context.get("source_unlisted_giving"))
        ):
            # Re-checked like the other fields: numbers and dates only.
            from .source.loading import logged_unlisted_giving

            safe.extra["source_unlisted_giving"] = logged_unlisted_giving(
                context["source_unlisted_giving"]
            )
        if (
            record.msg is Event.TASK_STARTED
            and isinstance(context, dict)
            and _safe_doubled_memberships(context.get("source_doubled_memberships"))
        ):
            # Re-checked like the other fields: numbers only.
            from .source.loading import logged_doubled_memberships

            safe.extra["source_doubled_memberships"] = logged_doubled_memberships(
                context["source_doubled_memberships"]
            )
        if (
            record.msg is Event.TASK_STARTED
            and isinstance(context, dict)
            and _safe_adjusted_giving(context.get("source_adjusted_giving"))
        ):
            # Re-checked like the other fields: counts and record ids only.
            safe.extra["source_adjusted_giving"] = context["source_adjusted_giving"]
        if (
            record.msg is Event.SOURCE_INVALID
            and isinstance(context, dict)
            and _safe_refused_record(context.get("source_refused_record"))
        ):
            # Re-checked like the other fields, named as in source_shift and
            # source_unlisted_giving. A date that can't be read is null.
            safe.extra["source_refused_record"] = dict(
                zip(
                    ("record_kind", "record", "fund", "date"),
                    context["source_refused_record"],
                    strict=True,
                )
            )
        if (
            record.msg is Event.SOURCE_INVALID
            and isinstance(context, dict)
            and _safe_giving_disagreement(context.get("source_giving_disagreement"))
        ):
            # Re-checked like the other fields: two counts.
            count, of = context["source_giving_disagreement"]
            safe.extra["source_giving_disagreement"] = {"records": count, "of": of}
        if (
            record.msg is Event.SOURCE_MINISTRY_NAME_REPAIRED
            and isinstance(context, dict)
            and _duid(context.get("ministry_duid"))
        ):
            safe.extra["ministry_duid"] = context["ministry_duid"]
        if (
            record.msg is Event.REPORT_SHAPING_FAILED
            and isinstance(context, dict)
            and context.get("shaping") in SHAPING_STEPS
        ):
            safe.extra["shaping"] = context["shaping"]
        if (
            record.msg is Event.ADMIN_INPUT_REFUSED
            and isinstance(context, dict)
            and is_clean(context.get("refusal"))
        ):
            # Re-checked like the other fields: only the closed refusal
            # keys, and the refused user's internal id (#1403).
            safe.extra["refusal"] = dict(context["refusal"])
            if isinstance(context.get("actor_id"), UUID):
                safe.extra["actor_id"] = str(context["actor_id"])
        if (
            record.msg is Event.FAMILY_SUBMIT_FAILED
            and isinstance(context, dict)
            and _safe_submit(context.get("submit"))
        ):
            # Re-checked like the other fields (#3317).
            safe.extra["submit"] = dict(context["submit"])
        if (
            record.msg is Event.MAIL_PROVIDER_FAILED
            and isinstance(context, dict)
            and _safe_mail_refused(context.get("mail_refused"))
        ):
            # Re-checked like the other fields (#3744).
            families, code = context["mail_refused"]
            safe.extra["mail_refused"] = {"families_in_a_row": families, "code": code}
        if debug_logging_enabled():
            # The debug details are the only free text in a line. Scrub each
            # value before serialization. The current request's secrets come
            # from the middleware's context; a record logged after the
            # middleware returned (django.request) carries its request instead.
            # Outside any request there are no literals, only the URL patterns.
            secrets = _REQUEST_SECRETS.get() + request_secrets(
                getattr(record, "request", None)
            )
            safe.extra["debug"] = {
                key: redact_secrets(value, secrets)
                for key, value in _debug_details(record).items()
            }
        # Defense in depth for any future free-text field: the URL patterns
        # alone stay inside one JSON string, so they cannot break the line.
        return redact_secrets(super().format(safe))


def configure_logging(config: dict | None = None) -> None:
    """Install redacted JSONL on stderr via shared logging; no provider handlers."""
    logger = setup_logging(verbose=True, debug=debug_logging_enabled())
    for handler in logger.handlers:
        handler.setFormatter(SafeJsonFormatter())
    # Django installs its own console/server handlers before calling this hook.
    # Remove those parallel outputs or token-bearing request paths could bypass
    # our root formatter. Server/worker entrypoints must preserve this routing.
    for name in (
        "django",
        "django.server",
        "gunicorn.error",
        "gunicorn.access",
        "celery",
    ):
        child = logging.getLogger(name)
        for handler in child.handlers:
            handler.close()
        child.handlers.clear()
        child.propagate = True


class CorrelationMiddleware:
    """Assign internal per-request IDs; never trust a browser-supplied trace ID."""

    def __init__(self, get_response):
        """Retain the next synchronous Django handler."""
        self.get_response = get_response

    def __call__(self, request):
        """Restore context even when a downstream handler raises an exception."""
        # Also expose this request's secrets to the formatter for the whole
        # request, so a token logged in any form is scrubbed (#311).
        secrets = _REQUEST_SECRETS.set(request_secrets(request))
        # A request the automation dispatcher built (#2779) keeps its
        # invocation's correlation, so one command's effects share one ID;
        # only that class, which no web server creates, may supply one.
        from parishkit.automation.requests import is_automation_request

        inherited = (
            getattr(request, "automation_correlation", None)
            if is_automation_request(request)
            else None
        )
        try:
            with correlation(inherited) as identifier:
                request.correlation_id = identifier
                response = self.get_response(request)
                response["X-Correlation-ID"] = str(identifier)
                return response
        finally:
            _REQUEST_SECRETS.reset(secrets)
