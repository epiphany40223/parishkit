"""WCAG automated checks plus keyboard, mobile, timezone and activity behavior."""

from datetime import timedelta
from urllib.parse import parse_qs

import pytest

from .conftest import NOW
from .keyboard import tab_to_next
from .waits import eventually, hidden, recorded, visible

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)


def test_csp_permits_the_fixed_google_form_destination(page, component_origin):
    """Check the allowed destination with first-request interception only.

    Interception may not see later requests in a redirect chain. No fixture
    sends such a redirect; the OAuth HTTP suite verifies its destination.
    """
    page.route(
        "https://accounts.google.com/**",
        lambda route: route.fulfill(
            status=200,
            content_type="text/html",
            body="<h1>Synthetic Google sign-in</h1>",
        ),
    )
    page.goto(component_origin + "/login")
    page.locator("form").evaluate(
        "form => form.action = 'https://accounts.google.com/o/oauth2/v2/auth'"
    )
    page.get_by_role("button", name="Sign in with Google").click()
    page.wait_for_url("https://accounts.google.com/**")
    visible(page.get_by_role("heading", name="Synthetic Google sign-in"))


def test_csp_blocks_an_unrelated_form_destination(page, component_origin):
    """The permitted Google origin must not imply arbitrary cross-origin posting."""
    requests = []

    def foreign(route):
        requests.append(route.request.url)
        route.fulfill(status=200, body="unexpected navigation")

    page.route("https://unrelated.example/**", foreign)
    page.goto(component_origin + "/login")
    page.evaluate("""() => {
        window.formViolations = [];
        document.addEventListener('securitypolicyviolation', event => {
            window.formViolations.push(event.effectiveDirective);
        });
    }""")
    page.locator("form").evaluate(
        "form => form.action = 'https://unrelated.example/collect'"
    )
    # Chromium schedules a navigation before CSP cancels it; do not wait for
    # that nonexistent navigation, but do wait for the actual violation event.
    page.get_by_role("button", name="Sign in with Google").click(no_wait_after=True)
    eventually(page, "() => window.formViolations.includes('form-action')")
    assert requests == []
    assert page.url == component_origin + "/login"


@pytest.mark.parametrize(
    "path",
    [
        "/login",
        "/family-login",
        "/family",
        "/errors",
        "/home",
        "/home-key-change",
        "/availability",
        "/denied",
        "/denied-admin",
        "/denied-admin-unfinished",
        "/denied-admin-limited",
        "/denied-code",
        "/denied-link",
        "/denied-unavailable",
        "/family-ended",
        "/ministries",
        # The Ministries page's Leaders tabs (#2418).
        "/ministries-leaders?tab=leaders",
        "/ministries-leaders?tab=by-ministry",
        "/parish-settings",
        "/configuration-request",
        "/go-live-steps",
        "/background",
        "/deliveries",
        "/deliveries-bulk",
        "/deliveries-bulk-result",
        "/delivery",
        "/delivery-note-only",
        "/delivery-refusals",
        "/delivery-refusal",
        "/delivery-error",
        "/campaign-settings",
        "/campaign-settings-live",
        "/campaign-settings-locked",
        "/share-settings",
        "/presence",
        "/background-task",
        "/export-cleanup-task",
        "/export-cleanup-stale",
        "/export-cleanup-conflict",
        "/export-cleanup-invalid",
        "/content-settings",
        "/content-history",
        "/campaign-mail",
        "/campaign-mail-unknown",
        "/campaign-mail-pending",
        "/schedule-settings",
        "/schedule-list",
        "/schedule-new",
        "/schedule-edit",
        "/integrations",
        "/integration-settings",
        "/backup-key",
        "/backup-key-proof",
        "/branding-settings",
        "/hosted-files",
        "/hosted-file-unavailable",
        "/setup",
        "/setup-parish",
        "/setup-branding",
        "/setup-credential",
        "/campaign-create-long",
        "/content-settings-page",
        "/schedule-editor",
        "/schedule-editor-mail",
        "/schedule-editor-error",
        "/setup-confirmation",
        "/setup-confirmation-unready",
        "/setup-finalization",
        "/setup-installation",
        "/setup-credential-rejected",
        "/setup-mail-test",
        "/setup-mail-test-step",
        "/setup-mail-test-done",
        "/setup-slack-test",
        "/setup-access",
        "/setup-mail",
        "/setup-slack",
        "/setup-testing",
    ],
)
@pytest.mark.parametrize("width", [320, 1280])
def test_components_accessible_and_responsive(
    page, component_origin, axe_source, path, width
):
    """Automated checks supplement, not replace, human screen-reader review."""
    page.set_viewport_size({"width": width, "height": 900})
    failures = []
    page.on("pageerror", lambda error: failures.append(str(error)))
    page.goto(component_origin + path)
    if path == "/branding-settings":
        assert page.locator(".branding-preview").evaluate_all(
            "images => images.length > 0 && images.every("
            "image => image.complete && image.naturalWidth > 0)"
        )
    assert not failures
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    page.evaluate(axe_source)
    violations = page.evaluate("""async () => (await axe.run(document, {
        runOnly: {type: 'tag', values: ['wcag2a', 'wcag2aa', 'wcag21aa', 'wcag22aa']}
    })).violations.map(({id, impact, nodes}) => ({
        id, impact, targets: nodes.map(n => n.target)
    }))""")
    assert violations == []


def test_key_change_banner_and_rejected_setup_credential_say_what_to_do(
    page, component_origin
):
    """Both #456 messages reach the Administrator in plain words.

    The banner names each integration whose key change holds settings
    changes, linked to its page; a rejected setup credential names what to
    check and that setup must start again.
    """
    page.goto(component_origin + "/home-key-change")
    banner = page.locator("[data-key-changes]")
    visible(banner.get_by_text("Other settings changes wait until it finishes"))
    assert banner.get_by_role("link", name="ParishSoft").get_attribute("href") == (
        "/integration-settings"
    )
    page.goto(component_origin + "/setup-credential-rejected")
    step = page.locator('[data-finishing-step="parishsoft"]')
    visible(step.get_by_text("Failed: the key did not pass ParishSoft's check").first)
    panel = page.get_by_role("region", name="What happened and what to do")
    visible(panel.get_by_text("Check the key, then try again"))
    visible(panel.get_by_text("cancel this setup and start a new one"))


def test_export_cleanup_keyboard_form_posts_only_csrf_and_replay_identity(
    page, component_origin
):
    """Recovery is an accessible explicit form action, never a GET or auto-poll."""
    page.route(
        "**/admin/system/background/*/export-cleanup-retry/",
        lambda route: route.fulfill(content_type="text/html", body="Retry queued"),
    )
    page.goto(component_origin + "/export-cleanup-task")
    button = page.get_by_role("button", name="Retry export cleanup", exact=True)
    button.focus()
    with page.expect_request(
        "**/admin/system/background/*/export-cleanup-retry/"
    ) as submitted:
        button.press("Enter")
    assert submitted.value.method == "POST"
    assert set(parse_qs(submitted.value.post_data)) == {
        "csrfmiddlewaretoken",
        "request_key",
    }


def test_setup_confirmation_requires_acknowledgement_and_stores_no_draft(
    page, component_origin
):
    """An explicit checkbox gates submission and no browser storage persists setup."""
    page.goto(component_origin + "/setup-confirmation")
    checkbox = page.get_by_role("checkbox")
    assert not checkbox.is_checked()
    assert not page.locator("form.panel").evaluate("form => form.checkValidity()")
    checkbox.check()
    assert page.locator("form.panel").evaluate("form => form.checkValidity()")
    assert page.evaluate("localStorage.length + sessionStorage.length") == 0
    page.goto(component_origin + "/setup-confirmation-unready")
    page.get_by_role("checkbox").check()
    assert page.get_by_role(
        "button", name="Check readiness and finish setup"
    ).is_disabled()


