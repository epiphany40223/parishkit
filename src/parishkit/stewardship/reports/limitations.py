"""Limitations report over effective responses (#247, #970).

The live responses, or, while the site is in Testing mode, the current
rehearsal's (the answers that count now, #3151). A Member's answer is the one
in the Family's latest response that answers for them, which can be an earlier
one (#3497, migration 0259).

Lists Members who cannot participate in ministries, and Families who cannot
attend Mass or prayer services. The report was "Talents and limitations"
until talents were retired (#970); its SQL is
``stewardship_limitations_report_v3`` (migration 0234), with each answer's
key and latest review decision (#1685), which neither lists nor counts the
talents older submissions recorded.

A campaign that doesn't ask about Ministries has the Families' answers only
(#3895): the read leaves the Members out and marks its result
``no_ministries``, and the page and its files then say nothing about them.
"""

import io
import json
import logging
from dataclasses import dataclass, replace
from datetime import datetime

from django.db import connection
from django.utils.datastructures import MultiValueDict

from parishkit.stewardship.accounts.actor_names import actor_text
from parishkit.stewardship.accounts.policy import Capability, allows
from parishkit.stewardship.campaigns.models import Campaign
from parishkit.stewardship.campaigns.read_guards import ReadUnavailable
from parishkit.stewardship.observability import Event, emit_failure
from parishkit.stewardship.pipeline import Stage, cannot_participate_placement
from parishkit.stewardship.source.household import entity_order, member_types
from parishkit.stewardship.source.snapshot_names import name_rows
from parishkit.stewardship.source.source_status import STATUS_HEADING
from parishkit.stewardship.web import dates
from parishkit.stewardship.web.content import bounded_text
from parishkit.stewardship.web.contracts import filters
from parishkit.stewardship.web.exports import csv_cell, csv_writer
from parishkit.stewardship.web.review_worklist import stage_line

from . import testing_files
from .family_links import family_cells
from .information_contacts import CONTACT_HEADINGS, contact_cells
from .information_rendering import xlsx_cell
from .response_metrics import answers_read

# The Show menu's choices: everything, or one of the two limitations.
SHOW_WORDS = frozenset({"any", "cannot_serve", "cannot_attend"})
# The stream's stages, in the order the worklist's Stage filter lists them
# (review pipeline spec, "Cannot participate stream", #1685). An answer the
# Family no longer gives is gone from the report, so there is no History.
STAGES = (Stage.TO_REVIEW, Stage.TO_HANDLE, Stage.IGNORED, Stage.HANDLED)
# Each answer in words, by its kind: the worklist's Family's answer.
ANSWERS = {
    "member": "Cannot participate in any Ministries",
    "proposed_member": "Cannot participate in any Ministries",
    "family": "Cannot attend Mass or prayer services",
    # A Family's cannot_give flag on its $0 pledge (R39 finding 11): listed
    # beside the Limitations answers, but decided on Pledges.
    "cannot_give": "Cannot contribute financially",
}
# Under the stage of an answer that the Family's later responses say nothing about
# (#3497), on the list, the Family's page and Review one at a time, and in the
# files' Stage (#4322).
EARLIER = "From an earlier response."


def proposed_label(name, proposed):
    """A Member's ``name``, marked "(proposed)" when the Family added them.

    One rule for the Limitations downloads and the Family Timeline (#2071),
    so the same answer is never named two ways.
    """
    return name + (" (proposed)" if proposed else "")


