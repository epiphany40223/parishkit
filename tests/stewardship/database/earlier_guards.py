"""Put a later migration's change back, so an earlier file's own check can run.

A frozen migration ends with a DO block that compares the schema with what
that file installed. Its tests run the block on today's schema, so a later
file that changes the same object would fail the block for a reason the test
is not about. Frozen files never change; the test puts the earlier state
back instead, inside a transaction it rolls back.
"""

import re
from functools import cache
from pathlib import Path

from django.db import connection

FILES = Path(__file__).resolve().parents[3] / "src/parishkit/stewardship/schema"

# 0232 (#3151) moved the DELETE of these append-only guards to a retention
# trigger. Its own text says which, so this list cannot drift from it.
_MOVED = re.findall(
    r"^CREATE TRIGGER (\w+_guard) BEFORE INSERT OR UPDATE ON public\.(\w+)\n"
    r"    FOR EACH ROW EXECUTE FUNCTION public\.(\w+)\(\);$",
    (FILES / "migrations/0232_testing_review_cleanup.sql").read_text(encoding="utf-8"),
    re.M,
)
assert len(_MOVED) == 16


def put_back_delete_guards(cursor):
    """Make each guard 0232 narrowed refuse DELETE itself again, as before it.

    The files up to 0231 declare these triggers BEFORE INSERT OR UPDATE OR
    DELETE, and their DO blocks require that. Call it first in a transaction
    that is rolled back: it changes the installed triggers.
    """
    assert connection.in_atomic_block, "the caller rolls this back"
    for guard, table, function in _MOVED:
        cursor.execute(
            f"DROP TRIGGER {table}_retention ON public.{table};"
            f"DROP TRIGGER {guard} ON public.{table};"
            f"CREATE TRIGGER {guard} BEFORE INSERT OR UPDATE OR DELETE "
            f"ON public.{table} FOR EACH ROW EXECUTE FUNCTION public.{function}()"
        )


# The pledge functions 0238 (#3151) gave an answers scope, which the checks of
# the earlier pledge files read.
PLEDGES = (
    "stewardship_pledge_review_states_v1",
    "stewardship_pledge_stages_v1",
    "stewardship_pledge_review_guard_v1",
    "stewardship_pledge_refresh_items_v2",
    "stewardship_pledge_open_check_guard_v1",
)


def definition_before(number, name):
    """``name``'s newest definition in a frozen file before ``number`` (its
    four digits), as a statement that replaces it, with the SECURITY DEFINER
    that replacing a function drops."""
    files = sorted(
        path for path in (FILES / "migrations").glob("*.sql") if path.name < number
    )
    for path in reversed(files):
        found = re.findall(
            rf"^CREATE (?:OR REPLACE )?FUNCTION ((?:public\.)?{name}\("
            r".*?(\$\w*\$).*?\2[^;]*;)",
            path.read_text(encoding="utf-8"),
            re.M | re.S,
        )
        if found:
            statement = f"CREATE OR REPLACE FUNCTION {found[-1][0]}"
            definer = re.search(
                rf"^ALTER FUNCTION (?:public\.)?{name}\([^)]*\) SECURITY DEFINER;",
                path.read_text(encoding="utf-8"),
                re.M,
            )
            return statement + (f"\n{definer[0]}" if definer else "")
    raise AssertionError(f"{name} is defined nowhere before {number}")


CONTROL_TIME = "stewardship_control_time_v1"


def control_time_before_0306():
    """The guard of a campaign's pauses and resumes before 0306 (#4453), as a statement
    that replaces it. Only the baseline had it, which carries today's body now."""
    return f"""CREATE OR REPLACE FUNCTION public.{CONTROL_TIME}() RETURNS trigger
    LANGUAGE plpgsql
    SET search_path TO 'pg_catalog', 'public', 'pg_temp'
    AS $$
BEGIN
    -- Runs after the existing guard has serialized runtime and campaign rows.
    IF NEW.action IN('pause','resume') AND EXISTS(
        SELECT 1 FROM stewardship_campaign WHERE id=NEW.campaign_id
        AND NEW.occurred_at<greatest(paused_at,resumed_at)) THEN
        RAISE EXCEPTION 'Delivery control time cannot regress' USING ERRCODE='23514';
    END IF;
    RETURN NEW;
END $$;"""


OPS_DISPATCH = "stewardship_ops_dispatch_write_v1"


