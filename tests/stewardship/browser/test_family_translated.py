"""The Family form on a page that the browser translated (#4207).

No real translator runs here: ``translate`` changes the page's words as one does,
and a test calls it again where a browser would translate what has changed.
"""

import pytest

from ..census_factory import address
from .test_family_financial import HEAR, financial_form
from .test_family_ministry import ministry_form
from .test_family_page_order import opened
from .test_family_response import expect, member_field, review, review_answer, show
from .test_family_review_changes import SECTIONS
from .test_member_requests import capture, fill_new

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
    # Without the ticked rows' "for Alex", which stands outside the label.
    group = page.get_by_role("group", name="Ministries you can join")
    rows = group.locator("> :is(label, p)")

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


# ----- Names, addresses, emails and phone numbers -----

# English words that are also names here, and some of the form's own.
WORDS = {
    "Rose": "Rosa",
    "rose": "rosa",
    "Bell": "Campana",
    "bell": "campana",
    "Sunday": "Domingo",
    "Street": "Calle",
    "First name": "Nombre",
    "Household member": "Miembro",
    "Was": "Antes",
    "Edit": "Editar",
}


def fact(page, card, term):
    """The value that a summary card shows for ``term``."""
    return page.locator(
        f"xpath=//*[@id='member-{card}-card']//dt[.='{term}']/following-sibling::dd[1]"
    )


@both_ways
def test_names_and_contact_details_stay_as_written(page, component_origin, way):
    """In headings, on the cards and on Review, while the words around them, and
    the form's own words where there is no value, are translated."""
    form = ministry_form()
    form["family"]["lastName"] = "Bell"
    home = address(line1="12 Bell Street")
    form["household"]["fields"][0].update(value=home, available=True)
    member_field(form, "first_name")["value"] = "Rose"
    member_field(form, "last_name")["value"] = "Bell"
    member_field(form, "email")["value"] = "rose.bell@example.org"
    member_field(form, "home_phone")["value"] = "+15025550100"
    errors = opened(page, component_origin, form)
    title = page.locator("[data-page]:not([hidden]) h1")

    translate(page, WORDS, way)
    expect(page.locator(".family-name")).to_have_text("The Bell Family")
    street = show(page, page.locator("#family-home_address-line1"))
    translate(page, WORDS, way)
    where = "12 Bell Street, Louisville, KY, 40223, United States"
    expect(fact(page, "household", "Home address")).to_have_text(where)
    street.fill("9 Rose Street")

    first = show(page, page.locator("#member-3-first_name"))
    translate(page, WORDS, way)
    expect(title).to_have_text("Rose Bell")
    expect(fact(page, "3", "Email")).to_have_text("rose.bell@example.org")
    # No number is given, so the words there are the form's own.
    expect(fact(page, "3", "Mobile phone")).to_have_text("Not provided")
    expect(fact(page, "3", "Mobile phone").locator("[translate]")).to_have_count(0)
    first.fill("Sunday")
    translate(page, WORDS, way)
    expect(title).to_have_text("Sunday Bell")
    expect(page.locator("[data-step-title]")).to_have_text(": Sunday Bell")

    # A new person's page is called by the form's own words until there is a name.
    added = fill_new(page)
    names = [page.locator(f"#member-{added}-{part}_name") for part in ("first", "last")]
    for name, words, shown in (
        (names[0], "", "Household"),
        (names[1], "", "Miembro 2"),
        (names[0], "Rose", "Rose"),
        (names[1], "Bell", "Rose Bell"),
    ):
        name.fill(words)
        translate(page, WORDS, way)
        expect(title).to_have_text(shown)

    assert review(page)
    translate(page, WORDS, way)
    sections = dict(page.evaluate(SECTIONS))
    assert list(sections)[:3] == ["Family information", "Sunday Bell", "Rose Bell"]
    assert sections["Family information"] == [
        ["Home address", where.replace("12 Bell", "9 Rose"), f"Antes: {where}"]
    ]
    assert sections["Sunday Bell"] == [["Nombre", "Sunday", "Antes: Rose"]]
    assert ["Nombre", "Rose", ""] in sections["Rose Bell"]
    edit = page.locator("[data-review-edit]").nth(1)
    expect(edit).to_have_accessible_name("Editar Sunday Bell")
    page.locator(".review-details > summary").nth(1).click()
    unchanged = page.locator(".review-details").nth(1).locator("dd")
    assert {"Bell", "rose.bell@example.org"} <= set(unchanged.all_text_contents())
    phone = unchanged.filter(has_text="555-0100").locator("[translate=no]")
    expect(phone).to_have_text("+1 (502) 555-0100")
    assert not errors


