"""Changes of a campaign's ``family_pages`` value (#1063), allowed or refused.

One list for Python's rule (``campaigns/family_pages.py``) and SQL's
(``stewardship_family_pages_change_v1``), so the two can't differ. Below it are the
lists of the three boxes, of the parish's own questions and of the answers to them.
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


def tick(number, page="welcome", **others):
    """A tick box."""
    return {
        "id": number,
        "page": page,
        "kind": "tick",
        "words": "I want a visit",
        "mandatory": False,
    } | others


def written(number, page="welcome", **others):
    """A question with a short answer."""
    return (
        tick(number, page) | {"kind": "text", "words": "What should we ask?"} | others
    )


def choice(number, *ids, last=None, page="welcome", **others):
    """A Choose one with these choices, the first two IDs unless named."""
    ids = ids or (1, 2)
    return (
        tick(number, page)
        | {
            "kind": "choice",
            "words": "How do you come to Mass?",
            "last_choice_id": max(ids) if last is None else last,
            "choices": [{"id": one, "words": f"Way {one}"} for one in ids],
        }
        | others
    )


def asked(*rows, last=None):
    """A ``family_questions`` value with these questions, in this order."""
    return {
        "last_id": max((row["id"] for row in rows), default=0)
        if last is None
        else last,
        "questions": list(rows),
    }


def worded(words):
    """The ways to give a question, a choice or both these words."""
    first = {"id": 1, "words": words}
    return (
        asked(tick(1, words=words)),
        asked(choice(1, choices=[first, {"id": 2, "words": "Way 2"}])),
    )


THREE = asked(tick(1), choice(2, mandatory=True), written(3, mandatory=True))
# Changes of the questions: (before, after, the campaign's other values, allowed); None
# is no value. The campaign has the census and Additional information, unless they say.
QUESTION_CHANGES = [
    (None, THREE, {}, True),
    (None, asked(written(3), tick(1), last=9), {}, True),
    (None, asked(*(tick(n) for n in range(1, 11))), {}, True),
    (None, asked(*(tick(n) for n in range(1, 12))), {}, False),
    (None, asked(last=1), {}, True),
    (None, asked(tick(999_999)), {}, True),
    (None, asked(tick(1_000_000)), {}, False),
    # The value's one form.
    (None, {}, {}, False),
    (None, [], {}, False),
    (None, "x", {}, False),
    (None, 1, {}, False),
    (None, asked(), {}, False),
    (None, {"questions": []}, {}, False),
    (None, {"last_id": 1}, {}, False),
    (None, asked(tick(1)) | {"more": 1}, {}, False),
    (None, {"last_id": 1, "questions": {}}, {}, False),
    (None, {"last_id": 1, "questions": None}, {}, False),
    (None, {"last_id": 1, "questions": [1]}, {}, False),
    (None, {"last_id": 1, "questions": [None]}, {}, False),
    (None, {"last_id": 1, "questions": [[1]]}, {}, False),
    # The IDs: whole numbers from 1, once each, none above the highest given.
    *(
        (None, asked(tick(wrong), last=5), {}, False)
        for wrong in (0, -1, 6, 1.5, "1", True, None, [1])
    ),
    *(
        (None, asked(tick(1)) | {"last_id": wrong}, {}, False)
        for wrong in (0, 1.5, "1", True, None, [1])
    ),
    (None, asked(tick(1), written(1)), {}, False),
    # Each question's keys and types.
    (None, asked(tick(1) | {"more": 1}), {}, False),
    *(
        (
            None,
            asked({k: v for k, v in choice(1).items() if k != gone}, last=1),
            {},
            False,
        )
        for gone in choice(1)
    ),
    (None, asked(tick(1) | {"choices": [], "last_choice_id": 1}), {}, False),
    *(
        (None, asked(tick(1, kind=wrong)), {}, False)
        for wrong in ("choice", "number", "", None, 1, ["tick"])
    ),
    (None, asked(choice(1, kind="text")), {}, False),
    *(
        (None, asked(written(1, mandatory=wrong)), {}, False)
        for wrong in (None, 1, "true", [])
    ),
    (None, asked(tick(1, mandatory=True)), {}, False),
    # Two to ten choices, each with an ID of its own and its words.
    (None, asked(choice(1, *range(1, 11))), {}, True),
    (None, asked(choice(1, *range(1, 12))), {}, False),
    (None, asked(choice(1, 1)), {}, False),
    (None, asked(choice(1, 5, 2, last=7)), {}, True),
    (None, asked(choice(1, 1, 1)), {}, False),
    (None, asked(choice(1, 1, 2, last=1)), {}, False),
    (None, asked(choice(1, last=None) | {"last_choice_id": None}), {}, False),
    (None, asked(choice(1, choices=None)), {}, False),
    (None, asked(choice(1, choices={})), {}, False),
    (None, asked(choice(1, choices=["a", "b"])), {}, False),
    (None, asked(choice(1, choices=[{"id": 1}, {"id": 2}])), {}, False),
    (
        None,
        asked(choice(1, choices=[{"id": n, "words": "x", "more": 1} for n in (1, 2)])),
        {},
        False,
    ),
    # The words are plain, as a page's title.
    (None, asked(tick(1, words="x" * 300)), {}, True),
    (None, asked(tick(1, words="x" * 301)), {}, False),
    (None, asked(tick(1, words="\U0001f331" * 300)), {}, True),
    (
        None,
        asked(choice(1, choices=[{"id": n, "words": "x" * 100} for n in (1, 2)])),
        {},
        True,
    ),
    (
        None,
        asked(choice(1, choices=[{"id": n, "words": "x" * 101} for n in (1, 2)])),
        {},
        False,
    ),
    *(
        (None, value, {}, True)
        for words in ("¿Cómo está? – “2027”", "می\u200cخواهیم", "\u2764\ufe0f")
        for value in worded(words)
    ),
    *(
        (None, value, {}, False)
        for words in (
            "",
            " Who?",
            "Who? ",
            "\u00a0Who?",
            "Who?\u2028",
            "Who?\u0085",
            "Who\nis it?",
            "Who\tis it?",
            "Who\u0085is it?",
            "Who\u007f?",
            "{{ parish_name }}",
            "\u200b",
            "\u2800\u3164",
            "\U000e0041",
            None,
            7,
            ["Who?"],
        )
        for value in worded(words)
    ),
    # The page is one that every Family has.
    (
        None,
        asked(tick(1, "closing"), tick(2, "census"), tick(3, "additional")),
        {},
        True,
    ),
    (None, asked(tick(1, "additional")), {"additional_information": False}, False),
    (None, asked(tick(1, "financial")), {}, False),
    (None, asked(tick(1, "financial")), {"modules": ["census", "financial"]}, True),
    (None, asked(tick(1, "census")), {"modules": ["financial"]}, False),
    (None, asked(tick(1, "own_1")), {"family_pages": ONE}, True),
    (None, asked(tick(1, "own_1")), {}, False),
    (None, asked(tick(1, "own_1")), {"family_pages": design(last=1)}, False),
    *(
        (None, asked(tick(1, wrong)), {"family_pages": ONE}, False)
        for wrong in (
            "own_10",
            "own_01",
            "own_1\n",
            "own_1000000",
            "member_census",
            "ministry",
            "review",
            "people",
            "",
            None,
            1,
            ["welcome"],
        )
    ),
    # Reword, move, delete and make mandatory. The highest IDs given stay.
    (THREE, asked(written(3, words="Why?"), tick(1, "closing"), last=3), {}, True),
    (THREE, asked(tick(1), choice(2), written(3)), {}, True),
    (THREE, asked(last=3), {}, True),
    (asked(last=3), asked(tick(4)), {}, True),
    (asked(choice(1, 1, 2, 3)), asked(choice(1, 3, 1, last=3)), {}, True),
    (asked(choice(1, 1, 2, last=3)), asked(choice(1, 1, 4)), {}, True),
    # No way to give an ID a second time, or to read an answer as another kind.
    (THREE, None, {}, False),
    (asked(last=3), None, {}, False),
    (THREE, asked(tick(1), last=2), {}, False),
    (asked(tick(1), last=3), asked(tick(1), tick(3)), {}, False),
    (asked(tick(1), last=3), asked(tick(1), tick(2), last=4), {}, False),
    (THREE, asked(written(1), last=3), {}, False),
    (THREE, asked(tick(3), last=3), {}, False),
    (asked(choice(1, 1, 2, 3)), asked(choice(1, 1, 2)), {}, False),
    (asked(choice(1, 1, 2, last=3)), asked(choice(1, 1, 2, 3)), {}, False),
    (asked(choice(1, 1, 2, last=3)), asked(choice(1, 1, 2, 3, last=4)), {}, False),
    # A new question's choices begin again.
    (asked(choice(1, 1, 2, last=9)), asked(choice(2, 1, 2)), {}, True),
]

# Answers to one question with ID 5: (the question, what is sent, what is stored). None
# is stored for no answer, which is right only when the question isn't mandatory, and
# WRONG for an answer that the question doesn't take.
WRONG = object()
NOTHING_SEEN = ("", "   ", "\n\t", "\u200b", "\u200b\n\u200b", "\u2800", "\u00a0\u3164")
ANSWERS = [
    (tick(5), True, True),
    (tick(5), False, None),
    *((tick(5), wrong, WRONG) for wrong in (None, 1, "true", "", [], {})),
    (choice(5, 1, 3), 3, 3),
    *(
        (choice(5, 1, 3), wrong, WRONG)
        for wrong in (None, 0, 2, 4, -1, 1.5, "1", "", True, False, [1], {"id": 1})
    ),
    (written(5), "Ann knows the way", "Ann knows the way"),
    (written(5), "  Ann\r\nBob\t ", "Ann\r\nBob"),
    (written(5), "{{ parish_name }}", "{{ parish_name }}"),
    (written(5), "x" * 500, "x" * 500),
    (written(5), "\U0001f331" * 500, "\U0001f331" * 500),
    (written(5), "x" * 501, WRONG),
    (written(5), "e\u0301", "\u00e9"),
    (written(5), "a\u0085b", "a\u0085b"),
    *((written(5), value, None) for value in NOTHING_SEEN),
    *(
        (written(5), wrong, WRONG)
        for wrong in (None, 1, True, ["x"], {}, "a\u0001b", "a\u000bb", "a\u007fb")
    ),
]
