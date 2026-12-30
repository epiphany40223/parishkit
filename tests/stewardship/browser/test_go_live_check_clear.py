"""Go live's Check step says clearly what blocks, and what it checked (#3416).

The emails that can't be sent are listed by whether a mail schedule sends
them, each state has its icon, the sentence that ends Testing for good is the
irreversible caution, and the public web address check's result stands above
the action row, which never moves when the result arrives (UI-R-011).
"""

import pytest

from .go_live_components import GO_LIVE, RESAVE, SCHEDULED_RESAVE
from .test_components import axe_violations
from .waits import focused, visible

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)

WIDTHS = [320, 1366]
CHECK = "Check readiness and public web address"
# The result shown, never an invisible copy that only keeps its room.
RESULT = "#go-live-check-result > .notice:not(.reserve-ghost)"


def icon(locator):
    """The family icon ``locator`` draws, by its name in the sprite."""
    visible(locator.locator("svg.icon"))
    return locator.locator("use").get_attribute("href").split("#")[1]


def fits(page):
    """Whether the page needs no sideways scrolling."""
    return page.evaluate("document.documentElement.scrollWidth <= innerWidth")


@pytest.mark.parametrize("width", WIDTHS)
def test_blocked_emails_are_split_by_whether_a_schedule_sends_them(
    page, component_origin, axe_source, width
):
    """The scheduled reminder that blocks, the unscheduled invitation that
    doesn't, and the page that is only cleaned each have a list of their own,
    and each state its icon."""
    page.set_viewport_size({"width": width, "height": 900})
    page.goto(component_origin + "/go-live-blocked")
    invitation = RESAVE[1]
    for group, heading, item, sprite in (
        (
            "scheduled",
            "Scheduled emails that can't be sent",
            SCHEDULED_RESAVE,
            "i-warning",
        ),
        (
            "unscheduled",
            "Not scheduled: fix before you use them",
            invitation,
            "i-warning",
        ),
        ("recommended", "Pages and emails to re-save", RESAVE[0], "i-info"),
    ):
        part = page.locator(f"[data-resave-group={group}]")
        visible(part.get_by_role("heading", name=heading, exact=True))
        row = part.get_by_role("listitem")
        assert row.count() == 1
        assert row.get_by_role("link").get_attribute("href") == item["url"]
        assert icon(row.locator(".badge")) == sprite
    assert fits(page)
    assert axe_violations(page, axe_source) == []


@pytest.mark.parametrize("width", WIDTHS)
def test_everything_ready_explains_a_draft_that_cannot_be_sent(
    page, component_origin, axe_source, width
):
    """Under "Everything is ready." the broken draft is said not to be
    scheduled, nothing is listed as scheduled, and the sentence that ends
    Testing for good is the irreversible caution (UI-R-024)."""
    page.set_viewport_size({"width": width, "height": 900})
    page.goto(component_origin + GO_LIVE)
    visible(page.get_by_role("heading", name="Everything is ready.", exact=True))
    assert page.locator("[data-resave-group=scheduled]").count() == 0
    visible(
        page.locator("[data-resave-group=unscheduled]").get_by_text(
            "No mail schedule sends these emails"
        )
    )
    caution = page.locator("[data-go-live-ends-testing] [data-irreversible-caution]")
    assert icon(caution) == "i-warning"
    assert caution.inner_text().startswith("Going live ends Testing for good")
    assert fits(page)
    assert axe_violations(page, axe_source) == []


