"""Database-free log filter grammar, display whitelist and time-ordered merge."""

import re
from datetime import UTC, datetime, timedelta
from html import unescape
from pathlib import Path
from urllib.parse import parse_qsl
from uuid import UUID, uuid4

import pytest
from django.utils.datastructures import MultiValueDict

from parishkit.stewardship.audit import log_rows
from parishkit.stewardship.audit.log_descriptions import (
    BUILT_TYPES,
    DESCRIPTIONS,
    DIRECT_AUDIT_TYPES,
    PREFIXES,
    built_types,
)
from parishkit.stewardship.audit.log_rows import (
    ACTIVITY_TYPES,
    DETAIL_FIELDS,
    EVENTS,
    LEVELS,
    OPERATIONAL_ACTIVITIES,
    OPERATIONAL_ONLY_ACTIVITIES,
    UNGROUPED,
    UNGROUPED_REASONS,
    LogQuery,
    NothingShown,
    audit_row,
    log_table,
    merge,
    operational_row,
)
from parishkit.stewardship.audit.schemas import Action
from parishkit.stewardship.observability import Event
from parishkit.stewardship.web.dates import UnknownZone

from .test_log_writer_manifest import RAW_WRITERS, WRITERS

TEMPLATES = Path(log_rows.__file__).parents[1] / "accounts/templates/stewardship"
NOW = datetime(2026, 9, 20, 12, 0, 0, 123456, tzinfo=UTC)
IDENTIFIER = "1abcdef0-0000-4000-8000-000000000000"


def test_debug_is_excluded_until_chosen_and_a_form_shows_what_it_ticks():
    """The first visit shows every level but Debug, plus audit records; a
    submitted form shows exactly its ticks and must tick at least one (#601)."""
    first = LogQuery.parse({})
    assert first.levels == LEVELS[1:] and first.audits
    assert "DEBUG" not in LogQuery().levels
    chosen = LogQuery.parse({"applied": "yes", "debug": "yes", "error": "yes"})
    assert chosen.levels == ("DEBUG", "ERROR") and not chosen.audits
    audit_only = LogQuery.parse({"applied": "yes", "audit": "yes"})
    assert audit_only.levels == () and audit_only.audits
    # Refused with its own exception, so the view can say what to do.
    with pytest.raises(NothingShown):
        LogQuery.parse({"applied": "yes"})
    # Paging keeps the applied filters; the filter fields never carry the
    # snapshot, page, size or sort, so applying filters starts afresh.
    paged = LogQuery.parse(
        {
            "applied": "yes",
            "error": "yes",
            "through": "2026-09-20T12:00:00.123456+00:00",
            "page": "3",
            "size": "25",
            "sort": "oldest",
        }
    )
    assert paged.snapshot == NOW and (paged.page_number, paged.page_size) == (3, 25)
    assert paged.oldest and paged.order == "oldest"
    assert paged.form_values() == {"applied": "yes", "error": "yes"}
    fresh = LogQuery()
    assert fresh.snapshot is None and (fresh.page_number, fresh.page_size) == (1, 50)
    assert fresh.order == "newest" and not fresh.oldest


