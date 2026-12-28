"""Closed SQL vocabulary and startup refusal without live provider credentials."""

from dataclasses import replace
from unittest.mock import Mock

import pytest
from django.apps import apps
from django.test import RequestFactory

from parishkit.config import ConfigError
from parishkit.stewardship.deployment import ServiceRole, load_deployment
from parishkit.stewardship.runtime_database import require_role_capacity
from parishkit.stewardship.runtime_grants import (
    DOWNLOAD_READ_TABLES,
    WEB_INSERT_TABLES,
    WEB_READ_TABLES,
    WEB_UPDATE_TABLES,
    admit_columns,
    login_name,
    runtime_grants,
)
from parishkit.stewardship.runtime_identities import database_identities
from parishkit.stewardship.web.responses import campaign_response


def test_grant_registry_names_existing_models_and_excludes_unrelated_download_data():
    """New tables never receive incidental access through an unrelated registry."""
    tables = {model._meta.db_table for model in apps.get_models()} | {
        "django_migrations",
        "stewardship_download_policy",  # Intentionally SQL-only singleton.
        "stewardship_current_chair",  # Narrow SQL-only source projection.
        "stewardship_schedule_work_summary",  # Counts-only delivery projection.
        "stewardship_withdrawal_inventory",  # Counts-only withdrawal projection.
        "stewardship_delivery_control_inventory",  # Counts-only pause projection.
        "stewardship_delivery_control_health",  # No-body current sender proof.
        "stewardship_delivery_family_recovery_summary",  # Counts, no planning rows.
        "stewardship_delivery_digest_recovery_summary",  # Counts, no report inputs.
        "stewardship_delivery_message_release",  # Exact opaque dispatch decisions.
        "stewardship_delivery_closed_coverage_summary",  # Exact skip coverage counts.
        "stewardship_postclose_current",  # Opaque exact-current semantic proofs.
        "stewardship_daily_digest_completion_ready",  # Opaque completed cohort IDs.
        "stewardship_weekly_digest_completion_ready",  # Opaque resolved interval IDs.
        "stewardship_report_email_completion_ready",  # Opaque settled cohort IDs.
        "stewardship_security_notifiable",  # Counts-only recipient projection.
        "stewardship_chair_suggestion",  # Current Chairpersons with names only.
        "stewardship_hosted_file_use",  # Where each hosted file is used, no text.
    }
    assert WEB_INSERT_TABLES <= WEB_READ_TABLES
    assert WEB_UPDATE_TABLES <= WEB_READ_TABLES
    assert DOWNLOAD_READ_TABLES < WEB_READ_TABLES
    for _, _, role, target in database_identities():
        if role is ServiceRole.MIGRATION:
            continue
        grants, columns = runtime_grants(role, target=target)
        assert set(grants) | set(columns) <= tables
    grants, _ = runtime_grants("download")
    for table in (
        "django_session",
        "stewardship_secret_request",
        "stewardship_family_token",
        "stewardship_audit_event",
    ):
        assert table not in grants


# The digest tables migration 0171 (#1834) revoked every service login's
# writes on; the saved digests still read them.
DIGEST_TABLES = (
    "stewardship_daily_digest_preparation",
    "stewardship_daily_digest_snapshot",
    "stewardship_daily_digest_ready",
    "stewardship_daily_digest_recipient",
    "stewardship_weekly_digest_preparation",
    "stewardship_weekly_digest_snapshot",
    "stewardship_weekly_digest_recipient",
    "stewardship_weekly_manual_request",
)


def test_no_login_writes_a_retired_digest_table():
    """The digest pipelines are retired: every login only reads their tables.

    The worker, scheduler and web logins keep the reads the saved digest
    pages and delivery history use; no login has a write on any of them.
    """
    for _, _, role, target in database_identities():
        if role is ServiceRole.MIGRATION:
            continue
        tables, columns = runtime_grants(role, target=target)
        for table in DIGEST_TABLES:
            assert tables.get(table, set()) <= {"SELECT"}, (role, table)
            assert set(columns.get(table, {})) <= {"SELECT"}, (role, table)
    for role in (ServiceRole.WORKER, ServiceRole.SCHEDULER, ServiceRole.WEB):
        tables, columns = runtime_grants(role)
        assert tables["stewardship_daily_digest_preparation"] == {"SELECT"}, role
        assert tables["stewardship_weekly_digest_preparation"] == {"SELECT"}, role
        assert tables["stewardship_weekly_manual_request"] == {"SELECT"}, role
    tables, _ = runtime_grants(ServiceRole.WORKER)
    for table in DIGEST_TABLES[1:4] + DIGEST_TABLES[5:7]:
        assert tables[table] == {"SELECT"}, table


