"""The Family form's old-browser notice (#384 L1).

family-support-v1.js reveals a hidden notice when the browser lacks an API
family-v1.js needs or is below the browser floor (UI-B-001). These tests
remove one such API, or make one floor CSS feature unsupported, before any
page script runs, standing in for an older browser, and check that the
notice appears while the form itself is left untouched. A browser that can run
the form all the same keeps the notice until its response is saved (#4485).
"""

import pytest

from .test_family_response import expect, form_payload, prepare, review
from .test_family_submit_working import slept
from .waits import has_attribute

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)

NOTICE = "This browser is too old to use this form."
# The way on for a device that can't be updated (#4048).
CALL = (
    "Or call the parish office at +1 (202) 555-0100, and they can fill in the "
    "form with you."
)


def test_capable_browser_never_sees_the_notice(page, component_origin):
    """A current browser keeps the notice hidden and the form starts normally."""
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    prepare(page, component_origin)
    expect(page.locator(".family-nav")).to_be_visible()
    expect(page.locator("#browser-unsupported")).to_be_hidden()
    # The form loaded on its own (#466), so the retry fallback never showed.
    expect(page.locator("#family-entry")).to_be_hidden()
    assert errors == []


def unsupported_css(pattern):
    """An init script making ``CSS.supports`` answer false for ``pattern``.

    It stands in for a browser below the floor (UI-B-001) that lacks one CSS
    feature; every other question goes to the real ``CSS.supports``.
    """
    return (
        "CSS.supports = ((real) => (...args) =>"
        f" /{pattern}/.test(args.join(' ')) ? false : real.apply(CSS, args))"
        "(CSS.supports)"
    )


# A browser without media query range syntax (Safari before 16.4) reads such
# a query as "not all", which never matches; every other query is unchanged.
NO_RANGE_QUERIES = (
    "window.matchMedia = ((real) => (query) =>"
    " real(/[<>]/.test(query) ? 'not all' : query))"
    "(window.matchMedia.bind(window))"
)


@pytest.mark.parametrize(
    "removal",
    [
        NO_RANGE_QUERIES,
        unsupported_css("color-mix"),
        unsupported_css(":has\\("),
        "delete window.structuredClone",
        "delete Object.hasOwn",
        "delete Array.prototype.at",
        "delete Array.prototype.findLastIndex",
        "delete Crypto.prototype.randomUUID",
        "delete Object.fromEntries",
        "delete String.prototype.replaceAll",
        "delete Element.prototype.replaceChildren",
        "delete window.fetch",
        "delete window.URL",
        "delete HTMLDialogElement.prototype.showModal",
    ],
    ids=[
        "range-media-query",
        "color-mix",
        "has",
        "structuredClone",
        "hasOwn",
        "at",
        "findLastIndex",
        "randomUUID",
        "fromEntries",
        "replaceAll",
        "replaceChildren",
        "fetch",
        "URL",
        "showModal",
    ],
)
def test_missing_api_reveals_the_notice(page, component_origin, removal):
    """Without a required API the notice shows and the form is not altered."""
    page.add_init_script(removal + ";")
    prepare(page, component_origin)
    notice = page.locator("#browser-unsupported")
    expect(notice).to_be_visible()
    expect(notice).to_have_text(
        NOTICE
        + " Please update your device’s software, or use another device or browser."
        + CALL
    )
    expect(notice).to_have_attribute("role", "alert")
    # The check only reveals the notice and never touches the form area. That
    # area's own script either loads the form or, when the missing API breaks
    # loading, offers Try again (#466); the page is never left empty.
    expect(page.locator("#family-flow")).to_be_visible()
    expect(
        page.locator(".family-nav").or_(page.get_by_role("button", name="Try again"))
    ).to_be_visible()


def test_a_browser_that_cannot_run_the_form_still_has_one_heading(
    page, component_origin
):
    """A browser too old to parse family-v1.js runs only the support check.

    Nothing else then reveals the page's fallback heading, so the support
    script shows it with the notice: the page keeps exactly one h1. The form
    script is blocked here, standing in for a browser that cannot parse it.
    """
    page.route("**/family-v1*.js", lambda route: route.abort())
    page.add_init_script("delete window.structuredClone;")
    prepare(page, component_origin)
    notice = page.locator("#browser-unsupported")
    expect(notice).to_be_visible()
    expect(page.locator("h1:visible")).to_have_count(1)
    # Plain HTML: whom to call needs no script of the form's (#4048).
    expect(notice.get_by_text(CALL, exact=True)).to_be_visible()
    # Trying again would not help here, so the lost script's notice stays away.
    page.wait_for_load_state("load")
    expect(page.locator("#family-not-loaded")).to_be_hidden()


