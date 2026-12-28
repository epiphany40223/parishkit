"""Actions wait for their prerequisites, with a hint (#563).

Pause and resume mail: a Preview or Review button stays
unavailable until what the server needs is there (a reason that is not only
spaces, a message type), the hint by the button says what is
missing, and the page offers only the choices the server accepts. Every
check is repeated on pageshow, when a page restored from history gets back
its values without change events.
"""

import pytest

from .waits import hidden, visible

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)

RESTORE = "window.dispatchEvent(new PageTransitionEvent('pageshow', {persisted: true}))"


def restore(locator, script):
    """Change a control without events, as a restore does, then show the page."""
    locator.evaluate(script)
    locator.page.evaluate(RESTORE)


def described_by_hint(button, hint):
    """True when the button names the hint element with aria-describedby."""
    return hint.get_attribute("id") in (button.get_attribute("aria-describedby") or "")


@pytest.mark.parametrize(
    "path,label,button,missing",
    [
        (
            "/delivery-pause",
            "Reason for pausing live delivery",
            "Preview pause",
            "Enter a reason for pausing to preview it.",
        ),
        (
            "/delivery-resume",
            "Reason for resuming live delivery",
            "Preview resume",
            "Enter a reason for resuming to preview it.",
        ),
    ],
)
def test_pause_and_resume_wait_for_a_reason(
    page, component_origin, path, label, button, missing
):
    """A blank or space-only reason keeps Preview unavailable, with a hint."""
    failures = []
    page.on("pageerror", lambda error: failures.append(str(error)))
    page.goto(component_origin + path)
    preview = page.get_by_role("button", name=button)
    reason = page.get_by_label(label, exact=True)
    hint = page.get_by_text(missing)
    # The fixture carries the previous preview's reason.
    assert preview.is_enabled()
    reason.fill("   ")
    assert preview.is_disabled()
    visible(hint)
    assert described_by_hint(preview, hint)
    reason.fill("Sender settings fixed")
    assert preview.is_enabled()
    hidden(hint)
    # A blank reason restored from history holds Preview again.
    restore(reason, "field => { field.value = ''; }")
    assert preview.is_disabled()
    assert not failures


def options(page):
    """The values the Resolution list offers."""
    return (
        page.get_by_label("Resolution", exact=True)
        .locator("option")
        .evaluate_all("options => options.map(option => option.value)")
    )


def test_resolution_before_the_sender_check_offers_cancel(page, component_origin):
    """Before the check only Cancel is offered, for the types it can take."""
    page.goto(component_origin + "/delivery-resolve")
    assert options(page) == ["cancel"]
    visible(page.get_by_text("Releasing held messages becomes available"))
    visible(
        page.get_by_text(
            "These types can't be cancelled yet: Daily Administrator report."
        )
    )
    preview = page.get_by_role("button", name="Preview held-message resolution")
    types = page.get_by_role("group", name="Message types")
    # Daily reports still have uncertain mail: Cancel cannot take them.
    assert types.locator("input[type=checkbox]").evaluate_all(
        "boxes => boxes.map(box => box.name)"
    ) == ["receipt", "weekly_digest"]
    # The fixture carries the previous preview's types.
    weekly = page.get_by_label("Weekly Administrator report", exact=False)
    weekly.uncheck()
    page.get_by_label("Submission receipt", exact=False).uncheck()
    hint = page.get_by_text("Tick at least one message type to preview.")
    visible(hint)
    assert preview.is_disabled()
    assert described_by_hint(preview, hint)
    weekly.check()
    assert preview.is_enabled()
    hidden(hint)
    # A restored unticked box holds Preview again.
    restore(weekly, "box => { box.checked = false; }")
    assert preview.is_disabled()
    visible(hint)
    # A reason of only spaces is not a reason.
    weekly.check()
    page.get_by_label("Reason", exact=True).fill("  ")
    assert preview.is_disabled()
    visible(page.get_by_text("Enter a reason to preview the resolution."))


def test_cancel_hides_types_it_cannot_take(page, component_origin):
    """After the check Release lists every held type; Cancel hides the
    uncertain one, and its tick no longer counts or is sent."""
    page.goto(component_origin + "/delivery-resolve-ready")
    assert options(page) == ["release", "cancel"]
    assert page.get_by_text("Releasing held messages becomes available").count() == 0
    preview = page.get_by_role("button", name="Preview held-message resolution")
    daily = page.get_by_label("Daily Administrator report", exact=False)
    note = page.get_by_text(
        "These types can't be cancelled yet: Daily Administrator report."
    )
    # The fixture carries the previous preview's decision and types.
    decision = page.get_by_label("Resolution", exact=True)
    assert decision.input_value() == "cancel"
    visible(note)
    decision.select_option("release")
    page.get_by_label("Submission receipt", exact=False).uncheck()
    hidden(note)
    daily.check()
    assert preview.is_enabled()
    decision.select_option("cancel")
    hidden(daily)
    visible(note)
    assert preview.is_disabled()
    posted = page.locator("form:has(#resolution-decision)").evaluate(
        "form => Array.from(new FormData(form).keys())"
    )
    assert "daily_digest" not in posted
    page.get_by_label("Submission receipt", exact=False).check()
    assert preview.is_enabled()
    # Release restored from history shows the daily reports again, ticked.
    restore(decision, "select => { select.value = 'release'; }")
    visible(daily)
    assert daily.is_checked()
    hidden(note)


