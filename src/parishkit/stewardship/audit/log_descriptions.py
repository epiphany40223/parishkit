"""Plain-language explanations of log entry types for the System logs page.

The Type column shows the stored machine name (it is also what the filter
matches). These sentences say what an entry means to an Administrator. Types
without a sentence here fall back to a readable form of their name, so a new
event type is never shown blank; add a sentence when a type is common or its
name is unclear.

Every type the application itself defines (the audit ``Action`` and operational
``Event`` vocabularies, plus the audit types written directly by Python owners
and SQL triggers, listed in ``DIRECT_AUDIT_TYPES``) has a sentence; a guard test
enforces that. Types built from a prefix and a state, such as
``config_request_applied``, are explained by ``PREFIXES``; ``BUILT_TYPES``
closes the states of the prefixes System logs' Activity groups list.
"""

from django.utils.text import format_lazy
from django.utils.translation import gettext_lazy as _

from parishkit.stewardship.accounts.setup_delivery_models import SETUP_MAIL_STATES
from parishkit.stewardship.accounts.setup_notification_models import (
    SETUP_SLACK_STATES,
)
from parishkit.stewardship.jobs.models import TASK_ACTIONS

DESCRIPTIONS = {
    # Background work: the worker claims a task, reports progress, finishes.
    "task_created": _("A background task was queued."),
    "task_claim": _("A background worker started a task."),
    "task_progress": _("A background worker reported progress on a task."),
    "task_heartbeat": _("A background worker confirmed it is still working."),
    "task_complete": _("A background task finished successfully."),
    "task_retryable_failure": _(
        "A background task hit a temporary problem and will be retried."
    ),
    "task_permanent_failure": _("A background task failed and will not be retried."),
    "task_lease_expired": _(
        "A background worker stopped reporting; the task will be recovered."
    ),
    "task_recovery_retry": _("An interrupted background task was queued again."),
    "task_recovery_fail": _("An interrupted background task could not be recovered."),
    "task_failed": _(
        "A background task failed. The detail says what failed and whether it "
        "will be retried; if it will not, open its task page (Background work) "
        "to retry it once the cause is fixed."
    ),
    "task_timed_out": _(
        "Work was stopped because it ran or waited longer than its time limit. "
        "Background work is tried again automatically; a Family whose request "
        "waited too long is asked to try again. If this keeps happening, tell "
        "the server operator."
    ),
    "helper_timed_out": _(
        "A helper process was stopped because it ran longer than its time "
        "limit. Its work is retried; if this keeps happening, tell the server "
        "operator."
    ),
    "work_budget_reached": _(
        "Routine work reached its time budget and will continue on its next "
        "run. Nothing needs to be done."
    ),
    "task_lease_lost": _(
        "A background worker stopped reporting before finishing a task. The "
        "task is recovered and retried automatically; nothing needs to be done "
        "unless it keeps happening."
    ),
    # ParishSoft data.
    "source_promoted": _("New ParishSoft data became the current data."),
    "source_rejected": _(
        "A ParishSoft refresh was rejected, so the previous data was kept."
    ),
    "source_refresh_invalid": _(
        "ParishSoft returned data the system could not accept, or the "
        "ParishSoft settings were refused; the previous data was kept. The "
        "detail says which. Check the ParishSoft settings; if they are right, "
        "the next scheduled refresh tries again."
    ),
    # Counts only (#1034): which addresses gained or lost a Ministry is in
    # the retained ParishSoft data, never in the log.
    "ministry_leaders_changed": _(
        "Who leads which Ministry changed, after new ParishSoft data or a "
        "change to the campaign's Ministry leader roles or Ministries, or to "
        "which Ministries are active. Count is how many leader address and "
        "Ministry pairs were added and Matching count how many were removed; "
        "a leader's changed email address counts once each way."
    ),
    "chair_reconciled": _("Ministry chairs were matched to the new ParishSoft data."),
    "facts_verified": _("Report totals were recalculated and checked."),
    # Sign-in and sessions.
    # The portal session covers every portal role, not just Administrators.
    "admin_login": _(
        "A portal user (Administrator, Staff or Ministry leader) signed in."
    ),
    "admin_step_up": _(
        "An Administrator confirmed their sign-in again for a protected action."
    ),
    # Sampled, anonymous evidence (accounts.auth_incidents): one entry per
    # five minutes at most, never naming the attempt. A verified account
    # refused by the login rules is admin_login_refused instead, unless the
    # deployment-wide ceiling on named refusals is reached.
    "admin_login_denied": _(
        "Someone's sign-in to the portal was refused, for example an expired "
        "or repeated sign-in attempt, too many attempts, or a refused Google "
        "account after 20 were already named in ten minutes. At most one is "
        "recorded every five minutes, without saying who tried."
    ),
    # Named, bounded per account and deployment-wide (accounts.auth_incidents,
    # #953).
    "admin_login_refused": _(
        "A Google account's sign-in to the portal was refused: no access rule "
        "gives it a role, it was disabled, or its access was removed during "
        "the sign-in. The actor is that account. It is recorded at most once "
        "every ten minutes per account, and for at most 20 accounts every ten "
        "minutes."
    ),
    "family_login": _("A Family signed in to the Family form."),
    "family_assisted_login": _(
        "Staff signed in to the Family form for a Family through Open form."
    ),
    # Session endings the sign-in code records under its ending reason.
    "admin_logout": _(
        "A portal user (Administrator, Staff or Ministry leader) signed out."
    ),
    "admin_reauthenticated": _(
        "A portal user signed in again, which ended their previous session."
    ),
    "admin_revoked": _(
        "A portal user's session was ended because their access was removed, "
        "all sessions were signed out, the site was restored from a backup, or "
        "an Administrator signed it out on Signed-in sessions."
    ),
    # Recorded beside that session's admin_revoked, naming who did it (#953).
    "admin_session_signed_out": _(
        "An Administrator signed out someone's portal session on Signed-in "
        "sessions. The actor is the Administrator; the person's own entry is "
        "the session ending beside it."
    ),
    # Admin automation sessions (ADM-11): the host command line acting as an
    # Administrator who approved it once in the browser.
    "automation_session_approved": _(
        "An Administrator approved an automation session, which lets the "
        "server's command line act as them until it expires or is revoked."
    ),
    "automation_session_ended": _(
        "An automation session ended; its reason is shown on the "
        "Administrator's Automation access page."
    ),
    "automation_session_refused": _(
        "Use of an automation session was refused: an unknown session, one "
        "used from a different server, or a command session seen by the web."
    ),
    "automation_fresh_gate": _("An automation session ran a privileged action."),
    "admin_cmd_post": _(
        "An automation session submitted a form on an Admin page, as a "
        "person submitting it does; the page's own entries say what changed."
    ),
    "automation_notices_acknowledged": _(
        "An Administrator acknowledged automation notices on Automation access. "
        "The other Administrators still see them."
    ),
    "admin_cmd_schedule_confirm": _(
        "An automation session confirmed a reviewed change to mail schedules "
        "or campaign dates, which became a configuration request."
    ),
    "admin_cmd_report_email_confirm": _(
        "An automation session confirmed a reviewed new report email, edit, "
        "pause, resume, deletion or skipped send of report emails, which "
        "became a configuration request."
    ),
    "admin_cmd_users_confirm": _(
        "An automation session confirmed a reviewed change to Admin portal "
        "users, which became a configuration request."
    ),
    "admin_cmd_parish_confirm": _(
        "An automation session confirmed a reviewed change to the parish "
        "profile, which became a configuration request."
    ),
    "admin_cmd_artwork_remove": _(
        "An automation session confirmed a reviewed removal of a campaign "
        "image, which became a configuration request."
    ),
    "admin_cmd_branding_preview": _(
        "An automation session uploaded parish logos for review, as the "
        "Parish logos page's upload does."
    ),
    "admin_cmd_branding_confirm": _(
        "An automation session confirmed reviewed parish logos, which became "
        "a configuration request."
    ),
    "admin_cmd_content_confirm": _(
        "An automation session confirmed a built delete of unused campaign "
        "emails, or a reviewed change to a campaign page or email, which "
        "became a configuration request."
    ),
    "admin_cmd_integration_confirm": _(
        "An automation session confirmed a reviewed change to an "
        "integration's settings, or its removal, which became a configuration "
        "request."
    ),
    "admin_cmd_integration_backup_probe": _(
        "An automation session asked for a check that off-site backups can "
        "be saved in a Google Drive folder."
    ),
    "admin_cmd_integration_dismiss": _(
        "An automation session dismissed the result of a finished key change "
        "for an integration."
    ),
    "admin_cmd_integration_key_finish_switching": _(
        "An automation session finished switching an integration to its new "
        "key, which became a configuration request."
    ),
    "admin_cmd_integration_key_replace": _(
        "An automation session submitted a new key for an integration, which "
        "its installer checks before a configuration request switches to it."
    ),
    "admin_cmd_integration_backup_key_confirm": _(
        "An automation session confirmed a proved new backup encryption key, "
        "which became a configuration request."
    ),
    "admin_cmd_integration_backup_key_confirm_opened": _(
        "An automation session confirmed that the newest backup was opened "
        "with the kept private backup key."
    ),
    "admin_cmd_workgroup_confirm": _(
        "An automation session confirmed a reviewed change to the campaign's "
        "No-reminders WorkGroup, which became a configuration request."
    ),
    "admin_cmd_campaign_confirm": _(
        "An automation session confirmed a reviewed change to the campaign's "
        "settings, which became a configuration request."
    ),
    "admin_cmd_campaign_create": _(
        "An automation session confirmed a reviewed new campaign, which became "
        "a configuration request."
    ),
    "admin_cmd_campaign_shares_confirm": _(
        "An automation session confirmed a reviewed change to the campaign's "
        "Share options, which became a configuration request."
    ),
    "admin_cmd_users_import_leaders": _(
        "An automation session confirmed a reviewed import of ParishSoft "
        "Ministry leaders as users, which became a configuration request."
    ),
    "admin_cmd_users_email_leaders": _(
        "An automation session applied a reviewed Email Ministry leaders, "
        "queuing one email to each Ministry leader it listed."
    ),
    "admin_cmd_delivery_bounce_report": _(
        "An automation session reported that a delivered email bounced at "
        "one address, as the email's Mail message page does."
    ),
    "admin_cmd_delivery_refusal_clear": _(
        "An automation session cleared a refused email address after the "
        "Administrator confirmed verifying it, as the address's page does."
    ),
    "admin_cmd_delivery_resend": _(
        "An automation session resent an email whose delivery was uncertain, "
        "after the Administrator accepted the duplicate risk, as the email's "
        "page does."
    ),
    "admin_cmd_go_live_start": _(
        "An automation session started go-live, as the Go live page's Start "
        "go-live does: Testing data is deleted and cannot be restored."
    ),
    "admin_cmd_go_live_retry": _(
        "An automation session retried a failed part of going live, as the "
        "Go live page's Retry does."
    ),
    "admin_cmd_go_live_refresh_again": _(
        "An automation session asked for a new ParishSoft refresh and a new "
        "check of the Family links, as the Go live page's Refresh and check "
        "again does."
    ),
    "admin_cmd_go_live_stop": _(
        "An automation session stopped go-live, as the Go live page's Stop "
        "go-live does."
    ),
    "admin_cmd_go_live_confirm": _(
        "An automation session confirmed Production, as the Go live page's "
        "Confirm Production does."
    ),
    "admin_cmd_go_live_cancel": _(
        "An automation session cancelled go-live before the campaign "
        "started, as Production activation's Cancel go-live does."
    ),
    "family_send_stopped": _(
        "An Administrator stopped a Family email send: its emails not yet "
        "sent were cancelled, and the Families it had not reached get "
        "nothing more from it unless it is sent to the rest."
    ),
    "admin_cmd_send_stop_confirm": _(
        "An automation session stopped a Family email send, as the Mail "
        "queue's Stop this send does."
    ),
    "family_send_rest_requested": _(
        "An Administrator sent a stopped Family email send to the Families "
        "it skipped: its schedule's send time moves to now, as a new send."
    ),
    "admin_cmd_send_rest_confirm": _(
        "An automation session sent a stopped Family email send to the "
        "Families it skipped, as the Mail queue's Send to the rest does."
    ),
    "admin_cmd_send_confirm": _(
        "An automation session confirmed a reviewed pause, resume or "
        "resolution of held email, as the Pause and resume mail page does."
    ),
    "admin_cmd_delivery_resolve": _(
        "An automation session resolved an outgoing email, as the email's "
        "page does: a note, external evidence or a retry."
    ),
    "admin_cmd_census_resolve": _(
        "An automation session recorded a census change's outcome (entered "
        "in ParishSoft, ignored or reopened), as the row's actions on the "
        "Census changes page do."
    ),
    "admin_cmd_census_review": _(
        "An automation session reviewed an automatic census change "
        "(accepted, ignored or sent back to To review), as the row's "
        "actions on the Census changes page do."
    ),
    "admin_cmd_followup_update": _(
        "An automation session recorded follow-up on a Ministry request, as "
        "the request's Save on Ministry requests does."
    ),
    "admin_cmd_followup_bulk": _(
        "An automation session resolved several Ministry requests with one "
        "outcome, as the Ministry requests queue's bulk outcome does."
    ),
    "admin_cmd_census_edit": _(
        "An automation session edited the value publication writes for an "
        "automatic census change, or cleared that edit, as the Census "
        "changes page's Edit value does."
    ),
    "admin_cmd_census_resolve_conflict": _(
        "An automation session accepted an automatic census change over "
        "ParishSoft's current value, as the Census changes page's Use the "
        "Family's value anyway does."
    ),
    "admin_cmd_census_update_check": _(
        "An automation session asked to check ParishSoft for the census "
        "changes Ready to update, as Update ParishSoft's Check ParishSoft "
        "does."
    ),
    "admin_cmd_census_update_confirm": _(
        "An automation session confirmed writing a check's census changes "
        "to ParishSoft, as Update ParishSoft's Update does."
    ),
    "admin_cmd_census_update_rerun": _(
        "An automation session asked to run an update of ParishSoft again "
        "for the Members it did not finish, as Update ParishSoft's Run "
        "again does."
    ),
    "admin_cmd_followup_roster_entered": _(
        "An automation session set or cleared a Ministry request's Entered "
        "in ParishSoft tick, as the request's tick on Ministry requests does."
    ),
    "admin_cmd_followup_roster_bulk": _(
        "An automation session marked several Ministry requests Entered in "
        "ParishSoft, as Ministry requests' bulk Entered by hand does."
    ),
    "admin_cmd_information_decide": _(
        "An automation session accepted, ignored, reopened or handled "
        "Additional information requests, as the actions on Additional "
        "information do."
    ),
    "admin_cmd_limitations_decide": _(
        "An automation session accepted, ignored, reopened or handled "
        "Limitations answers, as the actions on Limitations do."
    ),
    "admin_cmd_pledges_decide": _(
        "An automation session accepted, edited, ignored or reopened pledges, "
        "or marked them entered in ParishSoft, as the actions on Pledges to "
        "enter do."
    ),
    "admin_cmd_followup_information_update": _(
        "An automation session recorded follow-up on an Additional "
        "information request, as the request's Save does."
    ),
    "admin_cmd_refresh_start": _(
        "An automation session asked for a full ParishSoft refresh, as the "
        "Refresh from ParishSoft page's confirmation does."
    ),
    "admin_cmd_test_families": _(
        "An automation session sent a test of one email for chosen Families "
        "to the Testing recipient, as the Try this email as real Families page "
        "does."
    ),
    "admin_cmd_system_backup_now": _(
        "An automation session asked the server to take a backup now, as "
        "System health's Take a backup now does."
    ),
    "admin_cmd_system_debug_off": _(
        "An automation session turned debug logging off in every service, as "
        "System health's Turn off debug logging does."
    ),
    "admin_cmd_system_refresh_accept": _(
        "An automation session accepted a refused large ParishSoft change "
        "once, as System health's Accept this change once does."
    ),
    "admin_cmd_system_debug_allow": _(
        "An automation session cleared the debug-off switch in Testing, as "
        "System health's Allow debug logging again does."
    ),
    "admin_cmd_system_mail_clear": _(
        "An automation session cleared a halted mail sender, as System "
        "health's Clear the halt does."
    ),
    "admin_cmd_portal_maintenance_set": _(
        "An automation session closed or reopened the Family portal for "
        "maintenance, as the Family portal availability page does."
    ),
    "campaign_archive_previewed": _(
        "An Administrator checked a past campaign's archive file for import "
        "(or the file was refused)."
    ),
    "campaign_archive_imported": _(
        "An Administrator imported a past campaign's archive file."
    ),
    "campaign_archive_replaced": _(
        "A newer archive file replaced a past campaign's imported figures."
    ),
    "campaign_archive_removed": _(
        "An Administrator removed a past campaign's imported figures."
    ),
    "admin_cmd_history_preview": _(
        "An automation session checked a past campaign's archive file, as the "
        "Past campaigns page's Review does."
    ),
    "admin_cmd_history_confirm": _(
        "An automation session imported a past campaign's archive file, as "
        "the Past campaigns page's Apply does."
    ),
    "admin_cmd_history_remove": _(
        "An automation session removed a past campaign's imported figures, as "
        "the Past campaigns page's Remove does."
    ),
    "admin_cmd_files_delete": _(
        "An automation session deleted unused hosted files, as the Hosted "
        "files page's Delete does."
    ),
    "admin_cmd_files_rename": _(
        "An automation session changed an unused hosted file's placeholder "
        "name, as the Hosted files page's Edit does."
    ),
    "admin_cmd_events_acknowledge": _(
        "An automation session acknowledged a security event or critical "
        "problems, as the Admin home page's Acknowledge does."
    ),
    "admin_cmd_test_sample": _(
        "An automation session sent a sample test email to the Testing "
        "recipient, as the Preview and test email page does."
    ),
    "admin_cmd_config_request_cancel": _(
        "An automation session cancelled a live campaign's end-date change "
        "that had not applied."
    ),
    "admin_cmd_task_retry": _(
        "An automation session retried a failed background task, as the "
        "task's Retry button does."
    ),
    "admin_cmd_export_create": _(
        "An automation session requested a report export, as the report's "
        "export form does."
    ),
    "admin_cmd_export_cancel": _(
        "An automation session cancelled a report export, as the export's "
        "Cancel button does."
    ),
    "admin_cmd_export_retry": _(
        "An automation session retried a failed report export, as the "
        "export's Retry button does."
    ),
    "admin_cmd_export_regenerate": _(
        "An automation session requested an expired report export again, "
        "as the export's Regenerate button did before exports became "
        "point-in-time."
    ),
    "admin_cmd_export_financial": _(
        "An automation session requested a financial report export, as the "
        "Financial stewardship page's export form does."
    ),
    "admin_cmd_export_information": _(
        "An automation session requested an additional information export, "
        "as the Additional information page's export form does."
    ),
    "admin_cmd_export_ministry": _(
        "An automation session requested a Ministry report export, as the "
        "Ministry requests page's export form does."
    ),
    # Past rows only: the Follow-up packet was removed (#2394).
    "admin_cmd_export_ministry_packet": _(
        "An automation session requested a Ministry follow-up packet, as the "
        "Ministry requests page's packet form did before it was removed."
    ),
    "admin_cmd_export_directory": _(
        "An automation session requested a Family-code directory export, as "
        "the Campaign Family directory's export form does."
    ),
    "admin_cmd_export_postal": _(
        "An automation session requested a postal mail-merge export, as the "
        "Campaign Family directory's export form does with "
        "mailing columns."
    ),
    "admin_cmd_export_archive": _(
        "An automation session requested a campaign archive workbook, as Past "
        "campaigns' Download campaign archive does."
    ),
    "admin_cmd_export_comparison": _(
        "An automation session requested a Campaign comparison download, as "
        "the Campaign comparison page's download form does."
    ),
    "admin_cmd_export_family_test_names": _(
        "An automation session requested an export of the names behind a "
        "chosen-Family test review, which the Try this email as real Families "
        "page shows."
    ),
    "admin_cmd_export_exact_create": _(
        "An automation session requested an exact daily export of the latest data."
    ),
    "admin_cmd_export_exact_cancel": _(
        "An automation session cancelled an exact daily export, as its status "
        "page's Cancel button does."
    ),
    "admin_cmd_export_exact_retry": _(
        "An automation session retried an exact daily export, as its status "
        "page's Retry button does."
    ),
    "admin_cmd_export_family_timeline": _(
        "An automation session requested one Family's timeline export, as the "
        "Timeline page's export form does."
    ),
    "admin_cmd_digest_weekly_request": _(
        "An automation session requested a manual weekly report, as the "
        "Send a weekly report now page did."
    ),
    "admin_cmd_report_email_send_now": _(
        "An automation session sent a report email now, as its Send now on "
        "Report emails does."
    ),
    "admin_privileges_changed": _(
        "A portal user's roles changed, so their session was replaced with one "
        "carrying the new roles."
    ),
    "operator_admin_recovered": _(
        "The server operator restored Administrator access from the command "
        "line, which signed out every portal user."
    ),
    "operator_users_upgraded": _(
        "The server operator converted the sign-in rules into users from the "
        "command line, keeping every Administrator."
    ),
    "operator_reports_converted": _(
        "The upgrade replaced the old daily and weekly summary emails with "
        "the Daily report and Weekly report emails, keeping their sends' "
        "history."
    ),
    # Access-policy changes the settings activation records.
    "policy_security_event": _(
        "A settings change widened access (for example, a new Administrator or "
        "Staff domain) or replaced the backup encryption key; Administrators "
        "were notified."
    ),
    "policy_denial_namespace_reset": _(
        "A settings change gave someone more access, so earlier sign-in "
        "refusals no longer apply."
    ),
    # Mail.
    "outbox_created": _("An email was prepared for sending."),
    "outbox_prepared": _("An email's content and recipients were finalized."),
    "outbox_submit": _("An email was handed to the mail provider."),
    "outbox_accept": _("The mail provider accepted an email for delivery."),
    "family_mail_test_queued": _("A test email to chosen Families was requested."),
    "family_mail_test_prepared": _("A test email to a chosen Family was prepared."),
    # Pages viewed (recorded for accountability).
    "dashboard_viewed": _("An Administrator opened the dashboard."),
    "system_logs_viewed": _("An Administrator opened System logs."),
    "system_health_viewed": _("An Administrator opened System health."),
    "source_form_viewed": _(
        "An Administrator opened the list of Families the form cannot open."
    ),
    "data_to_fix_viewed": _("Someone opened Data to fix in ParishSoft."),
    "backup_requested": _("An Administrator asked the server to take a backup now."),
    "debug_logging_turned_off": _(
        "An Administrator set the debug-off switch, which turns debug logging "
        "off in every service until the server operator clears it."
    ),
    "debug_logging_allowed": _(
        "The debug-off switch was cleared (by an Administrator in Testing, or "
        "by the server operator), so services started with debug logging may "
        "log in debug form again."
    ),
    "mail_halt_cleared": _(
        "An Administrator cleared a halted mail sender after a passing mailbox "
        "check; one email is sent as a probe, and sending resumes if it succeeds."
    ),
    "source_drop_accepted": _(
        "An Administrator accepted a refused large ParishSoft change once, so "
        "the next full refresh may go through if no count falls further."
    ),
    "background_viewed": _("An Administrator opened Background work."),
    "delivery_viewed": _("An Administrator opened Sent mail."),
    "delivery_bulk_resolved": _(
        "An Administrator sent or tried failed emails again, or recorded "
        "uncertain emails as not sent, several at a time on Sent mail. Each "
        "email also has its own entry."
    ),
    "family_directory_viewed": _("Someone opened the Campaign Family directory."),
    "postal_outreach_viewed": _(
        "Someone opened the Campaign Family directory with mailing columns."
    ),
    "ministry_report_viewed": _("Someone opened a Ministry report."),
    "participation_viewed": _(
        "Someone opened the participation statistics and daily chart."
    ),
    "campaign_comparison_viewed": _(
        "Someone opened Campaign comparison (or ran report comparison)."
    ),
    "campaign_archive_exported": _(
        "Someone requested a campaign archive workbook (or ran export archive)."
    ),
    "campaign_comparison_exported": _(
        "Someone requested a Campaign comparison download (or ran export comparison)."
    ),
    "export_requested": _("A report download was requested."),
    "export_downloaded": _("A report file was downloaded."),
    # Setup and configuration.
    "setup_started": _("Initial setup was started."),
    "setup_expired": _("An unfinished initial setup expired."),
    "setup_credential_staged": _("A credential was entered during setup."),
    "setup_credential_scrubbed": _(
        "A credential entered during setup was cleared after installation."
    ),
    "setup_mail_submitting": _("The setup test email was being sent."),
    "credential_key_initialized": _("An encryption key was created."),
    "config_request_validating": _("A settings change is being checked."),
    # Operational diagnostics written by the application's processes.
    "configuration_rejected": _(
        "A settings file was refused at startup because it was not valid."
    ),
    "configuration_digest_mismatch": _(
        "The installed settings did not match what the database expects; the "
        "process stopped instead of running with them."
    ),
    "startup_rejected": _(
        "A process refused to start; the recorded detail says why (for "
        "example, a required backup was missing)."
    ),
    "startup_validated": _("A process started and passed its startup checks."),
    # Process log only (#541).
    "startup_waiting": _(
        "A service is starting while the database is not yet answering, and "
        "is waiting for it (up to the limit the detail gives). This is normal "
        "just after a server restart. A wait-ended entry follows when the "
        "database answers; if the limit runs out, a timeout entry follows and "
        "the service stops, to be restarted by its restart policy (as "
        "Production's services are). With the reason initial_setup, the "
        "scheduler is waiting for a new site's setup to be finished instead, "
        "for as long as that takes."
    ),
    # Process log only (#546); System health's debug logging panel shows
    # the same state for every running service.
    "debug_logging_enabled": _(
        "A service started with debug logging on, so its log lines keep "
        "free text and error details that can hold personal data. It keeps "
        "running this way until it is restarted without debug logging. In "
        "Production, turn it off: see the debug logging panel on System "
        "health."
    ),
    # Process log only (#530).
    "debug_logging_switched_off": _(
        "The debug-off switch turned a service's debug logging off, so its "
        "later log lines leave out free text and error details again. Lines "
        "it wrote before stay in the logs. It stays off until the switch is "
        "cleared. A process the service started while the switch was set "
        "(such as mail dispatch's second consumer) has no debug logging, and "
        "keeps none after the clear until the service is recreated."
    ),
    # Process log only (#584); advice, never an operational incident.
    "refresh_lead_window_conflict": _(
        "A scheduled full ParishSoft refresh falls inside the two hours "
        "before a Production reminder, when its emails are prepared. Nothing "
        "is sent wrongly or twice, but preparation pauses while the refreshed "
        "data is applied, which can delay the reminder. Move the full "
        "refresh outside those hours in the ParishSoft refresh schedule "
        "settings."
    ),
    "startup_wait_ended": _(
        "The database answered a starting service that had been waiting for "
        "it; the detail gives the seconds since the service started waiting. "
        "A second such entry can follow when the service waits again while "
        "checking its database access. With the reason setup_completed, a new "
        "site's setup was finished and the scheduler does all its work from "
        "now on. Nothing needs to be done."
    ),
    "request_completed": _("A web request finished."),
    "report_audit_failed": _(
        "A report could not be shown because recording who viewed it failed."
    ),
    "report_shaping_failed": _("A report could not be prepared for display."),
    "task_started": _("A background task started running."),
    "task_completed": _("A background task finished running."),
    "fact_drift": _(
        "The site counted the figures of the response reports again, and they "
        "differed from the stored ones on the number of days the detail gives. "
        "No answers are lost, and the figures are made anew with the next "
        "answer or ParishSoft refresh. Nothing needs to be done unless it "
        "keeps happening."
    ),
    "delivery_unknown": _(
        "The mail provider did not confirm whether an email was accepted; "
        "review it on Sent mail before it is retried."
    ),
    "campaign_boundary_lag": _(
        "A scheduled campaign start or close ran later than planned; the "
        "detail says how late. It still ran; nothing needs to be done unless "
        "it keeps happening."
    ),
    "due_work_lag": _(
        "Scheduled background work started later than planned. The detail "
        "says what was late and by how much; a Recovered entry follows when "
        "it is back on time. If it does not recover, check that "
        "the worker and mail services are running."
    ),
    "web_unhealthy": _(
        "The web server has not answered three health checks in a row, a "
        "minute apart, so the Admin portal and the Family form may not open. "
        "If one doesn't open, call your IT person: the guide “Stewardship "
        "launch runbooks”, section “Outside monitor”, step 4, says how to "
        "read the log of the web server and restart it. A Recovered entry follows once "
        "it has answered for five minutes."
    ),
    "admin_command_failed": _(
        "An Admin command-line command (pk-admin) failed unexpectedly. The "
        "detail names the command (for pk-admin get and post, with the page) "
        "and says whether its change may have been made; give the entry's "
        "correlation id when you report it."
    ),
    "retry_refusal_unrecorded": _(
        "A follow-up to an email's addresses refused for now could not set "
        "aside an address the mail provider refused permanently, so that "
        "address stays one of the Family's recipients. The follow-up itself "
        "ended correctly and nothing was sent twice. The detail names the "
        "email; its Mail message page labels the address refused "
        "permanently. Report this entry with its correlation id."
    ),
    "backup_key_unusable": _(
        "A backup was refused before it wrote anything, because no usable "
        "backup encryption key is installed: the key file is missing or "
        "holds a key in the old format. No backup is taken until the server "
        "operator installs the parish's public key as the backup "
        "runbook describes under Installing the public key."
    ),
    "family_submit_failed": _(
        "A Family pressed Submit and the system failed, so their response was "
        "not saved, or only their Ministry changes were not. The detail says "
        "which, and names the Family and the kind of failure, never "
        "what they entered. Check the latest review decisions on the Family's "
        "requests, then report the problem to the server operator with the "
        "Family DUID and the time. Further failures of the same Family are "
        "not all kept here."
    ),
    "admin_input_refused": _(
        "An Admin page or pk-admin command refused what the person "
        "submitted. The detail names the page or command, the fields and "
        "why it was refused; nothing they entered is kept. Many refusals "
        "from one person in a short time are not all kept here."
    ),
    "incident_recovered": _(
        "A problem the system had detected has ended. The detail names it "
        "and how long it lasted, and says what to check when its end still "
        "needs follow-up (such as a backup encryption key change); Show "
        "related entries lists the entry that opened it."
    ),
    "production_cancel_requested": _(
        "An Administrator asked to stop clearing test data for the campaign going live."
    ),
    "recipient_bounce_reported": _(
        "An Administrator reported that a delivered email bounced at one "
        "address, so campaign email to it stops for that Family until the "
        "refusal is cleared."
    ),
    "recipient_refusal_cleared": _(
        "An Administrator cleared a refused email address so email to it can resume."
    ),
    "production_cleanup_failed": _(
        "Clearing test data when the campaign went live did not finish. Retry "
        "it from the campaign's go-live page; if it fails again, tell the "
        "server operator."
    ),
    "source_retention_skipped": _(
        "Removing old ParishSoft copies was skipped this time; the refresh "
        "itself continued and the cleanup will try again next time."
    ),
    "source_tenant_mismatch": _(
        "ParishSoft answered for a different parish than the one configured, "
        "so its data was not used. Stop and check with the parish before "
        "changing anything, as “ParishSoft outage” in the launch runbooks "
        "describes."
    ),
    # Old entries read this too, and System health draws the button only in
    # one state (``accept_state``), so it isn't promised (#4195).
    "source_destructive_change": _(
        "A ParishSoft refresh would have removed an unusually large share of "
        "the data, so it was refused. If the change in ParishSoft is wrong, "
        "correct it there. If it is real, System health offers Accept this "
        "change once while the refusal stands, or says why it can't be "
        "accepted."
    ),
    "source_member_unusable": _(
        "A ParishSoft Member record could not be used and was left out. The "
        "detail names the Family and Member numbers and the field to correct "
        "in ParishSoft."
    ),
    # Process log only (once per process per Ministry and name); a durable
    # Admin notice is tracked in #342.
    "source_ministry_name_repaired": _(
        "A ParishSoft Ministry name was blank, too long or held unusual "
        "characters, so a cleaned-up name was shown instead."
    ),
    "source_refresh_held": _(
        "A ParishSoft refresh was held back instead of replacing the current "
        "data, usually because other work was running; it waits and tries again."
    ),
    "go_live_refresh_held": _(
        "A scheduled ParishSoft refresh waited while a go-live was in "
        "progress; it runs once that go-live's hold ends."
    ),
    "go_live_step_refused": _(
        "The system could not take the next go-live step for the Administrator "
        "who started it, usually because they are no longer an Administrator. "
        "Nothing changed and the step is not tried again; the Go live page "
        "says why."
    ),
    "go_live_sequencing_stopped": _(
        "A go-live stopped preparing Family links for now, because ParishSoft "
        "data kept changing or its refresh hold ended. The Go live page offers "
        "Refresh and check again. (Recorded only before go-live stopped "
        "preparing links.)"
    ),
    "source_credential_failed": _(
        "The ParishSoft key was refused or could not be read. If the detail "
        "says it will not be retried, replace the key on the Integrations page."
    ),
    "source_provider_failed": _(
        "ParishSoft could not be reached, answered too slowly or returned an "
        "error. The detail says which, and whether the refresh will be retried; "
        "a refresh that gives up keeps the previous data until the next "
        "scheduled one."
    ),
    "mail_provider_failed": _(
        "The mail provider could not be reached or refused a request. Check "
        "the email settings and the provider's status page. After an outage, "
        "sending resumes on its own once the provider accepts mail again; "
        "when a mail sender is halted, System health says what to do."
    ),
    "installer_request_failed": _("A settings or key installation step failed."),
    "consumer_readmission": _(
        "A service that started before setup installed its key stopped once "
        "setup was complete, so it restarts with all of its work."
    ),
    "credential_handoff_key_mismatch": _(
        "A new key was prepared for a different installation key and was not used."
    ),
    "authentication_limits_weakened": _(
        "Sign-in attempt limits are set looser than recommended."
    ),
    "authentication_health_observation_failed": _(
        "The sign-in protection's health check could not be recorded."
    ),
    "service_status_failed": _(
        "A service could not record its status for the System health page; "
        "it kept working, but the page may show it as out of date."
    ),
    "unstructured_log_suppressed": _(
        "A library wrote a free-text message; it was withheld because only "
        "reviewed messages are kept."
    ),
    # Settings, roles and keys (audit).
    "configuration_requested": _("A settings change was requested."),
    "roles_applied": _("Portal user roles were changed."),
    "secret_replacement_requested": _("Replacing a stored key was requested."),
    "privileged_reauthentication": _(
        "An Administrator signed in again before a protected action."
    ),
    "destructive_confirmation": _(
        "An Administrator confirmed an action that cannot be undone."
    ),
    "credential_result_dismissed": _(
        "An Administrator dismissed the result of a key change."
    ),
    "backup_key_opened": _(
        "An Administrator confirmed that the newest backup, the subject, was "
        "opened with the kept private backup key, so no key change up to it "
        "raises an alert any more."
    ),
    "credential_key_organization_mismatch": _(
        "A new ParishSoft key was refused: it belongs to a different "
        "ParishSoft organization."
    ),
    "family_maintenance_started": _(
        "An Administrator closed the Family portal for maintenance."
    ),
    "family_maintenance_ended": _(
        "An Administrator reopened the Family portal after maintenance."
    ),
    "hosted_file_uploaded": _("An Administrator uploaded a hosted file."),
    "hosted_file_slug_changed": _(
        "An Administrator changed a hosted file's placeholder name."
    ),
    "hosted_file_deleted": _("An Administrator deleted a hosted file."),
    "security_event_acknowledged": _(
        "An Administrator acknowledged a security notice."
    ),
    "critical_events_acknowledged": _(
        "An Administrator acknowledged critical notices on the dashboard, or "
        "by accepting a refused large ParishSoft change once, which then "
        "acknowledges that refusal's notice (the acceptance is the subject)."
    ),
    "configuration_activated": _("A settings change took effect."),
    "credential_consumer_acknowledged": _(
        "A background process started using a newly installed key."
    ),
    "credential_key_activated": _("A new encryption key took effect."),
    "credential_keys_retired": _("Old encryption keys were retired."),
    "credential_cipher_batch_migrated": _(
        "Stored keys were re-encrypted with the current encryption key."
    ),
    # The kinds of accounts.auth_incidents.record_incident (#4257).
    "limiter_unavailable": _(
        "The site could not count sign-in attempts, so Families could not sign "
        "in with their code, and nobody could sign in to the Admin portal. The "
        "links in the emails kept working. Emails may have waited, and go out "
        "by themselves. An entry follows when it works again. If none does, "
        "ask your IT person to check that Valkey is running."
    ),
    "limiter_state_lost": _(
        "The site lost its count of failed sign-ins and started a new one, as "
        "it does after an update or a restart of the server. Everybody can "
        "sign in as before. Nothing needs to be done, unless there was no "
        "update or restart: then tell your IT person."
    ),
    "admin_abuse": _(
        "Many tries to sign in to the Admin portal failed within a few "
        "minutes. The site slows down such tries by itself. Nothing needs to "
        "be done, unless somebody listed on Users is still refused after "
        "fifteen minutes."
    ),
    "family_abuse": _(
        "Many tries to sign in as a Family failed within a few minutes. The "
        "site slows down such tries by itself. Nothing needs to be done, "
        "unless Families say that their code or the link in their email is "
        "refused."
    ),
    "limiter_recovered": _("Sign-in attempt limiting is working again."),
    "admin_timeout": _(
        "A portal user's session (Administrator, Staff or Ministry leader) ended "
        "after inactivity, at its time limit, or because the server's clock was "
        "set back to before the sign-in."
    ),
    # Families and their links.
    "family_link_invalid": _(
        "Someone opened a Family link that is not valid (mistyped, expired or "
        "replaced)."
    ),
    # A sample, five minutes at most, as admin_login_denied is.
    "family_login_failed": _(
        "Someone typed a Family code that is not valid. At most one such entry "
        "is made every five minutes, and it never holds the code."
    ),
    "family_mac_backfilled": _("Family link checks were prepared for Families."),
    "family_mac_migration_verified": _("Family link checks were verified."),
    "family_logout": _(
        "A Family signed out of the Family form, or the form signed out by "
        "itself after its connection failed at the idle limit."
    ),
    "family_session_ended": _("A Family's form session ended."),
    "family_submission": _("A Family submitted their response."),
    "family_test_submission": _("Someone submitted a Family form in Testing mode."),
    "submission_receipt_skipped": _(
        "No receipt email was sent for a submission (for example, the Family "
        "has no email address)."
    ),
    "family_link_rotated": _("A Family's link was replaced with a new one."),
    "family_link_population_extended": _(
        "Links were created for Families added since links were last prepared."
    ),
    "family_tokens_preparing": _("Family links are being prepared."),
    "family_tokens_ready": _("Family links are ready."),
    "family_tokens_cancelled": _("Preparing Family links was cancelled."),
    "family_presence_viewed": _("Someone opened the list of Families online now."),
    "family_engagement_backfilled": _(
        "An operator filled the Families' response-progress records from "
        "retained sign-in and form history."
    ),
    "family_engagement_failed": _(
        "A Family's sign-in or form opening could not be recorded for response "
        "reporting; the Family was not affected and nothing needs to be done."
    ),
    # Past rows only: the Family codes page was removed (#873).
    "family_codes_viewed": _("Someone opened the Family codes list."),
    # ParishSoft data (audit).
    "source_compacted": _("Old ParishSoft copies were removed to save space."),
    "facts_compacted": _("Old report totals were removed to save space."),
    "source_superseded": _(
        "A ParishSoft refresh was replaced by a newer one before it finished."
    ),
    "source_fallback_requested": _(
        "A full ParishSoft reload was requested instead of a quick update."
    ),
    "setup_source_started": _("The first ParishSoft load during setup started."),
    "setup_source_completed": _("The first ParishSoft load during setup finished."),
    "setup_source_voided": _(
        "A finished ParishSoft load during setup was discarded, to load again."
    ),
    "setup_parishsoft_organization_chosen": _(
        "The ParishSoft organization to load was chosen during setup."
    ),
    "setup_frozen": _("Initial setup was completed and locked."),
    # Reports and pages (audit).
    "daily_digest_viewed": _("Someone opened a daily summary."),
    "weekly_digest_viewed": _("Someone opened a weekly report."),
    "report_email_viewed": _("Someone opened a report email's saved copy."),
    "report_email_previewed": _("Someone previewed a report email."),
    "report_email_test_sent": _("Someone sent themselves a test of a report email."),
    "information_viewed": _("Someone opened the information changes report."),
    "information_updated": _("Someone updated follow-up on an information change."),
    "limitation_reviewed": _(
        "Someone recorded a review decision on a cannot-participate or "
        "cannot-attend answer."
    ),
    "ministry_followup_viewed": _(
        "Someone opened Ministry requests (formerly Ministry follow-up) or one "
        "of its follow-up requests."
    ),
    "ministry_leaders_listed": _(
        "Someone read who leads each Ministry in ParishSoft, for the Leaders "
        "tabs on Ministries, their downloads, a new Ministry leader user's "
        "review or pk-admin."
    ),
    "ministry_leaders_exported": _(
        "An Administrator downloaded one of the Leaders tabs on Ministries."
    ),
    "ministry_leader_coverage_viewed": _(
        "Someone read which Ministries have a leader who can sign in, for the "
        "Leaders column on Ministry requests."
    ),
    "ministry_request_updated": _("Someone updated follow-up on a Ministry request."),
    "ministry_followup_bulk_applied": _(
        "Someone recorded one outcome for several Ministry requests at once on "
        "Ministry requests. Each request also has its own entry."
    ),
    "financial_report_viewed": _("Someone opened the Financial stewardship page."),
    # The Limitations report keeps the actions it recorded as "Talents and
    # limitations" (#970), so these describe old and new rows alike.
    "talents_report_viewed": _(
        "Someone opened the Limitations report (formerly Talents and limitations)."
    ),
    "talents_report_exported": _(
        "Someone downloaded the Limitations report (formerly Talents and limitations)."
    ),
    "campaign_setup_file_downloaded": _(
        "An Administrator downloaded next year's starting file from Finish the "
        "campaign."
    ),
    "campaign_setup_file_checked": _(
        "An Administrator uploaded last year's starting file on Create the "
        "campaign. It was checked and kept."
    ),
    "campaign_setup_file_refused": _(
        "An Administrator uploaded a file on Create the campaign that can't be "
        "used as last year's starting file. Nothing of it was kept."
    ),
    "campaign_setup_file_discarded": _(
        "The site forgot last year's starting file, because an Administrator chose "
        "to start fresh or took the campaign live."
    ),
    "update_settings_changed": _(
        "An Administrator changed when this server looks for updates and installs them."
    ),
    # What the server's updater did (#3214). Each must be true whichever way the
    # updater reached it, and still be when it is read weeks later.
    "server_update_installed": _("The server installed a new version of this site."),
    "server_update_rolled_back": _(
        "An update of this site failed, and the server put the version before it "
        "back. The server doesn't install the failed version again by itself."
    ),
    "server_update_unsettled": _(
        "An update of this site did not finish, and the server waited for a person "
        "to settle it. While Home still says so, nothing more is updated: ask your "
        "IT person to look at the updater on the server."
    ),
    "server_update_failed": _(
        "An update of this site did not finish. Home says whether there is still "
        "something to do."
    ),
    "server_update_stopped": _(
        "The server could not install updates when it looked, and this site kept "
        "its version. While that goes on, it is recorded about once a day, and "
        "Home says what to do. The update log on the server says why."
    ),
    "server_update_went_back": _(
        "A person put this site back to an earlier version, on the server. The "
        "server doesn't install the version they left again by itself."
    ),
    "memberships_to_renew_viewed": _("Someone opened Memberships to renew."),
    "memberships_to_renew_exported": _("Someone downloaded Memberships to renew."),
    "question_answers_viewed": _("Someone opened Answers to your questions."),
    "question_answers_exported": _("Someone downloaded Answers to your questions."),
    "census_changes_viewed": _("Someone opened the Census changes worklist."),
    "census_changes_exported": _("Someone downloaded the Census changes worklist."),
    "ministry_roster_entered": _(
        "Someone marked a Ministry join or leave entered in ParishSoft, or "
        "cleared that mark."
    ),
    "roster_changes_viewed": _("Someone opened the Roster changes to enter list."),
    "ministry_followup_exported": _(
        "Someone downloaded Ministry requests with their contact "
        "details (Export these requests)."
    ),
    "roster_changes_exported": _(
        "Someone downloaded the Roster changes to enter list."
    ),
    "pledges_to_enter_viewed": _("Someone opened the Pledges list."),
    "pledges_to_enter_exported": _("Someone downloaded the Pledges list."),
    "pledge_review_updated": _(
        "Someone accepted, edited, ignored or reopened a Family's pledge, or "
        "marked it entered in ParishSoft."
    ),
    "census_change_updated": _(
        "Someone marked a census change entered in ParishSoft, ignored it, "
        "or reopened it."
    ),
    "census_handling_corrected": _(
        "An upgrade moved open census changes that ParishSoft cannot take "
        "automatically (a gender, a death date, a Family address, or an "
        "answer that removes a value) to By hand. Count is how many."
    ),
    "refresh_checks_started": _(
        "An upgrade started recording what each ParishSoft refresh finds for "
        "census changes and Ministry requests already entered or decided, so "
        "an entry ParishSoft does not show yet can be flagged Not seen in "
        "ParishSoft."
    ),
    "census_publication_planned": _(
        "The server checked Ready to update census changes against ParishSoft "
        "and recorded what updating ParishSoft would write."
    ),
    "census_publication_confirmed": _(
        "An Administrator confirmed updating ParishSoft with census changes."
    ),
    "census_publication_recorded": _(
        "The server recorded whether a Member's census changes were written "
        "to ParishSoft, stopped because something changed, or failed."
    ),
    "census_publication_preflight_requested": _(
        "An Administrator asked the server to check Ready to update census "
        "changes against ParishSoft before updating it."
    ),
    "census_publication_rerun_requested": _(
        "An Administrator asked the server to run an unfinished update of "
        "ParishSoft with census changes again."
    ),
    "census_publication_refresh_requested": _(
        "After updating ParishSoft with census changes, the server asked for "
        "a full ParishSoft refresh so Census changes shows the new values. "
        "It is attributed to the Administrator who confirmed the update."
    ),
    "census_publication_switched_off": _(
        "A census change update task stopped without reading or writing "
        "ParishSoft because updating ParishSoft is switched off."
    ),
    "census_publication_read_unconfirmed": _(
        "A census change check stopped without a plan because reading "
        "ParishSoft contact records is not confirmed yet."
    ),
    "census_publication_refused": _(
        "A census change update task stopped without writing ParishSoft "
        "because what it needed had changed or was missing."
    ),
    "census_publication_viewed": _(
        "Someone opened Update ParishSoft, which shows the latest check of "
        "Ready to update census changes against ParishSoft."
    ),
    "response_dashboard_viewed": _("Someone opened the Response dashboard."),
    "response_submitted_list_viewed": _(
        "Someone opened the list of Families that submitted."
    ),
    "response_submitted_list_exported": _(
        "Someone downloaded the list of Families that submitted."
    ),
    "response_started_list_viewed": _(
        "Someone opened the list of Families that started but did not submit."
    ),
    "response_started_list_exported": _(
        "Someone downloaded the list of Families that started but did not submit."
    ),
    "response_not_opened_list_viewed": _(
        "Someone opened the list of invited Families that never opened the form."
    ),
    "response_not_opened_list_exported": _(
        "Someone downloaded the list of invited Families that never opened the form."
    ),
    "response_repeat_list_viewed": _(
        "Someone opened the list of Families that submitted more than once."
    ),
    "response_repeat_list_exported": _(
        "Someone downloaded the list of Families that submitted more than once."
    ),
    "response_data_quality_list_viewed": _(
        "Someone opened the list of ParishSoft data to check."
    ),
    "response_data_quality_list_exported": _(
        "Someone downloaded the list of ParishSoft data to check."
    ),
    "family_timeline_viewed": _("Someone opened a Family's timeline."),
    "family_form_opened": _("Opened the Family form for a Family through Open form."),
    "portal_users_viewed": _("An Administrator opened the Users page."),
    "user_timeline_viewed": _("Someone opened a user's timeline."),
    "user_change_requested": _(
        "An Administrator asked to add, change or delete Admin portal users."
    ),
    "user_names_looked_up": _(
        "An Administrator looked up the ParishSoft names for a new user's "
        "email address."
    ),
    "user_leaders_listed": _(
        "An Administrator listed the ParishSoft Ministry leaders who aren't users yet."
    ),
    "user_leaders_import_requested": _(
        "An Administrator asked to import ParishSoft Ministry leaders as users."
    ),
    "user_leader_imported": _(
        "A ParishSoft Ministry leader was imported as a Ministry leader user."
    ),
    "user_leader_emails_reviewed": _(
        "An Administrator reviewed emailing Ministry leaders that they can sign in."
    ),
    "user_leader_emails_requested": _(
        "An Administrator asked to email Ministry leaders that they can sign in."
    ),
    "system_logs_exported": _("An Administrator downloaded the System logs."),
    "export_cancelled": _("A report download was cancelled."),
    "chair_review_decided": _(
        "An Administrator decided on a Ministry chairperson change."
    ),
    "campaign_ministries_requested": _(
        "An Administrator asked to change a live campaign's Ministries."
    ),
    "campaign_end_date_requested": _(
        "An Administrator asked to change a live campaign's end date."
    ),
    "campaign_end_date_cancelled": _(
        "An Administrator cancelled a live campaign's end-date change that "
        "had not applied. The actor is who cancelled it; Change made by "
        "(author_id in downloads), when shown, is who made it."
    ),
    "campaign_setup_step_reviewed": _(
        "An Administrator kept a Campaign setup step as it was and continued."
    ),
    # Campaign schedule (audit, written by the database).
    "campaign_boundary_completed": _(
        "A scheduled campaign date change (such as opening or closing) happened."
    ),
    "campaign_boundary_skipped": _(
        "A scheduled campaign date change was skipped because it no longer applied."
    ),
    "catchup_failed": _("Scheduled work that was missed could not be caught up."),
    "schedule_selected": _("A mail schedule version was chosen."),
    "restore_hold_resolved": _(
        "After a restore, an Administrator decided what to do with an email "
        "that may already have gone out (assume it was sent, send it again, "
        "or not needed)."
    ),
    "restore_review_started": _(
        "The site was restored from a backup and closed for review: Families "
        "cannot sign in and no Family email is sent until it is released."
    ),
    "restore_review_released": _(
        "An Administrator reopened the site after reviewing a restore."
    ),
    "runtime_transition": _("The system changed mode (for example, Testing to live)."),
    "weekly_manual_requested": _("A weekly report was requested by hand."),
    "report_email_manual_requested": _("A report email was sent by hand."),
    "rehearsal_invalidated": _(
        "Go-live started, so what was entered in Testing no longer counts."
    ),
    "rehearsal_gate_released": _("Go-live was cancelled, so Testing can start again."),
}