def test_campaign_mail_preview_is_passive_and_shows_uncertainty(page, component_origin):
    """Preview/reload never submits mail, and in-flight work disables another send."""
    sends = []
    page.on(
        "request",
        lambda request: (
            sends.append(request.url)
            if request.method == "POST" and "campaign-mail" in request.url
            else None
        ),
    )
    page.goto(component_origin + "/campaign-mail-unknown")
    assert (
        "not sure the previous test arrived" in page.get_by_role("alert").inner_text()
    )
    assert not page.get_by_role("checkbox").is_checked()
    assert "2026-09-10T12:00:00" not in page.locator("time").inner_text()
    page.reload()
    assert not page.get_by_role("checkbox").is_checked()
    page.goto(component_origin + "/campaign-mail-pending")
    assert page.get_by_role("button", name="Send sample test").is_disabled()
    assert not sends


def test_skip_link_and_error_summary_focus(page, component_origin):
    """Keyboard users can reach the main landmark and exact failing field."""
    page.goto(component_origin + "/login")
    page.keyboard.press("Tab")
    assert page.locator(":focus").inner_text() == "Skip to content"
    page.keyboard.press("Enter")
    assert page.locator(":focus").get_attribute("id") == "main"
    page.goto(component_origin + "/errors")
    assert page.locator(":focus").get_attribute("data-error-summary") == ""
    page.get_by_role("link", name="Check the Family code.").click()
    assert page.locator(":focus").get_attribute("id") == "family-code"


@pytest.mark.parametrize("path", ["/content-settings", "/content-settings-page"])
def test_visual_content_editor_never_executes_source_or_pasted_markup(
    page, component_origin, path
):
    """Visual edits sync source; raw source waits for the server sanitizer."""
    page.goto(component_origin + path)
    editor = page.locator("[data-content-editor]")
    visible(editor)
    editor.fill("A visual edit")
    assert "A visual edit" in page.locator('textarea[name="html"]').input_value()
    editor.evaluate("""node => {
        const range = document.createRange();
        range.selectNodeContents(
            document.createTreeWalker(node, NodeFilter.SHOW_TEXT).nextNode()
        );
        const selection = window.getSelection();
        selection.removeAllRanges(); selection.addRange(range);
    }""")
    page.get_by_role("button", name="Bold", exact=True).click()
    assert (
        "<strong>A visual edit</strong>"
        in page.locator('textarea[name="html"]').input_value()
    )
    page.locator("[data-html-source] > summary").click()
    page.locator('textarea[name="html"]').fill(
        '<img src=x onerror="window.unsafe=true">'
    )
    # The pane stays visible but read-only until the server's sanitized
    # preview answers (unanswered here); raw source never reaches it.
    visible(editor)
    assert editor.get_attribute("contenteditable") == "false"
    assert editor.locator("img").count() == 0
    assert page.evaluate("window.unsafe === undefined")
    page.reload()
    editor = page.locator("[data-content-editor]")
    editor.evaluate("""node => {
        node.focus();
        const range = document.createRange(); range.selectNodeContents(node);
        const selection = window.getSelection();
        selection.removeAllRanges(); selection.addRange(range);
        // Firefox intentionally strips synthetic ClipboardEvent data. Exercise
        // the application's paste handler with an explicit read-only fixture.
        const event = new Event('paste', {bubbles: true, cancelable: true});
        Object.defineProperty(event, 'clipboardData', {value: {
            getData: type => type === 'text/plain' ? '<b>plain only</b>' :
                '<img src=x onerror="window.unsafe=true">'
        }});
        node.dispatchEvent(event);
    }""")
    assert editor.inner_text() == "<b>plain only</b>"
    assert editor.locator("img, b").count() == 0


def test_timestamp_and_passive_presence_never_keep_session_alive(
    page, component_origin
):
    """Advance the browser clock without sleeping or synthesizing user activity."""
    page.clock.install(time=NOW)
    attempts = []
    page.route(
        "**/family/keepalive",
        lambda route: (attempts.append(route.request), route.abort()),
    )
    page.goto(component_origin + "/family")
    # The deadline itself is not shown (#207); only the warning and expiry are.
    assert page.get_by_text("Session deadline").count() == 0
    page.clock.fast_forward(56 * 60 * 1000)
    visible(page.locator("#session-warning"))
    assert attempts == []
    page.clock.fast_forward(5 * 60 * 1000)
    visible(page.locator("#session-expired"))
    hidden(page.locator("#session-warning"))
    assert attempts == []


def test_activity_keepalive_is_empty_csrf_protected_and_bounded(page, component_origin):
    """Editing claims no draft data; rejected keepalives do not renew the timer."""
    page.clock.install(time=NOW)
    attempts = []

    def reject(route):
        """Observe actual fetch bytes and deny the synthetic untrusted activity.

        Rate limited, so the session itself lives on: a 403 would end the
        tab at once instead (test_family_response.py, #3036).
        """
        attempts.append(route.request)
        route.fulfill(status=429, body="Unavailable")

    page.route("**/family/keepalive", reject)
    page.goto(component_origin + "/family")
    page.keyboard.press("Tab")
    page.clock.fast_forward(6 * 60 * 1000)
    eventually(page, "() => document.readyState", "complete")
    recorded(page, attempts, 1)
    assert attempts[0].method == "POST" and not attempts[0].post_data
    assert attempts[0].headers["x-csrftoken"] == "a" * 64
    hidden(page.locator("#session-expired"))
    page.clock.fast_forward(60 * 60 * 1000)
    visible(page.locator("#session-expired"))
    assert len(attempts) == 1


@pytest.mark.parametrize("failure", ["http", "transport"])
def test_failed_keepalive_retains_activity_for_a_bounded_retry(
    page, component_origin, failure
):
    """No additional keystroke is needed after one failed activity transmission."""
    page.clock.install(time=NOW)
    attempts = []

    def reply(route):
        """The second empty claim succeeds with a synthetic future deadline."""
        attempts.append(route.request)
        if len(attempts) == 1:
            if failure == "transport":
                route.abort("failed")
            else:
                route.fulfill(status=503, body="Unavailable")
        else:
            route.fulfill(json={"idle_deadline": "2026-09-10T14:00:00Z"})

    page.route("**/family/keepalive", reply)
    page.goto(component_origin + "/family")
    page.keyboard.press("Tab")
    page.clock.fast_forward(6 * 60 * 1000)
    recorded(page, attempts, 1)
    page.clock.fast_forward(4 * 60 * 1000)
    page.wait_for_timeout(50)
    assert len(attempts) == 1  # Five minutes between attempts, even on failure.
    page.clock.fast_forward(2 * 60 * 1000)
    recorded(page, attempts, 2)
    assert all(not request.post_data for request in attempts)


