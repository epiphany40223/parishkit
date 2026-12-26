"""The Family form's pages that a parish orders, and its own pages (#1063).

The campaign value ``family_pages`` is, for a parish that only moved pages::

    {"order": ["closing", "people", "financial", "additional"]}

and once it ever made a page of its own (the Family page designer's spec,
"Stored design")::

    {"order": ["own_2", "people", "financial", "closing", "additional"],
     "own": [{"id": 2, "title": "Our building"}], "last_id": 3}

``validate`` holds the one stored form of each design, so a campaign with the
built-in order that never had an own page has no such value. ``last_id`` is the
highest ID ever given: it stays when the last own page is deleted, and
``keeps_ids`` refuses a change that could give an ID again. SQL's
``stewardship_family_pages_change_v1`` (migration 0274) is the twin of both; one
list of cases tests the two.

An own page is named ``own_<id>`` everywhere: in ``order``, as the slot of its
text in the document's ``content`` section, and as its key in the form. That
name is compared whole, never by its start (``own_10`` isn't ``own_1``).

Welcome always comes before these pages, and Review and Thank you after them, so
no order names those. A page whose module or setting is off keeps its place and
isn't shown (``with_shown_order``).

The campaign value ``family_boxes`` is the design of the three built-in "cannot"
boxes: which are switched off, and the page that holds "cannot attend Mass", by its
text's slot::

    {"off": ["cannot_give"], "attend_page": "own_2"}

It is absent while all three are on and "cannot attend" is on Welcome.
``validate_boxes`` is its rule, and SQL's twin is ``stewardship_family_design_v1``
(migration 0278).

The parish's own questions, each on one of these pages, are in
``campaigns/family_questions.py``.
"""

import re
from html import unescape

from parishkit.stewardship.schema_primitives import invalid, text

KEY = "family_pages"
# The built-in pages a parish may order, in the built-in order. ``people`` is
# Family information with every Member's page. family-v1.js knows the others by
# the start of a page's key, a field's id and an error's path (inOrder).
BUILT_IN = ("people", "financial", "closing", "additional")
# The keys of a design with own pages, of each own page, and of the boxes. The campaign
# setup file's test holds its writer to them.
DESIGN_KEYS = frozenset({"order", "own", "last_id"})
OWN_KEYS = frozenset({"id", "title"})
BOXES_KEYS = frozenset({"off", "attend_page"})
# At most five, for the Families' sake: each is one more press of Next.
OWN_LIMIT = 5
TITLE_LIMIT = 100
LAST_ID_LIMIT = 999_999
# A character that is seen: not a space, nor one of those that draw nothing (joiners,
# direction marks, fillers, variation selectors, tags). SQL's rule has the same list.
_SEEN = re.compile(
    r"[^\u0020\u00a0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000"
    r"\u00ad\u034f\u061c\u115f\u1160\u17b4\u17b5\u180b-\u180f\u200b-\u200f"
    r"\u202a-\u202e\u2060-\u206f\u2800\u3164\ufe00-\ufe0f\ufeff\uffa0"
    r"\U000e0000-\U000e0fff]"
)
BOXES = "family_boxes"
# The three "cannot" boxes, each by its name in a response's answers, as sorted.
SWITCHES = ("cannot_attend", "cannot_give", "cannot_serve")
QUESTIONS = "family_questions"
# What the system adds to a page, as a form part that its text may place.
_SYSTEM = dict.fromkeys(("census", "financial", "additional"), frozenset({"system"}))


def boxes_off(values):
    """The names of the "cannot" boxes that a campaign has switched off."""
    return frozenset((values.get(BOXES) or {"off": ()})["off"])


def attend_page(values):
    """The slot of the page that holds "cannot attend Mass", also while it is off."""
    return (values.get(BOXES) or {"attend_page": "welcome"})["attend_page"]


def questions(values):
    """The parish's own questions (``campaigns/family_questions.py``), in its order."""
    return (values.get(QUESTIONS) or {"questions": ()})["questions"]


def with_boxes(off, page):
    """The value with the boxes ``off`` and "cannot attend Mass" on ``page``.

    None (no value) for the three boxes on, where they always were.
    """
    if not off and page == "welcome":
        return None
    return {"off": [name for name in SWITCHES if name in off], "attend_page": page}