def test_query_accepts_only_the_closed_bounded_grammar():
    """Identifiers and types are exact reviewed values, never free text."""
    query = LogQuery.parse(
        MultiValueDict(
            {
                "applied": ["yes"],
                "audit": ["yes"],
                "event": ["dashboard_viewed"],
                "actor": [IDENTIFIER],
                "correlation": [IDENTIFIER],
                "campaign": [IDENTIFIER],
                "start": ["2026-09-01"],
                "end": ["2026-09-01"],
                "zone": ["America/New_York"],
            }
        )
    )
    assert (query.audits, query.levels, query.event, query.actor) == (
        True,
        (),
        "dashboard_viewed",
        IDENTIFIER,
    )
    assert "dashboard_viewed" in EVENTS and "task_failed" in EVENTS
    assert list(EVENTS) == sorted(set(EVENTS))
    # The suggestions are not the whole vocabulary: owners and SQL triggers
    # write types directly, and those must stay searchable by exact identifier.
    assert "admin_login" not in EVENTS
    assert LogQuery.parse({"event": "admin_login"}).event == "admin_login"
    assert LogQuery.parse({"event": "a" * 64}).event == "a" * 64
    for values in (
        {"source": "everything"},
        {"audit": "on", "applied": "yes"},
        {"audit": "yes"},
        # The retired Source and its replacement are never sent together.
        {"source": "audit", "audit": "yes", "applied": "yes"},
        {"applied": "yes", "source": "operational"},
        {"event": "drop table"},
        {"event": "Dashboard_Viewed"},
        {"event": "admin%"},
        {"event": "_login"},
        {"event": "a" * 65},
        {"actor": "not-a-uuid"},
        {"actor": IDENTIFIER.upper()},
        {"correlation": IDENTIFIER[:-1]},
        {"campaign": "{" + IDENTIFIER + "}"},
        {"start": "2026-02-30"},
        {"start": "20260201"},
        {"start": "2026-09-02", "end": "2026-09-01"},
        # The exclusive upper bound of the last representable day would overflow.
        {"end": "9999-12-31"},
        {"end": "3000-01-01"},
        {"start": "2019-12-31"},
        {"applied": "no"},
        {"debug": "on", "applied": "yes"},
        # A tick without the submitted-form marker is not a real form.
        {"debug": "yes"},
        # The retired keyset cursor is refused like any unknown field.
        {"before": "2026-09-20T12:00:00.123456+00:00"},
        {"through": "2026-09-20T12:00:00+00:00"},
        {"through": "2026-09-20T12:00:00.123456-04:00"},
        {"through": "2026-13-20T12:00:00.123456+00:00"},
        {"page": "-1"},
        {"page": "1" * 10},
        {"page": "٣"},
        {"size": "all"},
        {"size": "7"},
        {"sort": "created_at"},
        {"sort": "time"},
        # Search text is short and printable, and never an address (#536).
        {"text": "admin@example.org"},
        {"text": "a" * 65},
        {"text": "tab\there"},
        {"ministry": "0"},
        {"ministry": "042"},
        {"ministry": "2147483648"},
        {"ministry": "-1"},
        {"ministry": "4 2"},
        {"ministry": "٣"},
        {"subject": "not-a-uuid"},
        {"subject": IDENTIFIER.upper()},
        {"q": "anything"},
        {"source": 5},
    ):
        with pytest.raises(ValueError):
            LogQuery.parse(values)
    with pytest.raises(ValueError):
        LogQuery.parse(MultiValueDict({"source": ["audit", "both"]}))


@pytest.mark.parametrize(
    ("values", "levels", "audits"),
    [
        # The old "Same campaign" action and an old form's "Audit only".
        ({"source": "audit", "campaign": IDENTIFIER}, (), True),
        ({"applied": "yes", "info": "yes", "source": "audit"}, (), True),
        # The old critical-events banner: Critical, operational only.
        (
            {"applied": "yes", "critical": "yes", "source": "operational"},
            ("CRITICAL",),
            False,
        ),
        ({"source": "operational"}, LEVELS[1:], False),
        ({"source": "both"}, LEVELS[1:], True),
        ({"applied": "yes", "debug": "yes", "source": "both"}, ("DEBUG",), True),
    ],
)
def test_a_retired_source_choice_maps_onto_the_checkboxes(values, levels, audits):
    """An older tab's Source (#601) becomes the matching ticks, kept for one
    release; paging and the export then carry the ticks, never ``source``."""
    query = LogQuery.parse(values)
    assert (query.levels, query.audits, query.source) == (levels, audits, "")
    carried = query.form_values()
    assert "source" not in carried and carried["applied"] == "yes"
    assert ("audit" in carried) is audits


def test_dates_are_days_in_the_browser_zone():
    """From and Through are local days; the zone travels with the filters.

    From starts at local midnight and Through ends where the next local day
    starts (#558), so an evening in New York that is already the next UTC day
    still belongs to its local day, and a fall-back day lasts 25 hours.
    """
    query = LogQuery.parse(
        {"start": "2026-11-01", "end": "2026-11-01", "zone": "America/New_York"}
    )
    assert query.bounds == (
        datetime(2026, 11, 1, 4, tzinfo=UTC),
        datetime(2026, 11, 2, 5, tzinfo=UTC),
    )
    # Either day alone bounds one side only.
    east = LogQuery.parse({"end": "2026-10-04", "zone": "Asia/Tokyo"})
    assert east.bounds == (None, datetime(2026, 10, 4, 15, tzinfo=UTC))
    assert LogQuery().bounds == (None, None)
    # Paging, sorting and the export carry the zone with the other filters.
    assert query.form_values()["zone"] == "America/New_York"
    table = log_table(query, [], through=NOW, action="/admin/system/logs/")
    assert ("zone", "America/New_York") in table.carried


