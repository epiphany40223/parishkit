"""The help centre and its topics in three engines (#2614, #3196).

The search and the audience filter beside it work on what the page holds,
send nothing and move nothing; the line of links reaches each part; the
pages fit 320 px and are free of WCAG 2.2 AA violations in both schemes;
every link leads to a page or a heading.
"""

import pytest

from parishkit.stewardship.help import rendering

from .help_components import LEADER, PAGE, STAFF, TOPIC
from .waits import eventually, has_text, hidden, visible

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)

AXE = """async () => (await axe.run(document, {
    runOnly: {type: 'tag', values: ['wcag2a','wcag2aa','wcag21aa','wcag22aa']}
})).violations.map(({id,impact}) => ({id,impact}))"""
PLACES = """() => ['h1', '#help-search', 'label[for=help-search]', '#help-results',
    '.nav-foot a', '.breadcrumb'].map((selector) => {
    const box = document.querySelector(selector).getBoundingClientRect();
    return [selector, Math.round(box.left), Math.round(box.top), Math.round(box.width)];
}).concat([['scroll', Math.round(scrollY)]])"""


def check_borders(notice):
    """The notice has one border, as wide on every side: no side bar."""
    widths = notice.evaluate(
        "notice => ['top', 'right', 'bottom', 'left'].map("
        "side => getComputedStyle(notice)[`border-${side}-width`])"
    )
    assert set(widths) == {"1px"}, widths


def step_above(notice):
    """The notice's own margin above, the same on the page as in the panel."""
    return notice.evaluate("notice => getComputedStyle(notice).marginTop")


def shown(page):
    """The titles of the items the search leaves, in order."""
    return page.locator("[data-help-item]:not([hidden])").evaluate_all(
        "items => items.filter(i => i.checkVisibility())"
        ".map(i => i.querySelector('a, dt').textContent)"
    )


@pytest.mark.parametrize("path", [PAGE, LEADER, STAFF, TOPIC])
@pytest.mark.parametrize("width", [320, 700, 1366])
@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_the_pages_fit_and_are_accessible(
    page, component_origin, axe_source, path, width, scheme
):
    page.emulate_media(color_scheme=scheme)
    page.set_viewport_size({"width": width, "height": 900})
    page.goto(component_origin + path)
    assert page.locator("html").get_attribute("data-theme") == scheme
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.evaluate(axe_source)
    assert page.evaluate(AXE) == []


@pytest.mark.parametrize("width", [320, 1366])
def test_the_search_filters_in_place_and_moves_nothing(page, component_origin, width):
    """Typing hides what does not match; the field and the page stay put."""
    page.set_viewport_size({"width": width, "height": 700})
    page.goto(component_origin + PAGE)
    requests = []
    page.on("request", lambda request: requests.append(request.url))
    everything = shown(page)
    height = page.locator("#help-results").evaluate("e => e.offsetHeight")
    field = page.get_by_role("searchbox", name="Search help")
    # A little way down, so a page that got shorter would have to scroll back.
    page.evaluate("scrollTo(0, 60)")
    eventually(page, "Math.abs(scrollY - 60) < 1")
    field.focus()
    before = page.evaluate(PLACES)
    status = page.locator("[data-help-status]")
    for typed in ("r", "reminder", "reminder email", "qzxv nothing matches"):
        field.fill(typed)
        eventually(
            page, "document.querySelector('[data-help-status]').textContent !== ''"
        )
        assert page.evaluate(PLACES) == before, typed
    assert shown(page) == []
    has_text(status, "No matches")
    hidden(page.get_by_role("heading", name="Page help", exact=True))
    field.fill("")
    assert page.evaluate(PLACES) == before
    has_text(status, "")
    assert shown(page) == everything
    assert page.locator("#help-results").evaluate("e => e.offsetHeight") == height
    assert page.locator("#help-results").evaluate("e => e.style.minHeight") == ""
    # Only the layout's own polled reads were made, if any.
    assert [url for url in requests if "/presence?" not in url] == []
    assert page.url == component_origin + PAGE


