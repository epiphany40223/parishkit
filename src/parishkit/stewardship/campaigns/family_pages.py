"""The order of the Family form's pages (#1063).

The campaign value ``family_pages`` is to hold a parish's own order, as
``{"order": ["closing", "people", "financial", "additional"]}`` (the Family page
designer's spec, "Stored design"). Nothing can set it yet: ``campaign_values``
refuses it. A campaign without it has the built-in order.

Welcome always comes before these parts, and Review and Thank you after them, so
no order names those. A part whose module or setting is off keeps its place and
isn't shown.
"""

KEY = "family_pages"
# The parts a parish may order, in the built-in order. ``people`` is Family
# information with every Member's page. family-v1.js knows the others by the start
# of a page's key, a field's id and an error's path (inOrder).
BUILT_IN = ("people", "financial", "closing", "additional")


def page_order(values):
    """The parts in the order of a campaign's ``values``, or None if built in.

    Every part is in the result once, whatever is stored, so no Family's form
    lacks a page or has one twice: an unknown name or a repeat is passed over,
    and a part that isn't named follows the named ones, in the built-in order. A
    value of another shape counts as none. None, and not the built-in order
    spelled out, keeps that form and its digest as they were before there was an
    order.
    """
    stored = values.get(KEY)
    named = stored.get("order") if type(stored) is dict else None
    if type(named) is not list:
        return None
    known = [name for name in named if type(name) is str and name in BUILT_IN]
    order = tuple(dict.fromkeys([*known, *BUILT_IN]))
    return None if order == BUILT_IN else order
