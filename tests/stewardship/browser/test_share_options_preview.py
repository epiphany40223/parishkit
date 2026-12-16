"""What Families will see, on Share options (#2995, share-preview-v1.js).

The panel reads the table's rows as they stand and draws them as the Family
form does. ``family-v1.js`` and its sheet stay the one source of the Family's
words and look: the first test draws the real Family form with the same
options and fails when the two differ. The pages are ``settings_components``'
``SHARE_TABLE`` and the names after it, with made-up options.
"""

import math

import pytest

from parishkit.stewardship.responses.financial_inputs import (
    financial_definition,
    financial_inputs,
    giving_observation,
)
from parishkit.stewardship.responses.financial_presentation import (
    financial_presentation,
)

from ..financial_factory import CAMPAIGN, configuration, cursor
from .keyboard import tab_to_next
from .review_helpers import answer_reviews
from .settings_components import (
    PERIOD,
    SHARE,
    SHARE_EMPTY,
    SHARE_FULL,
    SHARE_REVIEW,
    SHARE_TABLE,
    SHARE_TABLE_LOCKED,
    TABLE,
)
from .stepper_components import DIRECT
from .test_admin_notices import open_page
from .test_components import axe_violations
from .test_family_financial import financial_form
from .test_family_response import prepare, show
from .test_share_options_table import (
    AROUND,
    drag_to,
    position,
    press_handle,
    row_of,
)
from .waits import eventually, focused, has_text, hidden, painted, same_place, visible

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)
SEEN = "[data-share-seen]"
# The panel's lines as a reader meets them: each option, or the note that
# stands in for one.
LINES = """() => [...document.querySelectorAll('[data-share-seen] li')].map((item) =>
  (item.querySelector('.check') || item).textContent.trim())"""
# The look of the parts the two pages share: what a Family's question, row,
# box and details are drawn with, and how far each row's parts stand apart.
LOOK = """(parts) => {
  const style = (node, names) => {
    const all = getComputedStyle(node);
    return Object.fromEntries(names.map((name) => [name, all[name]]));
  };
  const words = ['fontFamily', 'fontSize', 'fontWeight', 'lineHeight', 'color'];
  const box = ['borderTopColor', 'borderTopWidth', 'borderTopStyle', 'backgroundColor',
    'borderTopLeftRadius', 'paddingTop', 'paddingLeft', 'minHeight', 'maxWidth'];
  const part = (name) => document.querySelectorAll(parts[name]);
  const rows = [...part('row')], label = part('details')[0];
  const area = part('area')[0];
  const size = (node) => {
    const at = node.getBoundingClientRect();
    return [Math.round(at.width), Math.round(at.height)];
  };
  const ticks = rows.map((row) => row.querySelector('input'));
  const apart = (one, other) =>
    Math.round(other.getBoundingClientRect().top - one.getBoundingClientRect().bottom);
  return {
    question: style(part('question')[0], [...words, 'marginBottom']),
    rows: rows.map((row) => style(row, [...words, 'alignItems', 'columnGap',
      'paddingTop', 'paddingBottom', 'minHeight'])),
    heights: rows.map((row) => size(row)[1]),
    gaps: rows.slice(1).map((row, index) => apart(rows[index], row)),
    ticks: ticks.map((tick) => [size(tick), style(tick, ['marginTop', 'accentColor']),
      Math.round(tick.getBoundingClientRect().top
        - tick.parentElement.getBoundingClientRect().top)]),
    details: style(label, [...words, 'marginTop', 'marginBottom']),
    area: [size(area)[1], style(area, [...words, ...box]), area.rows],
    below: [apart(rows.at(-1), label), apart(label, area)],
  };
}"""
PANEL = {
    "question": ".share-seen-question",
    "row": ".share-seen .check",
    "details": ".share-seen .label",
    "area": ".share-seen textarea",
}
FAMILY = {
    "question": ".share-group > legend",
    "row": ".share-group > .check",
    "details": ".share-group > div > .label",
    "area": ".share-group textarea",
}


def lines(page):
    """The panel's lines, once the page has drawn the last change."""
    painted(page)
    return page.evaluate(LINES)


