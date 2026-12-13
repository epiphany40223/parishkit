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
(``information_worklist.worklist_rows``). ``testing_request`` (a report
email's saved copy) and ``testing_document`` (an export) derive every
request of the rehearsal from its answers by the same rule.
"""

from datetime import datetime
from uuid import UUID

from django.core.exceptions import ObjectDoesNotExist
from django.db import connection

from parishkit.stewardship.accounts.sessions import database_now
from parishkit.stewardship.campaigns.models import Campaign
from parishkit.stewardship.campaigns.read_guards import ReadUnavailable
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
# The current ParishSoft data the names come from, as the stored requests'
# selection (stewardship_information_report_v2) names it.
SOURCE = """
SELECT sc.snapshot_id::text, ss.generation, ss.promoted_at
FROM stewardship_campaign c
JOIN stewardship_source_current sc ON sc.singleton
JOIN stewardship_source_snapshot ss ON ss.id=sc.snapshot_id
    AND ss.state='promoted' AND ss.compacted_at IS NULL
WHERE c.id=%(campaign)s
"""
# Each change of a Family's text among its responses in one answers scope,
# stored request or not (the export and a saved report copy, #3151), with the
# change after it, and the Family's surname and whether it is still
# in the campaign as the stored requests' selection reads them. Takes
# %(campaign)s, %(mode)s, %(epoch)s, %(source)s and %(unnamed)s.
DERIVED = """
WITH answers AS (
    SELECT s.id, s.family_id, s.family_version, s.submitted_at,
        coalesce(s.answers->>'additional_information','') AS text,
        lag(coalesce(s.answers->>'additional_information',''),1,'') OVER (
            PARTITION BY s.family_id ORDER BY s.family_version) AS previous
    FROM stewardship_submission s
    WHERE s.campaign_id=%(campaign)s AND s.mode=%(mode)s
        AND s.rehearsal_epoch_id IS NOT DISTINCT FROM %(epoch)s::uuid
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
DERIVED_COLUMNS = (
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


def testing_request(scope, item_id):
    """One of the rehearsal's requests as (disposition, Family id), or None.

    A report email's saved copy asks what became of a request it listed
    (``report_email_copy_views``).
    """
    values = {
        "campaign": scope.campaign_id,
        "mode": scope.response_mode,
        "epoch": scope.rehearsal_epoch_id,
        "unnamed": NAME_NOT_RECORDED,
        # The names, which only the source gives, are not read.
        "source": None,
    }
    with connection.cursor() as cursor:
        cursor.execute(DERIVED, values)
        for row in cursor.fetchall():
            found = dict(zip(DERIVED_COLUMNS, row, strict=True))
            if found["id"] == str(item_id):
                return found["disposition"], found["family_id"]
    return None


def _derived_page(scope, query, *, item_id=None):
    """The rehearsal's requests ``query``'s search matches, newest first.

    ``scope`` is a Testing ``ResponseScope``. With ``item_id`` only that
    request, or ``ObjectDoesNotExist``. The search matches the shown Family
    name, its surname, its DUID and the text, as the stored requests' does.
    The caller has checked who may read them and holds the read guard.
    """
    values = {
        "campaign": scope.campaign_id,
        "mode": scope.response_mode,
        "epoch": scope.rehearsal_epoch_id,
        "unnamed": NAME_NOT_RECORDED,
    }
    with connection.cursor() as cursor:
        cursor.execute(SOURCE, values)
        found = cursor.fetchone()
        if found is None:
            raise ReadUnavailable("Information report inputs are unavailable.")
        source, generation, promoted = found
        cursor.execute(DERIVED, values | {"source": source})
        rows = [
            dict(zip(DERIVED_COLUMNS, row, strict=True)) | UNDECIDED
            for row in cursor.fetchall()
        ]
    if item_id is not None:
        rows = [row for row in rows if row["id"] == str(item_id)]
        if not rows:
            raise ObjectDoesNotExist("Information item is unavailable.")
    for row in rows:
        row["surname"] = row["family_name"]
    result = {
        "metadata": {
            "source_id": source,
            "source_generation": generation,
            "source_as_of": promoted,
        },
        "rows": rows,
    }
    name_families(result)
    search = query.search.lower()
    if search:
        result["rows"] = [
            row
            for row in rows
            if any(
                search in (text or "").lower()
                for text in (
                    row["family_name"],
                    row["surname"],
                    str(row["family_duid"]),
                    row["text"],
                )
            )
        ]
    for row in result["rows"]:
        row["disposition_label"] = DISPOSITIONS[row["disposition"]]
    result["total"] = len(result["rows"])
    return result


# The export's sorts (``information.INFORMATION_SORTING``), each
# ending with the request's id.
SORTS = {
    "newest": ("submitted_at", True),
    "oldest": ("submitted_at", False),
    "name": ("name", False),
    "name_desc": ("name", True),
    "duid": ("family_duid", False),
    "duid_desc": ("family_duid", True),
}


def testing_document(scope, query):
    """The rehearsal's requests ``query`` selects, as an export captures them.

    The shape of the stored requests' capture
    (``stewardship_information_report_v2``): plain JSON values, every row
    with the surname its name leads with, since the file is named later
    from the captured source (``name_families``). The export's filters and
    sort choose the rows as they do there; the page posts no dates (#1888).
    """
    if query.start or query.end:
        raise ValueError("Testing requests are exported without dates.")
    result = _derived_page(scope, query)
    campaign = (
        Campaign.objects.select_related("active_configuration")
        .get(pk=scope.campaign_id)
        .active_configuration
    )
    rows = [
        row
        for row in result["rows"]
        if query.disposition in ("all", row["disposition"])
        and query.needed in ("any", "yes" if row["follow_up_needed"] else "no")
        and query.completed in ("any", "yes" if row["followed_up_at"] else "no")
    ]
    field, down = SORTS[query.sort]

    def order(row):
        """A row's sort value; a Family with no name sorts after the names."""
        if field != "name":
            return row[field]
        missing = row["surname"] is None
        names = (row["surname"] or "", row["family_name"] or "")
        return (missing != down, *(name.lower() for name in names))

    rows.sort(key=lambda row: row["id"])
    rows.sort(key=order, reverse=down)

    def plain(value):
        """A row's value as JSON."""
        if isinstance(value, datetime):
            return value.isoformat()
        return str(value) if isinstance(value, UUID) else value

    return {
        "metadata": {
            "name": campaign.name,
            "timezone": campaign.timezone,
            "source_id": result["metadata"]["source_id"],
            "source_generation": result["metadata"]["source_generation"],
            "source_as_of": result["metadata"]["source_as_of"].isoformat(),
            "observed_at": database_now().isoformat(),
        },
        "total": len(rows),
        "rows": [
            {
                key: plain(value)
                for key, value in (row | {"family_name": row["surname"]}).items()
                if key not in ("surname", "disposition_label", "unstored")
            }
            for row in rows
        ],
    }
