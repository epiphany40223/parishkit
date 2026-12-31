"""After the browser's Back a page holds what it shows (UI-R-027, #4468).

Something is typed, chosen or ticked on a real component page, another page is
opened without saving, and Back is pressed. The form then starts from what is
saved: its fields, what the scripts made of them, and what it would send agree.
``../test_back_forms.py`` checks that every posting form has the mark.

Firefox puts nothing back on the site's own pages, which are sent with
``no-store``. The component pages are not, so here it needs the mark as well.
"""

import pytest

from .campaign_settings_components import LIVE
from .followup_components import REQUEST, REQUESTS
from .hosted_file_components import BULK
from .report_email_editor_components import EDIT as REPORT
from .schedule_list_components import EDIT as SCHEDULE
from .test_content_editor import caret_to_end
from .test_live_end_date import answer_checks
from .test_ministry_followup import icon_named
from .user_components import LEADERS_TAB, LIST
from .waits import available, eventually, greyed, has_count, has_text, has_value

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)

EDITOR = "/content-settings"
# Chromium puts values back between ``load`` and ``pageshow``, so a test that
# looks at ``load`` sees too little: wait for the task after ``pageshow``.
SETTLED = """addEventListener("pageshow", () => setTimeout(() => {
    document.documentElement.dataset.shown = "yes"; }));"""
# Whether every field of the form that holds the selector is as it was drawn.
AS_DRAWN = """(field) => [...field.form.elements].filter((e) => {
    const unseen = ["submit", "button", "hidden", "fieldset", "file"];
    if (unseen.includes(e.type)) return false;
    if (["checkbox", "radio"].includes(e.type)) return e.checked !== e.defaultChecked;
    if (e instanceof HTMLSelectElement) {
      const drawn = [...e.options].filter((o) => o.defaultSelected);
      const now = [...e.selectedOptions];
      return drawn.length > 0 && (now.length !== drawn.length
        || now.some((o) => !o.defaultSelected));
    }
    return e.value !== e.defaultValue;
}).map((e) => e.name)"""


def opened(page, address):
    """Open ``address``; each load of a page says when it is shown."""
    page.add_init_script(SETTLED)
    page.goto(address)


def away_and_back(page, origin, again=str):
    """Open another page and press Back. ``again`` changes the page's HTML as
    the server draws it the second time."""
    address = page.url
    page.goto(origin + "/ministries")

    def draw(route):
        """The same page, changed meanwhile."""
        served = route.fetch()
        route.fulfill(response=served, body=again(served.text()))

    page.route(address, draw)
    page.go_back()
    page.wait_for_url(address)
    eventually(page, "document.documentElement.dataset.shown", "yes")


def test_the_editor_holds_the_text_it_shows(page, component_origin):
    """Typing that wasn't saved is gone from the writing area and from the
    source that Preview changes takes."""
    opened(page, component_origin + EDITOR)
    editor = page.locator("[data-content-editor]")
    source = page.locator('textarea[name="html"]')
    saved = source.input_value()
    caret_to_end(page)
    page.keyboard.type(" and friends")
    assert "and friends" in source.input_value()
    away_and_back(page, component_origin)
    has_text(editor, "Hello Sample Family")
    has_value(source, saved)
    assert source.evaluate(AS_DRAWN) == []


def test_back_never_puts_an_older_text_over_a_newer_one(page, component_origin):
    """The text was saved again meanwhile: the editor shows and holds that."""
    opened(page, component_origin + EDITOR)
    caret_to_end(page)
    page.keyboard.type(" and friends")
    away_and_back(
        page,
        component_origin,
        lambda html: html.replace("Hello Sample Family", "Hello newer Family"),
    )
    has_text(page.locator("[data-content-editor]"), "Hello newer Family")
    held = page.locator('textarea[name="html"]').input_value()
    assert "newer" in held and "friends" not in held


