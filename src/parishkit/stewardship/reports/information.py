"""Bounded, private staff queue queries over Family submissions."""

import json
from dataclasses import dataclass, replace
from datetime import datetime

from django.core.exceptions import ObjectDoesNotExist
from django.db import connection
from django.utils.datastructures import MultiValueDict
from django.utils.translation import gettext_lazy as _

from parishkit.stewardship.campaigns.read_guards import ReadUnavailable
from parishkit.stewardship.responses.models import AdditionalInformationRevision
from parishkit.stewardship.schema_primitives import timezone_names
from parishkit.stewardship.source.snapshot_names import name_file_rows
from parishkit.stewardship.source.source_status import NAME_NOT_RECORDED
from parishkit.stewardship.web.content import bounded_text
from parishkit.stewardship.web.contracts import PageWindow, filters
from parishkit.stewardship.web.dates import UnknownZone
from parishkit.stewardship.web.filter_errors import FilterError, iso_date
from parishkit.stewardship.web.tables import Sorting

from .weekly_presentation import DISPOSITIONS

# The selection's closed ``sort`` vocabulary; it owns the order itself.
SORTS = {"newest", "oldest", "name", "name_desc", "duid", "duid_desc"}
PAGE_SIZE = 50
# Rows per page the queue offers; the selection accepts 1-100.
PAGE_SIZES = (25, 50, 100)
# The installed selection (stewardship_information_report_v3) orders and
# pages the queue itself, so its closed ``sort`` vocabulary (SORTS) is the
# whole list of column sorts: Family by name (the shown surname-and-heads
# name), Family DUID (#960) and Submitted by time, each either way, newest
# first on a first click. Disposition, text, follow-up needed and completion
# cannot be sorted without a schema change.
INFORMATION_SORTING = Sorting(
    {
        "name": ("family", False),
        "name_desc": ("family", True),
        "duid": ("duid", False),
        "duid_desc": ("duid", True),
        "newest": ("submitted", True),
        "oldest": ("submitted", False),
    },
    "newest",
)
# What each date filter says when the server refuses it at its field
# (#1332). The page has no date fields (#1888), and #2780 retired the
# command options that set them, but a retained export's recorded filters
# (``InformationQuery.retained``) and an old page address may still carry
# them, so they are still checked. The end's message covers both its own
# date and its order after the start.
FIELD_MESSAGES = {
    "start": _("Enter the start date as a whole date, or leave it out."),
    "end": _("Enter an end date no earlier than the start date, or leave it out."),
}


@dataclass(frozen=True, repr=False)
class InformationQuery:
    """Search is private POST state, never a query-string or audit payload."""

    search: str = ""
    disposition: str = "current_actionable"
    needed: str = "any"
    completed: str = "any"
    start: str = ""
    end: str = ""
    sort: str = "newest"
    # The browser's IANA time zone, which the page script fills (#558): Start
    # and End are whole days there. None only for a retained export capture
    # from before migration 0064, whose days are the campaign's zone.
    zone: str | None = ""
    page: int = 1

    @classmethod
    def parse(cls, parameters):
        """Accept single bounded values and canonical browser-local date filters.

        A date needs the browser's zone; a blank or unknown one raises
        :class:`UnknownZone` (a tab opened before #558, or a zone outside the
        catalog), never read as another zone. Without dates the zone is
        unused, and one the catalog does not know is dropped.

        A rule the reader can fix at one field (a whole date, the dates'
        order) raises ``FilterError`` naming that field (#1332); anything
        else, the zone included, is a plain ``ValueError``.
        """
        if not hasattr(parameters, "getlist"):
            if not isinstance(parameters, dict) or any(
                type(value) is not str for value in parameters.values()
            ):
                raise ValueError("Information filters require text values.")
            parameters = MultiValueDict(
                {key: [value] for key, value in parameters.items()}
            )
        values = filters(parameters, allowed=set(cls.__dataclass_fields__))
        query = cls(**(values | {"page": parse_page(values.get("page", "1"))}))
        if (
            query.disposition not in {*DISPOSITIONS, "all"}
            or query.needed not in {"any", "yes", "no"}
            or query.completed not in {"any", "yes", "no"}
            or query.sort not in SORTS
        ):
            raise ValueError("Invalid information filters.")
        bounded_text(query.search)
        for name in ("start", "end"):
            if not iso_date(getattr(query, name)):
                raise FilterError(name, FIELD_MESSAGES[name], query)
        # Out of order is refused at the end, whose hint names the order
        # (data-not-before), with the start marked too: fixing either end
        # fixes it.
        if query.start and query.end and query.start > query.end:
            raise FilterError("end", FIELD_MESSAGES["end"], query, pair="start")
        if query.zone not in timezone_names():
            if query.start or query.end:
                raise UnknownZone("Date filters need the browser's time zone.")
            query = replace(query, zone="")
        return query

    @classmethod
    def retained(cls, values):
        """Rebuild filters recorded without a ``zone`` key, unchanged.

        Filters from before migration 0064 (an older release, as a rollback
        would write them) have no zone: their days are the campaign's, so
        the zone stays None and :meth:`form_values` leaves it out.
        """
        if "zone" in values:
            return cls.parse(values)
        # Any catalog zone lets the old dates through validation; it is then
        # dropped, so the rebuilt filters equal the recorded ones.
        return replace(cls.parse(values | {"zone": "Etc/UTC"}), zone=None)

    def form_values(self):
        """Return escaped-by-template values for CSRF-protected page navigation."""
        return {
            key: getattr(self, key)
            for key in self.__dataclass_fields__
            if key != "page" and not (key == "zone" and self.zone is None)
        }


