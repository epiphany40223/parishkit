"""Fixed operational alert content, never an arbitrary-text notification API.

This compiler establishes content shape and privacy, not authorization to send.
The durable incident owner and isolated dispatch consumer must independently
bind the alert to its occurrence, current Admin recipient and configuration.
Campaign templates, Family data, credentials and access URLs have no input slot.
"""

import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from html import escape
from types import MappingProxyType
from uuid import UUID

from parishkit.stewardship.campaigns.domain import SystemMode

from .update_facts import OUTCOMES, REFUSED_DOWN, UpdateFacts


class IncidentKind(StrEnum):
    """Reviewed conditions; later-phase producers do not activate by naming one."""

    DATABASE_UNAVAILABLE = "database_unavailable"
    STORAGE_INTEGRITY = "storage_integrity"
    TASK_FAILED = "task_failed"
    SYSTEM_FAILURE = "system_failure"
    SOURCE_REFRESH_FAILED = "source_refresh_failed"
    SOURCE_STALE = "source_stale"
    SOURCE_TENANT_MISMATCH = "source_tenant_mismatch"
    SOURCE_DESTRUCTIVE_CHANGE = "source_destructive_change"
    MAIL_PROVIDER_UNAVAILABLE = "mail_provider_unavailable"
    SCHEDULER_LAG = "scheduler_lag"
    WORKER_UNAVAILABLE = "worker_unavailable"
    ADMIN_ABUSE = "admin_abuse"
    FAMILY_ABUSE = "family_abuse"
    LIMITER_UNAVAILABLE = "limiter_unavailable"
    LIMITER_STATE_LOST = "limiter_state_lost"
    PUBLICATION_AMBIGUOUS = "publication_ambiguous"
    PRODUCTION_CLEANUP_FAILED = "production_cleanup_failed"
    BACKUP_RPO_BREACH = "backup_rpo_breach"
    BACKUP_OFFSITE_FAILED = "backup_offsite_failed"
    # The newest backup sealed to a different public key than the one before.
    BACKUP_KEY_CHANGED = "backup_key_changed"
    # Source snapshot retention was skipped by several refreshes in a row.
    SOURCE_RETENTION_FAILING = "source_retention_failing"
    PURGE_INCONSISTENCY = "purge_inconsistency"
    PURGE_CLEANUP_FAILED = "purge_cleanup_failed"
    # Admin automation sessions (ADM-11): fixed text naming no session, label
    # or Family; the detail is in the notices on Automation access.
    AUTOMATION_APPROVED = "automation_approved"
    AUTOMATION_IRREVERSIBLE = "automation_irreversible"
    AUTOMATION_POLICY_CHANGE = "automation_policy_change"
    AUTOMATION_REFUSED = "automation_refused"
    # Web stopped answering its liveness check (#392 L1; jobs.web_health).
    WEB_UNHEALTHY = "web_unhealthy"
    # A Family's submit ended in an internal error (#3317; jobs.submit_health).
    FAMILY_SUBMIT_FAILED = "family_submit_failed"
    # What the server's updater reports (#3553; jobs.update_health).
    UPDATE_FAILED = "update_failed"
    UPDATE_CHECKS_STOPPED = "update_checks_stopped"
    # The server's disk is low or nearly full (#3768; jobs.disk_health).
    DISK_LOW = "disk_low"
    # Mail that waits for a person (jobs.failed_send_health): go-live's mail
    # preparation failed (#3724), and emails of a send that nothing sends any
    # more (#3734).
    MAIL_PREPARATION_FAILED = "mail_preparation_failed"
    SEND_EMAILS_FAILED = "send_emails_failed"
    # Two failures that were filed as system_failure before (#3766), so that one
    # held back the other's alert: a backup refused for want of a usable key
    # (#2548), and a refused address that could not be set aside (#1201).
    BACKUP_KEY_UNUSABLE = "backup_key_unusable"
    RETRY_REFUSAL_UNRECORDED = "retry_refusal_unrecorded"
    # An accepted refresh left many fewer Families in the campaign (#4052;
    # source.families_lost). The one WARNING that is told, once.
    FAMILIES_LOST = "families_lost"
    # The server's clock was set back (#4141; jobs.clock_health).
    CLOCK_SET_BACK = "clock_set_back"


class IncidentLevel(StrEnum):
    """Durable incident severity is distinct from delivery outcome."""

    WARNING = "WARNING"
    CRITICAL = "CRITICAL"


class AlertPhase(StrEnum):
    """A recovery notification cannot silently masquerade as a fresh failure."""

    OPENED = "opened"
    ESCALATED = "escalated"
    REPEATED = "repeated"
    RESOLVED = "resolved"


def gettext_noop(message):
    """Mark ``message`` for translation extraction and return it unchanged.

    A local stand-in for Django's ``gettext_noop``, which reads the
    ``USE_I18N`` setting: this module is imported by every command and
    service before Django settings exist (``cli`` through ``deployment`` and
    ``operational_policy``), so it must not touch them at import. The name is
    one ``makemessages`` already extracts.
    """
    return message


