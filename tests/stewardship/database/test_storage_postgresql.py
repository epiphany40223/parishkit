"""PostgreSQL constraints, sessions, rollback, and concurrent writers."""

import re
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta, timezone
from threading import Barrier
from uuid import UUID, uuid4

import pytest
from django.apps import apps
from django.contrib.sessions.backends.db import SessionStore
from django.contrib.sessions.models import Session
from django.core import serializers
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.db import (
    IntegrityError,
    connection,
    connections,
    transaction,
)
from django.db.models import F
from django.db.models.deletion import ProtectedError
from django.test.utils import CaptureQueriesContext

from parishkit.stewardship.accounts.models import PortalSession
from parishkit.stewardship.audit.models import AuditEvent
from parishkit.stewardship.observability import correlation, current_correlation
from parishkit.stewardship.storage import (
    ImmutableRecord,
    MutableRecord,
    StaleRecordError,
    StorageInvariantError,
    mutate_record,
)

from .auth_builders import unguarded


@pytest.fixture
def portal_session(db):
    """Each test owns independent session rows with only synthetic identities."""
    store = SessionStore()
    store["principal_id"] = str(uuid4())
    store.save()
    instant = datetime(2026, 9, 8, 12, tzinfo=UTC)
    # Storage semantics, not Admin admission: the principal is synthetic.
    with unguarded():
        return PortalSession.objects.create(
            session_id=store.session_key,
            principal_id=uuid4(),
            authenticated_at=instant,
            last_activity_at=instant,
            expires_at=instant + timedelta(hours=1),
        )


def test_durable_sessions_and_safe_audit_references(portal_session):
    """New DB connections retain session data; audits keep no credential key."""
    identifier = portal_session.pk
    event = AuditEvent.objects.create(
        event_type="portal_session_created", subject_id=identifier
    )
    assert isinstance(identifier, UUID)
    assert SessionStore(session_key=portal_session.session_id).load()["principal_id"]
    assert event.created_at.utcoffset() == timedelta(0)
    assert event.correlation_id
    with pytest.raises(ProtectedError):
        Session.objects.get(pk=portal_session.session_id).delete()
    portal_session.delete()
    Session.objects.get(pk=portal_session.session_id).delete()
    event.refresh_from_db()
    assert event.subject_id == identifier
    assert {field.name for field in event._meta.fields} == {
        "id",
        "created_at",
        "actor_id",
        "correlation_id",
        "event_type",
        "subject_id",
        "ownership_scope",
        "parish",
        "campaign_reference",
    }


def test_timezone_roundtrip_and_naive_bulk_denial(portal_session):
    """SQL persists the instant, and the custom field also guards queryset writes."""
    offset = timezone(timedelta(hours=-4))
    aware = datetime(2026, 9, 8, 8, 15, tzinfo=offset)
    PortalSession.objects.filter(pk=portal_session.pk).update(
        last_activity_at=aware, version=F("version") + 1
    )
    portal_session.refresh_from_db()
    assert portal_session.last_activity_at == datetime(2026, 9, 8, 12, 15, tzinfo=UTC)
    with pytest.raises(ValidationError):
        PortalSession.objects.filter(pk=portal_session.pk).update(
            last_activity_at=aware.replace(tzinfo=None)
        )


@pytest.mark.parametrize(
    "field,value",
    [
        ("version", 0),
        ("expires_at", datetime(2026, 9, 8, 12, tzinfo=UTC)),
        ("last_activity_at", datetime(2026, 1, 1, tzinfo=UTC)),
    ],
)
def test_session_constraints_cannot_be_bypassed_by_update(portal_session, field, value):
    """Database checks apply even when model validation is skipped."""
    with pytest.raises(IntegrityError), transaction.atomic():
        PortalSession.objects.filter(pk=portal_session.pk).update(
            **{"version": F("version") + 1, field: value}
        )


@pytest.mark.parametrize(
    "field,value",
    [
        ("last_activity_at", datetime(2026, 9, 8, 13, tzinfo=UTC)),
        ("revoked_at", datetime(2026, 9, 8, 11, tzinfo=UTC)),
    ],
)
def test_remaining_chronology_checks_at_database(portal_session, field, value):
    """Activity cannot reach expiry and revocation cannot precede login."""
    with pytest.raises(IntegrityError), transaction.atomic():
        PortalSession.objects.filter(pk=portal_session.pk).update(
            **{field: value, "version": F("version") + 1}
        )


def test_queryset_update_requires_version_advance(portal_session):
    """Ordinary updates cannot leave an optimistic token silently valid."""
    with pytest.raises(IntegrityError, match="advance"), transaction.atomic():
        PortalSession.objects.filter(pk=portal_session.pk).update(
            last_activity_at=portal_session.last_activity_at + timedelta(minutes=1)
        )
    previous = portal_session.updated_at
    PortalSession.objects.filter(pk=portal_session.pk).update(version=F("version") + 1)
    portal_session.refresh_from_db()
    assert portal_session.updated_at > previous
    with pytest.raises(StaleRecordError):
        mutate_record(
            PortalSession,
            portal_session.pk,
            expected_version=1,
            actor_id=None,
            correlation_id=uuid4(),
            change=lambda record: None,
        )


@pytest.mark.parametrize(
    "column,value", [("id", uuid4()), ("created_at", datetime(2020, 1, 1, tzinfo=UTC))]
)
def test_mutable_identity_guard_at_database(portal_session, column, value):
    """Identity preservation applies to raw SQL as well as the service."""
    with pytest.raises(IntegrityError, match="immutable"), transaction.atomic():
        PortalSession.objects.filter(pk=portal_session.pk).update(
            **{column: value, "version": F("version") + 1}
        )


def test_mutation_does_not_prequery_database_checks(portal_session):
    """Lock only long enough for field/FK validation and the guarded UPDATE."""
    with CaptureQueriesContext(connection) as captured:
        result = mutate_record(
            PortalSession,
            portal_session.pk,
            expected_version=1,
            actor_id=None,
            correlation_id=uuid4(),
            change=lambda record: None,
        )
    # Locked read, ForeignKey field validation, then refreshed server write time.
    assert len([query for query in captured if query["sql"].startswith("SELECT")]) == 3
    portal_session.refresh_from_db()
    assert result.updated_at == portal_session.updated_at