# Audit types some owners write directly rather than through ``Action``: Python
# code passing ``event_type=`` (the Admin session owner passes its ending
# reason) and SQL triggers. The guard test compares this
# with the source so a new direct type cannot appear without a sentence.
DIRECT_AUDIT_TYPES = frozenset(
    {
        "admin_abuse",
        "admin_login",
        "admin_login_denied",
        "admin_login_refused",
        "admin_logout",
        "admin_privileges_changed",
        "admin_reauthenticated",
        "admin_revoked",
        "admin_session_signed_out",
        "admin_step_up",
        "admin_timeout",
        "catchup_failed",
        "campaign_boundary_completed",
        "campaign_boundary_skipped",
        "chair_reconciled",
        "configuration_activated",
        "credential_cipher_batch_migrated",
        "credential_consumer_acknowledged",
        "credential_key_activated",
        "credential_keys_retired",
        "family_abuse",
        "family_link_population_extended",
        "family_assisted_login",
        # No longer written (#3710); kept so any stored record stays explained.
        "family_link_rotated",
        "family_login",
        "family_login_failed",
        "family_logout",
        "family_mac_migration_verified",
        "family_session_ended",
        "family_submission",
        "family_test_submission",
        "family_tokens_cancelled",
        "family_tokens_preparing",
        "family_tokens_ready",
        "limiter_recovered",
        "limiter_state_lost",
        "limiter_unavailable",
        "operator_admin_recovered",
        "operator_reports_converted",
        "operator_users_upgraded",
        "policy_denial_namespace_reset",
        "policy_security_event",
        "production_cancel_requested",
        "recipient_bounce_reported",
        "recipient_refusal_cleared",
        "rehearsal_gate_released",
        "rehearsal_invalidated",
        "report_email_manual_requested",
        "restore_hold_resolved",
        "restore_review_released",
        "restore_review_started",
        "runtime_transition",
        "schedule_selected",
        "submission_receipt_skipped",
        "weekly_manual_requested",
    }
)