# Each download table has its page table's columns, names and order (#932,
# #966): the Members table leads with the Member and Member DUID, as on the
# page, and the Families table names each Family's limitation in its
# Limitation column, in the worklist's words (R39 finding 11), as the Members
# table's Cannot participate column does. ParishSoft status follows the
# Family's name, as the page's badge
# sits beside it: "Not in ParishSoft" with the name blank when the data no
# longer has the Family, otherwise blank (#1216). Who decided, and when, stand
# before the decision's note, named as in the Pledges files (#4322). The
# Family's phones and emails (#4386) are what the page of an Additional
# information request shows: whoever calls works from the file.
MEMBER_HEADINGS = (
    "Member",
    "Member DUID",
    "Family",
    STATUS_HEADING,
    "Family DUID",
    *CONTACT_HEADINGS,
    "Cannot participate in Ministries",
    "Submitted",
    "Stage",
    "Last decision",
    "Last decision at",
    "Note",
)
FAMILY_HEADINGS = (
    "Family",
    STATUS_HEADING,
    "Family DUID",
    *CONTACT_HEADINGS,
    "Limitation",
    "Submitted",
    "Stage",
    "Last decision",
    "Last decision at",
    "Note",
)
# The heading the PDF prints above each part, on every page. The Families'
# names the second kind of answer only while the table has one: a reader
# who may not see those answers isn't told of them (``family_caption``).
MEMBER_CAPTION = "Members who cannot participate in Ministries"
FAMILY_CAPTION = "Families that cannot attend Mass or prayer services"
FAMILY_GIVE_CAPTION = f"{FAMILY_CAPTION}, or cannot contribute financially"
# The PDF's card for one answer (``pdf_design.CardLayout``), titled by the Member
# or the Family: how to reach the Family comes before the answer and its review.
_REVIEW_LINES = (("Stage",), ("Last decision", "Last decision at"), ("Note",))
MEMBER_LINES = (
    ("Family", "Family DUID", STATUS_HEADING),
    CONTACT_HEADINGS,
    ("Cannot participate in Ministries", "Submitted"),
    *_REVIEW_LINES,
)
FAMILY_LINES = (
    (STATUS_HEADING,),
    CONTACT_HEADINGS,
    ("Limitation", "Submitted"),
    *_REVIEW_LINES,
)
PRIVACY = "Sensitive parish report. Share only with authorized recipients."
# The report's name in its files: the PDF title, XLSX headers and properties.
TITLE = "Limitations"


@dataclass(frozen=True, repr=False)
class LimitationsQuery:
    """Identifying search text travels only in CSRF POST bodies."""

    search: str = ""
    show: str = "any"

    @classmethod
    def parse(cls, parameters):
        """Accept only single bounded values; SQL enforces the same closed shape."""
        if type(parameters) is dict:
            parameters = MultiValueDict(
                {key: [value] for key, value in parameters.items()}
            )
        query = cls(**filters(parameters, allowed=set(cls.__dataclass_fields__)))
        bounded_text(query.search)
        if query.show not in SHOW_WORDS:
            raise ValueError("Invalid Limitations filter.")
        return query

    def form_values(self):
        """Values for re-submission and downloads, and the SQL's parameters."""
        return {"search": self.search, "show": self.show}


def _no_ministries(values):
    """Whether a campaign with configuration ``values`` leaves Ministries out."""
    return "ministry" not in (values or {}).get("modules", ())


def no_ministries(campaign_id):
    """Whether the campaign doesn't ask about Ministries: one read (#3895)."""
    return _no_ministries(
        Campaign.objects.values_list("active_configuration__values", flat=True).get(
            pk=campaign_id
        )
    )


def menu_filters(campaign):
    """The selection's parameters for the menu's count of ``campaign``.

    The page's default filters, without the Members' answers where the page
    leaves them out (``limitations_report``), so the two always agree.
    """
    left_out = _no_ministries(campaign.active_configuration.values)
    return LimitationsQuery(show="cannot_attend" if left_out else "any").form_values()