def test_family_test_tickets_have_one_writer_per_transition():
    """Web inserts, worker and scheduler update under SQL guards, mail only reads."""
    table = "stewardship_family_mail_test"
    expected = {
        ServiceRole.WEB: {"SELECT", "INSERT"},
        ServiceRole.WORKER: {"SELECT", "UPDATE"},
        ServiceRole.SCHEDULER: {"SELECT", "UPDATE"},
        ServiceRole.MAIL_DISPATCH: {"SELECT"},
    }
    for role, grants in expected.items():
        tables, columns = runtime_grants(role)
        assert tables[table] == grants and table not in columns, role
    tables, columns = runtime_grants("download")
    assert table not in tables and table not in columns


def test_web_only_reads_source_owned_assignment_overlays():
    """Browser requests cannot become source-reconciliation writers."""
    tables, columns = runtime_grants(ServiceRole.WEB)
    assert tables["stewardship_assignment_overlay"] == {"SELECT"}
    assert "stewardship_assignment_overlay" not in columns


def test_outbox_writers_can_plan_shared_conditional_metadata_reads():
    """Every direct writer covers the remaining trigger queries at column precision.

    These shared metadata reads are safe under generic plans. Optional pause
    and cleanup-domain reads instead require explicit PL/pgSQL branching;
    neither this inventory nor a false SQL predicate grants their authority.
    """
    reads = {
        "stewardship_campaign_credentials": {
            "campaign_id",
            "go_live_gate",
            "rehearsal_epoch_id",
        },
        "stewardship_system_configuration": {"current_campaign_id", "mode"},
        "stewardship_rehearsal_epoch": {"id", "campaign_id", "state"},
        "stewardship_family_token_generation": {
            "id",
            "campaign_id",
            "credential_epoch",
        },
        "stewardship_family_token": {"generation_id", "family_id"},
        "stewardship_parish": {"id"},
        "stewardship_family_campaign": {"id", "campaign_id"},
        "stewardship_schedule_occurrence": {
            "outbox_id",
            "revision_id",
            "definition_id",
            "state",
        },
        "stewardship_schedule_definition": {"id", "current_revision_id"},
        "stewardship_outbox_event": {"message_id", "action", "version"},
    }
    writers = set()
    for _, _, role, target in database_identities():
        if role is ServiceRole.MIGRATION:
            continue
        tables, columns = runtime_grants(role, target=target)
        table = "stewardship_outbox_message"
        if not (
            {"INSERT", "UPDATE"}
            & (tables.get(table, set()) | set(columns.get(table, {})))
        ):
            continue
        writers.add(role)
        for table, fields in reads.items():
            assert "SELECT" in tables.get(table, set()) or fields <= columns.get(
                table, {}
            ).get("SELECT", set()), (role, table, fields)
    assert writers == {ServiceRole.WORKER, ServiceRole.MAIL_DISPATCH}


def test_statistics_metadata_is_read_only_and_not_given_to_downloads():
    """Counts/organization checks add no source writes or raw validation reads."""
    tables, columns = runtime_grants(ServiceRole.WEB)
    metadata = columns["stewardship_source_snapshot"]
    assert {"counts", "organization_id"} <= metadata["SELECT"]
    assert "validation" not in metadata["SELECT"]
    assert metadata["UPDATE"] == {"id"}
    assert "stewardship_source_snapshot" not in tables
    # The manual refresh coalesces through the lease owner alone; the web
    # role never reads the whole lease row (fence, phase, deadlines).
    assert "stewardship_source_lease" not in tables
    assert columns["stewardship_source_lease"]["SELECT"] >= {"owner_id"}
    download_tables, download_columns = runtime_grants("download")
    assert "stewardship_source_snapshot" not in download_tables
    assert not {"counts", "organization_id"} & download_columns.get(
        "stewardship_source_snapshot", {}
    ).get("SELECT", set())


