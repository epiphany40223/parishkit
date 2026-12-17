"""The HTML content editor's sheet, refusals and whole-text actions (#3268).

In real browsers, on the real editor template: the writing area has the
width, type and colours of the email or page it becomes, white in dark mode;
nothing a reader types in moves (UI-R-011); a refusal names the mistake and
its link leads to it (UI-R-015); Must include follows the text; the plain
text and the HTML source are folded, each saying its state; Reset to the
default text asks first only while something was typed; and Delete this email
or Remove this page's text opens its own review, or says why it can't.
"""

import re

import pytest

from .content_catalog_components import CATALOG
from .editor_tool_helpers import EMAIL, PATH, editor_html, open_editor
from .report_email_editor_components import NEW
from .test_components import axe_violations
from .waits import has_attribute, has_count, hidden, visible

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)

WHOLE = {
    "removable": True,
    "default_url": PATH + "?start=default",
    "saved": True,
    "catalog_url": CATALOG,
}
WRONG = EMAIL.replace("head_salutation", "famly_name").replace(
    "<strong>{{ family_code }}</strong>", "soon"
)


def posted(html, **changes):
    """An editor's posted fields."""
    return {
        "base_digest": "a" * 64,
        "subject": "Please answer",
        "html": html,
        "text": "",
        "generate_text": "on",
    } | changes


def top(page, selector):
    """Where an element's top edge is on the page, in whole pixels."""
    return page.evaluate(
        "(name) => Math.round(document.querySelector(name)"
        ".getBoundingClientRect().top + window.scrollY)",
        selector,
    )


SHEET = """(pane) => {
  const style = getComputedStyle(pane);
  const inner = pane.clientWidth - parseFloat(style.paddingLeft)
    - parseFloat(style.paddingRight);
  const button = pane.querySelector('[data-editor-button] a');
  return {
    text: Math.round(inner), font: style.fontFamily.split(',')[0],
    size: style.fontSize, background: style.backgroundColor, ink: style.color,
    button: button && getComputedStyle(button).backgroundColor,
  };
}"""


@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_the_sheet_looks_like_what_is_written(page, component_origin, scheme):
    """An email's text is 534 px wide in the email's own type with its green
    button, a page's as wide as the Family form's, one shown before sign-in
    as wide as its card; each is white in dark mode too."""
    page.emulate_media(color_scheme=scheme)
    editor = open_editor(page, component_origin, EMAIL)
    assert editor.pane.evaluate(SHEET) == {
        "text": 534,
        "font": "Arial",
        "size": "16px",
        "background": "rgb(255, 255, 255)",
        "ink": "rgb(27, 42, 49)",
        "button": "rgb(17, 94, 86)",
    }
    for slot, width in (("welcome", 640), ("pre_start", 398)):
        editor = open_editor(page, component_origin, EMAIL, kind="page", slot=slot)
        sheet = editor.pane.evaluate(SHEET)
        assert sheet["button"] == "rgb(17, 94, 86)"
        assert (sheet["text"], sheet["size"]) == (width, "17px"), slot
        assert sheet["background"] == "rgb(255, 255, 255)"


def test_an_introduction_has_the_report_email_s_sheet_and_placeholders(
    page, component_origin
):
    """The same editor in a report email: wider, no green button, and only
    the parish's and the campaign's placeholders."""
    page.set_viewport_size({"width": 1366, "height": 900})
    page.goto(component_origin + NEW)
    pane = page.locator("[data-content-editor]")
    pane.click()
    page.keyboard.type("Good morning")
    page.keyboard.press("ControlOrMeta+a")
    page.get_by_role("button", name="Bold", exact=True).click()
    source = page.locator("textarea[name=html]")
    assert source.input_value() == "<p><strong>Good morning</strong></p>"
    assert pane.evaluate(SHEET)["text"] > 600
    # A report email sends a bold link as it is, so it has no Button tool.
    has_count(page.get_by_role("button", name="Button", exact=True), 0)
    page.get_by_role("button", name="Placeholder", exact=True).click()
    words = page.get_by_role("menu", name="Insert a placeholder").inner_text()
    assert "Campaign name" in words and "Family" not in words
    assert page.locator("[data-editor-need]").count() == 0


