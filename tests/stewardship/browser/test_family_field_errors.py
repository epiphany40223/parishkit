"""Family form field errors look like errors and move nothing (#2598)."""

import re
from copy import deepcopy

import pytest

from .test_family_financial import OTHER, financial_form
from .test_family_maintenance import AXE
from .test_family_pages import begin, capture, next_page, paged_form
from .test_family_response import (
    expect,
    form_payload,
    household,
    prepare,
    review,
    show,
)

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)

WIDTHS = pytest.mark.parametrize("width", [320, 390, 1366])
# The family's danger colour (#2648), for the words and the border alike.
ERROR_INK = ERROR_BORDER = "rgb(180, 32, 32)"
# Every control and label of the page shown, by its place on the page, less
# the height of the status lines above it: the Updated mark came
# while typing before #2598 too, pushing what follows down by its own line.
# Counting only that line out means it may still push by that and no more.
# A Member field's status shares its reserved error line (#2668), so it
# pushes nothing and is not counted out.
PLACES = """() => {
  const shown = (selector) => [...document.querySelectorAll(
    "[data-page]:not([hidden]) " + selector)].filter((node) => node.checkVisibility());
  const lines = shown("p[id$='-status']").filter((line) =>
    !line.closest(".family-error-line")).map((line) =>
    [line, line.getBoundingClientRect().height]);
  return shown(":is(label, input, select, textarea, legend)").map((node) => {
    const box = node.getBoundingClientRect();
    const above = ([line]) => line.compareDocumentPosition(node)
      & Node.DOCUMENT_POSITION_FOLLOWING;
    const room = lines.filter(above).reduce((sum, [, height]) => sum + height, 0);
    return [node.id || node.textContent, box.top + scrollY - room, box.height]; });
}"""
# A control's top on the page, read in one step: the window may scroll the
# typed-in field clear of the sticky bar between two separate reads.
PAGE_TOP = "e => e.getBoundingClientRect().top + scrollY"
# How an error line looks: its color, weight and the mark drawn before it.
LOOK = """(line) => { const style = getComputedStyle(line);
  const mark = getComputedStyle(line, "::before");
  return {color: style.color, weight: style.fontWeight,
    mark: mark.content.includes("\\u00d7") && mark.borderTopStyle === "solid"
      && parseFloat(mark.width) > 10}; }"""


def field(page, name):
    """The first Member's control for one census field, on its own page."""
    return show(page, page.locator(f'[id^="member-"][id$="-{name}"]').first)


def assert_unmoved(page, before, through=None):
    """Every control and label is where it was, its status lines aside.

    With ``through`` (a control's id), only those up to and including that
    control: what follows it may come or go below it.
    """
    after = page.evaluate(PLACES)
    if through:
        before, after = (
            places[: [name for name, *_ in places].index(through) + 1]
            for places in (before, after)
        )
    assert [name for name, *_ in after] == [name for name, *_ in before]
    moved = [
        (old, new)
        for old, new in zip(before, after, strict=True)
        # Under a pixel: fractional line heights differ between engines.
        if max(abs(old[1] - new[1]), abs(old[2] - new[2])) >= 0.75
    ]
    assert moved == []


def assert_line(line, text):
    """One error line can be seen, says ``text`` and has the error look."""
    expect(line).to_be_visible()
    expect(line).to_have_text(text)
    assert line.evaluate(LOOK) == {"color": ERROR_INK, "weight": "600", "mark": True}


def error_line(page, control):
    """The control's own error line."""
    return page.locator(f"#{control.get_attribute('id')}-inline-error")


def assert_error(page, control, text):
    """The control's line says ``text`` in the error look, and describes it."""
    assert_line(error_line(page, control), text)
    expect(control).to_have_attribute("aria-invalid", "true")
    # Read first, with the mark left out of what is read.
    expect(control).to_have_accessible_description(re.compile("^" + re.escape(text)))