def test_the_search_finds_words_of_titles_summaries_and_text(page, component_origin):
    """Every word typed starts a word of the item, whatever its case or accents."""
    page.goto(component_origin + PAGE)
    field = page.get_by_role("searchbox", name="Search help")
    status = page.locator("[data-help-status]")
    field.fill("CONNECT párish")
    eventually(page, "document.querySelector('[data-help-status]').textContent !== ''")
    assert "Connect ParishSoft" in shown(page)
    assert "Stage" not in shown(page)
    # A word of their text alone, in three IT topics; one has only its singular.
    field.fill("organizations")
    has_text(status, "3 matches")
    assert sorted(shown(page)) == ["Connect ParishSoft", "Set up Stewardship", "Users"]
    visible(page.get_by_role("heading", name="Setting up and keeping it running"))
    hidden(page.get_by_role("heading", name="Running the campaign"))
    field.fill("workgroup")
    assert "WorkGroup" in shown(page)
    # The middle of a word is not a match.
    field.fill("rganization")
    assert shown(page) == []


@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_the_placeholder_is_readable(page, component_origin, scheme):
    """The search's placeholder, the family's, is at 4.5:1 or more on its field.

    axe does not read a placeholder's colour.
    """
    page.emulate_media(color_scheme=scheme)
    page.goto(component_origin + PAGE)
    colour, opacity, background = page.locator("#help-search").evaluate(
        """(field) => [getComputedStyle(field, '::placeholder').color,
            getComputedStyle(field, '::placeholder').opacity,
            getComputedStyle(field).backgroundColor]"""
    )
    assert opacity == "1"
    assert contrast(channels(colour), channels(background)) >= 4.5


def channels(colour):
    """A computed ``rgb(r, g, b)`` colour's three channels, 0 to 255."""
    return [float(part) for part in colour.partition("(")[2].rstrip(")").split(",")][:3]


def contrast(one, other):
    """The WCAG contrast ratio of two sRGB colours."""

    def luminance(rgb):
        """WCAG relative luminance."""
        linear = [
            c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4
            for c in (value / 255 for value in rgb)
        ]
        return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]

    light, dark = sorted((luminance(one), luminance(other)), reverse=True)
    return (light + 0.05) / (dark + 0.05)


def test_headings_summaries_and_near_words_are_found(page, component_origin):
    """Words over the items find them, and a plural finds its singular."""
    page.goto(component_origin + PAGE)
    field = page.get_by_role("searchbox", name="Search help")
    terms = page.locator(".help-glossary > div")
    field.fill("glossary")
    has_text(page.locator("[data-help-status]"), f"{terms.count()} matches")
    visible(page.get_by_role("heading", name="Glossary"))
    field.fill("getting started")
    assert "How Stewardship works" in shown(page) and "Go live" in shown(page)
    field.fill("try it in testing mode and go live")
    assert "Set up the system" in shown(page)
    # For Ministry leaders' opening words find its steps, read from its own
    # panel, not For Staff's; For Administrators' steps, also under By role,
    # are not found by them. Each role's panel is found by its heading's
    # text, which the search may have hidden.
    field.fill("this is all you need")

    def role(title):
        """The By role panel of the role topic ``title``."""
        heading = page.locator("h3", has_text=title)
        return page.locator(".help-roles > .panel").filter(has=heading)

    steps = (
        role("For Ministry leaders")
        .locator("[data-help-item] a")
        .evaluate_all("links => links.map(link => link.textContent)")
    )
    assert steps and set(steps) <= set(shown(page))
    administrators = role("For Administrators")
    assert administrators.locator("[data-help-item]").count() > 0
    assert administrators.locator("[data-help-item]:not([hidden])").count() == 0

    def found(typed):
        """What typing ``typed`` leaves."""
        field.fill(typed)
        return shown(page)

    reminders = found("reminder")
    assert len(reminders) > 1
    for one, many in (
        ("reminder", "reminders"),
        ("family", "families"),
        ("address", "addresses"),
        ("workgroup", "workgroups"),
        ("invitation", "invitations"),
    ):
        assert found(one) and found(one) == found(many), one


FILTERED = """() => ['h1', '#help-search', '#help-show-all', '#help-show-it',
    '#help-start', '#help-roles', '#help-questions', '#help-pages', '#help-glossary',
    '[aria-labelledby=help-questions] > .help-audiences',
    '[aria-labelledby=help-pages] > .help-audiences'].map((id) => {
    const box = document.querySelector(id).getBoundingClientRect();
    return [id, Math.round(box.left), Math.round(box.top), Math.round(box.width),
        Math.round(box.height)];
}).concat([['scroll', Math.round(scrollY)]])"""


