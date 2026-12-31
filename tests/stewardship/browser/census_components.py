"""Census changes (#528, #1683): the review worklist, as the view renders it.

Each fixture path renders the real page through the view's own sorting,
``census_worklist.worklist_page`` and the real templates, from shaped rows,
so the headings', navigator's and dialogs' POST forms carry exactly what the
production page would. Each test answers a POST with the fixture page after
it, as the view answers with its page redrawn.
"""

from datetime import UTC, datetime, timedelta

from django.template.loader import render_to_string
from django.urls import reverse

from parishkit.stewardship.help import rendering
from parishkit.stewardship.reports.census_change_views import (
    ALL_LIMIT,
    KIND_LABELS,
    ROUTE_LABELS,
    SORTING,
)
from parishkit.stewardship.reports.census_changes import (
    CensusQuery,
    link_additions,
    select,
    shape_addition,
)
from parishkit.stewardship.reports.census_worklist import add_fields, worklist_page
from parishkit.stewardship.reports.ministry_followup import EXPORT_PDF_LIMIT
from parishkit.stewardship.responses.comparison import phone_record
from parishkit.stewardship.responses.refresh_checks import CheckState
from parishkit.stewardship.web.review_worklist import page_fields
from parishkit.stewardship.web.tables import paginate

from ..census_factory import shape