@pytest.mark.parametrize("width", WIDTHS)
@pytest.mark.parametrize(
    "answer, sprite, words",
    [
        (GO_LIVE, "i-ok", "The public web address passed the URL and DNS checks."),
        (
            "/go-live-failed",
            "i-error",
            "The public web address check failed or timed out. Wait a minute, then "
            "select Check readiness and public web address again. If it fails again, "
            "ask your IT person to check the site's URL and its DNS record.",
        ),
    ],
)
def test_the_result_arrives_above_the_actions_and_moves_nothing(
    page, component_origin, axe_source, answer, sprite, words, width
):
    """The check's result takes the place of the line that says the address
    still needs its check: the same box, so the action row and what is above
    it stay where they were, with the pointer still over the button."""
    from playwright.sync_api import expect

    posted = []

    def after_the_check(route):
        """Check's address before, and from, the request that runs the check."""
        if route.request.method == "POST":
            posted.append(route.request.url)
        path = answer if posted else "/go-live-unchecked"
        route.fulfill(response=route.fetch(url=component_origin + path, method="GET"))

    page.set_viewport_size({"width": width, "height": 900})
    page.route(component_origin + GO_LIVE, after_the_check)
    page.goto(component_origin + GO_LIVE)
    result, row = page.locator(RESULT), page.locator("[data-go-live-actions]")
    expect(result).to_have_text("The public web address still needs to be checked.")
    assert icon(result) == "i-info"
    button = page.get_by_role("button", name=CHECK)
    button.scroll_into_view_if_needed()

    def places():
        """Where the result and the action row stand in the window."""
        boxes = result.bounding_box(), row.bounding_box()
        return [
            round(box[side], 1)
            for box in boxes
            for side in ("x", "y", "width", "height")
        ]

    before = places()
    button.click()
    expect(result).to_contain_text(words)
    assert len(posted) == 1 and icon(result) == sprite
    # Focus is on the button now there, so the page never scrolls to it.
    focused(row.get_by_role("button"))
    assert places() == pytest.approx(before, abs=0.5)
    box, actions = result.bounding_box(), row.bounding_box()
    assert box["y"] + box["height"] <= actions["y"]
    assert fits(page)
    assert axe_violations(page, axe_source) == []


def following(page, origin, path):
    """Open Check's address showing the fixture ``path``, then whatever
    ``shown["path"]`` names at each read; running the check passes it. Every
    answer has a CSRF token of its own, as the server's do."""
    shown = {"path": path, "reads": 0, "token": ""}

    def answer(route):
        """The page as it stands now."""
        if route.request.method == "POST":
            shown["path"] = GO_LIVE
        page_now = route.fetch(url=origin + shown["path"], method="GET")
        if route.request.resource_type != "document":
            shown["reads"] += 1
        shown["token"] = f"{shown['reads']:064}"
        body = page_now.text().replace("a" * 64, shown["token"])
        route.fulfill(response=page_now, body=body)

    page.route(origin + GO_LIVE, answer)
    page.goto(origin + GO_LIVE)
    return shown


def says(page, headline):
    """Wait until the step's heading says ``headline``."""
    visible(page.get_by_role("heading", name=headline, exact=True))


def read_again(page, shown, times=2):
    """Wait until the step has read itself ``times`` more, so the answer to
    all but the last is drawn: the next read is sent only after that."""
    until = shown["reads"] + times
    for _ in range(400):
        if shown["reads"] >= until:
            return
        page.wait_for_timeout(50)
    raise AssertionError(f"{shown['reads']} reads, not {until}")


def passed_check(page, origin, width=1366):
    """Run the check with the pointer, as it passes; the pointer stays over
    the button. The window is shorter than the page, so it can scroll."""
    page.set_viewport_size({"width": width, "height": 600})
    shown = following(page, origin, "/go-live-unchecked")
    button = page.locator("#go-live-next")
    button.scroll_into_view_if_needed()
    button.click()
    says(page, "Everything is ready.")
    focused(page.get_by_role("button", name="Start go-live"))
    return shown, button


