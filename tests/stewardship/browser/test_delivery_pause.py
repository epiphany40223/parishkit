"""Actual native delivery controls remain usable on narrow screens and keyboards."""

import pytest

from .conftest import NOW
from .test_components import axe_violations
from .test_signed_out_page import pass_time
from .waits import (
    eventually,
    focused,
    has_attribute,
    hidden,
    painted,
    recorded,
    same_place,
    visible,
)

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
    # Drawn afresh: the edits above withdrew the preview (#3782).
    page.goto(component_origin + "/delivery-resolve")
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
    assert page.locator('form input[name="preview"]').get_attribute("value")
    page.get_by_label("Weekly Administrator report", exact=False).check()
    page.get_by_label("Resolution", exact=True).select_option("cancel")
    page.get_by_label("Reason", exact=True).fill("Cancel after staff review")
    preview = page.get_by_role("button", name="Preview held-message resolution")
    visible(preview)
    assert preview.get_attribute("type") == "submit"


def type_reason(page):
    """Add to the reason, as a person correcting it would."""
    page.locator("textarea[name=reason]").press_sequentially("!")


def change_decision(page):
    """Choose Release where Cancel was previewed."""
    page.get_by_label("Resolution", exact=True).select_option("release")


def untick_a_type(page):
    """Take a previewed message type out."""
    page.get_by_label("Submission receipt", exact=False).uncheck()


@pytest.mark.parametrize("width", [320, 1280])
@pytest.mark.parametrize(
    "path,edit,confirm,again",
    [
        (
            "/delivery-pause",
            type_reason,
            "Confirm pause of live delivery",
            "Preview pause",
        ),
        (
            "/delivery-testing-pause",
            type_reason,
            "Confirm pause of Testing email",
            "Preview pause",
        ),
        (
            "/delivery-resume",
            type_reason,
            "Confirm resume of live delivery",
            "Preview resume",
        ),
        (
            "/delivery-resolve-ready",
            type_reason,
            "Confirm held-message resolution",
            "Preview held-message resolution",
        ),
        (
            "/delivery-resolve-ready",
            change_decision,
            "Confirm held-message resolution",
            "Preview held-message resolution",
        ),
        (
            "/delivery-resolve-ready",
            untick_a_type,
            "Confirm held-message resolution",
            "Preview held-message resolution",
        ),
    ],
)
def test_an_edit_after_preview_withdraws_it(
    page, component_origin, width, path, edit, confirm, again
):
    """Confirm would apply what was previewed, not what the form now holds,
    so an edit takes it away and the preview says to preview again (#3782).

    The preview itself stays under the form, and the edited form's own fields
    and Preview button stay where they were (UI-R-011).
    """
    failures = []
    page.on("pageerror", lambda error: failures.append(str(error)))
    page.set_viewport_size({"width": width, "height": 900})
    page.goto(component_origin + path)
    visible(page.get_by_role("button", name=confirm))
    preview = page.locator(".mail-preview")
    reason = page.locator("textarea[name=reason]")

    def places():
        """Where the reason and the preview start, down the document."""
        return [
            node.evaluate("node => node.getBoundingClientRect().top + scrollY")
            for node in (reason, preview)
        ]

    before = places()
    edit(page)
    hidden(page.get_by_role("button", name=confirm))
    visible(preview.get_by_text(f"Choose {again} again."))
    assert page.locator('input[name="preview"]').count() == 0
    # Resolve's list and its note on Cancel follow the decision, and with no
    # type ticked the hint shows under Preview: the form's own doing, above
    # the preview. A corrected reason leaves both where they were.
    if edit is type_reason:
        assert same_place(places(), before)
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    # Preview stays available: only Confirm waits for it.
    if edit is not untick_a_type:
        assert page.get_by_role("button", name=again).is_enabled()
    assert failures == []


def test_a_withdrawn_preview_at_the_foot_moves_nothing(page, component_origin):
    """With the page scrolled to its foot, the preview keeps its height, so
    the form above it stays under the pointer (UI-R-011)."""
    page.set_viewport_size({"width": 1280, "height": 500})
    page.goto(component_origin + "/delivery-pause")
    reason = page.locator("textarea[name=reason]")
    reason.focus()
    page.evaluate("window.scrollTo(0, document.documentElement.scrollHeight)")
    painted(page)
    top = "node => node.getBoundingClientRect().top"
    before = reason.evaluate(top)
    # The event alone: typing may itself scroll the field into view.
    reason.evaluate(
        "node => { node.value += '!';"
        " node.dispatchEvent(new Event('input', {bubbles: true})); }"
    )
    hidden(page.get_by_role("button", name="Confirm pause of live delivery"))
    painted(page)
    assert same_place(reason.evaluate(top), before)


# The words about mail that the page's live regions hold now.
SAID = """() => [...document.querySelectorAll('[role=status]')]
  .map((region) => region.textContent.trim())
  .filter((text) => /^(Mail is|The selected held messages are|No held message is) /
    .test(text))"""