# The page's own path: what every heading, navigator, filter and dialog posts.
PATH = reverse("admin:census_changes")
# Batch 2 of #3196: the page drawn with its Help control.
HELP_PAGE = "/page-help/census-changes"
ROWS = 30
# Row 0 is Automatic and row 1 By hand, both To review; row 2 a Family
# address (By hand), every later row By hand too. The address is long
# enough that two lines of its cell never hold it, so it shows Show all
# (#2124).
ADDRESS = {
    "line1": "9 Census Way",
    "line2": "Saint Joseph Retirement Residence, Apartment 214",
    "city": "Louisville",
    "region": "KY",
    "postal_code": "40223",
    "country": "US",
}
# The answers the tests receive after a decision, and their notices.
ACCEPTED = "/census-changes-accepted"
ACCEPTED_NOTICE = (
    "Mobile phone for Member DUID 100 in Family DUID 1000 accepted. "
    "Now at Ready to update."
)
# Row 1 (By hand) accepted, then marked Entered by hand: Entered by hand
# follows an Accept (#1890, decision 2 reversed).
ACCEPTED_BY_HAND = "/census-changes-accepted-by-hand"
ACCEPTED_BY_HAND_NOTICE = (
    "Mobile phone for Member DUID 101 in Family DUID 1001 accepted. "
    "Now at To enter by hand."
)
ENTERED = "/census-changes-entered"
ENTERED_NOTICE = (
    "Mobile phone for Member DUID 101 in Family DUID 1001 marked entered by hand."
)
BULKED = "/census-changes-bulked"
BULK_NOTICE = "2 changes accepted. Now at Ready to update or To enter by hand."
STALE = "/census-changes-stale"
STALE_NOTICE = (
    "Mobile phone for Member DUID 100 in Family DUID 1000: not recorded, "
    "changed by someone else."
)
EDITED = "/census-changes-edited"
EDITED_NOTICE = (
    "Home address for the Family in Family DUID 1002 accepted (edited). "
    "Now at Ready to update."
)
# Add (#1710): the page after an Add, with the added row (id "add-a1").
ADDED = "/census-changes-added"
ADDED_NOTICE = "Nickname for Member DUID 103 in Family DUID 1003 added."
# The added row Entered by hand, and the page after Back to review undid its
# mark (#1840): To enter by hand again, at its next version.
ADDED_ENTERED = "/census-changes-added-entered"
ADDED_REOPENED = "/census-changes-added-reopened"
ADDED_REOPENED_NOTICE = (
    "Nickname for Member DUID 103 in Family DUID 1003 marked not entered yet."
)
# The added row's field is Member 03's mobile phone, which row 3 (To review)
# asks for too, so row 3's Accept withdraws the addition (#2041).
ADDED_OVERLAP = "/census-changes-added-overlap"
# Row 3 Entered incorrectly (#1737): a refresh found ParishSoft at a third
# value, and the pages after each of its two fixes: Back to review undoes
# the mark (#1840), so row 3 is To enter by hand again, Accepted.
INCORRECT = "/census-changes-incorrect"
WRONG = "555-0199"
REENTERED = "/census-changes-reentered"
REENTERED_NOTICE = (
    "Mobile phone for Member DUID 103 in Family DUID 1003 marked entered by hand again."
)
RETURNED = "/census-changes-returned"
RETURNED_NOTICE = (
    "Mobile phone for Member DUID 103 in Family DUID 1003 sent back to To enter "
    "by hand."
)
# The page after Back to review undid row 1's Entered by hand (#1840).
UNDONE = "/census-changes-undone"
UNDONE_NOTICE = (
    "Mobile phone for Member DUID 101 in Family DUID 1001 sent back to To enter "
    "by hand."
)
# The page after an Edit of row 0's mobile phone (R38 finding 4).
EDITED_PHONE = "/census-changes-edited-phone"
EDITED_PHONE_NOTICE = (
    "Mobile phone for Member DUID 100 in Family DUID 1000 accepted (edited). "
    "Now at Ready to update."
)
# Row 0's Edit undone, which leaves its Reviewer's value (#4374).
EDIT_UNDONE = "/census-changes-edit-undone"
# Row 4 a New Member (#1749), whose Entered by hand asks for the ParishSoft
# Member DUID; row 5 an Updated in ParishSoft change a refresh put back in
# Conflict; and the page after the New Member's mark.
NEW_MEMBER = "/census-changes-new-member"
MEMBER_ENTERED = "/census-changes-member-entered"
MEMBER_ENTERED_NOTICE = (
    "New Member for a New Member in Family DUID 1004 marked entered by hand."
)
# The page after the New Member's Member DUID is corrected to 9 (#1773).
MEMBER_CORRECTED = "/census-changes-member-corrected"
MEMBER_CORRECTED_NOTICE = (
    "New Member for a New Member in Family DUID 1004 had its ParishSoft Member DUID "
    "corrected."
)
# The New Member marked with no Member DUID, whose correction is Add DUID
# (#2768) where MEMBER_ENTERED's is Fix DUID.
MEMBER_ENTERED_NO_DUID = "/census-changes-member-entered-no-duid"
# Answers taken back after Staff entered them (#3281): an email opt-out's entered
# change and the change To review that takes it back, before a refresh, after one
# that read the entered value and after one that read the Family's; a home
# address the same; and a Member's prefix over a change the parish added.
TAKEN_BACK = "/census-changes-taken-back"
# Reports about a Member taken back after Staff entered them (#3292): a death with
# its date, the entered changes and those To review, before a refresh; a death a
# refresh has read; a move; and a New Member.
REPORTS_BACK = "/census-changes-reports-back"
# The current Testing rehearsal's changes (#3151), for an Administrator:
# listed read-only under the shared notice, with the export and Update
# ParishSoft unavailable, each saying why.
TESTING = "/census-changes-testing"
# A hundred rows on one page (#4464), and one row more than a page may list.
HUNDRED = "/census-changes-hundred"
LONGEST = "/census-changes-longest"