def test_resolution_with_only_stranded_mail_offers_clear(page, component_origin):
    """With only stranded Family mail held, Clear is the only choice."""
    page.goto(component_origin + "/delivery-resolve-stranded")
    assert options(page) == ["clear"]
    assert page.get_by_role("group", name="Message types").count() == 0
    preview = page.get_by_role("button", name="Preview held-message resolution")
    assert preview.is_enabled()


def unavailable(page):
    """The unavailable Preview control and the reason that describes it: the
    family's unavailable button (UI-R-013, #2766), which submits nothing."""
    control = page.get_by_role("button", name="Preview held-message resolution")
    visible(control)
    assert control.get_attribute("aria-disabled") == "true"
    assert control.get_attribute("type") == "button"
    assert page.locator("#resolution-decision").count() == 0
    reason = page.locator("#" + control.get_attribute("aria-describedby"))
    visible(reason)
    return reason.inner_text()


def test_resolution_with_nothing_resolvable_is_unavailable(page, component_origin):
    """Uncertain mail blocks the clear: the reason says how to clear."""
    page.goto(component_origin + "/delivery-resolve-blocked")
    reason = unavailable(page)
    assert "To clear the pause" in reason
    assert "provider and sender check" not in reason


def test_resolution_stuck_before_the_check_names_every_way_forward(
    page, component_origin
):
    """Held types all with uncertain mail, before the check: the reason
    names both the check (to release) and the types to reconcile (to cancel)."""
    page.goto(component_origin + "/delivery-resolve-stuck")
    reason = unavailable(page)
    assert "To release held messages, pass the provider and sender check" in reason
    assert "Daily Administrator report, Weekly Administrator report" in reason


def test_resume_waits_for_a_needed_sender_check(page, component_origin):
    """After sender trouble, Preview resume is unavailable with its reason and
    the test-send link in place (#1288); no reason field is offered yet."""
    page.goto(component_origin + "/delivery-resume-check")
    control = page.get_by_role("button", name="Preview resume")
    visible(control)
    assert control.get_attribute("aria-disabled") == "true"
    assert control.get_attribute("type") == "button"
    assert page.locator('input[value="preview_resume"]').count() == 0
    reason = page.locator("#" + control.get_attribute("aria-describedby"))
    visible(reason)
    assert "Send a test email first" in reason.inner_text()
    assert page.get_by_label("Reason for resuming live delivery").count() == 0
    assert (
        "A sender check is needed" in page.locator("#sender-check-reason").inner_text()
    )


@pytest.mark.parametrize("width", [320, 1280])
def test_resume_waits_for_emails_to_settle(page, component_origin, width):
    """The unavailable Preview resume says what to settle, and links where, without
    a reason field to fill in for nothing or a page that scrolls sideways (#4111)."""
    page.set_viewport_size({"width": width, "height": 800})
    page.goto(component_origin + "/delivery-resume-blocked")
    control = page.get_by_role("button", name="Preview resume")
    visible(control)
    assert control.get_attribute("aria-disabled") == "true"
    assert page.locator('input[value="preview_resume"]').count() == 0
    reason = page.locator("#" + control.get_attribute("aria-describedby"))
    visible(reason)
    assert "2 emails are marked Not sure it arrived." in reason.inner_text()
    link = reason.get_by_role("link", name="Sent mail")
    assert link.get_attribute("href").endswith("?state=needs_review&mode=production")
    assert page.evaluate(
        "document.documentElement.scrollWidth <= document.documentElement.clientWidth"
    )


@pytest.mark.parametrize("width", [320, 1280])
def test_a_release_waits_for_a_change_to_the_email(page, component_origin, width):
    """Release is left out and its reason names the change and the email that holds
    it; once the change is overdue Release is back, with a warning (#4122)."""
    page.set_viewport_size({"width": width, "height": 800})
    page.goto(component_origin + "/delivery-resolve-waits")
    assert options(page) == ["cancel"]
    reason = page.get_by_text("Email sent now would go out without it.")
    visible(reason)
    names = reason.get_by_role("link").all_text_contents()
    # The way back is a link too: a reload would post the form again.
    assert names == ["Open the email", "Change status", "open this page again"]
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.goto(component_origin + "/delivery-resolve-late")
    assert options(page) == ["release", "cancel"]
    visible(page.locator("[data-resume-change]"))


@pytest.mark.parametrize("width", [320, 1280])
def test_resume_names_a_change_that_was_not_applied(page, component_origin, width):
    """Above the form, which stays: two warnings, and no page that scrolls
    sideways (#4122)."""
    page.set_viewport_size({"width": width, "height": 800})
    page.goto(component_origin + "/delivery-resume-lost")
    notice = page.locator("[data-resume-lost]")
    visible(notice.get_by_text("was not applied"))
    visible(page.locator("[data-resume-change]"))
    assert "+00:00" not in notice.locator("time").inner_text()
    field = page.get_by_label("Reason for resuming live delivery")
    visible(field)
    assert notice.bounding_box()["y"] < field.bounding_box()["y"]
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
