"""The Family and public pages on the family layer, in a real browser (#2633).

Every page on ``family-base.html`` (``test_converted_pages.CONVERTED``) at a
320 px phone, a 390 px phone and a 1366 px laptop, with the device asking
for light and for dark: it follows the device's scheme (#2754; the
Stewardship UI spec's exception to UI-V-001), passes axe's WCAG 2.2 AA rules
(UI-A-002) in both, never scrolls sideways, and loads only this site's
family sheets. In dark, an uploaded image gets a light plate. It also works with
JavaScript off (the exception to UI-R-001), keeps a notice's icon beside its
text at 320 px, has the family's skip link (#2643), and ends with the
one-line site footer, whose links are comfortable 44 px targets (UI-V-004).
The server-side checks are in ``tests/stewardship/test_family_shell.py``.
"""

from urllib.parse import parse_qs, urlsplit

import pytest
from shared_ui.components import notice_layouts, notice_problems

from ..test_stewardship_accent import COLORS
from .keyboard import tab_to_next
from .sign_in_components import FAMILY_UNFINISHED
from .test_components import axe_violations
from .test_dark_scheme import family_colours, family_colours_of, rgb
from .waits import visible

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)

# Each converted page's fixture path and its heading.
PAGES = {
    "/family-login": "Family sign-in",
    "/denied-code": "Family code not accepted",
    "/denied-link": "Family link not accepted",
    "/denied-busy-link": "Sign-in is busy right now",
    "/denied-wrong-codes": "Family codes are paused for now",
    "/denied-unavailable": "Sign-in temporarily unavailable",
    "/denied-unchecked": "Sign-in temporarily unavailable",
    "/denied-unchecked-link": "Sign-in temporarily unavailable",
    "/family-not-yet": "This campaign hasn't opened yet",
    "/family-ended": "Sorry, the campaign is over",
    "/family-maintenance": "Sorry, the site is temporarily unavailable",
    "/family-assist-refused": "Open form not available",
    "/hosted-file-unavailable": "This file isn't available",
    "/about/": "About this site",
    "/privacy/": "Privacy policy",
    "/terms/": "Terms of use",
}
SHEETS = [
    "parishkit/parishkit.css",
    "parishkit/fallback-light.css",
    "parishkit/comfortable.css",
    "stewardship/stewardship-accent.css",
    "stewardship/stewardship-brand.css",
    "stewardship/stewardship-family.css",
]
LOADED_SHEETS = """() => [...document.styleSheets].map(
    (sheet) => [new URL(sheet.href).pathname, sheet.cssRules.length > 0])"""


def open_page(page, origin, path, width, scheme="light"):
    """``path`` at ``width``, with the device asking for ``scheme``."""
    page.emulate_media(color_scheme=scheme)
    page.set_viewport_size({"width": width, "height": 844 if width < 1000 else 900})
    page.goto(origin + path)
    visible(page.get_by_role("heading", name=PAGES[path], level=1, exact=True))


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("width", [320, 390, 1366])
@pytest.mark.parametrize("path", list(PAGES))
def test_each_page_follows_the_device_is_accessible_and_fits(
    page, component_origin, axe_source, path, width, scheme
):
    """UI-A-002 at each width in both device schemes; the family's surface
    and text in the scheme the device asks for; no sideways scroll; only
    this site's family sheets, each loaded; no script error."""
    failures, origins = [], set()
    page.on("pageerror", lambda error: failures.append(str(error)))
    page.on("request", lambda request: origins.add(urlsplit(request.url).netloc))
    open_page(page, component_origin, path, width, scheme)
    assert family_colours(page) == family_colours_of(scheme)
    assert page.evaluate(LOADED_SHEETS) == [[f"/static/{s}", True] for s in SHEETS]
    overflow = page.evaluate(
        "document.documentElement.scrollWidth - document.documentElement.clientWidth"
    )
    assert overflow <= 0, overflow
    assert axe_violations(page, axe_source) == []
    assert origins == {urlsplit(component_origin).netloc}
    assert not failures


@pytest.mark.parametrize("path", list(PAGES))
def test_each_page_works_without_javascript(browser_engine, component_origin, path):
    """UI-R-001's Family exception: the whole page shows with script off,
    and its action is a plain link or form."""
    context = browser_engine.new_context(java_script_enabled=False)
    try:
        page = context.new_page()
        page.set_viewport_size({"width": 390, "height": 844})
        page.goto(component_origin + path)
        visible(page.get_by_role("heading", name=PAGES[path], level=1, exact=True))
        visible(page.locator("header.site-header .brand"))
        visible(page.locator("footer.site-footer"))
        if path == "/family-login":
            visible(page.get_by_role("textbox", name="Family code"))
            visible(page.get_by_role("button", name="Continue"))
    finally:
        context.close()