def as_read(labels, household="many"):
    """The labels as the Family form is given them, from the server's own
    rendering, for a household of ``one`` or of ``many``."""
    return [option["labels"][household] for option in family(labels)["options"]]


def family(labels):
    """The Family form's Financial section with these options, as presented."""
    values = configuration() | {
        "share_options": [
            {
                "id": f"00000000-0000-4000-8000-{number:012}",
                "label": label,
                "free_text": label == "Other",
            }
            for number, label in enumerate(labels)
        ]
    }
    values["financial"] |= PERIOD["financial"]
    definition = financial_definition(values, campaign_id=CAMPAIGN)
    inputs = financial_inputs(
        definition,
        giving_observation(cursor(definition), definition),
        family_duid=1,
        pledges=[],
        contributions=[],
    )
    return financial_presentation(inputs, None, parish_name="Sample Parish")


LABELS = [label for label, _ in TABLE]


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize(
    ("count", "household"), [(1, "one"), (2, "many")], ids=["one", "many"]
)
def test_the_panel_is_the_family_form_in_words_and_look(
    page, component_origin, scheme, count, household
):
    """The question, each option and the details box read and look as they do
    on the Family form itself, for each household."""
    page.set_viewport_size({"width": 1366, "height": 900})
    page.emulate_media(color_scheme=scheme)
    form = financial_form()
    form["financial"] = family(LABELS)
    form["effective_member_count"] = count
    prepare(page, component_origin, form=form)
    show(page, page.get_by_label("Annual pledge in dollars")).fill("1200")
    page.locator(".share-group .check input").last.check()
    visible(page.locator(FAMILY["area"]))
    question = page.locator(FAMILY["question"]).inner_text()
    rows = page.locator(FAMILY["row"]).all_inner_texts()
    details = page.locator(FAMILY["details"]).all_inner_texts()
    look = page.evaluate(LOOK, FAMILY)
    assert len(rows) == len(TABLE) and len(details) == 1

    problems = open_page(page, component_origin, SHARE_TABLE, width=1366, scheme=scheme)
    if household == "one":
        page.get_by_role("button", name="One", exact=True).click()
    assert page.locator(PANEL["question"]).inner_text() == question
    assert [text.strip() for text in rows] == lines(page)
    assert page.locator(PANEL["details"]).all_inner_texts() == details
    assert page.evaluate(LOOK, PANEL) == look
    assert problems == []


@pytest.mark.parametrize("width", [390, 1366])
def test_it_follows_the_table_before_any_save(page, component_origin, width):
    """Typing, moving, adding, deleting and Undo each change the panel at
    once, in the order the table now has; blank rows and deleted ones are
    left out, and Asks for details opens and closes the box."""
    problems = open_page(page, component_origin, SHARE_TABLE, width=width)
    read = as_read(LABELS)
    assert lines(page) == read
    page.locator("#id_options-3-label").fill("Shares for {{ campaign_year }}")
    read[3] = "Shares for 2055"
    assert lines(page) == read
    row_of(page, 1).locator("[data-share-delete]").click()
    assert lines(page) == [read[0], *read[2:]]
    position(page, 6).select_option(label="1")
    assert lines(page) == [read[6], read[0], *read[2:6]]
    row_of(page, 1).locator("[data-share-delete]").click()
    assert lines(page) == [read[6], *read[:6]]
    page.get_by_role("button", name="Add an option").click()
    assert lines(page) == [read[6], *read[:6]]
    page.locator("#id_options-7-label").fill("A gift card")
    assert lines(page) == [read[6], *read[:6], "A gift card"]
    boxes = page.locator(f"{SEEN} textarea")
    assert boxes.count() == 1
    page.locator("#id_options-7-free_text").check()
    painted(page)
    assert boxes.count() == 2
    has_text(page.locator(PANEL["details"]).last, "Details for A gift card")
    page.locator("#id_options-7-free_text").uncheck()
    painted(page)
    assert boxes.count() == 1
    assert problems == []


def test_it_follows_a_drag(page, component_origin):
    """A row dropped by its handle moves in the panel too."""
    open_page(page, component_origin, SHARE_TABLE, width=1366)
    page.set_viewport_size({"width": 1366, "height": 1300})
    read = as_read(LABELS)
    drag_to(page, press_handle(page, 5), 1, 0.2)
    page.mouse.up()
    assert lines(page) == [read[0], read[5], *read[1:5], read[6]]