# The titles and resolved instructions are marked for translation
# (gettext_noop keeps each a plain string): alerts send them as written, and
# System logs shows them translated (audit.log_details, #633).
TITLES = MappingProxyType(
    {
        IncidentKind.DATABASE_UNAVAILABLE: gettext_noop("Database unavailable"),
        # The critical-problems banner's words, for its only cause: report
        # figures (#4257).
        IncidentKind.STORAGE_INTEGRITY: gettext_noop("Report figures did not verify"),
        IncidentKind.TASK_FAILED: gettext_noop("Background task failed"),
        IncidentKind.SYSTEM_FAILURE: gettext_noop(
            "System operation requires attention"
        ),
        IncidentKind.SOURCE_REFRESH_FAILED: gettext_noop("Parish data refresh failed"),
        IncidentKind.SOURCE_STALE: gettext_noop("Parish data refresh is overdue"),
        IncidentKind.SOURCE_TENANT_MISMATCH: gettext_noop(
            "Parish data organization mismatch"
        ),
        IncidentKind.SOURCE_DESTRUCTIVE_CHANGE: gettext_noop(
            "Unexpected parish data loss"
        ),
        IncidentKind.MAIL_PROVIDER_UNAVAILABLE: gettext_noop("Email sending failed"),
        IncidentKind.SCHEDULER_LAG: gettext_noop("Scheduled work is overdue"),
        IncidentKind.WORKER_UNAVAILABLE: gettext_noop("Background worker unavailable"),
        IncidentKind.ADMIN_ABUSE: gettext_noop("Sustained Admin sign-in abuse"),
        IncidentKind.FAMILY_ABUSE: gettext_noop("Sustained Family sign-in abuse"),
        IncidentKind.LIMITER_UNAVAILABLE: gettext_noop(
            "Sign-in rate limiter unavailable"
        ),
        IncidentKind.LIMITER_STATE_LOST: gettext_noop(
            "Sign-in rate limiter state was lost"
        ),
        IncidentKind.PUBLICATION_AMBIGUOUS: gettext_noop(
            "Parish data publication is uncertain"
        ),
        IncidentKind.PRODUCTION_CLEANUP_FAILED: gettext_noop(
            "Campaign preparation cleanup failed"
        ),
        IncidentKind.BACKUP_RPO_BREACH: gettext_noop("Required backup is overdue"),
        IncidentKind.BACKUP_OFFSITE_FAILED: gettext_noop("Off-site backup copy failed"),
        IncidentKind.BACKUP_KEY_CHANGED: gettext_noop("Backup encryption key changed"),
        IncidentKind.SOURCE_RETENTION_FAILING: gettext_noop(
            "Parish data cleanup keeps failing"
        ),
        IncidentKind.PURGE_INCONSISTENCY: gettext_noop(
            "Campaign purge is inconsistent"
        ),
        IncidentKind.PURGE_CLEANUP_FAILED: gettext_noop(
            "Campaign purge cleanup failed"
        ),
        IncidentKind.AUTOMATION_APPROVED: gettext_noop(
            "An automation session was approved"
        ),
        IncidentKind.AUTOMATION_IRREVERSIBLE: gettext_noop(
            "An automation session took an irreversible action"
        ),
        IncidentKind.AUTOMATION_POLICY_CHANGE: gettext_noop(
            "An automation session changed user access, integration keys or "
            "notification settings"
        ),
        IncidentKind.AUTOMATION_REFUSED: gettext_noop(
            "An automation session was refused"
        ),
        IncidentKind.WEB_UNHEALTHY: gettext_noop("Web server is not responding"),
        IncidentKind.FAMILY_SUBMIT_FAILED: gettext_noop(
            "A response from a Family was not saved in full"
        ),
        IncidentKind.UPDATE_FAILED: gettext_noop(
            "The server could not update Stewardship"
        ),
        IncidentKind.UPDATE_CHECKS_STOPPED: gettext_noop(
            "The server may have stopped looking for updates"
        ),
        IncidentKind.DISK_LOW: gettext_noop("The server disk is filling up"),
        IncidentKind.MAIL_PREPARATION_FAILED: gettext_noop(
            "Preparing mail after going live failed"
        ),
        IncidentKind.SEND_EMAILS_FAILED: gettext_noop(
            "Email of a send failed before it was sent"
        ),
        # The critical-problems banner's words for both.
        IncidentKind.BACKUP_KEY_UNUSABLE: gettext_noop(
            "Backup refused: no usable backup encryption key"
        ),
        IncidentKind.RETRY_REFUSAL_UNRECORDED: gettext_noop(
            "A refused email address could not be set aside"
        ),
        IncidentKind.FAMILIES_LOST: gettext_noop(
            "A ParishSoft refresh left fewer Families in the campaign"
        ),
        IncidentKind.CLOCK_SET_BACK: gettext_noop("The server clock was set back"),
    }
)