def test_recipient_evidence_writes_are_closed_across_all_installed_identities():
    """Future unrelated services cannot accidentally inherit suppression writes."""
    writes = {"INSERT", "UPDATE", "DELETE", "TRUNCATE"}
    for _, _, role, target in database_identities():
        if role is ServiceRole.MIGRATION:
            continue
        grants, columns = runtime_grants(role, target=target)
        for table in (
            "stewardship_recipient_refusal",
            "stewardship_recipient_resolution",
        ):
            expected = (
                {"INSERT"}
                if (
                    role in {ServiceRole.WORKER, ServiceRole.WEB}
                    and table == "stewardship_recipient_resolution"
                )
                or (
                    role is ServiceRole.MAIL_DISPATCH
                    and table == "stewardship_recipient_refusal"
                )
                else set()
            )
            assert grants.get(table, set()) & writes == expected
            assert not set(columns.get(table, {})) & writes
    # The backup identity writes only its own run record, every column but
    # completed_at (#235, contract: the copy outcomes are the uploader's),
    # and settles backup requests through a column UPDATE (ADM-13 PR 3);
    # rotation stays reserved.
    assert runtime_grants(ServiceRole.BACKUP_WORKER) == (
        {
            "stewardship_backup_run": {"SELECT"},
            "stewardship_backup_upload": {"SELECT"},
            "stewardship_operational_log": {"INSERT"},
            "stewardship_backup_request": {"SELECT"},
        },
        {
            "stewardship_backup_run": {
                "INSERT": {
                    "id",
                    "started_at",
                    "database_bytes",
                    "files_bytes",
                    "manifest_digest",
                    "recipient_fingerprint",
                    "application_version",
                }
            },
            "stewardship_backup_request": {
                "UPDATE": {
                    "state",
                    "held_at",
                    "claimed_at",
                    "finished_at",
                    "backup_run_id",
                    "failure_kind",
                }
            },
        },
    )
    with pytest.raises(ConfigError):
        runtime_grants(ServiceRole.TOKEN_KEY_ROTATION)


def test_only_web_sets_and_reads_the_debug_off_switch():
    """Turn off debug logging (ADM-13 PR 6b): web inserts and reads the
    switch, and may update only its clear columns (Allow debug logging
    again, PR 6c, which the guard admits only in Testing); no login deletes
    it (the operator's offline clear runs through its definer), and no
    other login holds any grant on it."""
    from parishkit.stewardship.runtime_grants import CLOSURE_TABLES

    table = "stewardship_debug_off_switch"
    clear = {"UPDATE": {"cleared_at", "cleared_by", "cleared_actor_id"}}
    for _, _, role, target in database_identities():
        if role is ServiceRole.MIGRATION:
            continue
        grants, columns = runtime_grants(role, target=target)
        web = role is ServiceRole.WEB
        assert grants.get(table, set()) == ({"SELECT", "INSERT"} if web else set())
        assert columns.get(table) == (clear if web else None), role
    # It follows the users swap, so its grants wait for its migration.
    assert CLOSURE_TABLES[table] == ("stewardship_jobs", "0028_debug_off_switch")


def test_config_installer_can_replace_boundaries_without_audit_or_family_reads():
    """Trigger-owned replacement is writable without broadening private reads."""
    tables, columns = runtime_grants(ServiceRole.CONFIG_INSTALLER)
    assert tables["stewardship_campaign_boundary"] == {"SELECT", "INSERT", "UPDATE"}
    assert tables["stewardship_audit_context"] == {"INSERT"}
    assert "stewardship_audit_context" not in columns
    assert "stewardship_family_token" not in tables