@pytest.mark.parametrize("width", [320, 390, 1024, 1366])
@pytest.mark.parametrize(
    "state", ["email", "page", "refused", "unavailable", "placeholders"]
)
def test_every_state_fits_and_passes_axe(
    page, component_origin, axe_source, width, state
):
    """UI-A-002, and no sideways scroll at any width, with the folds open and
    with the Placeholder list open, in light and dark."""
    options = {
        "email": {},
        "page": {"kind": "page", "slot": "welcome"},
        "refused": {"data": posted(WRONG)},
        "unavailable": {"remove_unavailable": "Scheduled mail still sends it."},
        "placeholders": {},
    }[state]
    for scheme in ("light", "dark"):
        page.emulate_media(color_scheme=scheme, reduced_motion="reduce")
        editor = open_editor(
            page, component_origin, EMAIL, width=width, **WHOLE | options
        )
        if state == "placeholders":
            editor.press("Placeholder")
            visible(page.get_by_role("menu", name="Insert a placeholder"))
        else:
            for fold in page.locator("details.editor-fold").all():
                if fold.get_attribute("open") is None:
                    fold.locator("summary").click()
        assert page.evaluate(
            "() => document.documentElement.scrollWidth <= window.innerWidth"
        )
        assert axe_violations(page, axe_source) == []
        assert editor.failures == []


@pytest.mark.parametrize("width", [390, 1280])
def test_nothing_typed_in_moves(page, component_origin, width):
    """Typing in the text, a tool's reason, a missing code, an edit of the
    HTML source with markup removed and unticking the plain-text box leave
    what is being used where it was (UI-R-011)."""
    editor = open_editor(page, component_origin, EMAIL, width=width, **WHOLE)
    folds = ["[data-plain-text]", "[data-html-source]"]
    before = [top(page, name) for name in folds]
    editor.caret("your ren")
    visible(editor.status.get_by_text("green button"))
    assert [top(page, name) for name in folds] == before
    editor.select("{{ family_code }}")
    page.keyboard.press("Backspace")
    has_attribute(page.locator('[data-editor-need="family_code"]'), "data-missing", "")
    assert [top(page, name) for name in folds] == before
    for name in folds:
        page.locator(f"{name} > summary").click()
    box = page.get_by_label("Make the plain text from the email text")
    place = top(page, "input[name=generate_text]")
    box.uncheck()
    assert "Written by hand" in page.locator("[data-plain-text] > summary").inner_text()
    assert top(page, "input[name=generate_text]") == place
    # The text above grows when the source's copy of it comes back; the box
    # being typed in stays where the reader sees it.
    source = page.locator('textarea[name="html"]')
    source.focus()
    source.evaluate("(node) => node.setSelectionRange(1e6, 1e6)")
    seen = round(source.bounding_box()["y"])
    page.keyboard.type("<p onclick='x'>New</p><p>Newer</p>")
    assert round(source.bounding_box()["y"]) == seen
    has_attribute(page.locator("[data-visual-content]"), "aria-busy", "false")
    status = page.locator("[data-source-status]")
    assert "onclick attribute" in status.inner_text()
    assert "Newer" in editor.pane.inner_text()
    page.wait_for_timeout(200)
    assert abs(source.bounding_box()["y"] - seen) <= 1


def test_the_html_box_stays_still_at_the_top_of_the_page(page, component_origin):
    """The page scrolls by what the text above grew. Where it was not scrolled
    before, no browser's own scroll anchoring would do that."""
    open_editor(page, component_origin, EMAIL, **WHOLE)
    page.locator("[data-html-source] > summary").click()
    source = page.locator('textarea[name="html"]')
    source.evaluate("(node) => { node.focus({preventScroll: true}); }")
    page.evaluate("() => window.scrollTo(0, 0)")
    seen = source.bounding_box()["y"]
    tall = page.locator("[data-content-editor]").bounding_box()["height"]
    page.keyboard.insert_text("<p>New</p><p>Newer</p><p>Newest</p>")
    has_attribute(page.locator("[data-visual-content]"), "aria-busy", "false")
    grown = page.locator("[data-content-editor]").bounding_box()["height"] - tall
    assert grown > 50 and round(page.evaluate("() => window.scrollY")) == round(grown)
    assert abs(source.bounding_box()["y"] - seen) <= 1


