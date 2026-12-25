"""The setup wizard runs each test right after its own input step (#1578).

Test email follows Google Workspace connection and Test Slack (when Slack
is on) the one Slack notifications step; Finish setup follows Check parish
data (no Review page, #2145) and checks the tests' results itself (#1476).
A test that was not sent links the steps that fix it, and saving a fix
leads back to the test, never to Finish setup first.
"""

import pytest

from parishkit.stewardship.accounts.setup_wizard import BY_KEY

from .setup_order_components import (
    FAILED,
    FINISH_READY,
    FINISH_UNREADY,
    FIX,
    RETEST,
    SLACK_FAILED,
    SLACK_OFF,
    SLACK_STEP,
)
from .test_setup_mail import place
from .waits import has_count, has_text, hidden, same_place, visible

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)

NOTICE = "[data-setup-test-failed]"
FINISH = '.setup-track a[data-tip*="Finish setup"]'


def track_labels(page):
    """The step bar's step names, in order, from each segment's tooltip."""
    return page.locator(".setup-track a").evaluate_all(
        "links => links.map(link => link.dataset.tip.split(': ')[1].split('. ')[0])"
    )


@pytest.mark.parametrize("width", [320, 1280])
def test_a_failed_test_links_its_fix_and_the_fix_leads_back_to_the_test(
    page, component_origin, axe_source, width
):
    """The notice says the test was not sent and links the steps that fix
    it, after the action row; following a link and saving the fix lands on
    Test email again, with the old failure gone, and Finish setup still
    waits."""
    from .test_components import axe_violations

    page.set_viewport_size({"width": width, "height": 900})
    page.goto(component_origin + FAILED)
    notice = page.locator(NOTICE)
    visible(notice)
    assert "The latest test was not sent." in notice.inner_text()
    workspace = notice.get_by_role("link", name="Go to “Google Workspace connection”")
    workspace_url = "/admin/setup/credentials/google_workspace"
    assert workspace.get_attribute("href") == workspace_url
    # The notice follows the action row, so it never moves Back or Send.
    assert place(page, ".setup-actions")[1] < place(page, NOTICE)[1]
    # Back from Test email is the step whose key it proves (#1578).
    back = page.locator(".setup-actions a.setup-back")
    assert back.get_attribute("href") == workspace_url
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    assert axe_violations(page, axe_source) == []
    notice.get_by_role("link", name="Go to “Outgoing email settings”").click()
    page.wait_for_url(component_origin + FIX)
    has_text(page.locator("h1"), "Outgoing email settings")
    page.get_by_role("button", name="Continue to Test email").click()
    page.wait_for_url(component_origin + RETEST)
    has_text(page.locator("h1"), "Test email")
    assert page.locator(NOTICE).count() == 0
    visible(page.get_by_role("button", name="Send test email"))
    assert page.locator(FINISH).get_attribute("aria-disabled") == "true"


def test_finish_follows_the_load_and_checks_the_accepted_test(
    page, component_origin, axe_source
):
    """The step bar runs Google Workspace connection, Test email, and later
    Check parish data, the optional Off-site backups step (#2200), then Finish
    setup (#1578; no Review page, #2145); with the test accepted, Finish setup
    offers its own submit, Back to the backups step."""
    from .test_components import axe_violations

    page.goto(component_origin + FINISH_READY)
    labels = track_labels(page)
    assert labels[labels.index("Check parish data") :] == [
        "Check parish data",
        "Off-site backups (optional)",
        "Finish setup",
    ]
    assert "Review" not in labels
    workspace = labels.index("Google Workspace connection")
    assert labels[workspace + 1] == "Test email"
    assert page.locator("#setup-readiness").count() == 0
    submit = page.locator(".setup-actions button[type=submit]")
    has_text(submit, "Check readiness and finish setup")
    # It waits for the explicit confirmation, the step's only commitment.
    assert submit.is_disabled()
    page.get_by_label("I checked the settings in each step").check()
    assert submit.is_enabled()
    back = page.locator(".setup-actions a.setup-back")
    assert back.get_attribute("href") == "/admin/setup/backup"
    assert axe_violations(page, axe_source) == []