# Types a SQL trigger builds as a prefix plus a state or action name. The state
# is shown in words after the sentence.
PREFIXES = (
    ("config_request_", _("A settings change request moved to a new step")),
    ("secret_request_", _("A key replacement request moved to a new step")),
    ("campaign_mail_", _("A sample test moved to a new step")),
    ("campaign_", _("A campaign was changed")),
    # Each outgoing email's own steps (stewardship_outbox_history_v1), the
    # Administrator's decisions on uncertain or failed emails and on emails
    # held when a campaign closed, and test emails to chosen Families (#953).
    ("outbox_", _("An outgoing email moved to a new step")),
    ("delivery_resolution_", _("An Administrator resolved an outgoing email")),
    # Whether an earlier report email that was once unknown and then
    # cancelled counts as delivered for the report's later sends (#1872).
    (
        "report_email_coverage_",
        _("An Administrator decided whether an earlier report email counts as sent"),
    ),
    ("delivery_held_", _("An Administrator decided on emails held at campaign close")),
    ("family_mail_test_", _("A test email to a chosen Family moved to a new step")),
    # Initial setup's test email and Slack message, and each Production
    # cleanup and activation request (#953).
    ("setup_mail_", _("The setup test email moved to a new step")),
    ("setup_slack_", _("The setup test Slack message moved to a new step")),
    (
        "production_",
        _("A Production cleanup or activation request moved to a new step"),
    ),
    # Each step of a background task (stewardship_task_history_v1).
    ("task_", _("A background task moved to a new step")),
)