# The automation kinds, which the web login may observe and the maintenance
# task resolves after an hour without events (automation_sessions.py).
AUTOMATION_KINDS = (
    IncidentKind.AUTOMATION_APPROVED,
    IncidentKind.AUTOMATION_IRREVERSIBLE,
    IncidentKind.AUTOMATION_POLICY_CHANGE,
    IncidentKind.AUTOMATION_REFUSED,
)
_AUTOMATION_INSTRUCTION = (
    "Review the automation notices on Automation access. They name the "
    "automation session and what it did."
)
_AUTOMATION_RESOLVED = gettext_noop(
    "No further automation events of this kind in the last hour. Review the "
    "automation notices on Automation access if you have not already."
)
_UPDATE_RESOLVED = gettext_noop(
    "The server no longer reports this problem. The last line of Home shows "
    "the installed version and what is known about updates."
)
_ABUSE_RESOLVED = gettext_noop(
    "There are no longer unusually many failed sign-ins. Nothing needs to be done."
)
# A healthy check ends these, so System logs says "Recovered" of them, although their
# RESOLVED message has words of its own.
RECOVERED_KINDS = frozenset(
    {
        IncidentKind.SCHEDULER_LAG,
        IncidentKind.LIMITER_UNAVAILABLE,
        IncidentKind.LIMITER_STATE_LOST,
        IncidentKind.ADMIN_ABUSE,
        IncidentKind.FAMILY_ABUSE,
    }
)
# These end by six quiet hours (operational_policy.QUIET_KINDS), and send no
# message then (#3766): only System logs shows this.
_QUIET_RESOLVED = gettext_noop(
    "It has not happened again in six hours. That does not show that the cause "
    "is gone, so look into it if nobody has."
)


