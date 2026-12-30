"""A Family's contact details for its Additional information item (#1595).

Staff follow up what a Family wrote, so the item page shows the Family's
operational email addresses and phones: the Family record's, then each
active head of household's, the heads the page's Family name lists
(``snapshot_names``). The files of Additional information and Limitations,
from which people call, have the same values in two cells (``add_contacts``,
#4386). One statement reads them, for one Family or all of a file's, from the
snapshot the page or file read its rows from, the way the directory reads
Family head emails, so no schema change was needed. Like that read, it sees
the snapshot whole or not at all: compaction marks a snapshot compacted
before deleting any of its rows, so a statement that sees it uncompacted sees
every row.

The values are operational contact (the reports spec's Ministry change
summary): Administrators and Staff see them whatever ParishSoft's publish
flags say. Only the item page and those two files, which only they may open,
read them. The page's read checks the capability again; a file's reader was
admitted with ``CAMPAIGN_REPORT``, which the same two roles hold and no
Ministry leader does (``test_information_contacts``).
"""

import json

from django.db import connection
from django.utils.translation import gettext_lazy as _

from parishkit.parishsoft import household_order
from parishkit.stewardship.accounts.policy import Capability, allows
from parishkit.stewardship.campaigns.read_guards import ReadUnavailable
from parishkit.stewardship.web.presentation import phone as format_phone

from .directories import INVALID_EMAIL_NOTE

# The two files' columns, right after Family DUID (#4386).
CONTACT_HEADINGS = ("Phones", "Emails")

# The snapshot used, the Families' head lists, their heads' Member rows and
# every contact row of the Families and those heads, in one statement (see the
# module docstring). With ``current``, a snapshot that was compacted gives way to
# the current one. A head list that is not an array names no heads.
_CONTACTS_SQL = """
WITH usable AS (
    SELECT id, started_at FROM stewardship_source_snapshot
    WHERE state='promoted' AND compacted_at IS NULL
), snapshot AS (
    SELECT id, started_at FROM usable
    WHERE id=coalesce((SELECT id FROM usable WHERE id=%(snapshot)s),
        (SELECT snapshot_id FROM stewardship_source_current
         WHERE singleton AND %(current)s))
), families AS (
    SELECT f.source_key,
        CASE WHEN jsonb_typeof(p.canonical::jsonb->'active_head_duids')='array'
        THEN p.canonical::jsonb->'active_head_duids' ELSE '[]'::jsonb END AS heads
    FROM stewardship_snapshot_family f
    JOIN stewardship_source_family p ON p.id=f.payload_id
    WHERE f.snapshot_id=(SELECT id FROM snapshot)
      AND f.source_key=ANY(%(families)s)
), heads AS (
    SELECT m.source_key, p.canonical::jsonb AS value
    FROM stewardship_snapshot_member m
    JOIN stewardship_source_member p ON p.id=m.payload_id
    WHERE m.snapshot_id=(SELECT id FROM snapshot)
      AND m.source_key IN (
        SELECT jsonb_array_elements_text(f.heads) FROM families f)
), contacts AS (
    SELECT c.source_key, p.canonical::jsonb AS value
    FROM stewardship_snapshot_contact c
    JOIN stewardship_source_contact p ON p.id=c.payload_id
    WHERE c.snapshot_id=(SELECT id FROM snapshot)
      AND c.source_key IN (
        SELECT 'family:'||source_key FROM families
        UNION ALL SELECT 'member:'||source_key FROM heads)
)
SELECT (SELECT id FROM snapshot), (SELECT started_at FROM snapshot),
    (SELECT jsonb_object_agg(source_key, heads) FROM families)::text,
    (SELECT jsonb_object_agg(source_key, value) FROM heads)::text,
    (SELECT jsonb_object_agg(source_key, value) FROM contacts)::text
"""

# Each ParishSoft phone the source keeps, as the page names it, in the
# order shown: a Family record has home and primary, a Member home, mobile
# and work.
PHONE_KINDS = {
    "primary": _("Primary"),
    "home": _("Home"),
    "mobile": _("Mobile"),
    "work": _("Work"),
}


def _details(label, contact):
    """One owner's emails and phones, as the page lists them.

    ``emails`` are display texts, an invalid source address marked as the
    directory marks it; ``phones`` are ``(label, value)`` pairs in
    ``PHONE_KINDS`` order. A missing contact record has neither.
    """
    contact = contact or {}
    emails = [
        email["value"]
        if email.get("valid")
        else f"{email['value']} ({INVALID_EMAIL_NOTE})"
        for email in contact.get("emails") or ()
        if email.get("value")
    ]
    phones = contact.get("phones") or {}
    return {
        "label": label,
        "emails": emails,
        "phones": [
            (name, phones[kind])
            for kind, name in PHONE_KINDS.items()
            if phones.get(kind)
        ],
    }