# The closed second halves of every trigger-built audit type (#953): for
# each prefix, where the database closes the list (each CHECK constraint,
# or function that refuses or builds any other value, that a trigger
# building the prefix reads) and the values they allow together. A list
# whose constraint is generated from a Python constant (the setup mail and
# Slack states, ``TASK_ACTIONS``) uses that constant. PostgreSQL tests
# compare each list with the installed database, and require every
# ``'<prefix>_'||`` an installed audit-writing function builds to be a key
# here. So a group can never name a type no trigger writes, and a new
# prefix, state or action must be placed in a ``log_rows.ACTIVITY_TYPES``
# group or in ``log_rows.UNGROUPED`` before the tests pass.
BUILT_TYPES = {
    "config_request_": (
        (("constraint", "config_checkpoint_installer_states"),),
        (
            "staged",
            "validating",
            "prepared",
            "yaml_activated",
            "applied",
            "failed",
            "cancelled",
        ),
    ),
    "secret_request_": (
        (("constraint", "secret_checkpoint_state"),),
        (
            "staged",
            "testing",
            "installing",
            "awaiting_ack",
            "cleanup_pending",
            "cancelled",
            "expired",
            "failed",
            "applied",
        ),
    ),
    "outbox_": (
        (("constraint", "outbox_action"),),
        (
            "created",
            "prepared",
            "hold",
            "release_hold",
            "submit",
            "accept",
            "retry_unaccepted",
            "fail_unaccepted",
            "mark_unknown",
            "cancel_unsent",
            "retry_failed",
            "authorize_resend",
            "retry_idempotent",
        ),
    ),
    "delivery_resolution_": (
        (("constraint", "delivery_resolution_action"),),
        ("note", "accept", "resend", "retry_failed", "retry_unsent", "confirm_unsent"),
    ),
    "report_email_coverage_": (
        (("constraint", "report_email_coverage_decision_known"),),
        ("delivered", "unsent"),
    ),
    # The decision a closed campaign's held-email command carries.
    "delivery_held_": (
        (("function", "stewardship_delivery_control_guard_v1"),),
        ("release", "cancel", "clear"),
    ),
    "family_mail_test_": (
        (("constraint", "family_mail_test_known_state"),),
        ("queued", "prepared", "cancelled", "failed"),
    ),
    "campaign_mail_": (
        (("constraint", "campaign_mail_known_state"),),
        (
            "queued",
            "submitting",
            "accepted",
            "not_sent",
            "delivery_unknown",
            "cancelled",
        ),
    ),
    # Two triggers build this prefix: the delivery controls (pause, resume
    # and the first live email or response) and the campaign's lifecycle
    # transitions (activate through unarchive).
    "campaign_": (
        (
            ("function", "stewardship_control_guard_v1"),
            ("function", "stewardship_campaign_transition_v1"),
        ),
        (
            "pause",
            "resume",
            "first_delivery",
            "first_submission",
            "activate",
            "start",
            "close",
            "withdraw",
            "reopen",
            "archive",
            "unarchive",
        ),
    ),
    # Each step of a Production cleanup and activation request.
    "production_": (
        (("constraint", "production_known_action"),),
        (
            "created",
            "start",
            "recover",
            "checkpoint",
            "retry_later",
            "fail",
            "recovery_fail",
            "retry_failed",
            "complete",
            "activate",
            "cancel",
        ),
    ),
    # Initial setup's test email: each state, plus ``scrubbed`` when its
    # stored credential is cleared (stewardship_setup_mail_audit_v1).
    "setup_mail_": (
        (
            ("constraint", "setup_mail_known_state"),
            ("function", "stewardship_setup_mail_audit_v1"),
        ),
        (*SETUP_MAIL_STATES, "scrubbed"),
    ),
    # Initial setup's test Slack message (stewardship_setup_slack_audit_v1).
    "setup_slack_": (
        (("constraint", "setup_slack_known_state"),),
        SETUP_SLACK_STATES,
    ),
    # Each step of a background task (stewardship_task_history_v1).
    "task_": ((("constraint", "task_known_action"),), TASK_ACTIONS),
}