# What still works and what to do on the page the alert links (``PAGES``), for
# the kinds a parish is likely to get and those whose page alone cannot say it.
# Each is true in every state the page can be in when it is read, so it names
# only what is always there. Mirrored word for word in
# stewardship_ops_content_v2; other kinds use the general sentence, which names
# the page (``render_alert``).
INSTRUCTIONS = MappingProxyType(
    {
        IncidentKind.BACKUP_KEY_CHANGED: (
            "A backup in the last two days was sealed to a different "
            "encryption key than the backup before it. Unless the server "
            "operator installed a new key on purpose, new backups may not open "
            "with the kept private key. Ask the operator to open the "
            "newest backup with each kept copy of the private key, as the "
            "backup runbook describes."
        ),
        # Its page says that the cause is in System logs, and has Retry only for
        # some tasks (#4195).
        IncidentKind.TASK_FAILED: (
            "This does not stop the Family form: the work is done behind the scenes, "
            "such as updating the report figures. Open Background work, which lists "
            "the failed tasks, newest first. The page of the task says where to find "
            "the cause. If it has no Retry button, ask your server operator."
        ),
        # "May": a refused key fails again, and unusable settings plan no refresh.
        # Families' emails come first, as Help says. The last sentence is true at
        # any time: only an open go-live may wait for a person (#4457).
        IncidentKind.SOURCE_REFRESH_FAILED: (
            "The site keeps using the ParishSoft data it already has, and the next "
            "scheduled refresh may put this right. If emails to Families are going "
            "out, look into it once they are sent. Open System health: its "
            "ParishSoft refresh tile says what is known, and links what to do next. "
            "If you are going live, also open Go live: it says whether you must do "
            "something."
        ),
        IncidentKind.SOURCE_STALE: (
            "The site keeps using the ParishSoft data it already has, without the "
            "changes made there since. If emails to Families are going out, look "
            "into it once they are sent. Open System health: its ParishSoft refresh "
            "tile says how old the data is, and links Refresh from ParishSoft."
        ),
        IncidentKind.SOURCE_DESTRUCTIVE_CHANGE: (
            "Nothing was removed: a ParishSoft refresh would have removed too much, "
            "so it was refused. Later ones are refused too until this is settled. "
            "The site keeps using the data it already has. Open System health: its "
            "ParishSoft refresh tile says what to do."
        ),
        # "Or settings": it also opens when the settings name an organization other
        # than the loaded data's, and then no refresh runs at all.
        IncidentKind.SOURCE_TENANT_MISMATCH: (
            "The ParishSoft key or settings no longer match the organization of this "
            "site, so no new data is loaded. The site keeps using the data it already "
            "has. Check with the parish before you change anything. Open System "
            "health: its ParishSoft refresh tile says more."
        ),
        # It does not name Take a backup now, which is greyed while a request
        # waits and cannot help when the server does not look for requests.
        IncidentKind.BACKUP_RPO_BREACH: (
            "This does not stop the site, but its newest changes are in no backup. "
            "Ask your server operator to check the backup schedule. Open System "
            "health: its Backups tile says when the last backup finished, if any "
            "has."
        ),
        IncidentKind.BACKUP_OFFSITE_FAILED: (
            "This does not stop the backups on the server, but at least one recent "
            "backup has no off-site copy. Open System health: its Backups tile says "
            "what is known, and links the settings, Off-site backups (Google "
            "Drive). Choose Test access there. If it passes, ask your server "
            "operator."
        ),
        # True of every cause (#3791): "may", since the fault of a leader email
        # or a security notice stops no email to Families.
        IncidentKind.MAIL_PROVIDER_UNAVAILABLE: (
            "Email to Families may have stopped. Open System health: its Mail "
            "tile says what happened and what to do."
        ),
        IncidentKind.SOURCE_RETENTION_FAILING: (
            "Removing old ParishSoft copies was skipped by the last three "
            "refreshes, or kept stopping at its time or lock limits with old "
            "copies left, so the database keeps growing. Refreshes still "
            "work. Ask the server operator to check the System log and the "
            "worker log for the cause."
        ),
        # The next six since #4257. This one comes for any late work, not only
        # for email. Remaining also counts the emails not prepared yet, which the
        # page's other numbers leave out. A pause (also one after a mail outage) and
        # a sending limit hold email up without a fault, and Mail queue names them.
        IncidentKind.SCHEDULER_LAG: (
            "Some work of the site is late. If an invitation or a reminder is going "
            "out, some Families may not have it yet. Open Mail queue: Remaining says "
            "how many of its emails are still to be sent. If that does not go down "
            "within ten minutes, and the page names no pause and no sending limit, "
            "call your IT person. If the page says that no send is in progress, "
            "something else is late, such as a report: System logs says what."
        ),
        # Valkey counts the tries, and hands out the task that sends this alert
        # too: if it stopped, the alert comes only once it is back.
        IncidentKind.LIMITER_UNAVAILABLE: (
            "Families who type their code cannot sign in, and nobody can sign in to "
            "the Admin portal. The links in the emails still work, and whoever is "
            "already signed in can go on. Emails may wait, and then go out by "
            "themselves. This is often over when this message "
            "arrives: a second message then says that it has ended. If that does "
            "not come within ten minutes, call your IT person, who should check "
            "that Valkey is running."
        ),
        IncidentKind.LIMITER_STATE_LOST: (
            "This is usual after an update or a restart of the server. The site lost "
            "its count of failed sign-ins and has started a new one. Everybody can "
            "sign in as before. Nothing needs to be done. If it comes without an "
            "update or a restart, tell your IT person."
        ),
        IncidentKind.ADMIN_ABUSE: (
            "Many tries to sign in to the Admin portal have failed for more than ten "
            "minutes. The site slows down such tries by itself, and only people "
            "listed on Users get in. Nothing needs to be done, unless somebody on "
            "that list is still refused after fifteen minutes: then call your IT "
            "person."
        ),
        # Links that are refused count too, so it can be the parish's own Families.
        IncidentKind.FAMILY_ABUSE: (
            "Many tries to sign in as a Family have failed for more than ten minutes. "
            "The site slows down such tries by itself, and shows no answers without a "
            "right code or link. Nothing needs to be done, unless Families say that "
            "their code or link is refused: then call your IT person. A Family that "
            "is told to wait ten minutes can use the link in its email meanwhile."
        ),
        # A check that differs calculates nothing: the figures are made anew
        # when an answer, a refresh or a new day changes what they rest on.
        IncidentKind.STORAGE_INTEGRITY: (
            "The site counted the figures of the response reports again, and some "
            "did not agree. No answers are lost. The figures are made anew with the "
            "next answer or ParishSoft refresh. Nothing needs to be done, unless "
            "this alert comes again: then tell your IT person."
        ),
        # No apostrophe or other HTML-special character: the SQL twin
        # (stewardship_ops_content_v2) inserts instructions unescaped. The guide
        # has the commands, which need the names of this site.
        IncidentKind.WEB_UNHEALTHY: (
            "The web server has not answered three health checks in a row, a minute "
            "apart, so the Admin portal and the Family form may not open. Try both. "
            "If one does not open, call your IT person at once: the guide "
            "Stewardship launch runbooks, section Outside monitor, step 4, says how "
            "to read the log of the web server and restart it. If both open, nothing "
            "needs to be done: a second message says when this has ended."
        ),
        # No apostrophe here either. It names no Family: alerts carry no
        # personal data, and System health names the Family.
        IncidentKind.FAMILY_SUBMIT_FAILED: (
            "A Family pressed Submit and the system failed, so all or part of "
            "their response was not saved. Open System health, which names the "
            "Family and says what was lost. Check the latest review decisions on "
            "their requests, then report the problem to the server operator "
            "with the Family DUID and the time."
        ),
        # No apostrophe in these either. They quote nothing the updater
        # reports: Home shows that, read from the same file.
        IncidentKind.UPDATE_FAILED: (
            "The server tried to update Stewardship and could not. The site "
            "normally keeps working with the version it has; if it does not "
            "open, call your IT person at once. Otherwise open Home, which says "
            "what happened and what to do."
        ),
        IncidentKind.UPDATE_CHECKS_STOPPED: (
            "No check for updates has worked for three days or more, or the "
            "report of the updater on the server cannot be used. The site "
            "itself keeps working, but newer versions, security fixes among "
            "them, may not be installed. Ask your IT person to look at the "
            "updater on the server."
        ),
        # True of a low disk and of one nearly full; no apostrophe here either.
        IncidentKind.DISK_LOW: (
            "The server is running out of disk space. Backups and updates may "
            "soon fail, and a full disk stops the site. Ask your server "
            "operator to free some space or enlarge the disk. Open System "
            "health: its Version and services tile says how much is free."
        ),
        IncidentKind.MAIL_PREPARATION_FAILED: (
            "The site could not prepare the mail that was already due when the "
            "campaign went live. No invitation, reminder or report email goes out "
            "until that is done. Open Production activation and choose Retry, if "
            "nobody has yet. If it fails again, ask your server operator."
        ),
        # "Invitation email", as the page says: letters may have gone out. By the
        # site's records it is always true: only a draft in Testing mode is cleaned,
        # and one back from Production never reached its start. Only a restored
        # backup from before the invitations would not know of them. The page offers
        # no Retry while a retry runs, when a new test email is needed or once the
        # campaign has ended, and says so (#4488).
        IncidentKind.PRODUCTION_CLEANUP_FAILED: (
            "Going live could not finish deleting the Testing data. No invitation "
            "email has gone to any Family. Open Go live and choose Retry once, if "
            "the page offers it; otherwise it says what to do. If the deletion fails "
            "again, call your IT person."
        ),
        IncidentKind.SEND_EMAILS_FAILED: (
            "At least one email of a send (an invitation, a reminder or a report "
            "email) failed before it was sent, and the site no longer tries to send "
            "it. Open Sent mail: Failed (before it was sent) lists each one that was "
            "prepared. Open the email and choose Try again now; if that is greyed, the "
            "page says why. One that could not be prepared is not listed there: open "
            "Background work, show the failed tasks, open its task and retry it there. "
            "If mail is paused, resume it first. If many failed, or one fails again, "
            "ask your server operator. Once the cause is fixed, you can try many again "
            "at once: on Sent mail, choose Failed (before it was sent) under Delivery, "
            "select the emails and choose Try again now. This alert comes again once a "
            "day while such an email is left."
        ),
        IncidentKind.BACKUP_KEY_UNUSABLE: (
            "A backup was refused because the site has no usable backup encryption "
            "key. No backup is made until that is put right. Ask your server "
            "operator to install the key, as the backup runbook describes. This "
            "alert ends when a backup has finished again."
        ),
        IncidentKind.RETRY_REFUSAL_UNRECORDED: (
            "The mail service refused an email address for good, but the site could "
            "not set the address aside, so later emails still go to it. Open System "
            "health: its Mail tile links the email and says what to do."
        ),
        # No apostrophe here either. System health has the two counts.
        IncidentKind.FAMILIES_LOST: (
            "The campaign has noticeably fewer Families than before. Those that "
            "are gone get no email and cannot sign in. Look in ParishSoft. If "
            "they are missing by mistake, put them back, then choose Refresh now on "
            "Refresh from ParishSoft. Otherwise they return only with the next "
            "scheduled refresh. If this is right, there is nothing to do. Open "
            "System health: its ParishSoft refresh tile says how many there are "
            "and were."
        ),
        # No apostrophe here either. System health says by how much.
        IncidentKind.CLOCK_SET_BACK: (
            "The clock of the server went back by more than five minutes. Ask your "
            "server operator to check the date and time of the server now. If they "
            "are wrong, nobody can sign in to this portal with Google, and email can "
            "be refused, until the operator corrects them, best with time "
            "synchronization. If they are right, Administrators may have to sign in "
            "again, and work and email queued before that start again by themselves "
            "when the clock has caught up. If that takes more than a day, ask your "
            "server operator for help. The Family form keeps working. Open System "
            "health: its Version and services tile says by about how much the clock "
            "went back, and when that work starts again."
        ),
        **dict.fromkeys(AUTOMATION_KINDS, _AUTOMATION_INSTRUCTION),
    }
)