def components(context, admin):
    """The page at each table choice and after each decision the tests take."""
    when = datetime(2054, 10, 5, 12, tzinfo=UTC)

    def shaped(
        index,
        accepted=(),
        entered=(),
        incorrect=(),
        edited=(),
        new_members=False,
        member=7,
    ):
        """One shaped row: To review unless ``accepted`` (approved, one
        version on), ``entered`` (Entered by hand) or ``incorrect`` (Entered
        by hand, then found at a third value) holds its index; ``edited``
        rows carry a reviewer's value. With ``new_members``, row 4 is a New
        Member (marked with Member DUID ``member``) and row 5 a refresh
        Conflict."""
        family = index == 2
        entered = set(entered) | set(incorrect)
        if new_members and index == 4:
            return shape(new_member(index, entered=index in entered, member=member))
        if new_members and index == 5:
            return shape(
                row(index)
                | {
                    "decision": "unreviewed",
                    "execution": "conflict",
                    "handling": "api",
                    "current_value": "555-0100",
                    "refresh_conflict": True,
                }
            )
        return shape(
            row(
                index,
                family=family,
                accepted=accepted,
                entered=entered,
                incorrect=incorrect,
                edited=edited,
            )
        )

    def addition(step=None, sequence=None, phone=False):
        """The parish-added row: Member 03's nickname (mobile phone with
        ``phone``), To enter by hand, or at its latest ``step``
        (``sequence``)."""
        return shape_addition(
            {
                "id": "a1",
                "entity_kind": "member",
                "entity_key": "103",
                "field": "mobile_phone" if phone else "nickname",
                "value": '{"display": "555-0123", "number": "5550123"}'
                if phone
                else '"Bo"',
                "in_place_of": None,
                "created_at": when + timedelta(hours=1),
                "baseline": None,
                "family_duid": 1003,
                "family_name": "Family 03",
                "member_name": "Member 03",
                "snapshot_id": None,
                "added_by": "staff@example.org",
                "added_note": "Phoned in",
                "step": step,
                "step_note": "Typo" if step == "reopened" else None,
                "step_at": when + timedelta(hours=2) if step else None,
                "step_by": "staff@example.org" if step else None,
                "step_sequence": sequence,
                "current": None,
                "now_emails": None,
                "baseline_emails": None,
            }
        )

    def new_member(index, *, entered, member):
        """Row ``index`` as a New Member the Family added (#1749), marked
        with Member DUID ``member`` when ``entered``; a correction (#1773)
        is one version on."""
        return row(index) | {
            "entity_kind": "proposed_member",
            "entity_key": "local-key",
            "field": "new_member",
            "baseline_available": False,
            "baseline_value": None,
            "submitted_value": {"first_name": "Newly", "last_name": "Sample"},
            "current_available": False,
            "current_value": None,
            "handling": "manual",
            # Accepted: Entered by hand follows an Accept (#1890).
            "decision": "approved",
            "execution": "resolved_external" if entered else "pending",
            "version": (3 if member == 7 else 4) if entered else 2,
            "resolution_action": "entered" if entered else None,
            "resolution_member": member if entered else None,
            "member_status": None,
        }

    def row(index, *, family=False, accepted=(), entered=(), incorrect=(), edited=()):
        """Row ``index``'s query columns, as ``shaped`` describes them."""
        return {
            "id": str(index),
            "entity_kind": "family" if family else "member",
            "entity_key": "1002" if family else str(100 + index),
            "field": "home_address" if family else "mobile_phone",
            "baseline_available": not family,
            "baseline_value": None if family else "555-0100",
            # Stored as the Family form stores a phone: a record.
            "submitted_value": (
                ADDRESS if family else phone_record(f"555-{index:04d}")
            ),
            "current_available": not family,
            "current_value": None if family else "555-0100",
            "admin_value_set": index in edited,
            "admin_value": phone_record("555-9999") if index in edited else None,
            "handling": "api" if index == 0 else "manual",
            "decision": "approved" if index in accepted else "unreviewed",
            "execution": "resolved_external" if index in entered else "pending",
            # Later Families answered later, so newest first reverses.
            "submitted_at": when + timedelta(minutes=index),
            "family_duid": 1000 + index,
            "family_name": f"Family {index:02d}",
            "member_name": f"Member {index:02d}",
            "version": 2 if index in accepted or index in entered else 1,
            "resolution_action": None,
            "resolution_note": None,
            "resolution_at": None,
            "resolution_by": None,
            "reopened": False,
            "check": CheckState(
                "entered_incorrectly", {"available": True, "value": WRONG}
            )
            if index in incorrect
            else None,
            # Member 01 moved to another Family (#1738): the change keeps
            # its stage and the Who cell shows the shared badge.
            "member_status": "moved" if index == 1 else None,
        }

    def taken_back(
        index,
        field,
        *,
        entered=None,
        now=False,
        refreshed=False,
        withdrawn=False,
        added=False,
    ):
        """Row ``index`` of ``TAKEN_BACK``: the Family's ``field``.

        ``withdrawn`` is the entered change; otherwise the change that takes
        ``entered`` back (``added``: the parish's own). ``refreshed`` says a
        refresh has read ParishSoft's value ``now`` since.
        """
        member = field == "prefix"
        answer = {"email_opt_out": False, "home_address": ADDRESS, "prefix": "Mr."}
        answer = entered if withdrawn else answer[field]
        source = now if refreshed or withdrawn else answer
        taken = None if withdrawn else "entered"
        return row(index, family=not member) | {
            "id": f"t{index}",
            "entity_key": "101" if member else "1002",
            "field": field,
            "handling": "manual",
            "family_duid": 1001 if member else 1002,
            "family_name": "Family 01" if member else "Family 02",
            "member_name": "Member 01" if member else None,
            "member_status": None,
            "baseline_available": True,
            "baseline_value": now if withdrawn else answer,
            "submitted_value": answer,
            "current_available": True,
            "current_value": source,
            "decision": "approved" if withdrawn else "unreviewed",
            "execution": "resolved_external" if withdrawn else "pending",
            "version": 3 if withdrawn else 1,
            "replaced": withdrawn,
            "withdrawn_entered": withdrawn,
            "taken_change": None if added else taken,
            "taken_addition": taken if added else None,
            "taken_value": entered,
            "refreshed_since": refreshed,
        }

    def taken_back_rows():
        """``TAKEN_BACK``'s rows, shaped as ``census_rows`` shapes them."""
        moved = ADDRESS | {"line1": "14 Example Avenue"}
        opted = "email_opt_out"
        return [
            shape(found)
            for found in (
                taken_back(0, opted, entered=True, now=False, withdrawn=True),
                taken_back(1, opted, entered=True),
                taken_back(2, opted, entered=True, now=True, refreshed=True),
                taken_back(3, opted, entered=True, now=False, refreshed=True),
                taken_back(
                    4, "home_address", entered=moved, now=ADDRESS, withdrawn=True
                ),
                taken_back(5, "home_address", entered=moved, now=moved, refreshed=True),
                taken_back(6, "prefix", entered="Dr.", added=True),
            )
        ]

    def reports_back_rows():
        """``REPORTS_BACK``'s rows, shaped as ``census_rows`` shapes them."""
        person = {"first_name": "Added", "last_name": "Example", "suffix": "Jr."}
        day = "2026-08-01"

        def report(index, field, value, *, entered=False, status="current", read=False):
            """Row ``index``: the report's entered change, or the one that takes
            ``value`` back, with the Member's ``status`` now."""
            new = field == "new_member"
            nothing = None if field in ("death_date", "new_member") else False
            return row(index) | {
                "id": f"r{index}",
                "entity_kind": "proposed_member" if new else "member",
                "entity_key": "a-local-id" if new else "101",
                "field": field,
                "handling": "manual",
                "family_duid": 1001,
                "family_name": "Family 01",
                "member_name": None if new else "Member 01",
                "member_status": None if new else status,
                "baseline_available": not new,
                "baseline_value": nothing,
                "submitted_value": value if entered else nothing,
                "current_available": not new,
                "current_value": nothing,
                "decision": "approved" if entered else "unreviewed",
                "execution": "resolved_external" if entered else "pending",
                "version": 3 if entered else 1,
                "replaced": entered,
                "withdrawn_entered": entered,
                "taken_change": None if entered else "entered",
                "taken_addition": None,
                "taken_value": None if entered else value,
                "refreshed_since": read,
            }

        return [
            shape(found)
            for found in (
                report(0, "deceased_status", True, entered=True),
                report(1, "deceased_status", True),
                report(2, "death_date", day, entered=True),
                report(3, "death_date", day),
                report(4, "deceased_status", True, status="deceased", read=True),
                report(5, "moved_household", True),
                report(6, "moved_household", True, read=True),
                report(7, "new_member", person),
            )
        ]

    def page(
        paging,
        notice=None,
        *,
        stage="all",
        rows=ROWS,
        added=False,
        step=(),
        phone=False,
        testing=False,
        chrome=None,
        shown=None,
        **changes,
    ):
        """Render the page with the table paged and sorted as ``paging`` says,
        the Stage filter at ``stage``, ``notice`` above the table, and
        ``changes`` (``shaped``'s) applied, for a Staff reader; ``added``
        puts the parish-added row first, at ``step`` (``addition``'s
        arguments) when given, of Member 03's mobile phone with ``phone``.
        The additions are tied to the changes of their field as the view
        ties them (``link_additions``). With ``testing`` they are a Testing
        rehearsal's (#3151), drawn for an Administrator (``TESTING``).
        ``chrome``, when given, is the Admin chrome in place of the
        fixture's (``HELP_PAGE``'s, with the page's Help control). ``shown``
        are the shaped rows to draw instead of the numbered ones."""
        query = CensusQuery(stage=stage)
        additions = [addition(*step, phone=phone)] * added
        found = shown or [shaped(index, **changes) for index in range(rows)]
        replacements = link_additions(found, additions)
        result = select(additions + found, query, administrator=False)
        result["roles"] = frozenset({"staff"})
        result["replacements"] = replacements
        table = paginate(
            result["rows"],
            paging,
            carry=list(page_fields(query.form_values()).items()),
            sorting=SORTING,
            all_limit=ALL_LIMIT,
        )
        worklist, table = worklist_page(
            result, query, table, PATH, mutable=True, testing=testing
        )
        return (
            "text/html",
            render_to_string(
                "stewardship/census-changes.html",
                context
                | {"admin_chrome": chrome or admin}
                | {
                    "worklist": worklist,
                    "table": table,
                    "query": query,
                    "query_fields": page_fields(query.form_values()),
                    "export_pdf_limit": EXPORT_PDF_LIMIT,
                    "route_choices": ROUTE_LABELS.items(),
                    "kind_choices": KIND_LABELS.items(),
                    "notice": notice,
                    "mutable": True,
                    "administrator": testing,
                    "publication_on": testing,
                    "edit_today": "2054-10-06",
                    "add_fields": add_fields(),
                    "add_replaceable": [
                        ("9", "Mobile phone for Member 09, Family DUID 1009")
                    ],
                },
            ),
        )

    def undo_pages(size):
        """The added row Entered by hand, and after its undo (#1840)."""
        return {
            ADDED_ENTERED: page(size, added=True, step=("entered", 1)),
            ADDED_REOPENED: page(
                size, ADDED_REOPENED_NOTICE, added=True, step=("reopened", 2)
            ),
        }

    size = {"size": "25"}
    helped = admin | {"page_help": rendering.topic_url("census-changes")}
    return {
        "/census-changes": page(size),
        PATH: page(size),
        HUNDRED: page({"size": "100"}, rows=100),
        LONGEST: page(size, rows=ALL_LIMIT + 1),
        HELP_PAGE: page(size, chrome=helped),
        "/census-changes-page-2": page({"size": "25", "page": "2"}),
        "/census-changes-who": page({"size": "25", "sort": "-who"}),
        ACCEPTED: page(size, ACCEPTED_NOTICE, accepted={0}),
        ACCEPTED_BY_HAND: page(size, ACCEPTED_BY_HAND_NOTICE, accepted={1}),
        ENTERED: page(size, ENTERED_NOTICE, accepted={1}, entered={1}),
        BULKED: page(size, BULK_NOTICE, accepted={0, 1}),
        STALE: page(size, STALE_NOTICE),
        EDITED: page(size, EDITED_NOTICE, accepted={2}),
        ADDED: page(size, ADDED_NOTICE, added=True),
        ADDED_OVERLAP: page(size, added=True, phone=True),
        **undo_pages(size),
        NEW_MEMBER: page(size, new_members=True),
        MEMBER_ENTERED: page(
            size, MEMBER_ENTERED_NOTICE, new_members=True, entered={4}
        ),
        MEMBER_CORRECTED: page(
            size, MEMBER_CORRECTED_NOTICE, new_members=True, entered={4}, member=9
        ),
        MEMBER_ENTERED_NO_DUID: page(size, new_members=True, entered={4}, member=None),
        INCORRECT: page(size, incorrect={3}),
        REENTERED: page(size, REENTERED_NOTICE, entered={3}),
        RETURNED: page(size, RETURNED_NOTICE, accepted={3}),
        # Row 1's Entered by hand undone (#1840): To enter by hand, Accepted.
        UNDONE: page(size, UNDONE_NOTICE, accepted={1}),
        EDITED_PHONE: page(size, EDITED_PHONE_NOTICE, accepted={0}, edited={0}),
        EDIT_UNDONE: page(size, edited={0}),
        # No changes at all, and none at the stage chosen.
        "/census-changes-none": page(size, rows=0),
        "/census-changes-none-stage": page(size, rows=0, stage="to_review"),
        # The page's default two-stage choice, empty (#2331).
        "/census-changes-none-open": page(size, rows=0, stage="to_review_conflict"),
        TAKEN_BACK: page(size, shown=taken_back_rows()),
        REPORTS_BACK: page(size, shown=reports_back_rows()),
        TESTING: page(size, testing=True),
    }
