"""Changes of a campaign's ``family_pages`` value (#1063), allowed or refused.

One list for Python's rule (``campaigns/family_pages.py``) and SQL's
(``stewardship_family_pages_change_v1``), so the two can't differ.
"""

MOVED = ["closing", "people", "financial", "additional"]
BUILT_IN = ["people", "financial", "closing", "additional"]
ORDER = {"order": MOVED}


def design(*ids, last, order=None, title="Our building"):
    """A value with these own pages, placed first unless ``order`` says."""
    return {
        "order": order or [*(f"own_{number}" for number in ids), *BUILT_IN],
        "own": [{"id": number, "title": title} for number in ids],
        "last_id": last,
    }


ONE = design(1, last=1)
# (before, after, allowed); None is no value.
CHANGES = [
    # As before own pages: an order alone, and back to none.
    (None, None, True),
    (None, ORDER, True),
    (ORDER, None, True),
    (ORDER, {"order": MOVED[::-1]}, True),
    # The usual order spelled out, and an incomplete, doubled or unknown page.
    (None, {"order": BUILT_IN}, False),
    (None, {"order": MOVED[:3]}, False),
    (None, {"order": [*MOVED, "closing"]}, False),
    (None, {"order": [*MOVED[:3], "closing"]}, False),
    (None, {"order": [*MOVED, "own_1"]}, False),
    (None, {"order": ["welcome", *MOVED]}, False),
    (None, {"order": [*MOVED[:3], 3]}, False),
    (None, {"order": []}, False),
    (None, {}, False),
    (None, MOVED, False),
    (None, "closing", False),
    (None, {"order": "closing"}, False),
    (None, ORDER | {"titles": {}}, False),
    # Own pages, up to five, wherever they stand.
    (None, ONE, True),
    (ORDER, design(1, 2, last=2, order=["own_2", *MOVED, "own_1"]), True),
    (None, design(1, 2, 3, 4, 5, last=5), True),
    (None, design(1, 2, 3, 4, 5, 6, last=6), False),
    (None, design(999_999, last=999_999), True),
    (None, design(1_000_000, last=1_000_000), False),
    # Each stands in the order once, by its whole name.
    (None, design(1, last=1, order=BUILT_IN), False),
    (None, design(1, last=1, order=["own_10", *BUILT_IN]), False),
    (None, design(1, last=1, order=["own_1", "own_1", *BUILT_IN]), False),
    (None, design(1, last=1, order=["own_1", *BUILT_IN[:3]]), False),
    # The IDs: whole numbers from 1, ascending, none above the highest given.
    (None, design(2, 1, last=2), False),
    (None, design(1, 1, last=1, order=["own_1", *BUILT_IN]), False),
    (None, design(2, last=1), False),
    (None, design(0, last=1), False),
    (None, design(1, last=0), False),
    (None, design(1, last="1"), False),
    (None, design("1", last=1), False),
    (None, design(1.5, last=2), False),
    (None, design(True, last=1), False),
    (None, design(1, last=None), False),
    (None, ONE | {"own": {}}, False),
    (None, ONE | {"own": [1]}, False),
    (None, ONE | {"own": [{"id": 1}]}, False),
    (None, ONE | {"own": [ONE["own"][0] | {"text": "x"}]}, False),
    (None, {"order": MOVED, "own": []}, False),
    (None, {"order": MOVED, "last_id": 1}, False),
    # A title is plain words.
    (None, design(1, last=1, title="x" * 100), True),
    (None, design(1, last=1, title="Año nuevo – “2027”"), True),
    (None, design(1, last=1, title="x" * 101), False),
    (None, design(1, last=1, title=""), False),
    (None, design(1, last=1, title=" Our building"), False),
    (None, design(1, last=1, title="Our\nbuilding"), False),
    (None, design(1, last=1, title="Our\u0085building"), False),
    (None, design(1, last=1, title="{{ parish_name }}"), False),
    (None, design(1, last=1, title=7), False),
    # It is seen: not only characters that draw nothing. Beside others they may stand.
    (None, design(1, last=1, title="\u200b"), False),
    (None, design(1, last=1, title="\u202e\u2060\u00ad"), False),
    (None, design(1, last=1, title="\u2800\u2003\u3164\ufe0f"), False),
    (None, design(1, last=1, title="\U000e0041"), False),
    (None, design(1, last=1, title="می\u200cخواهیم"), True),
    (None, design(1, last=1, title="\u2764\ufe0f"), True),
    (None, design(1, last=1, title="\U0001f331"), True),
    # No kind of space at its ends.
    (None, design(1, last=1, title="\u00a0Our building"), False),
    (None, design(1, last=1, title="Our building\u2003"), False),
    (None, design(1, last=1, title="Our building\u2028"), False),
    (None, design(1, last=1, title="Our\u3000building"), True),
    # Rename, delete and move. The highest ID given stays, also with no page left.
    (ONE, design(1, last=1, title="Our roof"), True),
    (ONE, design(last=1), True),
    (ONE, design(last=1, order=MOVED), True),
    (design(last=1), design(2, last=2), True),
    (design(1, 3, last=4), design(3, last=4), True),
    (design(1, 3, last=4), design(3, 5, last=5), True),
    (design(1, 3, last=4), design(1, 3, 7, last=7), True),
    # No way to give an ID a second time.
    (design(last=1), ONE, False),
    (design(last=1), design(1, last=2), False),
    (design(1, 3, last=4), design(1, 3, 4, last=4), False),
    (design(1, 3, last=4), design(1, 2, 3, last=5), False),
    (design(1, 3, last=4), design(1, 3, last=3), False),
    (ONE, None, False),
    (design(last=1), None, False),
    (ONE, ORDER, False),
]