def limitations_report(
    campaign_id, query, principal, *, contributions=True, scope=None
):
    """Read and word the complete report for Admin or Staff.

    ``contributions`` adds the Families that cannot contribute financially
    (``contributions``, R39 finding 11), as the page and its downloads list
    them; a caller that needs only the summary passes False and pays
    nothing for Pledges' read. ``scope`` is the answers read (live ones
    when None, #3151). A campaign without Ministries lists no Member, even
    one who answered in Testing before Ministries were turned off (#3895).
    """
    if not allows(principal, Capability.CAMPAIGN_REPORT):
        raise PermissionError("The Limitations report is unavailable.")
    with connection.cursor() as cursor:
        cursor.execute(
            # The campaign's modules come in the same statement (#3895).
            "SELECT stewardship_limitations_report_v3(%s,%s::jsonb,%s,%s::uuid)"
            "::text, (SELECT cc.values->'modules' FROM stewardship_campaign c "
            "JOIN stewardship_campaign_configuration cc "
            "ON cc.id=c.active_configuration_id WHERE c.id=%s)::text",
            [
                campaign_id,
                json.dumps(query.form_values()),
                *answers_read(scope),
                campaign_id,
            ],
        )
        value = cursor.fetchone()
    if value is None or value[0] is None:
        raise ReadUnavailable("Limitations report inputs are unavailable.")
    result = json.loads(value[0])
    if result.get("unavailable"):
        raise ReadUnavailable("Limitations report inputs are unavailable.")
    result["no_ministries"] = _no_ministries({"modules": json.loads(value[1])})
    if result["no_ministries"]:
        result["members"] = []
        result["summary"]["cannot_serve"] = 0
    # Each Family reads "Squyres, Jeff and Tracy", as in every Admin table
    # (#932), from the snapshot SQL read; the page and its downloads share it.
    source = result["metadata"]["source_id"]
    name_rows(source, result["members"] + result["families"])
    order_members(source, result["members"])
    result = shape_result(result)
    result["contributions"] = (
        cannot_contribute(campaign_id, query, principal, scope=scope)
        if contributions
        else []
    )
    return result


def order_members(source, rows):
    """Put each Family's Members in household order, in place (#3259).

    The selection gives ``rows`` by Family, then Member name; the Families
    keep their places. Each row gains ``place``, its key among its Family's
    subjects (``entity_order``), which the worklist and the review wizard
    sort by too.
    """
    types = member_types(
        source, [row["member_key"] for row in rows if row["kind"] == "member"]
    )
    families = {}
    for row in rows:
        kind, key = row["kind"], row["member_key"]
        row["place"] = entity_order(kind, key, *types.get(key, ()))
        families.setdefault(row["family_duid"], len(families))
    rows.sort(key=lambda row: (families[row["family_duid"]], row["place"]))


def row_count(result):
    """How many rows a read holds: Members', Families' and Cannot contribute's.

    The page's and its download's audit count, so both count alike.
    """
    return (
        len(result["members"])
        + len(result["families"])
        + len(result.get("contributions", []))
    )


def cannot_contribute(campaign_id, query, principal, *, scope=None):
    """The Families that cannot contribute financially, as Limitations rows.

    R39 finding 11: a Family's Cannot contribute financially answer (the
    ``cannot_give`` flag on its $0 pledge) is listed with the Limitations
    answers, but it is decided once, on Pledges, so each row carries its
    Pledges item, stage (``placement``) and last decision, and a link to
    Pledges at that stage (``pledges_url``) instead of any action. Read
    through Pledges' own rows (``pledge_review_views.pledge_rows``) with
    the same search, only for a viewer Pledges admits, only while Show is
    everything (its choices name the two Limitations answers), and none
    while the campaign has no financial module or its read is unavailable.
    A Pledges read that cannot be shaped (its stage disagreeing with its
    selection) leaves the rows out with a logged warning, so a Pledges
    problem never takes Limitations down. ``scope`` is the answers read
    (live ones when None, #3151).
    """
    from django.urls import reverse

    from .pledge_review_views import pledge_rows

    if query.show != "any" or not allows(principal, Capability.FINANCIAL_DETAIL):
        return []
    try:
        rows, _metadata = pledge_rows(
            campaign_id, principal, query.search, scope=scope, amounts=False
        )
    except (PermissionError, ReadUnavailable):
        return []
    except ValueError as error:
        emit_failure(error, event=Event.REPORT_SHAPING_FAILED, level=logging.WARNING)
        return []
    found = []
    for row in rows:
        if not row["cannot_give"]:
            continue
        item = row["item"]
        in_force = item.in_force
        found.append(
            {
                "kind": "cannot_give",
                "member_key": "",
                "family_name": row["family_name"],
                "family_duid": row["family_duid"],
                "submitted_at": row["submitted_at"],
                "pledge_item": str(item.submission_id),
                "version": item.sequence,
                "placement": row["placement"],
                "in_force": in_force,
                "decided_by": row["decided_by"] if in_force else "",
                "decided_at": row["decided_at"] if in_force else None,
                "note": row["note"] if in_force else "",
                "pledges_url": reverse("admin:pledges_to_enter")
                + f"?stage={row['stage']}",
            }
        )
    return found


