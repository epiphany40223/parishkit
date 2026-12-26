"""The rule for a parish's own order of the Family form's pages (#1063).

``browser/test_family_page_order.py`` shows the form following an order.
"""

from itertools import combinations, permutations

import pytest

from parishkit.stewardship.accounts.campaign_wizard import step_keys
from parishkit.stewardship.accounts.content_forms import page_slots
from parishkit.stewardship.accounts.page_order import (
    order_review,
    page_list,
    shown_order,
)
from parishkit.stewardship.campaigns.configuration import campaign_values
from parishkit.stewardship.campaigns.family_pages import (
    BUILT_IN,
    KEY,
    page_order,
    validate,
    with_order,
    with_shown_order,
)
from parishkit.stewardship.responses.inputs import definition_digest

from . import campaign_factory
from .family_pages_cases import ONE, design

OWN = ["closing", "people", "financial", "additional"]


@pytest.mark.parametrize(
    ("named", "expected"),
    [
        (OWN, OWN),
        # Nothing to say when the pages stand as they always did.
        (list(BUILT_IN), None),
        ([], None),
        # An unknown page, a repeat and a value that is no name are passed over.
        (["own-1", *OWN, "people", 3, None, ["closing"]], OWN),
        (["welcome", "review"], None),
        # A page that isn't named follows the named ones.
        (["additional"], ["additional", "people", "financial", "closing"]),
        (["closing", "closing"], ["closing", "people", "financial", "additional"]),
    ],
)
def test_every_part_is_in_the_order_once(named, expected):
    """No stored order can lose a page or draw one twice."""
    order = page_order({KEY: {"order": named}})
    assert order == (tuple(expected) if expected else None)


@pytest.mark.parametrize("stored", [None, {}, [], OWN, "closing", {"order": "closing"}])
def test_a_value_of_another_shape_is_no_order(stored):
    """A broken value gives the built-in form, never an error."""
    assert page_order({KEY: stored}) is None


def test_only_an_order_of_the_parishs_own_changes_the_forms_digest():
    """Without one, or with the built-in one, forms already open stay current."""
    values = campaign_factory.campaign()["values"]
    before = definition_digest(values)
    digests = [
        definition_digest(values | {KEY: {"order": order}})
        for order in (list(BUILT_IN), [], OWN, [*OWN, "unknown"], ["additional"])
    ]
    assert digests[:2] == [before, before]
    assert digests[2] == digests[3]
    assert len({before, *digests}) == 3


def test_a_complete_order_is_a_campaign_value():
    """An order names every part once. The usual one is stored as no value, so
    that putting it back gives today's form and digest again."""
    values = campaign_factory.campaign()["values"]
    campaign_values(values | {KEY: with_order(values, OWN)})
    assert with_order(values, OWN) == {"order": OWN}
    assert with_order(values, BUILT_IN) is None


# What a campaign with every page of the form asks for.
EVERY_MODULE = ["census", "ministry", "financial"]


def listed_pages(values, *, closing=True, locked=False):
    """The Family pages list for a campaign, with a Closing page or a deleted one."""
    pages = [
        {"slot": slot} for slot in page_slots(values) if closing or slot != "closing"
    ]
    return page_list(values, pages, movable=True, locked=locked)


def test_the_list_has_the_pages_in_the_form_and_the_others_apart():
    """In the form's order, counted without the pages that aren't in it. Those say
    why, and each text is listed once."""
    values = campaign_factory.campaign(
        modules=["census"], additional_information=False
    )["values"] | {KEY: {"order": OWN}}
    listed = listed_pages(values, closing=False)
    assert [
        (row["key"], str(row["fixed_label"]), row["position"]) for row in listed["rows"]
    ] == [
        ("welcome", "Always first", None),
        ("people", "None", 1),
        ("review", "Always next to last", None),
        ("thank_you", "Always last", None),
    ]
    assert [(page["key"], str(page["why"])) for page in listed["hidden"]] == [
        ("financial", "Financial stewardship is off."),
        ("additional", "Collect additional information is off."),
    ]
    people = listed["rows"][1]
    assert [text["slot"] for text in people["texts"]] == ["census", "member_census"]
    assert [text["slot"] for text in listed["others"]] == [
        "login_help",
        "pre_start",
        "post_end",
        "access_denied",
    ]
    listed = listed_pages(values)
    moved = [row["key"] for row in listed["rows"] if not row["fixed"]]
    assert (moved, listed["usual"]) == (["closing", "people"], "people closing")
    assert list(listed["places"]) == [1, 2] and not listed["is_usual"]


