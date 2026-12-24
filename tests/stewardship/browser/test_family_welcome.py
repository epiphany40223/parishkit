"""The Family form's Welcome page: the parish's text, then its answer (#3091).

These tests draw the default Welcome text, as a campaign started from it
shows it, and the earlier default a running site may still hold, at a
phone's and a laptop's width (parishioner-portal spec, "Form state and
navigation").
"""

import pytest

from parishkit.stewardship.accounts.content_defaults import PAGES, RETIRED_PAGES
from parishkit.stewardship.web.content import (
    PLACEHOLDERS,
    prepare_content,
    render_template,
)

from .test_components import axe_violations
from .test_family_pages import paged_form, png
from .test_family_response import expect, prepare, show
from .waits import eventually, painted, recorded, same_place

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)

# The values the server fills into the default text's placeholders.
FILL = dict.fromkeys(PLACEHOLDERS, "") | {
    "parish_name": "Sample Parish",
    "campaign_year": "2055",
}

# The Welcome default before #3091, which opens with its own heading.
EARLIER = RETIRED_PAGES["welcome"][-1]

# Where the page's parts sit in window pixels: its heading, the parish's
# text, and the answer's panel and box; whether they come in that order in
# the document (reading order); and whether the text shows in full.
PLACES = """() => {
  const page = document.querySelector('[data-page="intro"]');
  const parts = [page.querySelector('h1'), page.querySelector('.content-block'),
    page.querySelector('.welcome-panel'), page.querySelector('#cannot-attend')];
  const box = (e) => { const r = e.getBoundingClientRect();
    return {top: r.top, bottom: r.bottom, left: r.left}; };
  const ordered = parts.every((part, index) => index === 0 ||
    Boolean(parts[index - 1].compareDocumentPosition(part)
      & Node.DOCUMENT_POSITION_FOLLOWING));
  const text = parts[1];
  return {heading: box(parts[0]), text: box(text), panel: box(parts[2]),
    control: box(parts[3]), ordered, textInPanel: parts[2].contains(text),
    full: !text.closest('details') && text.scrollHeight <= text.clientHeight + 1};
}"""


def welcome_form(html=None):
    """Every module, with a Welcome text rendered as the server renders it:
    the default one unless ``html`` is given."""
    form = paged_form()
    source = prepare_content(PAGES["welcome"] if html is None else html).html
    form["content"]["welcome"] = render_template(source, FILL, html=True)
    return form


def places(page):
    """Where the page's parts sit (PLACES), once fonts and layout settle."""
    eventually(page, "document.fonts.status === 'loaded'")
    painted(page)
    return page.evaluate(PLACES)


@pytest.mark.parametrize("html", [PAGES["welcome"], EARLIER], ids=["default", "saved"])
@pytest.mark.parametrize(("width", "height"), [(390, 844), (1366, 768)])
def test_the_parish_text_comes_first_in_full_then_the_answer(
    page, component_origin, axe_source, width, height, html
):
    """The heading takes focus, the parish's text follows it in full, then
    the answer's panel, both on screen and in reading order; nothing moves
    once drawn or as the box is ticked; axe-clean."""
    page.set_viewport_size({"width": width, "height": height})
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    prepare(page, component_origin, form=welcome_form(html))
    box = show(page, page.locator("#cannot-attend"))
    expect(page.locator('[data-page="intro"] h1')).to_be_focused()
    first = places(page)
    assert first["ordered"] and not first["textInPanel"] and first["full"], first
    assert first["heading"]["top"] <= first["text"]["top"], first
    assert first["text"]["bottom"] <= first["panel"]["top"], first
    assert same_place(places(page), first)
    box.scroll_into_view_if_needed()
    first = places(page)
    box.check()
    again = places(page)
    for part in ("heading", "text", "panel", "control"):
        assert same_place(again[part], first[part]), (part, again, first)
    assert axe_violations(page, axe_source) == []
    assert errors == []


