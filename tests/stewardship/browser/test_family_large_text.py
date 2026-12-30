"""The Family pages and the invitation with large text, page zoom or a low window.

An iPhone at 200% page zoom is a window half as wide and high; a phone whose
text is twice the size has a root of 200%; a laptop at 400% shows 320x180; a
phone on its side with its keyboard open leaves 740x200. In each, what the
Family is doing stays in view and nothing they need is cut off (#4199; the
parishioner-portal spec, "Form state and navigation"; the UX conventions, "No
layout shift"; WCAG 1.4.4, 1.4.10 and 2.4.11).
"""

import re

import pytest

from .keyboard import tab_to_next
from .test_components import axe_violations
from .test_family_form_loading import held_routes
from .test_family_pages import paged_form
from .test_family_phone_density import larger_text
from .test_family_response import expect, prepare, show
from .test_family_status_screens import IDLE_WORDS, box, fits, warned, with_limit
from .waits import eventually, painted

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)

# Each setting: the window's width and height, and the root's text size.
SETTINGS = {
    "iphone-200": (195, 330, "100%"),
    "text-200": (360, 740, "200%"),
    "laptop-400": (320, 180, "100%"),
    "landscape": (740, 200, "100%"),
}
LOST = "The form didn't load"
ADVICE = (
    "Check that you are online, then try again in a few minutes. "
    "If it keeps happening, "
)
# The session script's last line, which the form looks for (#4217).
MARK = "window.StewardshipFamilySession = true;"
# The top and foot of what the bar leaves of the window, and of the field
# with the focus.
PLACE = """() => { const field = document.activeElement.getBoundingClientRect();
  const tops = [...document.querySelectorAll(".family-nav, .family-warning")]
    .filter((e) => e.getClientRects().length).map((e) => e.getBoundingClientRect().top);
  return {top: field.top, foot: field.bottom, floor: Math.min(...tops)}; }"""


def resize(page, setting):
    """Give the page this setting's window and text size."""
    width, height, size = SETTINGS[setting]
    page.set_viewport_size({"width": width, "height": height})
    larger_text(page, size)


def assert_field_in_view(page):
    """The field with the focus comes to be wholly inside the window, above the
    bar (Safari scrolls to it a moment after it takes the focus)."""
    eventually(
        page,
        f"() => {{ const p = ({PLACE})();"
        " return p.top >= -0.5 && p.foot <= p.floor + 0.5; }",
        timeout=3000,
    )


@pytest.mark.parametrize("setting", list(SETTINGS))
@pytest.mark.parametrize("kind", ["idle", "limit"])
def test_the_warning_leaves_the_field_and_its_button_in_view(
    page, component_origin, axe_source, setting, kind
):
    """The field being filled in is above the warning when it appears, and so
    is the next one Tab reaches; Stay signed in is whole; the words scroll,
    from the keyboard too, in a group with a name."""
    if kind == "limit":
        with_limit(page, component_origin, 60)
    prepare(page, component_origin, form=paged_form())
    field = show(page, page.locator("#member-3-first_name"))
    resize(page, setting)
    field.focus()
    painted(page)
    warning = warned(page)
    painted(page)
    assert_field_in_view(page)
    height = page.viewport_size["height"]
    nav = box(page.locator(".family-nav"))
    assert nav["y"] + nav["height"] <= height + 1
    stay = warning.locator("[data-session-stay]")
    if kind == "idle":
        button = box(stay)
        assert button["y"] >= 0 and button["y"] + button["height"] <= nav["y"] + 1
        assert button["height"] >= 44
    else:
        expect(stay).to_be_hidden()
    assert fits(page)
    tab_to_next(page)
    painted(page)
    assert_field_in_view(page)
    words = warning.locator(".notice-body")
    hidden = words.evaluate("e => e.scrollHeight - e.clientHeight")
    # At least one whole line of them shows.
    assert words.evaluate(
        "e => e.clientHeight >= parseFloat(getComputedStyle(e).lineHeight)"
    )
    if setting == "iphone-200":
        assert hidden > 1
    if hidden > 1:
        group = page.get_by_role("group", name="Signing out soon")
        expect(group).to_have_attribute("tabindex", "0")
        group.focus()
        page.keyboard.press("End")
        # Chromium and Firefox scroll smoothly for a key.
        eventually(
            page,
            "() => { const e = document.activeElement;"
            " return e.scrollTop >= e.scrollHeight - e.clientHeight - 1; }",
            timeout=5000,
        )
    assert axe_violations(page, axe_source) == []


