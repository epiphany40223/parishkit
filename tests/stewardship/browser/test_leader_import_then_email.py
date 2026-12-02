"""Import, then email: one dialog, two steps, in real browsers (#2419).

Admin-portal spec "Import, then email"; UX conventions "Review dialog", a
two-step review. Step 1 of 2 imports the chosen ParishSoft Ministry leaders;
once its Apply is applied the same dialog stays open, says "Imported.
Preparing the email…" in its reserved status line while the page is redrawn
behind it (the import's own line written without focus, the leaders form
inert), and then shows Step 2 of 2: the email review for exactly the
imported leaders, read by posting the step's marker and request key (never
an address) to the step's own address, with focus on its heading. Send 1
email ends on the import's line, which says both times; Not now keeps the
import and offers the step again (Email them now) in the line's reserved
slot. Mail paused at the import's review means no step is offered; a step
refused after the import says the leaders were imported. Nothing moves
under the reader and the page never reloads. A Send whose answer is lost
ends on a neutral line with no Email them now; nothing else opens while
Email them now's review is read; a step that never answers is abandoned
after 30 s (a fake clock) and the dialog can be closed again. Pages and
POST answers are user_components'; lost and held answers are route
interceptions.
"""

import re
from urllib.parse import parse_qs

import pytest

from .user_components import (
    LEADERS,
    LIST,
    LIST_CONFIRM,
    LIST_FOLLOW,
    LIST_FOLLOW_ALL,
    LIST_FOLLOW_GONE,
    LIST_PAUSED,
    LIST_STEP_REFUSED,
    STEP,
    STEP_ALL,
    STEP_REFUSED,
)
from .waits import eventually, hidden, visible

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)
FOCUSED = "document.activeElement && document.activeElement.id"
NEXT = "Next, you can review an email telling them how to sign in."
WORKING = "Imported. Preparing the email…"
# Step 2 of 2 is shown (focus is on the dialog's heading in both steps).
STEPPED = (
    "document.querySelector('#leader-review [data-review-step]').textContent"
    " === 'Step 2 of 2: Email'"
)
TIME = r"\d{1,2}:\d{2}\s?[AP]M"
# The dialog's place line and status line, and the leaders table's top, as
# the recorder below reads them.
RECORD = """() => {
  const dialog = document.getElementById("leader-review");
  window.stepLog = [];
  const note = () => window.stepLog.push({
    at: performance.now(),
    step: dialog.querySelector("[data-review-step]").textContent,
    status: dialog.querySelector("[data-confirm-status]").textContent,
    focused: document.activeElement && document.activeElement.id,
  });
  new MutationObserver(note).observe(dialog,
    {subtree: true, childList: true, characterData: true});
}"""
TABLE_TOP = (
    "Math.round(document.querySelector('#leaders-table')"
    ".getBoundingClientRect().top + window.scrollY)"
)

# The kept line once the step's Send may have reached the server (#2547's
# review): neutral, pointing at Last emailed, with no action.
UNKNOWN = (
    rf"1 leader imported at {TIME}; the email may have been sent\. Check Last emailed\."
)
# The line is whole: neither cut short nor overflowing its reserved lines.
WHOLE = (
    "(() => { const line = document.getElementById('leaders-outcome');"
    " return line.scrollWidth <= line.clientWidth"
    " && line.scrollHeight <= line.clientHeight; })()"
)


def watch(page):
    """Fail on any script error, record every POST, and mark the page so a
    reload shows."""
    failures, posts = [], []
    page.on("pageerror", lambda error: failures.append(str(error)))
    page.on(
        "request",
        lambda request: (
            request.method == "POST"
            and posts.append((request.url, parse_qs(request.post_data or "")))
        ),
    )
    page.evaluate("window.notReloaded = true")
    return failures, posts


def boxes(dialog):
    """Where the dialog's two buttons are."""
    return [
        dialog.locator(selector).bounding_box()
        for selector in ("[data-confirm-accept]", "[data-confirm-cancel]")
    ]