def shape_result(result):
    """Parse each row's times and place it in its pipeline stage (#1685).

    The stage comes from the answer's latest review decision while it is in
    force (``pipeline.cannot_participate_placement``); the page, its
    downloads and ``pk-admin`` read the same placement.
    """
    for row in result["members"] + result["families"]:
        row["submitted_at"] = datetime.fromisoformat(row["submitted_at"])
        if row.get("decided_at"):
            row["decided_at"] = datetime.fromisoformat(row["decided_at"])
        row["placement"] = cannot_participate_placement(
            decision=row.get("decision"), in_force=bool(row.get("in_force"))
        )
    return result


def at_stage(result, stage):
    """The report with only the answers at ``stage`` (a stage value, or "all").

    The worklist's download applies its Stage filter through here, so the
    file lists what the table shows; the summary counts what is left.
    """
    if stage == "all":
        return result

    def kept(rows):
        """The rows at the stage."""
        return [row for row in rows if row["placement"].stage.value == stage]

    members, families = kept(result["members"]), kept(result["families"])
    return result | {
        "members": members,
        "families": families,
        "contributions": kept(result.get("contributions", [])),
        "summary": {"cannot_serve": len(members), "cannot_attend": len(families)},
    }


def _counted(count, one, many):
    """``count`` with its noun, singular or plural: "1 Family", "2 Families"."""
    return f"{count:,} {one if count == 1 else many}"


def summary_line(result):
    """The PDF frame's counts, by kind of answer (R39 finding 11).

    The Families table also holds the Cannot contribute financially rows,
    so a Family can be listed twice; each kind is counted on its own.
    """
    attend = len(result["families"])
    give = len(result.get("contributions", []))
    line = f"{_counted(attend, 'Family', 'Families')} cannot attend Mass"
    if not result.get("no_ministries"):
        members = _counted(len(result["members"]), "Member", "Members")
        line = f"{members} cannot participate in Ministries; {line}"
    if give:
        line += (
            f"; {_counted(give, 'Family', 'Families')} cannot contribute financially"
        )
    return line + "."


def family_caption(result):
    """The PDF heading of the Families' part, true of every card in it."""
    return FAMILY_GIVE_CAPTION if result.get("contributions") else FAMILY_CAPTION


def iso_time(moment):
    """A response time already in the display zone, as ISO 8601 seconds."""
    return moment.isoformat(timespec="seconds")


def last_decision(row):
    """(who, when, note) of a row's decision while it is in force, for the page
    and its files (#4244, #4322); blank once a later answer broke it."""
    if not row["in_force"]:
        return "", None, ""
    return row["decided_by"] or "", row["decided_at"], row["note"] or ""