def test_admin_activity_never_uses_family_keepalive(page, component_origin):
    """The Admin dialog warns and expires without renewing through Family endpoints."""
    from playwright.sync_api import expect

    page.clock.install(time=NOW)
    attempts = []
    page.route(
        "**/family/keepalive",
        lambda route: (attempts.append(route.request), route.abort()),
    )
    renewals = []
    page.route(
        "**/admin/session/renew",
        lambda route: (renewals.append(route.request), route.abort()),
    )
    page.goto(component_origin + "/home")
    page.keyboard.press("Tab")
    # Typing and passive status reads never renew; only "Stay signed in" does.
    page.clock.fast_forward(56 * 60 * 1000)
    expect(page.locator("#session-warning")).to_be_visible()
    expect(page.locator("[data-session-message]")).to_contain_text(
        "signed out in 4 minutes because of inactivity"
    )
    expect(page.locator("[data-session-stay]")).to_be_focused()
    # The spoken countdown lives inside the modal dialog, which makes the rest
    # of the page inert, so screen readers can announce it (#391 L7).
    announce = page.locator("dialog.session-dialog [data-session-announce]")
    expect(announce).to_have_attribute("aria-live", "polite")
    expect(announce).to_contain_text("signed out in 4 minutes")
    page.clock.fast_forward(5 * 60 * 1000)
    expect(page.locator("#session-expired")).to_be_visible()
    expect(page.locator("#session-warning")).to_be_hidden()
    # The deadline passed, so the dialog names inactivity as the cause.
    expect(page.locator('[data-session-ended="idle"]')).to_be_visible()
    expect(page.locator('[data-session-ended="other"]')).to_be_hidden()
    assert attempts == [] and renewals == []


def test_admin_dialog_treats_signed_out_status_as_ended(page, component_origin):
    """A 401 status read ends the session at once, without blaming inactivity.

    Signing out in another tab (or losing access) makes the passive
    status read answer 401 long before the countdown ends (#457 M4).
    """
    from playwright.sync_api import expect

    page.clock.install(time=NOW)
    page.route(
        "**/admin/session/status",
        lambda route: route.fulfill(status=401, json={"state": "signed_out"}),
    )
    page.goto(component_origin + "/home")
    page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
    page.clock.fast_forward(2000)
    expect(page.locator("#session-expired")).to_be_visible()
    expect(page.locator("#session-warning")).to_be_hidden()
    expect(page.locator('[data-session-ended="other"]')).to_contain_text(
        "signed out in another tab"
    )
    expect(page.locator('[data-session-ended="idle"]')).to_be_hidden()
    # The dialog is described by the cause it shows.
    expect(page.locator("dialog.session-dialog")).to_have_attribute(
        "aria-describedby", "session-ended-other session-ended-next"
    )
    # The countdown stops: later ticks never reopen the warning.
    page.clock.fast_forward(60 * 60 * 1000)
    expect(page.locator("#session-warning")).to_be_hidden()
    expect(page.locator("#session-expired")).to_be_visible()


def test_admin_stay_signed_in_renews_and_closes_the_dialog(page, component_origin):
    """The explicit renewal posts CSRF and adopts the server's new idle deadline."""
    from playwright.sync_api import expect

    page.clock.install(time=NOW)
    renewals = []
    later = NOW + timedelta(hours=2)

    def renew(route):
        """Grant a renewed idle deadline, as the real endpoint would."""
        renewals.append(route.request)
        route.fulfill(
            json={
                "state": "active",
                "server_now": (NOW + timedelta(minutes=56)).isoformat(),
                "idle_deadline": later.isoformat(),
                "absolute_deadline": (NOW + timedelta(hours=12)).isoformat(),
            }
        )

    page.route("**/admin/session/renew", renew)
    page.goto(component_origin + "/home")
    page.clock.fast_forward(56 * 60 * 1000)
    dialog = page.locator("dialog.session-dialog")
    expect(dialog).to_be_visible()
    page.keyboard.press("Escape")  # Escape never silently dismisses the warning.
    expect(dialog).to_be_visible()
    page.locator("[data-session-stay]").click()
    expect(dialog).to_be_hidden()
    assert len(renewals) == 1
    assert renewals[0].method == "POST"
    assert renewals[0].headers["x-csrftoken"] == "a" * 64
    page.clock.fast_forward(10 * 60 * 1000)
    expect(dialog).to_be_hidden()


# A converted page's inactivity warning in the family look: the panel's
# corners, surface and text, and a section heading (#2757).
CONVERTED_DIALOG = """(dialog) => {
    const root = getComputedStyle(document.documentElement);
    const probe = document.createElement('span');
    document.body.append(probe);
    const token = (name) => {
        probe.style.color = `var(${name})`;
        return getComputedStyle(probe).color;
    };
    const style = getComputedStyle(dialog);
    const heading = getComputedStyle(dialog.querySelector('h2'));
    const result = {
        radius: parseFloat(style.borderTopLeftRadius),
        radiusToken: parseFloat(root.getPropertyValue('--radius-lg')),
        background: style.backgroundColor, surface: token('--surface'),
        color: style.color, text: token('--text'),
        countdown: getComputedStyle(
            dialog.querySelector('.session-dialog-countdown')).color,
        warning: token('--warning'),
        error: getComputedStyle(dialog.querySelector('.session-dialog-error')).color,
        danger: token('--danger'),
        heading: parseFloat(heading.fontSize),
        headingToken: parseFloat(root.getPropertyValue('--text-xl'))
            * parseFloat(root.fontSize),
    };
    probe.remove();
    return result;
}"""


@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_a_converted_pages_session_dialog_is_the_family_dialog(
    page, component_origin, scheme
):
    """On a converted page, which loads no ui-v1.css, the warning still has
    an opaque surface, the family's text and status colours and corners, and
    a section heading, in both schemes (session-v1.css's classic tokens are absent)."""
    from playwright.sync_api import expect

    page.emulate_media(color_scheme=scheme)
    page.clock.install(time=NOW)
    page.goto(component_origin + "/home")
    page.clock.fast_forward(56 * 60 * 1000)
    dialog = page.locator("dialog.session-dialog")
    expect(dialog).to_be_visible()
    found = dialog.evaluate(CONVERTED_DIALOG)
    assert found["background"] == found["surface"] != "rgba(0, 0, 0, 0)", found
    assert found["color"] == found["text"], found
    # The countdown and the error line take the family's status colours,
    # not session-v1.css's missing classic ones.
    assert found["countdown"] == found["warning"], found
    assert found["error"] == found["danger"], found
    assert abs(found["radius"] - found["radiusToken"]) <= 0.5, found
    assert abs(found["heading"] - found["headingToken"]) <= 0.5, found


def test_admin_dialog_defers_to_activity_in_another_tab(page, component_origin):
    """A passive status read showing a later deadline suppresses the warning."""
    from playwright.sync_api import expect

    page.clock.install(time=NOW)
    statuses = []

    def status(route):
        """Another tab renewed the session; this read renews nothing itself."""
        statuses.append(route.request)
        route.fulfill(
            json={
                "state": "active",
                "server_now": (NOW + timedelta(minutes=55)).isoformat(),
                "idle_deadline": (NOW + timedelta(hours=1, minutes=50)).isoformat(),
                "absolute_deadline": (NOW + timedelta(hours=12)).isoformat(),
            }
        )

    page.route("**/admin/session/status", status)
    page.goto(component_origin + "/home")
    page.clock.fast_forward(56 * 60 * 1000)
    page.evaluate("() => true")  # one round trip after the clock jump
    expect(page.locator("dialog.session-dialog")).to_be_hidden()
    assert statuses and all(request.method == "GET" for request in statuses)