@pytest.mark.parametrize("zone", [None, "", "Etc/Unknown", "Mars/Olympus", "UTC "])
def test_dates_without_a_known_zone_are_refused(zone):
    """A date without the browser's zone is never read as UTC: it is a zone
    refusal the view words on its own (a tab opened before #558 sends none)."""
    values = {"start": "2026-10-04"} | ({} if zone is None else {"zone": zone})
    with pytest.raises(UnknownZone):
        LogQuery.parse(values)
    with pytest.raises(UnknownZone):
        LogQuery.parse({"end": "2026-10-04", "zone": zone or ""})


def test_a_zone_without_dates_is_harmless():
    """Filters without dates need no zone: a known one is kept for the next
    Apply, and one the catalog does not know is dropped, not refused."""
    assert LogQuery.parse({"zone": "Asia/Kathmandu"}).zone == "Asia/Kathmandu"
    unknown = LogQuery.parse({"applied": "yes", "error": "yes", "zone": "Mars/Base"})
    assert unknown.zone == "" and "zone" not in unknown.form_values()
    assert LogQuery.parse({"zone": ""}).zone == ""


def operational(moment, *, level="INFO", context=None, identifier=None):
    """One stored diagnostic record as the view reads it."""
    return operational_row(
        dict(
            id=identifier or uuid4(),
            created_at=moment,
            level=level,
            event="task_failed",
            actor_id=None,
            correlation_id=uuid4(),
            context={} if context is None else context,
        )
    )


def audit(moment, *, context=None, identifier=None):
    """One stored audit record; a login event has no context row at all."""
    return audit_row(
        {
            "id": identifier or uuid4(),
            "created_at": moment,
            "event_type": "dashboard_viewed",
            "actor_id": uuid4(),
            "correlation_id": uuid4(),
            "campaign_reference": uuid4(),
            "subject_id": None,
            "auditcontext__context": context,
        }
    )


def test_rows_show_only_reviewed_fields_with_short_scalar_values():
    """A key that merely looks safe is not enough, whatever a future schema stores."""
    row = operational(
        NOW,
        level="CRITICAL",
        context={
            "outcome": "failed",
            "count": 3,
            "retryable": True,
            "reason": None,
            "ministry_duids": [3, 9],
            # Identifier-shaped, flat and textual, but in no reviewed schema.
            "note": "person@example.org",
            "family_name": "person@example.org",
            # A reviewed field holding something it never should.
            "status": "x" * 129,
            "field": ["person@example.org"],
            "kind": {"email": "person@example.org"},
            "Bad Key": "person@example.org",
            7: "person@example.org",
        },
    )
    assert row["details"] == [
        ("count", "3"),
        ("ministry_duids", "3, 9"),
        ("outcome", "failed"),
        ("reason", ""),
        ("retryable", "True"),
    ]
    assert "example.org" not in str(row["details"]) and "xxx" not in str(row)
    assert "note" not in DETAIL_FIELDS and "outcome" in DETAIL_FIELDS
    # Severity is a word and a symbol, never color alone.
    assert (row["level_symbol"], str(row["level_label"])) == ("‼", "Critical")
    assert row["icon"] == "critical"
    assert operational(NOW, context="text")["details"] == []
    record = audit(NOW)
    # Audit records have no severity, and a bare login event has no context.
    assert record["level"] is None and str(record["level_label"]) == "Audit record"
    # They have an icon of their own instead (#601).
    assert record["icon"] == "audit"
    assert record["details"] == [] and record["campaign_id"] is not None


def test_a_backup_dump_timeout_shows_what_its_limit_and_how_long_it_ran():
    """The backup's pg_dump stop reads in System logs as recorded (#2889)."""
    row = operational_row(
        {
            "id": uuid4(),
            "created_at": NOW,
            "level": "WARNING",
            "event": "task_timed_out",
            "schema": "timeout",
            "actor_id": None,
            "correlation_id": uuid4(),
            "context": {
                "what": "backup_dump",
                "limit_seconds": 7200,
                "elapsed_seconds": 7215,
            },
        }
    )
    assert row["details"] == [
        ("elapsed_seconds", "7215"),
        ("limit_seconds", "7200"),
        ("what", "backup_dump"),
    ]
    assert [str(label) for label, _ in row["detail_rows"]] == [
        "Elapsed seconds",
        "Limit seconds",
        "What",
    ]
    assert "time limit" in str(row["description"])
    # The fields list it, so it is not a serious entry "without detail".
    assert row["summary"] is None