@pytest.mark.parametrize("width", WIDTHS)
def test_a_passed_check_keeps_updating_under_the_focused_button(
    page, component_origin, width
):
    """Focus stays on Start go-live after a passing check, and the page still
    follows what changes elsewhere: "Everything is ready." goes once an email
    or a date changes. Focus stays in the row, on the button now there, which
    keeps its place in the window, the pointer still over it."""
    shown, button = passed_check(page, component_origin, width)
    before = button.bounding_box()["y"]
    # An email is changed elsewhere, so the check is out of date; then the
    # change turns out to block, whose list makes the page above longer.
    for path, headline, name in (
        ("/go-live-unchecked", "Everything else is ready.", CHECK),
        ("/go-live-blocked", "1 thing to fix before going live", CHECK),
        (GO_LIVE, "Everything is ready.", "Start go-live"),
    ):
        shown["path"] = path
        says(page, headline)
        focused(page.get_by_role("button", name=name))
        # Still so after the next reads: no browser takes the scroll back.
        read_again(page, shown)
        focused(button)
        assert button.bounding_box()["y"] == pytest.approx(before, abs=1), path
        # Start go-live is shorter than the button that was clicked.
        if name == CHECK:
            assert button.evaluate("node => node.matches(':hover')"), path


@pytest.mark.parametrize(
    "path, headline, place",
    [
        ("/go-live-started", "Go-live has started.", "#go-live-next"),
        ("/go-live-stopping", None, "#go-live-state"),
    ],
)
def test_focus_has_a_place_when_the_button_goes(
    page, component_origin, path, headline, place
):
    """Another Administrator's go-live takes Start go-live away: focus goes
    to the link now in its place, or, with none, to the state's heading."""
    from playwright.sync_api import expect

    shown, _button = passed_check(page, component_origin)
    shown["path"] = path
    expect(page.locator("#go-live-state")).not_to_have_text("Everything is ready.")
    if headline:
        says(page, headline)
    focused(page.locator(place))


def test_an_unchanged_step_leaves_the_focused_button_alone(page, component_origin):
    """A read that brings nothing new never redraws the button, though each
    answer's CSRF token differs: a redraw would have it read out again every
    time. Its form takes the newest token all the same."""
    from playwright.sync_api import expect

    shown, button = passed_check(page, component_origin)
    read_again(page, shown)
    button.evaluate("node => { node.parishkitKept = true; }")
    before = int(shown["token"])
    read_again(page, shown, times=3)
    assert button.evaluate("node => node.parishkitKept === true")
    token = page.locator("[data-go-live-primary] input[name=csrfmiddlewaretoken]")
    expect(token).to_have_value(f"{shown['reads']:064}")
    assert int(token.input_value()) > before


def test_a_press_holds_the_update_until_it_is_done(page, component_origin):
    """A button being pressed is not replaced under the pointer, so the click
    is never lost; let go elsewhere, the page updates."""
    shown, button = passed_check(page, component_origin)
    box = button.bounding_box()
    page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
    page.mouse.down()
    shown["path"] = "/go-live-unchecked"
    read_again(page, shown)
    says(page, "Everything is ready.")
    page.mouse.move(1, 1)
    page.mouse.up()
    says(page, "Everything else is ready.")


def test_a_check_still_running_holds_the_update(page, component_origin):
    """While the check's request is out the button stays as it is, busy, so
    its answer still finds it."""
    waiting = []
    page.set_viewport_size({"width": 1366, "height": 600})
    shown = following(page, component_origin, "/go-live-unchecked")
    button = page.locator("#go-live-next")

    def hold(route):
        """Keep the check's own request; let the step's reads through."""
        if route.request.method == "POST":
            waiting.append(route)
        else:
            route.fallback()

    page.route(component_origin + GO_LIVE, hold)
    button.click()
    shown["path"] = "/go-live-blocked"
    read_again(page, shown, times=3)
    assert button.get_attribute("aria-busy") == "true"
    says(page, "Everything else is ready.")
    assert len(waiting) == 1
    waiting[0].fallback()
    says(page, "Everything is ready.")
    focused(page.get_by_role("button", name="Start go-live"))