@pytest.mark.parametrize("failure", ["http", "transport"])
def test_admin_dialog_ignores_a_failed_status_read(page, component_origin, failure):
    """A 5xx or a network failure is not a sign-out: no dialog opens (#755 L3)."""
    from playwright.sync_api import expect

    page.clock.install(time=NOW)
    statuses = []

    def status(route):
        """The status endpoint is unavailable or unreachable."""
        statuses.append(route.request)
        if failure == "transport":
            route.abort("failed")
        else:
            route.fulfill(status=503, json={"state": "unavailable"})

    page.route("**/admin/session/status", status)
    page.goto(component_origin + "/home")
    page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
    page.clock.fast_forward(2000)
    page.evaluate("() => true")  # one round trip after the clock jump
    assert statuses
    expect(page.locator("dialog.session-dialog")).to_be_hidden()


def hung_status(page, origin):
    """Open a page whose status reads get no answer, four minutes before the
    deadline it knows; return those reads (one so far). The clock is paused,
    so it moves only when the test moves it."""
    page.clock.install(time=NOW)
    held = []
    page.route("**/admin/session/status", lambda route: held.append(route))
    page.goto(origin + "/home")
    page.clock.pause_at(NOW + timedelta(minutes=56))
    recorded(page, held, 1)
    return held


def active(minutes, left=60):
    """The status ``minutes`` after NOW, with ``left`` minutes to go."""
    seen = NOW + timedelta(minutes=minutes)
    return {
        "state": "active",
        "server_now": seen.isoformat(),
        "idle_deadline": (seen + timedelta(minutes=left)).isoformat(),
        "absolute_deadline": (NOW + timedelta(hours=12)).isoformat(),
    }


def test_a_hung_status_read_never_holds_the_warning_back(page, component_origin):
    """With no answer for 10 seconds the warning opens on the deadlines
    already known, and its countdown runs (#3785). Even past the deadline a
    missing answer is no "signed out"; the server's 401 to a later read is."""
    held = hung_status(page, component_origin)
    page.clock.run_for(8_000)
    hidden(page.locator("dialog.session-dialog"))
    page.clock.run_for(3_000)
    visible(page.locator("#session-warning"))
    countdown = page.locator("[data-session-countdown]")
    before = countdown.text_content()
    page.clock.run_for(5_000)
    assert countdown.text_content() != before
    page.clock.run_for(4 * 60 * 1000)
    visible(page.locator("#session-warning"))
    hidden(page.locator("#session-expired"))
    assert countdown.text_content() == "0:00" and len(held) == 1
    # Later than the proxy waits for the server, it is asked again.
    page.clock.run_for(135_000)
    recorded(page, held, 2)
    assert all(route.request.method == "GET" for route in held)
    held[1].fulfill(status=401, json={"state": "signed_out"})
    visible(page.locator("#session-expired"))


@pytest.mark.parametrize("seconds", [25, 330])
def test_a_late_status_answer_closes_the_warning(page, component_origin, seconds):
    """A slow answer that shows another tab's activity still counts, even
    when it comes after the deadline this tab knew: nobody still signed in
    is told otherwise (#3785)."""
    held = hung_status(page, component_origin)
    page.clock.run_for(seconds * 1000)
    visible(page.locator("#session-warning"))
    hidden(page.locator("#session-expired"))
    held[0].fulfill(json=active(56))
    hidden(page.locator("dialog.session-dialog"))


def test_the_warning_after_a_late_answer_comes_in_time(page, component_origin):
    """The time a late answer spent on its way is no clock difference: the
    next warning opens five minutes before the server's deadline (#3785)."""
    held = hung_status(page, component_origin)
    page.clock.run_for(200_000)
    # Read by the server at 56:00, with 34 minutes left: until 90:00.
    held[0].fulfill(json=active(56, left=34))
    dialog = page.locator("dialog.session-dialog")
    hidden(dialog)
    page.clock.pause_at(NOW + timedelta(minutes=84, seconds=50))
    page.clock.run_for(5_000)
    hidden(dialog)
    assert len(held) == 1
    # A few seconds more: the page's clock trails by its load time.
    page.clock.run_for(10_000)
    recorded(page, held, 2)
    held[1].fulfill(json=active(85, left=5))
    visible(dialog)


def test_coming_back_to_the_tab_asks_again_while_a_check_hangs(page, component_origin):
    """The person need not wait for a check that hangs: returning to the tab
    sends another, whose answer closes the warning (#3785)."""
    held = hung_status(page, component_origin)
    page.clock.run_for(32_000)
    dialog = page.locator("dialog.session-dialog")
    visible(dialog)
    assert len(held) == 1
    page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
    recorded(page, held, 2)
    held[1].fulfill(json=active(56.5))
    hidden(dialog)
    # The older check's answer, coming last, changes nothing.
    held[0].fulfill(status=401, json={"state": "signed_out"})
    page.evaluate("() => true")  # one round trip after the answer
    page.clock.run_for(2_000)
    hidden(dialog)


def test_a_failed_check_never_overrules_a_pending_stay_signed_in(
    page, component_origin
):
    """Past the deadline a check that fails says "signed out", but not while
    Stay signed in, pressed in time, still waits for its answer (#3785)."""
    held = hung_status(page, component_origin)
    renewals = []
    page.route("**/admin/session/renew", lambda route: renewals.append(route))
    page.clock.run_for(12_000)
    dialog = page.locator("dialog.session-dialog")
    visible(dialog)
    page.locator("[data-session-stay]").press("Enter")
    recorded(page, renewals, 1)
    held[0].fulfill(status=503, json={"state": "unavailable"})
    page.route(
        "**/admin/session/status",
        lambda route: route.fulfill(status=503, json={"state": "unavailable"}),
    )
    page.clock.run_for(4 * 60 * 1000)
    page.evaluate("() => true")  # one round trip after the failed checks
    page.clock.run_for(2_000)
    hidden(page.locator("#session-expired"))
    renewals[0].fulfill(json=active(56.2))
    hidden(dialog)


@pytest.mark.parametrize("late", ["signed_out", "old_deadline"])
def test_an_answer_from_before_stay_signed_in_changes_nothing(
    page, component_origin, late
):
    """Stay signed in works while a status read hangs, and that read's late
    answer neither ends the session nor brings the warning back (#3785)."""
    held = hung_status(page, component_origin)
    page.route("**/admin/session/renew", lambda route: route.fulfill(json=active(56.2)))
    page.clock.run_for(12_000)
    dialog = page.locator("dialog.session-dialog")
    visible(dialog)
    page.locator("[data-session-stay]").press("Enter")
    hidden(dialog)
    if late == "signed_out":
        held[0].fulfill(status=401, json={"state": "signed_out"})
    else:
        held[0].fulfill(json=active(56, left=4))
    page.evaluate("() => true")  # one round trip after the answer
    page.clock.run_for(15_000)
    hidden(dialog)
    assert len(held) == 1


def unanswered_stay(page, origin):
    """Press Stay signed in in an open warning and give it no answer; return
    the dialog, its button, its error line and the held renewals."""
    hung_status(page, origin)
    renewals = []
    page.route("**/admin/session/renew", lambda route: renewals.append(route))
    page.clock.run_for(12_000)
    dialog = page.locator("dialog.session-dialog")
    visible(dialog)
    stay = page.locator("[data-session-stay]")
    stay.press("Enter")
    recorded(page, renewals, 1)
    return dialog, stay, page.locator("[data-session-error]"), renewals


NOT_ANSWERED = "The server has not answered yet. Check your connection and try again."
UNREACHABLE = "The server could not be reached. Check your connection and try again."


