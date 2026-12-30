"""Additional information's Testing requests, read as live ones are (#3151).

A response that changes a Family's Additional information text makes a stored
request (``responses.followup.derive_additional_information``), a Testing one
too since frozen migration 0238. So everything that lists a rehearsal's
requests reads them as Production reads the live ones: the rehearsal's stored
requests, with their decisions (``stewardship_information_report_v3``; a
report email's ``stewardship_report_email_requests_v3``), and beside them the
texts a Testing response sent before 0238, which made none.

Until the Family's next Testing response makes its request, such a text is
read from the rehearsal's responses by the same rule and read-only, since
there is no stored request to decide: each response whose text differs from
the Family's response before it, and is not blank, is a request, named by
that response's id. The Family's last such change is current; one a later
response replaced is superseded, and one it cleared is withdrawn. Only a
Family with no stored request in the rehearsal has such texts.

``unstored`` returns those texts as rows shaped as
``information.information_page``'s stored ones are, each at version 0 and
marked ``unstored``, which offers no decision
(``information_worklist.worklist_rows``). ``testing_request`` names one
request for a report email's saved copy, and ``testing_document`` is an
export's capture of both kinds.
"""

import heapq
import json
from datetime import datetime
from uuid import UUID

from django.db import connection

from parishkit.stewardship.campaigns.read_guards import ReadUnavailable
from parishkit.stewardship.responses.models import AdditionalInformationItem
from parishkit.stewardship.source.snapshot_names import name_rows
from parishkit.stewardship.source.source_status import NAME_NOT_RECORDED

from .weekly_presentation import DISPOSITIONS

# Each change of a Family's text among its responses in one answers scope, for
# the Families with no stored request in it, with the change after it, and
# the Family's surname and whether it is still in the campaign as the stored
# requests' selection (stewardship_information_report_v3) reads them. Takes
# %(campaign)s, %(mode)s, %(epoch)s, %(source)s and %(unnamed)s.
CHANGES = """
WITH answers AS (
    SELECT s.id, s.family_id, s.family_version, s.submitted_at,
        coalesce(s.answers->>'additional_information','') AS text,
        lag(coalesce(s.answers->>'additional_information',''),1,'') OVER (
            PARTITION BY s.family_id ORDER BY s.family_version) AS previous
    FROM stewardship_submission s
    WHERE s.campaign_id=%(campaign)s AND s.mode=%(mode)s
        AND s.rehearsal_epoch_id IS NOT DISTINCT FROM %(epoch)s::uuid
        AND NOT EXISTS (
            SELECT 1 FROM stewardship_additional_information i
            JOIN stewardship_submission o ON o.id=i.submission_id
            WHERE o.family_id=s.family_id AND o.mode=s.mode
                AND o.rehearsal_epoch_id IS NOT DISTINCT FROM s.rehearsal_epoch_id)
), changes AS (
    SELECT a.*, lead(a.id) OVER w AS next_id, lead(a.text) OVER w AS next_text
    FROM answers a WHERE a.text<>a.previous
    WINDOW w AS (PARTITION BY a.family_id ORDER BY a.family_version)
)
SELECT c.id::text, c.family_id, c.text,
    CASE WHEN c.next_id IS NULL THEN 'current_actionable'
        WHEN c.next_text='' THEN 'withdrawn' ELSE 'superseded' END,
    CASE WHEN c.next_text<>'' THEN c.next_id::text END,
    c.submitted_at, i.family_duid,
    CASE WHEN p.id IS NOT NULL THEN
        stewardship_family_surname_v1(p.canonical::jsonb, %(unnamed)s) END,
    CASE WHEN jsonb_typeof(p.canonical::jsonb->'portal_eligible')='boolean'
        THEN (p.canonical::jsonb->'portal_eligible')::boolean END
FROM changes c
JOIN stewardship_family_campaign i ON i.id=c.family_id
LEFT JOIN stewardship_snapshot_family m
    ON m.snapshot_id=%(source)s::uuid AND m.source_key=i.family_duid::text
LEFT JOIN stewardship_source_family p ON p.id=m.payload_id
WHERE c.text<>''
ORDER BY c.submitted_at DESC, c.family_version DESC, c.id
"""
COLUMNS = (
    "id",
    "family_id",
    "text",
    "disposition",
    "replacement_id",
    "submitted_at",
    "family_duid",
    "family_name",
    "active",
)
# What a stored request's Staff decisions would fill in, none made yet.
UNDECIDED = {
    "version": 0,
    "follow_up_needed": False,
    "followed_up_at": None,
    "followed_up_by_id": None,
    "completed_by": "",
    "review_decision": None,
    "decided_at": None,
    "decided_by": None,
    "notes": "",
    "previously_reported": False,
    "history": [],
    "unstored": True,
}


def changes(scope, source_id):
    """Every text without a stored request in ``scope``, newest first.

    Plain rows of ``COLUMNS``, the Family's id included, named from the
    ParishSoft data ``source_id`` (none when None).
    """
    with connection.cursor() as cursor:
        cursor.execute(
            CHANGES,
            {
                "campaign": scope.campaign_id,
                "mode": scope.response_mode,
                "epoch": scope.rehearsal_epoch_id,
                "source": source_id,
                "unnamed": NAME_NOT_RECORDED,
            },
        )
        return [dict(zip(COLUMNS, row, strict=True)) for row in cursor.fetchall()]