def test_django_deserialization_accepts_aware_timestamps(portal_session):
    """The field supports real Django JSON serialization, not only hand parsing."""
    payload = serializers.serialize("json", [portal_session])
    restored = next(serializers.deserialize("json", payload)).object
    assert restored.authenticated_at == portal_session.authenticated_at


def test_standard_session_sweep_requires_ordered_metadata_cleanup(portal_session):
    """Make ARC-04's cleanup prerequisite executable before login is enabled."""
    Session.objects.filter(pk=portal_session.session_id).update(
        expire_date=datetime(2000, 1, 1, tzinfo=UTC)
    )
    with pytest.raises(ProtectedError):
        call_command("clearsessions")
    assert Session.objects.filter(pk=portal_session.session_id).exists()
    portal_session.delete()
    call_command("clearsessions")
    assert not Session.objects.filter(pk=portal_session.session_id).exists()


def test_mutation_rollback_and_stale_version(portal_session):
    """An exception restores dependent writes as well as the mutable record."""

    def reject(record):
        """Simulate a domain check failing after a dependent audit insert."""
        AuditEvent.objects.create(event_type="rolled_back", subject_id=record.pk)
        raise ValidationError("Rejected")

    with pytest.raises(ValidationError, match="Rejected"):
        mutate_record(
            PortalSession,
            portal_session.pk,
            expected_version=1,
            actor_id=None,
            correlation_id=uuid4(),
            change=reject,
        )
    assert AuditEvent.objects.count() == 0
    actor, correlation = uuid4(), uuid4()
    changed = mutate_record(
        PortalSession,
        portal_session.pk,
        expected_version=1,
        actor_id=actor,
        correlation_id=correlation,
        change=lambda record: None,
    )
    assert changed.version == 2
    assert changed.actor_id == actor
    assert changed.correlation_id == correlation
    with pytest.raises(StaleRecordError):
        mutate_record(
            PortalSession,
            portal_session.pk,
            expected_version=1,
            actor_id=actor,
            correlation_id=correlation,
            change=lambda record: None,
        )


@pytest.mark.parametrize(
    "field,value", [("id", uuid4()), ("created_at", datetime(2020, 1, 1, tzinfo=UTC))]
)
def test_mutation_preserves_identity_and_creation(portal_session, field, value):
    """Callbacks cannot swap the row being locked or rewrite creation history."""
    with pytest.raises(StorageInvariantError, match="immutable"):
        mutate_record(
            PortalSession,
            portal_session.pk,
            expected_version=1,
            actor_id=None,
            correlation_id=uuid4(),
            change=lambda record: setattr(record, field, value),
        )


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE stewardship_audit_event SET event_type = 'changed' WHERE id = %s",
        "DELETE FROM stewardship_audit_event WHERE id = %s",
    ],
)
def test_audit_database_trigger_blocks_raw_sql(db, statement):
    """Using a cursor cannot bypass append-only ORM guards."""
    event = AuditEvent.objects.create(event_type="audit_created")
    with (
        pytest.raises(IntegrityError, match="append-only"),
        transaction.atomic(),
        connection.cursor() as cursor,
    ):
        cursor.execute(statement, [event.pk])
    event.refresh_from_db()
    assert event.event_type == "audit_created"


def test_explicit_existing_uuid_never_overwrites_audit(db):
    """Django's insert-or-update save behavior cannot replace historical rows."""
    event = AuditEvent.objects.create(event_type="original")
    with pytest.raises(IntegrityError), transaction.atomic():
        AuditEvent(id=event.pk, event_type="replacement").save()
    event.refresh_from_db()
    assert event.event_type == "original"


def test_duplicate_session_metadata_is_rejected(portal_session):
    """There is only one attribution record per Django session."""
    with (
        unguarded(),
        pytest.raises(IntegrityError),
        transaction.atomic(),
    ):
        PortalSession.objects.create(
            session_id=portal_session.session_id,
            principal_id=uuid4(),
            authenticated_at=portal_session.authenticated_at,
            last_activity_at=portal_session.last_activity_at,
            expires_at=portal_session.expires_at,
        )


@pytest.mark.parametrize(
    "event_type", ["", "Private User", "https://private.invalid/", "bad\n"]
)
def test_audit_identifier_constraint(db, event_type):
    """The event discriminator is an identifier, not a free-form log message."""
    with pytest.raises(IntegrityError), transaction.atomic():
        AuditEvent.objects.create(event_type=event_type)


@pytest.mark.django_db(transaction=True)
def test_new_connection_retains_session_and_audit(portal_session):
    """Closing every connection models a process losing all local ORM state."""
    identifier, key = portal_session.pk, portal_session.session_id
    event_id = AuditEvent.objects.create(
        event_type="session_persisted", subject_id=identifier
    ).pk
    connection.close()
    assert PortalSession.objects.get(pk=identifier).session_id == key
    assert SessionStore(session_key=key).load()["principal_id"]
    assert AuditEvent.objects.get(pk=event_id).subject_id == identifier


@pytest.mark.django_db(transaction=True)
def test_concurrent_mutations_have_one_winner(portal_session):
    """Independent PostgreSQL connections serialize the row and detect staleness."""
    barrier = Barrier(2, timeout=10)
    identifier = portal_session.pk

    def write():
        """Give each thread its own connection and always close it afterward."""
        try:
            barrier.wait()
            mutate_record(
                PortalSession,
                identifier,
                expected_version=1,
                actor_id=None,
                correlation_id=uuid4(),
                change=lambda record: None,
            )
            return "written"
        except StaleRecordError:
            return "stale"
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda unused: write(), range(2)))
    assert sorted(results) == ["stale", "written"]
    portal_session.refresh_from_db()
    assert portal_session.version == 2