@pytest.mark.parametrize("width", [320, 1280])
def test_stay_signed_in_can_be_pressed_again_without_an_answer(
    page, component_origin, width
):
    """After 30 seconds the button works again and the dialog says that there
    is no answer yet; the first request runs on (#3991). The words have room
    kept for them, so the button never moves (UI-R-011)."""
    from playwright.sync_api import expect

    page.set_viewport_size({"width": width, "height": 800})
    dialog, stay, error, renewals = unanswered_stay(page, component_origin)
    expect(error).to_have_text("")
    before = stay.bounding_box()
    page.clock.run_for(28_000)
    stay.press("Enter")  # Still busy: sends nothing.
    expect(stay).to_have_attribute("aria-disabled", "true")
    expect(error).to_have_text("")
    page.clock.run_for(3_000)
    expect(error).to_have_text(NOT_ANSWERED)
    expect(error).to_have_attribute("role", "alert")
    assert stay.bounding_box() == before
    expect(stay).not_to_have_attribute("aria-disabled", "true")
    expect(stay).not_to_have_attribute("aria-busy", "true")
    assert len(renewals) == 1
    stay.press("Enter")
    recorded(page, renewals, 2)
    expect(error).to_have_text("")
    expect(stay).to_have_attribute("aria-disabled", "true")
    # The first press's failure changes nothing while the second waits.
    renewals[0].abort()
    settle(page)
    expect(error).to_have_text("")
    expect(stay).to_have_attribute("aria-disabled", "true")
    renewals[1].abort()
    expect(error).to_have_text(UNREACHABLE)
    assert stay.bounding_box() == before
    expect(stay).not_to_have_attribute("aria-disabled", "true")
    visible(dialog)


def settle(page):
    """Let the page take in an answer just given, and its clock tick."""
    page.evaluate("() => true")  # one round trip after the answer
    page.clock.run_for(1_000)


# How the presses of Stay signed in, 1 to 3, may be answered, in the order the
# answers come, and what the dialog then is. One press can replace the session
# (changed roles) and so refuse the others, so 401 is the end only when no press
# was granted since it was sent and none still waits (#3991). A press left out
# has no answer.
ORDERS = [
    ("1:200 2:401", "closed"),
    ("2:401 1:200", "closed"),
    ("1:401 2:200", "closed"),
    ("2:200 1:401", "closed"),
    ("1:200 2:503", "closed"),
    ("2:503 1:200", "closed"),
    ("1:401 2:401", "ended"),
    ("2:401 1:401", "ended"),
    ("1:503 2:401", "ended"),
    ("2:503 1:401", "ended"),
    ("1:401 2:503", UNREACHABLE),
    ("2:401 1:503", NOT_ANSWERED),
    ("2:401", NOT_ANSWERED),
    ("2:503", UNREACHABLE),
    ("1:401", ""),
    ("3:401 2:401 1:200", "closed"),
    ("1:200 3:401 2:401", "closed"),
    ("2:200 1:401 3:401", "closed"),
    ("1:401 2:200 3:401", "closed"),
    ("3:401 1:503 2:200", "closed"),
    ("2:401 3:200 1:401", "closed"),
    ("1:401 3:503 2:401", "ended"),
    ("3:401 2:401 1:401", "ended"),
    ("1:401 2:401 3:401", "ended"),
    ("1:401 2:401", "", 3),
    ("3:401 2:503", NOT_ANSWERED),
]


@pytest.mark.parametrize("order", ORDERS, ids=lambda order: order[0].replace(" ", ","))
def test_every_order_of_answers_to_stay_signed_in(page, component_origin, order):
    """A press that is granted keeps the sign-in whatever the others are told."""
    from playwright.sync_api import expect

    answers, expected, *presses = order
    steps = [(int(step[0]) - 1, int(step[2:])) for step in answers.split()]
    count = presses[0] if presses else max(2, *(press + 1 for press, _ in steps))
    dialog, stay, error, renewals = unanswered_stay(page, component_origin)
    for press in range(2, count + 1):
        page.clock.run_for(31_000)
        stay.press("Enter")
        recorded(page, renewals, press)
    for press, status in steps:
        body = active(57.5) if status == 200 else {"state": "refused"}
        renewals[press].fulfill(status=status, json=body)
        settle(page)
    if expected == "closed":
        hidden(dialog)
        page.clock.run_for(35_000)
        hidden(dialog)
    elif expected == "ended":
        visible(page.locator("#session-expired"))
    else:
        visible(page.locator("#session-warning"))
        expect(error).to_have_text(expected)
        hidden(page.locator("#session-expired"))


def test_a_status_read_never_ends_the_session_while_a_press_waits(
    page, component_origin
):
    """The press's late answer may hold the cookie the read went without
    (#3991). Once it can't come any more (the proxy gives up at 380 seconds)
    the server's 401 counts, and what follows changes nothing."""
    held = hung_status(page, component_origin)
    renewals = []
    page.route("**/admin/session/renew", lambda route: renewals.append(route))
    page.clock.run_for(12_000)
    visible(page.locator("#session-warning"))
    page.locator("[data-session-stay]").press("Enter")
    recorded(page, renewals, 1)
    held[0].fulfill(status=401, json={"state": "signed_out"})
    settle(page)
    visible(page.locator("#session-warning"))
    page.clock.run_for(30_000)
    recorded(page, held, 2)
    page.clock.run_for(386_000)
    recorded(page, held, 3)
    hidden(page.locator("#session-expired"))
    held[2].fulfill(status=401, json={"state": "signed_out"})
    visible(page.locator("#session-expired"))
    renewals[0].fulfill(json=active(63))
    settle(page)
    visible(page.locator("#session-expired"))


def test_a_press_from_before_the_last_grant_holds_nothing_back(page, component_origin):
    """Press 1 hangs and press 2 is granted. When the warning comes back,
    press 3's refusal is the end although press 1 still has no answer."""
    dialog, stay, _, renewals = unanswered_stay(page, component_origin)
    page.clock.run_for(31_000)
    stay.press("Enter")
    recorded(page, renewals, 2)
    renewals[1].fulfill(json=active(56.7, left=5.5))
    hidden(dialog)
    page.clock.run_for(50_000)
    visible(dialog)
    stay.press("Enter")
    recorded(page, renewals, 3)
    renewals[2].fulfill(status=401, json={"state": "signed_out"})
    visible(page.locator("#session-expired"))


def test_admin_dialog_names_the_time_limit_when_it_ends(page, component_origin):
    """Past the absolute limit the ended dialog names the limit, not inactivity."""
    from playwright.sync_api import expect

    page.clock.install(time=NOW)
    page.route(
        "**/admin/session/status",
        lambda route: route.fulfill(
            json={
                "state": "active",
                "server_now": NOW.isoformat(),
                "idle_deadline": (NOW + timedelta(minutes=4)).isoformat(),
                "absolute_deadline": (NOW + timedelta(minutes=4)).isoformat(),
            }
        ),
    )
    page.goto(component_origin + "/home")
    page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
    page.clock.fast_forward(2000)
    expect(page.locator("#session-warning")).to_be_visible()
    # Later reads find no answer (the component server has no status), so
    # the countdown runs out on the deadlines already adopted.
    page.unroute("**/admin/session/status")
    page.clock.fast_forward(5 * 60 * 1000)
    expect(page.locator("#session-expired")).to_be_visible()
    expect(page.locator('[data-session-ended="limit"]')).to_be_visible()
    expect(page.locator('[data-session-ended="idle"]')).to_be_hidden()
    expect(page.locator('[data-session-ended="other"]')).to_be_hidden()
    expect(page.locator("dialog.session-dialog")).to_have_attribute(
        "aria-describedby", "session-ended-limit session-ended-next"
    )