def ops_dispatch_before_0307():
    """The outbox's guard of an alert's email before 0307 (#4434), as a statement that
    replaces it: today's without the branch for a later alert. Only the baseline had
    it, which carries today's body now."""
    today = definition_before("0307~", OPS_DISPATCH)
    start = today.index("      -- A later notice of the same incident reached")
    end = today.index("      RETURN false;\n    END IF;", start)
    assert "'later_alert'" in today[start:end]
    earlier = today[:start] + today[end:]
    return earlier.replace("OPERATOR(pg_catalog.@>)", "@>")


# The kinds whose general sentence 0299 (#4257) replaced: with a text as they open,
# and, but for the last, as they end.
CURED = ("scheduler_lag", "limiter_unavailable", "limiter_state_lost")
CURED += ("admin_abuse", "family_abuse", "storage_integrity")


def words_before_0310():
    """The alerts' TITLES, INSTRUCTIONS and RESOLVED_INSTRUCTIONS as the release before
    0310 (#4493), which has 0309's, for a test in which that release's code makes the
    alerts, or SQL has its words.

    A later migration that changes an alert's words must put the older ones here too,
    or in a function like this one that this one reads: what is not named below is
    taken from today's words."""
    from parishkit.stewardship.jobs.operational_content import (
        INSTRUCTIONS,
        RESOLVED_INSTRUCTIONS,
        TITLES,
        IncidentKind,
    )

    older = {
        kind: INSTRUCTIONS[kind].replace(
            "ask your IT person.", "ask your server operator."
        )
        for kind in (
            IncidentKind.MAIL_PREPARATION_FAILED,
            IncidentKind.SEND_EMAILS_FAILED,
            IncidentKind.TASK_FAILED,
        )
    }
    assert all(words != INSTRUCTIONS[kind] for kind, words in older.items())
    return TITLES, INSTRUCTIONS | older, RESOLVED_INSTRUCTIONS


def words_before_0309():
    """The same three as the release before 0309 (#4488), which has 0306's."""
    from parishkit.stewardship.jobs.operational_content import IncidentKind

    titles, instructions, endings = words_before_0310()
    # It had no text of its own, so the code makes the general sentence.
    instructions = dict(instructions)
    del instructions[IncidentKind.PRODUCTION_CLEANUP_FAILED]
    return titles, instructions, endings


def words_before_0306():
    """The same three as the release before 0306 (#4457), which has 0305's."""
    from parishkit.stewardship.jobs.operational_content import IncidentKind

    titles, instructions, endings = words_before_0309()
    refresh = IncidentKind.SOURCE_REFRESH_FAILED
    shorter = instructions[refresh].partition(" If you are going live")[0]
    assert shorter != instructions[refresh]
    return titles, instructions | {refresh: shorter}, endings


def words_before_0305():
    """The same three as the release before 0305 (#4433), which has 0299's."""
    from parishkit.stewardship.jobs.operational_content import IncidentKind

    titles, instructions, endings = words_before_0306()
    failed, mail = (
        IncidentKind.SEND_EMAILS_FAILED,
        IncidentKind.MAIL_PROVIDER_UNAVAILABLE,
    )
    named = instructions[failed].replace(
        "Sent mail: Failed (before it was sent) lists",
        "Sent mail: Needs attention lists",
    )
    ended = endings[mail].partition(" If an email failed meanwhile")[0]
    assert named != instructions[failed] and ended != endings[mail]
    return titles, instructions | {failed: named}, endings | {mail: ended}


def words_before_0299():
    """The same three as the release before 0299 (#4257), which has 0297's."""
    from parishkit.stewardship.jobs.operational_content import IncidentKind

    titles, instructions, endings = words_before_0305()
    cured = [IncidentKind(value) for value in CURED]
    opened = "Administrator attention is required. Open System logs for details."
    ended = "This condition has recovered. Open System logs if follow-up is needed."
    web = (
        "The web server has not answered three health checks in a row, a "
        "minute apart, so the Admin and Family portals may not be "
        "loading. Docker restarts web only if it stops running. Ask the "
        "server operator to restart web from the Compose directory of the "
        "deployment (docker compose ... restart web) and to check its log."
    )
    title = {IncidentKind.STORAGE_INTEGRITY: "Storage integrity requires attention"}
    return (
        titles | title,
        instructions | dict.fromkeys(cured, opened) | {IncidentKind.WEB_UNHEALTHY: web},
        endings | dict.fromkeys(cured[:-1], ended),
    )