def test_must_include_follows_the_text(page, component_origin):
    """Each thing an invitation needs says whether it is there, in words and
    a mark, as the text loses it and gets it back."""
    from playwright.sync_api import expect

    editor = open_editor(page, component_origin, EMAIL)
    link = page.locator('[data-editor-need="family_url"]')
    code = page.locator('[data-editor-need="family_code"]')

    def says(need, words):
        """What a need shows now."""
        expect(need).to_have_js_property("innerText", words)

    says(link, "Family's link")
    says(code, "Family's code")
    editor.select("Begin your renewal", "Your code:")
    page.keyboard.press("Backspace")
    says(link, "Family's link (missing)")
    editor.press("Undo")
    says(link, "Family's link")
    editor.select("{{ family_code }}")
    page.keyboard.press("Backspace")
    says(code, "Family's code (missing)")
    editor.press("Placeholder")
    page.get_by_role("menuitem", name="Family's code").click()
    says(code, "Family's code")
    assert "content-editor-needs" in editor.pane.get_attribute("aria-describedby")
    # A page or a confirmation email needs nothing, so it has no line.
    open_editor(page, component_origin, "<p>Hi</p>", slot="confirmation")
    assert page.locator("[data-editor-need]").count() == 0


def test_a_refusal_s_link_leads_to_the_mistake(page, component_origin):
    """The summary names each mistake; its link chooses the wrong placeholder
    in the text, or for something missing puts the caret in it, and the next
    edit clears the refusal (UI-R-015)."""
    from playwright.sync_api import expect

    editor = open_editor(page, component_origin, EMAIL, data=posted(WRONG))
    links = page.locator("[data-error-summary] a")
    assert links.all_inner_texts() == [
        "Email text: {{ famly_name }}, after “Dear”, isn't a placeholder. "
        "Did you mean {{ family_name }}?",
        "Email text: This text needs the Family's code ({{ family_code }}). Add it "
        "where the Family should see it.",
    ]
    links.nth(1).click()
    expect(editor.pane).to_be_focused()
    assert editor.selected() == ""
    links.first.focus()
    page.keyboard.press("Enter")
    expect(editor.pane).to_be_focused()
    assert editor.selected() == "{{ famly_name }}"
    has_attribute(editor.pane, "aria-invalid", "true")
    visible(page.locator("#visual-content-error"))
    editor.type("friends")
    assert "<p>Dear friends:</p>" in editor.source()
    hidden(page.locator("#visual-content-error"))
    assert page.locator("[data-error-summary]").count() == 0
    assert editor.pane.get_attribute("aria-invalid") is None
    assert editor.failures == []


def test_a_wrong_link_address_is_found_by_its_words(page, component_origin):
    """A mistake in a link's address has no words of its own in the text, so
    the link is chosen."""
    html = EMAIL.replace("{{ family_url }}", "{{ famly_url }}")
    editor = open_editor(page, component_origin, EMAIL, data=posted(html))
    page.locator("[data-error-summary] a").first.click()
    assert editor.selected() == "Begin your renewal"


def test_a_plain_text_refusal_opens_its_fold(page, component_origin):
    """Hand-written plain text that lacks the link: its fold is open, with the
    reason at the box, and the summary's link leads there."""
    from playwright.sync_api import expect

    data = posted(EMAIL, text="Code: {{ family_code }}")
    del data["generate_text"]
    open_editor(page, component_origin, EMAIL, data=data)
    text = page.locator('textarea[name="text"]')
    visible(text)
    page.locator("[data-plain-text] > summary").click()
    hidden(text)
    page.locator("[data-error-summary] a").click()
    expect(text).to_be_focused()