def test_admin_dialog_near_absolute_limit_offers_sign_in_only(page, component_origin):
    """Renewal cannot pass the absolute limit, so the dialog does not offer it."""
    from playwright.sync_api import expect

    page.clock.install(time=NOW)
    page.route(
        "**/admin/session/status",
        lambda route: route.fulfill(
            json={
                "state": "active",
                "server_now": NOW.isoformat(),
                "idle_deadline": (NOW + timedelta(minutes=4)).isoformat(),
                "absolute_deadline": (NOW + timedelta(minutes=4)).isoformat(),
            }
        ),
    )
    page.goto(component_origin + "/home")
    page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
    page.clock.fast_forward(2000)
    expect(page.locator("#session-warning")).to_be_visible()
    expect(page.locator("[data-session-message]")).to_contain_text("time limit")
    expect(page.locator("[data-session-stay]")).to_be_hidden()
    expect(page.locator("[data-session-signin]")).to_be_visible()


def test_sign_in_form_posts(page, component_origin):
    """The Admin sign-in starts with an ordinary POST form."""
    page.goto(component_origin + "/login")
    visible(page.get_by_role("button", name="Sign in with Google"))
    assert page.locator("main form").get_attribute("method") == "post"


def test_family_page_without_javascript_explains_it(browser_engine, component_origin):
    """No silent failure: the ungated Family page explains what JavaScript adds.

    The Family portal is not gated (#565), so a plain script-off context
    loads it as a parishioner's browser would.
    """
    context = browser_engine.new_context(java_script_enabled=False)
    try:
        page = context.new_page()
        page.goto(component_origin + "/family")
        visible(page.locator("noscript"))
        assert "enable JavaScript" in page.locator("noscript").inner_text()
    finally:
        context.close()


def test_parish_editor_retains_native_form_validation_and_timezone_scope(
    page, component_origin
):
    """Profile forms retain native validation and prospective timezone guidance."""
    page.goto(component_origin + "/parish-settings")
    assert "Existing campaign time zones" in page.locator("main").inner_text()
    name = page.get_by_label("Parish name")
    name.fill("")
    assert not name.evaluate("field => field.checkValidity()")
    name.fill("A renamed parish")
    assert name.evaluate("field => field.checkValidity()")
    # The form's Review is labelled Save, as a compact review's (#1356).
    visible(page.get_by_role("button", name="Save", exact=True))


def test_ministry_preview_preserves_operational_indicators(page, component_origin):
    """Configuration pages do not replace the persistent Admin navigation/header."""
    for path in ("/ministries", "/configuration-request"):
        page.goto(component_origin + path)
        visible(page.locator("[data-background-indicator]"))
        visible(page.get_by_role("complementary", name="Testing mode"))


def test_shared_table_selection_enables_bulk_actions(page, component_origin):
    """Select all chooses every row on the page and enables the bulk buttons.

    Mail schedules' table is the example since Ministries lost its row
    selection (#1267)."""
    page.goto(component_origin + "/schedule-list")
    delete = page.get_by_role("button", name="Delete selected", exact=True)
    assert delete.is_disabled()
    rows = page.locator("input[data-select-row]")
    assert rows.count() >= 2
    page.get_by_role("button", name="Select all").click()
    assert rows.evaluate_all("nodes => nodes.every(node => node.checked)")
    visible(page.get_by_text(f"{rows.count()} selected"))
    assert delete.is_enabled()
    page.get_by_role("button", name="Clear selection").click()
    assert delete.is_disabled()
    rows.first.check()
    header = page.get_by_label("Select every scheduled email that can be deleted")
    assert header.evaluate("node => node.indeterminate")


def test_sortable_headings_state_and_name_their_direction(page, component_origin):
    """Sort headings are plain links: aria-sort marks the sorted column and
    each link's accessible name says which direction it will choose."""
    page.goto(component_origin + "/background")
    created = page.get_by_role("columnheader", name="Created")
    assert created.get_attribute("aria-sort") == "descending"
    assert page.locator("th[aria-sort]").count() == 1
    link = page.get_by_role("link", name="Created (sort ascending)")
    assert "sort=created" in link.get_attribute("href")
    task = page.get_by_role("link", name="Task (sort ascending)")
    assert "sort=task" in task.get_attribute("href")
    visible(page.get_by_text("Page 1 of 2").first)


def test_campaign_modules_hide_and_disable_unselected_fields(page, component_origin):
    """Conditional groups cannot accidentally post data from a disabled module."""
    page.goto(component_origin + "/campaign-settings")
    ministry = page.get_by_role("group", name="Ministry selections")
    financial = page.get_by_role("group", name="Commitment and comparison periods")
    assert not ministry.is_visible() and not financial.is_visible()
    page.get_by_label("Ministry stewardship").check()
    visible(ministry)
    # Campaign settings edit an existing campaign (New campaign is retired),
    # so checking the module selects nothing by itself.
    included = page.get_by_label("Included Ministries")
    assert included.evaluate("select => select.selectedOptions.length") == 0
    included.select_option("4")
    page.get_by_label("Financial stewardship").check()
    visible(financial)
    page.get_by_label("Commitment period start").fill("2027-01-01")
    page.get_by_label("Financial stewardship").uncheck()
    posted = page.locator("[data-campaign-form]").evaluate(
        "form => Array.from(new FormData(form).keys())"
    )
    assert "financial_start" not in posted and "fund_duids" not in posted
    assert "ministry_duids" in posted


def test_family_presence_is_visible_only_bounded_and_carries_no_answers(
    page, component_origin
):
    """Presence posts neither answers nor activity claims and stops after expiry."""
    page.clock.install(time=NOW)
    requests = []

    def observe(route):
        """Record the exact wire contract and finish its bounded passive request."""
        requests.append(route.request)
        route.fulfill(
            status=200, content_type="application/json", body='{"recorded":true}'
        )

    page.route("**/family/presence", observe)
    page.goto(component_origin + "/family")
    page.wait_for_load_state("networkidle")
    assert len(requests) == 1 and requests[0].post_data == "section=welcome"
    page.clock.fast_forward(29000)
    assert len(requests) == 1
    page.evaluate(
        "Object.defineProperty(document, 'hidden', {configurable:true, get:()=>true})"
    )
    page.clock.fast_forward(31000)
    assert len(requests) == 1
    page.evaluate(
        "Object.defineProperty(document, 'hidden', {configurable:true, get:()=>false})"
    )
    with page.expect_response("**/family/presence"):
        page.clock.fast_forward(30000)
    page.wait_for_load_state("networkidle")
    assert len(requests) == 2
    page.clock.fast_forward(5 * 60 * 60 * 1000)
    assert len(requests) == 2


def test_admin_presence_poll_is_passive_and_shows_service_failure(
    page, component_origin
):
    """Header polling is read-only and a failure is not represented as zero presence."""
    from playwright.sync_api import expect

    page.clock.install(time=NOW)
    requests = []

    def observe(route):
        """First return a count, then a retriable failure without private error text."""
        requests.append(route.request)
        route.fulfill(
            status=200 if len(requests) == 1 else 503,
            content_type="application/json",
            body='{"count":1234}',
        )

    page.route("**/admin/presence?format=count", observe)
    with page.expect_response("**/admin/presence?format=count"):
        page.goto(component_origin + "/home")
    expect(page.locator("[data-presence-count]")).to_have_js_property(
        "textContent", "1,234"
    )
    assert requests[0].method == "GET" and not requests[0].post_data
    with page.expect_response("**/admin/presence?format=count"):
        page.clock.fast_forward(30000)
    expect(page.locator("[data-presence-unavailable]")).to_have_js_property(
        "hidden", False
    )
    # The failure sentence takes the pill's place (#1643), but the last good
    # count stays in the page; it is never overwritten with zero.
    assert page.locator("[data-presence-count]").text_content() == "1,234"