@pytest.mark.parametrize("width", [320, 390, 1024, 1366])
def test_the_field_being_edited_never_moves(page, component_origin, width):
    """UI-R-011: the panel stands under everything the person is using. With
    the page scrolled to its end, where a shorter panel would make the browser
    scroll, the option in use, the caret and the window stay put."""
    problems = open_page(page, component_origin, SHARE_TABLE, width=width)
    # Tall enough to hold the last options and the panel, not the page: from
    # the page itself, since the panel's height follows the machine's fonts.
    below = page.evaluate(
        "() => document.documentElement.scrollHeight - scrollY"
        " - document.querySelector('#id_options-5-label').getBoundingClientRect().top"
    )
    page.set_viewport_size({"width": width, "height": math.ceil(below) + 100})
    around = page.evaluate(AROUND)
    place = "field => field.getBoundingClientRect().top"
    end = "scrollTo(0, document.documentElement.scrollHeight)"
    # The panel loses its details box, then an option, then gains them back.
    details = page.locator("#id_options-6-free_text")
    remove = row_of(page, 5).locator("[data-share-delete]")
    for control in (details, remove, remove, details):
        control.focus()
        page.evaluate(end)
        painted(page)
        top, scrolled = control.evaluate(place), page.evaluate("scrollY")
        assert scrolled > 0
        before = len(lines(page)), page.locator(f"{SEEN} textarea").count()
        control.evaluate("control => control.click()")
        after = len(lines(page)), page.locator(f"{SEEN} textarea").count()
        assert before != after
        assert page.evaluate("scrollY") == scrolled
        assert same_place([control.evaluate(place)], [top])
        focused(control)
    label = page.locator("#id_options-6-label")
    label.focus()
    label.evaluate("field => field.setSelectionRange(2, 2)")
    page.evaluate(end)
    top = label.evaluate(place)
    assert top >= 0
    page.keyboard.insert_text("x")
    assert lines(page)[-1] == "Otxher"
    assert label.evaluate("field => field.selectionStart") == 3
    assert same_place([label.evaluate(place)], [top])
    assert same_place(page.evaluate(AROUND), around)
    # Room kept for that goes with the next change made elsewhere.
    page.evaluate("scrollTo(0, 0)")
    details.evaluate("control => control.click()")
    painted(page)
    page.set_viewport_size({"width": width, "height": 600})
    details.evaluate("control => control.click()")
    painted(page)
    assert page.locator(SEEN).evaluate("body => body.style.minHeight") == ""
    assert problems == []


@pytest.mark.parametrize(
    "label",
    [
        "{{",
        "We will use {{ parish_name",
        "{{ stock }} to the parish",
        "{{ pronoun }} and {{ family_code }}",
        "{% now %}",
        "a }} b",
        "x" * 1025,
    ],
)
def test_a_label_not_ready_is_named_not_shown(page, component_origin, label):
    """A refused or unfinished label never shows its braces as a Family's
    words: a note names the option until the label is right. The rest stay."""
    problems = open_page(page, component_origin, SHARE_TABLE, width=1366)
    read = as_read(LABELS)
    note = "Option 3 shows here once its full label is fixed."
    field = page.locator("#id_options-2-label")
    field.fill(label)
    assert lines(page) == [*read[:2], note, *read[3:]]
    text = page.locator(SEEN).inner_text()
    assert "{" not in text and "}" not in text and "%" not in text
    assert page.locator(f"{SEEN} input").count() == len(read) - 1
    # The note's number is the one the row's own menu shows.
    position(page, 2).select_option(label="1")
    assert lines(page)[0] == note.replace("3", "1")
    field.fill("{{pronoun}} will give {cash} at 5%")
    assert lines(page)[0] == "We will give {cash} at 5%"
    assert problems == []