@pytest.mark.parametrize("width", [320, 1366])
@pytest.mark.parametrize(
    "done,mark,words",
    [
        ("pause", "?mail=paused", "Mail is paused."),
        (
            "resume",
            "?mail=resumed",
            "Mail is resumed. Mail queue shows what is still waiting to go out.",
        ),
        (
            "resolve",
            "?mail=resolved",
            "The selected held messages are resolved. Mail is still paused.",
        ),
        (
            "resolve-last",
            "?mail=resolved",
            "No held message is left, and mail is no longer paused.",
        ),
    ],
)
def test_a_confirmed_step_is_said_once(
    page, component_origin, axe_source, width, done, mark, words
):
    """#4422, #4439: the page that opens after the confirmation says what was done, a
    live region says it once, nothing moves and no focus is taken when the
    script runs, and a reload says nothing."""
    path = f"/delivery-after-{done}"
    failures = []
    page.on("pageerror", lambda error: failures.append(str(error)))
    page.set_viewport_size({"width": width, "height": 900})
    notice = page.locator("[data-mail-done]")
    panel = page.locator(".mail-page > .panel").first
    reason = page.locator("textarea[name=reason]")

    def places():
        """Where the notice and the panel below it stand, fonts loaded.

        Not the form: the inventory's local time may wrap at 320 px.
        """
        eventually(page, "document.fonts.status", "loaded")
        return [
            node.evaluate("node => node.getBoundingClientRect().top + scrollY")
            for node in (notice, panel)
        ]

    # Where they stand before the script has run.
    page.route("**/ui-v1.js", lambda route: route.abort())
    page.goto(component_origin + path + mark)
    before = places()
    assert page.evaluate("location.search") == mark
    page.unroute("**/ui-v1.js")

    page.goto(component_origin + path + mark)
    visible(notice)
    assert " ".join(notice.inner_text().split()) == words
    eventually(page, SAID, [words])
    eventually(page, "location.pathname + location.search", path)
    assert same_place(places(), before)
    box = notice.bounding_box()
    assert panel.bounding_box()["y"] - box["y"] - box["height"] >= 8
    # As after any page load: Tab starts at the top, and no role says it twice.
    assert page.evaluate("document.activeElement === document.body")
    assert notice.get_attribute("role") is None
    assert notice.get_by_role("link", name="Mail queue").count() == (done == "resume")
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    assert axe_violations(page, axe_source) == []
    page.reload()
    visible(reason)
    assert notice.count() == 0
    assert failures == []


# Whether all of the element is in the window with nothing drawn over it.
IN_VIEW = """node => {
  const box = node.getBoundingClientRect();
  const over = document.elementFromPoint(box.left + 8, box.top + box.height / 2);
  return box.top >= 0 && box.bottom <= innerHeight && node.contains(over);
}"""
# Each preview: its page before, the page it opens, its button, its heading and
# its Confirm button.
PREVIEWS = {
    "pause": (
        "/delivery-after-resume",
        "/delivery-pause",
        "Preview pause",
        "Pause preview",
        "Confirm pause of live delivery",
    ),
    "resume": (
        "/delivery-after-pause",
        "/delivery-resume",
        "Preview resume",
        "Resume preview",
        "Confirm resume of live delivery",
    ),
    "resolve": (
        "/delivery-after-resolve",
        "/delivery-resolve-ready",
        "Preview held-message resolution",
        "Held-message resolution preview",
        "Confirm held-message resolution",
    ),
}


# The components' reason, and one as long as the form takes.
REASON = "Inspect delivery"
LONG_REASON = ("The wrong text is going out to Families " * 26)[:1024]


def ask_for_preview(
    page, origin, step, answer, *, status=200, font="100%", reason=REASON
):
    """Fill in ``step``'s form and choose Preview; the post is answered with
    the page ``answer``, its text ``font`` as large and its reason ``reason``.
    """
    before, _, button, *_ = PREVIEWS[step]
    body = page.request.get(origin + answer).text()
    assert body.count("<html ") == 1
    body = body.replace("<html ", f'<html style="font-size: {font}" ')
    body = body.replace(REASON, reason)

    def respond(route):
        """The answer to the post; anything else goes through."""
        if route.request.method != "POST":
            route.fallback()
            return
        route.fulfill(status=status, content_type="text/html; charset=utf-8", body=body)

    page.route("**" + before, respond)
    page.goto(origin + before)
    if step == "resolve":
        page.get_by_label("Submission receipt", exact=False).check()
    page.locator("textarea[name=reason]").fill("The wrong text is going out")
    page.get_by_role("button", name=button).click()


def opens_at_its_heading(page, step):
    """The heading of ``step``'s preview has focus, and it and Confirm are in
    the window; returns the heading."""
    *_, heading, confirm = PREVIEWS[step]
    title = page.get_by_role("heading", name=heading, exact=True)
    focused(title)
    eventually(page, "document.fonts.status", "loaded")
    painted(page)
    assert title.evaluate(IN_VIEW)
    assert page.get_by_role("button", name=confirm).evaluate(IN_VIEW)
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    return title


