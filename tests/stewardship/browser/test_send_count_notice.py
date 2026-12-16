"""The editors' advice on ``families_responded`` in an invitation (#3261).

An Initial invitation's count is normally 0. Pages and emails' editor and New
and Edit scheduled email say so while the text uses it, below every field it
can be typed in, so none of them moves (UI-R-011), and refuse nothing.
"""

import pytest

from . import schedule_list_components as schedules
from .content_page_components import EDITOR_INITIAL, EDITOR_STALE
from .test_admin_notices import open_page
from .test_components import axe_violations
from .test_content_editor import caret_to_end
from .test_schedule_list import generated_text
from .waits import eventually, hidden, painted, visible

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)
NOTICE = "[data-send-count-notice]"
USED = "Responded: {{ families_responded }}"
EDITOR, SOURCE, TEXT = "[data-content-editor]", "#id_html", "#id_text"
# Where each field sits on the page, then where the first one is drawn on the
# screen: the field being typed in must not move in either sense.
PLACES = """(fields) => {
    const tops = fields.map(
        (name) => document.querySelector(name).getBoundingClientRect().top);
    return [...tops.map((top) => top + window.scrollY), tops[0]];
}"""
# Whether those places are the ones in ``before`` again, within a pixel.
STILL = f"""([fields, before]) => ({PLACES})(fields)
    .every((place, index) => Math.abs(place - before[index]) < 1)"""


def moves_nothing(page, typed_in, others):
    """Type the placeholder's last character in ``typed_in``, then take it
    out: the warning comes and goes and no field moves.

    Only that last character changes the warning, and it wraps no line, so
    nothing but the warning could move a field. The writing area is redrawn a
    moment after any edit of the HTML source, so the places are polled until
    they settle.
    """
    notice, fields = page.locator(NOTICE), [typed_in, *others]
    if typed_in == EDITOR:
        caret_to_end(page)
    else:
        field = page.locator(typed_in)
        field.focus()
        field.evaluate("(node) => node.setSelectionRange(1e6, 1e6)")
    page.keyboard.type(" " + USED[:-1])
    hidden(notice)
    if page.locator("[data-visual-content]").count():
        page.wait_for_timeout(1500)  # Past the source's delayed redraw.
    painted(page)
    before = page.evaluate(PLACES, fields)
    page.keyboard.type(USED[-1])
    visible(notice)
    painted(page)
    eventually(page, STILL, arg=[fields, before], timeout=5000)
    below = notice.bounding_box()["y"]
    for name in fields:
        box = page.locator(name).bounding_box()
        assert below >= box["y"] + box["height"], name
    page.keyboard.press("Backspace")
    hidden(notice)
    painted(page)
    eventually(page, STILL, arg=[fields, before], timeout=5000)


@pytest.mark.parametrize("width", [320, 1366])
def test_the_warning_moves_no_field_of_the_page_editor(page, component_origin, width):
    """Typing in the visual editor, the HTML source or the plain text."""
    generated_text(page)
    for typed_in in (EDITOR, SOURCE, TEXT):
        problems = open_page(page, component_origin, EDITOR_INITIAL, width=width)
        for fold in ("[data-plain-text]", "[data-html-source]"):
            page.locator(f"{fold} > summary").click()
        page.get_by_label("Make the plain text from the email text").uncheck()
        visible(page.locator(SOURCE))
        visible(page.locator(TEXT))
        others = [name for name in (EDITOR, SOURCE, TEXT) if name != typed_in]
        moves_nothing(page, typed_in, others)
        assert problems == []