def heading(page):
    """The review dialog's heading: its place line and its title."""
    return (
        page.locator("#leader-review [data-review-step]").inner_text(),
        page.locator("#leader-review [data-review-title-text]").inner_text(),
    )


def import_ann(page, component_origin, width=1280, path=LIST_FOLLOW, step_url=STEP):
    """Import Ann Jones through Step 1 of 2 and wait for Step 2 of 2.

    Checks step 1's words, that its Apply posts only its own fields, that
    the dialog stays open saying it is preparing the email (in its reserved
    line: the buttons do not move) for at least the dwell, with the import's
    line written behind it and the leaders form inert, and that focus then
    moves to step 2's heading.
    """
    page.set_viewport_size({"width": width, "height": 900})
    page.goto(component_origin + path)
    failures, posts = watch(page)
    top = page.evaluate(TABLE_TOP)
    page.get_by_role(
        "checkbox", name=f"Select Jones, Ann ({LEADERS[0]['email']})"
    ).check()
    page.get_by_role("button", name="Import selected").click()
    dialog = page.locator("#leader-review")
    visible(dialog)
    assert heading(page) == ("Step 1 of 2: Import", "Import 1 Ministry leader?")
    assert page.evaluate(FOCUSED) == "leader-review-title"
    assert dialog.locator("#leader-import-summary").inner_text() == (
        f"This adds the chosen leader as a user with the role Ministry leader. {NEXT}"
    )
    # The step's template never reaches the dialog's body.
    assert dialog.locator("template").count() == 0
    before = boxes(dialog)
    page.evaluate(RECORD)
    dialog.get_by_role("button", name="Apply").click()
    eventually(
        page,
        "document.querySelector('#leader-review [data-confirm-status]')"
        f".textContent === {WORKING!r}",
    )
    # Between the steps: the dialog open, its buttons where they were, the
    # import's line written behind it without focus, the form inert.
    assert boxes(dialog) == before
    line = page.locator("#leaders-outcome")
    assert re.fullmatch(rf"1 leader imported at {TIME}\.", line.inner_text())
    assert page.evaluate(FOCUSED) != "leaders-outcome"
    assert page.evaluate("document.getElementById('leader-import').inert")
    eventually(page, STEPPED)
    assert page.evaluate(FOCUSED) == "leader-review-title"
    assert heading(page) == (
        "Step 2 of 2: Email",
        "1 leader imported. Email them now about how to sign in?",
    )
    assert not page.evaluate("document.getElementById('leader-import').inert")
    # The working line was shown, holding focus (so it is heard once), for
    # the dwell before the step changed and focus moved to its heading.
    log = page.evaluate("window.stepLog")
    working = next(entry["at"] for entry in log if entry["status"] == WORKING)
    stepped = next(
        entry["at"] for entry in log if entry["step"] == "Step 2 of 2: Email"
    )
    assert stepped - working >= 1400
    assert all(
        entry["focused"] == "leader-review-status"
        for entry in log
        if working <= entry["at"] < stepped
    )
    # The import's Apply posted only its preview; then the step posted its
    # marker and the import's key, and nothing else but the CSRF token, to
    # its own address.
    applied, step = posts[1], posts[2]
    assert set(applied[1]) == {"csrfmiddlewaretoken", "action", "preview"}
    assert step[0].endswith(step_url)
    assert set(step[1]) == {"csrfmiddlewaretoken", "follow_on", "import"}
    assert step[1]["follow_on"] == ["import"]
    # The tables were redrawn in place behind it, nothing above them moving.
    assert page.evaluate(TABLE_TOP) == top
    return dialog, failures, posts, top


