"""The rule for a parish's own order of the Family form's pages (#1063).

``browser/test_family_page_order.py`` shows the form following an order.
"""

import pytest

from parishkit.config import ConfigError
from parishkit.stewardship.campaigns.configuration import campaign_values
from parishkit.stewardship.campaigns.family_pages import BUILT_IN, KEY, page_order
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


def test_no_campaign_can_store_an_order_yet():
    """The setting comes with its editor; until then nothing may hold one."""
    values = campaign_factory.campaign()["values"]
    campaign_values(values)
    with pytest.raises(ConfigError):
        campaign_values(values | {KEY: {"order": OWN}})
