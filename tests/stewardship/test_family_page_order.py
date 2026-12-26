"""The rule for a parish's own order of the Family form's pages (#1063).

``browser/test_family_page_order.py`` shows the form following an order.
"""

import pytest

from parishkit.config import ConfigError
from parishkit.stewardship.accounts.campaign_wizard import step_keys
from parishkit.stewardship.accounts.content_forms import page_slots
from parishkit.stewardship.accounts.page_order import order_review, page_list
from parishkit.stewardship.campaigns.configuration import campaign_values
from parishkit.stewardship.campaigns.family_pages import (
    BUILT_IN,
    KEY,
    has_text,
    page_order,
    stored,
)
from parishkit.stewardship.responses.inputs import definition_digest

from . import campaign_factory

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
    campaign_values(values | {KEY: stored(OWN)})
    assert stored(OWN) == {"order": OWN}
    assert stored(BUILT_IN) is None


@pytest.mark.parametrize(
    "value",
    [
        None,
        {},
        OWN,
        {"order": list(BUILT_IN)},
        {"order": OWN[:3]},
        {"order": [*OWN, "own-1"]},
        {"order": ["closing", "closing", "people", "financial"]},
        {"order": ["welcome", *OWN]},
        {"order": [*OWN[:3], 3]},
        {"order": tuple(OWN)},
        {"order": OWN, "titles": {}},
    ],
)
def test_any_other_order_is_refused(value):
    """The usual order spelled out, a missing, repeated or unknown page, and
    another shape."""
    values = campaign_factory.campaign()["values"]
    with pytest.raises(ConfigError):
        campaign_values(values | {KEY: value})


def listed_pages(values, closing):
    """The Family pages list for a campaign, whose Closing text is ``closing``."""
    pages = [
        {"slot": slot, "has_text": slot != "closing" or has_text(closing)}
        for slot in page_slots(values)
    ]
    return page_list(values, pages, movable=True)


def test_the_list_follows_the_order_and_keeps_a_page_that_is_off():
    """Welcome, Review and Thank you have no position; a page that is off keeps
    its own and says why; each text is listed once."""
    values = campaign_factory.campaign(
        modules=["census"], additional_information=False
    )["values"] | {KEY: {"order": OWN}}
    # Closing counts as empty by the form's own rule, words or none.
    listed = listed_pages(values, "<p>&nbsp;</p>")
    assert listed_pages(values, "<p>Bye</p>")["rows"][1]["off"] is None
    assert [
        (row["key"], row["fixed"], row["position"], row["off"] and str(row["off"]))
        for row in listed["rows"]
    ] == [
        ("welcome", "first", None, None),
        ("closing", None, 1, "Not shown: this page has no text."),
        ("people", None, 2, None),
        (
            "financial",
            None,
            3,
            "Not shown: Financial stewardship is off in Campaign settings.",
        ),
        (
            "additional",
            None,
            4,
            "Not shown: Collect additional information is off in Campaign settings.",
        ),
        ("review", "last", None, None),
        ("thank_you", "last", None, None),
    ]
    assert not listed["is_usual"]
    people = listed["rows"][2]
    assert [text["slot"] for text in people["texts"]] == ["census", "member_census"]
    assert [text["slot"] for text in listed["others"]] == [
        "login_help",
        "pre_start",
        "post_end",
        "access_denied",
    ]


def test_the_review_names_every_page_now_and_after():
    """In words, with a page that isn't shown now marked in both."""
    review = order_review(BUILT_IN, OWN, {"people", "financial", "closing"})
    assert [str(line["name"]) for line in review["now"]] == [
        "Welcome",
        "Family information and people",
        "Financial stewardship",
        "Closing page",
        "Additional information",
        "Review and submit",
        "Thank you",
    ]
    assert [str(line["name"]) for line in review["after"]][1:3] == [
        "Closing page",
        "Family information and people",
    ]
    for lines in review.values():
        assert [str(line["name"]) for line in lines if line["off"]] == [
            "Additional information"
        ]


def test_an_order_alone_completes_the_pages_and_emails_step():
    """In the campaign wizard, as a saved text does."""
    change = {"operation": "update", "section": "campaigns", "id": "7"}
    assert step_keys([change | {"values": {KEY: {"order": OWN}}}], 7) == {"content"}
    assert step_keys([change | {"values": {KEY: None}}], 7) == {"content"}
    assert step_keys([change | {"values": {KEY: None, "name": "New"}}], 7) == set()
