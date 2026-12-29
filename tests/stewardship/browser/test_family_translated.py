"""The Family form on a page that the browser translated (#4207).

No real translator runs here: ``translate`` changes the page's words as one does,
and a test calls it again where a browser would translate what has changed.
"""

import pytest

from .test_family_ministry import ministry_form
from .test_family_page_order import opened
from .test_family_response import expect, show

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "webkit"], indirect=True
)

# Google's way puts new elements in place of each text; Safari's and Firefox's
# changes the text itself.
both_ways = pytest.mark.parametrize("way", ["elements", "in-place"])

TRANSLATE = """([words, way]) => {
  const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  const texts = [];
  while (walker.nextNode()) texts.push(walker.currentNode);
  for (const text of texts) {
    if (text.parentElement.closest("script, style, [translate=no]")) continue;
    let shown = text.data;
    for (const [from, to] of Object.entries(words)) shown = shown.replaceAll(from, to);
    if (shown === text.data) continue;
    if (way === "in-place") { text.data = shown; continue; }
    const font = document.createElement("font");
    font.textContent = shown;
    text.replaceWith(font);
  }
}"""


def translate(page, words, way="elements"):
    """Show ``words``' values for its keys, except where the page forbids it."""
    page.evaluate(TRANSLATE, [words, way])


# ----- Searching Ministries -----

NO_MATCH = "No matching ministries."


def open_search(page, origin):
    """The list of Ministries to join, open, and what it shows, in order."""
    form = ministry_form()
    form["ministries"]["options"] += [
        {"id": 10, "name": "Parish Café"},
        {"id": 11, "name": "Food drive"},
        {"id": 12, "name": "St. Joseph's Guild"},
    ]
    errors = opened(page, origin, form)
    show(page, page.locator("#member-3-ministry-details"))
    page.locator("#member-3-ministry-details .ministry-join > summary").click()
    search = page.get_by_label("Search ministries")
    rows = page.get_by_role("group", name="Ministries you can join").locator("> *")

    def found(words):
        """Type ``words`` and return the lines that show then."""
        search.fill(words)
        expect(search).to_be_focused()
        return [
            text.strip()
            for text in rows.evaluate_all(
                "all => all.filter(e => e.checkVisibility()).map(e => e.textContent)"
            )
        ]

    return found, errors


def test_the_search_on_an_english_page(page, component_origin):
    """Each search shows its rows in the form's order; ticks stay throughout."""
    found, errors = open_search(page, component_origin)
    guild = "St. Joseph's Guild"
    everything = ["Food pantry", "Parish Café", "Food drive", guild]
    assert found("") == everything
    page.locator("#ministry-3-join-9").check()
    assert found(" FOOD ") == ["Food pantry", "Food drive"]
    assert found("drive") == ["Food drive"]
    assert found("café") == found("cafe") == ["Parish Café"]
    # An iPhone types the curly apostrophe.
    for mark in ("'", "\u2019", "\u2018"):
        assert found(f"joseph{mark}s") == [guild]
    assert found("zzz") == [NO_MATCH]
    assert found("pantry") == ["Food pantry"]
    expect(page.locator("#ministry-3-join-9")).to_be_checked()
    page.locator("#ministry-3-join-9").uncheck()
    assert found("") == everything
    expect(page.locator("#ministry-3-join-9")).not_to_be_checked()
    expect(page.locator(".ministry-joining")).to_be_hidden()
    assert not errors


@both_ways
def test_the_search_finds_the_words_shown(page, component_origin, way):
    """A Ministry is found in the language shown and in English, also when the
    translation came after the list was drawn, and its tick is kept."""
    found, errors = open_search(page, component_origin)
    assert found("alimentos") == [NO_MATCH]
    drive = "Collecte d\u2019aliments"
    words = {"Food pantry": "Despensa de alimentos", "Food drive": drive}
    translate(page, words, way)
    pantry = [words["Food pantry"]]
    assert found("alimentos") == pantry
    page.locator("#ministry-3-join-9").check()
    assert found("d'aliments") == [drive]
    # No translation runs again here: the words are still those on the screen.
    assert found("DESPÉNSA") == found("pantry") == pantry
    expect(page.locator("#ministry-3-join-9")).to_be_checked()
    assert found("zzz") == [NO_MATCH]
    assert not errors