# A resolved notice that must not read as "recovered": the key-change episode
# ends when the change is no longer recent, not when anyone confirmed the key.
# Mirrored word for word in stewardship_ops_content_v2.
RESOLVED_INSTRUCTIONS = MappingProxyType(
    {
        IncidentKind.BACKUP_KEY_CHANGED: gettext_noop(
            "The backup encryption key change is no longer recent. If you "
            "have not already, ask the server operator to confirm that each "
            "kept copy of the private key opens a new backup, as the backup "
            "runbook describes."
        ),
        # It ends after a halt only once Family email is accepted again
        # (#3866), but emails may still wait for another reason, such as a
        # pause. "If": an outage alone normally fails no email (#4433). Failed, not
        # Needs attention, which leaves out a leader email or a notice that failed.
        IncidentKind.MAIL_PROVIDER_UNAVAILABLE: gettext_noop(
            "The mail service answers, but email to Families may still be "
            "stopped. Open System health: its Mail tile says whether it is, "
            "and what to do. If an email failed meanwhile, it is not sent again by "
            "itself: Sent mail lists it under Failed."
        ),
        # Never "recovered": it also ends when a newer backup waits for its copy, or
        # copies are turned off (backup_health.offsite_failing).
        IncidentKind.BACKUP_OFFSITE_FAILED: gettext_noop(
            "A copy was made, the newest backup still waits for its copy, or off-site "
            "copies were turned off. Open System health: its Backups tile says which."
        ),
        # It can also end by an acknowledgement or a day's quiet, so it never
        # says the Family got through.
        IncidentKind.FAMILY_SUBMIT_FAILED: gettext_noop(
            "The failure is no longer current: each Family has submitted "
            "since, or an Administrator acknowledged the problem, or a day "
            "has passed. If a Family still has not submitted, contact them."
        ),
        # Never "recovered": emails may still be waiting their turn.
        IncidentKind.SCHEDULER_LAG: gettext_noop(
            "Nothing is late any more. If an invitation or a reminder is going out, "
            "Remaining on Mail queue says how many of its emails are still to be sent."
        ),
        IncidentKind.LIMITER_UNAVAILABLE: gettext_noop(
            "Families can sign in with their code again, and you can sign in to the "
            "Admin portal. Nothing more needs to be done. If this comes often, tell "
            "your IT person."
        ),
        IncidentKind.LIMITER_STATE_LOST: gettext_noop(
            "The site counts failed sign-ins as before. Nothing needs to be done."
        ),
        **dict.fromkeys(
            (IncidentKind.ADMIN_ABUSE, IncidentKind.FAMILY_ABUSE), _ABUSE_RESOLVED
        ),
        IncidentKind.UPDATE_FAILED: _UPDATE_RESOLVED,
        IncidentKind.UPDATE_CHECKS_STOPPED: _UPDATE_RESOLVED,
        IncidentKind.DISK_LOW: gettext_noop(
            "The server has enough free disk space again. Open System health: "
            "its Version and services tile says how much is free."
        ),
        IncidentKind.MAIL_PREPARATION_FAILED: gettext_noop(
            "That mail is prepared now, or is no longer needed. Scheduled mail goes "
            "out again, unless it is paused or stopped. The Mail queue shows what is "
            "being sent."
        ),
        IncidentKind.SEND_EMAILS_FAILED: gettext_noop(
            "No email that failed before it was sent waits for you any more. Each was "
            "tried again or stopped, or is no longer needed or possible. Sent mail "
            "shows what became of the emails that were made."
        ),
        IncidentKind.BACKUP_KEY_UNUSABLE: gettext_noop(
            "A backup has finished again, so the site has a usable backup "
            "encryption key."
        ),
        # Never "recovered": the go-live may have been stopped.
        IncidentKind.PRODUCTION_CLEANUP_FAILED: gettext_noop(
            "The cleanup has finished, or the go-live was stopped. Go live shows which."
        ),
        # Its end sends no message, so only System logs shows this (#4052).
        IncidentKind.FAMILIES_LOST: gettext_noop(
            "This warning ends when most of the Families are back, or after a "
            "week. If the campaign loses more Families, a new warning starts."
        ),
        IncidentKind.CLOCK_SET_BACK: gettext_noop(
            "The clock has caught up with the time from before it was set back. "
            "Work and email that waited for that start again by themselves. If "
            "nobody has checked the time setting of the server yet, ask your server "
            "operator to do so."
        ),
        **dict.fromkeys(
            (
                IncidentKind.TASK_FAILED,
                IncidentKind.STORAGE_INTEGRITY,
                IncidentKind.SYSTEM_FAILURE,
                IncidentKind.RETRY_REFUSAL_UNRECORDED,
            ),
            _QUIET_RESOLVED,
        ),
        **dict.fromkeys(AUTOMATION_KINDS, _AUTOMATION_RESOLVED),
    }
)