def test_finish_before_its_test_links_the_test_and_waits(page, component_origin):
    """Finish setup opened before the email test was accepted says so, links
    Test email, and its submit is unavailable, naming that reason."""
    page.goto(component_origin + FINISH_UNREADY)
    problem = page.locator("#setup-readiness")
    has_text(problem, "A successful test of the current settings is required.")
    link = page.get_by_role("link", name="Send and check the required email test")
    assert link.get_attribute("href") == "/admin/setup/mail-test"
    submit = page.locator(".setup-actions button[type=submit]")
    assert submit.is_disabled()
    assert submit.get_attribute("aria-describedby") == "setup-readiness"


@pytest.mark.parametrize("width", [320, 1280])
def test_a_failed_slack_test_turns_slack_off_and_moves_on(
    page, component_origin, axe_source, width
):
    """A Slack test that was not sent says to use a real bot token or turn
    Slack off, with the button beside it and another above the test form;
    the button posts the Slack step's own form with Slack off, and setup
    lands on the next step not done (here Test email, whose test was not
    sent) with Test Slack gone from the step bar (#1499). There is no Slack
    connection step (#1578)."""
    from urllib.parse import parse_qs

    from .test_components import axe_violations

    page.set_viewport_size({"width": width, "height": 900})
    page.goto(component_origin + SLACK_FAILED)
    notice = page.locator(NOTICE)
    visible(notice)
    assert "Use a real Slack bot token" in notice.inner_text()
    labels = track_labels(page)
    assert "Test Slack" in labels and "Slack connection" not in labels
    # Test Slack follows the Slack step it proves.
    assert (
        labels.index("Test Slack") == labels.index("Slack notifications (optional)") + 1
    )
    buttons = page.get_by_role("button", name="Turn off Slack notifications")
    has_count(buttons, 2)
    # One is above the test form, so it is reached without scrolling past
    # it; the notice's follows the action row, so neither moves Send.
    assert place(page, "[data-setup-slack-off]")[1] < place(page, "#setup-test")[1]
    assert place(page, ".setup-actions")[1] < place(page, NOTICE)[1]
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    assert axe_violations(page, axe_source) == []
    with page.expect_request(
        lambda request: request.method == "POST" and request.url.endswith(SLACK_OFF)
    ) as posted:
        notice.get_by_role("button", name="Turn off Slack notifications").click()
    fields = parse_qs(posted.value.post_data, keep_blank_values=True)
    assert fields["channel_id"] == [""] and fields["version"] == ["2"]
    assert "enabled" not in fields
    page.wait_for_url(component_origin + RETEST)
    has_text(page.locator("h1"), "Test email")
    labels = track_labels(page)
    assert "Slack notifications (optional)" in labels
    assert "Test Slack" not in labels


