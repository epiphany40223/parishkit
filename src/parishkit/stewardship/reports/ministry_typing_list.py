"""The List for typing: Ministry requests on paper, for ParishSoft (#4306).

After the campaign some people type the accepted requests into ParishSoft from
paper. The queue's own PDF is made for deciding, with a card of up to fifteen lines
for each request. This one is a table of what typing needs, with a box to tick,
drawn as Memberships to renew's PDF is (``pdf_design.Table``).

It is one more format of Export these requests (``ministry_followup_exports``),
which reads the rows, checks the reader and keeps the audit record. Only Staff and
Administrators get it: a Ministry leader doesn't enter anything in ParishSoft and
isn't told what waits for it (#1160).
"""

import io
from typing import NamedTuple

from django.db import connection

from parishkit.stewardship.pipeline import TERMS
from parishkit.stewardship.web import dates
from parishkit.stewardship.web.review_worklist import NOT_SEEN
from parishkit.stewardship.web.tables import fold, name_order

from . import testing_files
from .file_commitment import with_period
from .file_data_age import data_lines
from .ministries import NOT_IN_CAMPAIGN
from .ministry_contacts import current_ministry
from .ministry_documents import new_member_labels
from .ministry_worklist import ministry_to_enter, undone_line
from .pdf_design import (
    TICK_BOX,
    PdfFrame,
    Table,
    draw_table,
    escape_note,
    table_pages,
)
from .renewals import GONE_WORDS

TITLE = "List for typing: Ministry requests"
# Each name before its number, as in every table; then what to do in ParishSoft.
HEADINGS = (
    "Done",
    "Member",
    "Member DUID",
    "Family",
    "Family DUID",
    "Ministry to enter",
    "Request",
    "Current role",
)
WEIGHTS = (2, 7, 4, 7, 3, 7, 5, 4)
# What the site knows of a New Member, by ``Person.state`` (``PEOPLE``). Each stays
# true whatever was typed in ParishSoft and not marked here.
NEW_MEMBER = {
    "undecided": "not accepted in Census changes yet",
    "accepted": "not marked entered yet",
    "entered": "entered, DUID unknown",
    "known": "entered in ParishSoft",
    "": "DUID unknown",
}
# The entry may be there after all, so whoever types looks before typing it again.
TYPED_BEFORE = f"Typed before. {TERMS[NOT_SEEN]}."
UNAVAILABLE = "Unavailable"
SECOND_LINE = "See the other line for this Member."

# What Staff did with the New Member of each request: the state of the person's newest
# change in the same answers, and the Member DUID that a refresh goes by. The DUID is
# found as stewardship_new_member_ministry_held_v1 (0282) finds it, so the paper names
# the Member whose Ministries the refresh then checks: the one typed at the mark in
# force, else the linked one, unless that was typed for another New Member of the
# Family. The web login runs it, on its SELECT on these five tables.
PEOPLE = """
WITH asked AS (
    SELECT r.id, r.entity_key, s.family_id, s.mode, s.rehearsal_epoch_id
    FROM stewardship_ministry_request r
    JOIN stewardship_submission s ON s.id=r.submission_id
    WHERE r.id = ANY(%s::uuid[]) AND r.entity_kind='proposed_member'
), people AS (
    SELECT DISTINCT ON (s.family_id, p.entity_key) s.family_id, p.entity_key, p.id,
        p.version, p.decision, p.execution,
        coalesce(p.submitted_value,'null'::jsonb)='null'::jsonb AS taken_back
    FROM (SELECT DISTINCT family_id, mode, rehearsal_epoch_id FROM asked) a
    JOIN stewardship_submission s ON s.family_id=a.family_id AND s.mode=a.mode
        AND s.rehearsal_epoch_id IS NOT DISTINCT FROM a.rehearsal_epoch_id
    JOIN stewardship_proposed_change p ON p.submission_id=s.id
        AND p.entity_kind='proposed_member' AND p.field='new_member'
        AND p.execution NOT IN ('cancelled','superseded')
    ORDER BY s.family_id, p.entity_key, s.family_version DESC
), entered AS (
    SELECT people.family_id, people.entity_key, mark.member_duid::text AS typed
    FROM people
    LEFT JOIN stewardship_proposal_resolution mark ON mark.proposal_id=people.id
        AND mark.expected_version=people.version-1 AND mark.action='entered'
    WHERE people.execution='resolved_external' AND NOT people.taken_back
)
SELECT asked.id,
    CASE WHEN people.taken_back THEN ''
        WHEN people.execution='resolved_external' THEN 'entered'
        WHEN people.execution<>'pending' THEN ''
        WHEN people.decision='approved' THEN 'accepted'
        WHEN people.decision='unreviewed' THEN 'undecided' ELSE '' END,
    CASE WHEN entered.entity_key IS NOT NULL
        THEN coalesce(entered.typed,link.member_key) END
FROM asked
JOIN people USING (family_id, entity_key)
LEFT JOIN entered USING (family_id, entity_key)
LEFT JOIN stewardship_added_member_link link ON link.family_id=asked.family_id
    AND link.proposed_key=asked.entity_key
    AND NOT EXISTS (SELECT 1 FROM entered other WHERE other.family_id=asked.family_id
        AND other.entity_key<>asked.entity_key AND other.typed=link.member_key)
"""


