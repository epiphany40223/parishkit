"""Additional information written on a Testing form before migration 0238.

A response that changes a Family's Additional information text makes a stored
request (``responses.followup.derive_additional_information``), a Testing one
too since frozen migration 0238 (#3151). A Testing response from before it
made none. Until the Family's next Testing response makes its request, the
Additional information list and a request's page still show such a text, read
from the rehearsal's responses by the same rule and read-only, since there is
no stored request to decide: each response whose text differs from the
Family's response before it, and is not blank, is a request, named by that
response's id. The Family's last such change is current; one a later response
replaced is superseded, and one it cleared is withdrawn.

``unstored`` returns rows shaped as ``information.information_page``'s stored
ones are, each at version 0 and marked ``unstored``, which offers no decision
(``information_worklist.worklist_rows``).
"""

from django.db import connection

from parishkit.stewardship.source.source_status import NAME_NOT_RECORDED

from .information import name_families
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
SELECT c.id::text, c.text,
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
    "notes": "",
    "previously_reported": False,
    "history": [],
    "unstored": True,
}


def unstored(scope, query, source_id, *, item_id=None):
    """The rehearsal's unstored requests ``query``'s search matches, newest first.

    ``scope`` is a Testing ``ResponseScope`` and ``source_id`` the ParishSoft
    data the stored requests were named from. With ``item_id`` only that
    request, if it is one. The search matches the shown Family name, its
    surname, its DUID and the text, as the stored requests' does. The caller
    has checked who may read them and holds the read guard.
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
        rows = [
            dict(zip(COLUMNS, row, strict=True)) | UNDECIDED
            for row in cursor.fetchall()
        ]
    if item_id is not None:
        rows = [row for row in rows if row["id"] == str(item_id)]
    surnames = {row["id"]: row["family_name"] for row in rows}
    name_families({"metadata": {"source_id": source_id}, "rows": rows})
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
    for row in rows:
        row["disposition_label"] = DISPOSITIONS[row["disposition"]]
    return rows