def assert_refused_mark(page, control):
    """The shared layer's refused mark (parishkit.css) covers the form's
    field: a doubled edge, and in forced colours, which drop the shadow, an
    outline inside the border once focus is elsewhere (UI-A-006, #2944).
    Forced colours are checked where the engine emulates them; Chromium and
    WebKit must, so the check cannot be skipped quietly there."""
    expect(control).to_have_css("box-shadow", f"{ERROR_BORDER} 0px 0px 0px 1px inset")
    control.blur()
    page.emulate_media(forced_colors="active")
    forced = page.evaluate("matchMedia('(forced-colors: active)').matches")
    assert forced or page.context.browser.browser_type.name == "firefox"
    if forced:
        expect(control).to_have_css("outline-style", "solid")
        expect(control).to_have_css("outline-width", "1px")
        expect(control).to_have_css("outline-offset", "-2px")
    page.emulate_media(forced_colors="none")


def assert_axe(page, axe_source):
    """No WCAG violation, and the page never scrolls sideways.

    Checked with the page scrolled to its end, where the sticky button row
    covers nothing: elsewhere it may lie over whichever control the window
    happens to end on, which axe counts as an obscured target.
    """
    page.evaluate("window.scrollTo(0, document.documentElement.scrollHeight)")
    page.evaluate(axe_source)
    assert page.evaluate(AXE) == []
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")


@WIDTHS
def test_a_member_field_error_names_its_field_and_moves_nothing(
    page, component_origin, axe_source, width
):
    """The mark, words, place above the status line, border and reserved room."""
    page.set_viewport_size({"width": width, "height": 900})
    begin(page, component_origin, paged_form(), None)
    first = field(page, "first_name")
    first.fill("")
    status = page.locator(f"#{first.get_attribute('id')}-status")
    expect(status).to_have_text("Updated from parish records")
    before = page.evaluate(PLACES)
    page.get_by_label("Middle name (optional)").first.focus()
    assert_error(page, first, "Enter a first name.")
    assert_unmoved(page, before)
    line = error_line(page, first)
    boxes = [node.bounding_box() for node in (first, line, status)]
    assert boxes[0]["y"] + boxes[0]["height"] <= boxes[1]["y"]
    # The error takes the Updated mark's place in the field's one line
    # (#2668): the mark gives way while the error shows.
    expect(status).to_be_hidden()
    assert boxes[1]["y"] == pytest.approx(boxes[2]["y"], abs=0.75)
    assert_axe(page, axe_source)
    # Next returns to the field: its error border shows inside the focus ring.
    next_page(page)
    expect(first).to_be_focused()
    expect(first).to_have_css("border-top-color", ERROR_BORDER)
    expect(first).to_have_css("outline-style", "solid")
    expect(first).to_have_css("outline-offset", "2px")
    capture(page, "field-error")
    assert_refused_mark(page, first)
    # Correcting it clears the line without moving anything either (the page's
    # title follows the name as it is typed, before the line clears).
    first.fill("Alexandra")
    before = page.evaluate(PLACES)
    page.get_by_label("Middle name (optional)").first.focus()
    expect(line).to_be_hidden()
    expect(status).to_be_visible()
    assert_unmoved(page, before)


@WIDTHS
def test_every_member_check_names_its_own_field(page, component_origin, width):
    """Each refusal says which field and what to enter.

    Only a pasted control character, which nearly every field keeps room for,
    has one short wording for all.
    """
    page.set_viewport_size({"width": width, "height": 900})
    prepare(page, component_origin, form=form_payload())
    show(page, page.locator('[id$="-first_name"]').first)
    expected = {
        "first_name": ("", "Enter a first name."),
        "last_name": ("a\tb", "Retype as plain text."),
        "nickname": ("a\tb", "Retype as plain text."),
        "birth_date": ("", "Enter a birth date, or mark it unknown."),
        "gender": ("", "Choose a gender."),
        "email": ("wrong", "Enter valid email addresses separated by commas."),
        "home_phone": (
            "12",
            "Enter a complete home phone number; include + and country code "
            "outside the US.",
        ),
        "mobile_phone": (
            "12",
            "Enter a complete mobile phone number; include + and country code "
            "outside the US.",
        ),
        "language": ("", "Enter a primary spoken language."),
    }
    # Another language shows its "Which language?" box below the drop-down
    # (#2668); its check then asks for the language.
    page.locator("#member-3-language-choice").select_option("other")
    # The nickname is in More name fields, closed while it is empty.
    page.locator("#member-3-more-names > summary").click()
    before = page.evaluate(PLACES)
    for name, (value, _text) in expected.items():
        control = field(page, name)
        if name == "gender":
            control.evaluate(
                "(e) => { e.value = ''; e.dispatchEvent(new Event('input')); }"
            )
        else:
            control.fill(value)
    next_page(page)
    for name, (_value, text) in expected.items():
        assert_error(page, field(page, name), text)
    # Only the status lines (the Updated mark) have appeared.
    assert_unmoved(page, before)
    assert page.get_by_text("valid value").count() == 0


