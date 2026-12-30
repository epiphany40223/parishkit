"""Write the archive workbook of a campaign run in this system (#1018 part (a)).

Slice A1 of the campaign-history specification's "Archive export": the
writer and its read, with no page, command or export lifecycle (slice A2
wires those). ``export_archive`` reads one campaign's live submissions and
its ready historical daily facts under a cutoff, builds the sheets of
the archive format through ``workbook.build_workbook``, checks the derived
``daily`` sheet against the fact rows, writes reproducible bytes and reads
them back through the import's reader before returning them.

The work is split so most of it is pure:

- ``read_source`` is the only database read. It runs in one read-only,
  repeatable-read transaction and returns an ``ArchiveSource`` of plain
  values (no ORM objects).
- ``archive_sheets`` turns an ``ArchiveSource`` into metadata and sheet rows,
  ``check_facts`` compares the derived ``daily`` rows with the fact rows, and
  ``write_source`` combines them and runs the read-back.

Every figure follows the format's own rules (``workbook``), so the reader's
consistency checks accept the file by construction; the read-back proves it
for each file actually offered.
"""

import hashlib
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from parishkit.stewardship.campaigns.family_pages import questions
from parishkit.stewardship.campaigns.intervals import local_day
from parishkit.stewardship.reports.facts import FactUnavailable
from parishkit.stewardship.responses.questions import answer_words
from parishkit.stewardship.version import VERSION

from .workbook import (
    ANSWERS_COUNT,
    ANSWERS_VERSION,
    PARISH_ANSWERS,
    SCHEMA,
    SCHEMA_VERSION,
    financial_answer,
    literal_text,
    write_archive,
)

SOURCE_SYSTEM = "ParishKit Stewardship"
SOURCE_FILES = "none (read from the campaign database)"
CONVERTER = f"parishkit {VERSION} archive export"
DEDUP_RULE = (
    "Each Family's latest live submission version counts; earlier versions "
    "stay in submissions."
)
PROVENANCE = (
    "ParishKit Stewardship historical cohort: Families Portal-eligible at any "
    "time through day {day}"
)
# Installments per year of each frequency the Family form offers; the form
# shows annual / periods rounded half up (``responses.financial.installment``).
PERIODS = {"weekly": 52, "monthly": 12, "quarterly": 4, "annual": 1}
# A Ministry name's leading three-digit number, such as "105 Choir".
MINISTRY_CODE = re.compile(r"\s*([0-9]{3})(?![0-9])")
CENT = Decimal("0.01")
CLOSED_STATES = frozenset(("closed", "archived"))


class ArchiveUnavailable(Exception):
    """Nothing can be exported yet: before day 1 has ended, or no respondent."""


class ArchiveWriteRefused(Exception):
    """The written file failed the import's reader; nothing is offered.

    ``problems`` holds the reader's located problems (codes, rules and cells,
    never a cell value), for the log.
    """

    def __init__(self, problems):
        """Keep the located problems; the message names none of them."""
        self.problems = list(problems)
        super().__init__("The written campaign archive failed its read-back.")


@dataclass(frozen=True)
class Version:
    """One live submission version, reduced to what the archive writes.

    ``annual_pledge`` is None when the version holds no financial answer;
    then ``frequency`` and ``cannot_give`` are None too. The latter is also None
    where the form had no such box. ``ministries`` is
    the answer's normalized Ministry choices, and ``ministry_names`` maps a
    chosen Ministry DUID (text) to its name in the version's reviewed
    baseline source snapshot. ``parish_answers`` is, for a Family's last version,
    each of the parish's own questions (#1063) with the answer, in words.
    ``corrected`` says that the pledge is the one parish staff corrected and
    differs from the Family's own answer (#4326).
    """

    family_duid: int
    sequence: int
    submitted_at: datetime
    annual_pledge: Decimal | None
    frequency: str | None
    cannot_give: bool | None
    ministries: dict = field(default_factory=dict)
    ministry_names: dict = field(default_factory=dict)
    parish_answers: tuple = ()
    corrected: bool = False


@dataclass(frozen=True)
class FactDay:
    """One historical fact row, as the archive check compares it."""

    local_date: date
    first_responses: int
    cumulative_responses: int
    cohort_denominator: int
    population_available: bool
    pledge_available: bool
    pledge_total: Decimal | None


