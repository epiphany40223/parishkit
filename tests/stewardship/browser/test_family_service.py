"""New Family/Member answers in real browsers (issues #247 and #970).

Welcome "cannot attend", "cannot participate" (stops every Ministry; its place
in the Ministry card is in test_family_cannot_participate.py, #3459) and
financial "cannot contribute" (hides the pledge fields). The form no longer
asks for talents (#970): no Talents question or review line appears, and
each Member's answer is sent as ``cannot_serve`` alone.
"""

import pytest

from .test_family_financial import financial_form
from .test_family_ministry import begin, ministry_form
from .test_family_response import expect, household, review, review_answer, show

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)

ATTEND = (
    "Because of physical limitations, I/we cannot attend Mass or prayer services "
    "at this time."
)
SERVE = (
    "Because of physical limitations, Alex cannot participate in any ministries "
    "at this time."
)
GIVE = (
    "Because of financial limitations, I/we cannot contribute financially at this time."
)
AXE = """async () => (await axe.run(document, {
  runOnly: {type: 'tag', values: ['wcag2a','wcag2aa','wcag21aa','wcag22aa']}
})).violations.map(v => v.id)"""


def service_form(**kwargs):
    """The Ministry fixture with the service section the server sends now."""
    form = ministry_form(**kwargs)
    form["cannot_attend"] = False
    # ``talent_options`` stays an empty list for tabs loaded before #970,
    # whose script reads it; this script never does.
    form["service"] = {
        "talent_options": [],
        "members": {"3": {"cannot_serve": False}},
        "proposed_members": {},
    }
    return form


def no_talents_anywhere(page):
    """No Talents question or review line is on the page."""
    assert page.get_by_text("Talents to share", exact=False).count() == 0
    assert page.get_by_text("special talent", exact=False).count() == 0


def recorder(submissions):
    """Record the final answers, then accept them."""

    def submit(route):
        submissions.append(route.request.post_data_json["answers"])
        route.fulfill(json={"accepted": True})

    return submit


@pytest.mark.parametrize("width", [390, 1280])
def test_ministry_box_restore_and_submit(page, component_origin, axe_source, width):
    """Checking the box stops every Ministry; unchecking restores the choices.

    No Talents question appears anywhere (#970), and each Member's answer is
    sent as ``cannot_serve`` alone; the server stores the empty talents map.
    """
    page.set_viewport_size({"width": width, "height": 900})
    submissions, errors = [], []
    page.on("pageerror", lambda error: errors.append(str(error)))
    begin(page, component_origin, service_form(), recorder(submissions))
    show(page, page.get_by_label(ATTEND)).check()
    # The Family's own choice before the box: join Food pantry.
    show(page, page.get_by_text("Join more ministries", exact=True))
    no_talents_anywhere(page)
    page.get_by_text("Join more ministries", exact=True).click()
    page.get_by_label("Search ministries").fill("pantry")
    page.get_by_role("checkbox", name="Food pantry", exact=True).check()
    page.get_by_label(SERVE).check()
    # The choices go, and one line, the box's description, says what stops.
    expect(page.locator(".ministry-choices")).to_have_count(0)
    expect(page.get_by_label(SERVE)).to_have_accessible_description("Choir will stop.")
    expect(page.get_by_text("Choir will stop.", exact=True)).to_be_visible()
    no_talents_anywhere(page)
    page.evaluate(axe_source)
    assert page.evaluate(AXE) == []
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    # Unchecking brings back exactly what the Family had chosen.
    page.get_by_label(SERVE).uncheck()
    choir = page.get_by_role("group", name="Choir", include_hidden=True)
    expect(choir.get_by_label("Continue")).to_be_checked()
    expect(choir.get_by_label("Continue")).to_be_enabled()
    expect(
        page.locator(".ministry-joining li", has_text="Food pantry").first
    ).to_be_visible()
    no_talents_anywhere(page)
    assert page.evaluate(AXE) == []
    page.get_by_label(SERVE).check()
    review(page)
    expect(review_answer(page, "Limitations").first).to_have_text(
        "Cannot attend Mass or prayer services"
    )
    no_talents_anywhere(page)
    page.get_by_role("button", name="Submit to Sample Parish").click()
    expect(
        show(page, page.get_by_role("heading", name="Thank you!", include_hidden=True))
    ).to_be_visible()
    answer = submissions[0]
    assert answer["cannot_attend"] is True
    assert answer["ministries"]["members"]["3"] == {"join": [], "leave": [4]}
    assert answer["service"] == {
        "members": {"3": {"cannot_serve": True}},
        "proposed_members": {},
    }
    assert not errors