@pytest.mark.parametrize("width", [320, 1280])
def test_the_import_goes_on_to_its_email_step_and_both_are_said(
    page, component_origin, width
):
    """Send 1 email queues it; the import's line says both times."""
    dialog, failures, posts, top = import_ann(page, component_origin, width)
    visible(
        dialog.get_by_text(
            "They are users now. Not now keeps them as users and sends nothing."
        )
    )
    visible(dialog.get_by_text("Nothing is sent until you choose Send 1 email."))
    assert "Each one sends again" not in dialog.inner_text()
    assert dialog.get_by_role("button", name="Apply").count() == 0
    send = dialog.get_by_role("button", name="Send 1 email")
    visible(send)
    visible(dialog.get_by_role("button", name="Not now"))
    send.click()
    hidden(dialog)
    eventually(page, f"({FOCUSED}) === 'leaders-outcome'")
    assert re.fullmatch(
        rf"1 leader imported at {TIME} and emailed at {TIME}\.",
        page.locator("#leaders-outcome").get_attribute("title"),
    )
    sent = posts[3]
    assert sent[0].endswith(STEP)
    assert sent[1]["action"] == ["confirm"] and "follow_on" not in sent[1]
    # The email table's own line stays empty: the reader acted above it.
    assert page.locator("#emails-outcome").inner_text() == ""
    assert page.evaluate(WHOLE)
    visible(page.locator("#emails-table").get_by_text("· Still sending (queued)"))
    assert page.locator("#leaders-outcome-action button").count() == 0
    assert page.evaluate(TABLE_TOP) == top
    assert page.evaluate("window.notReloaded === true")
    assert not failures


@pytest.mark.parametrize("width", [320, 1280])
def test_not_now_keeps_the_import_and_email_them_now_offers_it_again(
    page, component_origin, width
):
    """Not now sends nothing and says so; Email them now, in the line's
    reserved slot, opens step 2 again through the same server checks."""
    dialog, failures, posts, top = import_ann(page, component_origin, width)
    dialog.get_by_role("button", name="Not now").click()
    hidden(dialog)
    eventually(page, f"({FOCUSED}) === 'leaders-outcome'")
    line = page.locator("#leaders-outcome")
    assert re.fullmatch(
        rf"1 leader imported at {TIME}, not emailed yet\.", line.get_attribute("title")
    )
    again = page.locator("#leaders-outcome-action").get_by_role(
        "button", name="Email them now"
    )
    visible(again)
    # The line is whole beside (or, on a phone, above) its action.
    assert page.evaluate(WHOLE)
    # Filling the slot moved nothing; the page shows the line, with its
    # action, never the email table at the page's foot.
    assert page.evaluate(TABLE_TOP) == top
    assert page.evaluate(
        "(() => { const box = document.getElementById('leaders-outcome-action')"
        ".getBoundingClientRect(); return box.top >= -1"
        " && box.bottom <= window.innerHeight + 1; })()"
    )
    assert len(posts) == 3
    again.click()
    visible(dialog)
    eventually(page, f"({FOCUSED}) === 'leader-review-title'")
    assert heading(page)[0] == "Step 2 of 2: Email"
    assert posts[3][0].endswith(STEP) and posts[3][1] == posts[2][1]
    # Escape is Not now too, and the action stays offered.
    page.keyboard.press("Escape")
    hidden(dialog)
    visible(again)
    again.click()
    visible(dialog)
    dialog.get_by_role("button", name="Send 1 email").click()
    hidden(dialog)
    eventually(
        page,
        "/emailed at/.test(document.getElementById('leaders-outcome').title)",
    )
    # Applied: the next applied change on the page ends the offer.
    assert page.locator("#leaders-outcome-action button").count() == 0
    assert page.evaluate(TABLE_TOP) == top
    assert page.evaluate("window.notReloaded === true")
    assert not failures


