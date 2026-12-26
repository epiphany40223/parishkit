"""The switches of the form's three "cannot" boxes (#1063), without a database.

``database/test_family_design_postgresql.py`` has SQL's side, the installer and real
Submits, and ``browser/test_family_boxes.py`` the form.
"""

from types import SimpleNamespace
from uuid import uuid4

import pytest

from parishkit.config import ConfigError
from parishkit.stewardship.accounts.content_trust import (
    records_of,
    trusted_content,
)
from parishkit.stewardship.archive.export import _version
from parishkit.stewardship.campaigns.configuration import campaign_values
from parishkit.stewardship.campaigns.family_pages import (
    BOXES,
    KEY,
    PARTS,
    attend_page,
    boxes_off,
    parts,
)
from parishkit.stewardship.responses.answers import (
    InvalidAnswers,
    ticked_boxes,
)
from parishkit.stewardship.responses.financial_inputs import (
    financial_definition,
    financial_inputs,
)
from parishkit.stewardship.responses.financial_presentation import (
    financial_presentation,
)
from parishkit.stewardship.responses.inputs import definition_digest
from parishkit.stewardship.responses.presentation import _service_presentation

from . import campaign_factory, financial_factory
from .configuration_factory import configuration_version
from .content_factory import content_document
from .family_pages_cases import ATTEND, DESIGNS, GIVE, ONE, SERVE, boxes
from .test_financial_answers import CHECK
from .test_own_pages import document_with
from .test_response_answers import answers, validate  # noqa: F401

MASS = "<p>{{ part.mass }}</p>"
WORDS = "<p>Our roof</p>"


def designed(value, *texts):
    """A configuration with own page 1, these page texts and this ``family_boxes``,
    None for none."""
    document = document_with(ONE, ("own_1", WORDS), *texts)
    sections = document["sections"]
    values = sections["campaigns"][0]["values"]
    for record in sections["content"]:
        if record["values"]["slot"] == "closing":
            values["content_versions"]["closing"] = record["id"]
    if value is not None:
        values[BOXES] = value
    return document


@pytest.mark.parametrize(("value", "others", "expected"), DESIGNS)
def test_which_designs_of_the_boxes_are_allowed(value, others, expected):
    """The one stored form and the page; SQL answers the same list."""
    values = campaign_factory.campaign(**others)["values"]
    if "financial" in values["modules"]:
        values |= {"financial": campaign_factory.financial()}
        values["share_options"] = [{"id": CHECK, "label": "Check", "free_text": False}]
    campaign_values(values)
    if expected:
        campaign_values(values | {BOXES: value})
    else:
        with pytest.raises(ConfigError):
            campaign_values(values | {BOXES: value})


def test_a_campaign_without_the_value_is_as_it_was():
    """All three on, "cannot attend" on Welcome, and the same digest."""
    values = campaign_factory.campaign()["values"]
    assert boxes_off(values) == frozenset()
    assert attend_page(values) == "welcome"
    assert parts(values) == PARTS
    assert {
        "welcome": {"mass"},
        **dict.fromkeys(("census", "financial", "additional"), {"system"}),
    } == PARTS
    before = definition_digest(values)
    designs = [boxes(ATTEND), boxes(GIVE), boxes(SERVE), boxes(page="closing")]
    digests = {definition_digest(values | {BOXES: value}) for value in designs}
    assert len({before, *digests}) == 5
    assert definition_digest(values) == before


@pytest.mark.parametrize("off", [(), (ATTEND,)])
def test_a_text_places_the_box_on_its_page_only(off):
    """Also while it is off, so switching it changes no text."""

    def document(page, *texts):
        """A configuration with this page for the box, and these page texts."""
        usual = page == "welcome" and not off
        return designed(None if usual else boxes(*off, page=page), *texts)

    both = "<p>{{ part.system }}</p>" + MASS
    configuration_version(document("census", ("census", both)))
    configuration_version(document("closing", ("closing", WORDS + MASS)))
    for wrong in (
        document("welcome", ("census", both)),
        document("census", ("closing", WORDS + MASS)),
        document("census", ("census", both + MASS)),
        document("closing", ("closing", WORDS + "<p>{{ part.system }}</p>")),
    ):
        with pytest.raises(ConfigError):
            configuration_version(wrong)


def test_an_own_page_with_the_box_still_has_words():
    """The box alone is no page."""
    for html, valid in ((WORDS + MASS, True), (MASS, False)):
        document = document_with(ONE, ("own_1", html))
        document["sections"]["campaigns"][0]["values"][BOXES] = boxes(page="own_1")
        if valid:
            configuration_version(document)
        else:
            with pytest.raises(ConfigError):
                configuration_version(document)


def test_closing_holds_the_box_only_with_words():
    """Without them Closing isn't in the form, and nor would the box be. A box that
    is off needs no page."""

    def check(value, *texts):
        """Build the configuration with this design and these texts."""
        configuration_version(designed(value, *texts))

    check(boxes(page="closing"), ("closing", WORDS))
    check(boxes(ATTEND, page="closing"))
    for texts in ((), (("closing", MASS),), (("closing", "<p></p>"),)):
        with pytest.raises(ConfigError):
            check(boxes(page="closing"), *texts)