@dataclass(frozen=True)
class ArchiveSource:
    """Everything one archive is written from, read under one cutoff."""

    campaign_name: str
    campaign_year: int
    timezone: str
    start_date: date
    cutoff_date: date
    final: bool
    financial: bool
    versions: tuple
    facts: tuple
    converted_at: datetime
    outside_cohort: int = 0
    # The campaign's end date: a submission dated after it was entered by
    # Staff after the campaign closed (late, #2298). None leaves none late.
    end_date: date | None = None

    @property
    def cutoff(self):
        """The cutoff instant: the end of the cutoff date in the campaign's zone."""
        return local_day(self.cutoff_date, self.timezone).interval.end


@dataclass(frozen=True)
class ArchiveFile:
    """A written, read-back archive: its name, bytes and checksum."""

    name: str
    data: bytes
    sha256: str
    families: int
    submissions: int
    ministry_rows: int
    unchecked: dict


def archive_cutoff(state, start_date, end_date, timezone, now):
    """(cutoff date, final) for a campaign at ``now``, or None before day 1 ends.

    The cutoff is the last complete local day (the comparison report's
    comparison day), never today's unfinished day, and never past
    ``end_date``, which the caller passes as the campaign's report end: the
    end date, or the day of the newest response Staff entered after the
    close (#2298). A ``closed`` or ``archived`` campaign's file is final,
    the others' partial. So a campaign closed before its end date gets its
    final file at once, through its last full day, rather than waiting for
    the end date (Administrator decision, 2026-10-13, #1018); once the end
    date has passed, the cutoff is that report end.
    """
    last = min(now.astimezone(ZoneInfo(timezone)).date() - timedelta(days=1), end_date)
    return None if last < start_date else (last, state in CLOSED_STATES)


def archive_name(year, final):
    """The file name the format's convention gives a final or partial archive."""
    return f"stewardship-{year}.xlsx" if final else f"stewardship-{year}-partial.xlsx"


# --- Building the sheets ------------------------------------------------------------


def _ordered(versions):
    """Versions oldest first: submitted_at, then campaign sequence for a tie.

    The format orders rows by time, while the facts pick a Family's latest
    version by campaign sequence. The fact calculation refuses a Family
    whose times contradict its sequence, so the two orders agree; if they
    ever did not, the derived ``daily`` would differ from the facts and
    ``check_facts`` would fail the export rather than offer the file.
    """
    return sorted(versions, key=lambda v: (v.submitted_at, v.sequence))