def test_merge_orders_the_union_by_time_then_identifier_in_both_directions():
    """Each source's first rows merge into exactly the union's first rows."""
    low, high = UUID(int=1), UUID(int=2)
    tied = [
        operational(NOW, identifier=low),
        audit(NOW, identifier=high),
    ]
    older = [operational(NOW - timedelta(seconds=n)) for n in (1, 3)]
    oldest = [audit(NOW - timedelta(seconds=n)) for n in (2, 4)]
    page = merge([tied[0], *older], [tied[1], *oldest])[:4]
    # The same instant is ordered by identifier, exactly as each query orders it.
    assert [row["id"] for row in page[:2]] == [high, low]
    assert [str(row["source"]) for row in page] == [
        "Audit",
        "Operational",
        "Operational",
        "Audit",
    ]
    ascending = merge([*reversed(older), tied[0]], [*reversed(oldest)], oldest=True)
    assert [row["created_at"] for row in ascending] == sorted(
        row["created_at"] for row in ascending
    )
    assert merge([], []) == []


def test_log_table_carries_filters_and_snapshot_but_no_url():
    """Every navigator and heading control is a POST form carrying the
    filters and the snapshot; the Time column is the only sort."""
    query = LogQuery.parse(
        {"applied": "yes", "error": "yes", "actor": IDENTIFIER, "size": "25"}
    )
    rows = [operational(NOW)] * 25
    table = log_table(
        query, rows, through=NOW, action="/admin/system/logs/", number=2, total=60
    )
    assert (table.pages, table.method, table.action) == (
        3,
        "post",
        "/admin/system/logs/",
    )
    fields = dict(table.next_fields)
    assert fields["actor"] == IDENTIFIER and fields["page"] == "3"
    assert fields["through"] == "2026-09-20T12:00:00.123456+00:00"
    assert fields["sort"] == "newest" and fields["size"] == "25"
    assert table.aria_sort("time") == "descending"
    assert table.sort_target("time") == "oldest"
    capped = log_table(
        query,
        rows,
        through=NOW,
        action="/admin/system/logs/",
        total=10_000,
        capped=True,
    )
    assert capped.page_label == (1, None) and capped.next_fields


def test_every_row_explains_its_type_in_plain_words():
    """Known types have a sentence; an unknown type still reads as words."""
    from parishkit.stewardship.audit.log_descriptions import describe

    assert str(describe("task_claim")) == "A background worker started a task."
    assert describe("some_new_event") == "Some new event."
    row = operational_row(
        {
            "id": uuid4(),
            "created_at": NOW,
            "level": "CRITICAL",
            "event": "source_refresh_invalid",
            "actor_id": None,
            "correlation_id": uuid4(),
            "context": {},
        }
    )
    assert "previous data was kept" in str(row["description"])
    row = audit_row(
        {
            "id": uuid4(),
            "created_at": NOW,
            "event_type": "admin_login",
            "actor_id": None,
            "correlation_id": uuid4(),
            "campaign_reference": None,
            "subject_id": None,
            "auditcontext__context": None,
        }
    )
    description = str(row["description"])
    # Profile-neutral: LOCAL signs in without Google (#649).
    assert description.endswith("Ministry leader) signed in.")
    assert "Google" not in description


def test_sign_in_activity_is_a_closed_link_filter():
    """The Activity choice (#953) accepts only its closed groups, lists the
    Admin sign-in audit types, and may travel in a link and an export."""
    query = LogQuery.parse({"activity": "sign_in"})
    assert set(query.activity_types) == {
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
    }
    assert LogQuery().activity_types is None
    assert query.link_values() == {"activity": "sign_in"}
    assert query.form_values() == {"activity": "sign_in"}
    assert not query.unlinked
    for refused in ("signin", "admin_login", "SIGN_IN", " sign_in"):
        with pytest.raises(ValueError):
            LogQuery.parse({"activity": refused})


def _written_types():
    """Every type something writes to the two logs System logs reads.

    Audit: the ``Action`` vocabulary, the directly written types (whose
    guard compares them with the source) and every trigger-built type
    ``BUILT_TYPES`` closes. Operational: an ``Event`` on the log-writer
    manifest, or inserted by a schema-owned SQL writer (which the writer
    allow-list does not limit).
    """
    audit = {item.value for item in Action} | DIRECT_AUDIT_TYPES
    audit |= {
        prefix + value
        for prefix, (_, values) in BUILT_TYPES.items()
        for value in values
    }
    manifest = set()
    for entries in (*WRITERS.values(), *RAW_WRITERS.values()):
        for _logins, _schema, events, _levels in entries:
            manifest |= {getattr(event, "value", event) for event in events}
    schema = Path(log_rows.__file__).parents[1] / "schema"
    # The event follows the level in each SQL writer's VALUES list.
    written = re.compile(
        r"INSERT INTO (?:public\.)?stewardship_operational_log\b[^;]*?"
        r"'(?:DEBUG|INFO|WARNING|ERROR|CRITICAL)'\s*,\s*'([a-z][a-z0-9_]*)'",
        re.S,
    )
    for path in schema.rglob("*.sql"):
        manifest |= set(written.findall(path.read_text()))
    return audit, manifest & {item.value for item in Event}


