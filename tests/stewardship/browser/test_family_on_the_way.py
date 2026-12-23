"""The page for adding people says who is already on the way (#3738).

A person the Family added, whom the parish entered in its records and no refresh
lists yet, has no page on the form. A notice above "Add a household member" names
them (the parishioner-portal spec, "Proposed Members"). It is drawn with the page,
so it moves nothing (UI-R-011), and a Submit does not carry it.
"""

import pytest

from parishkit.stewardship.responses.on_the_way import WORDS

from .test_family_field_errors import assert_axe
from .test_family_reads_alike import open_page
from .test_family_response import current_page, expect, form_payload, review
from .test_family_status_screens import fits

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)

# As the server sends them: one with a long name, and markup that must stay text.
SAID = [
    WORDS.format(name)
    for name in ("Ann Example", "<b>Maximiliana</b> " + "Example" * 12)
]


def add_button(page):
    """The button that adds a person, on the page shown."""
    return page.get_by_role("button", name="Add a household member")


def notices(page):
    """The notices of the page shown."""
    return page.locator("[data-page]:not([hidden]) [id^='on-the-way-']")


@pytest.mark.parametrize("width", [320, 390, 1366])
def test_each_person_on_the_way_is_named_above_the_button(
    page, component_origin, axe_source, width
):
    """One notice each, in order; the button is described by them. They are
    not answers: Submit sends nothing of them."""
    form = form_payload() | {"on_the_way": SAID}
    sent, errors = open_page(page, component_origin, form, "member-3", width=width)
    expect(notices(page)).to_have_text(SAID)
    expect(add_button(page)).to_have_accessible_description(" ".join(SAID))
    last = notices(page).last.bounding_box()
    assert last["y"] + last["height"] <= add_button(page).bounding_box()["y"]
    assert fits(page)
    assert_axe(page, axe_source)
    review(page)
    page.get_by_role("button", name="Submit to Sample Parish").click()
    expect(page.get_by_role("heading", name="Thank you!", exact=True)).to_be_visible()
    assert sent[0]["answers"]["proposed_members"] == {}
    assert "on_the_way" not in sent[0]["answers"]
    assert errors == []


def test_a_person_added_now_has_the_notice_on_their_page(page, component_origin):
    """The button moves to the new person's page, and the notice goes with it."""
    form = form_payload() | {"on_the_way": SAID[:1]}
    open_page(page, component_origin, form, "member-3")
    add_button(page).click()
    assert current_page(page) != "member-3"
    expect(notices(page)).to_have_text(SAID[:1])
    expect(page.locator("[id^='on-the-way-']")).to_have_count(1)


def test_nobody_on_the_way_says_nothing(page, component_origin):
    """An empty list draws no notice, and the button has no description."""
    form = form_payload() | {"on_the_way": []}
    open_page(page, component_origin, form, "member-3")
    expect(add_button(page)).to_be_visible()
    expect(add_button(page)).to_have_accessible_description("")
    expect(page.locator("[id^='on-the-way-']")).to_have_count(0)
