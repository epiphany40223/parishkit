"""The Family form's three "cannot" boxes on Pages and emails (#1063).

Request-free: ``box_list`` builds what the Family form tab draws under its pages,
``posted_boxes`` reads what it posts, and ``box_changes`` says a change in words.
``campaigns.family_pages`` holds the rule and the stored value; ``page_order_views``
saves the boxes with the order of the pages, in one change.
"""

from django.utils.translation import gettext_lazy as _

from parishkit.stewardship.campaigns.family_pages import (
    BOXES,
    attend_page,
    boxes_off,
    with_boxes,
)
from parishkit.stewardship.web.refusals import UserFacingError, UserFacingStale

# In the order a Family meets them, each with what switching it off means.
NAMES = {
    "cannot_attend": _("Cannot attend Mass"),
    "cannot_serve": _("Cannot participate in Ministries"),
    "cannot_give": _("Cannot contribute financially"),
}
NOTES = {
    "cannot_attend": _("While it is off, no Family sees it and its page can't change."),
    "cannot_serve": _(
        "While it is off, nobody can skip the question about Ministries."
    ),
    "cannot_give": _(
        "While it is off, each Family has to fill in a pledge. 0 is allowed."
    ),
}
# The two boxes that stay with the choices they switch off: the module that asks for
# those, and where the box stands.
_WITH = {
    "cannot_serve": ("ministry", _("Each person's page")),
    "cannot_give": ("financial", _("Financial stewardship")),
}
# Why the page that holds "cannot attend Mass" can't be deleted.
HELD = _(
    "“Cannot attend Mass” is on this page. To delete the page, first choose another "
    "page for that box, or switch it off, under “Cannot” boxes, and save."
)
HELD_LOCKED = _(
    "“Cannot attend Mass” is on this page, and that box can't change once the "
    "campaign is scheduled or live. So this page can't be deleted. You can still "
    "move it and edit its text."
)
LOCKED = _("These boxes can't change once the campaign is scheduled or live.")


def asked_boxes(values):
    """The boxes that this campaign's form can have, by the modules that are on."""
    modules = values["modules"]
    return [name for name in NAMES if name not in _WITH or _WITH[name][0] in modules]


def page_names(names):
    """The pages' names by the slots of their texts, from those of the list's rows
    (``page_order.NAMES`` and the own pages)."""
    return dict(names) | {"census": _("Family information")}


def attend_pages(values, pages, order):
    """The slots of the pages that may hold "cannot attend Mass", in the form's order.

    Each is one that every Family has: the household's page, not a Member's, and no
    Closing page without words. ``pages`` are the texts' rows
    (``content_views.catalog_entries``) and ``order`` the movable pages in the form.
    """
    left_out = {page["slot"] for page in pages if page.get("unseen")}
    if "census" not in values["modules"]:
        left_out.add("people")
    shown = [page for page in order if page not in left_out]
    return ["welcome", *("census" if page == "people" else page for page in shown)]


def box_list(values, pages, order, names, *, locked):
    """What the tab draws of the boxes: a row for each that the form can have, whether
    it is ``on``, and the ``pages`` that "cannot attend Mass" can be on. A page that
    is no longer in the form, which only a box that is off can name, gives way to
    Welcome."""
    named, off = page_names(names), boxes_off(values)
    slots = attend_pages(values, pages, order)
    chosen = attend_page(values)
    if chosen not in slots:
        chosen = "welcome"
    return {
        "locked": locked,
        "rows": [
            {
                "key": key,
                "name": NAMES[key],
                "note": NOTES[key],
                "on": key not in off,
                "page": _WITH[key][1] if key in _WITH else None,
            }
            for key in asked_boxes(values)
        ],
        "pages": [
            {"slot": slot, "name": named[slot], "chosen": slot == chosen}
            for slot in slots
        ],
    }


def posted_boxes(posted, values, slots, *, locked):
    """The new ``family_boxes`` value, or None, from the tab's fields.

    ``box_offered`` names each box the page drew and ``box`` those that are ticked. A
    box that wasn't drawn, because its module is off, stays as it is, and so does the
    page of a box that is off. A request without these fields changes none.
    """
    offered, on = posted.getlist("box_offered"), posted.getlist("box")
    if not offered and not on and "attend_page" not in posted:
        return values.get(BOXES)
    if locked:
        raise UserFacingStale(
            LOCKED, fix=_("Nothing was changed. Reload the page."), reason="stale_page"
        )
    asked = asked_boxes(values)
    if sorted(offered) != sorted(asked) or sorted(on) != sorted(set(on) & set(asked)):
        raise UserFacingError(
            _("The list of boxes isn't complete."),
            fix=_("Nothing was changed. Reload the page and try again."),
        )
    off = (boxes_off(values) - set(asked)) | (set(asked) - set(on))
    page = attend_page(values)
    if "cannot_attend" not in off:
        page = posted.get("attend_page") or (page if page in slots else "welcome")
        if page not in slots:
            raise UserFacingError(
                _("“Cannot attend Mass” can't be on that page."),
                fix=_(
                    "Nothing was changed. Choose a page that is in every Family's form."
                ),
            )
    return with_boxes(off, page)


def box_changes(before, after, names, *, left_text, left_shown=True):
    """A change of the boxes in sentences; empty without one.

    ``before`` and ``after`` are the campaign's values, and ``left_text`` whether the
    place of "cannot attend Mass" goes out of the text of the page that it leaves.
    ``left_shown`` is whether that page is in the form: the text of one that is
    switched off can't be edited.
    """
    old, new, named = boxes_off(before), boxes_off(after), page_names(names)
    pages = {
        "old": named.get(attend_page(before)),
        "new": named.get(attend_page(after)),
    }
    on, moved = "cannot_attend" not in new, attend_page(before) != attend_page(after)
    said = {
        "cannot_attend": _(
            "“Cannot attend Mass” is switched off: Families no longer see it."
        ),
        "cannot_serve": _(
            "“Cannot participate in Ministries” is switched off: Families no longer "
            "see it, and nobody can skip the question about Ministries."
        ),
        "cannot_give": _(
            "“Cannot contribute financially” is switched off: Families no longer see "
            "it, and have to fill in a pledge. 0 is allowed."
        ),
    }
    lines = [said[name] for name in NAMES if name in new - old]
    lines += [
        _("“%(box)s” is switched on: Families see it again.") % {"box": NAMES[name]}
        for name in NAMES
        if name in old - new
    ]
    if on and moved:
        lines.append(
            _(
                "“Cannot attend Mass” goes from “%(old)s” to “%(new)s”. It stands at "
                "the end of that page. To place it within the text, edit the text "
                "afterwards and choose Form part."
            )
            % pages
        )
    if left_text:
        said_left = (
            _(
                "The box is also taken out of the text of “%(old)s”. The words there "
                "stay: if they mention the box, edit them after you save."
            )
            if left_shown
            else _(
                "The box is also taken out of the text of “%(old)s”, a page that is "
                "not in the form now. The words there stay."
            )
        )
        lines.append(said_left % pages)
    if new - old:
        lines += [
            _(
                "If one of your texts mentions a box that is now off, edit that text "
                "after you save."
            ),
            _(
                "If a Family ticked a box in Testing that is now off, that answer "
                "stays in the reports until the Family submits again. Going live "
                "deletes all Testing answers."
            ),
        ]
    if new != old:
        lines.append(
            _(
                "The site's public Privacy policy names only the boxes that are on, so "
                "it changes too."
            )
        )
    return lines