def _installment(annual, frequency):
    """The per-installment amount the Family form showed, or None."""
    if annual is None or frequency not in PERIODS:
        return None
    periods = PERIODS[frequency]
    cents = int(annual * 100)
    return Decimal((cents + periods // 2) // periods) / 100


def _ministry_rows(key, version):
    """The Ministry join and leave rows of one Family's last version.

    Slots number every person on the form: existing Members in ascending
    Member DUID (the order the form inputs carry), then proposed Members by
    their local key, so a person with no choice still takes a slot.
    """
    choices = version.ministries or {}
    people = [
        (int(duid), entry)
        for duid, entry in sorted(
            (choices.get("members") or {}).items(), key=lambda item: int(item[0])
        )
    ] + [
        (None, entry)
        for _, entry in sorted((choices.get("proposed_members") or {}).items())
    ]
    rows = []
    for slot, (member, entry) in enumerate(people, start=1):
        for response in ("join", "leave"):
            for ministry in (entry or {}).get(response, ()):
                name = version.ministry_names.get(str(ministry)) or ""
                code = MINISTRY_CODE.match(name)
                rows.append(
                    {
                        "family_key": key,
                        "member_slot": slot,
                        "member_id": member,
                        "ministry": str(ministry),
                        "ministry_code": code.group(1) if code else None,
                        "response": response,
                    }
                )
    return rows


def _daily(source, submissions, families):
    """The daily rows, derived from ``submissions`` by the format's rule.

    Day N's figures use each Family's latest answer by the end of day N; a
    blank annual pledge adds nothing. The series runs from day 1 to the day
    of the last submission.
    """
    last_day = submissions[-1]["campaign_day"]
    firsts = Counter(f["first_campaign_day"] for f in families)
    active = source_active_families(source)
    latest, position, running, rows = {}, 0, 0, []
    for day in range(1, last_day + 1):
        while (
            position < len(submissions) and submissions[position]["campaign_day"] <= day
        ):
            row = submissions[position]
            latest[row["family_key"]] = row["annual_pledge"] or Decimal(0)
            position += 1
        running += firsts[day]
        rows.append(
            {
                "campaign_day": day,
                "local_date": source.start_date + timedelta(days=day - 1),
                "first_submissions": firsts[day],
                "cumulative_families": running,
                "cumulative_pct_of_active": running / active,
                "cumulative_pledging_families": sum(v > 0 for v in latest.values()),
                "cumulative_annual_pledged": sum(latest.values(), Decimal(0)),
                "source": "stewardship_daily_fact",
            }
        )
    return rows


def source_active_families(source):
    """The cutoff day's cohort denominator, the archive's active_families."""
    fact = {f.local_date: f for f in source.facts}.get(source.cutoff_date)
    if fact is None or not fact.population_available or fact.cohort_denominator < 1:
        raise FactUnavailable("The cutoff day's population is unavailable.")
    return fact.cohort_denominator


def archive_sheets(source):
    """(families, submissions, daily, ministry_responses) rows of ``source``.

    Raises ``ArchiveUnavailable`` when no Family has responded by the cutoff.
    """
    if not source.versions:
        raise ArchiveUnavailable("No Family has responded by the cutoff.")
    zone = ZoneInfo(source.timezone)

    def when(instant):
        """(instant, local date, campaign day) as the sheets write them."""
        local = instant.astimezone(zone).date()
        return instant, local, (local - source.start_date).days + 1

    ordered = _ordered(source.versions)
    by_family = defaultdict(list)
    for version in ordered:
        by_family[version.family_duid].append(version)
    submissions = []
    for row_id, version in enumerate(ordered, start=1):
        instant, local, day = when(version.submitted_at)
        submissions.append(
            {
                "row_id": row_id,
                "family_key": f"duid:{version.family_duid}",
                "form": "combined",
                "submitted_at": instant,
                "local_date": local,
                "campaign_day": day,
                "annual_pledge": version.annual_pledge,
                "frequency": version.frequency,
                "cannot_give": version.cannot_give,
                "is_last_for_family": by_family[version.family_duid][-1] is version,
                "attributed": True,
            }
        )
    families, ministry = [], []
    for duid in sorted(by_family):
        versions, key = by_family[duid], f"duid:{duid}"
        first, last = versions[0], versions[-1]
        status, annual, frequency, cannot_give = financial_answer(
            {
                "annual_pledge": last.annual_pledge,
                "frequency": last.frequency,
                "cannot_give": last.cannot_give,
            }
        )
        installment = _installment(annual, frequency)
        first_at, first_local, first_day = when(first.submitted_at)
        last_at, last_local, last_day = when(last.submitted_at)
        families.append(
            {
                "family_key": key,
                "family_id": duid,
                "family_id_system": "parishsoft_duid",
                "submission_count": len(versions),
                "first_submitted_at": first_at,
                "first_local_date": first_local,
                "first_campaign_day": first_day,
                "last_submitted_at": last_at,
                "last_local_date": last_local,
                "last_campaign_day": last_day,
                "pledge_status": status,
                "annual_pledge": annual,
                "frequency": frequency,
                "installment_amount": installment,
                "installment_source": None if installment is None else "computed",
                "cannot_give": cannot_give,
            }
        )
        ministry += _ministry_rows(key, last)
    daily = _daily(source, submissions, families)
    return families, submissions, daily, ministry


def parish_answer_rows(source):
    """The ``parish_answers`` rows: each Family's last answers, by Family DUID, then
    in the parish's order of its questions. None when the campaign asked nothing."""
    last = {version.family_duid: version for version in _ordered(source.versions)}
    return [
        {
            "family_key": f"duid:{duid}",
            "question": literal_text(question),
            "answer": literal_text(answer),
        }
        for duid, version in sorted(last.items())
        for question, answer in version.parish_answers
    ]


def check_facts(source, daily):
    """Compare the derived ``daily`` rows with the fact rows; count unchecked days.

    Returns {"population": n, "pledge": m}: days whose fact population or
    pledge total is unavailable, which are left unchecked rather than called
    a disagreement. Raises ``FactUnavailable`` for a missing fact row or a
    disagreement, so the generation is retried and then failed like any
    fact failure, and a file that disagrees with the report is never offered.
    """
    facts = {f.local_date: f for f in source.facts}
    unchecked = {"population": 0, "pledge": 0}
    cumulative = 0
    days = (source.cutoff_date - source.start_date).days + 1
    for number in range(1, days + 1):
        day = source.start_date + timedelta(days=number - 1)
        fact = facts.get(day)
        if fact is None:
            raise FactUnavailable("A fact row the archive needs is missing.")
        row = daily[number - 1] if number <= len(daily) else None
        if row is not None:
            cumulative = row["cumulative_families"]
            first = row["first_submissions"]
        else:
            # After the last submission no fact row may add a response.
            first = 0
        if fact.population_available:
            if (fact.first_responses, fact.cumulative_responses) != (first, cumulative):
                raise FactUnavailable(
                    "The archive's responses disagree with its facts."
                )
        else:
            unchecked["population"] += 1
        if row is None:
            continue
        if fact.pledge_available:
            if fact.pledge_total != row["cumulative_annual_pledged"]:
                raise FactUnavailable("The archive's pledges disagree with its facts.")
        else:
            unchecked["pledge"] += 1
    return unchecked


def _as_of(source):
    """The instant the file describes: the last submission, or the cutoff."""
    if source.final:
        return max(v.submitted_at for v in source.versions).replace(microsecond=0)
    return source.cutoff


def late_submissions(source, submissions):
    """How many ``submissions`` rows were entered after the campaign closed.

    A row dated after the end date is late (#2298): only Staff's Open form
    can submit then, and the Admin pages mark it with the Late chip. Format
    1.0 has no column for that, so the metadata counts the rows and a note
    names the end date they follow.
    """
    if source.end_date is None:
        return 0
    return sum(row["local_date"] > source.end_date for row in submissions)


def corrected_families(source):
    """How many Families have a version whose pledge staff corrected (#4326).

    The sheets carry the pledge in force, so that the totals agree (#2202),
    and format 1.0 has no column that says whose it is. A Family counts
    once, however many of its versions carry the corrected pledge.
    """
    return len({v.family_duid for v in source.versions if v.corrected})


def archive_metadata(
    source, families, submissions, daily, ministry, unchecked, answers=()
):
    """The metadata sheet's (key, value, note) rows; with ``answers``, the
    ``parish_answers`` rows, the file is version 1.1 and counts them."""
    notes = []
    late = late_submissions(source, submissions)
    if late:
        notes.append(
            f"{late} submission(s), the submissions rows dated after "
            f"{source.end_date.isoformat()} (the campaign's end date), were "
            "entered by Staff after the campaign closed (Late); the daily "
            "rows count them on the day they were entered."
        )
    corrected = corrected_families(source)
    if corrected:
        notes.append(
            f"Families whose pledge parish staff corrected: {corrected}. From "
            "the corrected answer on, the pledge columns hold the pledge that "
            "staff entered, even where the Family had answered otherwise, so "
            "that the totals agree with the parish's reports. Where the Family "
            "had checked Cannot contribute and staff entered an amount, "
            "cannot_give is FALSE. A file downloaded from Pledges has the "
            "Family's latest answer beside what staff entered."
        )
    if source.outside_cohort:
        notes.append(
            "Live responses of Families outside the campaign's historical cohort "
            "were left out of every sheet (see count.outside_cohort)."
        )
    if not source.financial:
        notes.append(
            "The campaign collected no pledges (no financial module), so the "
            "pledge columns are blank and the daily pledge totals are zero."
        )
    else:
        if unchecked["pledge"]:
            notes.append(
                f"The pledge total of {unchecked['pledge']} day(s) was unavailable "
                "in the report's facts and was not checked against them."
            )
    if unchecked["population"]:
        notes.append(
            f"The population of {unchecked['population']} day(s) was unavailable "
            "in the report's facts and was not checked against them."
        )
    last = max(v.submitted_at for v in source.versions)
    rows = [
        ("schema", SCHEMA, None),
        ("schema_version", ANSWERS_VERSION if answers else SCHEMA_VERSION, None),
        ("campaign_name", source.campaign_name, None),
        ("campaign_year", source.campaign_year, None),
        ("is_final", source.final, None),
        ("as_of", _as_of(source), None),
        ("timezone", source.timezone, None),
        ("campaign_start_date", source.start_date, None),
        (
            "campaign_last_submission_date",
            last.astimezone(ZoneInfo(source.timezone)).date(),
            None,
        ),
        ("active_families", source_active_families(source), None),
        (
            "active_families_provenance",
            PROVENANCE.format(day=(source.cutoff_date - source.start_date).days + 1),
            None,
        ),
        ("source_system", SOURCE_SYSTEM, None),
        ("source_files", SOURCE_FILES, None),
        ("converted_at", source.converted_at.replace(microsecond=0), None),
        ("converter", CONVERTER, None),
        ("dedup_rule", DEDUP_RULE, None),
        ("count.families", len(families), None),
        ("count.rows_read", len(submissions), None),
        ("count.unattributed_rows", 0, None),
        ("count.ministry_response_rows", len(ministry), None),
    ]
    if answers:
        rows.append((ANSWERS_COUNT, len(answers), None))
    if source.outside_cohort:
        rows.append(("count.outside_cohort", source.outside_cohort, None))
    if late:
        rows.append(("count.late_submissions", late, None))
    if corrected:
        rows.append(("count.corrected_pledges", corrected, None))
    rows += [(f"note.{index:02d}", text, None) for index, text in enumerate(notes, 1)]
    return rows


def write_source(source, *, check, on_timeout=None):
    """Build, check and write ``source``'s archive; read it back; return the file.

    ``check`` is the import's reader entry point (``check.check_archive`` in
    production, which runs the isolated helper with its limits); a refusal
    raises ``ArchiveWriteRefused``.
    """
    families, submissions, daily, ministry = archive_sheets(source)
    unchecked = check_facts(source, daily)
    answers = parish_answer_rows(source)
    metadata = archive_metadata(
        source, families, submissions, daily, ministry, unchecked, answers
    )
    sheets = {
        "families": families,
        "submissions": submissions,
        "daily": daily,
        "ministry_responses": ministry,
    }
    if answers:
        sheets[PARISH_ANSWERS] = answers
    data = write_archive(metadata, sheets, as_of=_as_of(source))
    document = check(data) if on_timeout is None else check(data, on_timeout=on_timeout)
    if not document.get("valid"):
        raise ArchiveWriteRefused(document.get("problems", ()))
    return ArchiveFile(
        archive_name(source.campaign_year, source.final),
        data,
        hashlib.sha256(data).hexdigest(),
        len(families),
        len(submissions),
        len(ministry),
        unchecked,
    )


# --- The database read ------------------------------------------------------------


def _version(row, answer, edit=None, *, box=True, parish_answers=()):
    """A ``Version`` from one submission row and its answer's archive parts.

    ``answer`` is the row of ``stewardship_campaign_archive_answers_v1`` for
    the same version: its frequency, cannot-give box (both None without a
    financial answer), Ministry choices and the chosen Ministries' names.
    ``edit`` is the Family's pledge Edit that the pinned fact set recorded
    (#2202): from the response it reviewed on, the version carries the
    value in force, as the reviewed Family form shows it (the Edit's amount
    and frequency; an edited zero pledge has no frequency and keeps the
    Family's Cannot contribute answer), as the fact rows count it. Without the
    ``box``, on a form whose campaign switched it off (#1063), nobody was asked,
    so ``cannot_give`` is None. ``corrected`` is set only where the Edit
    changes the amount or the frequency: one of the share methods alone
    changes nothing that the archive holds.
    """
    amount, corrected = row["annual_pledge"], False
    if amount is None or answer["cannot_give"] is None:
        annual = frequency = cannot_give = None
    elif edit is not None and row["campaign_sequence"] >= edit.from_sequence:
        annual = edit.annual_pledge.quantize(CENT)
        frequency = edit.frequency
        cannot_give = False if annual > 0 else answer["cannot_give"]
        own = Decimal(amount).quantize(CENT)
        # A zero pledge has no frequency, whatever the answer holds.
        corrected = (annual, frequency) != (own, answer["frequency"] if own else None)
    else:
        annual = Decimal(amount).quantize(CENT)
        frequency = answer["frequency"]
        cannot_give = answer["cannot_give"]
    return Version(
        row["family__family_duid"],
        row["campaign_sequence"],
        row["submitted_at"],
        annual,
        frequency,
        cannot_give if box else None,
        answer["ministries"] if isinstance(answer["ministries"], dict) else {},
        answer["ministry_names"] if isinstance(answer["ministry_names"], dict) else {},
        parish_answers,
        corrected,
    )


def _answers(fact_set_id, cutoff):
    """{campaign sequence: archive parts} of each live answer under the pins.

    The general worker has no grant on the answers column; this definer
    function (frozen migration 0084) returns only the parts the archive
    writes, for the fact set's own campaign and watermark.
    """
    import json

    from django.db import connection

    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT version, frequency, cannot_give, ministries, ministry_names "
            "FROM public.stewardship_campaign_archive_answers_v1(%s, %s)",
            [fact_set_id, cutoff],
        )
        rows = cursor.fetchall()

    def document(value):
        """A jsonb value as Python (psycopg may hand back text)."""
        return json.loads(value) if isinstance(value, str) else value

    return {
        version: {
            "frequency": frequency,
            "cannot_give": cannot_give,
            "ministries": document(ministries),
            "ministry_names": document(names),
        }
        for version, frequency, cannot_give, ministries, names in rows
    }


def _parish_answers(fact_set_id, cutoff):
    """{campaign sequence: (question, answer) pairs} of each Family's last version.

    Only a version whose campaign asked questions of its own (#1063) is there. Like
    ``_answers``, a definer function (frozen migration 0280) hands the worker this
    part alone. Each question is worded by the configuration that the response names,
    not by today's.
    """
    import json

    from django.db import connection

    from parishkit.stewardship.campaigns.models import CampaignConfiguration

    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT version, campaign_configuration, answers "
            "FROM public.stewardship_campaign_archive_questions_v1(%s, %s)",
            [fact_set_id, cutoff],
        )
        rows = cursor.fetchall()
    asked = {
        key: questions(values)
        for key, values in CampaignConfiguration.objects.filter(
            pk__in={configuration for _, configuration, _ in rows}
        ).values_list("id", "values")
    }
    found = {}
    for version, configuration, answers in rows:
        if configuration not in asked:
            raise FactUnavailable("A response's own questions are missing.")
        given = json.loads(answers) if isinstance(answers, str) else answers
        found[version] = tuple(
            (question["words"], answer_words(question, given.get(str(question["id"]))))
            for question in asked[configuration]
        )
    return found