def test_every_key_of_a_placeholder_is_safe(page, component_origin):
    """Typed key by key, a placeholder is at each step a note or its words."""
    problems = open_page(page, component_origin, SHARE_TABLE, width=1366)
    field = page.locator("#id_options-5-label")
    field.fill("")
    assert len(lines(page)) == len(TABLE) - 1
    seen = []
    for key in "For {{ campaign_year }}":
        field.press_sequentially(key)
        seen.append(lines(page)[5])
    assert seen[0] == "F" and seen[-1] == "For 2055"
    assert all("{" not in text for text in seen[:4] + seen[-1:])
    assert {text for text in seen if "fixed" in text} == {
        "Option 6 shows here once its full label is fixed."
    }
    assert not any("{{" in text or "}}" in text for text in seen)
    assert problems == []


def test_a_label_is_text_never_html(page, component_origin):
    """Markup in a label is read as typed, as the Family form shows it."""
    problems = open_page(page, component_origin, SHARE_TABLE, width=1366)
    label = "<img src=x onerror=\"window.ran = 1\"> <b>bold</b> & $& '{{ pronoun }}'"
    page.locator("#id_options-6-label").fill(label)
    expected = label.replace("{{ pronoun }}", "We")
    assert lines(page)[-1] == expected
    has_text(page.locator(PANEL["details"]), f"Details for {expected}")
    assert page.locator(f"{SEEN} :is(img, b)").count() == 0
    assert page.evaluate("window.ran") is None
    assert problems == []


@pytest.mark.parametrize("path", [SHARE_TABLE, SHARE_TABLE_LOCKED])
def test_the_panel_is_for_reading_only(page, component_origin, path):
    """Nothing in it takes focus, a tick or a word, or is posted; a screen
    reader meets a named region with a plain list, and no live region."""
    from playwright.sync_api import expect

    problems = open_page(page, component_origin, path, width=1366)
    posted = "[...new FormData(document.getElementById('settings-form'))].join()"
    before = page.evaluate(posted)
    region = page.get_by_role("region", name="What Families will see")
    expect(region).to_have_count(1)
    assert region.evaluate("region => !region.closest('form')")
    assert region.evaluate(
        "region => !region.closest('[aria-live], [role=status], [role=alert]')"
        " && !region.querySelector('[aria-live], [role=status], [role=alert]')"
    )
    assert region.get_by_role("listitem").count() == len(TABLE)
    for role in ("checkbox", "textbox", "button", "link"):
        assert region.get_by_role(role).count() == 0, role
    # Neither a script's focus, a click nor Tab reaches a box in it.
    assert (
        region.evaluate(
            """(region) => [...region.querySelectorAll('*')].filter((node) => {
          node.focus();
          return document.activeElement === node;
        }).length"""
        )
        == 0
    )
    for box in region.locator("input, textarea").all():
        box.scroll_into_view_if_needed()
        at = box.bounding_box()
        page.mouse.click(at["x"] + 6, at["y"] + 6)
        page.keyboard.type("x")
    assert region.locator("input:checked").count() == 0
    assert region.locator("textarea").input_value() == ""
    page.get_by_role("button", name="Two or more").focus()
    tab_to_next(page)
    assert not region.evaluate("region => region.contains(document.activeElement)")
    assert page.evaluate(posted) == before
    assert problems == []


def test_the_household_choice_changes_only_the_words(page, component_origin):
    """One or Two or more picks the pronoun, keeps focus, moves nothing above
    it and is no change to save."""
    problems = open_page(page, component_origin, SHARE_TABLE, width=1366)
    around = page.evaluate(AROUND)
    one = page.get_by_role("button", name="One", exact=True)
    many = page.get_by_role("button", name="Two or more")
    assert many.get_attribute("aria-pressed") == "true"
    one.focus()
    page.keyboard.press("Enter")
    assert lines(page) == as_read(LABELS, "one") != as_read(LABELS)
    assert one.get_attribute("aria-pressed") == "true"
    assert many.get_attribute("aria-pressed") == "false"
    focused(one)
    assert page.get_by_role("button", name="Save", exact=True).is_disabled()
    assert same_place(page.evaluate(AROUND), around)
    assert problems == []


