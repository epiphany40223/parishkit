"""A Testing report email's participation figures, never stored as facts (#3151).

In Testing mode a report email counts the current rehearsal's answers
(report-emails spec, "Testing figures"). Production's figures are stored
fact generations (``materialization``), which the pages, exports and
emails share, and whose queue, guards and retention all read live answers
only. A Testing send needs none of that: its figures are read and
calculated in memory, by the same calculation, when its email is drawn,
and the only copy kept is the one in the send's snapshot (``kept_days``),
which go-live deletes with the snapshot. Nothing else is stored, so
nothing else has to be found and deleted.

The figures count today's campaign Families, as every report email's do
(#2331). The caller holds the send's effect or a read transaction, with
the source pinned or current.
"""

from dataclasses import asdict
from datetime import date, datetime
from decimal import Decimal

from parishkit.stewardship.source.snapshot_models import SourceSnapshot

from .calculations import calculate_participation
from .facts import FactUnavailable, scoped_pledge_edits
from .inputs import DAY_FIELDS, FactInputs
from .materialization import calculation, eligible_families
from .participation import ParticipationDay, ParticipationDocument

SCOPE = "current"


def _document(
    scope, projection, days, *, source, watermark, parish_name, at, population=SCOPE
):
    """The participation document of one rehearsal's ``days``.

    A stored document names its fact generation; this one names the
    rehearsal, since there is no generation, and says it is Testing's.
    There are no days before a campaign that has no answer yet starts.
    """
    generation, as_of = source
    return ParticipationDocument(
        campaign_id=scope.campaign_id,
        fact_set_id=scope.rehearsal_epoch_id,
        parish_name=parish_name,
        campaign_name=projection.name,
        population_scope=population,
        campaign_timezone=projection.timezone,
        browser_timezone=projection.timezone,
        source_generation=generation,
        source_as_of=as_of,
        submission_watermark=watermark,
        requested_at=at,
        first_date=days[0].local_date if days else None,
        last_date=days[-1].local_date if days else None,
        financial_enabled=projection.values.get("financial") is not None,
        days=days,
        end_date=projection.end_date,
        testing=True,
    )


def testing_participation(
    scope,
    projection,
    *,
    source_id,
    watermark,
    start,
    through,
    parish_name,
    at,
    population=SCOPE,
):
    """The rehearsal's daily figures from ``start`` to ``through``, calculated now.

    ``scope`` is a Testing ``ResponseScope``, ``watermark`` the last of its
    answers counted, ``projection`` the campaign configuration and ``at``
    the capture instant. ``population`` is the Families counted (the Response
    dashboard's choice, ``testing_dashboard``; every report email counts
    today's). A pledge counts at its value in force, as Financial
    stewardship counts it: a reviewer's Edit of the rehearsal's pledge from
    the response it reviewed on (#3173). A source whose Families are no
    longer kept is ``FactUnavailable``, never an empty parish.
    """
    source = (
        SourceSnapshot.objects.filter(
            pk=source_id, state="promoted", compacted_at__isnull=True
        )
        .values_list("generation", "promoted_at")
        .first()
    )
    if source is None:
        raise FactUnavailable("A Testing report's ParishSoft data is not kept.")
    inputs = FactInputs(
        scope.campaign_id,
        population,
        source_id,
        watermark,
        projection.pk,
        through,
        review_watermark=0,
    )
    days = calculate_participation(
        calculation(
            inputs,
            scoped_pledge_edits(scope),
            answers=scope.answers,
            current=lambda families: eligible_families(source_id, families),
            start=start,
        )
    )
    return _document(
        scope,
        projection,
        days,
        source=source,
        watermark=watermark,
        parish_name=parish_name,
        at=at,
        population=population,
    )


def kept_days(document):
    """The document's days as the snapshot keeps them, for its saved copy."""

    def plain(value):
        """A day's value as JSON: dates and instants in ISO, money as text."""
        if isinstance(value, date | datetime):
            return value.isoformat()
        return str(value) if isinstance(value, Decimal) else value

    return [
        {name: plain(value) for name, value in asdict(day).items()}
        for day in document.days
    ]


def kept_document(
    kept, scope, projection, *, watermark, parish_name, at, population=SCOPE
):
    """The participation document a saved copy or an export draws from its
    ``kept`` days.

    Its as-of is the last day's source; a capture with no such day (a draft
    with no answer, before its campaign starts) names today's.
    """
    days = []
    for row in kept:
        if set(row) != DAY_FIELDS:
            raise ValueError("A kept Testing day has unknown fields.")
        as_of, pledge = row["source_as_of"], row["pledge_total"]
        days.append(
            ParticipationDay(
                **row
                | {
                    "local_date": date.fromisoformat(row["local_date"]),
                    "source_as_of": datetime.fromisoformat(as_of) if as_of else None,
                    "pledge_total": None if pledge is None else Decimal(pledge),
                }
            )
        )
    source = (days[-1].source_generation, days[-1].source_as_of) if days else (None,)
    if source[0] is None:
        source = (
            SourceSnapshot.objects.filter(state="promoted")
            .order_by("-generation")
            .values_list("generation", "promoted_at")
            .first()
        )
    return _document(
        scope,
        projection,
        tuple(days),
        source=source,
        population=population,
        watermark=watermark,
        parish_name=parish_name,
        at=at,
    )