def axe_violations(page, axe_source):
    """Run the pinned axe scanner against the page's current state."""
    page.evaluate(axe_source)
    return page.evaluate("""async () => (await axe.run(document, {
        runOnly: {type: 'tag', values: ['wcag2a', 'wcag2aa', 'wcag21aa', 'wcag22aa']}
    })).violations.map(({id, impact, nodes}) => ({
        id, impact, targets: nodes.map(n => n.target)
    }))""")


def shown_step_list(page, stepper, width):
    """The stepper's one shown step list, opened from the keyboard if narrow.

    At 64rem and wider the open copy is shown and the disclosure is not
    (#1404); narrower, the disclosure is shown collapsed and opens with its
    summary. Exactly one copy is ever shown, so it is met once.
    """
    wide = stepper.locator(".setup-stepper-wide .setup-steps")
    narrow = stepper.locator(".setup-stepper-list .setup-steps")
    if width >= 1024:
        visible(wide)
        assert stepper.locator(".setup-stepper-list").is_hidden()
        return wide
    assert wide.is_hidden() and narrow.is_hidden()
    stepper.locator(".setup-stepper-list summary").focus()
    page.keyboard.press("Enter")
    visible(narrow)
    return narrow


@pytest.mark.parametrize("width", [320, 1280])
def test_setup_stepper_is_compact_and_its_full_list_stays_accessible(
    page, component_origin, axe_source, width
):
    """A short summary; the ordered list is open on a wide screen (#1404) and
    opens from the keyboard on a narrow one."""
    page.set_viewport_size({"width": width, "height": 900})
    page.goto(component_origin + "/setup-testing")
    stepper = page.locator(".setup-stepper")
    assert "Step 3 of 12: Testing recipient" in stepper.inner_text()
    assert "1 of 12 steps completed" in stepper.inner_text()
    # Far shorter than fifteen stacked cards, even at phone width (where the
    # list is still collapsed), and with the list open in two columns. At
    # 320px the step bar's twelve 44px segments wrap into two rows of eight
    # (#1406, ui-conventions "Step bars"), so the summary measures 278-302px
    # in CI's Linux engines.
    assert stepper.bounding_box()["height"] < (320 if width == 320 else 480)
    steps = shown_step_list(page, stepper, width)
    current = steps.locator('[aria-current="step"]')
    assert "Current step" in current.inner_text()
    assert "Completed" in steps.locator(".setup-step-done").first.inner_text()
    links = steps.locator("a")
    assert links.count() >= 2
    assert all(
        box["height"] >= 44
        for box in links.evaluate_all(
            "nodes => nodes.map(node => node.getBoundingClientRect().toJSON())"
        )
    )
    # The list holds only links, which Tab skips in macOS WebKit (#1043).
    if width >= 1024:
        links.first.focus()
    else:
        tab_to_next(page)
    assert page.evaluate("document.activeElement.closest('.setup-steps') !== null")
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    assert axe_violations(page, axe_source) == []


def tip_shown(locator):
    """Whether a step bar segment's floating tooltip is drawn."""
    return locator.evaluate("node => getComputedStyle(node, '::after').display") == (
        "block"
    )


@pytest.mark.parametrize("width", [320, 1280])
def test_setup_step_bar_links_open_steps_and_explains_the_rest(
    page, component_origin, width
):
    """Each open step's segment is a link; a blocked one only shows why (#1402)."""
    page.set_viewport_size({"width": width, "height": 900})
    failures = []
    page.on("pageerror", lambda error: failures.append(str(error)))
    opened = []
    # The component server has no wizard pages: answer any setup step page.
    page.route(
        "**/admin/setup/**",
        lambda route: (
            opened.append(route.request.url),
            route.fulfill(content_type="text/html", body="<title>Step</title>"),
        ),
    )
    page.goto(component_origin + "/setup-testing")
    track = page.get_by_role("list", name="Setup steps")
    segments = track.locator("a")
    steps = page.locator(".setup-stepper-list .setup-steps li").evaluate_all(
        "items => items.map(item => ["
        "item.querySelector('.setup-step-label').lastChild.textContent.trim(),"
        "item.querySelector('.setup-step-status').textContent.trim()])"
    )
    assert segments.count() == len(steps) == 12
    names = segments.evaluate_all("nodes => nodes.map(n => n.textContent.trim())")
    tips = segments.evaluate_all("nodes => nodes.map(n => n.dataset.tip)")
    assert names == tips
    for number, (name, (label, status)) in enumerate(zip(names, steps, strict=True), 1):
        assert name.startswith(f"Step {number} of 12: {label}. "), name
        assert name.endswith(status), name
    assert ". Current step. " in names[2]
    assert segments.nth(2).get_attribute("aria-current") == "step"
    # A 44px target each, as on the Family bar, with no horizontal scroll.
    assert all(
        box["height"] >= 44
        for box in segments.evaluate_all(
            "nodes => nodes.map(node => node.getBoundingClientRect().toJSON())"
        )
    )
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    # A step that cannot open yet is not a link: focusable, disabled, and a
    # click only shows its tooltip, moving nothing and opening nothing.
    blocked = segments.nth(5)
    assert blocked.get_attribute("href") is None
    assert blocked.get_attribute("aria-disabled") == "true"
    assert "Not available yet: " in blocked.get_attribute("data-tip")
    before = page.locator(".setup-stepper").bounding_box()
    address = page.url
    # Playwright waits for an aria-disabled control to enable; force sends
    # the real mouse click a reader would.
    blocked.click(force=True)
    assert page.evaluate("document.activeElement.dataset.stepUnavailable === ''")
    assert tip_shown(blocked)
    assert page.locator(".setup-stepper").bounding_box() == before
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    page.wait_for_timeout(200)
    assert page.url == address and opened == []
    # Keyboard focus shows a link's tooltip too; following it only opens its
    # page (a GET, with nothing submitted).
    done = segments.nth(1)
    done.focus()
    assert tip_shown(done)
    address = done.get_attribute("href")
    assert address == "/admin/setup/mail"
    with page.expect_request("**/admin/setup/**") as request:
        done.click()
    assert request.value.method == "GET" and request.value.post_data is None
    assert request.value.url == component_origin + address
    assert not failures


def test_admin_sidebar_and_breadcrumbs_mark_the_current_page(page, component_origin):
    """Desktop shows the sidebar beside the page; narrow screens put it in
    the drawer behind the top bar's Menu button (#2662)."""
    from playwright.sync_api import expect

    page.set_viewport_size({"width": 1440, "height": 900})
    page.goto(component_origin + "/ministries")
    sidebar = page.get_by_role("navigation", name="Administration")
    current = sidebar.locator('a[aria-current="page"]')
    visible(current)
    assert current.inner_text() == "Ministries"
    menu = page.get_by_role("button", name="Menu")
    expect(menu).to_be_hidden()
    trail = page.get_by_role("navigation", name="Breadcrumb")
    visible(trail.get_by_role("link", name="Home"))
    assert trail.locator('[aria-current="page"]').inner_text() == "Ministries"
    # The sidebar sits beside the content, not above it, on a wide screen.
    side = sidebar.bounding_box()
    main = page.locator("main").bounding_box()
    assert side["x"] + side["width"] <= main["x"] + 1
    page.set_viewport_size({"width": 390, "height": 844})
    page.reload()
    visible(menu)
    # The drawer is closed until the Admin opens it.
    expect(current).to_be_hidden()
    menu.click()
    visible(current)