def _owners(family_duid, head_duids, heads, contacts):
    """One Family's owners: its record, then each active head in household order."""
    owners = [_details(_("Family record"), contacts.get(f"family:{family_duid}"))]
    listed = {str(duid): heads[str(duid)] for duid in head_duids if str(duid) in heads}
    for key, member in sorted(
        listed.items(), key=lambda item: household_order(item[1])
    ):
        # Only active heads name the Family, so only they are listed.
        if member.get("active") is not True:
            continue
        name = " ".join(
            part
            for part in (
                (member.get("firstName") or "").strip(),
                (member.get("lastName") or "").strip(),
            )
            if part
        )
        owners.append(
            _details(name or _("Head of household"), contacts.get(f"member:{key}"))
        )
    return owners


def _read(snapshot_id, duids, *, current=False):
    """``(snapshot id, its refresh's start, owners by Family DUID text)``.

    A Family the snapshot doesn't have is left out. All three are None when the
    snapshot was compacted; with ``current`` the current one is then read instead.
    """
    with connection.cursor() as cursor:
        cursor.execute(
            _CONTACTS_SQL,
            {
                "snapshot": str(snapshot_id),
                "current": current,
                "families": sorted(map(str, duids)),
            },
        )
        used, started_at, *texts = cursor.fetchone()
    if used is None:
        return None, None, None
    families, heads, contacts = (json.loads(text or "{}") for text in texts)
    return (
        used,
        started_at,
        {
            duid: _owners(duid, head_duids, heads, contacts)
            for duid, head_duids in families.items()
        },
    )


def family_contacts(principal, snapshot_id, family_duid):
    """The item page's Contact details for one Family, read from ``snapshot_id``.

    Returns ``{"state": "shown", "owners": [...]}``, the Family record first
    and then each active head in household order (each from ``_details``);
    ``{"state": "missing"}`` when the snapshot has no such Family; or
    ``{"state": "unavailable"}`` when the snapshot was compacted or replaced
    before this read (the page's notice then brings the details in by
    itself, #1863, ``web.part_status``). Raises
    ``PermissionError`` for a reader without ``ADDITIONAL_FOLLOWUP``, before
    anything is read.
    """
    if not allows(principal, Capability.ADDITIONAL_FOLLOWUP):
        raise PermissionError("Family contact details are unavailable.")
    used, _started_at, families = _read(snapshot_id, [family_duid])
    if used is None:
        return {"state": "unavailable"}
    if str(family_duid) not in families:
        return {"state": "missing"}
    return {"state": "shown", "owners": families[str(family_duid)]}


def add_contacts(snapshot_id, rows):
    """Give each file row its Family's ``phones`` and ``emails`` cells (#4386).

    The owners and values are the item page's, a line each: "Pat Example
    (Mobile): +1 (555) 555-0100". A cell without a value is empty, as both are for
    a Family that ParishSoft no longer has, whose row says so. ``rows`` are dicts with a
    ``family_duid``; one read serves them all. When ``snapshot_id`` has been
    compacted since the rows were read, the current ParishSoft data is read, as
    for the directory's head emails; returns when its refresh started, so that a
    file can say so, else None. A Family that left in between is then marked, as
    the directory marks it: its row still says that ParishSoft has it.
    """
    if not rows:
        return None
    used, started_at, families = _read(
        snapshot_id, {row["family_duid"] for row in rows}, current=True
    )
    if used is None:
        raise ReadUnavailable("Family contact details are unavailable.")
    newer = str(used) != str(snapshot_id)
    for row in rows:
        owners = families.get(str(row["family_duid"]))
        if owners is None:
            row["phones"] = row["emails"] = "(Not in ParishSoft)" if newer else ""
            continue
        row["phones"] = "\n".join(
            f"{owner['label']} ({kind}): {format_phone(value)}"
            for owner in owners
            for kind, value in owner["phones"]
        )
        row["emails"] = "\n".join(
            f"{owner['label']}: {email}"
            for owner in owners
            for email in owner["emails"]
        )
    return started_at if newer else None


def contact_cells(row):
    """A file row's ``CONTACT_HEADINGS`` cells, once ``add_contacts`` read them."""
    return row.get("phones", ""), row.get("emails", "")
