"""The setup wizard says what's next and what its button will do (#3806).

ui-conventions "Wizards" rules 1, 3 and 11, as in the campaign wizard
(test_campaign_stepper.py, test_campaign_direct_save.py): the summary names
the next step and offers Leave setup, and a step's one submit button reads
Continue to <next step> until its form holds a change, then Save and
continue, in the same place and at the same size. Each page is drawn from the
real templates.
"""

import pytest

from .test_components import axe_violations
from .test_setup_logo_preview import real_png
from .waits import has_text, same_place, visible

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)

PRIMARY = '.setup-actions [data-nav-slot="next"]'
KEEP = "Continue to Google Workspace connection"
SAVE = "Save and continue"


def says(page, words):
    """The primary shows ``words`` alone, which are also its name."""
    has_text(page.locator(f"{PRIMARY} [data-setup-label] > :not([hidden])"), words)
    visible(page.get_by_role("button", name=words, exact=True))


def box(page, selector):
    """Where ``selector`` is drawn on the page, with its size."""
    return page.locator(selector).evaluate(
        "node => { const box = node.getBoundingClientRect();"
        " return [box.left + scrollX, box.top + scrollY, box.width, box.height]; }"
    )


@pytest.mark.parametrize("width", [320, 1280])
def test_the_label_follows_the_form_and_moves_nothing(
    page, component_origin, axe_source, width
):
    """Typing switches it, undoing the typing switches it back."""
    failures = []
    page.on("pageerror", lambda error: failures.append(str(error)))
    page.set_viewport_size({"width": width, "height": 900})
    page.goto(component_origin + "/setup-testing")
    summary = page.locator(".setup-stepper-summary")
    has_text(
        summary.locator("[data-setup-step-next]"),
        "Next: Google Workspace connection",
    )
    leave = summary.get_by_role("link", name="Leave setup", exact=True)
    assert leave.get_attribute("href") == "/admin/setup"
    says(page, KEEP)
    before = box(page, PRIMARY)
    field = page.get_by_label("Testing recipient")
    drawn = field.input_value()
    field.fill("tests@example.org")
    says(page, SAVE)
    assert same_place(box(page, PRIMARY), before)
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    assert axe_violations(page, axe_source) == []
    field.fill(drawn)
    says(page, KEEP)
    assert same_place(box(page, PRIMARY), before)
    assert failures == []


def test_a_pasted_key_and_a_chosen_logo_are_changes(page, component_origin):
    """The two steps whose form never shows what is saved."""
    page.goto(component_origin + "/setup-credential")
    says(page, KEEP)
    page.locator("[name=candidate]").fill("synthetic-key")
    says(page, SAVE)
    page.goto(component_origin + "/setup-branding")
    says(page, KEEP)
    page.locator("input[name=logo]").set_input_files(real_png())
    says(page, SAVE)


def test_a_value_the_browser_restored_is_a_change(page, component_origin):
    """The browser's Back brings typing back without an input event; the
    label is worked out again on pageshow."""
    page.goto(component_origin + "/setup-testing")
    says(page, KEEP)
    page.get_by_label("Testing recipient").evaluate(
        "field => { field.value = 'tests@example.org'; }"
    )
    page.evaluate(
        "window.dispatchEvent(new PageTransitionEvent('pageshow', {persisted: true}))"
    )
    says(page, SAVE)


def test_a_refused_save_still_has_something_to_save(page, component_origin):
    """What a refused save drew again was typed and never saved."""
    page.goto(component_origin + "/setup-parish-invalid")
    says(page, SAVE)


def test_continue_takes_no_more_room_than_was_kept_for_it(page, component_origin):
    """On a phone Continue to <next step> wraps. The row is as tall before
    the test is accepted, so its coming moves nothing below."""
    page.set_viewport_size({"width": 320, "height": 900})
    heights = []
    for path in ("/setup-mail-test-step", "/setup-mail-test-done"):
        page.goto(component_origin + path)
        heights.append(box(page, ".setup-actions")[3])
    has_text(page.locator(PRIMARY), "Continue to Off-site backups (optional)")
    assert same_place(heights[:1], heights[1:])