def test_a_busy_links_button_opens_the_same_address_without_a_new_history_entry(
    page, component_origin
):
    """#3802: Try again loads the page's own address again, only when chosen,
    and Back does not lead to a second copy of the link."""
    loads = []
    page.on(
        "request",
        lambda request: (
            loads.append(request.url) if request.is_navigation_request() else None
        ),
    )
    open_page(page, component_origin, "/denied-busy-link", 390)
    address = component_origin + "/denied-busy-link"
    assert loads == [address]
    before = page.evaluate("history.length")
    with page.expect_navigation():
        page.get_by_role("link", name="Try again", exact=True).click()
    assert loads == [address, address] and page.url == address
    assert page.evaluate("history.length") == before


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("width", [304, 320])
# The ended page with parish content has no notice (#3089), so the
# not-yet page stands for the availability page here.
@pytest.mark.parametrize(
    "path",
    [
        "/denied-code",
        "/denied-busy-link",
        "/denied-wrong-codes",
        "/family-not-yet",
        "/family-maintenance",
    ],
)
def test_a_notice_keeps_its_icon_beside_its_text_at_320(
    page, component_origin, path, width, scheme
):
    """The approved family rule (#2420), now the family layer's own
    (#2643): at 320 px, and at 304 px where a classic scrollbar keeps 16 px
    of it, the icon does not sit on a line of its own above the text, and
    nothing runs past the notice (shared_ui.components.notice_problems)."""
    open_page(page, component_origin, path, width, scheme)
    assert [notice["name"] for notice in notice_layouts(page)], path
    assert notice_problems(page) == []


@pytest.mark.parametrize("width", [320, 1366])
def test_the_skip_link_is_the_familys(page, component_origin, width):
    """UI-A-005 with the family's .pk-skip-link (#2643): out of view until
    Tab reaches it first, then in view at the top left, on top and a 44 px
    target at the comfortable size (UI-V-004); Enter leads to main."""
    open_page(page, component_origin, "/denied-code", width)
    skip = page.locator(".pk-skip-link")
    box = skip.bounding_box()
    assert box["y"] + box["height"] <= 0, box
    tab_to_next(page)
    assert page.evaluate("document.activeElement.classList.contains('pk-skip-link')")
    box = skip.bounding_box()
    assert 0 <= box["x"] <= 16 and 0 <= box["y"] <= 16, box
    assert box["width"] >= 44 and box["height"] >= 44, box
    assert page.evaluate(
        "([x, y]) => document.elementFromPoint(x, y).closest('.pk-skip-link') !== null",
        [box["x"] + box["width"] / 2, box["y"] + box["height"] / 2],
    )
    page.keyboard.press("Enter")
    assert page.evaluate("location.hash") == "#main"


# A code with an en dash, which looks like a hyphen.
LONG_DASH = "ABCD\u2013EFGH"


def posted_codes(page, origin):
    """Answer the sign-in form's posts here, and collect the codes sent."""
    codes = []

    def answer(route):
        """Record the code and show a page in place of the form."""
        codes.append(parse_qs(route.request.post_data)["code"][0])
        route.fulfill(content_type="text/html", body="<h1>Sent</h1>")

    page.route(origin + "/", answer)
    return codes


@pytest.mark.parametrize("script", [True, False], ids=["script", "no-script"])
def test_a_mistyped_code_stays_in_its_field_and_is_not_sent(
    browser_engine, component_origin, script
):
    """#4048: seven letters or a digit, and without the script a long dash, are
    refused by the browser itself, moving nothing; the code can then
    be put right and sent."""
    context = browser_engine.new_context(
        java_script_enabled=script, viewport={"width": 320, "height": 640}
    )
    try:
        page = context.new_page()
        codes = posted_codes(page, component_origin)
        page.goto(component_origin + "/family-login")
        field = page.get_by_role("textbox", name="Family code")
        button = page.get_by_role("button", name="Continue")
        place = button.bounding_box()
        for typed in ("ABCDEFG", "ABCDEFG1") + (() if script else (LONG_DASH,)):
            field.fill(typed)
            button.click()
            visible(field)
            assert field.input_value() == typed
            assert page.locator("#family-code:invalid").count() == 1
            assert button.bounding_box() == place
        assert codes == []
        field.fill("ABCDEFGH")
        button.click()
        visible(page.get_by_role("heading", name="Sent"))
        assert codes == ["ABCDEFGH"]
    finally:
        context.close()


