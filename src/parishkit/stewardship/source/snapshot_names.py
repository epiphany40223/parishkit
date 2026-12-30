"""Family names ("Squyres, Tracy and Jeff") read from one source snapshot.

Admin pages that list Families by DUID (the chosen-Families send page, the
"Families on the form now" page, and the reports whose SQL reads only a
surname, through ``name_rows``) name them the way the Family codes directory
does (``family_names.family_heads_name``): the surname, then the active heads
of household. One statement serves any number of Families. The Family
timeline also shows a Family's envelope number, Registration date and ParishSoft
mailing name (``snapshot_family_facts``), read from the same Family rows.

One SQL statement reads the snapshot's state, its Family rows and their heads'
Member rows together. Compaction marks a snapshot compacted and commits before
it deletes any of that snapshot's rows, so a statement that sees the snapshot
uncompacted also sees every one of its rows, and one that sees it compacted
names no Family at all. A caller therefore never mixes full names with
partially reclaimed ones (#932).
"""

import json
from dataclasses import dataclass
from datetime import date, datetime

from django.db import connection

from parishkit.parishsoft import household_order

from .family_names import (
    family_display_name,
    family_heads_name,
    family_last_name,
)
from .snapshot_models import SourceCurrent, SourceSnapshot
from .source_status import NAME_NOT_RECORDED


def current_snapshot():
    """The current ParishSoft snapshot's id, or None before the first load."""
    return SourceCurrent.objects.values_list("snapshot_id", flat=True).first()


def current_data_time():
    """When the refresh behind the current ParishSoft data started, or None.

    The start, as Home's "ParishSoft data as of" is (``source.data_age``): what
    is typed while a refresh runs may be missing. A file reads it before its
    rows, so it never claims newer data than they hold (#4239).
    """
    return SourceCurrent.objects.values_list("snapshot__started_at", flat=True).first()


def with_data_time(metadata):
    """A report selection's ``metadata`` with the data time to show (#4248).

    The SQL selections, and the captures files are made from, hold in
    ``source_as_of`` when their snapshot was promoted, at the end of its
    refresh. A page or file shows when that refresh started, as
    ``current_data_time`` does. The promotion time also finds the snapshot,
    since the Ministry requests selection names it no other way. One query, and
    a new dict: the capture keeps what it holds. Call it only where the time is
    shown, once for the page or file.
    """
    promoted = metadata["source_as_of"]
    if isinstance(promoted, str):
        promoted = datetime.fromisoformat(promoted)
    started = (
        SourceSnapshot.objects.filter(state="promoted", promoted_at=promoted)
        .order_by("started_at")
        .values_list("started_at", flat=True)
        .first()
    )
    return metadata | {"source_as_of": started or promoted}


def refresh_starts(generations):
    """When the refresh behind each source generation started, by generation.

    One query for a whole file, such as the daily figures' (#4248).
    """
    return dict(
        SourceSnapshot.objects.filter(generation__in=generations).values_list(
            "generation", "started_at"
        )
    )


@dataclass(frozen=True)
class FamilyFacts:
    """What the Admin lists show of one snapshot Family besides its DUID.

    ``name`` is the directory's surname-and-heads name; ``envelope`` the
    ParishSoft envelope number (None when the record has none);
    ``mailing_name`` the ParishSoft mailing name, stripped ("" when blank);
    ``registered`` the Registration date (None when there is none, #3306).
    """

    name: str
    envelope: int | None
    mailing_name: str
    registered: date | None = None


def snapshot_family_names(snapshot_id, duids, default=""):
    """Map each requested Family DUID (int) in the snapshot to its display name.

    Heads come from the Family's ``active_head_duids`` in household order, and
    only active Members count, matching the directory SQL. A DUID missing from the
    snapshot is left out; ``default`` names a Family without a surname.
    """
    facts = snapshot_family_facts(snapshot_id, duids, default)
    return {duid: fact.name for duid, fact in facts.items()}


def name_rows(snapshot_id, rows, default=NAME_NOT_RECORDED, *, order=household_order):
    """Rename each row's ``family_name`` to the directory's surname-and-heads name.

    For report rows whose SQL read gives only the Family's surname, so every
    Admin table names a Family the same way (#932). ``rows`` are dicts with
    ``family_duid`` and ``family_name``, renamed in place. A Family missing
    from the snapshot keeps the name it was read with. ``order`` is the heads'
    sort key; only ``name_file_rows`` passes another one.

    Returns True when the rows were renamed, or False when the snapshot has
    been compacted (or is not a promoted snapshot) and every row keeps the
    surname it was read with. The choice is made once for all ``rows``, so
    one table or file never mixes the two forms.
    """
    duids = {row["family_duid"] for row in rows}
    facts = _read_facts(snapshot_id, duids, default, order)
    if facts is None:
        return False
    for row in rows:
        fact = facts.get(row["family_duid"])
        if fact is not None:
            row["family_name"] = fact.name
    return True


def _envelope(value):
    """The envelope number when the record holds a whole number, else None."""
    return value if type(value) is int else None


def snapshot_family_facts(snapshot_id, duids, default=""):
    """Map each requested Family DUID (int) in the snapshot to its ``FamilyFacts``.

    The name follows ``snapshot_family_names``; a DUID missing from the
    snapshot is left out, and a compacted snapshot names no Family.
    """
    if not duids:
        return {}
    return _read_facts(snapshot_id, duids, default) or {}