def test_all_concrete_mutable_records_have_enabled_guard(db):
    """New model subclasses cannot silently omit the migration-side contract."""
    models = [model for model in apps.get_models() if issubclass(model, MutableRecord)]
    response_contracts = {
        "stewardship_family_form_baseline": (
            "stewardship_family_baseline_guard",
            "stewardship_family_baseline_guard_v1",
        ),
        "stewardship_proposed_change": (
            "stewardship_proposed_change_guard",
            "stewardship_response_derived_guard_v1",
        ),
        "stewardship_additional_information": (
            "stewardship_additional_information_guard",
            "stewardship_response_derived_guard_v1",
        ),
        "stewardship_ministry_request": (
            "stewardship_ministry_request_guard",
            "stewardship_ministry_request_guard_v1",
        ),
        # An imported campaign archive (#1018): only pending to active and
        # active to removed, with its own full-row comparison.
        "stewardship_campaign_archive": (
            "stewardship_campaign_archive_guard",
            "stewardship_campaign_archive_guard_v1",
        ),
    }
    assert models
    with connection.cursor() as cursor:
        for model in models:
            table = model._meta.db_table
            preparations = {
                "stewardship_daily_digest_preparation": "daily_digest",
                "stewardship_weekly_digest_preparation": "weekly_digest",
                # A report email send's preparation (#1786, frozen file 0156).
                "stewardship_report_email_preparation": "report_email",
            }
            if table in preparations:
                # This domain's single INSERT/UPDATE/DELETE guard compares an
                # immutable identity tuple instead of generated per-field SQL.
                kind = preparations[table]
                cursor.execute(
                    "SELECT p.proname,t.tgtype,pg_get_functiondef(p.oid) "
                    "FROM pg_trigger t JOIN pg_proc p ON p.oid=t.tgfoid "
                    "WHERE t.tgrelid=%s::regclass "
                    "AND t.tgname=%s "
                    "AND t.tgenabled='O' AND NOT t.tgisinternal",
                    [table, f"{kind}_preparation_write"],
                )
                row = cursor.fetchone()
                assert row and row[:2] == (
                    f"stewardship_{kind}_preparation_guard_v1",
                    31,
                )
                compact = "".join(row[2].split())
                pair = re.search(
                    r"ROW\((NEW\.[^)]+)\)ISDISTINCTFROMROW\((OLD\.[^)]+)\)", compact
                )
                assert pair is not None
                new = [value.removeprefix("NEW.") for value in pair[1].split(",")]
                old = [value.removeprefix("OLD.") for value in pair[2].split(",")]
                assert new == old
                assert set(new) == {
                    "id",
                    "created_at",
                    "campaign_id",
                    "definition_id",
                    "revision_id",
                    "campaign_configuration_id",
                    "task_id",
                    "mode",
                    "rehearsal_epoch_id",
                }
                assert set(model.immutable_fields) <= set(new)
                assert not model.write_once_fields
                assert "NEW.version<>OLD.version+1" in compact
                assert "NEW.updated_at:=statement_timestamp()" in compact
                assert "IFTG_OP='DELETE'THENRAISEEXCEPTION" in compact
                continue
            if table == "stewardship_outbox_address_retry":
                # An address follow-up (#806): one INSERT/UPDATE/DELETE guard
                # compares every column outside a "mutable" name list.
                cursor.execute(
                    "SELECT p.proname,t.tgtype,pg_get_functiondef(p.oid) "
                    "FROM pg_trigger t JOIN pg_proc p ON p.oid=t.tgfoid "
                    "WHERE t.tgrelid=%s::regclass "
                    "AND t.tgname='stewardship_address_retry_guard' "
                    "AND t.tgenabled='O' AND NOT t.tgisinternal",
                    [table],
                )
                row = cursor.fetchone()
                assert row and row[:2] == ("stewardship_address_retry_guard_v1", 31)
                compact = "".join(row[2].split())
                assert "to_jsonb(NEW)-mutable" in compact
                assert "to_jsonb(OLD)-mutable" in compact
                assert "NEW.versionISDISTINCTFROMOLD.version+1" in compact
                assert "IFTG_OP='DELETE'THENRAISEEXCEPTION" in compact
                # No identity column may be named among the mutable ones.
                names = re.search(r"mutabletext\[\]:=ARRAY\[([^\]]*)\]", compact)
                assert names is not None
                mutable = {name.strip("'") for name in names[1].split(",")}
                for name in model.immutable_fields + model.write_once_fields:
                    assert model._meta.get_field(name).column not in mutable
                continue
            if table in response_contracts:
                trigger, function = response_contracts[table]
                cursor.execute(
                    "SELECT p.proname,t.tgtype,pg_get_functiondef(p.oid) "
                    "FROM pg_trigger t JOIN pg_proc p ON p.oid=t.tgfoid "
                    "WHERE t.tgrelid=%s::regclass AND t.tgname=%s "
                    "AND t.tgenabled='O' AND NOT t.tgisinternal",
                    [table, trigger],
                )
                row = cursor.fetchone()
                assert row is not None and row[:2] == (function, 31), table
                compact = "".join(row[2].split())
                assert "NEW.version<>OLD.version+1" in compact
                assert "to_jsonb(NEW)" in compact and "to_jsonb(OLD)" in compact
                assert "ISDISTINCTFROM" in compact and "RAISEEXCEPTION" in compact
                # Full-row comparisons exclude only editable columns. Every
                # inherited/model identity must remain inside that comparison.
                exclusions = re.findall(
                    r"to_jsonb\(NEW\)\s*-\s*ARRAY\[([^]]*)\]", row[2]
                )
                assert exclusions, table
                for name in model.immutable_fields + model.write_once_fields:
                    column = model._meta.get_field(name).column
                    assert all(f"'{column}'" not in values for values in exclusions)
                continue
            cursor.execute(
                "SELECT p.proname, t.tgtype, pg_get_functiondef(p.oid) "
                "FROM pg_trigger t "
                "JOIN pg_proc p ON p.oid = t.tgfoid "
                "WHERE t.tgrelid = %s::regclass AND t.tgname = %s "
                "AND t.tgenabled = 'O' AND NOT t.tgisinternal",
                [table, f"{table}_mutable_guard_v1"],
            )
            # BEFORE UPDATE FOR EACH ROW; statement triggers do not protect rows.
            row = cursor.fetchone()
            assert row is not None, table
            assert row[:2] == (f"{table}_mutable_v1", 19), table
            definition = row[2]
            for name in model.immutable_fields:
                column = model._meta.get_field(name).column
                assert f'NEW."{column}" IS DISTINCT FROM OLD."{column}"' in definition
            for name in model.write_once_fields:
                column = model._meta.get_field(name).column
                assert (
                    f'(OLD."{column}" IS NOT NULL AND NEW."{column}" '
                    f'IS DISTINCT FROM OLD."{column}")'
                ) in definition
            assert "NEW.version IS DISTINCT FROM OLD.version + 1" in definition