def test_only_closing_and_own_pages_can_be_deleted():
    """Every other page says why it is required, and by which setting."""
    values = campaign_factory.campaign(modules=EVERY_MODULE)["values"] | {KEY: ONE}
    listed = listed_pages(values)
    assert not listed["hidden"]
    rows = {row["key"]: row for row in listed["rows"]}
    free = {key for key, row in rows.items() if row["deletable"]}
    assert free == {"closing", "own_1"}
    for key, row in rows.items():
        assert bool(row["required"]) is (key not in free), key
    for key in ("people", "financial", "additional"):
        assert "Campaign settings" in str(rows[key]["required"])
        assert "off there" in str(rows[key]["required"])
    # Once those settings are locked, nobody is sent there to change one: not to
    # switch a page off, nor one on.
    for row in listed_pages(values, locked=True)["rows"]:
        assert "off there" not in str(row["required"])
    values |= {"modules": [], "additional_information": False}
    listed = listed_pages(values, locked=True)
    assert len(listed["hidden"]) == 3 and not listed["switchable"]
    assert all("scheduled or live" in str(page["why"]) for page in listed["hidden"])
    assert listed_pages(values)["switchable"]


@pytest.mark.parametrize(
    ("stored", "shown", "expected"),
    [
        # A hidden page keeps its place, counted from the first page.
        (
            ["people", "closing", "financial", "additional"],
            ["additional", "people", "financial"],
            ["additional", "closing", "people", "financial"],
        ),
        (
            ["closing", "people", "financial", "additional"],
            ["additional", "people", "financial"],
            ["closing", "additional", "people", "financial"],
        ),
        # Also at the end, and two of them.
        (
            ["financial", "people", "closing", "additional"],
            ["closing", "financial"],
            ["closing", "people", "financial", "additional"],
        ),
        # The shown pages in the usual order bring every page back to it.
        (
            ["closing", "financial", "people", "additional"],
            ["people", "financial"],
            None,
        ),
        (
            ["additional", "closing", "financial", "people"],
            ["people", "financial", "additional"],
            None,
        ),
    ],
)
def test_a_move_leaves_the_pages_that_are_not_shown_in_place(stored, shown, expected):
    """The stored order still names every built-in page, once."""
    value = with_shown_order({KEY: {"order": stored}}, shown)
    assert value == (expected and {"order": expected})
    if value:
        campaign_values(campaign_factory.campaign()["values"] | {KEY: value})


def test_every_move_among_shown_pages_can_be_taken_back():
    """Whatever is hidden: each shown page is where it was put, each hidden one
    where it was, and the way back restores the stored order."""
    for stored in permutations(BUILT_IN):
        values = {KEY: {"order": list(stored)}}
        for size in (2, 3):
            for some in combinations(BUILT_IN, size):
                before = [page for page in stored if page in some]
                usual = [page for page in BUILT_IN if page in some]
                for moved in permutations(some):
                    if list(moved) == usual or before == usual:
                        continue
                    value = with_shown_order(values, moved)
                    order = value["order"]
                    assert [page for page in order if page in some] == list(moved)
                    for at, page in enumerate(stored):
                        assert page in some or order[at] == page
                    back = with_shown_order({KEY: value}, before)
                    assert back == values[KEY]


def test_a_page_that_is_switched_on_again_comes_back_at_its_place():
    """Moved round while it was off, and shown as soon as its setting is on."""
    off = campaign_factory.campaign(modules=EVERY_MODULE, additional_information=False)[
        "values"
    ]
    off |= {KEY: {"order": ["people", "additional", "financial", "closing"]}}
    texts = [{"slot": "closing"}]
    assert shown_order(off, texts) == ("people", "financial", "closing")
    value = with_shown_order(off, ["closing", "people", "financial"])
    on = off | {KEY: value, "additional_information": True}
    assert shown_order(on, texts) == ("closing", "additional", "people", "financial")
    # An own page is always shown, and moves among them in the same way.
    value = design(1, last=1, order=["people", "additional", "own_1", *BUILT_IN[1:3]])
    value = with_shown_order(off | {KEY: value}, ["own_1", "closing", *BUILT_IN[:2]])
    assert value["order"] == ["own_1", "additional", "closing", "people", "financial"]
    validate(value)


def test_the_review_names_the_pages_of_the_form_now_and_after():
    """In words, and only those that a Family sees."""
    review = order_review(("people", "financial", "closing"), ("closing", "people"))
    assert [str(name) for name in review["now"]] == [
        "Welcome",
        "Family information and people",
        "Financial stewardship",
        "Closing page",
        "Review and submit",
        "Thank you",
    ]
    assert [str(name) for name in review["after"]][1:3] == [
        "Closing page",
        "Family information and people",
    ]


def test_an_order_alone_completes_the_pages_and_emails_step():
    """In the campaign wizard, as a saved text does."""
    change = {"operation": "update", "section": "campaigns", "id": "7"}
    assert step_keys([change | {"values": {KEY: {"order": OWN}}}], 7) == {"content"}
    assert step_keys([change | {"values": {KEY: None}}], 7) == {"content"}
    assert step_keys([change | {"values": {KEY: None, "name": "New"}}], 7) == set()
