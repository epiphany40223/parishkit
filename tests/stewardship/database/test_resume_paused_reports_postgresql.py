"""Resuming campaign mail leaves out a paused report's email (#3783).

A paused report makes no scheduled send, not even one owed from before its
pause: that one waits for the report's own Resume (#3779). So the resume
preview of campaign mail must not count it, and confirming must create no
occurrence for it. Both read the view ``stewardship_delivery_digest_recovery``,
which frozen file 0267 replaces, and the database compares the preview's signed
counts with it. The report emails are added, paused and made by the real
owners, on a genuinely scheduled campaign. The last tests upgrade the view from
the one before it and check the file's DO block. The Testing resume, which has
no such counts, is in test_testing_pause_postgresql.
"""

# ruff: noqa: F811 -- pytest injects imported fixture dependencies by name.

from contextlib import contextmanager
from datetime import timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from django.db import DatabaseError, connection, transaction

from parishkit.stewardship.accounts import delivery_control_commands as commands
from parishkit.stewardship.campaigns.delivery_control_models import (
    DeliveryControlCommand,
)
from parishkit.stewardship.campaigns.recovery_coverage import covered_dates
from parishkit.stewardship.campaigns.runtime import campaign_transaction
from parishkit.stewardship.campaigns.schedule_models import (
    ScheduleFulfillment,
    ScheduleOccurrence,
)
from parishkit.stewardship.reports.report_email_models import ReportEmailPreparation
from parishkit.stewardship.storage import StaleRecordError

from .campaign_builders import campaign_clock
from .report_builders import add_digest, edit_report, prepare_due
from .snapshots import db_snapshots  # noqa: F401
from .task_logins import web_login
from .test_delivery_control_postgresql import raw_values
from .test_withdrawal_postgresql import (  # noqa: F401
    bootstrapped,
    config_role,
    ready_cleanup,
    ready_links,
    scheduled,
    setup_service,
)

pytestmark = pytest.mark.django_db(transaction=True)

MIGRATIONS = (
    Path(__file__).resolve().parents[3] / "src/parishkit/stewardship/schema/migrations"
)
FROZEN = (MIGRATIONS / "0267_resume_paused_reports.sql").read_text("utf-8")
VIEW = "stewardship_delivery_digest_recovery"
RECOVER = "stewardship_delivery_recover_digests_v1"

# Pause intervals of a report, in hours from the moment of the test.
EARLIER = (-3, -2)
OPEN = (-1, None)
RESUMED = (-1, 0)


def view_statement(text):
    """The statement in a frozen file that replaces the view."""
    start = text.index(f"CREATE OR REPLACE VIEW public.{VIEW} AS\n")
    return text[start : text.index(";\n", start) + 1]


OLDER = view_statement((MIGRATIONS / "0161_report_conversion.sql").read_text("utf-8"))


def noon(item):
    """Midday of the campaign's third day: a daily report owes two sends."""
    start = item.campaign.active_configuration.starts_at
    return start + timedelta(days=2, hours=12)


def set_pauses(item, identifier, *intervals):
    """Give the report these pause intervals, as Pause and Resume do."""

    def moment(hours):
        """The stored form of the moment ``hours`` from now."""
        if hours is None:
            return None
        return (noon(item) + timedelta(hours=hours)).isoformat()

    ranges = [{"start": moment(start), "end": moment(end)} for start, end in intervals]
    edit_report(item.arguments[1].store, identifier, paused_ranges=ranges)


def add(item, *intervals):
    """A daily report that owes two sends, with these pauses."""
    identifier = add_digest(item.arguments[1].store, item.campaign)
    if intervals:
        set_pauses(item, identifier, *intervals)
    return identifier


def preview(item, action):
    """The page's own preview of ``action`` on campaign mail: binding, token."""
    owner = {"pause": commands.preview_pause, "resume": commands.preview_resume}
    with web_login():
        return owner[action](*item.arguments, reason=f"{action} mail")


def confirm(item, token):
    """Confirm a preview as the web login does."""
    with web_login():
        commands.confirm(*item.arguments, token=token)


def control(item, action):
    """Preview and confirm ``action``; what the preview counted of reports."""
    binding, token = preview(item, action)
    confirm(item, token)
    item.campaign.refresh_from_db()
    assert item.campaign.delivery_paused is (action == "pause")
    return binding["selection"].get("digests")


def rows(identifier):
    """The report's occurrences, by due time."""
    return ScheduleOccurrence.objects.filter(definition_id=identifier).order_by(
        "due_at", "created_at"
    )


def states(identifier):
    """The states of the report's occurrences, by due time."""
    return list(rows(identifier).values_list("state", flat=True))


def sends(identifier):
    """How many emails of the report were prepared."""
    return ReportEmailPreparation.objects.filter(definition_id=identifier).count()


def sends_once(item, identifier):
    """The report's own Resume sends one email for both owed days, once."""
    set_pauses(item, identifier, RESUMED)
    assert len(prepare_due()) == 1 and prepare_due() == []
    assert sends(identifier) == 1
    newest = ReportEmailPreparation.objects.get(definition_id=identifier)
    assert len(covered_dates(newest.occurrence_id)) == 2