@pytest.mark.parametrize("width", [320, 1280])
def test_see_the_email_opens_without_moving_the_buttons(page, component_origin, width):
    """The sample is collapsed; opening it keeps the buttons where they are
    and shows the send's own email, its links as text, the guidance in it."""
    dialog, failures, _posts, _top = import_ann(page, component_origin, width)
    sample = dialog.locator("[data-email-sample]")
    assert not sample.is_visible()
    before = boxes(dialog)
    dialog.get_by_text("See the email").click()
    visible(sample)
    assert boxes(dialog) == before
    text = sample.inner_text()
    assert "Google Account" in text and "TEST" in text
    assert sample.locator("a[href]").count() == 0
    assert "https://" not in sample.inner_html()
    # Closed again, nothing moves either.
    dialog.get_by_text("See the email").click()
    assert boxes(dialog) == before
    assert not failures


def test_import_all_goes_on_to_three_emails(page, component_origin):
    """Import all's full review is Step 1 of 2 too; its step reviews all
    three leaders in the plural."""
    page.set_viewport_size({"width": 1280, "height": 900})
    page.goto(component_origin + LIST_FOLLOW_ALL)
    failures, posts = watch(page)
    page.get_by_role("button", name="Import all").click()
    dialog = page.locator("#leader-review")
    visible(dialog)
    assert heading(page) == ("Step 1 of 2: Import", "Import 3 Ministry leaders?")
    visible(dialog.get_by_text(f"Nothing changes until you choose Apply. {NEXT}"))
    dialog.get_by_role("button", name="Apply").click()
    eventually(
        page,
        "/^3 leaders imported at /"
        ".test(document.getElementById('leaders-outcome').textContent)",
    )
    eventually(page, STEPPED)
    assert page.evaluate(FOCUSED) == "leader-review-title"
    assert heading(page) == (
        "Step 2 of 2: Email",
        "3 leaders imported. Email them now about how to sign in?",
    )
    assert posts[2][0].endswith(STEP_ALL)
    dialog.get_by_role("button", name="Send 3 emails").click()
    hidden(dialog)
    eventually(
        page,
        "/^3 leaders imported at .* and emailed at /"
        ".test(document.getElementById('leaders-outcome').title)",
    )
    assert not failures


def test_the_step_opens_though_the_email_section_is_unavailable(page, component_origin):
    """The page redrawn behind the dialog has no email table (no current
    campaign with Ministries): step 2 needs none of its controls, and Not
    now returns focus to the import's line."""
    dialog, failures, _posts, _top = import_ann(
        page, component_origin, path=LIST_FOLLOW_GONE
    )
    assert page.locator("#leader-emails").count() == 0
    dialog.get_by_role("button", name="Not now").click()
    hidden(dialog)
    eventually(page, f"({FOCUSED}) === 'leaders-outcome'")
    visible(page.locator("#leaders-outcome-action").get_by_text("Email them now"))
    assert not failures


def test_paused_mail_offers_no_step(page, component_origin):
    """Mail paused at Review: the import review says so instead of offering
    the email, has no step, and its Apply only imports."""
    page.set_viewport_size({"width": 1280, "height": 900})
    page.goto(component_origin + LIST_PAUSED)
    failures, posts = watch(page)
    page.get_by_role(
        "checkbox", name=f"Select Jones, Ann ({LEADERS[0]['email']})"
    ).check()
    page.get_by_role("button", name="Import selected").click()
    dialog = page.locator("#leader-review")
    visible(dialog)
    assert heading(page) == ("", "Import 1 Ministry leader?")
    assert not dialog.locator("[data-review-step]").is_visible()
    summary = dialog.locator("#leader-import-summary").inner_text()
    assert summary.endswith(
        "Mail is paused, so email them from Email Ministry leaders once it resumes."
    )
    assert NEXT not in summary
    dialog.get_by_role("button", name="Apply").click()
    hidden(dialog)
    eventually(page, f"({FOCUSED}) === 'leaders-outcome'")
    assert re.fullmatch(
        rf"1 leader imported at {TIME}\.",
        page.locator("#leaders-outcome").inner_text(),
    )
    assert len(posts) == 2
    assert page.locator("#leaders-outcome-action button").count() == 0
    assert not failures