@pytest.mark.parametrize("font", ["100%", "200%"])
@pytest.mark.parametrize("scripted", [True, False], ids=["with-script", "no-script"])
@pytest.mark.parametrize("step", PREVIEWS)
def test_a_preview_opens_at_its_heading_with_confirm_in_view(
    page, component_origin, step, scripted, font
):
    """#4450: nobody takes the page for unchanged while mail goes on: the
    heading has focus, so a screen reader reads it, and it and Confirm are in
    the window, also with large text and without the page's script."""
    if not scripted:
        page.route("**/ui-v1.js", lambda route: route.abort())
    page.set_viewport_size({"width": 1366, "height": 768})
    ask_for_preview(page, component_origin, step, PREVIEWS[step][1], font=font)
    opens_at_its_heading(page, step)


def test_a_long_pause_preview_opens_the_same_way_on_a_phone(page, component_origin):
    """#4450: with the longest reason, the heading and Confirm fit between the
    phone's top bar and the window's foot, and the heading is described by the
    caution that email may keep going out until then."""
    page.set_viewport_size({"width": 390, "height": 844})
    ask_for_preview(
        page, component_origin, "pause", "/delivery-pause", reason=LONG_REASON
    )
    title = opens_at_its_heading(page, "pause")
    has_attribute(title, "aria-describedby", "pause-caution")
    caution = page.locator(".mail-preview #pause-caution")
    assert "Email may keep going out" in caution.inner_text()


@pytest.mark.parametrize("refused", ["changed", "busy", "resume", "sender"])
def test_a_refused_step_opens_at_its_reason(page, component_origin, refused):
    """#4450: a refused preview or confirmation takes the reader to why."""
    answer = f"/delivery-refused-{refused}"
    page.set_viewport_size({"width": 1366, "height": 768})
    ask_for_preview(page, component_origin, "resume", answer, status=409)
    reason = page.locator("#mail-result")
    focused(reason)
    eventually(page, "document.fonts.status", "loaded")
    painted(page)
    assert reason.evaluate(IN_VIEW)
    assert page.locator(".mail-preview").count() == 0


RESTORE = "window.dispatchEvent(new PageTransitionEvent('pageshow', {persisted: true}))"


@pytest.mark.parametrize(
    "path,field,value,confirm",
    [
        ("/delivery-pause", "reason", "Another reason", "Confirm pause"),
        ("/delivery-resume", "reason", "Another reason", "Confirm resume"),
        ("/delivery-resolve-ready", "reason", "Another reason", "Confirm held-message"),
        ("/delivery-resolve-ready", "decision", "release", "Confirm held-message"),
    ],
)
def test_a_restored_value_withdraws_the_preview(
    page, component_origin, path, field, value, confirm
):
    """A value the browser puts back fires no event, so the preview is
    checked again when the page is shown; unchanged, it stays (#3782)."""
    failures = []
    page.on("pageerror", lambda error: failures.append(str(error)))
    page.goto(component_origin + path)
    button = page.get_by_role("button", name=confirm)
    page.evaluate(RESTORE)
    visible(button)
    assert page.locator("[data-review-stale]").count() == 0
    page.locator(f"[name={field}]").evaluate(
        "(node, value) => { node.value = value; }", value
    )
    page.evaluate(RESTORE)
    hidden(button)
    visible(page.locator(".mail-preview").get_by_text("can no longer be confirmed"))
    assert failures == []


def test_an_edit_while_confirm_is_on_its_way_waits_for_it(page, component_origin):
    """What was confirmed still goes through, so an edit then says nothing.

    Only once the page gives up waiting (ten seconds with no new page) does
    the edit withdraw the preview, so Confirm never stays live beside it. The
    204 keeps the page, as in test_form_submission.py.
    """
    failures, sent = [], []
    page.on("pageerror", lambda error: failures.append(str(error)))
    page.clock.install(time=NOW)
    page.goto(component_origin + "/delivery-pause")

    def keep_the_page(route):
        """Note the Confirm and leave the page as it is; let the rest through."""
        if route.request.method == "POST":
            sent.append(route.request)
            route.fulfill(status=204)
        else:
            route.fallback()

    page.route(component_origin + "/delivery-pause", keep_the_page)
    confirm = page.get_by_role("button", name="Confirm pause of live delivery")
    confirm.click()
    recorded(page, sent, 1)
    has_attribute(page.locator(".mail-preview form"), "aria-busy", "true")
    type_reason(page)
    visible(confirm)
    withdrawn = page.locator(".mail-preview").get_by_text("can no longer be confirmed")
    assert withdrawn.count() == 0
    pass_time(page, 10_000)
    hidden(confirm)
    visible(withdrawn)
    assert len(sent) == 1 and failures == []