def test_keyboard_reaches_every_new_control(page, component_origin):
    """The box is an ordinary, labeled, keyboard-operable checkbox."""
    page.set_viewport_size({"width": 390, "height": 900})
    begin(page, component_origin, service_form(), recorder([]))
    box = show(page, page.get_by_label(SERVE))
    box.focus()
    page.keyboard.press("Space")
    expect(page.get_by_label(SERVE)).to_be_checked()
    expect(page.get_by_label(SERVE)).to_be_focused()


@pytest.mark.parametrize("width", [390, 1280])
def test_cannot_give_hides_pledge_fields_and_restores_them(
    page, component_origin, axe_source, width
):
    """The pledge, frequency and methods disappear and come back unchanged."""
    page.set_viewport_size({"width": width, "height": 900})
    submissions, errors = [], []
    page.on("pageerror", lambda error: errors.append(str(error)))
    begin(page, component_origin, financial_form(), recorder(submissions))
    pledge = show(page, page.get_by_label("Annual pledge in dollars"))
    pledge.fill("120")
    page.get_by_label(GIVE).check()
    expect(page.get_by_label("Annual pledge in dollars")).to_be_hidden()
    expect(page.get_by_label("Pledge frequency (required)")).to_be_hidden()
    page.evaluate(axe_source)
    assert page.evaluate(AXE) == []
    page.get_by_label(GIVE).uncheck()
    expect(page.get_by_label("Annual pledge in dollars")).to_have_value("120")
    page.get_by_label(GIVE).check()
    assert not errors, errors
    review(page)
    expect(review_answer(page, "Your 2055 pledge")).to_have_text(
        "Cannot contribute financially at this time"
    )
    page.get_by_role("button", name="Submit to Sample Parish").click()
    expect(
        show(page, page.get_by_role("heading", name="Thank you!", include_hidden=True))
    ).to_be_visible()
    assert submissions[0]["financial"] == {
        "annual_pledge": "",
        "frequency": "",
        "shares": {},
        "cannot_give": True,
    }


def test_loaded_limitation_unchecks_and_checks_again(page, component_origin):
    """A saved "cannot participate" can be unchecked and checked again."""
    form, submissions = service_form(), []
    form["ministries"]["members"]["3"] = {"current": [4], "join": [], "leave": [4]}
    form["service"]["members"]["3"] = {"cannot_serve": True}
    begin(page, component_origin, form, recorder(submissions))
    expect(show(page, page.get_by_label(SERVE))).to_be_checked()
    page.get_by_label(SERVE).uncheck()
    choir = page.get_by_role("group", name="Choir", include_hidden=True)
    show(page, choir)
    expect(choir.get_by_label("Continue")).to_be_checked()
    no_talents_anywhere(page)
    page.get_by_label(SERVE).check()
    review(page)
    page.get_by_role("button", name="Submit to Sample Parish").click()
    expect(
        show(page, page.get_by_role("heading", name="Thank you!", include_hidden=True))
    ).to_be_visible()
    assert submissions[0]["service"]["members"]["3"] == {"cannot_serve": True}