def test_a_date_in_the_future_or_half_typed_says_which(page, component_origin):
    """The birth date's other refusals name it, in our words, not the browser's."""
    prepare(page, component_origin, form=form_payload())
    birth = field(page, "birth_date")
    birth.fill("2999-01-01")
    birth.blur()
    assert_error(page, birth, "Birth date cannot be in the future.")
    birth.fill("")
    page.evaluate(
        """(id) => { const input = document.getElementById(id);
          Object.defineProperty(input, "validity", {value: {badInput: true}}); }""",
        birth.get_attribute("id"),
    )
    birth.focus()
    birth.blur()
    assert_error(page, birth, "Enter a valid birth date.")


@WIDTHS
def test_address_errors_name_their_part_and_move_nothing(
    page, component_origin, axe_source, width
):
    """A blocked Next says each missing part once, at the part (#295)."""
    page.set_viewport_size({"width": width, "height": 900})
    prepare(page, component_origin)
    line1 = show(page, page.locator("#family-home_address-line1"))
    line1.fill("")
    page.locator("#family-home_address-line2").fill("Apt 2")
    before = page.evaluate(PLACES)
    next_page(page)
    lines = {
        "line1": "Enter address line 1.",
        "city": "Enter a city or locality.",
        "region": "Choose a state from the list.",
        "postal_code": "Enter a five-digit ZIP code or ZIP+4.",
    }
    for part, text in lines.items():
        control = page.locator(f"#family-home_address-{part}")
        assert_line(page.locator(f"#family-home_address-{part}-constraint"), text)
        expect(control).to_have_css("border-top-color", ERROR_BORDER)
        # The error is read before the address's status line.
        expect(control).to_have_accessible_description(
            re.compile("^" + re.escape(text))
        )
    assert_unmoved(page, before)
    # The field's own line says it: no second notice by the buttons.
    expect(page.locator("[data-nav-error]")).to_be_hidden()
    expect(line1).to_be_focused()
    assert_axe(page, axe_source)
    capture(page, "address-errors")


@WIDTHS
def test_pledge_errors_move_nothing(page, component_origin, axe_source, width):
    """The pledge, frequency and share-method lines keep their room."""
    page.set_viewport_size({"width": width, "height": 900})
    form = financial_form()
    begin(page, component_origin, form, None)
    pledge = show(page, page.locator("#financial-annual_pledge"))
    pledge.fill("100")
    page.locator("#financial-frequency").select_option("")
    for box in page.locator('input[id^="financial-option-"]').all():
        box.set_checked(False)
    before = page.evaluate(PLACES)
    next_page(page)
    assert_line(
        page.locator("#financial-frequency-hint"), "Select how often you will give."
    )
    assert_line(
        page.locator("#financial-shares-error"),
        "Choose at least one way to share your pledge.",
    )
    assert_unmoved(page, before)
    pledge.fill("abc")
    pledge.blur()
    assert_line(
        page.locator("#financial-annual-hint"),
        "Enter a dollar amount, like 1200 or 1200.50.",
    )
    assert_unmoved(page, before)
    # The $ joined to the refused amount takes its doubled edge too.
    expect(pledge).to_have_attribute("aria-invalid", "true")
    prefix = page.locator(".money-input:has(#financial-annual_pledge) > .money-prefix")
    expect(prefix).to_have_css("border-top-color", ERROR_BORDER)
    expect(prefix).to_have_css(
        "box-shadow",
        f"{ERROR_BORDER} 0px 1px 0px 0px inset, {ERROR_BORDER} 0px -1px 0px 0px inset,"
        f" {ERROR_BORDER} 1px 0px 0px 0px inset",
    )
    assert_refused_mark(page, pledge)
    assert_axe(page, axe_source)
    capture(page, "pledge-errors")