# The Admin page each alert links, as (page name, address path) (#3766): one
# that shows the problem in the state the site is in when the alert goes out.
# Fixed text only: a page, a part of it or a fixed filter, never a Family, a
# name or an identifier. test_operational_links.py holds each to the page's
# real address.
_HEALTH = ("System health", "/admin/system/health/")
_MAIL_TILE = ("System health", "/admin/system/health/#health-mail")
_SOURCE_TILE = ("System health", "/admin/system/health/#health-source")
_BACKUPS_TILE = ("System health", "/admin/system/health/#health-backups")
_VERSION_TILE = ("System health", "/admin/system/health/#health-version")
_LOGS = ("System logs", "/admin/system/logs/")
_HOME = ("Home", "/admin/")
PAGES = MappingProxyType(
    {
        IncidentKind.DATABASE_UNAVAILABLE: _HEALTH,
        IncidentKind.STORAGE_INTEGRITY: _LOGS,
        # Unfiltered, the page lists only tasks that are not finished yet.
        IncidentKind.TASK_FAILED: (
            "Background work",
            "/admin/system/background/?state=failed",
        ),
        # Any CRITICAL entry without a kind of its own. System logs always has
        # it; System health may not know it.
        IncidentKind.SYSTEM_FAILURE: _LOGS,
        # Not System health, which does not open while the configured backup
        # key cannot be read, one of the causes.
        IncidentKind.BACKUP_KEY_UNUSABLE: _LOGS,
        IncidentKind.RETRY_REFUSAL_UNRECORDED: _MAIL_TILE,
        IncidentKind.SOURCE_REFRESH_FAILED: _SOURCE_TILE,
        IncidentKind.SOURCE_STALE: _SOURCE_TILE,
        IncidentKind.SOURCE_TENANT_MISMATCH: _SOURCE_TILE,
        IncidentKind.SOURCE_DESTRUCTIVE_CHANGE: _SOURCE_TILE,
        IncidentKind.SOURCE_RETENTION_FAILING: _SOURCE_TILE,
        IncidentKind.FAMILIES_LOST: _SOURCE_TILE,
        IncidentKind.MAIL_PROVIDER_UNAVAILABLE: _MAIL_TILE,
        # The late work that matters most is a send, which this page follows.
        # System health lists no late work; System logs says what is late (#4257).
        IncidentKind.SCHEDULER_LAG: ("Mail queue", "/admin/mail/queue/"),
        IncidentKind.WORKER_UNAVAILABLE: _HEALTH,
        IncidentKind.ADMIN_ABUSE: _LOGS,
        IncidentKind.FAMILY_ABUSE: _LOGS,
        IncidentKind.LIMITER_UNAVAILABLE: _LOGS,
        IncidentKind.LIMITER_STATE_LOST: _LOGS,
        IncidentKind.PUBLICATION_AMBIGUOUS: _HEALTH,
        # The Prepare step, with Retry and Stop go-live: Production is not
        # confirmed yet, so Production activation refuses to open.
        IncidentKind.PRODUCTION_CLEANUP_FAILED: (
            "Go live",
            "/admin/campaign/go-live/preparing/",
        ),
        IncidentKind.BACKUP_RPO_BREACH: _BACKUPS_TILE,
        IncidentKind.BACKUP_OFFSITE_FAILED: _BACKUPS_TILE,
        IncidentKind.BACKUP_KEY_CHANGED: _BACKUPS_TILE,
        IncidentKind.PURGE_INCONSISTENCY: _HEALTH,
        IncidentKind.PURGE_CLEANUP_FAILED: _HEALTH,
        IncidentKind.FAMILY_SUBMIT_FAILED: _VERSION_TILE,
        IncidentKind.DISK_LOW: _VERSION_TILE,
        IncidentKind.CLOCK_SET_BACK: _VERSION_TILE,
        # Where a person can act: the page with Retry, and the emails that
        # offer Try again now. System health lists both on its Mail tile.
        IncidentKind.MAIL_PREPARATION_FAILED: (
            "Production activation",
            "/admin/campaign/production/",
        ),
        IncidentKind.SEND_EMAILS_FAILED: (
            "Sent mail",
            # Not Needs attention, which also holds refused emails (#4420).
            "/admin/mail/sent/?state=stuck",
        ),
        IncidentKind.UPDATE_FAILED: _HOME,
        IncidentKind.UPDATE_CHECKS_STOPPED: _HOME,
        # The notices themselves, as Home links them (#1673).
        **dict.fromkeys(
            AUTOMATION_KINDS,
            ("Automation access", "/admin/users/automation/#automation-notices"),
        ),
    }
)
# The site does not answer, so there is no page to open.
NO_PAGE = frozenset({IncidentKind.WEB_UNHEALTHY})
# Only a scheme, an ASCII host (or bracketed IPv6 address) and a port: no
# sign-in name, path or query, and no character that HTML or a Slack link
# would read as markup.
_ORIGIN = re.compile(
    r"https?://(?:[A-Za-z0-9][A-Za-z0-9.-]{0,253}|\[[0-9A-Fa-f:.]{2,45}\])"
    r"(?::[0-9]{1,5})?"
)