@pytest.mark.parametrize("width", [390, 1280])
def test_at_the_usual_size_the_warning_is_whole_and_no_tab_stop(
    page, component_origin, width
):
    """All its words show, so there is nothing to scroll or to tab to."""
    page.set_viewport_size({"width": width, "height": 740})
    prepare(page, component_origin)
    show(page, page.locator("#member-3-first_name"))
    words = warned(page).locator(".notice-body")
    expect(words).to_contain_text(IDLE_WORDS)
    assert words.evaluate("e => e.scrollHeight <= e.clientHeight + 1")
    assert words.get_attribute("tabindex") is None
    assert words.get_attribute("role") is None


def test_a_failed_stay_signed_in_shows_its_line_where_the_words_scroll(
    page, component_origin
):
    """The error comes last, under the words, so it is scrolled into view."""
    prepare(page, component_origin, form=paged_form())
    show(page, page.locator("#member-3-first_name"))
    resize(page, "iphone-200")
    warning = warned(page)
    page.route("**/family/keepalive", lambda route: route.fulfill(status=503))
    warning.get_by_role("button", name="Stay signed in").click()
    error = warning.locator("[data-session-stay-error]")
    expect(error).to_be_visible()
    painted(page)
    line, words = box(error), box(warning.locator(".notice-body"))
    assert line["y"] < words["y"] + words["height"]
    assert abs(line["y"] + line["height"] - words["y"] - words["height"]) <= 2


@pytest.mark.parametrize("setting", ["iphone-200", "text-200", "laptop-400"])
def test_the_sign_out_question_opens_at_its_top_with_whole_buttons(
    page, component_origin, setting
):
    """The question is what shows first, with the focus on it, as the safe
    button is out of view; Tab goes to that button first. "Discard and sign
    out" wraps inside its button instead of losing "Discard" on the left."""
    prepare(page, component_origin, form=paged_form())
    show(page, page.locator("#member-3-first_name")).fill("Changed")
    resize(page, setting)
    page.locator('.family-nav [data-nav-slot="action"]').click()
    dialog = page.locator("#family-dialog")
    expect(dialog).to_be_visible()
    # Safari scrolls to a focused control only a moment later.
    page.wait_for_timeout(500)
    assert dialog.evaluate("e => e.scrollTop") == 0
    assert box(dialog.get_by_role("heading"))["y"] >= 0
    expect(dialog.get_by_role("heading")).to_be_focused()
    tab_to_next(page)
    expect(dialog.locator("[data-dialog-no]")).to_be_focused()
    inside = dialog.evaluate(
        """(dialog) => { const edge = dialog.getBoundingClientRect();
          return [...dialog.querySelectorAll("button")].every((button) => {
            const words = document.createRange();
            words.selectNodeContents(button);
            const at = words.getBoundingClientRect();
            return at.left >= edge.left && at.right <= edge.right; }); }"""
    )
    assert inside
    broken = dialog.evaluate(
        """(dialog) => { const node = dialog.querySelector("h2").firstChild;
          const range = document.createRange();
          return [...node.data.matchAll(/\\w+/g)].filter((word) => {
            range.setStart(node, word.index);
            range.setEnd(node, word.index + word[0].length);
            return range.getClientRects().length > 1; }).map((word) => word[0]); }"""
    )
    assert broken == []


@pytest.mark.parametrize("width", [390, 1280])
def test_at_the_usual_size_the_sign_out_question_starts_on_its_safe_button(
    page, component_origin, width
):
    """The whole question shows, so the safe answer has the focus."""
    page.set_viewport_size({"width": width, "height": 740})
    prepare(page, component_origin, form=paged_form())
    show(page, page.locator("#member-3-first_name")).fill("Changed")
    page.locator('.family-nav [data-nav-slot="action"]').click()
    dialog = page.locator("#family-dialog")
    expect(dialog.locator("[data-dialog-no]")).to_be_focused()
    assert dialog.evaluate("e => e.scrollHeight <= e.clientHeight + 1")