@WIDTHS
def test_a_server_refusal_takes_the_field_line_and_keeps_its_room(
    page, component_origin, width
):
    """The server's words show in the same line; typing then moves nothing."""
    page.set_viewport_size({"width": width, "height": 900})
    form = form_payload()
    member_id = form["members"][0]["id"]
    text = "Enter a valid value within the displayed length limit, for example."
    prepare(
        page,
        component_origin,
        form=form,
        submit=lambda route: route.fulfill(
            status=422,
            json={
                "error": "validation",
                "fields": {f"members.{member_id}.nickname": text},
            },
        ),
    )
    review(page)
    page.get_by_role("button", name="Submit to Sample Parish").click()
    nickname = page.locator(f"#member-{member_id}-nickname")
    refusal = page.locator(f"#member-{member_id}-nickname-error")
    expect(refusal).to_have_text(text)
    assert refusal.evaluate(LOOK) == {"color": ERROR_INK, "weight": "600", "mark": True}
    # The refusal takes the status's place in the field's one line (#2668).
    status = page.locator(f"#member-{member_id}-nickname-status")
    expect(status).to_be_hidden()
    assert refusal.bounding_box()["y"] == pytest.approx(
        status.bounding_box()["y"], abs=0.75
    )
    before = page.evaluate(PLACES)
    # A check that fails meanwhile adds no words of its own, shown or read.
    nickname.evaluate("(e) => { e.value = 'a\\tb'; e.focus(); e.blur(); }")
    expect(nickname).to_have_js_property("validationMessage", "Retype as plain text.")
    expect(error_line(page, nickname)).to_be_hidden()
    expect(error_line(page, nickname)).to_have_text("")
    expect(nickname).to_have_accessible_description(re.compile(re.escape(text) + "$"))
    nickname.press_sequentially("x")
    expect(refusal).to_have_count(0)
    assert_unmoved(page, before)


@WIDTHS
def test_a_section_refusal_keeps_its_room_once_corrected(page, component_origin, width):
    """A whole Member's refusals share one line at the section's top.

    Fixing them moves nothing, and a later refusal adds no second line.
    """
    page.set_viewport_size({"width": width, "height": 900})
    form = form_payload()
    member_id = form["members"][0]["id"]
    prepare(
        page,
        component_origin,
        form=form,
        submit=lambda route: route.fulfill(
            status=422,
            json={
                "error": "validation",
                "fields": {
                    f"members.{member_id}": "Review this person.",
                    f"service.members.{member_id}": "Choose again.",
                },
            },
        ),
    )
    refusal = page.locator(f"#member-section-{member_id}-error")
    # Every line above the section's first control.
    lines = page.locator(
        f"#member-section-{member_id} > .family-error-line:not("
        ":is(input, select, label, .label-row) ~ *)"
    )
    room = []
    for _ in range(2):
        review(page)
        page.get_by_role("button", name="Submit to Sample Parish").click()
        assert_line(refusal, "Review this person. Choose again.")
        expect(lines).to_have_count(1)
        expect(lines.locator(".field-error-size")).to_have_count(1)
        # Shown first: Change details on the Member's card (#2668).
        middle = field(page, "middle_name")
        before = page.evaluate(PLACES)
        room.append(lines.bounding_box()["height"])
        middle.press_sequentially("x")
        expect(refusal).to_have_count(0)
        assert_unmoved(page, before)
        assert lines.bounding_box()["height"] == pytest.approx(room[0], abs=0.75)
    assert room[0] == pytest.approx(room[1], abs=0.75)