def words_before_0297():
    """The alerts' INSTRUCTIONS and RESOLVED_INSTRUCTIONS as the release before 0297
    (#4195) has them, for a test in which that release's code makes the alerts, or
    SQL has its words. Its general sentences stand under each kind that used them."""
    from parishkit.stewardship.jobs.operational_content import (
        AUTOMATION_KINDS,
        IncidentKind,
    )

    _, instructions, endings = words_before_0299()
    cured = tuple(IncidentKind(value) for value in CURED)
    given = cured + (  # The kinds that 0297 gave a text of their own as they open.
        IncidentKind.TASK_FAILED,
        IncidentKind.SOURCE_REFRESH_FAILED,
        IncidentKind.SOURCE_STALE,
        IncidentKind.SOURCE_DESTRUCTIVE_CHANGE,
        IncidentKind.SOURCE_TENANT_MISMATCH,
        IncidentKind.BACKUP_RPO_BREACH,
        IncidentKind.BACKUP_OFFSITE_FAILED,
    )

    def older(words, general, automation):
        """One phase's words by kind."""
        return (
            dict.fromkeys(IncidentKind, general)
            | words
            | dict.fromkeys(AUTOMATION_KINDS, automation)
        )

    opened = "Administrator attention is required. "
    opened += "Review the operational log for details."
    resolved = "This condition has recovered. "
    resolved += "Review the operational log if follow-up is needed."
    return (
        older(
            instructions,
            opened,
            "Review the automation notices on the Admin dashboard. They name the "
            "automation session and what it did.",
        )
        | dict.fromkeys(given, opened),
        older(
            endings,
            resolved,
            "No further automation events of this kind in the last hour. Review the "
            "automation notices on the Admin dashboard if you have not already.",
        )
        | dict.fromkeys((*cured[:-1], IncidentKind.BACKUP_OFFSITE_FAILED), resolved),
    )


def newest_kinds():
    """The statements that install the newest frozen file's list of incident
    kinds, for a test that put an older list back without rolling back."""
    drop = "ALTER TABLE public.stewardship_ops_incident DROP CONSTRAINT "
    drop += "ops_incident_kind;"
    texts = (
        path.read_text(encoding="utf-8")
        for path in sorted((FILES / "migrations").glob("*.sql"), reverse=True)
    )
    newest = next(text for text in texts if drop in text)
    start = newest.index(drop)
    return newest[start : newest.index("]));", start) + len("]));")]


# 0272 (#3904) moved most rules of the audit records' check to these parts.
CONTEXT = "stewardship_safe_context_v1"
CONTEXT_PARTS = tuple(
    f"stewardship_context_{part}_v1"
    for part in ("action", "failure", "timeout", "refusal", "value")
)
# The check whole, as 0265 left it. The closing checks of the files up to 0265
# read its text, so their tests install this first, in a transaction that is
# rolled back.
CONTEXT_BEFORE_0272 = definition_before("0272", CONTEXT)


def context_check():
    """The text of every function of the audit records' check as it is now."""
    return "\n".join(
        definition_before("9999", name) for name in (CONTEXT, *CONTEXT_PARTS)
    )


# 0277 (#3904) moved the rules of the answers themselves out of the submission
# guard to these parts.
SUBMISSION = "stewardship_submission_guard_v1"
SUBMISSION_PARTS = (
    "stewardship_answer_sections_guard_v1",
    "stewardship_household_answers_guard_v1",
)
# The guard whole, as 0256 left it. The closing checks of the files up to 0256
# read its text, so their tests install this first, in a transaction that is
# rolled back.
SUBMISSION_BEFORE_0277 = definition_before("0277", SUBMISSION)

# 0308 (#3904) moved the rules of a proposed change out of the guard of what a
# response makes to these parts.
DERIVED = "stewardship_response_derived_guard_v1"
DERIVED_PARTS = {
    "stewardship_new_change_guard_v1": (
        "public.stewardship_submission,public.stewardship_proposed_change"
    ),
    "stewardship_new_change_merge_guard_v1": (
        "public.stewardship_submission,public.stewardship_proposed_change,"
        "jsonb,boolean,boolean"
    ),
    **dict.fromkeys(
        (
            "stewardship_change_publication_guard_v1",
            "stewardship_change_reconciliation_guard_v1",
            "stewardship_change_web_guard_v1",
        ),
        "public.stewardship_proposed_change,public.stewardship_proposed_change",
    ),
}
# The guard whole, as 0252 left it. The closing checks of the files up to 0268 read
# its text, so their tests install this first, in a transaction that is rolled back.
DERIVED_BEFORE_0308 = definition_before("0308", DERIVED)


def put_back_0279(cursor):
    """Install the two functions that 0279 (#1063) replaced, as 0278 left them, for
    0278's own check. Call it first in a transaction that is rolled back."""
    assert connection.in_atomic_block, "the caller rolls this back"
    for name in ("stewardship_family_design_v1", SUBMISSION_PARTS[0]):
        cursor.execute(definition_before("0279", name))