def built_types(prefix, *values):
    """Trigger-built types: ``prefix`` with each of ``values``, or every one.

    Refuses a value the database does not allow for that prefix, so a group
    cannot name a type that is never written.
    """
    allowed = BUILT_TYPES[prefix][1]
    if not set(values) <= set(allowed):
        raise ValueError(f"Not a {prefix} type: {sorted(set(values) - set(allowed))}")
    return tuple(prefix + value for value in values or allowed)


# Who, in words, when the actor is not a portal user the page can name. Audit
# contexts record this kind; operational entries do not.
ACTOR_KINDS = {
    "family": _("A Family (using their code or link)"),
    "system": _("The system itself"),
    "operator": _("The server operator (command line)"),
}


def words(identifier):
    """A readable form of an identifier, e.g. "Lag microseconds"."""
    return identifier.replace("_", " ").capitalize()


# Recorded fields whose plain name is not just their identifier in words: an
# on-request report's choices (#556). Other fields use ``words``.
FIELD_LABELS = {
    "report_mode": _("Responses shown"),
    "report_filter": _("Filter chosen"),
    "talent_option_id": _("Talent chosen (its settings id)"),
    "snapshot_id": _("ParishSoft data read (its snapshot id)"),
    "search_used": _("Search box used"),
    "report_sort": _("Sorted by"),
    # The Campaign Family directory's choices (#933).
    "directory_response": _("Response"),
    "directory_data_check": _("ParishSoft data to check"),
    "directory_response_columns": _("Response columns included"),
    "directory_sort": _("Sorted by"),
    # A report view the open page made by itself (#1620).
    "automatic": _("How it was opened"),
    # A cancelled live end-date change's author (#2919), shown by name.
    "author_id": _("Change made by"),
    # The server's update settings (#3214), as recorded; the sentence beside
    # them says them in words (log_details.update_settings).
    "update_settings": _("Settings now"),
    "previous_update_settings": _("Settings before"),
    # A run of the server's updater (#3214).
    "update_from": _("From version"),
    "update_to": _("To version"),
    "update_step": _("Step it stopped at"),
    "update_time": _("Time on the server"),
}
# A response list's sort columns (#851), by sort key, in each list's own
# column headings; ``-key`` is the same column sorted the other way. The
# lists were removed (#933); their earlier entries still read with these.
_SORT_COLUMNS = {
    "family": _("Family"),
    "duid": _("Family DUID"),
    "envelope": _("Envelope number"),
    "submitted": _("First submitted"),
    "submissions": _("Submissions"),
    "opened": _("Form opened"),
    "progressed": _("Got past the first step"),
    "invited": _("Invitation delivered"),
    "link": _("Link followed"),
    "last": _("Last submitted"),
    "mailing": _("Mailing name"),
    "problem": _("What to check"),
    "staff_entered": _("Entered by Staff"),
}
# The directory's sort columns (#933), by the sort token's column part: "name"
# is the Family column; the rest are the response lists' headings, then the
# directory's own Campaign email deliverable and Responded headings (#2996).
_DIRECTORY_SORT_COLUMNS = (
    {"name": _("Family")}
    | {
        key: _SORT_COLUMNS[key]
        for key in (
            "duid",
            "invited",
            "link",
            "opened",
            "progressed",
            "submitted",
            "last",
            "submissions",
            "envelope",
        )
    }
    | {"deliverable": _("Campaign email deliverable"), "responded": _("Responded")}
)
# Recorded closed values shown in words, by field (#556): each report's own
# menu wording (the removed response lists' and the Limitations report's Show
# menu). "option" and ``talent_option_id`` appear only on rows recorded before
# talents were retired (#970); their wording stays so those rows still read.
# "all" and "any" are each report's first, unfiltered choice.
VALUE_LABELS = {
    "report_mode": {"production": _("Production"), "testing": _("Testing")},
    # Recorded only as true (log_rows._details shows a boolean as text): a
    # reader's own view has no such field (#1620).
    "automatic": {"True": _("Automatic refresh (the open page updated itself)")},
    "report_filter": {
        "all": _("Everything (no filter)"),
        "any": _("Everything (no filter)"),
        "invited": _("With a delivered invitation"),
        "uninvited": _("Without a delivered invitation"),
        "progressed": _("Got past the first step"),
        "opened": _("Opened the form only"),
        "followed": _("Link followed"),
        "unfollowed": _("Link not followed"),
        "mailing-name": _("Blank mailing name"),
        "envelope": _("Envelope number 0"),
        "cannot_serve": _("Cannot participate in Ministries"),
        "cannot_attend": _("Families that cannot attend Mass"),
        "option": _("One talent"),
    },
    # The directory's Response menu (reports.directories.RESPONSES), plus
    # the older Campaign response choices earlier entries recorded.
    "directory_response": {
        "any": _("Any"),
        "yes": _("Responded"),
        "no": _("Not yet responded"),
        "submitted": _("Submitted"),
        "more-than-once": _("Submitted more than once"),
        "not-submitted": _("Not submitted"),
        "started": _("Started, not submitted"),
        "progressed": _("Started, got past the first step"),
        "opened-only": _("Opened the form only"),
        "never-opened": _("Invited, never opened"),
        "link-followed": _("Invited, link followed but never opened"),
        "link-not-followed": _("Invited, link not followed"),
        "not-invited": _("No invitation delivered"),
    },
    "directory_data_check": {
        "any": _("Any"),
        "anything": _("Anything to check"),
        "mailing-name": _("Blank mailing name"),
        "envelope": _("Envelope number 0"),
    },
    # The directory's sort tokens (reports.directories.DIRECTORY_SORTING):
    # its column headings, with "_desc" for the descending order.
    "directory_sort": {
        token: format_lazy(template, heading)
        for key, heading in _DIRECTORY_SORT_COLUMNS.items()
        for token, template in (
            (key, _("{} (ascending)")),
            (f"{key}_desc", _("{} (descending)")),
        )
    },
    "report_sort": {
        token: format_lazy(template, heading)
        for key, heading in _SORT_COLUMNS.items()
        for token, template in (
            (key, _("{} (ascending)")),
            (f"-{key}", _("{} (descending)")),
        )
    },
}