def test_a_typed_correction_shows_its_own_check_at_once(page, component_origin):
    """The keystroke that clears a server refusal can show the browser's words."""
    form = financial_form()
    form["financial"]["answers"] = {
        "annual_pledge": "12.00",
        "frequency": "annual",
        "shares": {OTHER: "By mail"},
    }
    prepare(
        page,
        component_origin,
        form=form,
        submit=lambda route: route.fulfill(
            status=422,
            json={
                "error": "validation",
                "fields": {f"financial.shares.{OTHER}": "Shorten these details."},
            },
        ),
    )
    review(page)
    page.get_by_role("button", name="Submit to Sample Parish").click()
    details = page.locator(f"#financial-shares-{OTHER}")
    assert_line(
        page.locator(f"#financial-shares-{OTHER}-error"), "Shorten these details."
    )
    details.fill("")
    expect(page.locator(f"#financial-shares-{OTHER}-error")).to_have_count(0)
    assert_line(
        page.locator(f"#financial-shares-{OTHER}-hint"),
        "Provide details for this share method.",
    )


@WIDTHS
def test_a_status_line_while_typing_moves_only_its_own_line(
    page, component_origin, width
):
    """Typing moves nothing: a Member field's status has room kept (#2668).

    Before #2668 the Updated mark pushed what followed down by its own line;
    it now shares the field's reserved error line, so the field typed in and
    everything around it stay put.
    """
    page.set_viewport_size({"width": width, "height": 900})
    prepare(page, component_origin, form=form_payload())
    # The page's title follows the first and last name, so it may wrap.
    for name in ("middle_name", "birth_date", "email", "home_phone", "mobile_phone"):
        control = field(page, name)
        status = page.locator(f"#{control.get_attribute('id')}-status")
        expect(status).to_have_text("")
        line = status.locator("xpath=..")
        room = line.bounding_box()["height"]
        before = page.evaluate(PLACES)
        top = control.evaluate(PAGE_TOP)
        if name == "birth_date":
            control.fill("1961-02-03")
        else:
            control.press("End")
            control.press_sequentially("1")
        expect(status).to_have_text("Updated from parish records")
        assert_unmoved(page, before)
        assert control.evaluate(PAGE_TOP) == pytest.approx(top, abs=0.75)
        assert line.bounding_box()["height"] == pytest.approx(room, abs=0.75)


@WIDTHS
def test_a_death_date_error_moves_nothing(page, component_origin, axe_source, width):
    """The death date's line has the same look and reserved room."""
    page.set_viewport_size({"width": width, "height": 900})
    prepare(page, component_origin, form=form_payload())
    household(page, "deceased_status")
    death = field(page, "death_date")
    before = page.evaluate(PLACES)
    death.fill("2999-01-01")
    death.dispatch_event("change")
    assert_error(page, death, "Date of death cannot be in the future.")
    assert_unmoved(page, before)
    assert_axe(page, axe_source)
    death.fill("2026-01-01")
    death.dispatch_event("change")
    expect(error_line(page, death)).to_be_hidden()
    assert_unmoved(page, before)


@WIDTHS
def test_a_share_details_error_moves_nothing(page, component_origin, axe_source, width):
    """A share method's details line has the same look and reserved room."""
    page.set_viewport_size({"width": width, "height": 900})
    begin(page, component_origin, financial_form(), None)
    show(page, page.locator("#financial-annual_pledge")).fill("100")
    page.locator(f"#financial-option-{OTHER}").check()
    details = page.locator(f"#financial-shares-{OTHER}")
    details.fill("By mail")
    before = page.evaluate(PLACES)
    details.fill("")
    details.blur()
    assert_line(
        page.locator(f"#financial-shares-{OTHER}-hint"),
        "Provide details for this share method.",
    )
    expect(details).to_have_css("border-top-color", ERROR_BORDER)
    assert_unmoved(page, before)
    assert_axe(page, axe_source)
    details.fill("By mail")
    assert_unmoved(page, before)