def put_back_0238(cursor, names=PLEDGES):
    """Install ``names`` (the pledge selections and guards) as before 0238.

    The closing checks of the files up to 0234 read those bodies. Call it
    first in a transaction that is rolled back.
    """
    assert connection.in_atomic_block, "the caller rolls this back"
    for name in names:
        cursor.execute(definition_before("0238", name))


def put_back_0248(cursor):
    """Install 0248's functions that 0251 (#3307) replaced, for 0248's own check.

    Call it first in a transaction that is rolled back.
    """
    assert connection.in_atomic_block, "the caller rolls this back"
    cursor.execute("SET LOCAL check_function_bodies = false")
    for name in (
        "stewardship_safe_context_v1",
        "stewardship_ops_content_v2",
        "stewardship_current_submit_failures_v1",
    ):
        cursor.execute(definition_before("0251", name))


# The functions 0250 (#3307) replaced, and what it dropped, which the fresh-install
# baseline still creates.
REPLACED_BY_0250 = (
    "stewardship_ministry_request_guard_v1",
    "stewardship_submission_effects_v1",
    "stewardship_response_derived_guard_v1",
    "stewardship_ministry_followup_v1",
    "stewardship_ministry_packet_v1",
    "stewardship_ministry_report_v3",
    "stewardship_ministry_followup_v3",
    "stewardship_ministry_packet_v2",
    "stewardship_ministry_report_v5",
)
_MINISTRY_CHECK = "stewardship_ministry_submission_effects"
_DROPPED = (
    f"{_MINISTRY_CHECK}_v1",
    "stewardship_ministry_proposed_scope_v1",
    "stewardship_ministry_predecessor_v1",
)


def put_back_0250(cursor):
    """The schema's functions and triggers as they were before 0250, for an earlier
    file whose check reads them.

    Call it first in a transaction that is rolled back.
    """
    assert connection.in_atomic_block, "the caller rolls this back"
    baseline = (FILES / "guards.sql").read_text(encoding="utf-8")
    cursor.execute("SET LOCAL check_function_bodies = false")
    for name in REPLACED_BY_0250:
        cursor.execute(definition_before("0250", name))
    for name in _DROPPED:
        start = baseline.index(f"CREATE FUNCTION public.{name}(")
        cursor.execute(baseline[start : baseline.index("$$;", start) + len("$$;")])
    cursor.execute(
        f"CREATE CONSTRAINT TRIGGER {_MINISTRY_CHECK}"
        " AFTER INSERT ON public.stewardship_submission DEFERRABLE INITIALLY"
        f" DEFERRED FOR EACH ROW EXECUTE FUNCTION public.{_MINISTRY_CHECK}_v1()"
    )


# 0276 (#3903) dropped the report functions that read live answers only, and
# replaced the four functions that still called them.
DROPPED_BY_0276 = (
    "stewardship_directory_report_v1",
    "stewardship_financial_report_v1",
    "stewardship_information_report_v1",
    "stewardship_information_report_v2",
    "stewardship_limitations_report_v1",
    "stewardship_limitations_report_v2",
    "stewardship_ministry_followup_v1",
    "stewardship_ministry_followup_v2",
    "stewardship_ministry_packet_v1",
    "stewardship_ministry_report_v1",
    "stewardship_ministry_report_v2",
    "stewardship_ministry_report_v3",
    "stewardship_ministry_report_v4",
    # Last defined in the baseline: no frozen file replaces it.
    "stewardship_information_export_capture_v1",
)
REPLACED_BY_0276 = (
    "stewardship_financial_export_capture_v1",
    "stewardship_information_export_capture_v2",
    "stewardship_ministry_export_capture_v2",
    "stewardship_leader_email_facts_v1",
)


@cache
def _before_0276():
    """The statements that make the functions of both lists as 0275 left them."""
    baseline = (FILES / "information_reports.sql").read_text(encoding="utf-8")
    start = baseline.index(f"CREATE FUNCTION {DROPPED_BY_0276[-1]}(")
    return [
        definition_before("0276", name)
        for name in (*DROPPED_BY_0276[:-1], *REPLACED_BY_0276)
    ] + [baseline[start : baseline.index("$$;", start) + len("$$;")]]


def put_back_0276(cursor):
    """The report functions as they were before 0276, for an earlier file whose
    check or statements name them.

    Call it first in a transaction that is rolled back, or use the ``before_0276``
    fixture.
    """
    assert connection.in_atomic_block, "the caller undoes this"
    cursor.execute("SET LOCAL check_function_bodies = false")
    for statement in _before_0276():
        cursor.execute(statement)