def test_a_locked_campaign_shows_its_options(page, component_origin):
    """With only the short labels open, the panel still reads the list, for
    either household, and a short label changes nothing in it."""
    problems = open_page(page, component_origin, SHARE_TABLE_LOCKED, width=1366)
    assert lines(page) == as_read(LABELS)
    page.locator("#id_options-0-short_label").fill("Cheque")
    assert lines(page) == as_read(LABELS)
    page.get_by_role("button", name="One", exact=True).click()
    assert lines(page) == as_read(LABELS, "one")
    assert problems == []


def test_an_empty_list_says_there_is_nothing_to_show(page, component_origin):
    """No option, or only deleted ones, says so; the first label replaces it."""
    problems = open_page(page, component_origin, SHARE_EMPTY, width=1366)
    none = page.get_by_text("There are no options to show.")
    visible(none)
    page.get_by_role("button", name="Add an option").click()
    visible(none)
    page.locator("textarea:focus").fill("A gift")
    hidden(none)
    assert lines(page) == ["A gift"]
    page.locator("[data-share-row]:not([hidden]) [data-share-delete]").click()
    visible(none)
    assert problems == []


def test_it_follows_the_list_drawn_after_apply(page, component_origin):
    """Once Apply redraws the form in place, the panel reads the new form: it
    drops what is not in the applied list, follows typing again and keeps the
    chosen household."""
    answer_reviews(page, component_origin, SHARE_REVIEW, address=SHARE)
    problems = open_page(page, component_origin, SHARE, width=1366)
    page.get_by_role("button", name="One", exact=True).click()
    page.locator("#id_options-1-label").fill("Not in the applied list")
    assert "Not in the applied list" in lines(page)
    page.get_by_role("button", name="Save", exact=True).click()
    page.get_by_role("dialog").get_by_role("button", name="Apply").click()
    eventually(page, "document.getElementById('share-outcome').textContent !== ''")
    applied = lines(page)
    assert "Renamed option" in applied and "Not in the applied list" not in applied
    assert any(text.startswith("I will ") for text in applied)
    page.locator("#id_options-1-label").fill("{{ pronoun }} will follow")
    assert lines(page)[1] == "I will follow"
    assert problems == []


def test_it_stands_before_the_wizards_save(page, component_origin):
    """Inside the campaign wizard the panel comes before Save and continue,
    so the question can be read before it is saved."""
    problems = open_page(page, component_origin, DIRECT, width=1366)
    page.locator("#id_options-0-label").fill("{{ pronoun }} will read this first")
    assert lines(page)[0] == "We will read this first"
    assert page.evaluate(
        "() => document.querySelector('[data-share-seen]').getBoundingClientRect()"
        ".bottom <= document.querySelector('#campaign-step-actions')"
        ".getBoundingClientRect().top"
    )
    assert problems == []


def test_a_full_list_still_follows(page, component_origin):
    """At the 100-option limit the panel shows every option in order."""
    problems = open_page(page, component_origin, SHARE_FULL, width=1366)
    assert len(lines(page)) == 100
    position(page, 99).select_option(label="1")
    assert lines(page)[:2] == ["Made-up option 100", "Made-up option 1"]
    assert problems == []


@pytest.mark.parametrize("path", [SHARE_TABLE, SHARE_TABLE_LOCKED])
@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("width", [320, 390, 1024, 1366])
def test_the_panel_passes_axe_and_fits(
    page, component_origin, axe_source, width, scheme, path
):
    """UI-A-002, UI-R-030: with a note and a label that is one very long
    word, the page has no axe violation and does not scroll sideways, and no
    part of the panel passes its edge."""
    problems = open_page(page, component_origin, path, width=width, scheme=scheme)
    if path == SHARE_TABLE:
        page.locator("#id_options-0-label").fill("{{ nothing }}")
        page.locator("#id_options-6-label").fill("W" * 90)
        page.locator("#id_options-6-label").press("Tab")
        page.locator("#id_options-2-free_text").check()
        assert len(lines(page)) == len(TABLE)
    assert axe_violations(page, axe_source) == []
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert page.evaluate(
        """() => {
          const edge = document.querySelector('.share-preview').getBoundingClientRect();
          return [...document.querySelectorAll('.share-preview *')].every((node) =>
            node.getBoundingClientRect().right <= edge.right + 0.5);
        }"""
    )
    assert problems == []
