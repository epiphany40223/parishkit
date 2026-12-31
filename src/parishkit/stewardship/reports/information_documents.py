"""Detached complete information values shared by CSV, XLSX and paginated PDF."""

from dataclasses import dataclass
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import ClassVar
from zoneinfo import ZoneInfo

from parishkit.stewardship.pipeline import Stage, information_placement
from parishkit.stewardship.responses.information import staff_ignored
from parishkit.stewardship.source.snapshot_names import FAMILY_NAMES_DETAIL
from parishkit.stewardship.source.source_status import (
    STATUS_HEADING,
    family_status,
    source_status_label,
)
from parishkit.stewardship.web.review_worklist import LATE

from . import testing_files
from .file_filters import filter_line
from .information_contacts import CONTACT_HEADINGS, contact_cells
from .information_worklist import EXPORT_FILTERS, EXPORT_SORTS, SORTING, decision_label
from .late_answers import is_late
from .weekly_presentation import DISPOSITIONS

# Rows carry no internal references, in any format (Administrator,
# 2026-10-09 on PR #929 and decision B1 on #966): no row type or row
# version. An earlier-workflow row follows its item, repeats the item's
# Family, DUID, submission time and text, which identify the item to a
# reader, and is the only kind of row with a Changed at time; a superseded
# item names its replacement by that request's submission time. ParishSoft
# status follows the name, as the page's badge sits beside it, and the name
# is blank for a Family the data no longer has (#1216). Stage and the last
# decision are the page's, under the words of Pledges' file (#4321): a Stage's
# file can hold requests of another, so each row says its own, right beside
# the Disposition, which an ignored request shares with one to review. The
# Family's phones and emails are what the request's page shows (#4386):
# whoever calls the Families works from the file.
# A superseded item whose replacement the export's filters left out.
REPLACEMENT_NOT_EXPORTED = "Not in this export"
# The Stage of a request whose capture can't tell the two apart.
UNTOLD = f"{Stage.TO_REVIEW.label} or {Stage.IGNORED.label}"
# The Stage choice behind each capture's follow-up filters, in words.
STAGE_WORDS = {filters: stage for stage, filters in EXPORT_FILTERS.items()} | {
    EXPORT_FILTERS[Stage.TO_REVIEW.value]: UNTOLD,
    EXPORT_FILTERS[Stage.HISTORY.value]: "Every stage and History",
}
HEADINGS = (
    "Family",
    STATUS_HEADING,
    "Family DUID",
    *CONTACT_HEADINGS,
    "Submitted",
    "Disposition",
    "Stage",
    "Replaced by request submitted",
    "Submitted text",
    "Follow-up needed",
    "Followed up at",
    "Completed by",
    "Last decision",
    "Last decision at",
    "Staff notes",
    "Changed to",
    "Changed at",
    "Changed by",
)
# The report detail of a file whose capture's own data was compacted before
# it was made, as the directory's "Head emails as of".
CONTACTS_DETAIL = "Phones and emails as of"
# The page's sort for each sort a capture holds.
PAGE_SORTS = {export: page for page, export in EXPORT_SORTS.items()}


@dataclass(frozen=True, repr=False)
class InformationDocument:
    """All captured values, with no live queries, clocks or mutable nested rows."""

    metadata: tuple[tuple[str, str], ...]
    rows: tuple[tuple[str, ...], ...]
    item_count: int
    requested_at: datetime
    headings: ClassVar[tuple[str, ...]] = HEADINGS
    # (label, value) rows above the table in the CSV and the XLSX's sheet: a
    # Testing rehearsal's file says so there (#3151), any other has none.
    header_rows: tuple[tuple[str, str], ...] = ()
    # The lines under each PDF page's title: the applied filters (#4277).
    frame_details: tuple[str, ...] = ()
    title: ClassVar[str] = "Additional information and follow-up"
    sheet_name: ClassVar[str] = "Information"


def stage_word(item):
    """A captured request's stage, in the page's word.

    A capture made before migration 0300 has no decision in it, so it can't tell
    an ignored request from one to review: its Stage then names both.
    """
    decided = item.get("decided_at")
    latest = (
        SimpleNamespace(review_decision=item["review_decision"]) if decided else None
    )
    stage = information_placement(
        disposition=item["disposition"],
        follow_up_needed=item["follow_up_needed"],
        followed_up=bool(item["followed_up_at"]),
        staff_ignored=staff_ignored(latest),
    ).stage
    if stage is Stage.TO_REVIEW and "decided_at" not in item:
        return UNTOLD
    return stage.label


def filters_line(filters):
    """A capture's filters in the words of the other lists' files (#4447).

    The export filters can't tell To review from Ignored, so a file of either
    names both. A search is said to shorten the list, never what it was.
    """
    chosen = tuple(filters.get(key) for key in ("disposition", "needed", "completed"))
    stage = STAGE_WORDS.get(chosen, "")
    narrowed = filters.get("search") or filters.get("start") or filters.get("end")
    return filter_line(stage, narrowed=bool(narrowed or (any(chosen) and not stage)))


def changed_to(revision):
    """A captured history entry's decision, in the page's word.

    Blank for one saved before migration 0126 or captured before 0300, whose
    follow-up columns are all there is to say.
    """
    entry = SimpleNamespace(**({"review_decision": None} | revision))
    return decision_label(entry) or ""