# The Questions and Page help parts, which the filter chooses in.
QUESTIONS = "[aria-labelledby=help-questions]"
PAGE_HELP = "[aria-labelledby=help-pages]"


@pytest.mark.parametrize("width", [320, 1366])
def test_the_audience_filter_moves_nothing_and_works_with_the_search(
    page, component_origin, width
):
    """One audience's questions and page topics, the other's, or both; only
    for this page. The filter sits beside the search."""
    page.set_viewport_size({"width": width, "height": 700})
    page.goto(component_origin + PAGE)
    requests = []
    page.on("request", lambda request: requests.append(request.url))
    everything = shown(page)
    group = page.get_by_role("group", name="Show help for")
    staff = page.locator(f"{PAGE_HELP} [data-help-audience=staff]")
    it = page.locator(f"{PAGE_HELP} [data-help-audience=it]")
    asked = page.locator(f"{QUESTIONS} [data-help-audience=staff]")
    asked_it = page.locator(f"{QUESTIONS} [data-help-audience=it]")
    # The line a part shows when the choice leaves it nothing.
    none = page.locator(f"{QUESTIONS} [data-help-none]")
    no_pages = page.locator(f"{PAGE_HELP} [data-help-none]")
    search = page.locator("#help-search").bounding_box()
    beside = group.bounding_box()
    if width > 960:
        assert beside["x"] > search["x"] + search["width"]
        assert beside["y"] < search["y"] + search["height"]
    group.scroll_into_view_if_needed()
    # A choice by the keyboard, as a radio group's is.
    group.get_by_role("radio", name="Everyone").focus()
    before = page.evaluate(FILTERED)
    narrow = it.bounding_box()["width"]
    hidden(none)
    page.keyboard.press("ArrowRight")
    visible(staff)
    visible(asked)
    hidden(it)
    hidden(asked_it)
    hidden(none)
    assert page.evaluate(FILTERED) == before
    # Each part has questions or topics for IT staff too, so their choice
    # leaves neither part empty, in the height each part keeps.
    page.keyboard.press("ArrowRight")
    hidden(staff)
    hidden(asked)
    visible(it)
    visible(asked_it)
    hidden(none)
    hidden(no_pages)
    assert page.evaluate(FILTERED) == before
    assert it.bounding_box()["width"] == narrow
    # Only the questions and page topics are filtered, and nothing is
    # counted without a search.
    assert "Go live" in shown(page) and "Stage" in shown(page)
    status = page.locator("[data-help-status]")
    has_text(status, "")
    field = page.get_by_role("searchbox", name="Search help")
    # Staff's topic alone: the search finds it, the filter leaves it out, and
    # the filter stays there to choose again, with a line saying the choice
    # left the part nothing, in the height the part keeps. Its words are
    # Ministry requests' alone: other topics, such as Timeline, also tell of a
    # request to join or leave a Ministry.
    field.fill("asking to join or leave is consent to be contacted")
    has_text(status, "No matches")
    hidden(staff)
    visible(page.get_by_role("heading", name="Page help", exact=True))
    visible(no_pages)
    has_text(no_pages, "Nothing here for this choice.")
    # Clicked at its words, as a person would; the radio covers its segment.
    group.get_by_text("Staff and Ministry leaders").click()
    has_text(status, "1 match")
    assert shown(page) == ["Ministry requests"]
    field.fill("")
    visible(staff)
    hidden(it)
    group.get_by_text("Everyone").click()
    assert shown(page) == everything
    hidden(none)
    assert page.locator(".help-audiences").evaluate_all(
        "all => all.map(e => e.style.minHeight)"
    ) == ["", ""]
    # Kept only for the page: nothing is sent or stored, and a reload forgets.
    group.get_by_text("IT staff").click()
    hidden(staff)
    assert [url for url in requests if "/presence?" not in url] == []
    assert page.url == component_origin + PAGE
    page.reload()
    assert shown(page) == everything
    assert group.get_by_role("radio", name="Everyone").is_checked()