@pytest.mark.parametrize("width", [320, 1280])
def test_the_slack_step_takes_the_token_and_offers_turning_slack_off(
    page, component_origin, axe_source, width
):
    """The one Slack step (#1578) shows the channel and bot token below
    Enable Slack notifications while it is ticked. A saved token is kept by
    leaving the field empty, unless the channel changes, when the token is
    needed again; unticking hides both without moving the switch. Turn off
    Slack notifications sits above the form and leads on as on Test Slack
    (#1499)."""
    from .test_components import axe_violations

    page.set_viewport_size({"width": width, "height": 900})
    page.goto(component_origin + SLACK_STEP)
    has_text(page.locator("h1"), "Slack notifications (optional)")
    off = page.locator("[data-setup-slack-off]")
    visible(off)
    assert "Slack is optional." in off.inner_text()
    notice = page.locator(".notice", has=off).inner_text()
    assert "checks only that the token looks like a Slack bot token" in notice
    assert place(page, "[data-setup-slack-off]")[1] < place(page, "form.panel")[1]
    has_text(
        page.locator(".setup-saved strong:not([hidden])"),
        "A Slack bot token is saved for this channel.",
    )
    switch = page.get_by_label("Enable Slack notifications")
    channel = page.get_by_label("Slack channel ID")
    token = page.locator('input[name="candidate"]')
    save = page.locator('.setup-actions [data-nav-slot="next"]')
    visible(channel)
    visible(token)
    assert token.get_attribute("type") == "password"
    # The saved token is kept for its own channel: Save is available empty.
    assert not token.evaluate("node => node.required")
    assert save.is_enabled()
    # A new channel needs the token again, and Save waits for it. The saved
    # token's note follows the field in place and moves nothing.
    same = page.get_by_text("A Slack bot token is saved for this channel.")
    other = page.get_by_text("A Slack bot token is saved, but for a different channel.")
    visible(same)
    hidden(other)
    below = place(page, "#" + channel.get_attribute("id"))
    channel.fill("C0NEWCHANNEL")
    channel.dispatch_event("input")
    visible(other)
    hidden(same)
    assert same_place(place(page, "#" + channel.get_attribute("id")), below)
    assert token.evaluate("node => node.required")
    assert save.is_disabled()
    token.fill("xoxb-1-2-fixture")
    token.dispatch_event("input")
    assert save.is_enabled()
    # The original channel is the saved one again.
    channel.fill("CFIXTURE")
    channel.dispatch_event("input")
    visible(same)
    hidden(other)
    channel.fill("C0NEWCHANNEL")
    channel.dispatch_event("input")
    assert axe_violations(page, axe_source) == []
    # Unticking hides the channel and token, and the switch stays put.
    before = place(page, "#" + switch.get_attribute("id"))
    switch.uncheck()
    hidden(channel)
    hidden(token)
    assert token.is_disabled()
    assert same_place(place(page, "#" + switch.get_attribute("id")), before)
    assert save.is_enabled()
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    off.get_by_role("button", name="Turn off Slack notifications").click()
    page.wait_for_url(component_origin + RETEST)
    assert "Test Slack" not in track_labels(page)


def test_back_to_test_slack_after_turning_slack_off_opens_test_email(
    page, component_origin
):
    """Going back to Test Slack after Turn off Slack notifications opens the
    next step needing work, Test email, not an error page (#1505).

    The Test Slack page is served at its real address the first time from
    a route; from then on the address answers as the real view does while
    Slack is off (a redirect). The turn-off form posts to the Slack
    notifications step's own address, a different one, so every engine
    keeps Test Slack as a real history entry, and Back fetches it again: it
    is marked no-store, as the real page is.

    The route is removed once it has served the page (#2469), so nothing
    intercepts the form post or Back's fetch, and the server answers Back
    itself. With the route left in place, WebKit on Linux now and then
    failed go_back with "WebKit encountered an internal error" (its
    network process aborted on heap corruption) while Back's fetch went
    through the interception.
    """
    test_slack = component_origin + BY_KEY["slack_test"].url
    served = []

    def first_page(route):
        """Serve the Test Slack page as it reads before Slack is off."""
        served.append(route.request.url)
        answer = route.fetch(url=component_origin + SLACK_FAILED)
        headers = answer.headers | {"cache-control": "no-store"}
        route.fulfill(response=answer, headers=headers)

    page.route(test_slack, first_page)
    page.goto(test_slack)
    has_text(page.locator("h1"), "Test Slack")
    # No route is left, so nothing intercepts the post or Back's fetch.
    page.unroute(test_slack, first_page)
    off = page.locator("[data-setup-slack-off]").first
    off.get_by_role("button", name="Turn off Slack notifications").click()
    page.wait_for_url(component_origin + RETEST)
    with page.expect_response(test_slack) as back:
        page.go_back()
    assert back.value.status == 302
    page.wait_for_url(component_origin + RETEST)
    has_text(page.locator("h1"), "Test email")
    # The route served only the first load; the 302 above came from the server.
    assert served == [test_slack]
    assert "Test Slack" not in track_labels(page)