@pytest.mark.parametrize("assisted", [False, True])
@pytest.mark.parametrize("width", [320, 1366])
def test_welcome_ends_with_the_shared_computer_line(
    page, component_origin, axe_source, width, assisted
):
    """The line stands last on Welcome, under the answer's panel, and on no
    other page; Staff's Open form session has none (#3737)."""
    page.set_viewport_size({"width": width, "height": 844})
    prepare(page, component_origin, form=welcome_form(), assisted=assisted)
    expect(page.locator('[data-page="intro"]')).to_be_visible()
    line = page.locator("#family-shared-computer")
    if assisted:
        expect(line).to_have_count(0)
        return
    expect(line).to_have_text(
        "On a shared computer, sign out if you leave before you submit."
    )
    line.scroll_into_view_if_needed()
    expect(line).to_be_visible()
    assert line.evaluate("e => e.previousElementSibling.matches('.welcome-panel')")
    assert line.evaluate("e => e === e.parentElement.lastElementChild")
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    assert axe_violations(page, axe_source) == []
    page.get_by_role("button", name="Next", exact=True).click()
    expect(line).to_be_hidden()


@pytest.mark.parametrize(
    ("html", "shown"),
    [
        (PAGES["welcome"], ["Welcome"]),
        (
            EARLIER,
            [
                "Welcome to Sample Parish’s 2055 stewardship renewal",
                *("Worship", "Personal prayer", "Group prayer"),
            ],
        ),
        ("<h1>Welcome to the renewal</h1><p>Hello.</p>", ["Welcome to the renewal"]),
        # A picture or an empty line above the parish's heading is no text.
        (
            '<p><img src="/files/a.png" alt="" width="30"></p><p><br></p>'
            "<h2>Welcome to the renewal</h2><p>Hello.</p>",
            ["Welcome to the renewal"],
        ),
        # A heading further down leaves the page's own heading at the top.
        ("<p>Hello.</p><h2>Worship</h2><p>Pray.</p>", ["Welcome", "Worship"]),
        ("", ["Welcome"]),
    ],
    ids=["default", "earlier-default", "heading", "picture", "later-heading", "empty"],
)
def test_the_page_never_shows_two_welcome_headings(page, component_origin, html, shown):
    """The page's "Welcome" heading shows unless the parish's text opens with
    its own; it always takes focus and is always there for screen readers."""
    page.route(
        "**/files/a.png",
        lambda route: route.fulfill(body=png(30, 30), content_type="image/png"),
    )
    form = welcome_form(html)
    prepare(page, component_origin, form=form)
    welcome = page.get_by_role("heading", name="Welcome", exact=True, level=1)
    expect(welcome).to_be_focused()
    intro = page.locator('[data-page="intro"]')
    visible = intro.locator(":is(h1, h2, h3):not(.visually-hidden)")
    titles = [title for title in visible.all_inner_texts() if title.strip()]
    assert titles == [*shown, "Attending Mass and prayer services"]


def test_a_late_parish_image_leaves_the_text_being_read_still(page, component_origin):
    """A parish image that loads late above the reader adds its height
    without moving the paragraph being read (UI-R-011)."""
    page.set_viewport_size({"width": 390, "height": 844})
    images, forms = [], []
    page.route("**/files/late.png", lambda route: images.append(route))
    form = paged_form()
    # Hosted images keep a width but no height, so the space is not reserved.
    form["content"]["welcome"] = (
        '<p><img src="/files/late.png" alt="" width="300"></p>'
        + "<p>A long reflection from the parish.</p>" * 60
    )
    # The form is answered only after the page's load event, which would
    # otherwise wait for the held image.
    prepare(page, component_origin, load=forms.append)
    recorded(page, forms, 1)
    forms[0].fulfill(json={"form": form})
    expect(page.locator('[data-page="intro"]')).to_be_visible()
    recorded(page, images, 1)
    image = page.locator('[data-page="intro"] .content-block img')
    paragraph = page.locator('[data-page="intro"] .content-block p').nth(30)
    paragraph.evaluate("e => e.scrollIntoView({block: 'center'})")
    painted(page)
    top = "e => e.getBoundingClientRect().top"
    before, unloaded = paragraph.evaluate(top), image.bounding_box()
    assert unloaded["y"] + unloaded["height"] < 0, "the image is above the reader"
    images[0].fulfill(body=png(300, 600), content_type="image/png")
    expect(image).to_have_js_property("naturalHeight", 600)
    painted(page)
    grown = image.bounding_box()["height"] - unloaded["height"]
    assert grown > 300, "the image took up new space"
    assert same_place(paragraph.evaluate(top), before, tolerance=2)