@pytest.mark.parametrize("size", ["100%", "200%"])
def test_next_stops_with_the_label_of_the_wrong_field_in_view(
    page, component_origin, size
):
    """From the page's end, Next goes up to the field: its label shows above
    it and its message below, in Safari too, which scrolls only as far as the
    field itself."""
    page.set_viewport_size({"width": 390, "height": 740})
    prepare(page, component_origin, form=paged_form())
    field = show(page, page.locator("#member-3-first_name"))
    larger_text(page, size)
    field.fill("")
    field.blur()
    page.evaluate("scrollTo(0, document.documentElement.scrollHeight)")
    painted(page)
    page.locator("[data-page-next]").click()
    expect(field).to_be_focused()
    painted(page)
    assert_field_in_view(page)
    assert field.evaluate("e => e.labels[0].getBoundingClientRect().top") >= -0.5
    error = box(page.locator("#member-3-first_name-inline-error"))
    assert error["y"] + error["height"] <= page.evaluate(PLACE)["floor"] + 1


@pytest.mark.parametrize("setting", ["iphone-200", "text-200"])
@pytest.mark.parametrize("code", ["ABCDEFGH", "ABCD-EFGH"])
def test_the_whole_family_code_shows_while_it_is_typed(
    page, component_origin, setting, code
):
    """All eight letters, with or without a hyphen, fit the field."""
    page.goto(component_origin + "/family-login")
    resize(page, setting)
    field = page.locator("#family-code")
    field.press_sequentially(code)
    assert field.input_value() == code
    assert field.evaluate("e => e.scrollWidth <= e.clientWidth")
    assert field.evaluate("e => parseFloat(getComputedStyle(e).fontSize)") >= 16
    assert fits(page)


def test_a_card_reaches_exactly_to_its_panels_edges_at_200(page, component_origin):
    """The side space shrinks with the window; what cancels it does too."""
    prepare(page, component_origin, form=paged_form())
    show(page, page.locator("#member-3-first_name"))
    resize(page, "iphone-200")
    out = page.evaluate(
        """() => [...document.querySelectorAll(
          "[data-page]:not([hidden]) :is(.card-choice, .ministry-row, .share-group)")]
          .filter((e) => e.getClientRects().length).map((e) => {
            const own = e.getBoundingClientRect();
            const panel = e.closest(".panel").getBoundingClientRect();
            return [panel.left - own.left, own.right - panel.right]; })"""
    )
    assert out and all(edge <= 0.5 for pair in out for edge in pair), out
    assert fits(page)


def lost_script(page, origin, answer, script="family", **options):
    """Open the form's page with ``answer`` given for one of its scripts."""
    page.set_viewport_size({"width": 390, "height": 740})
    page.route(f"**/{script}-v1*.js", answer)
    prepare(page, origin, **options)


@pytest.mark.parametrize(
    "cause", ["lost", "stopped", "phone", "family-session", "old family-session"]
)
def test_a_form_whose_script_never_ran_says_so_and_can_be_tried_again(
    page, component_origin, axe_source, cause
):
    """The failed load's screen: its title, focused, what to do, whom to call,
    and one button, which loads the page again; also when the phone number or
    the session script is the lost one, which loading the form's data can't
    bring, or an old session script came with the new form's (#4217)."""
    failed, marks = [], []

    def answer(route):
        """Lose or break the script once, then let it through."""
        if failed:
            route.continue_()
            return
        failed.append(cause)
        if cause == "stopped":
            route.fulfill(
                body="throw new Error('stopped');", content_type="text/javascript"
            )
        elif cause == "old family-session":
            response = route.fetch()
            script_now = response.text()
            marks.append(script_now.count(MARK))
            route.fulfill(response=response, body=script_now.replace(MARK, ""))
        else:
            route.abort()

    script = "family" if cause in ("lost", "stopped") else cause.removeprefix("old ")
    lost_script(page, component_origin, answer, script)
    # The mark's line is there to be taken away; if it is reworded, say so here.
    assert marks == ([1] if cause == "old family-session" else [])
    title = page.get_by_role("heading", level=1)
    expect(title).to_have_text(LOST)
    expect(title).to_have_count(1)
    expect(title).to_be_focused()
    notice = page.locator("#family-not-loaded")
    expect(notice).to_have_text(ADVICE + "call the parish office at +1 (202) 555-0100.")
    expect(page.locator("#family-flow-message")).to_be_hidden()
    retry = page.get_by_role("button", name="Try again")
    cancel = page.get_by_role("button", name="Cancel and sign out")
    assert box(notice)["y"] < box(retry)["y"] < box(cancel)["y"]
    expect(cancel).to_have_class(re.compile(r"\bbtn-quiet\b"))
    assert axe_violations(page, axe_source) == []
    retry.click()
    expect(page.locator(".family-nav")).to_be_visible()
    expect(notice).to_be_hidden()
    expect(title).to_have_text("Welcome")