def test_all_concrete_immutable_records_have_enabled_guard(db):
    """Inherited ORM protection must always have its SQL counterpart."""
    # Append-only records whose own retention may delete them; none now.
    retention_exceptions = {}
    # Shared guards must still prove their actual enabled row-level contracts;
    # nonstandard names are not exceptions to SQL immutability.
    shared_immutable_guards = {
        # An imported campaign archive's rows (#1018) share one guard.
        **{
            f"stewardship_campaign_archive_{child}": (
                f"stewardship_campaign_archive_{child}_guard",
                "stewardship_campaign_archive_child_guard_v1",
            )
            for child in ("day", "band", "family")
        },
        # A census change's resolution history (#528): its guard admits
        # INSERT only, under its own name.
        "stewardship_proposal_resolution": (
            "stewardship_proposal_resolution_guard",
            "stewardship_proposal_resolution_guard_v1",
        ),
        # An Automatic change's review history (#528, ADM-09): INSERT only,
        # under its own name.
        "stewardship_proposal_review": (
            "stewardship_proposal_review_guard",
            "stewardship_proposal_review_guard_v1",
        ),
        # A census change the parish added and its later step (#1710):
        # INSERT only, each under its own name.
        **{
            table: (f"{table}_guard", f"{table}_guard_v1")
            for table in (
                "stewardship_census_addition",
                "stewardship_census_addition_resolution",
            )
        },
        # A Campaign setup step kept as is (#1404): INSERT only, under its
        # own name.
        "stewardship_campaign_setup_review": (
            "stewardship_campaign_setup_review_guard",
            "stewardship_campaign_setup_review_guard_v1",
        ),
        # A refresh's check of a final or decided item (#1689): INSERT
        # only, by the promoting worker, under its own name.
        "stewardship_refresh_check": (
            "stewardship_refresh_check_guard",
            "stewardship_refresh_check_guard_v1",
        ),
        # An added Member's ParishSoft link (#1670): INSERT only, by the
        # promoting worker with its evidence, under its own name.
        "stewardship_added_member_link": (
            "stewardship_added_member_link_guard",
            "stewardship_added_member_link_guard_v1",
        ),
        # A roster tick's history (#528): INSERT only, under its own name.
        "stewardship_ministry_roster_entry": (
            "stewardship_ministry_roster_entry_guard",
            "stewardship_ministry_roster_entry_guard_v1",
        ),
        # A pledge's review history (#1686): INSERT only, under its own name.
        "stewardship_pledge_review": (
            "stewardship_pledge_review_guard",
            "stewardship_pledge_review_guard_v1",
        ),
        # A cannot-participate or cannot-attend answer's review history
        # (#1685): INSERT only, under its own name.
        "stewardship_limitation_review": (
            "stewardship_limitation_review_guard",
            "stewardship_limitation_review_guard_v1",
        ),
        # A refresh's check of a decided pledge (#1704): INSERT only, by the
        # promoting worker, under its own name.
        "stewardship_pledge_refresh_check": (
            "stewardship_pledge_refresh_check_guard",
            "stewardship_pledge_refresh_check_guard_v1",
        ),
        # A refresh's check of a To review pledge (#1747): INSERT only, by
        # the promoting worker, under its own name.
        "stewardship_pledge_open_check": (
            "stewardship_pledge_open_check_guard",
            "stewardship_pledge_open_check_guard_v1",
        ),
        # Publication plans and outcomes (#528, DAT-09.01): INSERT only,
        # each under its own name.
        **{
            f"stewardship_publication_{name}": (
                f"stewardship_publication_{name}_guard",
                f"stewardship_publication_{name}_guard_v1",
            )
            for name in ("plan", "entity", "field", "confirmation", "outcome")
        },
        "stewardship_directory_export_snapshot": (
            "directory_export_capture",
            "stewardship_directory_export_capture_v1",
        ),
        "stewardship_ministry_export_snapshot": (
            "ministry_export_capture",
            "stewardship_ministry_export_capture_v2",
        ),
        "stewardship_information_export_snapshot": (
            "information_export_capture",
            "stewardship_information_export_capture_v2",
        ),
        "stewardship_financial_export_snapshot": (
            "financial_export_capture",
            "stewardship_financial_export_capture_v1",
        ),
        "stewardship_family_test_names_export_snapshot": (
            "family_test_names_export_capture",
            "stewardship_family_test_names_export_capture_v1",
        ),
        "stewardship_timeline_export_snapshot": (
            "timeline_export_capture",
            "stewardship_timeline_export_capture_v1",
        ),
        "stewardship_comparison_export_snapshot": (
            "comparison_export_capture",
            "stewardship_comparison_export_capture_v1",
        ),
        "stewardship_participation_export_snapshot": (
            "participation_export_capture",
            "stewardship_participation_export_capture_v1",
        ),
        "stewardship_information_revision": (
            "stewardship_information_revision_guard",
            "stewardship_information_revision_guard_v1",
        ),
        "stewardship_ministry_revision": (
            "stewardship_ministry_revision_guard",
            "stewardship_ministry_revision_guard_v1",
        ),
        "stewardship_delivery_control": (
            "delivery_control_guard",
            "stewardship_delivery_control_guard_v1",
        ),
        "stewardship_delivery_message_resolution": (
            "delivery_message_resolution_guard",
            "stewardship_delivery_message_resolution_guard_v1",
        ),
        # A Family send stop (#531): INSERT only, under its own guard.
        "stewardship_family_send_stop": (
            "family_send_stop_guard",
            "stewardship_family_send_stop_guard_v1",
        ),
        "stewardship_production_withdrawal": (
            "production_withdrawal_guard",
            "stewardship_production_withdrawal_guard_v1",
        ),
        "stewardship_production_confirmation": (
            "production_confirmation_guard",
            "stewardship_production_confirmation_guard_v1",
        ),
        **{
            table: (
                "production_tokens_intake",
                "stewardship_production_tokens_intake_v1",
            )
            for table in (
                "stewardship_production_tokens",
                "stewardship_production_token_cancel",
            )
        },
        **{
            "stewardship_ops_slack_" + name: (
                "stewardship_ops_slack_" + name + "_write",
                "stewardship_ops_slack_write_v1",
            )
            for name in ("attempt", "result")
        },
        **{
            "stewardship_weekly_digest_" + name: (
                "weekly_" + name + "_immutable",
                "stewardship_weekly_immutable_v1",
            )
            for name in ("snapshot", "recipient")
        },
        **{
            "stewardship_daily_digest_" + name: (
                "daily_digest_immutable",
                "stewardship_daily_digest_immutable_v1",
            )
            for name in ("snapshot", "ready", "recipient")
        },
        **{
            "stewardship_fact_verification_" + name: (
                "verification_" + name + "_immutable",
                "stewardship_export_immutable_v1",
            )
            for name in ("request", "result")
        },
        **{
            "stewardship_exact_export_" + name: (
                "exact_immutable",
                "stewardship_export_immutable_v1",
            )
            for name in ("request", "cancel", "resolution")
        },
        "stewardship_fact_build_receipt": (
            "fact_build_receipt_guard",
            "stewardship_fact_build_receipt_guard_v1",
        ),
        "stewardship_delivery_resolution": (
            "delivery_resolution_immutable",
            "stewardship_recipient_immutable_v1",
        ),
        "stewardship_family_mail_preparation": (
            "family_mail_ticket_guard",
            "stewardship_family_mail_ticket_v1",
        ),
        "stewardship_weekly_manual_request": (
            "weekly_manual_guard",
            "stewardship_weekly_manual_guard_v1",
        ),
        # A report email's Send now (#1786): its guard admits the web's
        # insert and refuses every change, as the weekly request's does.
        "stewardship_report_email_manual_request": (
            "report_email_manual_guard",
            "stewardship_report_email_manual_guard_v1",
        ),
        **{
            "stewardship_report_email_" + name: (
                "report_email_immutable",
                "stewardship_report_email_immutable_v1",
            )
            for name in ("snapshot", "recipient")
        },
        # An Administrator's coverage decision on a report email (#1872):
        # immutable as the resolution journal it extends is.
        "stewardship_report_email_coverage_decision": (
            "report_email_coverage_decision_immutable",
            "stewardship_recipient_immutable_v1",
        ),
        # One Administrator's Email Ministry leaders Apply (#1592): its
        # guard admits the web's reviewed insert and refuses every change.
        "stewardship_leader_email_request": (
            "stewardship_leader_email_request_guard",
            "stewardship_leader_email_request_guard_v1",
        ),
        **{
            "stewardship_recipient_" + name: (
                "recipient_immutable",
                "stewardship_recipient_immutable_v1",
            )
            for name in ("refusal", "resolution")
        },
        **{
            "stewardship_export_" + name: (
                "export_immutable",
                "stewardship_export_immutable_v1",
            )
            for name in (
                "request",
                "attempt",
                "publication",
                "cancellation",
                "download_grant",
                "download_use",
                "cleanup",
                "discard",
            )
        },
        "stewardship_recovery_replacement": (
            "recovery_replacement_immutable",
            "stewardship_daily_digest_immutable_v1",
        ),
    }
    # Review, follow-up and ParishSoft plan records (#3151 slice 2): only the
    # go-live cleanup deletes one, through its checkpoint effect, and every
    # other DELETE gets the guard's own refusal. By table: its category and
    # that refusal.
    review_retention_contracts = {
        "stewardship_proposal_review": (
            "proposal_reviews",
            "Census change reviews are immutable",
        ),
        "stewardship_proposal_resolution": (
            "proposal_resolutions",
            "Census change resolutions are immutable",
        ),
        "stewardship_added_member_link": (
            "added_member_links",
            "Added Member links are immutable",
        ),
        "stewardship_refresh_check": ("refresh_checks", "Refresh checks are immutable"),
        "stewardship_census_addition": (
            "census_additions",
            "Census additions are immutable",
        ),
        "stewardship_census_addition_resolution": (
            "census_addition_resolutions",
            "Census addition resolutions are immutable",
        ),
        "stewardship_ministry_revision": (
            "ministry_revisions",
            "Ministry follow-up history is immutable",
        ),
        "stewardship_ministry_roster_entry": (
            "ministry_roster_entries",
            "Roster entry history is immutable",
        ),
        "stewardship_pledge_review": ("pledge_reviews", "Pledge reviews are immutable"),
        "stewardship_pledge_refresh_check": (
            "pledge_refresh_checks",
            "Pledge refresh checks are immutable",
        ),
        "stewardship_pledge_open_check": (
            "pledge_open_checks",
            "Pledge open checks are immutable",
        ),
        "stewardship_limitation_review": (
            "limitation_reviews",
            "Limitation reviews are immutable",
        ),
        "stewardship_information_revision": (
            "information_revisions",
            "Staff follow-up history is immutable",
        ),
        "stewardship_publication_plan": (
            "publication_plans",
            "Publication plans are immutable",
        ),
        "stewardship_publication_entity": (
            "publication_entities",
            "Publication plan entities are immutable",
        ),
        "stewardship_publication_field": (
            "publication_fields",
            "Publication plan fields are immutable",
        ),
    }
    # A Testing export's records (#3151 slice 4) go with their request at
    # go-live, and only then: each guard has that one escape.
    export_guards = {
        "stewardship_export_immutable_v1",
        "stewardship_information_export_capture_v2",
        "stewardship_directory_export_capture_v1",
        "stewardship_financial_export_capture_v1",
        "stewardship_timeline_export_capture_v1",
        "stewardship_participation_export_capture_v1",
    }
    cleanup_retention_contracts = {
        "stewardship_outbox_render": "outbox_renders",
        "stewardship_outbox_event": "outbox_events",
        "stewardship_occurrence_transition": "occurrence_events",
        "stewardship_schedule_fulfillment": "schedule_fulfillments",
    }
    # Time-bounded retention: the slot decision record (#632) is append-only
    # except that the specified temporary retention housekeeping deletes a
    # decision eight days after its due time (operations spec, "Temporary
    # retention and housekeeping"); nothing reads one further back. Its guard
    # must refuse every UPDATE and any younger DELETE, so prove the exact
    # single escape rather than exempting the table.
    from parishkit.stewardship.source.refresh_models import (
        SLOT_DECISION_RETENTION_DAYS,
    )

    time_retention_contracts = {
        # An imported campaign archive's rows (#1018) go only with a pending
        # preview (housekeeping) or a removed import, locking the archive so
        # a racing Apply cannot strip an active one; nothing else.
        **dict.fromkeys(
            (
                "stewardship_campaign_archive_day",
                "stewardship_campaign_archive_band",
                "stewardship_campaign_archive_family",
            ),
            "BEGINIFTG_OP='DELETE'ANDEXISTS(SELECT1FROMpublic.stewardship_campaign_archivea"
            "WHEREa.id=OLD.archive_idANDa.stateIN('pending','removed')FORSHARE)"
            "THENRETURNOLD;"
            "ENDIF;RAISEEXCEPTION",
        ),
        "stewardship_source_slot_decision": (
            "BEGINIFTG_OP='DELETE'ANDOLD.due_at<statement_timestamp()"
            f"-interval'{SLOT_DECISION_RETENTION_DAYS}days'THENRETURNOLD;ENDIF;"
            "RAISEEXCEPTION'Historicalrecordsareappend-only'"
        ),
        # Task event retention (#386, admin-automation spec): only
        # stewardship_task_event_prune_v1 deletes, as the schema owner with
        # its transaction-local flag set, and only a finished run's heartbeat
        # and progress events (its age floor is the function's). Every UPDATE
        # and any other DELETE is still refused.
        "stewardship_task_event": (
            "IFTG_OP='DELETE'"
            "ANDcurrent_setting('stewardship.event_prune',true)='on'"
            "ANDpg_has_role(current_user,(SELECTnspownerFROMpg_namespace"
            "WHEREnspname='public'),'USAGE')"
            "ANDOLD.actionIN('heartbeat','progress')"
            "ANDEXISTS(SELECT1FROMpublic.stewardship_task_runr"
            "WHEREr.id=OLD.run_id"
            "ANDr.stateIN('succeeded','failed','cancelled'))THEN"
            "RETURNOLD;ENDIF;"
            "RAISEEXCEPTION'Historicalrecordsareappend-only'"
        ),
    }
    response_contracts = {
        "stewardship_submission": (
            "stewardship_submission_guard",
            "stewardship_submission_guard_v1",
            "Submission history is immutable",
        ),
        "stewardship_submission_receipt": (
            "stewardship_submission_receipt_guard",
            "stewardship_response_derived_guard_v1",
            "Receipt intent is immutable",
        ),
    }
    from parishkit.stewardship.campaigns.production_models import (
        ProductionCleanupTarget,
    )
    from parishkit.stewardship.reports.models import CampaignDailyFact
    from parishkit.stewardship.source.version_models import ENTITY_MODELS

    # Source detail is immutable during use, but the compaction owner may delete
    # retired payloads/memberships. Check its actual UPDATE/DELETE/INSERT guards,
    # rather than exempting these tables from the inventory or demanding a
    # blanket append-only trigger that would prohibit the specified retention.
    compaction_contracts = {
        ProductionCleanupTarget: (
            "stewardship_production_target_guard",
            "stewardship_production_target_guard_v1",
            "Cleanup membership requires its bounded deletion owner",
        ),
        CampaignDailyFact: (
            "fact_day_guard",
            "stewardship_fact_day_guard",
            "Fact rows are protected from compaction",
        ),
    }
    for kind, (payload, membership) in ENTITY_MODELS.items():
        compaction_contracts[payload] = (
            f"source_{kind}_payload",
            "stewardship_source_payload_guard",
            "Source deletion requires compaction ownership",
        )
        compaction_contracts[membership] = (
            f"snapshot_{kind}_membership",
            "stewardship_source_membership_guard",
            "Reconstructable snapshot membership is protected",
        )
    models = [
        model for model in apps.get_models() if issubclass(model, ImmutableRecord)
    ]
    assert models
    with connection.cursor() as cursor:
        for model in models:
            table = model._meta.db_table
            if table in response_contracts:
                trigger, function, evidence = response_contracts[table]
                cursor.execute(
                    "SELECT p.proname,t.tgtype,pg_get_functiondef(p.oid) "
                    "FROM pg_trigger t JOIN pg_proc p ON p.oid=t.tgfoid "
                    "WHERE t.tgrelid=%s::regclass AND t.tgname=%s "
                    "AND t.tgenabled='O' AND NOT t.tgisinternal",
                    [table, trigger],
                )
                row = cursor.fetchone()
                assert row is not None and row[:2] == (function, 31), table
                assert evidence in row[2] and "RAISE EXCEPTION" in row[2]
                assert "stewardship_test_response_cleanup_v1" in row[2]
                assert "TG_OP='DELETE'" in "".join(row[2].split())
                assert "TG_OP<>'INSERT'" in "".join(row[2].split())
                continue
            if model in compaction_contracts:
                trigger, function, evidence = compaction_contracts[model]
                cursor.execute(
                    "SELECT p.proname,t.tgtype,pg_get_functiondef(p.oid) "
                    "FROM pg_trigger t JOIN pg_proc p ON p.oid=t.tgfoid "
                    "WHERE t.tgrelid=%s::regclass AND t.tgname=%s "
                    "AND t.tgenabled='O' AND NOT t.tgisinternal",
                    [table, trigger],
                )
                row = cursor.fetchone()
                assert row is not None, table
                assert row[:2] == (function, 31), table
                assert "IFTG_OP='UPDATE'THEN" in "".join(row[2].split()), table
                assert "RAISE EXCEPTION" in row[2] and evidence in row[2], table
                continue
            contract = retention_exceptions.get(table, "immutable")
            trigger, function = shared_immutable_guards.get(
                table,
                (f"{table}_{contract}_guard_v1", f"{table}_{contract}_v1"),
            )
            cursor.execute(
                "SELECT p.proname, t.tgtype, pg_get_functiondef(p.oid) "
                "FROM pg_trigger t "
                "JOIN pg_proc p ON p.oid = t.tgfoid "
                "WHERE t.tgrelid = %s::regclass AND t.tgname = %s "
                "AND t.tgenabled = 'O' AND NOT t.tgisinternal",
                [table, trigger],
            )
            row = cursor.fetchone()
            assert row is not None, table
            conditional_insert_guards = {
                "stewardship_directory_export_snapshot",
                "stewardship_ministry_export_snapshot",
                "stewardship_information_export_snapshot",
                "stewardship_financial_export_snapshot",
                "stewardship_family_test_names_export_snapshot",
                "stewardship_timeline_export_snapshot",
                "stewardship_comparison_export_snapshot",
                "stewardship_participation_export_snapshot",
                "stewardship_information_revision",
                "stewardship_ministry_revision",
                "stewardship_delivery_control",
                "stewardship_delivery_message_resolution",
                "stewardship_family_send_stop",
                "stewardship_production_withdrawal",
                "stewardship_production_confirmation",
                "stewardship_production_tokens",
                "stewardship_production_token_cancel",
                "stewardship_ops_slack_attempt",
                "stewardship_ops_slack_result",
                "stewardship_family_mail_preparation",
                "stewardship_fact_build_receipt",
                "stewardship_weekly_manual_request",
                "stewardship_report_email_manual_request",
                "stewardship_leader_email_request",
                "stewardship_proposal_resolution",
                "stewardship_proposal_review",
                "stewardship_campaign_setup_review",
                "stewardship_census_addition",
                "stewardship_census_addition_resolution",
                "stewardship_ministry_roster_entry",
                "stewardship_refresh_check",
                "stewardship_pledge_review",
                "stewardship_limitation_review",
                "stewardship_pledge_refresh_check",
                "stewardship_pledge_open_check",
                "stewardship_added_member_link",
                "stewardship_publication_plan",
                "stewardship_publication_entity",
                "stewardship_publication_field",
                "stewardship_publication_confirmation",
                "stewardship_publication_outcome",
            }
            expected_type = 31 if table in conditional_insert_guards else 27
            if table in review_retention_contracts:
                # INSERT and UPDATE only (row, before, insert, update): its
                # DELETE is the retention trigger checked below (#3151).
                expected_type = 23
            assert row[:2] == (function, expected_type), table
            assert "USINGERRCODE='23514'" in "".join(row[2].split())
            if table in conditional_insert_guards:
                assert "IFTG_OP<>'INSERT'THENRAISEEXCEPTION" in "".join(row[2].split())
            if table in review_retention_contracts:
                category, refusal = review_retention_contracts[table]
                cursor.execute(
                    "SELECT p.proname,t.tgtype,t.tgargs,pg_get_functiondef(p.oid) "
                    "FROM pg_trigger t JOIN pg_proc p ON p.oid=t.tgfoid "
                    "WHERE t.tgrelid=%s::regclass AND t.tgname=%s "
                    "AND t.tgenabled='O' AND NOT t.tgisinternal",
                    [table, f"{table}_retention"],
                )
                retention = cursor.fetchone()
                assert retention is not None, table
                assert retention[:2] == ("stewardship_review_record_retention_v1", 11)
                assert bytes(retention[2]) == f"{category}\0{refusal}\0".encode()
                assert (
                    "BEGINIFpublic.stewardship_cleanup_effect_v1(TG_ARGV[0],OLD.id)"
                    "THENRETURNOLD;ENDIF;RAISEEXCEPTION"
                ) in "".join(retention[3].split())
                # The guard still refuses every UPDATE with its own words.
                assert refusal in row[2], table
            if function in {
                "stewardship_daily_digest_immutable_v1",
                "stewardship_weekly_immutable_v1",
                "stewardship_report_email_immutable_v1",
            }:
                # Verify the concrete cleanup category supplied to the common
                # immutable guard, not just the presence of a generic function.
                category = {
                    "stewardship_daily_digest_snapshot": "daily_digest_snapshots",
                    "stewardship_daily_digest_ready": "daily_digest_ready",
                    "stewardship_daily_digest_recipient": "daily_digest_recipients",
                    "stewardship_recovery_replacement": "recovery_replacements",
                    "stewardship_weekly_digest_snapshot": "weekly_digest_snapshots",
                    "stewardship_weekly_digest_recipient": "weekly_digest_recipients",
                    "stewardship_report_email_snapshot": "report_email_snapshots",
                    "stewardship_report_email_recipient": "report_email_recipients",
                }[table]
                cursor.execute(
                    "SELECT tgargs FROM pg_trigger WHERE tgrelid=%s::regclass "
                    "AND tgname=%s",
                    [table, trigger],
                )
                assert bytes(cursor.fetchone()[0]) == category.encode() + b"\x00"
                compact = "".join(row[2].split())
                assert (
                    "IFTG_OP='DELETE'ANDstewardship_cleanup_effect_v1(TG_ARGV[0],OLD.id)THENRETURNOLD;ENDIF;RAISEEXCEPTION"
                    in compact
                )
            elif table in cleanup_retention_contracts:
                compact = "".join(row[2].split())
                category = cleanup_retention_contracts[table]
                assert "TG_OP='DELETE'" in compact
                assert f"stewardship_cleanup_effect_v1('{category}',OLD.id)" in compact
                assert "RETURNOLD" in compact and "RAISEEXCEPTION" in compact
            elif table in time_retention_contracts:
                compact = "".join(row[2].split())
                assert time_retention_contracts[table] in compact, table
                assert compact.count("RETURNOLD") == 1, table
            elif function in export_guards:
                compact = "".join(row[2].split())
                assert (
                    "IFTG_OP='DELETE'ANDstewardship_export_record_purged_v1("
                    "TG_TABLE_NAME,to_jsonb(OLD))THENRETURNOLD;ENDIF;"
                ) in compact, table
                assert compact.count("RETURNOLD") == 1, table
            elif contract == "immutable":
                assert "RETURN OLD" not in row[2]
            else:
                assert "state='invalidated'" in row[2]


