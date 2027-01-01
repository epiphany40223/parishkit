"""System logs says in words what each serious entry recorded (#633)."""

from uuid import UUID

import pytest

from parishkit.stewardship.audit.log_details import (
    duration,
    explain,
    update_run,
    update_settings,
)
from parishkit.stewardship.audit.log_rows import operational_row
from parishkit.stewardship.audit.schemas import (
    FAILURES,
    ContextKind,
    Outcome,
    sanitize,
)
from parishkit.stewardship.jobs.operational_content import AUTOMATION_KINDS
from parishkit.stewardship.observability import Event

from .log_samples import SAMPLES

SEND = UUID(int=7)


def stored(event):
    """A sample entry's context as the log stores it (JSON scalars only)."""
    schema, context = SAMPLES[event]
    return schema.value, sanitize(schema, dict(context))


@pytest.mark.parametrize(
    "seconds,text",
    [(0, "0 s"), (90, "90 s"), (1020, "17 min"), (7200, "2 h"), (7500, "2 h 5 min")],
)
def test_durations_read_naturally(seconds, text):
    assert duration(seconds) == text


def test_late_scheduled_work_names_the_type_count_and_worst_lateness():
    text = explain(*stored(Event.DUE_WORK_LAG))
    assert text.startswith(
        "3 outbox delivery tasks started late; the longest waited 17 min "
        "(the limit is 90 s)."
    )
    assert "back on time" in text


def test_a_stalled_bulk_send_says_how_far_it_got():
    context = {
        "task_type": "outbox_delivery",
        "definition_id": str(SEND),
        "revision_id": str(SEND),
        "remaining_count": 977,
        "done_count": 23,
        "stall_seconds": 660,
        "elapsed_seconds": 1020,
        "limit_seconds": 600,
        "other_late_count": 2,
    }
    text = explain("due_work", context)
    assert "977 still to send and 23 done" in text
    assert "nothing finished for 11 min" in text
    assert "17 min after it fell due (the limit is 10 min)" in text
    assert "2 other tasks were also late." in text
    # Emails may still go out meanwhile, and a reminder is not due yet (#4492).
    text = explain("due_work", context | {"task_type": "family_mail_prepare"})
    assert "nothing prepared for 11 min, 17 min after preparing was due" in text
    assert "finished" not in text and "fell due" not in text


def test_a_late_campaign_boundary_says_how_late():
    text = explain(*stored(Event.BOUNDARY_LAG))
    assert text.startswith("A campaign start or close ran 2 min after it was due")


def test_a_retried_provider_failure_says_which_call_and_what_next():
    text = explain(*stored(Event.SOURCE_PROVIDER_FAILED))
    assert text.startswith(
        "ParishSoft answered with an error. Details: HTTP status 503."
    )
    assert "tried again in 60 s (attempt 2 of 5 failed)" in text


def test_a_failure_that_gave_up_says_so_with_its_category():
    context = {
        "failure": "due_work_health_check",
        "failure_kind": "database_unavailable",
        "outcome": "failed",
    }
    text = explain("failure", context)
    assert "scheduled-work health check could not run" in text
    assert "category: database unavailable" in text
    assert text.endswith("It will not be retried automatically.")


def test_alert_mail_names_the_provider_answer():
    context = {"failure": "alert_mail", "reason": "smtp_transient", "outcome": "retry"}
    text = explain("failure", context)
    assert "Details: a temporary refusal." in text and text.endswith("tried again.")


def test_a_failed_admin_command_names_the_command():
    """#617: the catalog name and the category, and how to report it."""
    context = {
        "failure": "admin_command_outcome_unknown",
        "failure_kind": "unexpected_failure",
        "command": "export create",
    }
    text = explain("failure", context)
    assert "read the status before retrying" in text
    assert "Details: command: export create; category: unexpected failure." in text


def test_a_failed_generic_command_names_its_verb_and_page():
    """#2892: the verb and the page read as the operator typed them."""
    context = {
        "failure": "admin_command",
        "failure_kind": "unexpected_failure",
        "command": "post",
        "page": "delivery_control",
    }
    text = explain("failure", context)
    assert (
        "Details: command: post delivery_control; category: unexpected failure." in text
    )
    # A verb whose page was not a registered one has no page.
    text = explain("failure", {**context, "command": "get", "page": None})
    assert "Details: command: get; category: unexpected failure." in text