# Notes on <html> whether the notice still showed when "Thank you!" got the
# focus, which is the last step of drawing that page.
WATCH_THANKS = """
document.addEventListener("focusin", (event) => {
  if (event.target.textContent !== "Thank you!") return;
  const shown = document.querySelector("#browser-unsupported:not([hidden])");
  document.documentElement.dataset.noticeAtThanks = shown ? "shown" : "gone";
});
"""


def old_but_able(page):
    """Stand in for a browser below the floor that can still run the form, and
    return its notice."""
    page.add_init_script(unsupported_css("color-mix") + ";" + WATCH_THANKS)
    return page.locator("#browser-unsupported")


def thanked_without_notice(page, notice):
    """Thank you has the focus and its description, and the notice went in the
    same step, so nothing moved once the page was drawn."""
    heading = page.get_by_role("heading", name="Thank you!", level=1)
    expect(heading).to_be_focused()
    expect(heading).to_have_accessible_description(
        "Your response was submitted. You are now signed out."
    )
    has_attribute(page.locator("html"), "data-notice-at-thanks", "gone")
    expect(notice).to_be_hidden()


@pytest.mark.parametrize("assisted", [False, True], ids=["Family", "Open form"])
def test_the_notice_stays_until_the_response_is_saved(page, component_origin, assisted):
    """A refused Submit and an unanswered one keep the notice; an accepted one
    takes it away, since "too old" above "Thank you!" would read as if nothing
    had been saved (#4485)."""
    errors, tries = [], []
    page.on("pageerror", lambda error: errors.append(str(error)))

    def submit(route):
        """Refuse the first Submit, lose the second and accept the third."""
        tries.append(route)
        if len(tries) == 1:
            route.fulfill(status=503, json={"error": "temporarily_unavailable"})
        elif len(tries) == 2:
            route.abort()
        else:
            route.fulfill(json={"accepted": True})

    notice = old_but_able(page)
    prepare(page, component_origin, submit=submit, assisted=assisted)
    expect(notice).to_be_visible()
    assert review(page)
    button = page.get_by_role("button", name="Submit to Sample Parish")
    message = page.locator("#family-flow-message")
    for words in ("could not be submitted", "We could not confirm that your"):
        button.click()
        expect(message).to_contain_text(words)
        expect(notice).to_be_visible()
    button.click()
    thanked_without_notice(page, notice)
    assert len(tries) == 3 and errors == []


def test_a_late_answer_takes_the_notice_away_too(page, component_origin):
    """The ended screen keeps the notice, for the Family is sent to sign in
    again; the late "Thank you!" that replaces it has none (#4485)."""
    notice = old_but_able(page)
    held, _ = slept(page, component_origin, 3_700_000)
    expect(page.locator("#session-expired")).to_be_visible()
    expect(notice).to_be_visible()
    held[0].fulfill(json={"accepted": True})
    thanked_without_notice(page, notice)


def test_a_page_without_the_notice_still_says_thank_you(page, component_origin):
    """Nothing to take away is no fault, which would call the Submit uncertain
    and leave out the parish's text (#4485)."""
    form = form_payload()
    form["content"]["thank_you"] = "<p>Thank you for helping our parish.</p>"
    accepted = {"accepted": True}
    notice = old_but_able(page)
    prepare(
        page,
        component_origin,
        form=form,
        submit=lambda route: route.fulfill(json=accepted),
    )
    expect(notice).to_be_visible()
    notice.evaluate("notice => notice.remove()")
    assert review(page)
    page.get_by_role("button", name="Submit to Sample Parish").click()
    thanked_without_notice(page, notice)
    expect(page.locator("#family-flow .content-block")).to_have_text(
        "Thank you for helping our parish."
    )


def test_without_javascript_the_page_says_whom_to_call(
    browser_engine, component_origin
):
    """The JavaScript notice has the same way on (#4048)."""
    context = browser_engine.new_context(
        java_script_enabled=False, viewport={"width": 320, "height": 640}
    )
    try:
        page = context.new_page()
        page.goto(component_origin + "/family")
        # Playwright's text search passes over a noscript, though it is drawn.
        words = page.locator("noscript .notice-body p")
        expect(words).to_have_count(2)
        for line, text in enumerate(("needs JavaScript", CALL)):
            expect(words.nth(line)).to_be_visible()
            # Reads the number's unbreakable spaces (#4388) as plain ones.
            expect(words.nth(line)).to_contain_text(text)
        expect(page.locator("#family-not-loaded")).to_be_hidden()
    finally:
        context.close()