@pytest.mark.parametrize("width", [320, 1366])
@pytest.mark.parametrize("path", [schedules.NEW, schedules.EDIT_INITIAL])
def test_the_warning_moves_no_field_of_a_scheduled_email(
    page, component_origin, path, width
):
    """New and Edit scheduled email's HTML source and plain text."""
    generated_text(page)
    for typed_in, other in ((SOURCE, TEXT), (TEXT, SOURCE)):
        open_page(page, component_origin, path, width=width)
        if path == schedules.NEW:
            page.get_by_label("Mail type").select_option("initial")
        page.get_by_label("Edit this schedule's email").check()
        visible(page.locator(SOURCE))
        page.get_by_label("Make the plain text from the email text").uncheck()
        visible(page.locator(TEXT))
        moves_nothing(page, typed_in, [other])


def test_edit_warns_for_the_invitation_and_never_for_a_reminder(page, component_origin):
    """Edit's mail type is fixed; its greyed choice still says which it is."""
    generated_text(page)
    notice = page.locator(NOTICE)
    for path, check in ((schedules.EDIT_INITIAL, visible), (schedules.EDIT, hidden)):
        open_page(page, component_origin, path, width=1366)
        page.get_by_label("Edit this schedule's email").check()
        subject = page.locator("#id_subject")
        visible(subject)
        subject.fill(USED)
        painted(page)
        check(notice)


@pytest.mark.parametrize("width,scheme", [(320, "dark"), (1366, "light")])
def test_the_invitations_editor_warns_while_its_text_uses_the_count(
    page, component_origin, axe_source, width, scheme
):
    """Typing it in the visual editor shows the warning, and taking it out
    hides it again; the subject and typed plain text count too."""
    generated_text(page)
    problems = open_page(
        page, component_origin, EDITOR_INITIAL, width=width, scheme=scheme
    )
    notice = page.locator(NOTICE)
    hidden(notice)
    caret_to_end(page)
    page.keyboard.type(" " + USED)
    visible(notice)
    assert "normally 0" in notice.inner_text()
    assert page.evaluate(
        "() => document.documentElement.scrollWidth <= window.innerWidth"
    )
    assert axe_violations(page, axe_source) == []
    # Advice only: Preview changes stays available.
    assert page.get_by_role("button", name="Preview changes").is_enabled()
    for _ in USED:
        page.keyboard.press("Backspace")
    hidden(notice)
    # The subject and typed plain text count too; generated text does not.
    subject, text = page.locator("#id_subject"), page.locator("#id_text")
    subject.fill(USED)
    visible(notice)
    subject.fill("Please respond")
    hidden(notice)
    page.locator("[data-plain-text] > summary").click()
    page.get_by_label("Make the plain text from the email text").uncheck()
    text.fill(USED)
    visible(notice)
    page.get_by_label("Make the plain text from the email text").check()
    hidden(notice)
    assert problems == []


def test_about_this_page_explains_the_count(page, component_origin):
    """The list names it with words that read well for any number."""
    open_page(page, component_origin, EDITOR_INITIAL, width=1366)
    about = page.locator("details[data-about-page]")
    about.locator("summary").click()
    visible(about.get_by_text("Families who have already responded: 212"))
    # An editor that does not offer it says nothing of it and has no warning.
    page.goto(component_origin + EDITOR_STALE)
    assert page.locator("[data-about-page]").get_by_text("responded").count() == 0
    assert page.locator(NOTICE).count() == 0


def test_new_scheduled_email_warns_only_an_invitation(page, component_origin):
    """The schedule's own email warns by the mail type chosen, and follows
    Reset to the default text, whose fill no reader typed."""
    generated_text(page)
    open_page(page, component_origin, schedules.NEW, width=1366)
    kind, notice = page.get_by_label("Mail type"), page.locator(NOTICE)
    kind.select_option("initial")
    page.get_by_label("Edit this schedule's email").check()
    source = page.locator("#id_html")
    visible(source)
    hidden(notice)
    source.fill(f"<p>{USED}</p>")
    visible(notice)
    kind.select_option("reminder")
    hidden(notice)
    kind.select_option("initial")
    visible(notice)
    page.get_by_role("button", name="Reset to the default text").click()
    hidden(notice)
