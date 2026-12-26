"""The Family pages list on Pages and emails: the form's pages in order (#1063).

Request-free: ``page_list`` builds the list's rows and ``order_review`` what a
change's review says. ``campaigns.family_pages`` holds the rule and the stored
value; ``page_order_views`` saves a change.
"""

from django.utils.translation import gettext_lazy as _

from parishkit.stewardship.campaigns.family_pages import (
    BUILT_IN,
    own_pages,
    page_order,
    usual_order,
)

# The pages that never move: Welcome carries the form's notices, and Submit
# needs Review.
FIRST = ("welcome",)
LAST = ("review", "thank_you")
NAMES = {
    "welcome": _("Welcome"),
    "people": _("Family information and people"),
    "financial": _("Financial stewardship"),
    "closing": _("Closing page"),
    "additional": _("Additional information"),
    "review": _("Review and submit"),
    "thank_you": _("Thank you"),
}
# The texts of a row that has other than the one of its own name.
TEXTS = {"people": ("census", "member_census", "ministry")}
WHY_OFF = {
    "people": _(
        "Not shown: Census and Ministry stewardship are off in Campaign settings."
    ),
    "financial": _("Not shown: Financial stewardship is off in Campaign settings."),
    "closing": _("Not shown: this page has no text."),
    "additional": _(
        "Not shown: Collect additional information is off in Campaign settings."
    ),
}


def shown_parts(values, pages):
    """The movable parts a Family's form has now. ``pages`` are the texts' rows:
    Closing is shown while its text has words, as the form itself decides, and a
    page of the parish's own always."""
    modules = set(values["modules"])
    shown = {
        "people": bool(modules & {"census", "ministry"}),
        "financial": "financial" in modules,
        "closing": any(p["slot"] == "closing" and p["has_text"] for p in pages),
        "additional": values["additional_information"],
    }
    return {part for part in BUILT_IN if shown[part]} | own_pages(values).keys()


def page_list(values, pages, *, movable):
    """What Pages and emails draws of the Family pages.

    ``pages`` are ``content_views.catalog_entries``' rows, one for each text.
    ``rows`` are the form's pages in the campaign's order: each its name, its
    texts, ``fixed`` ("first" or "last") for one that never moves, its
    ``position`` among those that can, and why it is ``off``. A page that is off
    keeps its place. ``others`` are the texts a Family sees outside the form.
    ``movable`` is False once the campaign's structure is locked.
    """
    by_slot = {page["slot"]: page for page in pages}
    usual = usual_order(values)
    order = page_order(values) or usual
    names = NAMES | own_pages(values)
    shown = shown_parts(values, pages)

    def row(key, fixed=None):
        """One page's row."""
        texts = [by_slot.pop(slot, None) for slot in TEXTS.get(key, (key,))]
        return {
            "key": key,
            "name": names[key],
            "texts": [text for text in texts if text],
            "fixed": fixed,
            "position": None if fixed else order.index(key) + 1,
            "off": None if fixed or key in shown else WHY_OFF[key],
        }

    rows = [
        *(row(key, "first") for key in FIRST),
        *(row(key) for key in order),
        *(row(key, "last") for key in LAST),
    ]
    return {
        "rows": rows,
        "others": list(by_slot.values()),
        "places": range(1, len(usual) + 1),
        "usual": " ".join(usual),
        "is_usual": tuple(order) == usual,
        "movable": movable,
    }


def order_review(before, after, shown, own=()):
    """The whole form's pages in order, now and after a change, in words.

    ``own`` are the titles of the parish's own pages by their names.

    A page that isn't ``shown`` now is in both, since it keeps its place, and
    ``off`` says so.
    """

    names = NAMES | dict(own)

    def lines(order):
        """Every page of the form in one order."""
        return [
            {"name": names[key], "off": key in BUILT_IN and key not in shown}
            for key in (*FIRST, *order, *LAST)
        ]

    return {"now": lines(before), "after": lines(after)}