def test_a_shifted_read_says_which_check_and_collection_in_words():
    """#2911: System logs names the check and the collection, not just the word."""
    context = {
        "failure": "shifted_scan",
        "shift": "total_changed",
        "collection": "contributions",
        "attempt": 2,
        "attempt_limit": 5,
        "retry_seconds": 60,
        "outcome": Outcome.RETRY,
    }
    text = explain("failure", sanitize(ContextKind.FAILURE, context))
    assert text == (
        "ParishSoft's data changed while it was being downloaded, so the "
        "download was not used. Details: the number of records changed "
        "between pages (records were added or deleted); while reading "
        "contributions. It will be tried again in 60 s (attempt 2 of 5 failed)."
    )
    # Without the keys (an entry from before #2911) it says the cause alone.
    assert explain("failure", {"failure": "shifted_scan", "outcome": "failed"}) == (
        "ParishSoft's data changed while it was being downloaded, so the "
        "download was not used. It will not be retried automatically."
    )


def test_every_shift_check_and_collection_has_words():
    """Each closed word System logs may meet reads in plain language (#2911);
    a dangling reference has its own sentence instead of a clause."""
    from parishkit.stewardship.audit.log_details import (
        COLLECTION_TEXT,
        RECORD_TEXT,
        REFERENCE_TEXT,
        SHIFT_TEXT,
    )
    from parishkit.stewardship.audit.schemas import SHIFT_CHECKS, SOURCE_COLLECTIONS
    from parishkit.stewardship.source.canonical import RECORD_KINDS

    assert SHIFT_TEXT.keys() | {"dangling_reference"} == SHIFT_CHECKS
    assert COLLECTION_TEXT.keys() == SOURCE_COLLECTIONS
    assert RECORD_TEXT.keys() == RECORD_KINDS
    for check in SHIFT_CHECKS - {"dangling_reference"}:
        text = explain("failure", {"failure": "shifted_scan", "shift": check})
        assert f"Details: {SHIFT_TEXT[check]}." in text
    text = explain(
        "failure", {"failure": "shifted_scan", "shift": "dangling_reference"}
    )
    assert text.startswith(str(REFERENCE_TEXT)) and "Details:" not in text


@pytest.mark.parametrize(
    ("kind", "words"),
    [
        ("contribution", "the record: contribution 48213"),
        ("pledge", "the record: pledge 48213"),
        ("member", "the record: Member 48213"),
        ("ministry", "the record: the roster of Ministry 48213"),
        ("roster_member", "the record: Member 48213 on a Ministry roster"),
        ("workgroup_family", "the record: Family 48213 in the No-reminders WorkGroup"),
    ],
)
def test_a_dangling_reference_says_what_it_points_from_and_names_the_record(
    kind, words
):
    """#2911: not "data changed": a record points to one ParishSoft's lists
    lack, passing or lasting, and the Details name the record to correct."""
    context = {
        "failure": "shifted_scan",
        "shift": "dangling_reference",
        "collection": "contributions",
        "record_kind": kind,
        "record": 48213,
        "attempt": 5,
        "attempt_limit": 5,
        "outcome": Outcome.FAILED,
    }
    text = explain("failure", sanitize(ContextKind.FAILURE, context))
    assert text == (
        "A ParishSoft record points to a Family, Member or Ministry that "
        "ParishSoft's own lists do not include, so the download was not used. "
        "That can happen briefly if someone adds a record during the download; "
        "if it keeps happening, a record in ParishSoft needs correcting. "
        f"Details: while reading contributions; {words}. It will not be "
        "retried automatically (attempt 5 failed)."
    )


def test_every_failure_word_has_a_sentence():
    for failure in FAILURES:
        assert explain("failure", {"failure": failure})


def test_a_recovery_names_the_problem_and_how_long_it_lasted():
    context = {
        "incident_id": str(UUID(int=1)),
        "incident_kind": "scheduler_lag",
        "log_id": str(UUID(int=2)),
        "elapsed_seconds": 1800,
        "count": 3,
    }
    text = explain("recovery", context)
    assert text.startswith("Recovered: “Scheduled work is overdue” has ended after")
    # The words of its RESOLVED message follow (#4257).
    assert "30 min (seen 3 times). Nothing is late any more." in text
    assert "lists the entry that opened it" in text


def test_a_backup_key_change_ends_without_reading_as_recovered():
    """Its end needs follow-up: "Ended", with the operator's check (#633)."""
    context = {
        "incident_id": str(UUID(int=1)),
        "incident_kind": "backup_key_changed",
        "elapsed_seconds": 86400,
        "count": 1,
    }
    text = explain("recovery", context)
    assert text.startswith("Ended: “Backup encryption key changed” after 24 h")
    assert "Recovered" not in text
    assert "kept copy of the private key opens a new backup" in text


def test_automation_notices_get_no_recovery_sentence():
    """The trigger writes none; an entry from elsewhere is not explained."""
    for kind in AUTOMATION_KINDS:
        assert explain("recovery", {"incident_kind": kind.value}) is None