def test_public_handoff_grants_separate_discovery_from_publication():
    """Only a target installer publishes; web reads and other services have no need."""
    table = "stewardship_public_credential_handoff"
    grants, columns = runtime_grants(ServiceRole.WEB)
    assert grants[table] == {"SELECT"} and table not in columns
    grants, columns = runtime_grants(
        ServiceRole.CREDENTIAL_INSTALLER, target="parishsoft"
    )
    assert grants[table] == {"SELECT", "INSERT"} and table not in columns
    for role in (
        ServiceRole.WORKER,
        ServiceRole.SCHEDULER,
        "download",
        ServiceRole.CONFIG_INSTALLER,
    ):
        grants, columns = runtime_grants(role)
        assert table not in grants and table not in columns


@pytest.mark.parametrize(
    "role,target",
    [
        ("unknown", None),
        (ServiceRole.CREDENTIAL_INSTALLER, "unknown"),
        (ServiceRole.TOKEN_KEY_ROTATION, None),
        (ServiceRole.BACKUP_WORKER, "metrics"),
        (ServiceRole.WEB, "metrics"),
        (ServiceRole.CONFIG_INSTALLER, "metrics"),
        (ServiceRole.BOOTSTRAP, "metrics"),
        (ServiceRole.ADMIN_RECOVERY, "metrics"),
        ("download", "metrics"),
    ],
)
def test_unknown_grant_identities_fail_closed(role, target):
    """Reserved future profiles do not silently receive today's web authority."""
    with pytest.raises(ConfigError):
        runtime_grants(role, target=target)
    with pytest.raises(ConfigError):
        login_name(role, target=target)


@pytest.mark.parametrize(
    "role",
    [
        ServiceRole.WEB,
        ServiceRole.CONFIG_INSTALLER,
        ServiceRole.WORKER,
        ServiceRole.SCHEDULER,
    ],
)
def test_grant_and_login_resolvers_normalize_string_roles_identically(role):
    """The CLI string form has exactly the enum identity's authority."""
    assert login_name(role.value) == login_name(role)
    assert runtime_grants(role.value) == runtime_grants(role)