@WIDTHS
def test_a_same_as_home_error_moves_nothing(page, component_origin, axe_source, width):
    """Same as home without a home address: the same look and reserved room."""
    page.set_viewport_size({"width": width, "height": 900})
    prepare(page, component_origin)
    same = show(page, page.locator("#family-mailing_same_as_home"))
    same.check()
    before = page.evaluate(PLACES)
    next_page(page)
    line = page.locator("#family-mailing_same_as_home-constraint")
    assert_line(line, "Provide a home address before selecting same as home.")
    assert_unmoved(page, before)
    # With no home address yet, the one mailing line (#3085) says so.
    expect(page.locator("#family-mailing_address-copy")).to_have_text(
        "Mail goes to: the home address, once it is entered"
    )
    assert_axe(page, axe_source)
    same.uncheck()
    expect(line).to_be_hidden()
    # Unticked, the six mailing fields come back below the box; nothing
    # above it, and not the box, moves (UI-R-011).
    expect(page.locator("#family-mailing_address-line1")).to_be_visible()
    assert_unmoved(page, before, through="family-mailing_same_as_home")


@WIDTHS
@pytest.mark.parametrize("kind", ["removed", "discard"])
def test_a_required_check_error_moves_nothing(
    page, component_origin, axe_source, width, kind
):
    """A confirmation box's line has the same look and reserved room."""
    page.set_viewport_size({"width": width, "height": 900})
    form = financial_form()
    form["financial"]["answers"] = {
        "annual_pledge": "12.00",
        "frequency": "annual",
        "shares": {},
    }
    fresh = deepcopy(form)
    if kind == "removed":
        fresh["financial"]["options"] = fresh["financial"]["options"][:1]
        text = "Check this box to remove the unavailable method."
    else:
        fresh["financial"]["options"][1]["free_text"] = False
        text = "Check this box to discard the note, or choose a different method."
    begin(
        page,
        component_origin,
        form,
        lambda route: route.fulfill(
            status=409, json={"error": "review_required", "form": fresh}
        ),
    )
    show(page, page.locator(f"#financial-option-{OTHER}")).check()
    page.locator(f"#financial-shares-{OTHER}").fill("Keep this note")
    review(page)
    page.get_by_role("button", name="Submit to Sample Parish").click()
    box = show(page, page.locator(f"#financial-{kind}-{OTHER}"))
    expect(page.locator(f"#financial-{kind}-{OTHER}-error")).to_be_hidden()
    before = page.evaluate(PLACES)
    next_page(page)
    assert_line(page.locator(f"#financial-{kind}-{OTHER}-error"), text)
    expect(box).to_have_attribute("aria-invalid", "true")
    assert_unmoved(page, before)
    assert_axe(page, axe_source)


@WIDTHS
def test_the_lines_keep_one_cell_without_has_selectors(page, component_origin, width):
    """A browser without :has() still stacks no message copies (#2598)."""
    page.set_viewport_size({"width": width, "height": 900})
    stripped = []

    def without_has(route):
        """A Family sheet, its :has() rules dropped as an older browser would."""
        response = route.fetch()
        body, count = re.subn(
            r"(?m)^[^{}\n]*:has\([^{}\n]*\{[^{}]*\}", "", response.text()
        )
        stripped.append((route.request.url, count))
        route.fulfill(response=response, body=body)

    # The sheets the Family form loads (stewardship-family.css through
    # family-base.html, stewardship-family-form.css through family.html),
    # not ui-v1.css, which no Family page loads (#3004).
    page.route("**/stewardship-family*.css", without_has)
    prepare(page, component_origin, form=form_payload())
    # The route reached the form's own sheet and dropped its :has() rules,
    # so the check below runs without them.
    assert any(
        url.endswith("/stewardship-family-form.css") and count
        for url, count in stripped
    )
    phone = field(page, "home_phone")
    line = error_line(page, phone).locator("..")
    heights = line.evaluate(
        "(e) => [e, ...e.querySelectorAll('.field-error-size')].map("
        "(n) => n.getBoundingClientRect().height)"
    )
    assert len(heights) > 2
    assert heights[0] == pytest.approx(max(heights[1:]), abs=1.5)