def test_subjectless_audit_event_passes_full_validation(db):
    """Deployment-wide events need no artificial subject or actor UUID."""
    event = AuditEvent(event_type="deployment_event")
    event.full_clean()
    event.save()
    event.refresh_from_db()
    assert event.subject_id is None


@pytest.mark.parametrize(
    "replacement", [None, datetime(2026, 9, 8, 12, 30, tzinfo=UTC)]
)
def test_session_revocation_cannot_be_reversed(portal_session, replacement):
    """A revoked session can never regain validity by clearing/moving its cutoff."""
    revoked = portal_session.authenticated_at + timedelta(minutes=1)
    mutate_record(
        PortalSession,
        portal_session.pk,
        expected_version=1,
        actor_id=None,
        correlation_id=uuid4(),
        change=lambda record: setattr(record, "revoked_at", revoked),
    )
    with pytest.raises(StorageInvariantError):
        mutate_record(
            PortalSession,
            portal_session.pk,
            expected_version=2,
            actor_id=None,
            correlation_id=uuid4(),
            change=lambda record: setattr(record, "revoked_at", replacement),
        )
    with pytest.raises(IntegrityError, match="immutable"), transaction.atomic():
        PortalSession.objects.filter(pk=portal_session.pk).update(
            revoked_at=replacement,
            version=F("version") + 1,
        )
    unchanged = mutate_record(
        PortalSession,
        portal_session.pk,
        expected_version=2,
        actor_id=None,
        correlation_id=uuid4(),
        change=lambda record: None,
    )
    assert unchanged.revoked_at == revoked