def test_the_filter_is_for_readers_of_both_audiences(page, component_origin):
    for path in (LEADER, STAFF):
        page.goto(component_origin + path)
        assert page.get_by_role("group", name="Show help for").count() == 0


def test_a_search_keeps_the_height_of_a_new_width(page, component_origin):
    """A turned device has no stale gap: the held height is of its own width."""
    page.set_viewport_size({"width": 320, "height": 700})
    page.goto(component_origin + PAGE)
    field = page.get_by_role("searchbox", name="Search help")
    field.fill("reminder")
    tall = page.locator("#help-results").evaluate("e => e.offsetHeight")
    page.set_viewport_size({"width": 1366, "height": 700})
    eventually(page, f"document.querySelector('#help-results').offsetHeight < {tall}")
    searched = page.locator("#help-results").evaluate("e => e.offsetHeight")
    field.fill("")
    whole = page.locator("#help-results").evaluate("e => e.offsetHeight")
    assert abs(whole - searched) <= 1


def test_a_glossary_link_opens_a_term_the_search_hides(page, component_origin):
    """A term's link to another stays on the page and ends the search."""
    page.goto(component_origin + PAGE)
    field = page.get_by_role("searchbox", name="Search help")
    field.fill("one address gets every campaign email")
    assert "Testing recipient" in shown(page)
    hidden(page.locator("#help-glossary-testing-mode"))
    page.locator("#help-glossary-testing-recipient dd a").click()
    page.wait_for_url("**/admin/help/#help-glossary-testing-mode")
    visible(page.locator("#help-glossary-testing-mode"))
    assert field.input_value() == ""
    # A link to a term that is shown leaves the search alone.
    field.fill("testing")
    page.locator("#help-glossary-testing-recipient dd a").click()
    assert field.input_value() == "testing"


def test_the_search_is_run_again_for_text_the_browser_kept(page, component_origin):
    """Back to the page: the field and what is shown agree, kept text or none."""
    page.goto(component_origin + PAGE)
    page.get_by_role("searchbox", name="Search help").fill("organizations")
    page.get_by_role("link", name="Connect ParishSoft").click()
    page.wait_for_url("**/connect-parishsoft/")
    page.go_back()
    page.wait_for_url("**/help/")
    field = page.get_by_role("searchbox", name="Search help")
    kept = field.input_value()
    assert kept in {"", "organizations"}
    eventually(
        page,
        "!document.querySelectorAll('[data-help-item][hidden]').length",
        expected=not kept,
    )


def test_the_phase_is_marked_once_in_words(page, component_origin):
    page.goto(component_origin + PAGE)
    current = page.locator(".help-phases > [aria-current=step]")
    assert current.count() == 1
    has_text(current.get_by_role("heading"), "During the campaign")
    visible(current.get_by_text("You are here"))
    # Marking a card does not move its heading off its neighbours' line.
    tops = page.locator(".help-phases h3").evaluate_all(
        "all => all.map(h => Math.round(h.getBoundingClientRect().top * 2) / 2)"
    )
    assert len(tops) == 3 and len(set(tops)) == 1
    has_text(page.locator("[data-help-phase]"), "Stewardship 2055 is under way.")
    page.goto(component_origin + STAFF)
    assert page.get_by_text("You are here").count() == 0
    has_text(page.locator("[data-help-phase]"), "Stewardship 2055 has not started.")


@pytest.mark.parametrize("width", [320, 1366])
def test_help_is_in_the_sidebars_foot(page, component_origin, width):
    """Below the menu's groups and above Sign out, marked on the help pages."""
    page.set_viewport_size({"width": width, "height": 900})
    page.goto(component_origin + TOPIC)
    sidebar = page.locator("#sidebar")
    if width < 960:
        page.get_by_role("button", name="Menu").click()
    link = sidebar.get_by_role("navigation", name="Help").get_by_role(
        "link", name="Help", exact=True
    )
    visible(link)
    assert link.get_attribute("aria-current") == "true"
    # A page below Help marks it, as a group's entry is marked.
    menu = sidebar.get_by_role("navigation", name="Administration")
    plain = menu.get_by_role("link", name="Home", exact=True)
    background = "e => getComputedStyle(e).backgroundColor"
    page.mouse.move(0, 0)
    assert link.evaluate(background) != plain.evaluate(background)
    assert link.bounding_box()["height"] >= 24
    out = sidebar.get_by_role("button", name="Sign out")
    assert menu.bounding_box()["y"] < link.bounding_box()["y"]
    assert link.bounding_box()["y"] < out.bounding_box()["y"]
    link.click()
    page.wait_for_url("**/admin/help/")
    if width < 960:
        page.get_by_role("button", name="Menu").click()
    current = sidebar.locator("[aria-current=page]")
    assert current.all_inner_texts() == ["Help"]