def test_a_refused_step_says_the_leaders_were_imported(page, component_origin):
    """Mail paused after the import's review: step 2 is refused in the
    dialog under its own title, starting with the import that was made and
    offering the step again; closing it keeps the import with Email them
    now."""
    dialog, failures, _posts, _top = import_ann(
        page, component_origin, path=LIST_STEP_REFUSED, step_url=STEP_REFUSED
    )
    error = dialog.locator("[data-confirm-error]")
    visible(error)
    text = error.inner_text()
    assert text.startswith("The leaders were imported. Mail is paused")
    assert "Email them now" in text and "choose the leaders" not in text
    assert dialog.get_by_role("button", name="Send 1 email").count() == 0
    dialog.get_by_role("button", name="Not now").click()
    hidden(dialog)
    eventually(page, f"({FOCUSED}) === 'leaders-outcome'")
    assert re.fullmatch(
        rf"1 leader imported at {TIME}, not emailed yet\.",
        page.locator("#leaders-outcome").get_attribute("title"),
    )
    visible(page.locator("#leaders-outcome-action").get_by_text("Email them now"))
    assert not failures


@pytest.mark.parametrize("path", [LIST, LIST_CONFIRM])
def test_an_import_without_a_step_ends_with_the_import(page, component_origin, path):
    """An answer that names no step closes on Apply, as before: no step
    line, no second review, no action."""
    page.set_viewport_size({"width": 1280, "height": 900})
    page.goto(component_origin + path)
    failures, posts = watch(page)
    page.get_by_role(
        "checkbox", name=f"Select Smith, Bob ({LEADERS[1]['email']})"
    ).check()
    page.get_by_role("button", name="Import selected").click()
    dialog = page.locator("#leader-review")
    visible(dialog)
    assert NEXT not in dialog.inner_text()
    assert not dialog.locator("[data-review-step]").is_visible()
    dialog.get_by_role("button", name="Apply").click()
    hidden(dialog)
    eventually(page, f"({FOCUSED}) === 'leaders-outcome'")
    # Settled: nothing more posted, no step offered.
    page.wait_for_load_state("networkidle")
    assert not page.evaluate("document.getElementById('leader-review').open")
    assert not page.evaluate("document.getElementById('leader-import').inert")
    assert len(posts) == 2
    assert page.locator("#leaders-outcome-action button").count() == 0
    assert not failures


def lose_the_send(route):
    """The step's Send never answers (the connection drops); its review does."""
    if "action=confirm" in (route.request.post_data or ""):
        route.abort()
    else:
        route.continue_()


@pytest.mark.parametrize("width", [320, 1280])
def test_a_lost_send_never_offers_the_email_again(page, component_origin, width):
    """#2547's review: Send's answer is lost, so the emails may have been
    queued. Closing the step says so, neutrally, and offers no Email them
    now (not even the one an earlier Not now left), so they are never sent
    twice by mistake; the line is whole and nothing moves."""
    dialog, failures, posts, top = import_ann(page, component_origin, width)
    # An earlier Not now first, so the action is already in the slot.
    dialog.get_by_role("button", name="Not now").click()
    hidden(dialog)
    again = page.locator("#leaders-outcome-action").get_by_role(
        "button", name="Email them now"
    )
    visible(again)
    assert page.evaluate(WHOLE)
    page.route("**" + STEP, lose_the_send)
    again.click()
    visible(dialog)
    eventually(page, STEPPED)
    dialog.get_by_role("button", name="Send 1 email").click()
    error = dialog.locator("[data-confirm-error]")
    visible(error)
    assert error.inner_text().startswith("The server could not be reached.")
    dialog.get_by_role("button", name="Not now").click()
    hidden(dialog)
    eventually(page, f"({FOCUSED}) === 'leaders-outcome'")
    assert re.fullmatch(
        UNKNOWN, page.locator("#leaders-outcome").get_attribute("title")
    )
    assert page.locator("#leaders-outcome-action button").count() == 0
    assert page.evaluate(WHOLE)
    assert page.evaluate(TABLE_TOP) == top
    assert page.evaluate("window.notReloaded === true")
    assert not failures