# The snapshot's state, the requested Family rows and their heads' Member rows,
# read by one statement so they all come from one MVCC view (see the module
# docstring). Payloads are returned as their stored canonical JSON text, the
# same text ``SourceVersion.payload`` decodes. A head list that is not an array
# names no heads rather than failing the read.
_FACTS_SQL = """
WITH snapshot AS (
    SELECT id FROM stewardship_source_snapshot
    WHERE id=%(snapshot)s AND state='promoted' AND compacted_at IS NULL
), families AS (
    SELECT f.source_key, p.canonical
    FROM stewardship_snapshot_family f
    JOIN stewardship_source_family p ON p.id=f.payload_id
    WHERE f.snapshot_id=(SELECT id FROM snapshot) AND f.source_key=ANY(%(keys)s)
), heads AS (
    SELECT m.source_key, p.canonical
    FROM stewardship_snapshot_member m
    JOIN stewardship_source_member p ON p.id=m.payload_id
    WHERE m.snapshot_id=(SELECT id FROM snapshot)
      AND m.source_key IN (
        SELECT jsonb_array_elements_text(
            CASE WHEN jsonb_typeof(f.canonical::jsonb->'active_head_duids')='array'
            THEN f.canonical::jsonb->'active_head_duids' ELSE '[]'::jsonb END
        )
        FROM families f
      )
)
SELECT EXISTS (SELECT 1 FROM snapshot),
    (SELECT json_object_agg(source_key, canonical::json) FROM families)::text,
    (SELECT json_object_agg(source_key, canonical::json) FROM heads)::text
"""


def _read_facts(snapshot_id, duids, default, order=household_order):
    """Read and name the requested Families, or None if the snapshot is unusable.

    None means the snapshot is missing, not promoted, or compacted (even if
    its rows are only partly reclaimed so far); otherwise the result maps each
    requested Family DUID found in the snapshot to its ``FamilyFacts``.
    ``order`` is the heads' sort key.
    """
    if snapshot_id is None:
        return None
    payloads = _read_payloads(snapshot_id, sorted(str(duid) for duid in duids))
    if payloads is None:
        return None
    families = {int(key): value for key, value in payloads[0].items()}
    members = payloads[1]
    names = {}
    for duid, values in families.items():
        listed = [
            members[str(head)] | {"memberDUID": head}
            for head in values.get("active_head_duids") or ()
            if str(head) in members
        ]
        heads = []
        for member in sorted(listed, key=order):
            if member.get("active") is not True:
                continue
            first = (member.get("firstName") or "").strip()
            last = (member.get("lastName") or "").strip()
            heads.append(
                {"first": first, "last": last, "name": f"{first} {last}".strip()}
            )
        mailing = values.get("mailingName")
        names[duid] = FamilyFacts(
            family_heads_name(
                family_display_name(values, default),
                heads,
                recorded=bool(family_last_name(values)),
            ),
            _envelope(values.get("envelopeNumber")),
            mailing.strip() if isinstance(mailing, str) else "",
            date.fromisoformat(values["registrationDate"])
            if values.get("registrationDate")
            else None,
        )
    return names


def _read_payloads(snapshot_id, keys):
    """Run ``_FACTS_SQL``: (Family payloads, head Member payloads) by key, or None.

    None when the snapshot is missing, not promoted or compacted.
    """
    with connection.cursor() as cursor:
        cursor.execute(_FACTS_SQL, {"snapshot": snapshot_id, "keys": keys})
        usable, family_text, head_text = cursor.fetchone()
    if not usable:
        return None
    return json.loads(family_text or "{}"), json.loads(head_text or "{}")


# The "Family names" report detail of a file whose Families ``name_rows``
# named: which of the two forms the whole file uses (#932), the way the
# directory export states "Head emails as of" when it fell back.
FAMILY_NAMES_DETAIL = "Family names"
FAMILY_NAMES_FULL = "Surname, then heads of household"
FAMILY_NAMES_SURNAME = (
    "Surname only: the ParishSoft data this file was captured from has since "
    "been reclaimed"
)


# The metadata key and value by which a selection says that the names it sorts
# by list their heads in household order (frozen migration 0246).
HEADS_ORDER, HOUSEHOLD = "heads_order", "household"


def _captured_order(member):
    """The heads' sort key in a file captured before migration 0246 (#3300).

    Its rows were sorted by names whose heads were in Member DUID order, so a
    late or repeated render names the Families the same way.
    """
    return int(member["memberDUID"])


def name_file_rows(metadata, rows, default=NAME_NOT_RECORDED):
    """Name a file's rows with ``name_rows`` and record which form it used.

    Sets ``metadata["family_names"]`` to the "Family names" detail text, so
    the file states whether every Family is named by surname and heads or,
    when the capture's snapshot has been compacted, by surname alone. The
    heads are in the order the selection sorted by (``HEADS_ORDER``), so a file
    captured before #3300 reads as it did.
    """
    household = metadata.get(HEADS_ORDER) == HOUSEHOLD
    order = household_order if household else _captured_order
    full = name_rows(metadata["source_id"], rows, default, order=order)
    metadata["family_names"] = FAMILY_NAMES_FULL if full else FAMILY_NAMES_SURNAME
