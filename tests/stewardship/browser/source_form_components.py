"""Families the form cannot open (#774), served with its production template.

The list is rendered through the view's own sorting at its real address, at
the navigator's Next address and at the Member DUID heading's sort address,
so the in-place GET refreshes land on served pages.
"""

from django.template.loader import render_to_string
from django.urls import reverse

from parishkit.stewardship.accounts.source_form_views import SORTING
from parishkit.stewardship.help import rendering
from parishkit.stewardship.web.tables import paginate

PATH = reverse("admin:source_form")
# The list drawn with its Help control (#3196).
HELP_PAGE = "/page-help/source-form"
ROWS = 30


def components(context, admin):
    """The list, its second page, the list sorted by Family, Z-A, its
    empty state, the page with no current campaign and its two refusals."""
    rows = [
        {
            "family_duid": 1000 + index,
            "family_name": f"Family {index:02d}",
            "member_duid": 5000 + index,
            "field": "Birth date",
        }
        for index in range(ROWS)
    ]

    def page(paging, rows=rows, no_campaign=False, chrome=admin):
        """Render the list with ``paging``'s table choices, or with no
        current campaign if ``no_campaign``."""
        table = paginate(rows, paging, sorting=SORTING)
        return table, (
            "text/html",
            render_to_string(
                "stewardship/source-form.html",
                context
                | {
                    "admin_chrome": chrome,
                    "table": table,
                    "rows": rows,
                    "families": len(rows),
                    "eligible": 1200,
                    "no_campaign": no_campaign,
                },
            ),
        )

    first, served = page({"size": "25"})
    _, second = page({"size": "25", "page": "2"})
    _, reversed_ = page({"size": "25", "sort": "-family"})
    helped = admin | {"page_help": rendering.topic_url("families-the-form-cannot-open")}
    return {
        PATH: served,
        HELP_PAGE: page({"size": "25"}, chrome=helped)[1],
        f"{PATH}?{first.next_query}": second,
        # The Family heading's own address: Z-A, since A-Z is the default.
        f"{PATH}?{first.heading_query('family')}": reversed_,
        # Every Family can open the form: the good-news empty state (#227).
        "/source-form-none": page({"size": "25"}, rows=[])[1],
        # No current campaign: the page says so in place of the list.
        "/source-form-no-campaign": page({"size": "25"}, no_campaign=True)[1],
    } | {
        # The list's refusal (source_form_views._error): a bad address
        # (400) and the list unavailable for now (503). The view renders it
        # with its status alone, no request, so the base draws it bare: no
        # sidebar, breadcrumbs or notices.
        f"/source-form-error-{status}": (
            "text/html",
            render_to_string(
                "stewardship/source-form-error.html",
                context | {"status": status},
            ),
        )
        for status in (400, 503)
    }