def test_the_full_year_sentence_is_written_once(page, component_origin):
    """A translated sentence stays while the amount changes: it is not written
    again, in English, for every digit. What is heard is the line as shown."""
    form = financial_form()
    form["today"] = "2055-01-20"
    errors = opened(page, component_origin, form)
    words = {"That is for a full year of payments": "Es para un año completo"}
    pledge = show(page, page.get_by_label("Annual pledge in dollars"))
    pledge.fill("1200")
    page.get_by_label("Pledge frequency").select_option("monthly")
    translate(page, words)
    payment = page.locator("#financial-installment")
    expect(payment).to_contain_text("$100 per month. Es para un año completo")
    payment.evaluate(HEAR)
    pledge.press("End")
    for key, amount in (("0", "$1,000"), ("Backspace", "$100")):
        pledge.press(key)
        expect(payment).to_contain_text(f"{amount} per month. Es para un año")
    assert page.evaluate("window.heard") == ["$1,000 per month.", "$100 per month."]
    pledge.press("Backspace")
    pledge.blur()
    status = page.locator(".financial-conditional [role=status]")
    expect(status).to_contain_text("$10 per month. Es para un año completo")
    assert not errors


# ----- A field filled without an input event -----

# Fill a field as a script does, and send only these events.
FILL = """(field, [value, events]) => {
  field.value = value;
  for (const type of events) field.dispatchEvent(new Event(type, {bubbles: true}));
}"""

# Count what each event redraws or marks in the page.
WATCH = """() => {
  window.redrawn = 0;
  new MutationObserver((changes) => { window.redrawn += changes.length; }).observe(
    document.body,
    {childList: true, characterData: true, attributes: true, subtree: true});
}"""


@pytest.mark.parametrize("events", [["change"], ["input", "change"]], ids="-".join)
def test_a_field_filled_by_a_script_is_sent(page, component_origin, events):
    """Whatever events come, the field's value is marked, reviewed and sent, and
    a change after an input with the same value does nothing more."""
    form = financial_form(census=True)
    home = address(line1="12 Bell Street")
    form["household"]["fields"][0].update(value=home, available=True)
    sent = []
    errors = opened(page, component_origin, form, capture(sent))

    def fill(name, value):
        """Fill the field ``name`` and return its locator."""
        field = show(page, page.locator(f"#{name}"))
        field.evaluate(FILL, [value, events])
        return field

    fill("family-home_address-line1", "9 Rose Street")
    expect(page.locator("#family-home_address-status")).to_contain_text("Updated")
    first = fill("member-3-first_name", "Rose")
    expect(page.locator("#member-3-first_name-status")).to_contain_text("Updated")
    expect(page.locator("[data-page]:not([hidden]) h1")).to_have_text("Rose Sample")
    page.evaluate(WATCH)
    first.dispatch_event("change")
    assert page.evaluate("window.redrawn") == 0
    mobile = fill("member-3-mobile_phone", "5025550142")
    mobile.focus()
    mobile.blur()
    expect(mobile).to_have_value("+1 (502) 555-0142")
    fill("financial-annual_pledge", "1200")
    page.get_by_label("Pledge frequency").select_option("monthly")
    page.get_by_label("I will send a check", exact=True).check()
    assert review(page)
    expect(review_answer(page, "First name")).to_contain_text("Rose")
    page.get_by_role("button", name="Submit to Sample Parish").click()
    expect(page.get_by_role("heading", name="Thank you!", exact=True)).to_be_visible()
    [answers] = sent
    assert answers["family"]["home_address"]["line1"] == "9 Rose Street"
    assert answers["members"]["3"]["first_name"] == "Rose"
    assert answers["members"]["3"]["mobile_phone"] == "+1 (502) 555-0142"
    assert answers["financial"]["annual_pledge"] == "1200"
    assert not errors