def test_a_pasted_code_with_blanks_goes_through(page, component_origin):
    """What the server takes is sent as it was pasted (#4048)."""
    codes = posted_codes(page, component_origin)
    open_page(page, component_origin, "/family-login", 390)
    page.get_by_role("textbox", name="Family code").focus()
    page.keyboard.insert_text(" abcd-efgh  ")
    page.keyboard.press("Enter")
    visible(page.get_by_role("heading", name="Sent"))
    assert codes == [" abcd-efgh  "]


@pytest.mark.parametrize(
    ("pasted", "sent"),
    [
        (LONG_DASH, "ABCD-EFGH"),
        ("\u00a0ABCD\u00a0EFGH\u200b", " ABCD EFGH "),
        ("ABCD\u2014EF\u00adGH\ufeff", "ABCD-EF-GH "),
        # As a letter may print it (#4474).
        ("ABCDEFGH.", "ABCDEFGH "),
        ('"ABCDEFGH",;:\'', " ABCDEFGH     "),
        ("\u201cABCDEFGH.\u201d", " ABCDEFGH  "),
        ("\u2018ABCDEFGH\u2019", " ABCDEFGH "),
    ],
    ids=["dash", "blanks", "mixed", "period", "straight", "curly", "single"],
)
def test_a_pasted_code_that_only_looks_plain_goes_through(
    page, component_origin, pasted, sent
):
    """The script makes blanks and dashes plain before the browser checks the
    field (#4048)."""
    codes = posted_codes(page, component_origin)
    open_page(page, component_origin, "/family-login", 390)
    page.get_by_role("textbox", name="Family code").focus()
    page.keyboard.insert_text(pasted)
    page.keyboard.press("Enter")
    visible(page.get_by_role("heading", name="Sent"))
    assert codes == [sent]


def test_tidying_a_code_never_moves_the_caret(page, component_origin):
    """#4048: a plain field is not rewritten, and one that is keeps the caret
    where the person types."""
    open_page(page, component_origin, "/family-login", 390)
    field = page.get_by_role("textbox", name="Family code")
    # Count what the script writes, without changing it.
    field.evaluate(
        """field => {
            const value = Object.getOwnPropertyDescriptor(
              HTMLInputElement.prototype, "value");
            window.written = 0;
            Object.defineProperty(field, "value", {
              get() { return value.get.call(this); },
              set(text) { window.written += 1; value.set.call(this, text); },
            });
        }"""
    )
    field.focus()
    page.keyboard.insert_text("abcdgh")
    for _ in range(2):
        page.keyboard.press("ArrowLeft")
    page.keyboard.insert_text("e")
    assert page.evaluate("window.written") == 0
    page.keyboard.insert_text("\u2013")
    page.keyboard.insert_text("f")
    assert page.evaluate("window.written") == 1
    assert field.input_value() == "abcde-fgh"


def test_a_code_typed_with_its_period_and_quotes_goes_through(page, component_origin):
    """#4474: the signs a letter prints around the code become blanks as they
    are typed, one for one, so the caret stays where the person types; a letter
    too few is still refused."""
    codes = posted_codes(page, component_origin)
    open_page(page, component_origin, "/family-login", 390)
    field = page.get_by_role("textbox", name="Family code")
    field.focus()
    page.keyboard.type('"abcdgh."')
    assert field.input_value() == " abcdgh  "
    page.keyboard.press("Enter")
    assert page.locator("#family-code:invalid").count() == 1
    assert codes == []
    # Back to between d and g: a sign there leaves the caret behind it.
    for _ in range(4):
        page.keyboard.press("ArrowLeft")
    page.keyboard.type("e.f")
    assert field.input_value() == " abcde fgh  "
    page.keyboard.press("Enter")
    visible(page.get_by_role("heading", name="Sent"))
    assert codes == [" abcde fgh  "]