def test_every_activity_member_is_written_and_explained():
    """No Activity group (#953) names a type nothing writes, or one the page
    cannot explain in words; operational members are on the writer
    manifest, and the groups with them are exactly the ones that list
    operational entries."""
    audit, operational = _written_types()
    for key, types in ACTIVITY_TYPES.items():
        assert len(set(types)) == len(types), key
        unwritten = set(types) - audit - operational
        assert not unwritten, (key, sorted(unwritten))
        for event in types:
            assert event in DESCRIPTIONS or any(
                event.startswith(prefix) for prefix, _ in PREFIXES
            ), event
        assert (key in OPERATIONAL_ACTIVITIES) is bool(set(types) & operational), key
        assert (key in OPERATIONAL_ONLY_ACTIVITIES) is (set(types) <= operational), key
    assert sorted(OPERATIONAL_ACTIVITIES) == [
        "family_mail",
        "parishsoft",
        "refused_input",
    ]
    assert sorted(OPERATIONAL_ONLY_ACTIVITIES) == ["refused_input"]
    # The manifest scan cannot pass vacuously.
    assert {"mail_provider_failed", "source_refresh_held"} <= operational


def test_every_written_type_is_grouped_or_ungrouped_with_a_reason():
    """The Activity groups (#953) and ``UNGROUPED`` together are exactly the
    written types, without overlap: a newly written type fails here until
    it joins a group or is listed, with its reason, as left out."""
    audit, operational = _written_types()
    grouped = [event for types in ACTIVITY_TYPES.values() for event in types]
    listed = [event for types in UNGROUPED_REASONS.values() for event in types]
    assert len(set(listed)) == len(listed)
    assert set(listed) == UNGROUPED
    assert not set(grouped) & UNGROUPED, sorted(set(grouped) & UNGROUPED)
    written = audit | operational
    assert not written - set(grouped) - UNGROUPED, sorted(
        written - set(grouped) - UNGROUPED
    )
    assert not UNGROUPED - written, sorted(UNGROUPED - written)
    assert all(reason.strip() for reason in UNGROUPED_REASONS)
    # The campaign transitions and Production steps are covered by the
    # closed lists, so their prefixes cannot hide a new action.
    assert {"campaign_activate", "campaign_close", "campaign_reopen"} <= UNGROUPED
    assert {"production_created", "production_activate"} <= UNGROUPED
    # Every background task step is shared by every kind of work.
    assert {"task_created", "task_explicit_retry", "task_recovery_cancel"} <= UNGROUPED
    # Not written to either log: startup process log only.
    assert "authentication_limits_weakened" not in written