# What the server's own notice says when an update left the site down (#3590;
# update_notice). Never sent by the portal, so it has no SQL twin.
UPDATE_DOWN_TITLE = "Stewardship is not working after an update"
UPDATE_DOWN_INSTRUCTION = (
    "The server tried to update Stewardship, could not, and left the site not "
    "working. Nobody can use it until somebody who can sign in to the server "
    "has put it right. Call your IT person at once."
)


def parish_clock_valid(timezone, date_format):
    """Whether an alert's zone and date format are the exact catalog values.

    The date format must already be a normalized code (never unset), so the
    private pipe carries one canonical spelling the SQL twin also reads.
    """
    # Imported here, not at module level: the web supervisor's master process
    # imports this module through observability, and schema_primitives loads
    # Django validators, which the master must never import.
    from parishkit.stewardship.schema_primitives import timezone_names
    from parishkit.stewardship.web import dates

    return (
        type(timezone) is str
        and timezone in timezone_names()
        and type(date_format) is str
        and date_format in dates.FORMATS
    )


def alert_time(alert, instant):
    """Show one stored UTC instant in the parish zone, naming the zone (#967).

    Uses the shared parish date format, e.g. "October 10, 2026 at 2:15 PM
    EDT"; the abbreviation tells the two fall-back hours apart. The SQL twin
    stewardship_alert_time_v1 (frozen migration 0043) renders the same text
    with PostgreSQL's to_char, whose "TZ" field gives the same abbreviation
    as zoneinfo (both read the IANA data, "ChST" and "+0545" included).
    """
    # Lazy for the same Django-free reason as parish_clock_valid.
    from parishkit.stewardship.web import dates

    return dates.format_instant(instant, alert.timezone, alert.date_format)


