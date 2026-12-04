"""Minimum task-runtime SQL authority; provider owners extend it explicitly.

The scheduler creates hints and can cancel superseded waiting source requests,
but cannot claim or impersonate running work. Workers mutate fenced task metadata
and separately guarded one-time setup completion effects, never prepared
configuration, private credential bodies or sessions. Id-only UPDATE grants
permit row locks; owning table guards reject an id-only mutation.
"""

from parishkit.config import ConfigError
from parishkit.stewardship.deployment import ServiceRole

READ_TABLES = frozenset(
    {
        "django_migrations",
        "stewardship_configuration_version",
        "stewardship_system_configuration",
        "stewardship_campaign",
        "stewardship_campaign_configuration",
        "stewardship_campaign_work_gate",
        "stewardship_campaign_credentials",
        "stewardship_rehearsal_epoch",
        "stewardship_activation_catchup",
        "stewardship_task_run",
        "stewardship_task_event",
    }
)


def task_runtime_grants(role):
    """Return new maps; neither a queue header nor caller mutation extends policy."""
    if role not in {ServiceRole.WORKER, ServiceRole.SCHEDULER}:
        raise ConfigError("This service has no general task SQL authority.")
    tables = {table: {"SELECT"} for table in READ_TABLES}
    tables["stewardship_due_work_health"] = {"SELECT"}
    # The scheduler records its web probe's result (#392 L1); the worker's
    # operational collection reads it to resolve the web_unhealthy incident.
    tables["stewardship_web_health"] = {"SELECT"}
    # The operational collection judges whether the required backup is overdue
    # from the newest completed run; the row holds sizes and digests only.
    tables["stewardship_backup_run"] = {"SELECT"}
    # ...and whether the newest off-site copy of a set failed.
    tables["stewardship_backup_upload"] = {"SELECT"}
    if role is ServiceRole.SCHEDULER:
        tables["stewardship_due_work_health"].add("INSERT")
        tables["stewardship_web_health"].add("INSERT")
    tables["stewardship_task_run"].add("INSERT")
    tables["stewardship_task_event"].add("INSERT")
    for table in (
        "stewardship_branding_bundle",
        "stewardship_branding_asset",
        "stewardship_setup_attempt",
        "stewardship_config_request",
        "stewardship_config_checkpoint",
        "stewardship_config_activation",
        "stewardship_setup_config_intent",
        "stewardship_setup_config_abort",
        "stewardship_setup_readiness_binding",
        "stewardship_setup_prepared",
        "stewardship_setup_completion",
        "stewardship_secret_request",
        "stewardship_credential_consumer_ack",
        # Recorded skips and holds of refresh slots (#632): the data-age
        # alarm ignores skipped full slots, and held ones are catch-up
        # evidence.
        "stewardship_source_slot_decision",
    ):
        tables[table] = {"SELECT"}
    if role is ServiceRole.WORKER:
        # The hourly maintenance removes slot decisions eight days after
        # their due time; the table's guard refuses any younger deletion.
        tables["stewardship_source_slot_decision"].add("DELETE")
    tables["stewardship_credential_consumer_ack"].add("INSERT")
    for table in (
        "stewardship_audit_event",
        "stewardship_audit_context",
        "stewardship_operational_log",
    ):
        tables[table] = {"INSERT"}
    columns = {
        table: {"UPDATE": {"id"}}
        for table in (
            "stewardship_system_configuration",
            "stewardship_campaign",
            "stewardship_campaign_credentials",
        )
    }
    # Only the owned scheduler writes checkpoints; the collector's shared
    # advisory lock avoids expanding workers' authority just to take row locks.
    if role is ServiceRole.SCHEDULER:
        columns["stewardship_due_work_health"] = {
            "UPDATE": {"signal", "scan_started_at", "escalation_seconds"}
        }
        # Only the verdict; the web health trigger derives every other column.
        columns["stewardship_web_health"] = {"UPDATE": {"healthy"}}
    # The ACK trigger takes FOR SHARE on its target-scoped receipt. Id-only
    # UPDATE permits that lock; RLS and mutation guards reject actual edits.
    columns["stewardship_secret_request"] = {"UPDATE": {"id"}}
    # Django INSERT RETURNING needs the declared database-default columns, not
    # read authority over unrelated historical audit or diagnostic payloads.
    # The backup key-change check (jobs.backup_health.key_opened, #2637), run
    # by the scheduler's wake check and the worker's collection, also reads
    # which backup an Administrator confirmed opening: an event's type and
    # subject, never its context.
    columns.update(
        {
            "stewardship_audit_event": {
                "SELECT": {
                    "created_at",
                    "ownership_scope",
                    "parish_id",
                    "event_type",
                    "subject_id",
                }
            },
            "stewardship_audit_context": {"SELECT": {"created_at"}},
            "stewardship_operational_log": {"SELECT": {"created_at"}},
        }
    )
    if role is ServiceRole.WORKER:
        from parishkit.stewardship.accounts.hosted_file_models import (
            HOSTED_LINK_COLUMNS,
        )

        # Preparing Family mail and chosen-Family tests expands
        # {{ file.<slug> }} to its public link: each file's slug and token.
        columns["stewardship_hosted_file"] = {"SELECT": set(HOSTED_LINK_COLUMNS)}
        tables["stewardship_branding_bundle"].add("UPDATE")
        tables["stewardship_task_run"].add("UPDATE")
        # Operational observations are bounded, non-personal signals. SQL owns
        # derived state and creates notices; workers cannot insert notice rows.
        tables["stewardship_ops_incident"] = {"SELECT", "INSERT"}
        tables["stewardship_ops_notice"] = {"SELECT"}
        tables["stewardship_ops_cohort"] = {"SELECT", "INSERT"}
        tables["stewardship_ops_recipient"] = {"SELECT", "INSERT"}
        # Security alerts fan out from the trigger-recorded event and its
        # recipients; the worker reads the event and writes the cohort.
        tables["stewardship_policy_security_event"] = {"SELECT"}
        tables["stewardship_security_notifiable"] = {"SELECT"}
        tables["stewardship_security_cohort"] = {"SELECT", "INSERT"}
        tables["stewardship_security_recipient"] = {"SELECT", "INSERT"}
        tables["stewardship_ops_log_receipt"] = {"SELECT", "INSERT"}
        tables["stewardship_ops_slack_attempt"] = {"SELECT", "INSERT"}
        tables["stewardship_ops_slack_result"] = {"SELECT", "INSERT"}
        columns["stewardship_ops_incident"] = {
            "UPDATE": {
                "signal_level",
                "action",
                "version",
                "actor_id",
                "correlation_id",
            }
        }
        from parishkit.stewardship.source.grants import add_refresh_worker_grants

        add_refresh_worker_grants(tables, columns)
        from parishkit.stewardship.accounts.setup_exchange_grants import (
            add_worker_exchange_grants,
        )

        add_worker_exchange_grants(tables, columns)
        from parishkit.stewardship.accounts.setup_completion_grants import (
            add_setup_completion_grants,
        )

        add_setup_completion_grants(tables, columns)
        from parishkit.stewardship.accounts.automation_grants import (
            add_automation_worker_grants,
        )

        add_automation_worker_grants(tables, columns)
    else:
        columns["stewardship_ops_incident"] = {"SELECT": {"kind", "resolved_at"}}
        columns["stewardship_ops_slack_attempt"] = {
            "SELECT": {"id", "notice_id", "run_id", "fence", "deadline_at"}
        }
        columns["stewardship_ops_slack_result"] = {
            "SELECT": {"id", "attempt_id", "outcome"}
        }
        columns["stewardship_ops_log_receipt"] = {"SELECT": {"log_id", "run_id"}}
        columns["stewardship_ops_notice"] = {"SELECT": {"id", "created_at"}}
        columns["stewardship_ops_cohort"] = {
            "SELECT": {"id", "notice_id", "run_id", "recipient_count"}
        }
        columns["stewardship_ops_recipient"] = {
            "SELECT": {"id", "cohort_id", "outbox_id"}
        }
        # Whether an event has anyone to tell is a count, read through a view
        # owned by the schema; the scheduler never holds an address grant.
        tables["stewardship_security_notifiable"] = {"SELECT"}
        columns["stewardship_security_cohort"] = {
            "SELECT": {"id", "event_id", "run_id", "recipient_count"}
        }
        columns["stewardship_security_recipient"] = {
            "SELECT": {"id", "cohort_id", "outbox_id"}
        }
        from parishkit.stewardship.source.grants import add_refresh_scheduler_grants

        add_refresh_scheduler_grants(tables, columns)
        # Setup expiry needs original session deadlines and current Admin policy,
        # never Django session keys, OAuth material or identity-provider subjects.
        columns["stewardship_portal_session"] = {
            "SELECT": {
                "id",
                "principal_id",
                "revoked_at",
                "expires_at",
                "last_activity_at",
            }
        }
        columns["stewardship_portal_user"] = {"SELECT": {"id", "email", "disabled"}}
        columns["stewardship_setup_attempt"] = {
            "UPDATE": {
                "state",
                "expired_at",
                "expiry_reason",
                "actor_id",
                "correlation_id",
                "version",
            }
        }
        columns["stewardship_setup_draft_section"] = {
            "SELECT": {"attempt_id", "scrubbed_at", "version"},
            "UPDATE": {
                "values",
                "scrubbed_at",
                "actor_id",
                "correlation_id",
                "version",
            },
        }
        columns["stewardship_setup_sealed_credential"] = {
            "SELECT": {"attempt_id", "scrubbed_at", "version"},
            "UPDATE": {
                "settings",
                "ciphertext",
                "scrubbed_at",
                "actor_id",
                "correlation_id",
                "version",
            },
        }
        from parishkit.stewardship.accounts.setup_exchange_grants import (
            add_exchange_cleanup_grants,
        )

        add_exchange_cleanup_grants(columns)
        from parishkit.stewardship.accounts.setup_mail_grants import (
            add_setup_mail_cleanup_grants,
        )

        add_setup_mail_cleanup_grants(tables, columns)
        from parishkit.stewardship.accounts.campaign_mail_grants import (
            add_campaign_mail_grants,
        )

        add_campaign_mail_grants(tables, columns, scheduler=True)
        from parishkit.stewardship.campaigns.schedule_grants import (
            add_schedule_planning_grants,
        )

        add_schedule_planning_grants(tables, columns)
    from parishkit.stewardship.campaigns.boundary_grants import add_boundary_grants

    columns["stewardship_operational_log"]["SELECT"].update({"id", "level"})
    if role is ServiceRole.WORKER:
        # ``schema`` lets the source health check tell the scheduler's
        # send-hold entry (``schedule``) from a refresh task's own held retry
        # (``task``), both ``source_refresh_held`` (#510). Applied by the
        # upgrade's database-grants step; no migration.
        columns["stewardship_operational_log"]["SELECT"].update(
            {"event", "correlation_id", "schema"}
        )

    add_boundary_grants(tables, columns, worker=role is ServiceRole.WORKER)
    from parishkit.stewardship.campaigns.cleanup_grants import add_cleanup_grants

    add_cleanup_grants(tables, columns, worker=role is ServiceRole.WORKER)
    from parishkit.stewardship.campaigns.activation_grants import (
        add_token_preparation_grants,
    )

    add_token_preparation_grants(tables, columns, worker=role is ServiceRole.WORKER)
    from parishkit.stewardship.campaigns.catchup_grants import add_catchup_grants

    add_catchup_grants(tables, columns, worker=role is ServiceRole.WORKER)
    from parishkit.stewardship.reports.export_grants import add_export_grants

    add_export_grants(tables, columns, role=role.value)
    from parishkit.stewardship.reports.fact_grants import add_fact_grants

    add_fact_grants(tables, columns, worker=role is ServiceRole.WORKER)
    from parishkit.stewardship.reports.digest_grants import add_digest_grants

    add_digest_grants(tables, columns, worker=role is ServiceRole.WORKER)
    from parishkit.stewardship.reports.weekly_grants import add_weekly_grants

    add_weekly_grants(tables, columns, worker=role is ServiceRole.WORKER)
    from parishkit.stewardship.reports.report_email_grants import (
        add_report_email_grants,
    )

    add_report_email_grants(tables, columns, worker=role is ServiceRole.WORKER)
    from .family_mail_grants import add_family_mail_grants

    add_family_mail_grants(tables, columns, worker=role is ServiceRole.WORKER)
    from .leader_email_grants import add_leader_email_task_grants

    add_leader_email_task_grants(tables, columns, worker=role is ServiceRole.WORKER)
    if role is ServiceRole.SCHEDULER:
        from .family_dispatch_grants import add_dispatch_scheduler_reads

        add_dispatch_scheduler_reads(tables, columns)
    return tables, columns