@pytest.mark.parametrize(
    ("key", "members", "outsiders", "audit_only"),
    [
        (
            "configuration",
            {
                "config_request_applied",
                "config_request_failed",
                "roles_applied",
                "setup_started",
                "setup_frozen",
                "setup_expired",
                "setup_credential_staged",
                "setup_credential_scrubbed",
                "setup_mail_accepted",
                "setup_mail_scrubbed",
                "setup_slack_not_sent",
                "credential_consumer_acknowledged",
            },
            {
                "admin_login",
                "task_claim",
                "outbox_submit",
                "source_promoted",
                "credential_keys_retired",
                "admin_cmd_task_retry",
            },
            True,
        ),
        (
            "family_mail",
            {
                "outbox_submit",
                "outbox_mark_unknown",
                "delivery_resolution_resend",
                "recipient_refusal_cleared",
                "mail_provider_failed",
                "delivery_unknown",
            },
            {
                "config_request_applied",
                "source_refresh_held",
                "task_timed_out",
                "campaign_first_submission",
            },
            False,
        ),
        (
            "parishsoft",
            {"source_promoted", "source_fallback_requested", "source_refresh_held"},
            {"task_timed_out", "go_live_refresh_held", "source_compacted"},
            False,
        ),
        (
            "downloads",
            {
                "export_requested",
                "export_downloaded",
                "admin_cmd_export_postal",
                "admin_cmd_digest_weekly_request",
                "system_logs_exported",
            },
            {"system_logs_viewed", "family_codes_viewed", "admin_cmd_task_retry"},
            True,
        ),
        (
            "security",
            {
                "policy_security_event",
                "security_event_acknowledged",
                "automation_session_refused",
                "automation_fresh_gate",
                "operator_admin_recovered",
                "limiter_recovered",
                "credential_key_activated",
            },
            {
                "admin_login_refused",
                "roles_applied",
                "critical_events_acknowledged",
                "automation_notices_acknowledged",
                "restore_review_started",
            },
            True,
        ),
        (
            "family_portal",
            {
                "family_login",
                "family_submission",
                "campaign_first_submission",
                "family_link_invalid",
                "family_tokens_ready",
                "family_maintenance_started",
            },
            {
                "information_updated",
                "family_mac_backfilled",
                "family_engagement_failed",
                "family_codes_viewed",
            },
            True,
        ),
    ],
)
def test_activity_groups_are_closed_link_filters(key, members, outsiders, audit_only):
    """Each group lists its own types and none of another's; it travels in
    a link and an export, and says whether it is audit records only."""
    query = LogQuery.parse({"activity": key})
    assert members <= set(query.activity_types)
    assert not outsiders & set(query.activity_types)
    assert query.activity_audit_only is audit_only
    assert query.link_values() == {"activity": key}
    assert query.form_values() == {"activity": key}
    assert not LogQuery().activity_audit_only
    assert LogQuery.parse({"activity": "sign_in"}).activity_audit_only


def test_refused_input_is_the_refusal_entries_only():
    """Refused input (#2114) lists exactly the refusal entries, is not
    audit-only but operational-only, and travels in a link and an export."""
    query = LogQuery.parse({"activity": "refused_input"})
    assert query.activity_types == ("admin_input_refused",)
    assert query.activity_operational_only
    assert not query.activity_audit_only
    assert query.link_values() == {"activity": "refused_input"}
    assert query.form_values() == {"activity": "refused_input"}
    assert not LogQuery().activity_operational_only
    assert not LogQuery.parse({"activity": "family_mail"}).activity_operational_only
    # Only Audit record ticked is answered (an empty table), not refused.
    LogQuery.parse({"applied": "yes", "audit": "yes", "activity": "refused_input"})


def test_built_types_refuse_a_value_the_database_does_not_allow():
    """A group names trigger-built types only through their closed list."""
    assert built_types("campaign_", "pause") == ("campaign_pause",)
    assert built_types("delivery_held_") == (
        "delivery_held_release",
        "delivery_held_cancel",
        "delivery_held_clear",
    )
    with pytest.raises(ValueError):
        built_types("campaign_", "suspend")


def test_only_widened_access_is_in_two_activity_groups():
    """A settings change that widened access is both a configuration change
    and a security event (#953); every other type is in one group at most,
    so no group quietly becomes a copy of another."""
    seen = {}
    for key, types in ACTIVITY_TYPES.items():
        for event in types:
            seen.setdefault(event, []).append(key)
    shared = {event: keys for event, keys in seen.items() if len(keys) > 1}
    assert shared == {"policy_security_event": ["configuration", "security"]}


def test_activity_labels_name_every_group_once():
    """The filter bar offers All activity and then every group, each once."""
    keys = [key for key, _label in log_rows.ACTIVITY_LABELS]
    assert keys[0] == "" and sorted(keys[1:]) == sorted(ACTIVITY_TYPES)
    assert len(set(keys)) == len(keys)


def test_the_activity_tip_names_every_group():
    """So the next group can't be left out of it (#3214)."""
    page = (TEMPLATES / "logs.html").read_text()
    (tip,) = re.findall(r'{% translate "([^"]+)" as activity_tip %}', page)
    for key, label in log_rows.ACTIVITY_LABELS:
        assert not key or str(label) in tip.split(". ")[0], key


def test_the_link_on_updates_lists_the_updates():
    """Its address is one the filters take: the group, with audit records shown."""
    page = (TEMPLATES / "updates.html").read_text()
    (address,) = re.findall(r"{% url 'admin:logs' %}\?([^\"]+)\"", page)
    query = LogQuery.parse(dict(parse_qsl(unescape(address), strict_parsing=True)))
    assert (query.applied, query.activity, query.audit) == ("yes", "updates", "yes")