def read_source(fact_set_id, *, cutoff_date, final, converted_at):
    """Read one archive's ``ArchiveSource`` inside the caller's transaction.

    The caller owns a read-only, repeatable-read transaction (``export_archive``
    opens one; the export worker's campaign read guard runs this inside its
    own), so every query below sees one snapshot. ``fact_set_id`` is a ready
    historical fact set holding ``cutoff_date``. The read takes the live
    versions with a campaign sequence up to the fact set's submission
    watermark and submitted before the cutoff, of Families in the historical
    cohort at the cutoff day (the participation graph's respondents). Raises
    ``FactUnavailable`` when the fact set is not a ready historical one,
    lacks the cutoff day, or its watermark does not yet cover every version
    submitted before the cutoff (the export waits), and
    ``ArchiveUnavailable`` when the stewardship year cannot be resolved.
    Each version carries the pledge value in force from the Edits the fact
    set recorded (#2202), so the sheets count what its fact rows count.
    """
    from django.db import connection

    from parishkit.stewardship.archive.imports import ArchiveRefusal, year_from_values
    from parishkit.stewardship.campaigns.credential_models import FamilyCampaign
    from parishkit.stewardship.campaigns.family_pages import boxes_off
    from parishkit.stewardship.campaigns.models import Campaign, CampaignConfiguration
    from parishkit.stewardship.reports.facts import pledge_edits
    from parishkit.stewardship.reports.models import (
        CampaignDailyFact,
        CampaignDailyFactSet,
    )
    from parishkit.stewardship.responses.models import Submission

    if not connection.in_atomic_block:
        raise RuntimeError("The archive read needs its caller's transaction.")
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT current_setting('transaction_isolation'), "
            "current_setting('transaction_read_only')"
        )
        if cursor.fetchone() != ("repeatable read", "on"):
            raise RuntimeError("The archive read needs a read-only snapshot.")
    record = CampaignDailyFactSet.objects.filter(
        pk=fact_set_id, state="ready", population_scope="historical"
    ).first()
    if record is None:
        raise FactUnavailable("The archive needs a ready historical fact set.")
    projection = CampaignConfiguration.objects.get(pk=record.timezone_configuration_id)
    active = (
        Campaign.objects.select_related("active_configuration")
        .get(pk=record.campaign_id)
        .active_configuration
    )
    cutoff = local_day(cutoff_date, projection.timezone).interval.end
    facts = tuple(
        FactDay(
            row.local_date,
            row.first_responses,
            row.cumulative_responses,
            row.cohort_denominator,
            row.population_available,
            row.pledge_available,
            row.pledge_total,
        )
        for row in CampaignDailyFact.objects.filter(
            fact_set=record,
            local_date__gte=projection.start_date,
            local_date__lte=cutoff_date,
        ).order_by("local_date")
    )
    if not facts or facts[-1].local_date != cutoff_date:
        raise FactUnavailable("The fact set does not reach the cutoff day.")
    live = Submission.objects.filter(
        campaign_id=record.campaign_id, mode="live", submitted_at__lt=cutoff
    )
    if live.filter(campaign_sequence__gt=record.submission_watermark).exists():
        raise FactUnavailable("The facts have not yet absorbed every response.")
    generation = (
        CampaignDailyFact.objects.filter(fact_set=record, local_date=cutoff_date)
        .values_list("source_generation", flat=True)
        .get()
    )
    cohort = set(
        FamilyCampaign.objects.filter(
            campaign_id=record.campaign_id,
            first_eligible_at__isnull=False,
            first_eligible_at__lt=cutoff,
            first_eligible_source_generation__lte=generation or 0,
        ).values_list("id", flat=True)
    )
    rows = list(
        live.filter(campaign_sequence__lte=record.submission_watermark).values(
            "family_id",
            "family__family_duid",
            "campaign_sequence",
            "submitted_at",
            "annual_pledge",
        )
    )
    answers = _answers(record.pk, cutoff)
    if set(answers) != {row["campaign_sequence"] for row in rows}:
        # Both reads take the same versions under the same pins and snapshot.
        raise FactUnavailable("The archive's answers disagree with its versions.")
    parish_answers = _parish_answers(record.pk, cutoff)
    last = {
        row["family_id"]: row["campaign_sequence"]
        for row in sorted(
            rows, key=lambda row: (row["submitted_at"], row["campaign_sequence"])
        )
    }
    if not parish_answers.keys() <= set(last.values()):
        # Otherwise the sheet would lack a Family's answers without a word of it.
        raise FactUnavailable("The parish's answers aren't each Family's last.")
    outside = {row["family_id"] for row in rows if row["family_id"] not in cohort}
    edits = pledge_edits(record)
    box = "cannot_give" not in boxes_off(active.values)
    versions = tuple(
        _version(
            row,
            answers[row["campaign_sequence"]],
            edits.get(row["family_id"]),
            box=box,
            parish_answers=parish_answers.get(row["campaign_sequence"], ()),
        )
        for row in rows
        if row["family_id"] in cohort
    )
    try:
        year = year_from_values(active.values)
    except ArchiveRefusal:
        raise ArchiveUnavailable(
            "The campaign's stewardship year cannot be resolved."
        ) from None
    return ArchiveSource(
        campaign_name=active.name,
        campaign_year=year,
        timezone=projection.timezone,
        start_date=projection.start_date,
        cutoff_date=cutoff_date,
        final=final,
        financial=projection.values.get("financial") is not None,
        versions=versions,
        facts=facts,
        converted_at=converted_at,
        outside_cohort=len(outside),
        end_date=projection.end_date,
    )


def export_archive(fact_set_id, *, cutoff_date, final, converted_at, on_timeout=None):
    """The checked archive file of one campaign under the given pins.

    Opens its own read-only, repeatable-read transaction for the read
    (``read_source``), then builds, checks, writes and reads back
    (``write_source``) after it, through the import's isolated reader
    helper. The export worker instead reads under its campaign read guard
    (``reports.archive_exports``).
    """
    from django.db import connection, transaction

    from .check import check_archive

    if connection.in_atomic_block:
        raise RuntimeError("The archive read must start its own transaction.")
    with transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        source = read_source(
            fact_set_id,
            cutoff_date=cutoff_date,
            final=final,
            converted_at=converted_at,
        )
    return write_source(source, check=check_archive, on_timeout=on_timeout)