class Person(NamedTuple):
    """A request's New Member: a ``NEW_MEMBER`` state, and the Member DUID or ""."""

    state: str = ""
    duid: str = ""


def new_people(rows):
    """Each New Member's ``Person`` by request id: one query, none without any."""
    ids = [str(row["id"]) for row in rows if row.get("proposed_id")]
    if not ids:
        return {}
    with connection.cursor() as cursor:
        cursor.execute(PEOPLE, [ids])
        return {
            str(key): Person("known" if duid else state, duid or "")
            for key, state, duid in cursor.fetchall()
        }


def to_type(rows):
    """The ``rows`` still to be typed, Ministry by Ministry and then by Member.

    ``ministry_to_enter`` decides, as for the queue's other files. The Ministry is
    the one in force. The page's own sort doesn't count: whoever types opens one
    Ministry in ParishSoft after the other.
    """
    return sorted(
        (row for row in rows if ministry_to_enter(row)),
        key=lambda row: (
            fold(ministry_to_enter(row)),
            int(current_ministry(row)),
            name_order(row["member_name"], row["member_duid"], str(row["id"])),
        ),
    )


def _ministries(rows, ministries):
    """The names that need their DUID, and the Ministries removed from the campaign.

    ``ministries`` are the campaign's own and those that still have requests. A name
    that two of them share, or that ParishSoft no longer gives, doesn't say which one
    to open.
    """
    named = {ministry["duid"]: ministry["name"] for ministry in ministries}
    named |= {current_ministry(row): ministry_to_enter(row) for row in rows}
    names = [fold(name) for name in named.values()]
    unclear = {name for name in names if names.count(name) > 1}
    removed = {m["duid"] for m in ministries if m.get("in_campaign") is False}
    # This flag is of the Ministry that the Family chose, not of an Edit's.
    removed |= {
        row["ministry_duid"]
        for row in rows
        if row.get("in_campaign") is False and not row.get("reviewed_ministry_name")
    }
    return unclear | {fold("Unavailable Ministry")}, removed