def test_staff_are_told_to_tell_an_administrator_when_the_script_is_lost(
    page, component_origin
):
    """In a form Open form started the reader is the parish office (#4295)."""
    lost_script(page, component_origin, lambda route: route.abort(), assisted=True)
    expect(page.get_by_role("heading", level=1)).to_have_text(LOST)
    notice = page.locator("#family-not-loaded")
    expect(notice).to_have_text(ADVICE + "tell an Administrator.")


def test_a_page_whose_deadlines_cannot_be_read_still_has_its_form(
    page, component_origin
):
    """The session's script then stops on purpose, which is no failure (#4217)."""

    def serve(route):
        """The real page without its idle deadline."""
        response = route.fetch()
        body, count = re.subn(
            r'data-idle-deadline="[^"]*"', 'data-idle-deadline=""', response.text()
        )
        assert count == 1
        route.fulfill(response=response, body=body)

    page.route(component_origin + "/family", serve)
    prepare(page, component_origin)
    expect(page.locator(".family-nav")).to_be_visible()
    expect(page.locator("#family-not-loaded")).to_be_hidden()


def test_a_session_that_ends_on_the_lost_scripts_screen_takes_its_place(
    page, component_origin
):
    """The session's timers need no form script: one screen shows, not two."""
    lost_script(page, component_origin, lambda route: route.abort())
    title = page.get_by_role("heading", level=1)
    expect(title).to_have_text(LOST)
    page.clock.fast_forward(3_700_000)
    expect(page.locator("#session-expired")).to_be_visible()
    expect(title).to_have_text("Your session has ended")
    expect(title).to_be_focused()
    for name in ("not-loaded", "entry", "cancel"):
        expect(page.locator(f"#family-{name}")).to_be_hidden()


def test_a_slow_script_shows_no_failure(page, component_origin):
    """While the script is on its way nothing says that it failed."""
    page.set_viewport_size({"width": 390, "height": 740})
    with held_routes() as held:
        page.route("**/family-v1*.js", lambda route: held.append(route))
        page.goto(component_origin + "/family", wait_until="commit")
        expect(page.locator("#family-cancel button")).to_be_visible()
        page.wait_for_timeout(1000)
        expect(page.locator("#family-not-loaded")).to_be_hidden()
        expect(page.locator("#family-title")).to_be_hidden()


@pytest.mark.parametrize("times", [1, 2])
def test_the_invitation_never_grows_wider_than_the_phone(page, browser_engine, times):
    """A mail program that enlarges its text breaks the sign-in address."""
    from parishkit.stewardship.accounts.content_defaults import EMAILS
    from parishkit.stewardship.mail_layout import email_document
    from parishkit.stewardship.web.content import sanitize_html

    site = "https://stewardship.parish.example/"
    known = {"generic_family_url": site, "family_code": "ABCDEFGH"}
    body = re.sub(
        r"\{\{ (\w+) \}\}",
        lambda match: known.get(
            match[1], site + "f/" + "a" * 43 if "url" in match[1] else "Sample"
        ),
        EMAILS["initial"].html,
    )
    html = re.sub(
        r"font-size:(\d+)px",
        lambda match: f"font-size:{int(match[1]) * times}px",
        email_document(sanitize_html(body), family=True),
    )
    page.set_viewport_size({"width": 320, "height": 740})
    page.set_content(html)
    assert site in page.locator("body").inner_text()
    assert fits(page)
    page.set_content(as_gmail(html))
    assert site in page.locator("body").inner_text()
    assert fits(page)