def information_document(
    payload,
    parameters,
    *,
    parish_name,
    requested_at,
    timezone,
    ends_at=None,
    contacts_as_of=None,
):
    """Localize instants and preserve every submitted/history character verbatim.

    The requests are in the page's own order (``information_worklist.SORTING``) by
    the names as the file shows them, not in the capture's, so that the two can be
    ticked off side by side (#4321). Stage also says that a request is Late: it was
    submitted at or after ``ends_at``, the campaign's end (#4329).
    ``contacts_as_of`` is when the refresh behind the phones and emails started,
    if they aren't of the capture's own data (``add_contacts``).
    """
    zone = ZoneInfo(timezone)

    def instant(value):
        """Never interpret an unzoned stored date/time as a local instant."""
        if not value:
            return ""
        parsed = value if isinstance(value, datetime) else datetime.fromisoformat(value)
        if parsed.utcoffset() is None:
            raise ValueError("Information report timestamps must be aware.")
        return parsed.astimezone(zone)

    source = payload["metadata"]
    if payload["total"] != len(payload["rows"]):
        raise ValueError("Information export requires every matching row.")
    # The page has no submitted-date filter (#1888): a capture without
    # dates says nothing of a date range, neither its empty days and zone
    # nor the zone undated filters never used. A capture with dates (the
    # command line's, before #2780 retired it, or an older page's) keeps
    # both.
    filters = parameters["filters"]
    days = [
        (label, f"{filters[key]} ({filters.get('zone') or source['timezone']})")
        for label, key in (("Submitted from", "start"), ("Submitted through", "end"))
        if filters.get(key)
    ]
    filtered = filters_line(filters)
    marked = testing_files.details(testing_files.made_in_testing(parameters))
    metadata = (
        ("Report", "Additional information and follow-up"),
        ("Parish", parish_name),
        ("Campaign", source["name"]),
        ("Source as of", instant(source["source_as_of"])),
        (FAMILY_NAMES_DETAIL, source["family_names"]),
        *(((CONTACTS_DETAIL, instant(contacts_as_of)),) if contacts_as_of else ()),
        ("Captured at", instant(source["observed_at"])),
        ("Requested at", instant(requested_at)),
        ("Display time zone", timezone),
        *((("Campaign date-filter time zone", source["timezone"]),) if days else ()),
        *days,
        ("Matching items", f"{payload['total']:,}"),
        ("Workflow history", "Included" if parameters["history"] else "Not included"),
        ("Filters", filtered),
        (
            "Privacy",
            "Sensitive parish information. Share only with authorized recipients.",
        ),
        *marked,
    )
    # In UTC while they are sorted: Python compares two times of one zone by the
    # clock, which repeats an hour when summer time ends.
    items = SORTING.sort_rows(
        [
            item | {"submitted_at": instant(item["submitted_at"]).astimezone(UTC)}
            for item in payload["rows"]
        ],
        PAGE_SORTS.get(filters.get("sort"), SORTING.default),
    )
    # A replacement is always a later submission of the same Family, so its
    # submission time finds its row; the capture holds only matching items.
    submitted = {item["id"]: instant(item["submitted_at"]) for item in items}

    def replaced_by(item):
        """The replacing request's submission time, or why it is not shown."""
        if not item["replacement_id"]:
            return ""
        if item["replacement_id"] not in submitted:
            return REPLACEMENT_NOT_EXPORTED
        return submitted[item["replacement_id"]]

    rows = []
    for item in items:
        # Every row of an item repeats its identity, so a sorted or filtered
        # spreadsheet still says which item an earlier workflow belongs to.
        stage = stage_word(item)
        if is_late(item["submitted_at"], ends_at):
            stage = f"{stage}. {LATE}."
        common = (
            item["family_name"] or "",
            # A capture made before migration 0094 has no active flag, and
            # reads as active.
            source_status_label(
                family_status(
                    item["family_name"], active=item.get("active") is not False
                )
            ),
            str(item["family_duid"]),
            *contact_cells(item),
            submitted[item["id"]],
            DISPOSITIONS[item["disposition"]],
            stage,
            replaced_by(item),
            item["text"],
        )
        rows.append(
            (
                *common,
                "Yes" if item["follow_up_needed"] else "No",
                instant(item["followed_up_at"]),
                item["completed_by"] if item["followed_up_at"] else "",
                item.get("decided_by") or "",
                instant(item.get("decided_at")),
                item["notes"],
                "",
                "",
                "",
            )
        )
        if parameters["history"]:
            for revision in item["history"]:
                rows.append(
                    (
                        *common,
                        "Yes" if revision["follow_up_needed"] else "No",
                        instant(revision["followed_up_at"]),
                        revision["completed_by"] if revision["followed_up_at"] else "",
                        # The last three columns say it of this one.
                        "",
                        "",
                        revision["notes"],
                        changed_to(revision),
                        instant(revision["created_at"]),
                        revision["actor_label"],
                    )
                )
    return InformationDocument(
        metadata,
        tuple(rows),
        payload["total"],
        requested_at,
        marked,
        # Under every page's title, as the other lists' PDFs say it.
        (filtered,) if filtered else (),
    )