@pytest.mark.parametrize(
    "path",
    ["members.3", "ministries.members.3.join", "service.members.3"],
)
def test_a_members_section_error_names_the_member_and_links_to_them(
    page, component_origin, path
):
    """#384 L2: an error with no single field points at that Member's section."""
    begin(
        page,
        component_origin,
        service_form(),
        lambda route: route.fulfill(
            status=422,
            json={"error": "validation", "fields": {path: "Review this person."}},
        ),
    )
    review(page)
    page.get_by_role("button", name="Submit to Sample Parish").click()
    link = page.locator('#family-flow-message a[href="#member-section-3"]')
    expect(link).to_be_visible()
    text = link.text_content()
    assert text.endswith(": Review this person.") and not text.startswith(
        ("Field", "Household member")
    ), text
    # The section itself carries the message, so focusing it reads the error.
    expect(page.locator("#member-section-3-error")).to_have_text("Review this person.")
    expect(page.locator("#member-section-3")).to_have_attribute(
        "aria-describedby", "member-section-3-error"
    )
    link.click()
    expect(page.locator("#member-section-3")).to_be_focused()
    # A change in the section is the correction: the line and its
    # description go.
    show(page, page.get_by_label(SERVE)).check()
    expect(page.locator("#member-section-3-error")).to_have_count(0)
    expect(page.locator("#member-section-3")).not_to_have_attribute(
        "aria-describedby", "member-section-3-error"
    )


@pytest.mark.parametrize("drawn", [True, False])
def test_a_box_drawn_checked_sends_what_checking_it_does(page, component_origin, drawn):
    """#3491: the form can show an older Yes, without the requests it made. Review
    says what stops, and Submit sends the same as when the Family checks the box."""
    form, submissions = service_form(), []
    form["service"]["members"]["3"] = {"cannot_serve": drawn}
    begin(page, component_origin, form, recorder(submissions))
    box = show(page, page.get_by_label(SERVE))
    if not drawn:
        box.check()
    expect(page.get_by_label(SERVE)).to_be_checked()
    review(page)
    expect(review_answer(page, "Limitations")).to_have_text(
        "Cannot participate in any ministries"
    )
    expect(review_answer(page, "Stopping ministry")).to_have_text("Choir")
    page.get_by_role("button", name="Submit to Sample Parish").click()
    expect(
        show(page, page.get_by_role("heading", name="Thank you!", include_hidden=True))
    ).to_be_visible()
    answer = submissions[0]
    assert answer["ministries"]["members"]["3"] == {"join": [], "leave": [4]}
    assert answer["service"]["members"]["3"] == {"cannot_serve": True}


@pytest.mark.parametrize(
    "report",
    [
        {"moved_household": True, "confirmed": True},
        {"deceased_status": True, "death_date": "", "confirmed": True},
    ],
    ids=["moved", "deceased"],
)
def test_a_report_taken_back_beside_a_checked_box(page, component_origin, report):
    """#3491: the form opens with the Family's report that the Member moved or died,
    and with its older Yes. Once the report is taken back, every current Ministry
    stops, on the page, on Review and in what is sent, as the server requires."""
    form, submissions = service_form(), []
    form["members"][0]["request"] = report
    form["service"]["members"]["3"] = {"cannot_serve": True}
    begin(page, component_origin, form, recorder(submissions))
    household(page, "current")
    expect(show(page, page.get_by_label(SERVE))).to_be_checked()
    expect(page.get_by_label(SERVE)).to_have_accessible_description("Choir will stop.")
    review(page)
    expect(review_answer(page, "Stopping ministry")).to_have_text("Choir")
    page.get_by_role("button", name="Submit to Sample Parish").click()
    expect(
        show(page, page.get_by_role("heading", name="Thank you!", include_hidden=True))
    ).to_be_visible()
    answer = submissions[0]
    assert "first_name" in answer["members"]["3"]
    assert answer["ministries"]["members"]["3"] == {"join": [], "leave": [4]}
    assert answer["service"]["members"]["3"] == {"cannot_serve": True}
