"""The campaign archive export's database read (#1018 part (a), slice A1), and the
answers to the parish's own questions in it (#1063, migration 0280).

A financial campaign with four households' invented live pledges on day 1
(the comparison report's scenario) and its ready historical fact set. The
read-back runs the import's reader in this process, as the comparison
tests do: the isolated helper runs the installed package, which a local
worktree may not be (the archive tests in CI cover the helper itself).
"""

# ruff: noqa: F811 -- the imported scenario fixture is injected by pytest name.

from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from io import BytesIO
from uuid import uuid4

import pytest
from django.db import DatabaseError, connection, transaction
from psycopg.types.json import Json

from parishkit.stewardship.archive import check
from parishkit.stewardship.archive import export as archive_export
from parishkit.stewardship.archive.export import export_archive, read_source
from parishkit.stewardship.archive.workbook import read_archive
from parishkit.stewardship.campaigns import family_pages
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.reports.facts import FactUnavailable
from parishkit.stewardship.reports.materialization import materialize_fact_set
from parishkit.stewardship.source.snapshot_models import SourceSnapshot

from ..family_pages_cases import asked, choice, tick, written
from ..test_financial_answers import CHECK, OPTIONS
from .campaign_builders import campaign_clock
from .response_builders import (
    activate_response_service,
    answers_for,
    load_form,
    respond,
)
from .role_grants import web_login
from .source_builders import permit
from .task_logins import task_login
from .test_campaign_comparison_postgresql import (  # noqa: F401
    PLEDGES,
    first_day,
    head,
    in_process,
    scenario,
)
from .test_fact_materialization_postgresql import allocation
from .test_family_questions_postgresql import install
from .test_financial_report_postgresql import family_session, pledge
from .test_financial_source_postgresql import financial_source
from .test_hide_gone_members_postgresql import SCHEMA_FILES