def test_an_emails_plain_text_box_agrees_with_its_tick(page, component_origin):
    """Its own plain text goes with the rest: the box is ticked again, and the
    text is the one made from the email, to be read only."""
    made = "Hello Sample Family"
    page.route(
        "**/admin/content/plain-text", lambda route: route.fulfill(json={"text": made})
    )
    opened(page, component_origin + EDITOR)
    page.locator("[data-plain-text] > summary").click()
    box = page.locator('input[name="generate_text"]')
    text = page.locator('textarea[name="text"]')
    has_value(text, made)
    box.uncheck()
    text.fill("My own words")
    away_and_back(page, component_origin)
    has_value(text, made)
    assert box.is_checked() and not text.is_editable()


def test_a_ministry_chosen_in_edit_is_not_offered_after_back(page, component_origin):
    """Nor when the same dialog is opened again: each Edit starts empty."""
    page.set_viewport_size({"width": 1280, "height": 900})
    opened(page, component_origin + REQUESTS)

    def edit():
        """Open the request's Edit; its choice and its Save."""
        icon_named(page, REQUEST, "Edit").click()
        dialog = page.locator("dialog[open]")
        return (
            dialog.get_by_label("Reviewer's value: the Ministry meant"),
            dialog.get_by_role("button", name="Save"),
            dialog.get_by_role("button", name="Cancel"),
        )

    choice, save, cancel = edit()
    choice.select_option("12")
    available(save)
    cancel.click()
    has_count(page.locator("dialog[open]"), 0)
    choice, save, cancel = edit()
    has_value(choice, "")
    greyed(save)
    choice.select_option("12")
    # Read before the dialog opens, which would empty it by itself.
    field = page.locator("#" + choice.get_attribute("id"))
    cancel.click()
    has_value(field, "12")
    away_and_back(page, component_origin)
    has_value(field, "")


def with_a_new_first_row(html):
    """``html`` with one more row before the first that can be ticked."""
    at = html.index("data-select-row")
    start, end = html.rindex("<tr", 0, at), html.index("</tr>", at) + len("</tr>")
    row = html[start:end].replace(' value="', ' value="new-')
    return html[:start] + row + html[start:]


@pytest.mark.parametrize(
    "path",
    [LIST + LEADERS_TAB, BULK, REPORT, REQUESTS],
    ids=["leaders", "files", "sends", "review"],
)
def test_a_tick_never_lands_on_another_row(page, component_origin, path):
    """The first row is ticked, and a new one stands in its place meanwhile."""
    page.set_viewport_size({"width": 1280, "height": 900})
    opened(page, component_origin + path)
    boxes = page.locator("input[data-select-row]")
    rows = boxes.count()
    boxes.first.check()
    away_and_back(page, component_origin, with_a_new_first_row)
    has_count(boxes, rows + 1)
    has_count(page.locator("input[data-select-row]:checked"), 0)


def test_the_count_under_the_ministries_is_the_lists(page, component_origin):
    """Campaign settings: one Ministry taken out and not saved."""
    answer_checks(page, component_origin)
    opened(page, component_origin + LIVE)
    ministries = page.get_by_label("Included Ministries")
    count = ministries.locator("xpath=following-sibling::p[@aria-live]")
    ministries.select_option(["4"])
    has_text(count, "1 of 2 selected")
    away_and_back(page, component_origin)
    has_text(count, "2 of 2 selected")
    assert ministries.evaluate("(list) => list.selectedOptions.length") == 2


def test_a_scheduled_emails_form_starts_again_whole(page, component_origin):
    """Not its tick alone, without the subject typed under it."""
    opened(page, component_origin + SCHEDULE)
    tick = page.locator('input[name="edit_email"]')
    tick.check()
    subject = page.locator('#schedule-entry-form [name="subject"]')
    subject.fill("My own subject")
    away_and_back(page, component_origin)
    assert not tick.is_checked()
    assert subject.input_value() != "My own subject"


def test_every_field_of_parish_settings_starts_again(page, component_origin):
    """The telephone too, which a kind of its own would bring back alone."""
    opened(page, component_origin + "/parish-settings")
    phone = page.locator('#settings-form [name="phone"]')
    name = page.locator('#settings-form [name="name"]')
    saved = [name.input_value(), phone.input_value()]
    name.fill("Another Parish")
    phone.fill("(212) 555-9876")
    away_and_back(page, component_origin)
    has_value(name, saved[0])
    has_value(phone, saved[1])
    assert name.evaluate(AS_DRAWN) == []
