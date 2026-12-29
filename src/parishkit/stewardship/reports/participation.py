"""Detached exact-generation participation values shared by all render formats.

No source/submission calculation or authorization belongs here. The owning
export/digest service loads one retained ready generation under its guards and
passes a complete immutable document. Missing observations remain missing.
"""

import unicodedata
from dataclasses import asdict, dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from django.utils.translation import gettext_lazy

from parishkit.stewardship.campaigns.domain import Percentage
from parishkit.stewardship.web import dates
from parishkit.stewardship.web.exports import csv_cell, csv_writer
from parishkit.stewardship.web.presentation import out_of

from . import testing_files
from .inputs import validate_day
from .population_words import SCOPE_WORDS

# The Families counted choice (ui-conventions "Population of report
# figures", #2324): its label, its two populations' labels and its default.
# This is the ONE place they are read from; every page, table caption, chart
# title and export reads them from here, so the Administrator can rename
# them in one edit. "historical" is every Family ever eligible in the
# campaign (including Families that later left it or are gone from
# ParishSoft); "current" is today's campaign Families, the pages' default
# (the Administrator, 2026-10-31, #2324): an address with no scope counts
# them. Report emails and Campaign comparison stay historical.
SCOPE_CHOICE_LABEL = gettext_lazy("Families counted")
# The scopes' words are spelled in ``population_words``, untranslated, and
# translated here for every page, caption and export.
SCOPE_LABELS = {scope: gettext_lazy(words) for scope, words in SCOPE_WORDS.items()}
DEFAULT_SCOPE = "current"
# The as-of row of a file's header block, beside its Families counted row.
SOURCE_AS_OF = "Source as of"
# The CSV's and XLSX's columns: (``participation_table`` key, heading). Both
# formats carry exactly these, in this order, under the page's plain names
# where the page has the column (#966); no internal generation, watermark or
# UUID columns. The pledge column follows only when financial is enabled.
COLUMNS = (
    ("date", "Campaign date"),
    ("scope", "Population"),
    ("first_responses", "First submissions"),
    ("cumulative_responses", "Families that have responded"),
    ("cohort_denominator", "Families in population"),
    ("participation", "Cumulative participation"),
    ("source_as_of", "Source as of"),
)
PLEDGE_COLUMN = ("pledge_usd", "Cumulative annual pledges (USD)")


def families_counted_line(scope):
    """The PDF header's population line: "Families counted: In this campaign today".

    The Administrator's R59 on #2324: every file of a report with the
    Families counted choice says which population it counts, under its
    title (reports spec, "File design").
    """
    return f"{SCOPE_CHOICE_LABEL}: {SCOPE_LABELS[scope]}"


def header_rows(title, scope, source_as_of):
    """A CSV's or XLSX table sheet's opening (label, value) rows (R59, #2324).

    The report's title, the population ``scope`` the request captured, in
    the Families counted choice's words, and the source data's time (an
    aware instant already in the display time zone, or "" when unknown).
    """
    return (
        ("Report", title),
        (str(SCOPE_CHOICE_LABEL), str(SCOPE_LABELS[scope])),
        (SOURCE_AS_OF, source_as_of),
    )


def _label(value):
    """Allow bounded plain branding text, never control characters or markup."""
    if (
        type(value) is not str
        or not value.strip()
        or len(value) > 254
        or any(unicodedata.category(char).startswith("C") for char in value)
    ):
        raise ValueError("Report labels require bounded plain text.")
    return value


def _instant(value):
    """Validate an exact instant without accepting a naive datetime as UTC."""
    if not isinstance(value, datetime) or value.utcoffset() is None:
        raise ValueError("Report timestamps require timezone-aware instants.")


@dataclass(frozen=True)
class ParticipationDay:
    """An exact stored fact, including availability and its own source cutoff."""

    local_date: date
    first_responses: int
    cumulative_responses: int
    cohort_denominator: int
    source_generation: int | None
    source_as_of: datetime | None
    population_available: bool
    pledge_available: bool
    pledge_total: Decimal | None

    def __post_init__(self):
        """Mirror fact invariants before serializing values outside PostgreSQL."""
        validate_day(asdict(self))
        if not (
            self.first_responses <= self.cumulative_responses <= self.cohort_denominator
        ):
            raise ValueError("Report participation counts are inconsistent.")
        if self.population_available:
            if self.source_generation is None or self.source_as_of is None:
                raise ValueError("Available population requires source provenance.")
        elif any(
            value is not None for value in (self.source_generation, self.source_as_of)
        ) or any(
            (self.first_responses, self.cumulative_responses, self.cohort_denominator)
        ):
            raise ValueError("Unavailable population cannot contain observations.")
        if self.pledge_available != (self.pledge_total is not None) or (
            self.pledge_available and not self.population_available
        ):
            raise ValueError("Report pledge availability is inconsistent.")

    @property
    def participation(self):
        """Keep known zero distinct from missing, with the shared percent rule."""
        if not self.population_available:
            return "Unavailable"
        return out_of(Percentage(self.cumulative_responses, self.cohort_denominator))