def test_a_moved_box_leaves_no_place_behind():
    """Welcome's text named it; it goes in the change that moves the box. The text is
    carried unchanged, so only the check of trusted texts can refuse it."""
    document = content_document()
    record = document["sections"]["content"][0]["values"]
    record["html"] = "<p>Hi</p>" + MASS
    configuration_version(document)
    document["sections"]["campaigns"][0]["values"][BOXES] = boxes(page="additional")
    with trusted_content(records_of(document)), pytest.raises(ConfigError):
        configuration_version(document)
    record["html"] = "<p>Hi</p>"
    with trusted_content(records_of(document)):
        configuration_version(document)


def test_a_ticked_box_that_is_off_is_refused(answers):  # noqa: F811
    """Python's side of the database's own check; a No is always accepted."""
    off = frozenset({ATTEND, GIVE, SERVE})
    plain = validate(answers)
    assert validate(answers, boxes_off=off) == plain
    answers[ATTEND] = True
    assert validate(answers, boxes_off=off - {ATTEND})[ATTEND] is True
    with pytest.raises(InvalidAnswers) as caught:
        validate(answers, boxes_off=off)
    assert caught.value.fields == {
        "form": "Reload the authorized form and review its fields."
    }


def test_which_boxes_an_answer_ticks():
    """For anybody in the household, and also in answers not checked yet."""
    assert ticked_boxes({}) == set()
    entry = {"cannot_serve": True}
    yes = {
        ATTEND: True,
        "financial": {GIVE: True},
        "service": {"members": {}, "proposed_members": {"x": entry}},
    }
    assert ticked_boxes(yes) == {ATTEND, GIVE, SERVE}
    no = {
        ATTEND: False,
        "financial": {GIVE: False},
        "service": {"members": {"1": {SERVE: False}}, "proposed_members": {}},
    }
    assert ticked_boxes(no) == set()
    assert ticked_boxes(no | {"financial": "x"}) == set()


def test_an_earlier_cannot_contribute_is_passed_over_with_its_zero():
    """The Family is asked for a pledge; any other earlier answer is drawn."""
    config = financial_definition(
        financial_factory.configuration()
        | {"share_options": [{"id": CHECK, "label": "Check", "free_text": False}]},
        campaign_id=financial_factory.CAMPAIGN,
    )
    money = financial_inputs(config, None, family_duid=1, pledges=[], contributions=[])

    def drawn(answer, **kwargs):
        """The form's pledge answers after this one."""
        prior = SimpleNamespace(answers={"financial": answer})
        form = financial_presentation(money, prior, parish_name="Sample", **kwargs)
        return form["answers"]

    zero = {"annual_pledge": "0.00", "frequency": "", "shares": {}}
    blank = zero | {"annual_pledge": "", GIVE: False}
    assert drawn(zero | {GIVE: True}) == zero | {GIVE: True}
    assert drawn(zero | {GIVE: True}, cannot_give=False) == blank
    given = {"annual_pledge": "5.00", "frequency": "annual", "shares": {CHECK: ""}}
    assert drawn(given, cannot_give=False) == given | {GIVE: False}
    # A pledge that Staff entered after the Yes is a real one, so the form has it.
    edited = drawn(zero | {GIVE: True}, cannot_give=False, shown=given | {GIVE: False})
    assert edited == given | {GIVE: False}


def test_an_earlier_cannot_participate_goes_with_its_stops():
    """Only that person's stops: the other's were chosen one by one."""

    def drawn(box):
        """The Ministry entries and the box's answers of a form."""
        ministries = {
            "members": {
                key: {"current": [7, 8], "join": [], "leave": leave}
                for key, leave in (("1", [7, 8]), ("2", [7]))
            },
            "proposed_members": {},
        }
        prior = SimpleNamespace(
            card_answers=None,
            answers={
                "ministries": ministries,
                "service": {
                    "members": {"1": {SERVE: True}, "2": {SERVE: False}},
                    "proposed_members": {},
                },
            },
        )
        service = _service_presentation(ministries, prior, earlier=False, box=box)
        return (
            [entry["leave"] for entry in ministries["members"].values()],
            [entry[SERVE] for entry in service["members"].values()],
        )

    assert drawn(True) == ([[7, 8], [7]], [True, False])
    assert drawn(False) == ([[], [7]], [False, False])


@pytest.mark.parametrize("given", [False, True])
def test_the_archive_says_nothing_of_a_box_that_was_off(given):
    """``cannot_give`` alone is blank; the amount and the frequency stay."""
    row = {
        "family_id": uuid4(),
        "family__family_duid": 1,
        "campaign_sequence": 1,
        "submitted_at": None,
        "annual_pledge": 0,
    }
    answer = {
        "frequency": None,
        "cannot_give": given,
        "ministries": {},
        "ministry_names": {},
    }
    asked, switched_off = (_version(row, answer, box=box) for box in (True, False))
    assert asked.cannot_give is given
    assert switched_off.cannot_give is None
    assert switched_off.annual_pledge == asked.annual_pledge == 0


def test_a_reader_takes_a_campaign_with_pages_and_boxes():
    """Both values stand side by side."""
    values = campaign_factory.campaign(**{KEY: ONE, BOXES: boxes(SERVE, page="own_1")})
    campaign_values(values["values"])
    assert parts(values["values"])["own_1"] == {"mass"}
    assert "welcome" not in parts(values["values"])
