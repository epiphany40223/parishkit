"""Actual native delivery controls remain usable on narrow screens and keyboards."""

import pytest

from .waits import visible

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)


@pytest.mark.parametrize("width", [320, 1280])
def test_pause_resume_and_resolution_accessibility(
    page, component_origin, axe_source, width
):
    """Check real template semantics and layout, not browser/tool functionality."""
    page.set_viewport_size({"width": width, "height": 900})
    for action, label in (
        ("pause", "Reason for pausing live delivery"),
        ("resume", "Reason for resuming live delivery"),
        # Testing's own words (#531).
        ("testing-pause", "Reason for pausing Testing email"),
        ("testing-resume", "Reason for resuming Testing email"),
        ("resolve", "Reason"),
    ):
        page.goto(component_origin + f"/delivery-{action}")
        if action == "resolve":
            # Release and Cancel need a type too (#563); here only the
            # reason is under test.
            page.get_by_label("Submission receipt", exact=False).check()
        reason = page.get_by_label(label, exact=True)
        reason.fill("")
        form = page.locator("form").filter(has=reason)
        assert not form.evaluate("element => element.checkValidity()")
        reason.focus()
        page.keyboard.type("Review held messages")
        assert form.evaluate("element => element.checkValidity()")
        assert "1,234" in page.locator("main").inner_text()
        assert page.evaluate(
            "document.documentElement.scrollWidth <= window.innerWidth"
        )
        page.evaluate(axe_source)
        assert (
            page.evaluate("""async () => (await axe.run(document, {
            runOnly: {type: 'tag', values: ['wcag2a','wcag2aa','wcag21aa','wcag22aa']}
        })).violations.map(({id,impact}) => ({id,impact}))""")
            == []
        )
    page.get_by_label("Submission receipt", exact=False).check()
    page.get_by_label("Resolution", exact=True).select_option("cancel")
    visible(page.get_by_role("button", name="Confirm held-message resolution"))
    # The preview names the decision and each type in words (#3421).
    preview = page.get_by_role("region", name="Held-message resolution preview")
    text = preview.inner_text()
    assert "Decision: Cancel selected held messages." in text
    assert "Submission receipt, Weekly Administrator report." in text
    assert "weekly_digest" not in text


def test_testing_pause_and_resume_say_testing_and_skip_the_sender_check(
    page, component_origin
):
    """A Testing pause (#531) names Testing email; its Resume needs no sender
    check and releases every held message to the Testing recipient."""
    page.goto(component_origin + "/delivery-testing-pause")
    main = page.locator("main")
    visible(page.get_by_role("heading", name="Current Testing mail"))
    visible(page.get_by_role("button", name="Confirm pause of Testing email"))
    assert "Provider and sender check" not in main.inner_text()
    page.goto(component_origin + "/delivery-testing-resume")
    visible(page.get_by_role("heading", name="Testing email is paused"))
    assert "Provider and sender check" not in main.inner_text()
    assert "No test email is needed before resuming" in main.inner_text()
    preview = page.get_by_role("button", name="Preview resume")
    visible(preview)
    # The available one submits; the unavailable one is a type="button"
    # (#2766, test_conditional_actions.py).
    assert preview.get_attribute("type") == "submit"
    assert (
        "Held Testing emails to release to the Testing recipient: 1,234."
        in main.inner_text()
    )
    visible(page.get_by_role("button", name="Confirm resume of Testing email"))


def test_closed_resolution_previews_with_ordinary_controls(page, component_origin):
    """A closed-campaign decision uses labeled controls and a versioned preview."""
    page.goto(component_origin + "/delivery-resolve")
    page.get_by_label("Weekly Administrator report", exact=False).check()
    page.get_by_label("Resolution", exact=True).select_option("cancel")
    page.get_by_label("Reason", exact=True).fill("Cancel after staff review")
    preview = page.get_by_role("button", name="Preview held-message resolution")
    visible(preview)
    assert preview.get_attribute("type") == "submit"
    assert page.locator('form input[name="preview"]').get_attribute("value")