def test_missing_durations_are_left_out_not_shown_as_zero():
    text = explain("due_work", {"task_type": "outbox_delivery", "count": 2})
    assert text.startswith("2 outbox delivery tasks started late.")
    assert "0 s" not in text
    text = explain("due_work", {"limit_seconds": 90})
    assert text.startswith("Scheduled work was later than its limit")
    assert "(the limit is 90 s)." in text
    send = {"definition_id": str(SEND), "remaining_count": 5, "done_count": 1}
    assert explain("due_work", send).startswith(
        "A bulk Family send fell behind: 5 still to send and 1 done."
    )
    # A done count that was not recorded is left out, not shown as 0.
    del send["done_count"]
    text = explain("due_work", send)
    assert text.startswith("A bulk Family send fell behind: 5 still to send.")
    assert "0 done" not in text


@pytest.mark.parametrize("value", [["provider_status"], {"x": 1}, 7])
def test_non_text_words_get_no_sentence_and_never_raise(value):
    assert explain("failure", {"failure": value}) is None
    text = explain("failure", {"failure": "alert_mail", "reason": value})
    assert text.startswith("An Administrator alert email could not be sent.")


def test_a_serious_entry_without_detail_says_so():
    """An older or refused entry says it was recorded without detail."""
    row = dict(
        id=UUID(int=1),
        created_at=None,
        event="due_work_lag",
        actor_id=None,
        correlation_id=UUID(int=2),
        schema="exception",
        context={},
    )
    assert operational_row(row | {"level": "CRITICAL"})["summary"] == (
        "This entry was recorded without detail."
    )
    assert operational_row(row | {"level": "INFO"})["summary"] is None
    # Fields of an older schema are listed instead of the note.
    older = row | {"level": "WARNING", "schema": "task", "context": {"count": 120}}
    assert operational_row(older)["summary"] is None


@pytest.mark.parametrize(
    "schema,context",
    [
        ("task", {"task_id": str(UUID(int=1)), "count": 120}),
        ("due_work", {}),
        ("failure", {"failure": "not-a-word"}),
        ("recovery", {"incident_kind": "not_a_kind"}),
        ("failure", "text"),
    ],
)
def test_unknown_or_older_contexts_get_no_sentence(schema, context):
    """Entries from before #633 still list their fields, without a sentence."""
    assert explain(schema, context) is None


def test_the_page_row_carries_the_sentence():
    schema, context = stored(Event.SOURCE_PROVIDER_FAILED)
    row = operational_row(
        {
            "id": UUID(int=1),
            "created_at": None,
            "level": "WARNING",
            "event": Event.SOURCE_PROVIDER_FAILED.value,
            "actor_id": None,
            "correlation_id": UUID(int=2),
            "schema": schema,
            "context": context,
        }
    )
    assert row["summary"].startswith("ParishSoft answered with an error.")
    assert ("Status", "503") in row["detail_rows"]
    assert ContextKind.FAILURE.value == schema


def test_a_refused_input_names_the_page_fields_reason_and_values():
    """A refused Admin input (#2114) reads from its closed values only: the
    page's title, the fields in words and the reason, with the expected and
    actual settings when it has them."""
    text = explain(
        "refusal",
        {
            "route": "admin:campaign_create",
            "fields": ["time_zone"],
            "reason": "campaign_zone_not_parish",
            "expected": "Africa/Abidjan",
            "actual": "America/New_York",
        },
    )
    assert text == (
        "Create the campaign: Time zone refused (the campaign must use the "
        "parish's time zone; expected Africa/Abidjan, got America/New_York)."
    )
    assert explain(*stored(Event.ADMIN_INPUT_REFUSED)) == (
        "Create the campaign: Refused (the person's role does not allow it)."
    )


def test_a_refused_image_reads_its_limit_and_size_in_megabytes():
    """An image refused for its size reads its stored byte counts as
    megabytes, not raw bytes after "expected ... got" (#2114)."""
    context = {
        "route": "admin:branding",
        "fields": ["logo"],
        "reason": "image_too_large",
        "expected": str(5 * 1024 * 1024),
        "actual": str(8 * 1024 * 1024 + 512 * 1024),
    }
    text = explain("refusal", context)
    assert text.endswith(
        "Logo refused (the file is larger than the limit; limit 5 MB, file 8.5 MB)."
    )
    # A value that is not a byte count keeps the general form.
    text = explain("refusal", context | {"actual": "large"})
    assert text.endswith("expected 5242880, got large).")