@pytest.mark.parametrize("width", [320, 1280])
def test_admin_sidebar_groups_are_headings_that_name_their_lists(
    page, component_origin, axe_source, width
):
    """Group titles are small headings that name their link groups (#2662;
    they no longer collapse)."""
    page.set_viewport_size({"width": width, "height": 900})
    page.goto(component_origin + "/admin-navigation")
    toggle = page.get_by_role("button", name="Menu")
    if toggle.is_visible():
        toggle.click()
    sidebar = page.get_by_role("navigation", name="Administration")
    titles = sidebar.get_by_role("heading", level=2)
    assert titles.all_inner_texts() == ["Campaign setup", "Parish data", "System"]
    for name, links in (
        ("Campaign setup", ["Campaign settings", "Dates and mail schedules"]),
        ("Parish data", ["Parish settings", "Ministries"]),
        ("System", ["Background work"]),
    ):
        group = sidebar.get_by_role("list", name=name, exact=True)
        assert group.get_by_role("link").all_inner_texts() == links

    def style(locator, *names):
        """The named computed style values of the first match."""
        return locator.first.evaluate(
            "(node, names) => names.map(name => getComputedStyle(node)[name])",
            list(names),
        )

    # Titles are smaller and bolder than the links, in their colour, and each
    # group stands in a box (#3263); the current page is bolder than the
    # other links.
    link = sidebar.get_by_role("link", name="Campaign settings")
    title_size, title_weight, title_colour = style(
        titles, "fontSize", "fontWeight", "color"
    )
    link_size, link_weight, link_colour = style(link, "fontSize", "fontWeight", "color")
    assert float(title_size[:-2]) < float(link_size[:-2])
    assert int(title_weight) > int(link_weight)
    assert title_colour == link_colour
    current = sidebar.locator('a[aria-current="page"]')
    assert int(style(current, "fontWeight")[0]) > int(link_weight)
    # Each group after the first is spaced from the one before.
    groups = sidebar.locator(".nav-group")
    gaps = groups.evaluate_all(
        "nodes => nodes.slice(1)"
        ".map(node => parseFloat(getComputedStyle(node).marginTop))"
    )
    assert gaps and all(gap > 0 for gap in gaps)
    edges = groups.evaluate_all(
        "nodes => nodes.map(node => getComputedStyle(node).borderTopWidth)"
    )
    assert edges == ["1px"] * 3
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    assert axe_violations(page, axe_source) == []


@pytest.mark.parametrize("width", [390, 1280])
def test_flow_steps_and_return_link_orient_a_configuration_change(
    page, component_origin, axe_source, width
):
    """The change status shows its steps and leads back to its editor (#196)."""
    page.set_viewport_size({"width": width, "height": 900})
    page.goto(component_origin + "/configuration-request")
    steps = page.get_by_role("list", name="Steps")
    visible(steps)
    assert steps.locator("li").count() == 3
    current = steps.locator('[aria-current="step"]')
    assert current.count() == 1
    assert "Apply" in current.inner_text()
    # Completed steps say so in text, not only by color.
    assert steps.locator("li").first.text_content().endswith("(done)")
    trail = page.get_by_role("navigation", name="Breadcrumb")
    visible(trail.get_by_role("link", name="Parish settings"))
    visible(page.get_by_role("link", name="Return to Parish settings"))
    # The steps sit between the trail and the heading and never overflow.
    top = page.get_by_role("heading", level=1).bounding_box()["y"]
    assert trail.bounding_box()["y"] < steps.bounding_box()["y"] < top
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    assert axe_violations(page, axe_source) == []


@pytest.mark.parametrize("width", [390, 1280])
def test_go_live_steps_wrap_without_overflow(page, component_origin, axe_source, width):
    """All four Go live steps fit a phone, never scrolling (#196): Production
    activation's step bar while initial mail is prepared (#1585 slice 5)."""
    from playwright.sync_api import expect

    page.set_viewport_size({"width": width, "height": 900})
    page.goto(component_origin + "/go-live-steps")
    steps = page.get_by_role("list", name="Go live steps")
    visible(steps)
    assert steps.locator("li").count() == 4
    current = steps.locator('[aria-current="step"]')
    assert current.count() == 1
    expect(page.locator(".setup-stepper-current")).to_have_text(
        "Step 4 of 4: Activation"
    )
    expect(page.locator(".setup-stepper-count")).to_have_text("3 of 4 steps completed")
    # No numbered flow list beside it: one step indicator per page.
    assert page.locator(".flow-steps").count() == 0
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    assert axe_violations(page, axe_source) == []


@pytest.mark.parametrize("width", [390, 1280])
def test_menu_sign_out_is_a_keyboard_reachable_csrf_post(page, component_origin, width):
    """Sign out ends the sidebar; on phones it is in the drawer (#2662)."""
    from playwright.sync_api import expect

    page.route(
        "**/admin/logout",
        lambda route: route.fulfill(content_type="text/html", body="Signed out"),
    )
    page.set_viewport_size({"width": width, "height": 900})
    page.goto(component_origin + "/home")
    sidebar = page.locator("#sidebar")
    button = sidebar.get_by_role("button", name="Sign out", exact=True)
    if width < 900:
        # The drawer is closed until the Admin opens it.
        toggle = page.get_by_role("button", name="Menu")
        expect(toggle).to_have_attribute("aria-expanded", "false")
        toggle.click()
    visible(button)
    assert page.get_by_role("button", name="Sign out", exact=True).count() == 1
    assert page.get_by_text("Stewardship and census").count() == 0
    button.focus()
    with page.expect_request("**/admin/logout") as submitted:
        button.press("Enter")
    assert submitted.value.method == "POST"
    assert set(parse_qs(submitted.value.post_data)) == {"csrfmiddlewaretoken"}


def test_web_only_page_editor_has_no_plain_text_panel(page, component_origin):
    """Web-only pages (#259) show no plain-text controls; the editor still works."""
    page.goto(component_origin + "/content-settings-page")
    editor = page.locator("[data-content-editor]")
    visible(editor)
    assert page.locator("[data-plain-text]").count() == 0
    assert page.locator('textarea[name="text"]').count() == 0
    assert page.locator('input[name="generate_text"]').count() == 0
    editor.fill("Welcome edit")
    assert "Welcome edit" in page.locator('textarea[name="html"]').input_value()


def test_refresh_task_page_says_what_it_is_doing(page, component_origin):
    """A refresh run names its kind, its step, its count and why it restarted."""
    page.goto(component_origin + "/background-task")
    visible(page.get_by_text("Full refresh", exact=True))
    visible(page.get_by_text("Downloading from ParishSoft…"))
    visible(page.get_by_text("1,000 of 4,000 records checked"))
    # Its step is the shared stage boxes (#1579), not a "Step:" line.
    stages = page.get_by_role("list", name="Parts of the refresh")
    visible(
        stages.locator('[data-refresh-stage="fetching"][data-stage-state="active"]')
    )
    assert page.get_by_text("Step:", exact=False).count() == 0
    visible(page.get_by_text("server restarted", exact=False))
    assert page.get_by_text("Waiting for progress details").count() == 0
