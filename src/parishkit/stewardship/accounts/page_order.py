"""The Family pages list on Pages and emails: the form's pages in order (#1063).

Request-free: ``page_list`` builds the list's rows and ``order_review`` what a
change's review says. ``campaigns.family_pages`` holds the rule and the stored
value; ``page_order_views`` saves a change.
"""

from django.utils.translation import gettext_lazy as _

from parishkit.stewardship.campaigns.family_pages import BUILT_IN, page_order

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
    Closing is shown while its text has words, as the form itself decides."""
    modules = set(values["modules"])
    shown = {
        "people": bool(modules & {"census", "ministry"}),
        "financial": "financial" in modules,
        "closing": any(p["slot"] == "closing" and p["has_text"] for p in pages),
        "additional": values["additional_information"],
    }
    return {part for part in BUILT_IN if shown[part]}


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
    order = page_order(values) or BUILT_IN
    shown = shown_parts(values, pages)

    def row(key, fixed=None):
        """One page's row."""
        texts = [by_slot.pop(slot, None) for slot in TEXTS.get(key, (key,))]
        return {
            "key": key,
            "name": NAMES[key],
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
        "places": range(1, len(BUILT_IN) + 1),
        "usual": " ".join(BUILT_IN),
        "is_usual": tuple(order) == BUILT_IN,
        "movable": movable,
    }


def order_review(before, after, shown):
    """The whole form's pages in order, now and after a change, in words.

    A page that isn't ``shown`` now is in both, since it keeps its place, and
    ``off`` says so.
    """

    def lines(order):
        """Every page of the form in one order."""
        return [
            {"name": NAMES[key], "off": key in BUILT_IN and key not in shown}
            for key in (*FIRST, *order, *LAST)
        ]

    return {"now": lines(before), "after": lines(after)}