def without_wrap(html):
    """An email in a program that ignores ``overflow-wrap`` (#4304).

    The style block goes too, as in Gmail's app for an account of another
    provider: the card's sides are then 32 pixels and not 16, the harder case.
    """
    html = re.sub(r"<style>.*?</style>|<!--.*?-->", "", html, flags=re.S)
    assert html.count("overflow-wrap:anywhere;")
    return html.replace("overflow-wrap:anywhere;", "")


def as_gmail(html):
    """An email as Gmail draws it: by "Can I email" it also gives everything
    ``word-wrap``, which breaks a long word but makes no table narrower."""
    return without_wrap(html).replace(
        "</head>", "<style>*{word-wrap:break-word}</style></head>"
    )


@pytest.mark.parametrize("times", [1, 2])
@pytest.mark.parametrize("width", [320, 390, 700])
@pytest.mark.parametrize("program", [as_gmail, without_wrap])
def test_every_part_of_a_parish_text_fits_without_overflow_wrap(
    page, browser_engine, times, width, program
):
    """The banner, pictures with and without a width, a list, a quotation, a
    heading and a paragraph of one long address stay inside the window; the
    button is whole and the code on one line."""
    from parishkit.stewardship.mail_layout import email_document
    from parishkit.stewardship.web.content import email_banner, sanitize_html

    site = "https://stewardship.parish.example"
    long = f"{site}/ministries/{'frequently-asked-questions-' * 3}about.html"
    picture = f'<img src="{site}/files/{"f" * 43}" alt="Picnic"'
    text = (
        f'<p><strong><a href="{site}/">Begin your household’s renewal</a></strong></p>'
        "<p>Your code: <strong>QHWMVNKX</strong></p>"
        f'<p>{picture}></p><p>{picture} width="534"></p><p>{picture} width="96"></p>'
        f'<h2>{long}</h2><p><a href="{long}">{long}</a></p><ul><li>{long}</li></ul>'
        f"<blockquote>{long}</blockquote>"
    )
    banner = {"url": f"{site}/branding/a.png", "width": 1600, "height": 400}
    html = email_document(
        email_banner(banner, "Our campaign") + sanitize_html(text, origin=site),
        family=True,
    )
    html = re.sub(
        r"(font-size|line-height):(\d+)px",
        lambda match: f"{match[1]}:{int(match[2]) * times}px",
        program(html),
    )
    drawing = '<svg xmlns="http://www.w3.org/2000/svg" width="1600" height="400"/>'
    page.route(
        f"{site}/**",
        lambda route: route.fulfill(body=drawing, content_type="image/svg+xml"),
    )
    page.set_viewport_size({"width": width, "height": 844})
    page.set_content(html, wait_until="load")
    found = page.evaluate(
        """() => { const card = document.querySelector(".pk-card");
          const inside = card.getBoundingClientRect(), side = 32;
          const code = document.createRange();
          code.selectNodeContents([...document.querySelectorAll("strong")].at(-1));
          return {pictures: [...document.images].map((e) => [e.naturalWidth,
              Math.round(e.getBoundingClientRect().width)]),
            room: Math.round(inside.width - 2 * side),
            out: [...card.querySelectorAll("*")].filter((e) =>
              e.getBoundingClientRect().right > inside.right)
              .map((e) => e.outerHTML.slice(0, 60)),
            code: code.toString(), lines: code.getClientRects().length}; }"""
    )
    assert fits(page)
    assert not found["out"]
    assert found["code"] == "QHWMVNKX" and found["lines"] == 1
    assert all(natural == 1600 for natural, _ in found["pictures"])
    room = found["room"]
    # The card's border is one pixel on each side.
    for drawn, wanted in zip(
        (shown for _, shown in found["pictures"]),
        (min(room, 600), room, min(room, 534), 96),
        strict=True,
    ):
        assert abs(drawn - wanted) <= 2