def parse_page(value):
    """Reject alternate integer spellings before the shared bounded page helper."""
    if not value.isascii() or not value.isdecimal() or str(int(value)) != value:
        raise ValueError("Invalid information page.")
    PageWindow(page=int(value))
    return int(value)


def name_families(result):
    """Name each row's Family as every Admin table does, "Squyres, Jeff and Tracy".

    The name (#932) is read from the snapshot the rows were read from, for
    the page and for an export rendered later from its capture alike; SQL
    still searches and orders by the surname that leads it. A Family without
    a surname is "Name not recorded in ParishSoft", as the SQL names it, and
    one the data no longer has keeps no name (#1216). Once that snapshot has
    been compacted, a late export render keeps the captured surname for
    every row, and the file's "Family names" detail says which form it used.
    """
    name_file_rows(result["metadata"], result["rows"], default=NAME_NOT_RECORDED)
    return result


def information_page(
    campaign_id, query, *, item_id=None, page_size=PAGE_SIZE, whole=False, scope=None
):
    """Detach one coherent source/item page under the caller's campaign guard.

    The shared closed SQL query also owns complete export captures. Every private
    value is bound; one MVCC statement prevents mixed names, workflow versions,
    counts and rows during concurrent Staff/Family edits. Its ``counts`` are
    every matching request by follow-up state, beside ``total`` (#720).
    ``whole`` reads every matching request in one statement instead of one
    page, as the review worklist does (#1685), which places, filters and
    pages them itself. ``scope`` is the answers read: live ones when None, or
    a Testing rehearsal's (#3151), always read whole. A Testing response
    from before migration 0238 stored no request, so its text is added from
    the response itself, marked ``unstored`` (``information_testing``).
    """
    testing = scope is not None and scope.mode == "testing"
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT stewardship_information_report_v3"
            "(%s,%s::jsonb,%s,%s::uuid,%s,%s,%s)::text",
            (
                campaign_id,
                json.dumps({"filters": query.form_values(), "history": False}),
                "live" if scope is None else scope.response_mode,
                None if scope is None else scope.rehearsal_epoch_id,
                None if whole else query.page,
                item_id,
                page_size,
            ),
        )
        value = cursor.fetchone()
    if value is None or value[0] is None:
        raise ReadUnavailable("Information report inputs are unavailable.")
    result = json.loads(value[0])
    name_families(result)
    for row in result["rows"]:
        row["disposition_label"] = DISPOSITIONS[row["disposition"]]
        for field in ("submitted_at", "followed_up_at"):
            row[field] = datetime.fromisoformat(row[field]) if row[field] else None
    result["metadata"]["source_as_of"] = datetime.fromisoformat(
        result["metadata"]["source_as_of"]
    )
    if testing:
        from .information_testing import unstored

        earlier = unstored(
            scope, query, result["metadata"]["source_id"], item_id=item_id
        )
        result["rows"] += earlier
        result["total"] += len(earlier)
    if item_id is not None and not result["rows"]:
        raise ObjectDoesNotExist("Information item is unavailable.")
    return result


def information_history(item_id, page, *, version):
    """Bound history to the displayed version, even if another edit now commits."""
    return PageWindow(page=page).rows(
        AdditionalInformationRevision.objects.filter(
            item_id=item_id, expected_version__lt=version
        ).order_by("-expected_version")
    )