def test_every_step_opens_its_section(page, component_origin):
    """Each guide step leads to a heading that its topic's page has."""
    page.goto(component_origin + PAGE)
    steps = page.locator(
        ":is(.help-phase, .help-roles .panel) > ol > [data-help-item] > a"
    ).evaluate_all("links => links.map(link => link.getAttribute('href'))")
    assert len(steps) > 10
    for address in steps:
        page.goto(component_origin + address)
        anchor = address.partition("#")[2]
        assert page.locator(f"h2#{anchor}").count() == 1, address


@pytest.mark.parametrize("path", [PAGE, LEADER, TOPIC])
def test_links_meet_the_target_size(page, component_origin, path):
    """Links in lists are at least 24 px high at 320 px (WCAG 2.5.8)."""
    page.set_viewport_size({"width": 320, "height": 900})
    page.goto(component_origin + path)
    links = page.locator(
        ":is(#help-results :is(li, p, h2, h3), .help-parts li, .help-linked li) > a"
    )
    small = links.evaluate_all(
        "links => links.filter(a => a.getBoundingClientRect().height < 23.5)"
        ".map(a => a.textContent)"
    )
    assert links.count() > 0 and small == []


def test_the_line_of_links_reaches_each_part_and_ends_a_search(page, component_origin):
    """Each link opens its part on the page, even one the search hid."""
    page.goto(component_origin + PAGE)
    line = page.get_by_role("navigation", name="Parts of help")
    names = line.get_by_role("link").all_text_contents()
    assert names == ["Getting started", "By role", "Questions", "Page help", "Glossary"]
    field = page.get_by_role("searchbox", name="Search help")
    field.fill("organizations")
    hidden(page.locator("#help-roles"))
    line.get_by_role("link", name="By role").click()
    page.wait_for_url("**/admin/help/#help-roles")
    visible(page.locator("#help-roles"))
    assert field.input_value() == ""
    # A link to a part that is shown leaves the search alone.
    field.fill("glossary")
    line.get_by_role("link", name="Glossary").click()
    page.wait_for_url("**/admin/help/#help-glossary")
    assert field.input_value() == "glossary"


@pytest.mark.parametrize("width", [320, 1366])
def test_an_ask_it_callout_is_the_notice_with_its_icon(page, component_origin, width):
    """Its border is the same on every side; the icon is beside the text,
    with the title right above its first line (#3428)."""
    page.set_viewport_size({"width": width, "height": 900})
    page.goto(component_origin + TOPIC)
    callout = page.get_by_role("note").filter(has_text="Ask IT")
    visible(callout)
    check_borders(callout)
    assert step_above(callout) == "16px"
    icon = callout.locator(".icon").bounding_box()
    title = callout.locator(".notice-title").bounding_box()
    text = callout.locator(".notice-title + p").bounding_box()
    assert icon["x"] + icon["width"] < title["x"] == text["x"]
    assert abs(title["y"] + title["height"] - text["y"]) < 1
    assert callout.evaluate("notice => notice.scrollWidth <= notice.clientWidth")


def test_a_topics_page_ends_with_the_topics_that_link_to_it(page, component_origin):
    """Linked from, under the help centre's parts, after the topic; each
    link opens its topic."""
    page.goto(component_origin + rendering.topic_url("for-ministry-leaders"))
    linked = page.get_by_role("region", name="Linked from")
    visible(linked)
    body = page.locator(".help-body").bounding_box()
    assert linked.bounding_box()["y"] > body["y"] + body["height"]
    assert linked.get_by_role("heading", level=3).all_text_contents() == [
        "Getting started",
        "By role",
        "Page help",
    ]
    linked.get_by_role("link", name="How Stewardship works").click()
    page.wait_for_url("**/admin/help/getting-started/")