def test_the_subject_s_hint_names_its_wrong_placeholder(page, component_origin):
    """The live check says which one, not only that one is wrong."""
    from playwright.sync_api import expect

    open_editor(page, component_origin, EMAIL)
    subject = page.get_by_label("Email subject")
    subject.fill("For {{ famly_name }}")
    subject.blur()
    expect(page.locator("#content-complete-hint")).to_have_text(
        "{{ famly_name }} isn't a placeholder. Check its spelling, or remove it."
    )


def test_reset_asks_only_while_something_was_typed(page, component_origin):
    """Reset to the default text leaves at once from an unchanged text; after
    typing it asks, keeping what was typed unless Replace is chosen."""
    from playwright.sync_api import expect

    editor = open_editor(page, component_origin, EMAIL, **WHOLE)
    page.route(
        "**" + PATH + "?start=default",
        lambda route: route.fulfill(
            content_type="text/html", body=editor_html("<p>Default</p>")
        ),
    )
    reset = page.get_by_role("link", name="Reset to the default text")
    dialog = page.locator("dialog#content-reset")
    editor.caret("soon")
    editor.type("er")
    reset.click()
    visible(dialog)
    expect(dialog.get_by_role("button", name="Keep what I typed")).to_be_focused()
    dialog.get_by_role("button", name="Keep what I typed").click()
    hidden(dialog)
    expect(reset).to_be_focused()
    assert "sooner" in editor.source() and "start" not in page.url
    reset.click()
    dialog.get_by_role("button", name="Replace").click()
    page.wait_for_url("**?start=default")
    # Nothing typed: no question.
    editor = open_editor(page, component_origin, EMAIL, **WHOLE)
    editor.caret("soon")
    editor.type("x")
    page.keyboard.press("Backspace")
    reset.click()
    page.wait_for_url("**?start=default")


@pytest.mark.parametrize(
    ("options", "label", "accept"),
    [
        ({}, "Delete this email", "Delete"),
        ({"kind": "page", "slot": "welcome"}, "Remove this page's text", "Remove"),
    ],
)
def test_the_whole_text_is_removed_after_its_own_review(
    page, component_origin, options, label, accept
):
    """The button posts only the removal, never what was typed, and its review
    opens in a dialog of its own, whose button says what it does."""
    posts = []
    review = (
        '<div data-review-answer data-review-done="Done."'
        f' data-review-accept="{accept}">'
        '<p>What goes.</p><input type="hidden" name="preview" value="signed"'
        " data-review-preview></div>"
    )
    editor = open_editor(page, component_origin, EMAIL, **WHOLE | options)

    def answer(route):
        """Keep what is posted and answer with a review."""
        if route.request.method != "POST":
            route.fallback()
            return
        posts.append(route.request.post_data)
        route.fulfill(content_type="text/html", body=review)

    page.route(component_origin + PATH, answer)
    editor.caret("soon")
    editor.type("er")
    page.get_by_role("button", name=label).click()
    dialog = page.locator("dialog#content-remove")
    visible(dialog)
    assert f"{label}?" in dialog.locator("h2").inner_text()
    visible(dialog.get_by_role("button", name=accept))
    names = {pair.split("=")[0] for pair in posts[0].split("&")}
    assert names == {"csrfmiddlewaretoken", "action", "base_digest", "clear"}
    dialog.get_by_role("button", name="Cancel").click()
    hidden(dialog)
    assert "sooner" in editor.source()
    assert re.search(r"action=preview", posts[0])


def test_an_unavailable_removal_says_why_beside_it(page, component_origin):
    """UI-R-013: the button stays, focusable, with its reason."""
    reason = "Scheduled mail still sends this email (Reminder 1)."
    open_editor(page, component_origin, EMAIL, **WHOLE | {"remove_unavailable": reason})
    button = page.get_by_role("button", name="Delete this email")
    has_attribute(button, "aria-disabled", "true")
    has_attribute(button, "aria-describedby", "content-remove-reason")
    visible(page.get_by_text(reason))
    button.click(force=True)
    assert page.locator("dialog[open]").count() == 0