@dataclass(frozen=True)
class ParticipationDocument:
    """A complete frozen ready generation; no implicit clock or pointer lookups."""

    campaign_id: UUID
    fact_set_id: UUID
    parish_name: str
    campaign_name: str
    population_scope: str
    campaign_timezone: str
    browser_timezone: str
    source_generation: int
    source_as_of: datetime
    submission_watermark: int
    requested_at: datetime
    first_date: date | None
    last_date: date | None
    financial_enabled: bool
    days: tuple[ParticipationDay, ...]
    # The Response dashboard's Summary its export captured when requested
    # (``participation_summary.ParticipationSummary``, #1557); None for an
    # earlier request, one the removed latest-data export (#3902) handed over
    # and the daily email's chart.
    summary: object = None
    # The campaign's end date, from the generation's own configuration: the
    # charts mark the close when the series runs past it, with responses
    # Staff entered after the campaign closed (#2298). None marks nothing.
    end_date: date | None = None
    # Whether the figures count a Testing rehearsal's answers (#3151): the
    # export's files then say so (``testing_files``).
    testing: bool = False
    # When the refresh behind each source generation started (#4248), which an
    # export's file shows as "Source as of" (``documents.with_refresh_starts``).
    # ``source_as_of``, here and in each day, is the promotion time the figures
    # are counted by. None for pages, which show no such line, and for a report
    # email's chart, which names the promotion time in its PNG's metadata only.
    refresh_starts: dict | None = None

    def __post_init__(self):
        """Reject mixed, reordered or incomplete series rather than repairing them."""
        from .participation_summary import ParticipationSummary

        if self.summary is not None and not isinstance(
            self.summary, ParticipationSummary
        ):
            raise ValueError("A report summary must be a captured Summary.")
        if self.end_date is not None and type(self.end_date) is not date:
            raise ValueError("A report end date must be a calendar date.")
        if any(
            not isinstance(value, UUID)
            for value in (self.campaign_id, self.fact_set_id)
        ):
            raise ValueError("Report identity requires canonical UUIDs.")
        _label(self.parish_name)
        _label(self.campaign_name)
        if type(self.population_scope) is not str or self.population_scope not in (
            SCOPE_LABELS
        ):
            raise ValueError("Unknown report population scope.")
        for value in (self.campaign_timezone, self.browser_timezone):
            try:
                if type(value) is not str:
                    raise ValueError("Report timezone must be a name.")
                ZoneInfo(value)
            except (ZoneInfoNotFoundError, ValueError) as error:
                raise ValueError("Report timezone must be an IANA name.") from error
        if (
            type(self.source_generation) is not int
            or not 1 <= self.source_generation < 2**63
            or type(self.submission_watermark) is not int
            or not 0 <= self.submission_watermark < 2**63
            or type(self.financial_enabled) is not bool
        ):
            raise ValueError("Report input cutoffs and flags must have exact types.")
        _instant(self.source_as_of)
        _instant(self.requested_at)
        if type(self.days) is not tuple or any(
            not isinstance(day, ParticipationDay) for day in self.days
        ):
            raise ValueError("Report days must be immutable canonical observations.")
        if not self.days:
            if self.first_date is not None or self.last_date is not None:
                raise ValueError("An empty report cannot claim a displayed interval.")
            return
        if (
            type(self.first_date) is not date
            or type(self.last_date) is not date
            or self.last_date < self.first_date
            or (self.last_date - self.first_date).days + 1 != len(self.days)
        ):
            raise ValueError("Report dates do not describe the complete generation.")
        for index, day in enumerate(self.days):
            if day.local_date != self.first_date + timedelta(days=index):
                raise ValueError("Report dates must be consecutive and sorted.")
            if day.source_generation is not None and (
                day.source_generation > self.source_generation
                or day.source_as_of > self.source_as_of
            ):
                raise ValueError(
                    "Report days cannot exceed their pinned source cutoff."
                )

    @property
    def closed_after(self):
        """How many days run through the end date when later ones follow, or None.

        The days after them hold responses Staff entered after the campaign
        closed (#2298), so every chart draws its "Campaign closed" line
        between day ``closed_after`` and the next. None when the series
        stops at or before the end date (or names none), as it always did
        before the close.
        """
        if (
            self.end_date is None
            or not self.days
            or self.days[-1].local_date <= self.end_date
        ):
            return None
        return (self.end_date - self.days[0].local_date).days + 1

    @property
    def scope_label(self):
        """Use the same human-readable population scope in every output format."""
        return str(SCOPE_LABELS[self.population_scope])

    def shown_as_of(self, source):
        """The "Source as of" of ``source``, this document or one of its days."""
        starts = self.refresh_starts or {}
        return starts.get(source.source_generation, source.source_as_of)

    @property
    def header_rows(self):
        """The CSV's and each XLSX table sheet's header block (R59, #2324).

        Its population is the request's captured scope and its as-of the
        exported generation's source time, in the requester's time zone; a
        Testing rehearsal's also says it is one.
        """
        return header_rows(
            "Family participation",
            self.population_scope,
            self.shown_as_of(self).astimezone(ZoneInfo(self.browser_timezone)),
        ) + testing_files.details(self.testing)

    @property
    def as_of_label(self):
        """Localize instants only; graph calendar dates stay in campaign time."""
        source = dates.format_instant(self.shown_as_of(self), self.browser_timezone)
        requested = dates.format_instant(self.requested_at, self.browser_timezone)
        # No source generation or submission cutoff number: they are
        # internal sequence values, not something a reader can use (#966).
        return f"Source as of {source}\nRequested {requested} ({self.browser_timezone})"


