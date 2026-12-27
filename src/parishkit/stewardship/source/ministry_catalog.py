"""ParishSoft Ministry catalog changes between promoted snapshots (#342).

Ministries are keyed by DUID, and only a full refresh re-reads the catalog.
When staging validates a corpus that has a base snapshot, it compares the two
catalogs by DUID and keeps the differences in the new snapshot's cursor under
``ministry_catalog``, next to the changed-record counts (#242). The web role
can already read that column, manifests survive compaction, and the SQL
completion guard checks only its own cursor keys, so this needs no schema,
grant or operational-event change (the event list is a SQL constraint, frozen
for launch). The Admin home page reads those records back for a notice.

The record is display-only. It never changes a campaign's Ministry
selections or anything a Family sees.
"""

import json
import logging
from datetime import timedelta

from django.db import connection, transaction

from parishkit.stewardship.observability import Event, emit_failure

from .catalog_names import clean_ministry_name
from .snapshot_models import SourceCurrent, SourceSnapshot
from .version_models import SnapshotMinistry

CURSOR_KEY = "ministry_catalog"
KINDS = ("added", "removed", "renamed")
# Each list keeps this many entries; the counts always hold the full number.
MAX_LISTED = 50
# The home page shows changes from refreshes promoted this recently, at most
# this many refreshes. Full refreshes run daily, so a week of them fits.
# The panel's heading says "in the past 7 days" (ministry-catalog-notice.html).
WINDOW = timedelta(days=7)
MAX_REFRESHES = 5
# Campaign states whose Ministries the notice marks and lists when missing. A
# closed campaign's requests are still being decided (#3801), but its
# selections never change, so the notice then offers no way to change them.
CHANGEABLE_STATES = frozenset({"draft", "scheduled", "active"})
NOTICE_STATES = CHANGEABLE_STATES | {"closed"}


def _name(duid, raw):
    """The display name, cleaned by the same rule as every Ministry page.

    Uses the non-logging cleaner: a staging comparison or a dashboard read
    is not a place to repeat the repaired-name warning.
    """
    return clean_ministry_name(duid, raw)[0]


def catalog_names(snapshot_id):
    """Map each Ministry DUID in one snapshot to its raw ParishSoft name."""
    rows = SnapshotMinistry.objects.filter(snapshot_id=snapshot_id).values_list(
        "source_key", "payload__canonical"
    )
    return {int(key): json.loads(text).get("name") for key, text in rows}


def configured_organization(document):
    """The ParishSoft organization a configuration names (a string), or None."""
    return next(
        (
            row["values"]["settings"]["organization_id"]
            for row in document["sections"].get("integrations", [])
            if row["values"]["kind"] == "parishsoft"
        ),
        None,
    )


def last_names(model, organization_id, duids):
    """Map each DUID to its raw name in the latest promoted snapshot that had it.

    ``model`` is ``SnapshotMinistry`` or ``SnapshotFund``. One query for all of
    them, and none without an organization or a DUID; a DUID no kept snapshot
    has is left out. Names are read through the snapshot, not the version rows:
    versions are content-addressed and reused, so after a rename A, B, then A
    the newest version row would say B.
    """
    if organization_id is None or not duids:
        return {}
    # Earliest promotion first, so each DUID keeps its latest name.
    rows = (
        model.objects.filter(
            snapshot__organization_id=organization_id,
            snapshot__promoted_at__isnull=False,
            source_key__in=[str(duid) for duid in duids],
        )
        .order_by("snapshot__promoted_at")
        .values_list("source_key", "payload__canonical")
    )
    return {int(key): json.loads(text).get("name") for key, text in rows}