def test_insert_and_update_use_database_clock(portal_session, monkeypatch):
    """Application clock skew cannot stamp the default creation/write instants."""
    key = portal_session.session_id
    portal_session.delete()
    monkeypatch.setattr(
        "django.utils.timezone.now", lambda: datetime(2100, 1, 1, tzinfo=UTC)
    )
    with unguarded():
        record = PortalSession.objects.create(
            session_id=key,
            principal_id=uuid4(),
            authenticated_at=datetime(2026, 1, 1, tzinfo=UTC),
            last_activity_at=datetime(2026, 1, 1, tzinfo=UTC),
            expires_at=datetime(2026, 1, 2, tzinfo=UTC),
        )
    event = AuditEvent.objects.create(event_type="server_clock")
    assert record.created_at == record.updated_at
    assert record.created_at.year < 2100
    assert event.created_at.year < 2100
    changed = mutate_record(
        PortalSession,
        record.pk,
        expected_version=1,
        actor_id=None,
        correlation_id=uuid4(),
        change=lambda record: None,
    )
    assert record.created_at <= changed.updated_at < datetime(2100, 1, 1, tzinfo=UTC)


@pytest.mark.parametrize("field", ["principal_id", "session_id", "authenticated_at"])
def test_session_bindings_are_immutable_in_service_and_sql(portal_session, field):
    """The same attribution UUID cannot be rebound to a new login identity.

    ``authenticated_at`` is a binding too: a new sign-in issues a new session
    (#1547), so the instant never changes in place (#1550).
    """
    value = {
        "principal_id": uuid4(),
        "session_id": "synthetic-new-session",
        "authenticated_at": portal_session.authenticated_at - timedelta(minutes=1),
    }[field]
    with pytest.raises(StorageInvariantError):
        mutate_record(
            PortalSession,
            portal_session.pk,
            expected_version=1,
            actor_id=None,
            correlation_id=uuid4(),
            change=lambda record: setattr(record, field, value),
        )
    with pytest.raises(IntegrityError, match="immutable"), transaction.atomic():
        PortalSession.objects.filter(pk=portal_session.pk).update(
            **{field: value, "version": F("version") + 1}
        )


