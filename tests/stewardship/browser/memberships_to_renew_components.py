"""Memberships to renew (#3361), served with its production template.

The page is rendered through the view's own sorting at its real address and
at the Family heading's sort address, so the in-place GET sort lands on a
served page; also with Choir chosen (which an in-place Apply is served),
with every Status, in Testing mode, empty, while ParishSoft's new data is
refused (with that notice's status then and after), and its two refusals.
Beside the rows 1,203 other memberships end (#4462), and on the empty
page none.
"""

from datetime import UTC, date, datetime

from django.template.loader import render_to_string
from django.urls import reverse

from parishkit.stewardship.reports import renewals
from parishkit.stewardship.reports import unlisted_memberships as unlisted
from parishkit.stewardship.reports.refused_refresh import TEMPLATE as NOTICE
from parishkit.stewardship.reports.refused_refresh import notice_region
from parishkit.stewardship.reports.renewals import SORTING, RenewalQuery
from parishkit.stewardship.web.tables import paginate

PATH = reverse("admin:memberships_to_renew")
TESTING = "/memberships-to-renew-testing"
EMPTY = "/memberships-to-renew-empty"
CHOIR = "/memberships-to-renew-choir"
EVERY = "/memberships-to-renew-every-status"
# While ParishSoft's new data is refused, and its status then and after (#4463).
WAITING = "/memberships-to-renew-refused-data"
STILL_WAITING = "/refused-refresh-waiting"
TAKEN = "/refused-refresh-taken"
ANSWERED = datetime(2054, 10, 20, 15, 30, tzinfo=UTC)
MINISTRIES = [(5, "Choir"), (4, "Extraordinary ministers")]


def status_at(index):
    """Row ``index``'s Status: every fourth from the second Renewed (all in
    Choir), so the counts differ by Ministry, and the last Family's other
    rows and one of Family 07's one of each other Status. To renew is 18
    rows, 6 of them Choir's; Renewed 8, all Choir's."""
    return {
        22: renewals.LEAVE_TO_REVIEW,
        26: renewals.MEMBER_GONE,
        27: renewals.NO_END_DATE,
        28: renewals.ROLE_NOT_COUNTED,
    }.get(index, renewals.RENEWED if index % 4 == 1 else renewals.TO_RENEW)


def rows():
    """Thirty memberships of ten Families, each with a long Ministry name,
    one Family no longer in ParishSoft and one lapsed membership."""
    found = []
    for index in range(30):
        family = index // 3
        found.append(
            {
                "family_duid": 1000 + family,
                "family_name": None if family == 9 else f"Family {family:02d}, Ann",
                "member_duid": 5000 + index,
                "member_name": f"Member {index:02d}, Ann",
                "ministry_duid": 4 + index % 2,
                "ministry_name": "Choir" if index % 2 else "Extraordinary ministers",
                "roles": "Lector, Cantor" if index % 5 == 0 else "Member",
                "end_date": None if index in (7, 27) else date(2055, 1, 31),
                "in_parishsoft": index != 7,
                "status": status_at(index),
                "status_label": str(renewals.STATUSES[status_at(index)]),
                "submitted_at": ANSWERED,
            }
        )
    return found


def components(context, admin):
    """The page, sorted by Family Z-A, filtered, in Testing mode, empty and
    refused."""

    def page(paging, shown, *, query=None, testing=False, others=1203, **extra):
        """Render the page with ``paging``'s table choices and ``query``."""
        query = query or RenewalQuery()
        chosen, counts = renewals.choose(shown, query)
        table = paginate(
            chosen, paging, carry=list(query.form_values().items()), sorting=SORTING
        )
        return table, (
            "text/html",
            render_to_string(
                "stewardship/memberships-to-renew.html",
                context
                | renewals.page_context(query, counts, MINISTRIES, len(shown))
                | {
                    "admin_chrome": admin,
                    "table": table,
                    "as_of": ANSWERED,
                    "others": unlisted.Unlisted(
                        date(2055, 12, 31), dict.fromkeys(range(others))
                    ),
                    "testing": testing,
                }
                | extra,
            ),
        )

    refused = {"refused_refresh": notice_region(ANSWERED, True)}
    first, served = page({"size": "25"}, rows())
    _, reversed_ = page({"size": "25", "sort": "-family"}, rows())
    return {
        PATH: served,
        f"{PATH}?{first.heading_query('family')}": reversed_,
        CHOIR: page({"size": "25"}, rows(), query=RenewalQuery(ministry="5"))[1],
        # The last eight rows: every Status.
        EVERY: page(
            {"size": "25"}, rows()[22:], query=RenewalQuery(renewals.EVERY_STATUS)
        )[1],
        TESTING: page({"size": "25"}, rows(), testing=True)[1],
        EMPTY: page({"size": "25"}, [], others=0)[1],
        WAITING: page({"size": "25"}, rows(), **refused)[1],
        STILL_WAITING: ("text/html", render_to_string(NOTICE, refused)),
        TAKEN: (
            "text/html",
            render_to_string(NOTICE, {"refused_refresh": notice_region(None, True)}),
        ),
    } | {
        # The view renders its refusal with its status alone, so the base
        # draws it bare.
        f"/memberships-to-renew-error-{status}": (
            "text/html",
            render_to_string(
                "stewardship/memberships-to-renew-error.html",
                context | {"status": status},
            ),
        )
        for status in (400, 503)
    }