def export_tables(result, zone, *, time_text=iso_time):
    """Two plain tables (Members, then Families) with localized timestamps.

    ``time_text`` words each time already placed in
    ``zone``: ISO 8601 for the CSV, the parish's compact date format for the
    PDF. None (the XLSX) keeps it a time, which ``xlsx_cell`` writes as a date
    cell (#4067). Every format reads these same rows (#966).
    """

    def instant(value):
        """Show each time in the requested display timezone; none is blank."""
        if value is None:
            return ""
        local = value.astimezone(zone)
        return local if time_text is None else time_text(local)

    def reviewed(row):
        """Stage, with all that the page says under it and whether the answer is
        Late (#4329), Last decision, Last decision at and Note, in both tables."""
        stage = row["placement"].stage.label
        line = stage_line(
            row["placement"],
            note=EARLIER if row.get("earlier") else "",
            late=bool(row.get("late")),
        )
        by, at, note = last_decision(row)
        return (
            f"{stage}. {line}" if line else stage,
            actor_text(by),
            instant(at),
            note,
        )

    members = [
        (
            proposed_label(row["member_name"], row["proposed"]),
            # A proposed Member has no DUID yet, so its cell is empty.
            "" if row["member_duid"] is None else str(row["member_duid"]),
            *family_cells(row),
            str(row["family_duid"]),
            *contact_cells(row),
            "Yes",
            instant(row["submitted_at"]),
            *reviewed(row),
        )
        for row in result["members"]
    ]
    # The Families' Cannot contribute financially answers are among them, each
    # with its Pledges stage (R39 finding 11), where the page's table has them
    # (``limitation_worklist.in_table_order``).
    families = [
        (
            *family_cells(row),
            str(row["family_duid"]),
            *contact_cells(row),
            ANSWERS[row["kind"]],
            instant(row["submitted_at"]),
            *reviewed(row),
        )
        for row in result.get(
            "family_table", result["families"] + result.get("contributions", [])
        )
    ]
    return members, families


def limitations_csv(result, zone, *, testing=False):
    """One CSV: the Member table, a blank line, then the Family table.

    Only the Family table in a campaign without Ministries (#3895).
    """
    members, families = export_tables(result, zone)
    buffer = io.BytesIO()
    with csv_writer(buffer) as writer:
        testing_files.open_csv(writer, testing)
        if not result.get("no_ministries"):
            writer.writerow(MEMBER_HEADINGS)
            writer.writerows([csv_cell(value) for value in row] for row in members)
            writer.writerow([])
        writer.writerow(FAMILY_HEADINGS)
        writer.writerows([csv_cell(value) for value in row] for row in families)
    return buffer.getvalue()


def report_information(
    members, families, zone, *, parish, campaign, as_of, testing=False
):
    """The XLSX "Report information" rows: what the PDF's page frame states.

    The parish and campaign, the download time ``as_of`` in ``zone`` (a
    native date-time cell), both counts and the privacy line, labeled as
    the response lists' downloads label them. The CSV holds only the two
    tables, as every report's CSV holds only its table (#966). ``members`` is
    None in a campaign without Ministries, which counts none (#3895).
    """
    counted = (
        () if members is None else (("Members in this file", f"{len(members):,}"),)
    )
    return (
        ("Report", TITLE),
        ("Parish", parish),
        ("Campaign", campaign),
        ("Downloaded at", as_of.astimezone(zone)),
        ("Display time zone", zone.key),
        *counted,
        ("Family rows in this file", f"{len(families):,}"),
        ("Privacy", PRIVACY),
        *testing_files.details(testing),
    )