@dataclass(frozen=True)
class OperationalAlert:
    """Only bounded, non-personal incident facts may reach the content compiler."""

    incident_id: UUID
    kind: IncidentKind
    level: IncidentLevel
    phase: AlertPhase
    mode: SystemMode
    first_seen: datetime
    observed_at: datetime
    occurrences: int
    # The parish profile's IANA zone and date format code, which the shown
    # times use (#967); stored times stay UTC.
    timezone: str
    date_format: str
    # What the server's own notice of a failed update adds (#3590); None in
    # every alert of the portal's.
    update: UpdateFacts | None = None

    def __post_init__(self):
        """Reject untyped/free-text values and impossible counters or UTC times."""
        if (
            not isinstance(self.incident_id, UUID)
            or not parish_clock_valid(self.timezone, self.date_format)
            or not isinstance(self.kind, IncidentKind)
            or not isinstance(self.level, IncidentLevel)
            or not isinstance(self.phase, AlertPhase)
            or not isinstance(self.mode, SystemMode)
            or type(self.occurrences) is not int
            or not 1 <= self.occurrences <= 9_223_372_036_854_775_807
        ):
            raise ValueError("Invalid operational alert facts.")
        for name in ("first_seen", "observed_at"):
            instant = getattr(self, name)
            if not isinstance(instant, datetime) or instant.utcoffset() != timedelta(0):
                raise ValueError("Operational alert times must be canonical UTC.")
            object.__setattr__(self, name, instant.astimezone(UTC))
        if self.observed_at < self.first_seen or (
            self.phase is AlertPhase.ESCALATED
            and self.level is not IncidentLevel.CRITICAL
        ):
            raise ValueError("Invalid operational alert state.")
        if self.update is not None and not (
            isinstance(self.update, UpdateFacts)
            and self.kind is IncidentKind.UPDATE_FAILED
            and self.phase is AlertPhase.OPENED
        ):
            raise ValueError("Only an update that failed has update facts.")


@dataclass(frozen=True)
class OperationalContent:
    """Compiled alternatives contain no recipient, routing flag or mutable template."""

    subject: str
    html: str
    text: str


def render_alert(alert):
    """Render one fixed-content alert; mode is visible but never changes routing."""
    if not isinstance(alert, OperationalAlert):
        raise TypeError("Typed operational alert facts are required.")
    down = alert.update is not None and alert.update.site_down
    title = UPDATE_DOWN_TITLE if down else TITLES[alert.kind]
    status = "RESOLVED" if alert.phase is AlertPhase.RESOLVED else alert.level.value
    subject = f"[{alert.mode.value.upper()}] {status}: {title}"
    # The page the alert's link opens. One without a link, once the site answers
    # again, has its entry in System logs.
    page, _ = PAGES.get(alert.kind, _LOGS)
    instruction = (
        RESOLVED_INSTRUCTIONS.get(
            alert.kind,
            f"This condition has recovered. Open {page} if follow-up is needed.",
        )
        if alert.phase is AlertPhase.RESOLVED
        else INSTRUCTIONS.get(
            alert.kind,
            f"Administrator attention is required. Open {page} for details.",
        )
    )
    if down:
        instruction = UPDATE_DOWN_INSTRUCTION
    rows = (
        _update_rows(alert, status)
        if alert.update is not None
        else _incident_rows(alert, status)
    )
    text = title + "\n\n" + instruction + "\n\n"
    text += "\n".join(f"{label}: {value}" for label, value in rows)
    html = f"<h2>{escape(title)}</h2><p>{escape(instruction)}</p><dl>"
    html += "".join(
        f"<dt>{escape(label)}</dt><dd>{escape(value)}</dd>" for label, value in rows
    )
    return OperationalContent(subject, html + "</dl>", text)


def usable_origin(value):
    """The site's address without its trailing slash, or None (#3766).

    An alert must go out whatever the setting holds, so an address that is
    missing or unusable means "no link" and is never an error.
    """
    if type(value) is not str:
        return None
    origin = value.removesuffix("/")
    return origin if _ORIGIN.fullmatch(origin) else None


def page_link(kind, origin):
    """The page an alert of ``kind`` links, as (name, address), or None."""
    origin = usable_origin(origin)
    if origin is None or kind not in PAGES:
        return None
    name, path = PAGES[kind]
    return name, origin + path


def _incident_rows(alert, status):
    """The facts of an alert of the portal's, as its SQL twin has them."""
    return (
        ("Status", status),
        ("Notification", alert.phase.value),
        ("Deployment mode", alert.mode.value.title()),
        ("First observed", alert_time(alert, alert.first_seen)),
        ("Latest observation", alert_time(alert, alert.observed_at)),
        ("Occurrences", f"{alert.occurrences:,}"),
        ("Incident reference", str(alert.incident_id)),
    )


def _update_rows(alert, status):
    """The facts of the server's own notice; what is not known is left out."""
    update = alert.update
    earlier = update.site_down and update.outcome == "refused"
    rows = (
        ("Status", status),
        ("Deployment mode", alert.mode.value.title()),
        # The server sees only that it runs, not that it works.
        ("Site", "Not working" if update.site_down else "Running"),
        ("What happened", REFUSED_DOWN if earlier else OUTCOMES[update.outcome]),
        ("Cause", update.cause),
        ("Version before", update.running),
        ("Version to install", update.target),
        ("Time", alert_time(alert, alert.observed_at)),
        ("Update run", update.run),
    )
    return tuple(row for row in rows if row[1] is not None)