@pytest.mark.parametrize("role", [ServiceRole.WORKER, ServiceRole.SCHEDULER])
def test_background_grants_keep_initial_completion_separate_from_general_authority(
    role,
):
    """Setup and boundary SQL guards constrain grants without private read access."""
    tables, columns = runtime_grants(role)
    for table in ("stewardship_sealed_credential_staging",):
        assert table not in tables and table not in columns
    # Consumer acknowledgement needs target-scoped metadata and a row lock,
    # never candidate ciphertext or ordinary replacement mutation authority.
    assert tables["stewardship_secret_request"] == {"SELECT"}
    assert columns["stewardship_secret_request"] == {"UPDATE": {"id"}}
    assert tables["stewardship_credential_consumer_ack"] == {"SELECT", "INSERT"}
    if role is ServiceRole.SCHEDULER:
        assert "stewardship_setup_sealed_credential" not in tables
        assert (
            "ciphertext" not in columns["stewardship_setup_sealed_credential"]["SELECT"]
        )
        assert columns["stewardship_setup_sealed_credential"]["UPDATE"] == {
            "settings",
            "ciphertext",
            "scrubbed_at",
            "actor_id",
            "correlation_id",
            "version",
        }
    else:
        assert "stewardship_setup_sealed_credential" not in tables
        assert columns["stewardship_setup_sealed_credential"] == {
            "SELECT": {
                "id",
                "attempt_id",
                "target",
                "version",
                "fingerprint",
                "settings",
                "scrubbed_at",
            },
            "UPDATE": {
                "settings",
                "ciphertext",
                "scrubbed_at",
                "actor_id",
                "correlation_id",
                "version",
            },
        }
        assert tables["stewardship_setup_source_exchange"] == {"SELECT", "INSERT"}
    assert tables["stewardship_campaign"] == (
        {"SELECT", "INSERT"} if role is ServiceRole.WORKER else {"SELECT"}
    )
    assert tables["stewardship_domain_rule"] == {"SELECT"}
    assert columns["stewardship_campaign"] == {
        "UPDATE": {
            "id",
            "active_configuration_id",
            "state",
            "structural_locked",
            "ever_active",
            "active_token_generation_id",
            "readiness_revision",
            "production_cycle",
            "version",
            "actor_id",
            "correlation_id",
        }
        if role is ServiceRole.WORKER
        else {"id"}
    }
    assert tables["stewardship_audit_event"] == {"INSERT"}
    if role is ServiceRole.WORKER:
        assert "stewardship_family_session" not in tables
        # The Family session cleanup (#2362) also selects ended rows by id,
        # mode and deadline; never session_id, the Family's cookie value.
        assert columns["stewardship_family_session"] == {
            "SELECT": {
                "id",
                "family_id",
                "mode",
                "expires_at",
                "revoked_at",
                "last_activity_at",
                "version",
            },
            "UPDATE": {"revoked_at", "version"},
        }
        # Expired one-use OAuth state receipts: their digest and expiry only.
        assert tables["stewardship_oauth_consumption"] == {"DELETE"}
        assert columns["stewardship_oauth_consumption"] == {
            "SELECT": {"fingerprint", "expires_at"}
        }
        assert tables["stewardship_task_run"] == {"SELECT", "INSERT", "UPDATE"}
        # The automation maintenance task (ADM-11) cleans up ended Admin
        # sessions: it reads their liveness columns, revokes and deletes them,
        # and purges their Django sessions through a definer function, never
        # reading a session key or session data.
        assert tables["stewardship_portal_session"] == {"DELETE"}
        assert columns["stewardship_portal_session"] == {
            "SELECT": {
                "id",
                "principal_id",
                "authenticated_at",
                "revoked_at",
                "expires_at",
                "last_activity_at",
                "version",
            },
            "UPDATE": {"revoked_at", "version"},
        }
        assert "django_session" not in tables and "django_session" not in columns
    else:
        assert "stewardship_family_session" not in tables
        assert "stewardship_family_session" not in columns
        assert "stewardship_portal_session" not in tables
        assert columns["stewardship_portal_session"] == {
            "SELECT": {
                "id",
                "principal_id",
                "revoked_at",
                "expires_at",
                "last_activity_at",
            }
        }
        assert tables["stewardship_task_run"] == {"SELECT", "INSERT"}
        from parishkit.stewardship.source.grants import SCHEDULER_CANCEL_COLUMNS

        assert columns["stewardship_task_run"] == {
            "UPDATE": set(SCHEDULER_CANCEL_COLUMNS)
        }
        assert tables["stewardship_source_lease"] == {"SELECT"}
        assert "stewardship_family_token" not in tables
    if role is ServiceRole.WORKER:
        assert tables["stewardship_family_token"] == {"INSERT"}
        assert "ciphertext" not in columns["stewardship_family_token"]["SELECT"]
        assert "digest" not in columns["stewardship_family_token"]["SELECT"]


def test_family_runtime_lock_and_activity_grants_do_not_allow_source_writes():
    """The web login receives only the columns required by locks/activity effects."""
    tables, columns = runtime_grants(ServiceRole.WEB)
    assert "UPDATE" not in tables["stewardship_family_campaign"]
    assert columns["stewardship_family_campaign"] == {
        "UPDATE": {
            "last_activity_at",
            "version",
            "first_live_submission_id",
            "effective_submission_id",
        }
    }
    assert columns["stewardship_credential_deployment"] == {"UPDATE": {"id"}}
    assert "INSERT" not in tables["stewardship_family_token"]


@pytest.mark.parametrize("actual", [None, (1,), (40,), (44,), "budget"])
def test_actual_sql_role_cap_must_match_deployment_budget(monkeypatch, actual):
    """A changed process/thread count cannot silently retain a stale role cap."""
    database = Mock()
    database.cursor.return_value.__enter__ = Mock(
        return_value=Mock(fetchone=lambda: actual)
    )
    database.cursor.return_value.__exit__ = Mock(return_value=False)
    monkeypatch.setattr("django.db.connection", database)
    configuration = load_deployment(environ={})
    if actual == "budget":
        # The web login's own budgeted limit (not a hard-coded number, which
        # went stale when #2380 refit the limits): the only accepted value.
        from parishkit.stewardship.database_provisioning import role_limit

        limit = role_limit(configuration, configuration.service_role)
        database.cursor.return_value.__enter__ = Mock(
            return_value=Mock(fetchone=lambda: (limit,))
        )
        require_role_capacity(configuration)
    else:
        with pytest.raises(ConfigError, match="connection limit"):
            require_role_capacity(configuration)