def test_session_authentication_never_moves_forward_either(portal_session):
    """The verified instant does not advance in place, even to a past instant.

    The retired step-up sign-in (#1547) was the only thing that moved it, so
    0123 made it immutable (#1550): the service check refuses a later instant
    on a live row, and the SQL guard on a live or a revoked one.
    """
    later = portal_session.authenticated_at + timedelta(minutes=10)

    def advance(record):
        """Advance both instants, as the chronology CHECK requires."""
        record.authenticated_at = record.last_activity_at = later

    with pytest.raises(StorageInvariantError):
        mutate_record(
            PortalSession,
            portal_session.pk,
            expected_version=1,
            actor_id=None,
            correlation_id=uuid4(),
            change=advance,
        )
    with pytest.raises(IntegrityError, match="immutable"), transaction.atomic():
        PortalSession.objects.filter(pk=portal_session.pk).update(
            authenticated_at=later, last_activity_at=later, version=F("version") + 1
        )
    revoked = portal_session.authenticated_at + timedelta(minutes=1)
    PortalSession.objects.filter(pk=portal_session.pk).update(
        revoked_at=revoked, version=F("version") + 1
    )
    with pytest.raises(IntegrityError, match="immutable"), transaction.atomic():
        PortalSession.objects.filter(pk=portal_session.pk).update(
            authenticated_at=revoked, version=F("version") + 1
        )
    original = portal_session.authenticated_at
    portal_session.refresh_from_db()
    assert portal_session.authenticated_at == original