def catalog_changes(before, after):
    """Compare two ``{duid: raw name}`` catalogs; None when nothing changed.

    Added and removed entries carry the name from the catalog that has the
    DUID; renamed entries carry both. Names are compared after cleaning, so a
    change the Admin could not see (such as trailing spaces) is not reported.
    Lists are in DUID order and capped at ``MAX_LISTED``; ``counts`` holds the
    full totals.
    """
    names_before = {duid: _name(duid, raw) for duid, raw in before.items()}
    names_after = {duid: _name(duid, raw) for duid, raw in after.items()}
    found = {
        "added": [
            {"duid": duid, "name": names_after[duid]}
            for duid in sorted(names_after.keys() - names_before.keys())
        ],
        "removed": [
            {"duid": duid, "name": names_before[duid]}
            for duid in sorted(names_before.keys() - names_after.keys())
        ],
        "renamed": [
            {"duid": duid, "before": names_before[duid], "name": names_after[duid]}
            for duid in sorted(names_before.keys() & names_after.keys())
            if names_before[duid] != names_after[duid]
        ],
    }
    if not any(found.values()):
        return None
    return {
        "counts": {kind: len(found[kind]) for kind in KINDS},
        **{kind: found[kind][:MAX_LISTED] for kind in KINDS},
    }


def record_changes(snapshot):
    """The catalog changes against the snapshot's base, or None.

    None for a first load (no base), for a delta, for an unchanged catalog,
    and on any failure: like the changed-record counts, this is display-only
    and must never fail a refresh. A delta copies its base's catalog, so it
    can never differ; skipping it keeps two catalog reads off the global work
    lock every 15 minutes. A failure (confined to a savepoint so the caller's
    transaction stays usable) logs a classified WARNING with no exception
    text, naming this comparison so it is told apart from the change counts.
    """
    if snapshot.base_id is None or snapshot.kind != "full":
        return None
    try:
        with transaction.atomic():
            return catalog_changes(
                catalog_names(snapshot.base_id), catalog_names(snapshot.pk)
            )
    except Exception as error:
        emit_failure(
            error,
            event=Event.REPORT_SHAPING_FAILED,
            level=logging.WARNING,
            task_id=snapshot.task_id,
            shaping="ministry_catalog",
        )
        return None


def _entries(record, kind, selected):
    """One kind's listed entries, marked when the current campaign uses them."""
    rows = []
    for row in record.get(kind) or []:
        entry = {
            "duid": row["duid"],
            "name": row["name"],
            "in_campaign": row["duid"] in selected,
        }
        if kind == "renamed":
            entry["before"] = row["before"]
        rows.append(entry)
    return rows


# The home page's one read for the notice: the recorded changes of the most
# recent promoted snapshots in the window, and the current catalog's rows for
# the campaign's selected DUIDs that are still in it (none when the array
# is empty). The page
# has a fixed query budget, so both ride on one statement; each row says which
# part it came from. Both parts use only columns the web role already reads.
NOTICE_SQL = f"""
SELECT 'refresh', recent.promoted_at, recent.generation, recent.record, NULL
FROM (
    SELECT promoted_at, generation, (cursor->'{CURSOR_KEY}')::text AS record
    FROM {SourceSnapshot._meta.db_table}
    WHERE state = 'promoted' AND promoted_at >= %s AND cursor ? '{CURSOR_KEY}'
    ORDER BY promoted_at DESC, generation DESC
    LIMIT {MAX_REFRESHES}
) AS recent
UNION ALL
SELECT 'ministry', NULL, NULL, membership.source_key, NULL
FROM {SnapshotMinistry._meta.db_table} AS membership
WHERE membership.snapshot_id = (
    SELECT snapshot_id FROM {SourceCurrent._meta.db_table}
) AND membership.source_key = ANY(%s)
"""


def _read(now, selected):
    """Run the notice's one query; return recent records and present DUIDs.

    Records are ``(promoted_at, generation, record)`` newest first; the
    present DUIDs are the selected ones still in the current catalog.
    """
    with connection.cursor() as cursor:
        cursor.execute(
            NOTICE_SQL, [now - WINDOW, [str(duid) for duid in sorted(selected)]]
        )
        rows = cursor.fetchall()
    records = sorted(
        (
            (promoted_at, generation, json.loads(text))
            for part, promoted_at, generation, text, _ in rows
            if part == "refresh"
        ),
        key=lambda row: row[:2],
        reverse=True,
    )
    present = {int(key) for part, _, _, key, _ in rows if part == "ministry"}
    return records, present


def _refreshes(records, selected):
    """Shape recorded changes for the page, marking campaign Ministries."""
    refreshes = []
    for promoted_at, _, record in records:
        counts = record.get("counts", {})
        refresh = {"promoted_at": promoted_at, "more": {}}
        for kind in KINDS:
            refresh[kind] = _entries(record, kind, selected)
            refresh["more"][kind] = max(0, counts.get(kind, 0) - len(refresh[kind]))
        refreshes.append(refresh)
    return refreshes