def field_label(key):
    """The plain name of one recorded field, e.g. "Filter chosen"."""
    return FIELD_LABELS.get(key) or words(key)


def field_value(key, value):
    """One recorded value as shown: a closed word in words, else unchanged. An
    update's step reads as its sentence and Home say it (#3214)."""
    if key == "update_step":
        return value.replace("_", " ")
    return VALUE_LABELS.get(key, {}).get(value, value)


# Sentences for one type with a particular recorded outcome, where that
# outcome means something the type's own sentence does not cover.
OUTCOME_DESCRIPTIONS = {
    ("family_form_opened", "denied"): _(
        "Open form was refused for a Family: the Admin's role, the campaign's "
        "dates or state, or the Family's place in the current campaign did not "
        "allow it, so no Family form was opened."
    ),
    ("configuration_digest_mismatch", "changed"): _(
        "A backup was sealed to a different encryption key than the backup "
        "before it. Unless the server operator installed a new key on "
        "purpose, new backups may not open with the kept private key: ask the "
        "operator to open the newest backup with each kept copy of the private "
        "key (backup runbook, Checking the kept keys). Each backup's own "
        "output, and its row in stewardship_backup_run, names the key's "
        "recipient_fingerprint."
    ),
}


def describe(event, context=None):
    """Return the plain sentence for a log type, or a readable fallback.

    ``context`` (a stored entry's context) selects a more specific sentence
    for the outcomes ``OUTCOME_DESCRIPTIONS`` names.
    """
    outcome = (context or {}).get("outcome") if isinstance(context, dict) else None
    text = OUTCOME_DESCRIPTIONS.get((event, outcome)) or DESCRIPTIONS.get(event)
    if text is not None:
        return text
    for prefix, sentence in PREFIXES:
        if event.startswith(prefix) and len(event) > len(prefix):
            return f"{sentence}: {words(event[len(prefix) :]).lower()}."
    return words(event) + "."