def test_missing_operational_download_pool_fails_before_any_private_read(settings):
    """No fallback to the ordinary web SQL login or default capacity is allowed."""
    settings.STEWARDSHIP_DOWNLOAD_POOL = None
    response = campaign_response(
        RequestFactory().get("/admin/report"),
        [],
        authorize=lambda _: pytest.fail("authorized"),
        open_content=lambda: pytest.fail("read data"),
        filename="report.csv",
        content_type="text/csv",
    )
    assert response.status_code == 503


def test_password_reference_mapping_is_copied_and_immutable(tmp_path):
    """Caller-owned dictionaries cannot change paths between admission and use."""
    configuration = load_deployment(environ={})
    paths = {"web": tmp_path / "web"}
    selected = replace(configuration.postgres, password_files=paths)
    paths["web"] = tmp_path / "changed"
    assert selected.password_files["web"] == tmp_path / "web"
    with pytest.raises(TypeError):
        selected.password_files["web"] = tmp_path / "changed"


@pytest.mark.parametrize("actual", [[("id",)], [("id",), ("private",)]])
def test_column_admission_rejects_any_extra_column(actual):
    """Column-only grants cannot mask a whole-table grant of the same kind."""
    database = Mock()
    database.cursor.return_value.__enter__ = Mock(
        return_value=Mock(fetchall=lambda: actual)
    )
    database.cursor.return_value.__exit__ = Mock(return_value=False)
    if len(actual) == 1:
        admit_columns(database, {}, {"table": {"SELECT": {"id"}}})
    else:
        with pytest.raises(ConfigError, match="column grants"):
            admit_columns(database, {}, {"table": {"SELECT": {"id"}}})


def test_mail_dispatch_reads_tokens_only_through_the_claimed_token_definer():
    """No login but the token owners reads link-token ciphertext (#389 L1).

    Mail dispatch holds the token private key, so it gets one claimed
    message's token through the definer, never the ciphertext columns.
    """
    from parishkit.stewardship.runtime_grants import (
        ADDRESS_RETRY_OPEN_FUNCTION,
        ADDRESS_RETRY_TOKEN_FUNCTION,
        DEBUG_OFF_FUNCTION,
        DISPATCH_TOKEN_FUNCTION,
        runtime_functions,
    )

    tables, columns = runtime_grants(ServiceRole.MAIL_DISPATCH)
    assert "stewardship_family_token" not in tables
    assert "stewardship_rehearsal_credential" not in tables
    assert "ciphertext" not in columns["stewardship_family_token"]["SELECT"]
    assert "stewardship_rehearsal_credential" not in columns
    # The address follow-up (#806) reads its token through its own claimed
    # definer too, and opens itself through another. Like every runtime
    # login, it reads whether the debug-off switch is set (#530).
    tokens = {DISPATCH_TOKEN_FUNCTION, ADDRESS_RETRY_TOKEN_FUNCTION}
    assert runtime_functions(ServiceRole.MAIL_DISPATCH) == tokens | {
        ADDRESS_RETRY_OPEN_FUNCTION,
        DEBUG_OFF_FUNCTION,
    }
    for _, _, role, target in database_identities():
        if role is not ServiceRole.MAIL_DISPATCH:
            assert not tokens & runtime_functions(role, target=target)


def test_mail_dispatch_reads_only_which_sender_is_halted():
    """Clear the halt (ADM-13 PR 4a, #530): mail dispatch reads the status
    records' service, sender state and report time to see a halt the second
    consumer holds with no marker. The notice of a failed update (#3590) also
    reads which start reported it and until when, and neither reads more."""
    _, columns = runtime_grants(ServiceRole.MAIL_DISPATCH)
    assert columns["stewardship_service_status"]["SELECT"] == {
        "id",
        "service",
        "sender_state",
        "reported_at",
        "started_at",
        "sender_until",
    }