def matched(scope, query, source_id, *, item_id=None):
    """The unstored rows ``query``'s search matches, and each one's surname.

    Each row is named as the page shows it (``name_rows``); the surname
    SQL read is returned beside them by row id, since the search matches it
    too and an export keeps it.
    """
    rows = [
        {key: value for key, value in row.items() if key != "family_id"} | UNDECIDED
        for row in changes(scope, source_id)
        if item_id is None or row["id"] == str(item_id)
    ]
    surnames = {row["id"]: row["family_name"] for row in rows}
    name_rows(source_id, rows)
    search = query.search.lower()
    if search:
        rows = [
            row
            for row in rows
            if any(
                search in (text or "").lower()
                for text in (
                    row["family_name"],
                    surnames[row["id"]],
                    str(row["family_duid"]),
                    row["text"],
                )
            )
        ]
    return rows, surnames


def unstored(scope, query, source_id, *, item_id=None):
    """The rehearsal's unstored requests ``query``'s search matches, newest first.

    ``scope`` is a Testing ``ResponseScope`` and ``source_id`` the ParishSoft
    data the stored requests were named from. With ``item_id`` only that
    request, if it is one. The search matches the shown Family name, its
    surname, its DUID and the text, as the stored requests' does. The caller
    has checked who may read them and holds the read guard.
    """
    rows, _surnames = matched(scope, query, source_id, item_id=item_id)
    for row in rows:
        row["disposition_label"] = DISPOSITIONS[row["disposition"]]
    return rows


def testing_request(scope, item_id):
    """One of the rehearsal's requests as (disposition, Family id), or None.

    A report email's saved copy asks what became of a request it listed
    (``report_email_copy_views``): a stored request of the rehearsal, read
    as a live one is, or else a text sent before migration 0238, named by
    its response.
    """
    found = (
        AdditionalInformationItem.objects.filter(
            pk=item_id,
            submission__campaign_id=scope.campaign_id,
            **{f"submission__{key}": value for key, value in scope.answers.items()},
        )
        .values_list("disposition", "submission__family_id")
        .first()
    )
    if found is not None:
        return found
    for row in changes(scope, None):
        if row["id"] == str(item_id):
            return row["disposition"], row["family_id"]
    return None


def plain(value):
    """A row's value as JSON."""
    if isinstance(value, datetime):
        return value.isoformat()
    return str(value) if isinstance(value, UUID) else value


def testing_document(scope, query, *, history):
    """The rehearsal's requests ``query`` selects, as an export captures them.

    A live export's capture is ``stewardship_information_report_v3``'s
    document of the live requests; this is the same selection of the
    rehearsal's stored requests, with their decisions and, with
    ``history``, their earlier versions. The texts sent before migration
    0238 (``matched``) join them as they join the list: chosen by the
    export's filters, and placed among the stored ones by its sort, which
    keeps SQL's order of those. Plain JSON values, each unstored row with
    the surname its name leads with, since the file is named later from the
    captured source (``name_families``). The page posts no dates (#1888).
    """
    if query.start or query.end:
        raise ValueError("Testing requests are exported without dates.")
    parameters = {"filters": query.form_values(), "history": history}
    # The texts first, then the stored requests: a Family whose next Testing
    # response commits between the two reads is then in both, which the
    # capture refuses (a retry reads it again), never in neither. Each read
    # sees the data committed when it starts (READ COMMITTED).
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT snapshot_id FROM stewardship_source_current WHERE singleton"
        )
        source = cursor.fetchone()
    source_id = None if source is None else str(source[0])
    rows, surnames = matched(scope, query, source_id)
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT stewardship_information_report_v3"
            "(%s,%s::jsonb,%s,%s::uuid,NULL,NULL)::text",
            (
                scope.campaign_id,
                json.dumps(parameters),
                scope.response_mode,
                scope.rehearsal_epoch_id,
            ),
        )
        value = cursor.fetchone()
    if value is None or value[0] is None:
        raise ReadUnavailable("Information report inputs are unavailable.")
    stored = json.loads(value[0])
    if stored["metadata"]["source_id"] != source_id:
        # New ParishSoft data was promoted between the reads: the two kinds
        # would be named from different data.
        raise ReadUnavailable("Information report inputs changed.")
    earlier = [
        {
            key: plain(value)
            for key, value in (row | {"family_name": surnames[row["id"]]}).items()
            if key != "unstored"
        }
        for row in rows
        # No decision: never To handle, and never completed.
        if query.disposition in ("all", row["disposition"])
        and query.needed in ("any", "no")
        and query.completed in ("any", "no")
    ]
    field, down = {
        "newest": ("submitted_at", True),
        "oldest": ("submitted_at", False),
        "name": ("family_name", False),
        "name_desc": ("family_name", True),
        "duid": ("family_duid", False),
        "duid_desc": ("family_duid", True),
    }[query.sort]

    def order(row):
        """A row's sort value, as SQL orders the stored rows.

        A Family with no name sorts after the names, and before them in a
        descending sort, where PostgreSQL puts NULLs first.
        """
        if field == "submitted_at":
            return datetime.fromisoformat(row[field])
        if field == "family_duid":
            return row[field]
        return (row[field] is None, (row[field] or "").lower())

    earlier.sort(key=lambda row: row["id"])
    earlier.sort(key=order, reverse=down)
    merged = list(heapq.merge(stored["rows"], earlier, key=order, reverse=down))
    return {"metadata": stored["metadata"], "total": len(merged), "rows": merged}