def test_a_refused_command_unclassified_and_capped_entry_reads_plainly():
    """A command names itself; an entry with no reason says its error codes
    or exception kind; a capped one says later refusals were not kept."""
    assert (
        explain(
            "refusal",
            {
                "command": "export create",
                "fields": ["kind"],
                "reason": "unclassified",
                "codes": ["invalid_choice"],
            },
        )
        == "pk-admin export create: Kind refused (invalid choice)."
    )
    # A generic verb names its page as typed (#2892).
    assert explain(
        "refusal", {"command": "post", "page": "delivery_control", "reason": "denied"}
    ).startswith("pk-admin post delivery_control: Refused (")
    text = explain(
        "refusal",
        {
            "route": "admin:not_a_page",
            "reason": "unclassified",
            "exception_class": "value_error",
            "capped": True,
        },
    )
    assert text.startswith(
        "An Admin page: Refused (something unexpected went wrong while checking it)."
    )
    assert "value" not in text
    assert "not kept here for the rest of the ten-minute window" in text
    assert explain(
        "refusal",
        {
            "route": "admin:campaign_create",
            "reason": "unexpected_fields",
            "unexpected_count": 2,
        },
    ) == (
        "Create the campaign: Refused (the form sent fields the page does not "
        "have; 2 unexpected fields)."
    )
    # Neither a page nor a command (never stored): no sentence.
    assert explain("refusal", {"reason": "denied", "fields": "time_zone"}) is None


def test_every_refusal_reason_has_words():
    """Each closed refusal reason but ``unclassified`` has its clause."""
    from parishkit.stewardship.audit.log_details import REFUSAL_TEXT
    from parishkit.stewardship.audit.refusal_context import REASONS

    assert set(REFUSAL_TEXT) == REASONS - {"unclassified"}


def test_a_change_of_the_update_settings_says_what_was_and_is():
    """Only what changed, in the settings' own words (#3214); all of them when
    nothing usable was replaced, and no sentence for any other record."""
    before = (
        "check=on install=on cadence=daily day=none window=02:00-05:00 "
        "zone=America/New_York wait=2 hold=off"
    )
    after = (
        "check=on install=off cadence=weekly day=sunday window=22:30-00:00 "
        "zone=America/New_York wait=1 hold=off"
    )
    context = {"outcome": "changed", "update_settings": after}
    assert update_settings(context | {"previous_update_settings": before}) == (
        "Changed: Install updates automatically: on → off; "
        "How often: once a day → once a week, on Sunday; "
        "Start between: 2:00 AM and 5:00 AM, America/New_York → "
        "10:30 PM and 12:00 AM, America/New_York; "
        "Wait after a release is published: 2 days → 1 day."
    )
    assert update_settings(context | {"update_settings": before}) == (
        "Saved: Check for new releases: on; Install updates automatically: on; "
        "How often: once a day; "
        "Start between: 2:00 AM and 5:00 AM, America/New_York; "
        "Wait after a release is published: 2 days; "
        "Hold all updates during the campaign: off."
    )
    # An old time zone's name was put right, or a repeat: nothing differs.
    same = {"update_settings": before, "previous_update_settings": before}
    assert update_settings(same) == update_settings({"update_settings": before})
    whole = before.replace("02:00-05:00", "02:00-02:00")
    said = update_settings({"update_settings": whole})
    assert "Start between: any time of day, America/New_York;" in said
    for other in (None, {}, {"update_settings": "off"}, {"outcome": "changed"}):
        assert update_settings(other) is None


@pytest.mark.parametrize(
    ("kind", "said"),
    [
        ("installed", "Updated from version 1.60.0 to 1.61.0."),
        ("went_back", "Put back from version 1.60.0 to 1.61.0."),
        (
            "rolled_back",
            "The update from version 1.60.0 to 1.61.0 failed, so this site went on "
            "with 1.60.0. It stopped at the step “start background”.",
        ),
        (
            "unsettled",
            "The update from version 1.60.0 to 1.61.0 did not finish. It stopped at "
            "the step “start background”.",
        ),
        (
            "failed",
            "The update from version 1.60.0 to 1.61.0 did not finish. It stopped at "
            "the step “start background”.",
        ),
        ("stopped", "Version 1.61.0 was not installed."),
    ],
)
def test_a_run_of_the_updater_says_its_versions(kind, said):
    """In a sentence (#3214), which is left out without the versions it names."""
    event = f"server_update_{kind}"
    context = {"update_from": "1.60.0", "update_to": "1.61.0"}
    if kind not in ("installed", "went_back", "stopped"):
        context["update_step"] = "start_background"
    assert update_run(event, context) == said
    for other in (None, {}, {"update_from": "1.60.0"}):
        assert update_run(event, other) is None
    assert update_run("update_settings_changed", context) is None