def holds_attend(values, slot):
    """Whether "cannot attend Mass" keeps the page with this text in the form: a box
    that is off holds none."""
    return slot == attend_page(values) and "cannot_attend" not in boxes_off(values)


def parts(values):
    """The form parts that each page's text may place, by the text's slot: what the
    system adds to that page, "cannot attend Mass" on the page that holds it, and the
    parish's own questions, each on its page.

    A box that is off may still have its place in the text, where it draws nothing,
    so switching it changes no text. A page that isn't named has no part.
    """
    result = dict(_SYSTEM)
    asked = ((one["page"], f"question_{one['id']}") for one in questions(values))
    for page, name in ((attend_page(values), "mass"), *asked):
        result[page] = result.get(page, frozenset()) | {name}
    return result


# The parts of a campaign without questions that keeps "cannot attend Mass" on Welcome.
PARTS = parts({})


def own_slot(identifier):
    """The name of the own page with this ID."""
    return f"own_{identifier}"


def _is_id(value):
    """Whether ``value`` can be an own page's ID."""
    return type(value) is int and 1 <= value <= LAST_ID_LIMIT


def own_pages(values):
    """Each own page's title by its name, in the order they were made.

    Like ``page_order`` it passes over what it can't read, so that no stored
    value breaks a Family's form.
    """
    stored = values.get(KEY)
    rows = stored.get("own") if type(stored) is dict else None
    return {
        own_slot(row["id"]): row["title"]
        for row in (rows if type(rows) is list else ())
        if type(row) is dict
        and _is_id(row.get("id"))
        and type(row.get("title")) is str
        and row["title"]
    }


def usual_order(values):
    """The built-in pages in the built-in order, then the parish's own."""
    return (*BUILT_IN, *own_pages(values))


def page_order(values):
    """The pages in the order of a campaign's ``values``, or None if built in.

    Every page is in the result once, whatever is stored, so no Family's form
    lacks a page or has one twice: an unknown name or a repeat is passed over,
    and a page that isn't named follows the named ones, in the usual order. A
    value of another shape counts as none. None, and not the built-in order
    spelled out, keeps that form and its digest as they were before there was an
    order.
    """
    stored = values.get(KEY)
    named = stored.get("order") if type(stored) is dict else None
    usual = usual_order(values)
    known = [
        name
        for name in (named if type(named) is list else ())
        if type(name) is str and name in usual
    ]
    order = tuple(dict.fromkeys([*known, *usual]))
    return None if order == BUILT_IN else order


def with_order(values, order):
    """The value that keeps ``order`` beside the own pages and the highest ID.

    None (no value) for the built-in order where no own page was ever made.
    """
    kept = {
        key: item for key, item in (values.get(KEY) or {}).items() if key != "order"
    }
    if not kept and tuple(order) == BUILT_IN:
        return None
    return {"order": list(order)} | kept


def with_shown_order(values, shown):
    """``with_order`` for a new order of the ``shown`` pages alone, each once.

    A page that isn't shown keeps its stored place, counted from the first page:
    the shown ones fill the other places in their new order. So it comes back
    where it stood, and a move that is taken back leaves nothing changed. Once the
    shown pages stand in the usual order, every page does, so the usual order is
    whole and not only as far as it is seen.
    """
    usual = usual_order(values)
    if tuple(shown) == tuple(page for page in usual if page in shown):
        return with_order(values, usual)
    moved = iter(shown)
    return with_order(
        values,
        [
            next(moved) if page in shown else page
            for page in page_order(values) or usual
        ],
    )


def with_page(values, title):
    """``(name, value)``: a new own page's name, and the value that has it too.

    Its ID is the highest one ever given, plus one, so it is always computed here
    from the applied value: ``last_id`` never falls, and one wrong ID would end
    Add a page for good. The page goes last. ValueError when no page can be added.
    """
    stored = values.get(KEY) or {}
    identifier = stored.get("last_id", 0) + 1
    if len(own_pages(values)) >= OWN_LIMIT or identifier > LAST_ID_LIMIT:
        raise ValueError("No page can be added.")
    name = own_slot(identifier)
    return name, {
        "order": [*(page_order(values) or usual_order(values)), name],
        "own": [*stored.get("own", []), {"id": identifier, "title": title}],
        "last_id": identifier,
    }