pytestmark = pytest.mark.django_db(transaction=True)
FROZEN = (SCHEMA_FILES / "migrations/0280_archive_parish_answers.sql").read_text(
    "utf-8"
)
CHECK_BLOCK = FROZEN[FROZEN.index("DO $check$") :]
READ = "public.stewardship_campaign_archive_questions_v1"
READ_ONE = f"{READ}(uuid, timestamp with time zone)"
CONVERTED = datetime(2054, 10, 20, 9, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def reader_here(monkeypatch):
    """Read written files back in this process (see the module docstring)."""
    monkeypatch.setattr(check, "check_archive", in_process)


def export(ready, **changes):
    """The day-1 partial archive of the scenario's ready fact set."""
    return export_archive(
        ready.pk,
        cutoff_date=changes.pop("cutoff_date", first_day(ready).local_date),
        final=changes.pop("final", False),
        converted_at=CONVERTED,
    )


def revise(harness, when, amount="999"):
    """Household 2 revises its pledge at ``when``, after the facts were built."""
    with campaign_clock(when), web_login():
        family = family_session(harness, 2)
        pledge(
            family,
            load_form(family),
            annual_pledge=amount,
            frequency="annual",
            shares={CHECK: ""},
        )


def test_the_export_reads_the_graphs_respondents_and_matches_its_facts(scenario):
    """The reader accepts the file; its figures are the fact row's."""
    harness, ready, *_ = scenario
    written = export(ready)
    archive = read_archive(written.data)
    fact = first_day(ready)
    assert {f["family_id"] for f in archive.families} == set(PLEDGES)
    assert {f["family_id"]: f["annual_pledge"] for f in archive.families} == {
        duid: Decimal(amount) for duid, amount in PLEDGES.items()
    }
    statuses = {f["family_id"]: f["pledge_status"] for f in archive.families}
    assert statuses[6] == "zero" and statuses[1] == "pledged"
    [day] = archive.daily
    assert (day["first_submissions"], day["cumulative_families"]) == (
        fact.first_responses,
        fact.cumulative_responses,
    )
    assert day["cumulative_annual_pledged"] == fact.pledge_total
    assert archive.metadata["active_families"] == fact.cohort_denominator
    assert archive.metadata["campaign_name"] == (
        harness.campaign.active_configuration.name
    )
    assert written.unchecked == {"population": 0, "pledge": 0}
    # The campaign asks no question of its own.
    assert archive.metadata["schema_version"] == "1.0"
    assert written.name.endswith("-partial.xlsx")


def test_a_form_without_the_cannot_contribute_box_leaves_its_column_blank(
    scenario, monkeypatch
):
    """#1063: the statuses and the amounts stay. A live campaign can't change the
    switch, so only the reading of its values is stubbed."""
    _, ready, *_ = scenario

    def rows():
        """What the file says of each Family, but for the box, and the boxes."""
        families = read_archive(export(ready).data).families
        return (
            [
                (f["family_id"], f["pledge_status"], f["annual_pledge"])
                for f in families
            ],
            {f["cannot_give"] for f in families},
        )

    asked, answers = rows()
    assert answers == {False}
    monkeypatch.setattr(family_pages, "boxes_off", lambda _: {"cannot_give"})
    assert rows() == (asked, {None})


def test_a_version_the_facts_have_not_absorbed_makes_the_export_wait(scenario):
    """A version above the watermark, before the cutoff: not ready yet."""
    harness, ready, *_ = scenario
    opened = harness.campaign.active_configuration.starts_at
    revise(harness, opened + timedelta(hours=6))
    with pytest.raises(FactUnavailable, match="not yet absorbed"):
        export(ready)


def test_a_version_after_the_cutoff_is_left_out(scenario):
    """A later day's revision changes nothing in a file cut off before it."""
    harness, ready, *_ = scenario
    before = export(ready)
    opened = harness.campaign.active_configuration.starts_at
    revise(harness, opened + timedelta(days=2))
    assert export(ready).data == before.data


def test_the_read_runs_in_its_callers_transaction(scenario):
    """``read_source`` needs a transaction; ``export_archive`` owns its own."""
    _, ready, *_ = scenario
    with pytest.raises(RuntimeError):
        read_source(
            ready.pk,
            cutoff_date=first_day(ready).local_date,
            final=False,
            converted_at=CONVERTED,
        )
    with transaction.atomic(), pytest.raises(RuntimeError):
        export(ready)


def test_ministry_choices_carry_their_names_from_the_reviewed_snapshot(
    response_service, google
):
    """A Member's leave and a proposed Member's join, with the Ministry's name.

    The names come from the definer read's lookup in the version's reviewed
    source snapshot (the invented corpus's Choir, Ministry 4); slots number
    the existing Member first, then the proposed one.
    """
    from parishkit.stewardship.archive.export import archive_sheets

    from ..census_factory import member

    harness = response_service
    financial_source(
        harness,
        modules=["census", "ministry", "financial"],
        options=map(asdict, OPTIONS),
        selected=(4,),
    )
    harness = activate_response_service(harness)
    opened = harness.campaign.active_configuration.starts_at
    proposed = str(uuid4())
    with campaign_clock(opened + timedelta(hours=1)), web_login():
        form = load_form(harness)
        answers = answers_for(form)
        answers["ministries"]["members"]["3"] = {"join": [], "leave": [4]}
        answers["proposed_members"][proposed] = member()
        answers["ministries"]["proposed_members"][proposed] = {"join": [4]}
        answers["financial"] = {
            "annual_pledge": "100",
            "frequency": "annual",
            "shares": {CHECK: ""},
        }
        respond(harness, form, answers)
    newest = SourceSnapshot.objects.filter(state="promoted").latest("generation")
    record, claim = allocation(harness, watermark=1, source=newest)
    ready = materialize_fact_set(record.pk, claim, admit=permit, interactive=True)
    with transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        source = read_source(
            ready.pk,
            cutoff_date=first_day(ready).local_date,
            final=False,
            converted_at=CONVERTED,
        )
    [version] = source.versions
    assert version.ministry_names == {"4": "Choir"}
    rows = archive_sheets(source)[3]
    assert [
        (
            r["member_slot"],
            r["member_id"],
            r["ministry"],
            r["ministry_code"],
            r["response"],
        )
        for r in rows
    ] == [(1, 3, "4", None, "leave"), (2, None, "4", None, "join")]


QUESTIONS = asked(tick(1), choice(2), written(3))


def reword(harness):
    """Give the campaign's present configuration other words for its questions, as the
    tables' owner: the site keeps a live campaign's questions as they are."""
    words = asked(*(row | {"words": "Worded later"} for row in QUESTIONS["questions"]))
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("SET LOCAL session_replication_role=replica")
        cursor.execute(
            "UPDATE public.stewardship_campaign_configuration "
            "SET values=jsonb_set(values,'{family_questions}',%s::jsonb) WHERE id=%s",
            [Json(words), harness.campaign.active_configuration_id],
        )
        assert cursor.rowcount == 1


def test_each_familys_last_answers_are_in_the_file(
    response_service, google, monkeypatch
):
    """Family 1 answered twice on day 1 and again after the cutoff, Family 6 nothing.
    The worker gets day 1's last answers alone, and the file words them by the
    configuration that the response names, not the campaign's present one; the web
    login gets none."""
    harness = response_service
    financial_source(
        harness,
        modules=["financial"],
        options=map(asdict, OPTIONS),
        extra_families={
            6: dict(familyDUID=6, registeredOrganizationID=5, lastName="Zeta")
        },
        extra_members={22: head(22, 6)},
    )
    install(harness, QUESTIONS)
    harness = activate_response_service(harness)
    harness.campaign.refresh_from_db()
    named = harness.campaign.active_configuration_id
    opened = harness.campaign.active_configuration.starts_at

    def respond_at(hours, duid, given):
        """One Family's response, ``hours`` after the campaign opened."""
        with campaign_clock(opened + timedelta(hours=hours)), web_login():
            family = family_session(harness, duid)
            form = load_form(family)
            answers = answers_for(form) | {"questions": given}
            answers["financial"] = {
                "annual_pledge": "0",
                "frequency": "",
                "shares": {},
            }
            respond(family, form, answers)

    respond_at(1, 1, {"1": True, "2": 2, "3": "Earlier"})
    respond_at(2, 1, {"2": 1, "3": "=1+1"})
    respond_at(3, 6, {})
    with campaign_clock(opened + timedelta(hours=4)):
        install(harness, QUESTIONS, welcome="<p>Other words</p>")
    assert harness.campaign.active_configuration_id != named
    # The facts count this one, but it is after the file's cutoff.
    respond_at(26, 1, {"1": True, "2": 2, "3": "After the cutoff"})
    reword(harness)
    newest = SourceSnapshot.objects.filter(state="promoted").latest("generation")
    record, claim = allocation(harness, watermark=4, source=newest)
    ready = materialize_fact_set(record.pk, claim, admit=permit, interactive=True)

    def read(cursor):
        """The function's rows for the end of day 1."""
        cursor.execute(
            f"SELECT version, campaign_configuration, answers::text FROM {READ}(%s,%s)",
            [ready.pk, opened + timedelta(days=1)],
        )
        return cursor.fetchall()

    with (
        task_login(ServiceRole.WORKER, exact=True, reconnect=True),
        connection.cursor() as cursor,
    ):
        assert read(cursor) == [
            (2, named, '{"2": 1, "3": "=1+1"}'),
            (3, named, "{}"),
        ]
    with (
        task_login(ServiceRole.WEB, exact=True, reconnect=True),
        pytest.raises(DatabaseError, match="permission denied"),
        connection.cursor() as cursor,
    ):
        read(cursor)

    import openpyxl

    file = export(ready).data
    assert read_archive(file).metadata["schema_version"] == "1.1"
    sheet = openpyxl.load_workbook(BytesIO(file))["parish_answers"]
    visit, how, what = (row["words"] for row in QUESTIONS["questions"])
    assert list(sheet.iter_rows(values_only=True)) == [
        ("family_key", "question", "answer"),
        ("duid:1", visit, "Not ticked"),
        ("duid:1", how, "Way 1"),
        ("duid:1", what, "=1+1"),
        ("duid:6", visit, "Not ticked"),
        ("duid:6", how, "No answer"),
        ("duid:6", what, "No answer"),
    ]
    # Answers that aren't a Family's last never make a file.
    monkeypatch.setattr(archive_export, "_parish_answers", lambda *_: {1: ()})
    with pytest.raises(FactUnavailable, match="each Family's last"):
        export(ready)


NOT_WRITTEN = "is not installed as written"
REFUSED = {
    "invoker": (f"ALTER FUNCTION {READ_ONE} SECURITY INVOKER", NOT_WRITTEN),
    "volatile": (f"ALTER FUNCTION {READ_ONE} VOLATILE", NOT_WRITTEN),
    "path": (f"ALTER FUNCTION {READ_ONE} SET search_path TO public", NOT_WRITTEN),
    "gone": (f"DROP FUNCTION {READ_ONE}", NOT_WRITTEN),
    "a second one": (
        f"CREATE FUNCTION {READ}(uuid) RETURNS int LANGUAGE sql AS 'SELECT 1'",
        NOT_WRITTEN,
    ),
    "owner": (f"ALTER FUNCTION {READ_ONE} OWNER TO other_1063", "has another owner"),
    "public": (f"GRANT EXECUTE ON FUNCTION {READ_ONE} TO PUBLIC", "another login"),
    "login": (f"GRANT EXECUTE ON FUNCTION {READ_ONE} TO other_1063", "another login"),
}


@pytest.mark.parametrize("damage", REFUSED)
def test_the_closing_check_refuses(damage):
    """The file runs on a site without the function; each other state is refused."""
    statement, message = REFUSED[damage]
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("CREATE ROLE other_1063")
        cursor.execute(f"DROP FUNCTION {READ_ONE}")
        cursor.execute(FROZEN)
        cursor.execute(statement)
        with (
            pytest.raises(DatabaseError, match=f"Migration 0280: .*{message}"),
            transaction.atomic(),
        ):
            cursor.execute(CHECK_BLOCK)
        transaction.set_rollback(True)