def test_nothing_else_opens_while_email_them_now_is_read(page, component_origin):
    """#2547's review: while Email them now's review is read, Import
    selected and Email selected do nothing (no post, no dialog); the step
    then opens as usual."""
    dialog, failures, posts, _top = import_ann(page, component_origin)
    dialog.get_by_role("button", name="Not now").click()
    hidden(dialog)
    held = []
    page.route("**" + STEP, lambda route: held.append(route))
    page.locator("#leaders-outcome-action").get_by_role(
        "button", name="Email them now"
    ).click()
    eventually(
        page,
        "document.querySelector('#leaders-outcome-action button')"
        ".getAttribute('aria-disabled') === 'true'",
    )
    count = len(posts)
    page.get_by_role(
        "checkbox", name=f"Select Smith, Bob ({LEADERS[1]['email']})"
    ).check()
    page.get_by_role("button", name="Import selected").click()
    page.locator("#leader-emails").get_by_role("checkbox").last.check()
    page.get_by_role("button", name="Email selected").click()
    assert len(posts) == count
    assert not page.evaluate("document.getElementById('emails-review').open")
    assert not page.evaluate("document.getElementById('leader-review').open")
    assert len(held) == 1
    held[0].continue_()
    visible(dialog)
    eventually(page, f"({FOCUSED}) === 'leader-review-title'")
    assert heading(page)[0] == "Step 2 of 2: Email"
    assert len(posts) == count
    assert not failures


def test_a_hung_step_is_abandoned_and_the_dialog_can_be_closed(page, component_origin):
    """#2547's review: Step 2's review never answers. The dialog stays busy
    (Escape does nothing) until the read's 30 s limit, then says the server
    could not be reached, with Not now and Escape working again; the
    abandoned read is logged with its limit and elapsed time, and closing
    keeps the import with Email them now."""
    page.clock.install()
    page.set_viewport_size({"width": 1280, "height": 900})
    page.goto(component_origin + LIST_FOLLOW)
    failures, _posts = watch(page)
    logged = []
    page.on("console", lambda message: logged.append(message.text))
    page.route("**" + STEP, lambda route: None)  # Never answered.
    page.get_by_role(
        "checkbox", name=f"Select Jones, Ann ({LEADERS[0]['email']})"
    ).check()
    page.get_by_role("button", name="Import selected").click()
    dialog = page.locator("#leader-review")
    visible(dialog)
    dialog.get_by_role("button", name="Apply").click()
    eventually(
        page,
        "document.querySelector('#leader-review [data-confirm-status]')"
        f".textContent === {WORKING!r}",
    )
    page.keyboard.press("Escape")
    assert page.evaluate("document.getElementById('leader-review').open")
    assert page.locator("#leader-review [data-confirm-cancel]").is_disabled()
    page.clock.fast_forward(31000)
    error = dialog.locator("[data-confirm-error]")
    visible(error)
    assert error.inner_text().startswith(
        "The server could not be reached, so nothing was reviewed."
    )
    assert heading(page)[0] == "Step 2 of 2: Email"
    assert not page.locator("#leader-review [data-confirm-cancel]").is_disabled()
    assert any(
        "abandoned" in text and "limit 30000 ms" in text and "elapsed" in text
        for text in logged
    ), logged
    page.keyboard.press("Escape")
    hidden(dialog)
    eventually(page, f"({FOCUSED}) === 'leaders-outcome'")
    assert re.fullmatch(
        rf"1 leader imported at {TIME}, not emailed yet\.",
        page.locator("#leaders-outcome").get_attribute("title"),
    )
    visible(page.locator("#leaders-outcome-action").get_by_text("Email them now"))
    assert not page.evaluate("document.getElementById('leader-import').inert")
    assert not failures