def test_the_worker_reads_only_whether_family_mail_is_halted():
    """The alert about Family mail (#3866) reads which mail sender reports
    itself halted, and when a follow-up halted it: no sealed code or link and
    no address. The scheduler reads neither."""
    retry = "stewardship_outbox_address_retry"
    tables, columns = runtime_grants(ServiceRole.WORKER)
    assert retry not in tables
    assert columns[retry] == {"SELECT": {"reason", "finished_at"}}
    assert columns["stewardship_service_status"]["SELECT"] == {
        "id",
        "service",
        "sender_state",
        "reported_at",
    }
    # The email's page says why a follow-up ended (#4136), and Stop this send
    # counts those still going on (#4139).
    tables, columns = runtime_grants(ServiceRole.WEB)
    assert retry not in tables
    assert columns[retry] == {"SELECT": {"message_id", "created_at", "reason", "state"}}
    tables, columns = runtime_grants(ServiceRole.SCHEDULER)
    assert retry not in tables and retry not in columns
    assert "SELECT" not in tables["stewardship_service_status"]
    assert "sender_state" not in columns["stewardship_service_status"]["SELECT"]


def test_mail_dispatch_records_update_notices_and_the_worker_reads_when():
    """(#3590) No login may delete one or change more than its state, only the
    worker's check on updates reads them beside, and no other login holds any
    grant. Nothing lets mail dispatch queue, plan or address a message."""
    table = "stewardship_update_notice"
    for _, _, role, target in database_identities():
        if role is ServiceRole.MIGRATION:
            continue
        tables, columns = runtime_grants(role, target=target)
        mail, worker = role is ServiceRole.MAIL_DISPATCH, role is ServiceRole.WORKER
        assert tables.get(table, set()) == ({"SELECT", "INSERT"} if mail else set())
        assert {key: set(value) for key, value in columns.get(table, {}).items()} == (
            {"UPDATE": {"state"}}
            if mail
            else {"SELECT": {"created_at", "state", "state_at"}}
            if worker
            else {}
        )
    tables, columns = runtime_grants(ServiceRole.MAIL_DISPATCH)
    for other in (
        "stewardship_ops_incident",
        "stewardship_ops_notice",
        "stewardship_ops_cohort",
        "stewardship_ops_recipient",
        "stewardship_outbox_message",
        "stewardship_task_run",
    ):
        assert "INSERT" not in tables.get(other, set())
        assert "INSERT" not in columns.get(other, {})


def test_web_records_and_the_worker_reads_large_change_acceptances():
    """Accept a large ParishSoft change once (ADM-13 PR 5, #530): web
    inserts and reads acceptances (System health's button, PR 5b), the
    worker reads the live one when a full refresh's drop check fails, no
    login may update or delete one, and no other login holds any grant on
    it."""
    from parishkit.stewardship.runtime_grants import CLOSURE_TABLES

    table = "stewardship_source_drop_acceptance"
    for _, _, role, target in database_identities():
        if role is ServiceRole.MIGRATION:
            continue
        grants, columns = runtime_grants(role, target=target)
        expected = {
            ServiceRole.WEB: {"SELECT", "INSERT"},
            ServiceRole.WORKER: {"SELECT"},
        }.get(role, set())
        assert grants.get(table, set()) == expected, role
        assert table not in columns, role
    # It follows the users swap, so its grants wait for its migration.
    assert CLOSURE_TABLES[table] == ("stewardship_source", "0008_drop_acceptance")


def test_only_web_records_a_reported_bounce():
    """A bounce report (#806 slice 4) is written only through its definer.

    Web executes it and keeps only SELECT on the refusal table, so it cannot
    insert a refusal of either kind directly; no other login executes it.
    The definer follows the users swap, so its grant waits for its migration.
    """
    from parishkit.stewardship.runtime_grants import (
        BOUNCE_REPORT_FUNCTION,
        CLOSURE_FUNCTIONS,
        runtime_functions,
    )

    for _, _, role, target in database_identities():
        if role is ServiceRole.MIGRATION:
            continue
        granted = BOUNCE_REPORT_FUNCTION in runtime_functions(role, target=target)
        assert granted == (role is ServiceRole.WEB), role
    tables, _ = runtime_grants(ServiceRole.WEB)
    assert tables["stewardship_recipient_refusal"] == {"SELECT"}
    assert CLOSURE_FUNCTIONS[BOUNCE_REPORT_FUNCTION] == (
        "stewardship_jobs",
        "0030_bounce_report",
    )