def boxes(*off, page="welcome"):
    """A ``family_boxes`` value: the boxes that are off and "cannot attend"'s page."""
    return {"off": list(off), "attend_page": page}


ATTEND, GIVE, SERVE = "cannot_attend", "cannot_give", "cannot_serve"
# Designs of the three boxes: (the value, the campaign's other values, allowed).
# The campaign has the census and Additional information, unless they say.
DESIGNS = [
    (boxes(ATTEND), {}, True),
    (boxes(GIVE), {}, True),
    (boxes(SERVE), {}, True),
    (boxes(ATTEND, GIVE, SERVE), {}, True),
    # One stored form: sorted, once each, and no value for the usual design.
    (boxes(), {}, False),
    (boxes(GIVE, ATTEND), {}, False),
    (boxes(GIVE, GIVE), {}, False),
    (boxes("cannot_sing"), {}, False),
    (boxes(GIVE, "cannot_sing"), {}, False),
    (boxes(GIVE, 1), {}, False),
    (boxes(GIVE, None), {}, False),
    ({"off": GIVE, "attend_page": "welcome"}, {}, False),
    ({"off": {GIVE: True}, "attend_page": "welcome"}, {}, False),
    ({"off": None, "attend_page": "closing"}, {}, False),
    ({"off": [GIVE]}, {}, False),
    ({"attend_page": "closing"}, {}, False),
    (boxes(GIVE) | {"more": 1}, {}, False),
    ({}, {}, False),
    ([], {}, False),
    ("welcome", {}, False),
    (None, {}, False),
    # The page is one that every Family has.
    (boxes(page="census"), {}, True),
    (boxes(page="closing"), {}, True),
    (boxes(page="additional"), {}, True),
    (boxes(GIVE, page="additional"), {}, True),
    (boxes(page="additional"), {"additional_information": False}, False),
    (boxes(page="financial"), {}, False),
    (boxes(page="financial"), {"modules": ["census", "financial"]}, True),
    (boxes(page="census"), {"modules": ["financial"]}, False),
    (boxes(page="member_census"), {}, False),
    (boxes(page="ministry"), {}, False),
    (boxes(page="review"), {}, False),
    (boxes(page="people"), {}, False),
    (boxes(page=""), {}, False),
    (boxes(page=None), {}, False),
    (boxes(page=1), {}, False),
    (boxes(page=["closing"]), {}, False),
    # An own page that there is, by its whole name.
    (boxes(page="own_1"), {"family_pages": ONE}, True),
    (boxes(ATTEND, page="own_1"), {"family_pages": ONE}, True),
    (boxes(page="own_1"), {}, False),
    (boxes(page="own_1"), {"family_pages": design(last=1)}, False),
    (boxes(page="own_1"), {"family_pages": ORDER}, False),
    (boxes(page="own_10"), {"family_pages": ONE}, False),
    (boxes(page="own_01"), {"family_pages": ONE}, False),
    (boxes(page="own_1\n"), {"family_pages": ONE}, False),
    (boxes(page="own_1000000"), {"family_pages": ONE}, False),
    # A box that is off keeps no module, no setting and no own page.
    (boxes(ATTEND, page="own_1"), {}, True),
    (boxes(ATTEND, page="own_1"), {"family_pages": design(last=1)}, True),
    (boxes(GIVE, page="own_1"), {"family_pages": design(last=1)}, False),
    (boxes(ATTEND, page="own_01"), {}, False),
    (boxes(ATTEND, page="own_1\n"), {}, False),
    (boxes(ATTEND, page="own_1000000"), {}, False),
    (boxes(ATTEND, page="financial"), {}, True),
    (boxes(ATTEND, page="additional"), {"additional_information": False}, True),
    (boxes(GIVE, page="additional"), {"additional_information": False}, False),
    (boxes(ATTEND, page="review"), {}, False),
]