def participation_table(document):
    """Return exact accessible/hover values, with no binary monetary conversion."""
    if not isinstance(document, ParticipationDocument):
        raise TypeError("Rendering requires an immutable participation document.")
    rows = []
    for day in document.days:
        row = {
            "date": day.local_date.isoformat(),
            "scope": document.scope_label,
            "first_responses": day.first_responses
            if day.population_available
            else None,
            "cumulative_responses": (
                day.cumulative_responses if day.population_available else None
            ),
            "cohort_denominator": (
                day.cohort_denominator if day.population_available else None
            ),
            "participation": day.participation,
            "source_as_of": (
                document.shown_as_of(day).astimezone(UTC).isoformat()
                if day.source_as_of is not None
                else None
            ),
        }
        if document.financial_enabled:
            row["pledge_usd"] = (
                format(day.pledge_total, ".2f") if day.pledge_available else None
            )
        rows.append(row)
    return tuple(rows)


def participation_columns(document):
    """The (key, heading) columns the CSV and the XLSX both carry."""
    return COLUMNS + ((PLEDGE_COLUMN,) if document.financial_enabled else ())


def summary_csv_rows(document):
    """The Summary section's CSV cells, one list per row (``participation_summary``).

    Counts are numbers, an amount is its exact decimal text (as the daily
    pledge column's), Data as of is ISO 8601 in the requester's display time
    zone, a share is the page's "41%", and an unknown value is blank.
    """
    from .money import MoneyAmount
    from .participation_summary import share_text

    if document.summary is None:
        return []
    zone = ZoneInfo(document.browser_timezone)
    rows = []
    for group, figure, value, ratio, note in document.summary.rows():
        if isinstance(value, MoneyAmount):
            value = value.canonical
        elif isinstance(value, datetime):
            value = value.astimezone(zone)
        rows.append([group, figure, value, share_text(ratio), note])
    return rows


def participation_csv(document, output):
    """Write the Summary and every daily row as one table, never page slices.

    The CSV is one table of the Response dashboard's sections (#1557; UX
    conventions, "Downloaded files"): a Section column, then the Summary's
    columns, then the daily columns, each row filling only its own
    section's. A document without a captured Summary has daily rows only.
    The file opens with its header block (report, Families counted and
    Source as of rows, then a blank row; R59 on #2324); every other report
    detail lives in the XLSX "Report information" sheet, never as repeated
    CSV columns (#966). Times are ISO 8601 with their offset, in the
    requester's display time zone.
    """
    from .participation_summary import COLUMNS as SUMMARY_COLUMNS
    from .participation_summary import DAILY, SUMMARY

    rows = participation_table(document)
    zone = ZoneInfo(document.browser_timezone)
    columns = participation_columns(document)
    with csv_writer(output) as writer:
        for label, value in document.header_rows:
            writer.writerow([label, csv_cell(value)])
        writer.writerow([])
        writer.writerow(
            ["Section", *SUMMARY_COLUMNS, *(heading for _, heading in columns)]
        )
        blank_daily = [""] * len(columns)
        for cells in summary_csv_rows(document):
            writer.writerow(
                [SUMMARY, *(csv_cell(cell) for cell in cells), *blank_daily]
            )
        blank_summary = [""] * len(SUMMARY_COLUMNS)
        for row in rows:
            if row["source_as_of"] is not None:
                row = row | {
                    "source_as_of": datetime.fromisoformat(
                        row["source_as_of"]
                    ).astimezone(zone)
                }
            writer.writerow(
                [DAILY, *blank_summary, *(csv_cell(row[key]) for key, _ in columns)]
            )