def with_title(values, name, title):
    """The value in which the own page ``name`` has ``title``."""
    stored = values[KEY]
    return stored | {
        "own": [
            row | {"title": title} if own_slot(row["id"]) == name else row
            for row in stored["own"]
        ]
    }


def without_page(values, name):
    """The value without the own page ``name``, whose ID stays taken."""
    stored = values[KEY]
    return stored | {
        "order": [page for page in stored["order"] if page != name],
        "own": [row for row in stored["own"] if own_slot(row["id"]) != name],
    }


def title_seen(title):
    """Whether a title holds a character that is seen."""
    return bool(_SEEN.search(title))


def plain_words(value, limit):
    """Refuse words of the parish's own that the form can't draw as they are: they must
    be seen, and a placeholder would show literally."""
    text(value, limit)
    if not title_seen(value) or re.search(r"[{}]", value):
        invalid()


def shown_slots(values):
    """The slots of the pages that every Family has and that may hold a part: not a
    Member's page, nor one whose module or setting is off."""
    shown = {"welcome", "closing", *own_pages(values)}
    shown |= {"census", "financial"} & set(values["modules"])
    return shown | ({"additional"} if values["additional_information"] else set())


def validate(value):
    """Refuse a present value that isn't the one stored form of a design.

    The order names every built-in page and every own page once, so no page that
    holds a part of the system's can be left out. In the built-in order it is
    refused without ``last_id``, since that is stored as no value at all.
    """
    if type(value) is not dict or set(value) not in (
        {"order"},
        DESIGN_KEYS,
    ):
        invalid()
    order, own, last = value["order"], value.get("own", []), value.get("last_id")
    if type(own) is not list or len(own) > OWN_LIMIT:
        invalid()
    if "last_id" in value and not _is_id(last):
        invalid()
    before = 0
    for row in own:
        if type(row) is not dict or set(row) != OWN_KEYS:
            invalid()
        if not _is_id(row["id"]) or not before < row["id"] <= last:
            invalid()
        # The page's one heading and its step's name.
        plain_words(row["title"], TITLE_LIMIT)
        before = row["id"]
    if (
        type(order) is not list
        or any(type(name) is not str for name in order)
        or sorted(order) != sorted((*BUILT_IN, *(own_slot(row["id"]) for row in own)))
        or (last is None and tuple(order) == BUILT_IN)
    ):
        invalid()


def validate_boxes(values):
    """Refuse a campaign whose ``family_boxes`` isn't the one stored form of a design.

    ``off`` is sorted. The page of "cannot attend Mass" is one that every Family has:
    not a Member's, nor one that is off or deleted. A box that is itself off holds no
    page: its own may be, also while the campaign is live, when this value can't
    change. That a Closing page has words is for
    ``content_schema.validate_content_records``, which has the texts.
    """
    value = values[BOXES]
    if type(value) is not dict or set(value) != BOXES_KEYS:
        invalid()
    off, page = value["off"], value["attend_page"]
    if type(off) is not list or off != [name for name in SWITCHES if name in off]:
        invalid()
    if type(page) is not str or (page == "welcome" and not off):
        invalid()
    known = page in _SYSTEM or re.fullmatch(r"own_[1-9][0-9]{0,5}", page)
    if page not in shown_slots(values) and not (known and "cannot_attend" in off):
        invalid()


def keeps_ids(before, after):
    """Whether a change from ``before`` to ``after`` gives no ID a second time.

    Both are valid values, or None for none. The highest ID never falls or goes,
    and a page that wasn't there gets a higher one than any before it.
    """
    before, after = before or {}, after or {}
    last = before.get("last_id", 0)
    old = {row["id"] for row in before.get("own", [])}
    return after.get("last_id", 0) >= last and all(
        row["id"] in old or row["id"] > last for row in after.get("own", [])
    )


def has_text(html):
    """True when page HTML shows visible text, not only empty tags.

    The Closing page is in the form only with such a text.
    """
    return bool(_words(html).strip())


def has_seen_text(html):
    """``has_text`` for an own page, whose text must also hold a character that is
    seen. (Closing keeps the rule that its saved texts were judged by.)"""
    return bool(_SEEN.search(_words(html)))


def _words(html):
    """The text of page HTML."""
    return unescape(re.sub(r"<[^>]*>", "", html))