@pytest.mark.parametrize("fail", [False, True])
def test_mutation_callback_inherits_and_restores_correlation(portal_session, fail):
    """Dependent audit events share the operation; nested context never leaks."""
    operation = uuid4()

    def callback(record):
        """Create dependent history using the operation's ordinary default."""
        event = AuditEvent.objects.create(event_type="dependent", subject_id=record.pk)
        assert event.correlation_id == operation
        if fail:
            raise ValidationError("synthetic rollback")

    with correlation() as outer:
        if fail:
            with pytest.raises(ValidationError):
                mutate_record(
                    PortalSession,
                    portal_session.pk,
                    expected_version=1,
                    actor_id=None,
                    correlation_id=operation,
                    change=callback,
                )
        else:
            result = mutate_record(
                PortalSession,
                portal_session.pk,
                expected_version=1,
                actor_id=None,
                correlation_id=operation,
                change=callback,
            )
            assert result.correlation_id == operation
        assert current_correlation() == outer
    assert AuditEvent.objects.filter(event_type="dependent").count() == int(not fail)


@pytest.mark.parametrize("insert", [True, False])
def test_activity_after_revocation_is_rejected(portal_session, insert):
    """The chronology contract holds for both initial rows and later updates."""
    values = {
        "last_activity_at": portal_session.authenticated_at + timedelta(minutes=2),
        "revoked_at": portal_session.authenticated_at + timedelta(minutes=1),
    }
    if insert:
        key = portal_session.session_id
        portal_session.delete()
        with (
            unguarded(),
            pytest.raises(IntegrityError),
            transaction.atomic(),
        ):
            PortalSession.objects.create(
                session_id=key,
                principal_id=uuid4(),
                authenticated_at=datetime(2026, 9, 8, 12, tzinfo=UTC),
                expires_at=datetime(2026, 9, 8, 13, tzinfo=UTC),
                **values,
            )
    else:
        with pytest.raises(IntegrityError), transaction.atomic():
            PortalSession.objects.filter(pk=portal_session.pk).update(
                **values,
                version=F("version") + 1,
            )