def typing_cells(rows, contacts, asked, day, *, people=None, ministries=()):
    """Each row's cells in ``HEADINGS`` order.

    ``contacts`` are the requests' details (``request_contacts``), of which only a
    leave's role and a New Member's identity are used, ``asked`` is ``asked_again``
    and ``day`` words a time's date. ``people`` are the New Members (``new_people``)
    and ``ministries`` the selection's. A cell also says what would make typing the
    line a mistake: a Member no longer in ParishSoft, how far a New Member is, a
    removed Ministry, a wish the Family took back, an entry made before that no
    refresh found, or a second line for the same Member and Ministry.
    """
    people = people or {}
    unclear, removed = _ministries(rows, ministries)
    details = {row["id"]: contacts.get(row["id"]) or {} for row in rows}
    new_members = new_member_labels(
        [
            {
                "member_name": row["member_name"],
                "member_duid": row["member_duid"],
                "proposed_id": details[row["id"]].get("proposed_id"),
            }
            for row in rows
        ]
    )
    persons = {row["id"]: people.get(str(row["id"]), Person()) for row in rows}
    numbers = {
        row["id"]: str(row["member_duid"] or persons[row["id"]].duid) for row in rows
    }
    entries = [
        (
            numbers[row["id"]] or details[row["id"]].get("proposed_id") or row["id"],
            current_ministry(row),
        )
        for row in rows
    ]
    lines = []
    for row, entry in zip(rows, entries, strict=True):
        found = details[row["id"]]
        gone = row["source_mark"][0] if row.get("source_mark") else ""
        if not row["member_duid"]:
            new = new_members.get(found.get("proposed_id"), "New Member")
            gone = f"{new}: {NEW_MEMBER[persons[row['id']].state]}"
        ministry, duid = ministry_to_enter(row), current_ministry(row)
        if fold(ministry) in unclear:
            ministry = f"{ministry} (DUID {duid})"
        joins = row["action"] == "join"
        request = (
            "Join" if joins else "Leave",
            undone_line(row, asked.get(str(row["id"])), day),
            TYPED_BEFORE if row.get("not_seen") else "",
            SECOND_LINE if entries.count(entry) > 1 else "",
        )
        lines.append(
            (
                TICK_BOX,
                "\n".join(str(part) for part in (row["member_name"], gone) if part),
                numbers[row["id"]],
                row.get("family_name") or str(GONE_WORDS),
                str(row.get("family_duid") or ""),
                f"{ministry}\n{NOT_IN_CAMPAIGN}" if duid in removed else ministry,
                "\n".join(part for part in request if part),
                "" if joins else found.get("current_role") or UNAVAILABLE,
            )
        )
    return lines


def summary_lines(count, left_out):
    """How many requests the list holds, and how many it leaves out, if any."""
    lines = [f"{count:,} {'request' if count == 1 else 'requests'} to type."]
    if left_out:
        words = (
            "other request matches these filters and isn't"
            if left_out == 1
            else "other requests match these filters and aren't"
        )
        lines.append(
            f"{left_out:,} {words} listed: there is nothing to type for "
            f"{'it' if left_out == 1 else 'them'}."
        )
    return lines


def typing_pdf(
    cells,
    zone,
    *,
    parish,
    campaign,
    as_of,
    filters,
    left_out,
    data_as_of,
    privacy,
    period="",
    testing=False,
):
    """The lines (``typing_cells``) as the shared framed table.

    ``as_of`` is the download time, ``filters`` the applied filters in words and
    ``left_out`` how many of the filtered requests need no typing. ``period`` is the
    campaign's ``commitment_period``. The caller lends the parish's date format
    (``dates.using``).
    """
    count, *rest = summary_lines(len(cells), left_out)
    # The period ends the last of these lines, the short one of the data's age. After
    # the filters, as in the other files, it could wrap and push down every page's
    # table: this list's line has the count too.
    *lines, last = f"{count} {filters}", *rest, *data_lines(data_as_of, zone)
    frame = PdfFrame(
        title=TITLE,
        eyebrow=f"{parish} · {campaign}",
        stamp=f"Downloaded {dates.display_text(as_of.astimezone(zone))} ({zone.key})",
        details=(
            *lines,
            with_period(last, period),
            *escape_note((parish, campaign, filters), *cells),
        ),
        notice=privacy,
        note=testing_files.note(testing),
    )
    table = Table.fitted(HEADINGS, cells, WEIGHTS)
    pages = list(table_pages(table, cells, frame))
    output = io.BytesIO()
    frame.write(output, pages, len(pages), draw_table(table, frame), requested_at=as_of)
    return output.getvalue()