def test_web_reads_only_which_task_and_claim_an_attempt_ran():
    """Accepting a change once acknowledges its refusal's critical problem
    (#530), whose log entry names the refused task, and a refresh's
    Background task counts its attempts as its allowance does (#2916): web
    may read only an attempt's id, task and claim fence, never its
    manifest, configuration or credential fingerprint, and still writes
    none."""
    tables, columns = runtime_grants(ServiceRole.WEB)
    table = "stewardship_source_refresh_attempt"
    assert table not in tables
    assert columns[table] == {"SELECT": {"id", "task_id", "task_fence"}}
    # It already acknowledges critical problems from the banner.
    assert tables["stewardship_critical_event_ack"] == {"SELECT", "INSERT"}
    assert "SELECT" in tables["stewardship_operational_log"]


def test_the_worker_records_and_web_reads_example_families():
    """A refused large change's example Families (ADM-13 PR 5c, #530): the
    worker records them with the refusal and its hourly maintenance deletes
    them; web reads them for System health's preview. No login may update
    one, and no other login holds any grant on them."""
    from parishkit.stewardship.runtime_grants import CLOSURE_TABLES

    table = "stewardship_source_drop_example"
    for _, _, role, target in database_identities():
        if role is ServiceRole.MIGRATION:
            continue
        grants, columns = runtime_grants(role, target=target)
        expected = {
            ServiceRole.WEB: {"SELECT"},
            ServiceRole.WORKER: {"SELECT", "INSERT", "DELETE"},
        }.get(role, set())
        assert grants.get(table, set()) == expected, role
        assert table not in columns, role
    # It follows the users swap, so its grants wait for its migration.
    assert CLOSURE_TABLES[table] == ("stewardship_source", "0009_drop_examples")


def test_publication_plans_have_one_writer_each():
    """Publication plans (#528, DAT-09.01): the worker writes plans, their
    entities and fields and each attempt's outcome, and reads the
    confirmation; web reads everything and writes only the confirmation; no
    other login holds any grant on them. Only the worker runs the audit
    answer, and every table waits for its migration (users swap closure)."""
    from parishkit.stewardship.runtime_grants import (
        CLOSURE_FUNCTIONS,
        CLOSURE_TABLES,
        PUBLICATION_AUDITED_FUNCTION,
        PUBLICATION_TABLES,
        runtime_functions,
    )

    key = ("stewardship_responses", "0004_publication_plans")
    confirmation = "stewardship_publication_confirmation"
    for _, _, role, target in database_identities():
        if role is ServiceRole.MIGRATION:
            continue
        grants, columns = runtime_grants(role, target=target)
        for table in PUBLICATION_TABLES:
            if role is ServiceRole.WORKER:
                expected = {"SELECT"} if table == confirmation else {"SELECT", "INSERT"}
            elif role is ServiceRole.WEB:
                expected = {"SELECT", "INSERT"} if table == confirmation else {"SELECT"}
            else:
                expected = set()
            assert grants.get(table, set()) == expected, (role, table)
            assert table not in columns, (role, table)
            assert CLOSURE_TABLES[table] == key
        audited = PUBLICATION_AUDITED_FUNCTION in runtime_functions(role, target=target)
        assert audited is (role is ServiceRole.WORKER), role
    assert CLOSURE_FUNCTIONS[PUBLICATION_AUDITED_FUNCTION] == key


@pytest.mark.parametrize(
    ("role", "expected"),
    [
        (ServiceRole.WORKER, {"SELECT", "INSERT"}),
        (ServiceRole.SCHEDULER, {"SELECT"}),
        (ServiceRole.MAIL_DISPATCH, {"SELECT"}),
    ],
)
def test_the_logins_that_plan_read_the_schedule_selections(role, expected):
    """A stopped reminder's own time (#2563) is read from the schedule
    selections; only the worker, which completes setup, also inserts them."""
    tables, columns = runtime_grants(role)
    assert tables["stewardship_schedule_selection"] == expected
    assert "stewardship_schedule_selection" not in columns