def limitations_xlsx(result, zone, *, parish, campaign, as_of, testing=False):
    """A sheet each for Members and Families, then report information.

    Text is literal and each time a date cell.

    ``parish`` and ``campaign`` are names and ``as_of`` the download time,
    as for ``limitations_pdf``; the "Report information" sheet and the
    workbook's document properties state them. No Members sheet in a campaign
    without Ministries (#3895).
    """
    # Imported here, like the other export writers, to keep web startup light.
    from openpyxl import Workbook

    from .xlsx_design import describe, style_information, style_table

    members, families = export_tables(result, zone, time_text=None)
    sheets = [("Families", FAMILY_HEADINGS, families)]
    if result.get("no_ministries"):
        members = None
    else:
        sheets.insert(0, ("Members", MEMBER_HEADINGS, members))
    book = Workbook()
    book.remove(book.active)
    for title, headings, rows in sheets:
        sheet = book.create_sheet(title)
        for row_number, values in enumerate((headings, *rows), start=1):
            for column, value in enumerate(values, start=1):
                # The shared writer keeps text literal, so a parish-typed "=..."
                # is never a formula, and escapes characters XLSX cannot hold,
                # such as a vertical tab pasted into a ParishSoft name.
                xlsx_cell(sheet, row_number, column, value)
        style_table(sheet, freeze_first_column=True, title=f"{TITLE}: {title}")
    information = book.create_sheet("Report information")
    rows = report_information(
        members,
        families,
        zone,
        parish=parish,
        campaign=campaign,
        as_of=as_of,
        testing=testing,
    )
    for row_number, values in enumerate(rows, start=1):
        for column, value in enumerate(values, start=1):
            xlsx_cell(information, row_number, column, value)
    style_information(information, title=TITLE)
    describe(book, TITLE, created=as_of)
    output = io.BytesIO()
    book.save(output)
    return output.getvalue()


def limitations_pdf(result, zone, *, parish, campaign, as_of, testing=False):
    """A record card for each Member's answer, then for each Family's.

    A card holds its CSV/XLSX headings over ``export_tables``' rows, so the
    three files never disagree (#966); only the times read in the
    parish's compact date format. They were tables until the phones and
    emails came (#4386): thirteen columns don't fit a letter page. The Families'
    cards start on a new page, and every page says what its cards are. The page
    frame names the parish and campaign, the download time ``as_of`` in
    ``zone`` and both counts. The caller lends the parish's date format
    (``dates.using``). A campaign without Ministries has only the Families'
    cards (#3895).
    """
    from .pdf_design import (
        ACCENT_STRONG,
        LABEL_SIZE,
        MARGIN,
        SMALL_PITCH,
        CardLayout,
        PdfFrame,
        draw_record_page,
        escape_note,
        record_pages,
        row_records,
    )

    members, families = export_tables(
        result, zone, time_text=lambda moment: dates.display_text(moment, compact=True)
    )
    shown = [] if result.get("no_ministries") else members
    frame = PdfFrame(
        title=TITLE,
        eyebrow=f"{parish} · {campaign}",
        stamp=f"Downloaded {dates.display_text(as_of.astimezone(zone))} ({zone.key})",
        details=(
            summary_line(result),
            *escape_note((parish, campaign), *shown, *families),
        ),
        notice=PRIVACY,
        note=testing_files.note(testing),
    )
    # The cards lie in a frame two blank detail lines taller, so the caption
    # fits between the header rule and the first card on every page.
    body = replace(frame, details=(*frame.details, "", ""))

    def draw(canvas, page):
        """The caption of the page's part, then its cards."""
        caption, cards = page
        canvas.text(
            MARGIN,
            frame.body_top + SMALL_PITCH,
            caption,
            LABEL_SIZE,
            "bold",
            ACCENT_STRONG,
        )
        draw_record_page(canvas, cards, body)

    # One frame holds both parts and numbers their pages together.
    parts = [
        (
            family_caption(result),
            row_records(
                FAMILY_HEADINGS, families, CardLayout("Family", lines=FAMILY_LINES)
            ),
        )
    ]
    if not result.get("no_ministries"):
        layout = CardLayout("Member", lines=MEMBER_LINES)
        parts.insert(0, (MEMBER_CAPTION, row_records(MEMBER_HEADINGS, members, layout)))
    pages = [
        (caption, page)
        for caption, cards in parts
        for page in record_pages(cards, body)
    ]
    output = io.BytesIO()
    frame.write(output, pages, len(pages), draw, requested_at=as_of)
    return output.getvalue()