def _others(refreshes, missing):
    """The refreshes without what the notice already names (#3885).

    A missing campaign Ministry leaves every list, also when it was renamed
    first, or came back for a while, which would read as if it were there. A
    refresh with nothing left to show is left out. ``more`` was counted
    against the lists as recorded, so it still says how many entries the
    record doesn't name.
    """
    named = {row["duid"] for row in missing}
    kept = []
    for refresh in refreshes:
        left = refresh | {
            kind: [row for row in refresh[kind] if row["duid"] not in named]
            for kind in KINDS
        }
        if any(left[kind] or left["more"][kind] for kind in KINDS):
            kept.append(left)
    return kept


def _missing(selected, present, removed_names, configuration):
    """The campaign's selected Ministries no longer in the current catalog.

    ``present`` holds the selected DUIDs still in the current catalog. A
    missing Ministry's last known name comes from a recent removal record
    when there is one, else from ``last_names``, as on Campaign settings
    (#3774), else it is the "Ministry <DUID>" fallback.

    A Ministry name is an opaque string (#971): nothing here, or anywhere,
    reads meaning into a prefix such as a number, a letter or "X-", since
    those are one parish's naming conventions, not ParishSoft's.
    """
    gone = sorted(selected - present)
    unnamed = [duid for duid in gone if duid not in removed_names]
    known = {}
    if unnamed:
        document = configuration.active_configuration.canonical_document
        organization = configured_organization(document)
        known = last_names(SnapshotMinistry, organization, unnamed)
    return [
        {"duid": duid, "name": removed_names.get(duid) or _name(duid, known.get(duid))}
        for duid in gone
    ]


def missing_ministries(configuration, campaign):
    """The current campaign's Ministries that ParishSoft no longer lists.

    ``{"duid", "name"}`` rows in DUID order, read now against the current
    snapshot, which the caller has found to be the configured parish's: Go
    live names them where they block it (#4019).
    """
    present = SnapshotMinistry.objects.filter(
        snapshot_id__in=SourceCurrent.objects.values("snapshot_id")
    ).values_list("source_key", flat=True)
    return _missing(
        selected_ministries(configuration, campaign),
        {int(key) for key in present},
        {},
        configuration,
    )


def selected_ministries(configuration, campaign):
    """The current campaign's selected Ministry DUIDs, until it is archived.

    Read from the applied configuration document the dashboard already holds,
    so it costs no query. Empty without a current campaign.
    """
    if campaign is None or campaign.state not in NOTICE_STATES:
        return frozenset()
    document = configuration.active_configuration.canonical_document
    for row in document["sections"].get("campaigns", []):
        if row["id"] == str(configuration.current_campaign_id):
            return frozenset(row["values"].get("ministry_duids", []))
    return frozenset()


def catalog_notice(configuration, campaign, now, *, promoted):
    """The Admin home page's Ministry catalog notice, or None when there is none.

    ``promoted`` says whether a source snapshot is current; without one there
    is no catalog to compare with. Costs one query, and one more while a
    missing Ministry has no recent removal record to name it.

    Entries are marked "in the current campaign", and the campaign's missing
    Ministries listed, until that campaign is archived
    (``selected_ministries``). ``campaign_id`` is set only while its
    selections can still change, which a closed campaign's never do; Home's
    Needs attention counts the missing Ministries only then (#3885).
    ``refreshes`` are the other changes: they leave out every change of a
    Ministry that ``missing`` names.
    """
    if not promoted:
        return None
    selected = selected_ministries(configuration, campaign)
    records, present = _read(now, selected)
    refreshes = _refreshes(records, selected)
    removed_names = {
        row["duid"]: row["name"]
        for refresh in reversed(refreshes)
        for row in refresh["removed"]
    }
    missing = _missing(selected, present, removed_names, configuration)
    if not (refreshes or missing):
        return None
    return {
        "refreshes": _others(refreshes, missing),
        "missing": missing,
        "campaign_id": campaign.pk
        if selected and campaign.state in CHANGEABLE_STATES
        else None,
    }