def test_resuming_mail_counts_and_creates_nothing_for_a_paused_report(scheduled):
    """Of two reports that owe the same days, only the one that is not paused
    now is counted, created and sent. The other's email goes out after its own
    Resume, once."""
    item = scheduled
    with campaign_clock(noon(item)):
        paused = add(item, EARLIER, OPEN)
        control(item, "pause")
        alone = preview(item, "resume")[0]["selection"]["digests"]
        assert (alone["selected"], alone["slots"], alone["types"]) == (0, 0, {})
        # A change of the report meanwhile leaves it paused; no two reports
        # have the same name.
        edit_report(item.arguments[1].store, paused, name="Renamed while paused")
        sending = add(item, EARLIER)
        counted = control(item, "resume")
        assert counted["selected"] == 1 and counted["blocked"] == 0
        assert counted["slots"] == counted["unmaterialized"] == 2
        # What Confirm created is what it counted.
        assert states(paused) == []
        assert not ScheduleFulfillment.objects.filter(definition_id=paused).exists()
        assert states(sending) == ["coalesced", "pending"]
        assert len(prepare_due()) == 1
        assert (sends(paused), sends(sending)) == (0, 1)
        sends_once(item, paused)
        assert sends(sending) == 1


@pytest.mark.parametrize("paused", [False, True])
def test_a_report_paused_or_resumed_after_the_preview_needs_a_new_one(
    scheduled, paused
):
    """The page refuses the old preview, the database refuses its counts even
    with the current versions, and the new preview's plan is what Confirm does."""
    item = scheduled
    with campaign_clock(noon(item)):
        identifier = add(item, *([OPEN] if paused else []))
        control(item, "pause")
        old, stale = preview(item, "resume")
        assert old["selection"]["digests"]["selected"] == (0 if paused else 1)
        set_pauses(item, identifier, RESUMED if paused else OPEN)
        with pytest.raises(StaleRecordError, match="preview is out of date"):
            confirm(item, stale)
        new, token = preview(item, "resume")
        assert new["selection"]["digests"]["selected"] == (1 if paused else 0)
        forged = raw_values(item, new) | {
            "action": "resume",
            "selection": new["selection"] | {"digests": old["selection"]["digests"]},
        }
        with (
            web_login(),
            pytest.raises(DatabaseError, match="complete current recovery plan"),
            campaign_transaction(item.campaign.pk, correlation_id=uuid4()),
        ):
            DeliveryControlCommand.objects.create(**forged)
        assert states(identifier) == []
        confirm(item, token)
        if paused:
            assert states(identifier) == ["coalesced", "pending"]
            assert len(prepare_due()) == 1 and prepare_due() == []
            assert sends(identifier) == 1
        else:
            assert states(identifier) == [] and prepare_due() == []
            sends_once(item, identifier)


@contextmanager
def the_view_before():
    """The view as the release before had it; the upgrade ends the block."""
    with connection.cursor() as cursor:
        cursor.execute(OLDER)
    try:
        yield
    finally:
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute(FROZEN)


def test_an_occurrence_that_an_earlier_resume_created_is_left_alone(scheduled):
    """The fault, on the view before: the paused report is counted and gets a
    pending occurrence, and nothing is sent. The upgrade and a later resume of
    mail leave that row as it is, uncounted; the report's own Resume replaces
    it and sends one email for every day that is owed."""
    item = scheduled
    with campaign_clock(noon(item)):
        identifier = add(item, OPEN)
        with the_view_before():
            control(item, "pause")
            assert control(item, "resume")["selected"] == 1
            assert states(identifier) == ["coalesced", "pending"]
            assert prepare_due() == []
            before = list(rows(identifier).values())
        control(item, "pause")
        counted = control(item, "resume")
        assert (counted["selected"], counted["slots"]) == (0, 0)
        assert prepare_due() == []
        assert list(rows(identifier).values()) == before
        sends_once(item, identifier)
        left = rows(identifier).filter(pk__in=[row["id"] for row in before])
        assert list(left.values_list("state", flat=True)) == ["coalesced", "skipped"]


def installed(cursor):
    """The view, the summary over it and the function that creates from it,
    each whole, with its owner, grants and options."""
    cursor.execute(
        "SELECT relname, pg_get_viewdef(oid), relowner::regrole::text, "
        "relacl::text, reloptions::text FROM pg_class "
        "WHERE relnamespace='public'::regnamespace AND relname IN (%s, %s) "
        "UNION ALL SELECT proname, pg_get_functiondef(oid), "
        "proowner::regrole::text, proacl::text, NULL FROM pg_proc "
        "WHERE pronamespace='public'::regnamespace AND proname=%s ORDER BY 1",
        [VIEW, f"{VIEW}_summary", RECOVER],
    )
    return {name: values for name, *values in cursor.fetchall()}


def test_an_upgraded_site_ends_as_a_fresh_install():
    """On the view before it, the file installs what an empty database's
    migrations did, and changes only the text of that view."""
    with transaction.atomic(), connection.cursor() as cursor:
        fresh = installed(cursor)
        assert len(fresh) == 3
        cursor.execute(OLDER)
        older = installed(cursor)
        assert {name for name in fresh if older[name] != fresh[name]} == {VIEW}
        assert older[VIEW][1:] == fresh[VIEW][1:]
        cursor.execute(FROZEN)
        assert installed(cursor) == fresh
        transaction.set_rollback(True)


@pytest.mark.parametrize(
    ("statement", "message"),
    [
        (OLDER, "did not replace"),
        (f"GRANT SELECT ON {VIEW} TO PUBLIC", "changed"),
        (f"ALTER VIEW {VIEW}_summary SET (security_barrier=true)", "changed"),
        (f"ALTER FUNCTION {RECOVER}(uuid) SECURITY INVOKER", "no longer counts"),
    ],
)
def test_the_closing_check_refuses(statement, message):
    """It passes on the file's own objects, and refuses each other state."""
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(FROZEN)
        cursor.execute(statement)
        with (
            pytest.raises(DatabaseError, match=f"Migration 0267.*{message}"),
            transaction.atomic(),
        ):
            cursor.execute(FROZEN[FROZEN.index("DO $check$") :])
        transaction.set_rollback(True)