@pytest.mark.parametrize("path", ["/family-login", FAMILY_UNFINISHED])
def test_a_repeated_sign_in_submit_goes_through_once(page, component_origin, path):
    """The sign-in form ignores a double click or a second Enter: two POSTs
    would count two wrong codes against the sign-in rate limits. (The Admin
    script that used to guard every form is not on Family pages.) So it does
    under the notice of an unfinished sign-out, whose form comes first."""
    page.goto(component_origin + path)
    page.get_by_role("textbox", name="Family code").fill("ABCDEFGH")
    # Two submits in one turn, as a double click makes them. A window listener
    # runs after the form's own, so it counts the submits the form let go
    # (not defaultPrevented) and then stops the navigation: a real second
    # request is cancelled by the browser before it is sent, so counting
    # requests cannot tell a guarded form from an unguarded one.
    allowed = page.evaluate(
        """() => {
            let allowed = 0;
            addEventListener("submit", (event) => {
                if (!event.defaultPrevented) allowed += 1;
                event.preventDefault();
            });
            const form = document.getElementById("family-code").form;
            form.requestSubmit();
            form.requestSubmit();
            return allowed;
        }"""
    )
    assert allowed == 1
    # Back from the next page, the form is usable again.
    page.evaluate("dispatchEvent(new PageTransitionEvent('pageshow'))")
    form = page.locator("form:has(#family-code)")
    assert form.get_attribute("aria-busy") is None


@pytest.mark.parametrize("path", ["/family-login", "/denied-code", "/about/"])
def test_the_footer_is_one_line_of_comfortable_targets(page, component_origin, path):
    """Stewardship's site footer rule, at the comfortable size: one line of
    three links at 320 px, each a 44 px tall target, below the content."""
    open_page(page, component_origin, path, 320)
    links = page.locator("footer.site-footer a")
    boxes = [links.nth(index).bounding_box() for index in range(3)]
    assert len({round(box["y"]) for box in boxes}) == 1, boxes
    assert all(box["height"] >= 44 for box in boxes), boxes
    page.evaluate("window.scrollTo(0, document.documentElement.scrollHeight)")
    main = page.evaluate(
        "document.querySelector('main').getBoundingClientRect().bottom"
    )
    footer = page.evaluate(
        "document.querySelector('footer.site-footer').getBoundingClientRect().top"
    )
    assert footer >= main - 0.5, (main, footer)


@pytest.mark.parametrize("path", ["/family-login", "/denied-code", "/family-not-yet"])
def test_the_page_action_is_a_comfortable_target(page, component_origin, path):
    """UI-V-004: the page's one button is at least 44 px tall at 320 px."""
    open_page(page, component_origin, path, 320)
    action = page.locator("main .btn").last
    assert action.bounding_box()["height"] >= 44


def test_where_the_code_is_stays_short_on_a_small_phone(page, component_origin):
    """#4383: naming the letter too costs no line at 320 px: one under the
    field, and under Continue no more than the earlier sentence took. That is
    measured in the same font, since the number of lines depends on it."""
    open_page(page, component_origin, "/family-login", 320)
    hint = page.locator("#family-code-help")
    where = page.locator("main > p.help")
    visible(where)
    assert "email or letter" in where.inner_text()
    lines = """e => Math.round(e.getBoundingClientRect().height
        / parseFloat(getComputedStyle(e).lineHeight))"""
    assert hint.evaluate(lines) == 1
    now = where.evaluate(lines)
    where.evaluate(
        "(e, words) => { e.textContent = words; }",
        "Can't find your code? It's in your invitation email. "
        "Or use the personal link in that email.",
    )
    assert now <= where.evaluate(lines)


@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_an_uploaded_image_gets_a_light_plate_in_dark(page, component_origin, scheme):
    """The parish's logo and an image in its content were drawn for light
    pages: in dark a plate in the dark scheme's text colour sits behind
    their transparent parts, in light none (#2754)."""
    page.emulate_media(color_scheme=scheme)
    page.goto(component_origin + "/hosted-image-page")
    image = page.get_by_role("img", name="Parish picnic")
    visible(image)
    # The fixture parish has no logo; give the header one, as branding does.
    logo = page.evaluate(
        """() => { const logo = document.createElement("img");
          document.querySelector(".brand").prepend(logo);
          return getComputedStyle(logo).backgroundColor; }"""
    )
    plate = rgb(COLORS["dark"]["text"]) if scheme == "dark" else "rgba(0, 0, 0, 0)"
    assert image.evaluate("el => getComputedStyle(el).backgroundColor") == plate
    assert logo == plate
