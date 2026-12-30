"""Save follow-up acts in place on the Ministry follow-up page (#519 PR 2).

The Ministry follow-up request page is served at its real address, and the
fixture server answers each Save with a real Post/Redirect/Get redirect back
to the page (followup_components). Each test sets a mark outside every
region, which only a full page load could lose, as test_in_place.py does.
An Additional information request has no Save since it moved to the review
worklist (#1685), whose decisions test_information_followup.py covers.
"""

from datetime import UTC, datetime, timedelta

import pytest

from parishkit.stewardship.runtime_ingress import MAINTENANCE_PAGE

from .followup_components import (
    GATE_ITEM,
    GATE_UPDATE,
    RESOLVE_ITEM,
    RESOLVE_UPDATE,
    UNSAVED,
)
from .followup_components import ITEM as FOLLOWUP_ITEM
from .followup_components import SAVED as FOLLOWUP_SAVED
from .followup_components import UPDATE as FOLLOWUP_UPDATE
from .test_components import axe_violations
from .test_in_place import (
    MARK,
    MARKED,
    TRY_AGAIN,
    VIEWPORT,
    count_requests,
    scroll_below,
)
from .waits import (
    available,
    greyed,
    has_count,
    has_text,
    hidden,
    painted,
    reads,
    same_place,
    visible,
)

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)

FOLLOWUP_SAVE = "#followup-save"
FOCUSED_SAVE = (
    "document.activeElement.matches(selector) && document.activeElement.isConnected"
)


def answer_with(page, component_origin, url, status, fixture):
    """Answer the next POST to ``url`` with the fixture page at ``fixture``,
    unredirected, as the view answers a refusal or a conflict."""
    body = page.request.get(component_origin + fixture).text()
    page.route(
        component_origin + url,
        lambda route: route.fulfill(
            status=status, content_type="text/html; charset=utf-8", body=body
        ),
    )


def in_viewport(page, selector):
    """Whether the element matching ``selector`` is at least partly on screen."""
    return page.evaluate(
        """selector => {
        const box = document.querySelector(selector).getBoundingClientRect();
        return box.bottom > 0 && box.top < window.innerHeight;
    }""",
        selector,
    )


def test_a_save_refused_for_changed_answers_loads_the_page_and_sends_once(
    page, component_origin
):
    """#3151: a save answered with the changed-answers refusal loads the
    request's page again from its address; the save is never sent again."""
    page.goto(component_origin + FOLLOWUP_ITEM)
    page.evaluate(MARK)
    page.route(
        component_origin + FOLLOWUP_UPDATE,
        lambda route: route.fulfill(
            status=410,
            content_type="text/plain; charset=utf-8",
            headers={"X-ParishKit-Answers": "changed"},
            body="The answers shown on this page changed. Reload the page.\n",
        ),
    )
    posts = count_requests(page, "POST", "/record/")
    page.get_by_label("Contact status").select_option("in_progress")
    with page.expect_event("load"):
        page.locator(FOLLOWUP_SAVE).click()
    visible(page.locator(FOLLOWUP_SAVE))
    assert page.evaluate(MARKED) is None
    assert len(posts) == 1


@pytest.mark.parametrize("status,body", [(503, MAINTENANCE_PAGE), (504, "")])
def test_a_save_that_meets_the_maintenance_page_keeps_what_was_typed(
    page, component_origin, axe_source, status, body
):
    """#4081: the proxy's own answer leaves the page, the note and focus as
    they are, and the warning after the buttons says that the change may have
    been saved. Save works again and sends the same request key, so the server
    records the change once; its answer takes the warning away."""
    page.set_viewport_size(VIEWPORT)
    page.goto(component_origin + FOLLOWUP_ITEM)
    page.evaluate(MARK)
    sent = []

    def down(route):
        """The site is down for the first save, and back for the second."""
        sent.append(route.request.post_data)
        if len(sent) == 1:
            route.fulfill(status=status, content_type="text/html", body=body)
        else:
            route.fallback()

    page.route(component_origin + FOLLOWUP_UPDATE, down)
    page.get_by_label("Contact status").select_option("in_progress")
    notes = page.locator("#followup-notes")
    notes.fill("Left a message; call again on Thursday.")
    save = page.locator(FOLLOWUP_SAVE)
    save.focus()
    page.keyboard.press("Enter")
    note = page.locator("#followup-form [data-in-place-error]")
    visible(note)
    has_text(note, TRY_AGAIN)
    has_text(page.get_by_role("status").filter(has_text=TRY_AGAIN), TRY_AGAIN)
    assert page.evaluate(MARKED) == "kept"
    assert page.url == component_origin + FOLLOWUP_ITEM
    assert notes.input_value() == "Left a message; call again on Thursday."
    available(save)
    assert page.evaluate(f"selector => ({FOCUSED_SAVE})", FOLLOWUP_SAVE)
    assert axe_violations(page, axe_source) == []
    save.click()
    visible(page.locator("#followup-item").get_by_text("Saved <note>", exact=True))
    has_count(page.locator("[data-in-place-error]"), 0)
    assert len(sent) == 2 and "request_key=" in sent[0]
    assert sent[0] == sent[1]


@pytest.mark.parametrize("status", [400, 409])
def test_a_changed_save_after_an_unanswered_one_keeps_the_text(
    page, component_origin, axe_source, status
):
    """#4081: the first save was recorded, but its answer was lost. The text is
    edited and saved again with the same key, which the server refuses with a
    page of its own. The form and the text stay, and the refusal says what to
    do; the unanswered save's warning is gone."""
    page.set_viewport_size(VIEWPORT)
    refusal = page.request.get(component_origin + f"/followup-error-{status}").text()
    page.goto(component_origin + FOLLOWUP_ITEM)
    page.evaluate(MARK)
    sent = []

    def answer(route):
        """Lose the first answer; refuse every later save."""
        sent.append(route.request.post_data)
        if len(sent) == 1:
            route.fulfill(status=504)
        else:
            route.fulfill(status=status, content_type="text/html", body=refusal)

    page.route(component_origin + FOLLOWUP_UPDATE, answer)
    notes = page.locator("#followup-notes")
    notes.fill("Left a message.")
    save = page.locator(FOLLOWUP_SAVE)
    save.click()
    visible(page.locator("[data-in-place-error]"))
    # Refused again and again, the text is kept each time.
    for text in ("Left a message; call on Thursday.", "Call on Friday."):
        notes.fill(text)
        save.click()
        note = page.locator("#followup-form [data-in-place-refusal]")
        has_text(
            note,
            "This was not saved: your earlier save may have been recorded after "
            "all, or someone else made a change. Copy what you typed, then reload "
            "the page to see what is saved.",
        )
        has_count(note, 1)
        has_count(page.locator("[data-in-place-error]"), 0)
        available(save)
        assert note.get_attribute("role") == "alert"
        assert notes.input_value() == text
    assert page.evaluate(MARKED) == "kept"
    assert len(sent) == 3
    assert axe_violations(page, axe_source) == []


def test_the_applications_own_outage_page_is_shown_with_its_words(
    page, component_origin
):
    """A 503 that the application answers says what it says, as before #4081:
    its X-Frame-Options tells it from the proxy's page."""
    body = page.request.get(component_origin + "/followup-error-503").text()
    page.goto(component_origin + FOLLOWUP_ITEM)
    page.route(
        component_origin + FOLLOWUP_UPDATE,
        lambda route: route.fulfill(
            status=503,
            headers={
                "Content-Type": "text/html; charset=utf-8",
                "X-Frame-Options": "DENY",
            },
            body=body,
        ),
    )
    page.locator(FOLLOWUP_SAVE).click()
    has_text(page.locator("h1"), "Ministry requests unavailable")


def test_followup_save_is_in_place(page, component_origin):
    """Save follow-up posts once, follows the redirect back to the request,
    and swaps the request panel: no reload, the reader's place kept, focus on
    the fresh Save button, "Follow-up saved." announced, and the address set
    to the redirect's page. The fresh form's conditional fields and its Save
    gate still work."""
    page.set_viewport_size(VIEWPORT)
    page.goto(component_origin + FOLLOWUP_ITEM)
    page.evaluate(MARK)
    offset = scroll_below(page, FOLLOWUP_SAVE)
    posts = count_requests(page, "POST", "/record/")
    page.get_by_label("Contact status").select_option("in_progress")
    page.locator(FOLLOWUP_SAVE).dblclick()
    visible(page.locator("#followup-item").get_by_text("Saved <note>", exact=True))
    assert page.evaluate(MARKED) == "kept"
    assert abs(page.evaluate("window.scrollY") - offset) < 40
    assert page.evaluate(
        f"selector => ({FOCUSED_SAVE})", "#followup-item button[type=submit]"
    )
    has_text(
        page.get_by_role("status").filter(has_text="Follow-up saved."),
        "Follow-up saved.",
    )
    assert page.url == component_origin + FOLLOWUP_SAVED + "#followup-item"
    assert posts == [component_origin + FOLLOWUP_UPDATE]
    # The swapped-in form still enables only the fields that apply, and Save
    # still waits for them.
    save = page.locator(FOLLOWUP_SAVE)
    page.get_by_label("How").select_option("phone")
    available(page.locator("#contact-date"))
    assert save.is_disabled()
    has_text(
        page.locator("#followup-save-hint"),
        "Enter the date and time of the contact attempt to save.",
    )
    page.get_by_label("How").select_option("")
    greyed(page.locator("#contact-date"))
    assert save.is_enabled()
    page.get_by_label("Contact status").select_option("resolved")
    available(page.get_by_label("Outcome", exact=True))
    assert save.is_disabled()


@pytest.mark.parametrize("width", [320, 1280])
def test_a_followup_save_moves_neither_the_form_nor_save(page, component_origin, width):
    """The request's notices are above the form, in the region a save redraws,
    but an ordinary save changes none of them: the form and Save stay where
    they are on the page, and only the history below grows (#4219, UI-R-011)."""
    places = """() => ['#followup-form', '#followup-save', '#followup-history']
        .map((name) => document.querySelector(name).getBoundingClientRect().top
          + window.scrollY)"""
    page.set_viewport_size({"width": width, "height": 1400})
    page.goto(component_origin + FOLLOWUP_ITEM)
    page.get_by_label("Contact status").select_option("in_progress")
    painted(page)
    before = page.evaluate(places)
    page.locator(FOLLOWUP_SAVE).click()
    visible(page.locator("#followup-item").get_by_text("Saved <note>", exact=True))
    painted(page)
    after = page.evaluate(places)
    assert same_place(after, before), (before, after)


@pytest.mark.parametrize("start", [RESOLVE_ITEM, GATE_ITEM])
def test_followup_save_without_a_usable_save_focuses_the_heading(
    page, component_origin, start
):
    """A save that resolves the request comes back with no form, and one
    made while other campaign work starts comes back with Save disabled.
    Either way focus cannot return to Save, so it goes to the request's
    heading (made focusable), not the unnamed panel, and the save is still
    announced, without a reload and with one POST."""
    page.set_viewport_size(VIEWPORT)
    page.goto(component_origin + start)
    page.evaluate(MARK)
    scroll_below(page, FOLLOWUP_SAVE)
    posts = count_requests(page, "POST", "/record/")
    page.get_by_label("Contact status").select_option("resolved")
    page.get_by_label("Outcome", exact=True).select_option("joined")
    page.locator(FOLLOWUP_SAVE).click()
    has_text(
        page.get_by_role("status").filter(has_text="Follow-up saved."),
        "Follow-up saved.",
    )
    if start == RESOLVE_ITEM:
        visible(page.get_by_text("This request is decided.", exact=False))
        assert page.locator("#followup-item form").count() == 0
    else:
        assert page.locator(FOLLOWUP_SAVE).is_disabled()
    assert page.evaluate(MARKED) == "kept"
    # The request's heading, the region's first (in its panel's header since
    # the page converted, #3072).
    heading = "#followup-request-heading"
    assert page.evaluate(
        "selector => document.activeElement === document.querySelector(selector)",
        heading,
    )
    assert page.locator(heading).get_attribute("tabindex") == "-1"
    update = RESOLVE_UPDATE if start == RESOLVE_ITEM else GATE_UPDATE
    assert posts == [component_origin + update]


def test_followup_refusal_is_swapped_into_the_request(page, component_origin):
    """A correctable refusal (#553) re-renders the request page at the update
    address, unredirected; it is swapped into the request panel (#562): no
    reload, one POST, the summary at the top of the panel with focus and on
    screen, its message announced, the values the server kept, and the
    address unchanged. The refused form's conditional fields and its Save gate
    still work after the swap."""
    page.set_viewport_size(VIEWPORT)
    page.goto(component_origin + FOLLOWUP_ITEM)
    page.evaluate(MARK)
    scroll_below(page, FOLLOWUP_SAVE)
    answer_with(page, component_origin, FOLLOWUP_UPDATE, 200, "/followup-item-refused")
    posts = count_requests(page, "POST", "/record/")
    page.get_by_label("Contact status").select_option("resolved")
    page.get_by_label("Outcome", exact=True).select_option("joined")
    page.locator(FOLLOWUP_SAVE).click()
    summary = page.locator("#followup-item > [data-error-summary]:first-child")
    message = "Left the Ministry doesn't apply to a request to join."
    has_text(summary.get_by_role("link"), message)
    assert page.evaluate(MARKED) == "kept"
    assert page.locator("[data-error-summary]").count() == 1
    assert page.evaluate("document.activeElement.hasAttribute('data-error-summary')")
    assert in_viewport(page, "#followup-item > [data-error-summary]")
    has_text(page.get_by_role("status").filter(has_text=message), message)
    assert page.url == component_origin + FOLLOWUP_ITEM
    assert posts == [component_origin + FOLLOWUP_UPDATE]
    # The values the server re-rendered, with their fields shown.
    outcome = page.get_by_label("Outcome", exact=True)
    visible(outcome)
    assert outcome.input_value() == "other"
    assert page.get_by_label("What happened").input_value() == "Kept <reply>"
    summary.get_by_role("link").click()
    assert page.evaluate("document.activeElement.id") == "followup-outcome"
    save = page.locator(FOLLOWUP_SAVE)
    assert save.is_enabled()
    outcome.select_option("")
    assert save.is_disabled()
    has_text(page.locator("#followup-save-hint"), "Choose an outcome to save.")
    page.get_by_label("Contact status").select_option("in_progress")
    greyed(outcome)
    assert save.is_enabled()


# Noon UTC: the same calendar day in every browser time zone from UTC-11 to
# UTC+11, so the tests can ask the browser for "today" and reason about it.
NOON = datetime(2026, 9, 20, 12, tzinfo=UTC)
FUTURE = (
    "The contact attempt's date and time can't be in the future. "
    "If they aren't, check your computer's clock."
)
LOCAL_TODAY = """() => {
    const now = new Date(), pad = (n) => String(n).padStart(2, "0");
    return `${now.getFullYear()}-${pad(now.getMonth() + 1)}-${pad(now.getDate())}`;
}"""


def contact_marked(page, marked):
    """Assert that Date and Time are (or are not) marked in error, with the
    one contact message shown (or hidden) beside them."""
    message = page.locator("#followup-item #contact-error")
    for field in ("#contact-date", "#contact-time"):
        state = page.locator(field).get_attribute("aria-invalid")
        assert state == ("true" if marked else "false") or (not marked and not state)
        described = page.locator(field).get_attribute("aria-describedby") or ""
        assert ("contact-error" in described.split()) == marked
    if marked:
        has_text(message, FUTURE)
        assert page.locator(".errorlist:visible").count() == 1
    else:
        hidden(message)


def test_future_contact_is_flagged_as_it_is_typed(page, component_origin):
    """The Date picker stops at today in the browser's zone, and a contact
    attempt in the future is flagged as soon as it is typed (#592): a later
    date alone, or today with a later time. The server's own message shows
    by the fields, both are marked in error with the red border, and Save
    is unavailable with that message as its hint. It clears, and Save comes
    back, as soon as the values are no longer in the future."""
    page.clock.set_fixed_time(NOON)
    page.goto(component_origin + FOLLOWUP_ITEM)
    today = page.evaluate(LOCAL_TODAY)
    save = page.locator(FOLLOWUP_SAVE)
    hint = page.locator("#followup-save-hint")
    page.get_by_label("How").select_option("phone")
    date, time = page.locator("#contact-date"), page.locator("#contact-time")
    assert date.get_attribute("max") == today
    contact_marked(page, False)
    date.fill("2099-01-01")
    contact_marked(page, True)
    # The error border's second pixel is an inset shadow, so the mark does
    # not grow the field and move what follows it (#1014).
    assert date.evaluate("node => getComputedStyle(node).borderTopWidth") == "1px"
    assert "inset" in date.evaluate("node => getComputedStyle(node).boxShadow")
    assert save.is_disabled()
    has_text(hint, FUTURE)
    # Today with no time yet is not in the future; the time is still needed.
    date.fill(today)
    contact_marked(page, False)
    assert save.is_disabled()
    time.fill("23:59")
    contact_marked(page, True)
    assert save.is_disabled()
    has_text(hint, FUTURE)
    time.fill("00:00")
    contact_marked(page, False)
    assert save.is_enabled() and not hint.is_visible()


def test_contact_time_takes_any_common_form(page, component_origin):
    """The contact time is the shared time-of-day entry (#398): a time typed
    as "11:59 pm" or "12:30am" shows its reading, the future check reads it as
    the server does, and leaving the field writes it canonically. A future
    time stays marked after leaving Time. An entry that cannot be read says
    why at the field and holds Save with the same words."""
    page.clock.set_fixed_time(NOON)
    page.goto(component_origin + FOLLOWUP_ITEM)
    page.get_by_label("How").select_option("phone")
    date, time = page.locator("#contact-date"), page.locator("#contact-time")
    reading = page.locator("#contact-time_reading")
    save, hint = page.locator(FOLLOWUP_SAVE), page.locator("#followup-save-hint")
    assert time.get_attribute("type") == "text"
    date.fill(page.evaluate(LOCAL_TODAY))
    time.fill("11:59 pm")
    has_text(reading, reads("Reads as 11:59 PM"))
    contact_marked(page, True)
    assert save.is_disabled()
    # Leaving Time rewrites the entry and keeps the future mark.
    page.locator("#contact-notes").focus()
    assert time.input_value() == "23:59"
    contact_marked(page, True)
    # Half past midnight is past in every zone NOON allows for (see above).
    time.fill("12:30am")
    has_text(reading, reads("Reads as 12:30 AM"))
    contact_marked(page, False)
    assert save.is_enabled()
    page.locator("#contact-notes").focus()
    assert time.input_value() == "00:30"
    refusal = "“25:00” has no hour 25: hours run from 0 to 23."
    time.fill("25:00")
    has_text(reading, refusal)
    assert time.get_attribute("aria-invalid") == "true"
    assert save.is_disabled()
    # The hint points at the field, which gives the refusal (#2082).
    has_text(hint, "Fix the time above.")
    time.fill("00:30")
    contact_marked(page, False)
    assert save.is_enabled()


def test_future_contact_check_works_after_a_swap(page, component_origin):
    """The live check, the picker's limit and the Save gate work on a form a
    save swapped in, as on the page as loaded."""
    page.clock.set_fixed_time(NOON)
    page.goto(component_origin + FOLLOWUP_ITEM)
    page.get_by_label("Contact status").select_option("in_progress")
    page.locator(FOLLOWUP_SAVE).click()
    visible(page.locator("#followup-item").get_by_text("Saved <note>", exact=True))
    page.get_by_label("How").select_option("phone")
    date = page.locator("#contact-date")
    assert date.get_attribute("max") == page.evaluate(LOCAL_TODAY)
    date.fill("2099-01-01")
    contact_marked(page, True)
    assert page.locator(FOLLOWUP_SAVE).is_disabled()
    date.fill("2026-09-19")
    page.locator("#contact-time").fill("10:00")
    contact_marked(page, False)
    assert page.locator(FOLLOWUP_SAVE).is_enabled()


def test_server_future_refusal_is_shown_at_its_fields(page, component_origin):
    """The server still checks every save (clock skew, a stale tab): its
    refusal of a future contact time is swapped in at the fields, once, and
    its summary links to the date and takes focus, as every Admin refusal
    summary does. The page re-checks the values at once, so Save waits.
    Leaving a field without editing it keeps the mark; correcting the date
    clears the mark, the message and the summary at once, before any save,
    and the save then goes through."""
    page.clock.set_fixed_time(NOON)
    page.set_viewport_size(VIEWPORT)
    page.goto(component_origin + FOLLOWUP_ITEM)
    page.evaluate(MARK)
    scroll_below(page, FOLLOWUP_SAVE)
    answer_with(page, component_origin, FOLLOWUP_UPDATE, 400, "/followup-item-future")
    page.get_by_label("How").select_option("phone")
    page.locator("#contact-date").fill("2026-09-19")
    page.locator("#contact-time").fill("10:00")
    page.locator(FOLLOWUP_SAVE).click()
    summary = page.locator("#followup-item > [data-error-summary]:first-child")
    link = summary.get_by_role("link", name=FUTURE)
    visible(link)
    assert page.evaluate(MARKED) == "kept"
    contact_marked(page, True)
    # The zone note (#558) still describes each, then (for Time) its
    # time-entry reading line (#398), then the error.
    for field, described in (
        ("#contact-date", "contact-zone-help contact-details-help contact-error"),
        (
            "#contact-time",
            "contact-zone-help contact-details-help contact-time_reading contact-error",
        ),
    ):
        assert page.locator(field).get_attribute("aria-describedby") == described
    # The error follows the row holding Date and Time, on its own reserved
    # line, so showing it moves nothing (#1014).
    assert page.evaluate(
        """() => document.querySelector('#contact-time').closest('.field-row')
            .nextElementSibling.matches('.field-error-line:has(> #contact-error)')"""
    )
    assert (
        page.evaluate("document.querySelector('#contact-time').nextElementSibling.id")
        == "contact-time_reading"
    )
    assert link.get_attribute("href") == "#contact-date"
    assert page.evaluate("document.activeElement.hasAttribute('data-error-summary')")
    assert page.locator(FOLLOWUP_SAVE).is_disabled()
    link.click()
    assert page.evaluate("document.activeElement.id") == "contact-date"
    # Leaving the field without editing it keeps the mark. (Tab would only
    # move between a date input's own parts, so focus another field.)
    page.locator("#contact-notes").focus()
    contact_marked(page, True)
    # Corrected: cleared at once, summary and all, before saving.
    page.unroute(component_origin + FOLLOWUP_UPDATE)
    page.locator("#contact-date").fill("2026-09-19")
    contact_marked(page, False)
    assert page.locator("[data-error-summary]").count() == 0
    assert page.locator(FOLLOWUP_SAVE).is_enabled()
    page.locator(FOLLOWUP_SAVE).click()
    visible(page.locator("#followup-item").get_by_text("Saved <note>", exact=True))
    assert page.locator(".errorlist:visible, [aria-invalid=true]").count() == 0


def test_server_future_refusal_stands_when_this_clock_disagrees(page, component_origin):
    """The server refuses a contact time as in the future when this
    browser's clock says it is past (a wrong computer clock): the case the
    server's check exists for. The browser must not overrule it: the summary
    stays, takes focus and is announced, and Date and Time stay marked,
    including after leaving a field, until Date or Time is edited. Editing
    Time alone clears the mark it shares with Date, the message and the
    summary."""
    page.clock.set_fixed_time(NOON)
    page.set_viewport_size(VIEWPORT)
    page.goto(component_origin + FOLLOWUP_ITEM)
    page.evaluate(MARK)
    scroll_below(page, FOLLOWUP_SAVE)
    answer_with(
        page, component_origin, FOLLOWUP_UPDATE, 400, "/followup-item-future-past"
    )
    page.get_by_label("How").select_option("phone")
    page.locator("#contact-date").fill("2026-09-19")
    page.locator("#contact-time").fill("10:00")
    page.locator(FOLLOWUP_SAVE).click()
    summary = page.locator("#followup-item > [data-error-summary]:first-child")
    visible(summary.get_by_role("link", name=FUTURE))
    assert page.evaluate(MARKED) == "kept"
    assert page.evaluate("document.activeElement.hasAttribute('data-error-summary')")
    has_text(page.get_by_role("status").filter(has_text="clock"), FUTURE)
    contact_marked(page, True)
    assert (
        page.locator("#followup-item #contact-error").get_attribute("data-source")
        == "contact_future"
    )
    # Leaving a field, the page being shown again, or a change elsewhere on
    # the form (which re-runs the check, not as an edit) changes nothing.
    page.locator("#contact-date").focus()
    page.locator("#contact-notes").focus()
    page.evaluate("window.dispatchEvent(new PageTransitionEvent('pageshow'))")
    page.get_by_label("Contact status").select_option("new")
    contact_marked(page, True)
    assert page.locator("[data-error-summary]").count() == 1
    assert (
        page.locator("#followup-item #contact-error").get_attribute("data-source")
        == "contact_future"
    )
    # Editing Time clears the mark it shares with Date, and the summary.
    page.locator("#contact-time").fill("09:00")
    contact_marked(page, False)
    assert page.locator("[data-error-summary]").count() == 0
    assert page.locator(FOLLOWUP_SAVE).is_enabled()


def test_contact_date_limit_moves_past_midnight(page, component_origin):
    """The picker's last day is today in this browser: a page left open
    past midnight moves it on when the Date field is next focused."""
    page.clock.set_fixed_time(NOON)
    page.goto(component_origin + FOLLOWUP_ITEM)
    page.get_by_label("How").select_option("phone")
    date = page.locator("#contact-date")
    first = page.evaluate(LOCAL_TODAY)
    assert date.get_attribute("max") == first
    page.clock.set_fixed_time(NOON + timedelta(days=1))
    date.focus()
    second = page.evaluate(LOCAL_TODAY)
    assert second != first
    assert date.get_attribute("max") == second


def test_held_save_comes_back_once_the_time_passes(page, component_origin):
    """A time a minute ahead holds Save; once it has passed, the
    once-a-minute re-check releases Save and clears the message, without
    an edit."""
    page.clock.install(time=NOON)
    page.goto(component_origin + FOLLOWUP_ITEM)
    page.get_by_label("How").select_option("phone")
    ahead = page.evaluate("""() => {
        const soon = new Date(Date.now() + 60000);
        const pad = (n) => String(n).padStart(2, "0");
        const day = [soon.getFullYear(), pad(soon.getMonth() + 1), pad(soon.getDate())];
        return [day.join("-"), `${pad(soon.getHours())}:${pad(soon.getMinutes())}`];
    }""")
    page.locator("#contact-date").fill(ahead[0])
    page.locator("#contact-time").fill(ahead[1])
    contact_marked(page, True)
    assert page.locator(FOLLOWUP_SAVE).is_disabled()
    page.clock.run_for(130000)
    contact_marked(page, False)
    assert page.locator(FOLLOWUP_SAVE).is_enabled()


def test_hiding_the_contact_group_clears_its_marks(page, component_origin):
    """Choosing no contact attempt hides Date and Time, which are then not
    sent, so a server error marked on them clears with its summary item."""
    page.clock.set_fixed_time(NOON)
    page.goto(component_origin + FOLLOWUP_ITEM)
    answer_with(
        page, component_origin, FOLLOWUP_UPDATE, 400, "/followup-item-future-past"
    )
    page.get_by_label("How").select_option("phone")
    page.locator("#contact-date").fill("2026-09-19")
    page.locator("#contact-time").fill("10:00")
    page.locator(FOLLOWUP_SAVE).click()
    visible(page.locator("[data-error-summary]"))
    page.get_by_label("How").select_option("")
    assert page.locator("[data-error-summary]").count() == 0
    for field in ("#contact-date", "#contact-time"):
        assert page.locator(field).get_attribute("aria-invalid") == "false"
    page.get_by_label("How").select_option("phone")
    contact_marked(page, False)
    assert page.locator(FOLLOWUP_SAVE).is_enabled()
    # A future value greyed and enabled again is checked again at once, with
    # its own hint, so Save never changes under a press.
    page.locator("#contact-date").fill("2099-01-01")
    contact_marked(page, True)
    page.get_by_label("How").select_option("")
    greyed(page.locator("#contact-date"))
    assert page.locator(FOLLOWUP_SAVE).is_enabled()
    page.get_by_label("How").select_option("phone")
    contact_marked(page, True)
    assert page.locator(FOLLOWUP_SAVE).is_disabled()
    has_text(page.locator("#followup-save-hint"), FUTURE)


def test_django_choice_group_error_clears_together(page, component_origin):
    """A Django choice group (RadioSelect, drawn as a fieldset described by
    its error, with each input marked invalid) clears as one on the first
    choice: every input's mark and the message on the fieldset."""
    page.goto(component_origin + "/field-error-group")
    message = page.locator("#id_kind_error")
    visible(message)
    radios = page.locator("input[name=kind]")
    assert radios.evaluate_all(
        "nodes => nodes.map((node) => node.getAttribute('aria-invalid'))"
    ) == ["true", "true"]
    page.get_by_label("Second").check()
    hidden(message)
    assert radios.evaluate_all(
        "nodes => nodes.map((node) => node.getAttribute('aria-invalid'))"
    ) == ["false", "false"]
    # The group's own fieldset: the sidebar's Appearance radios are one too.
    group = page.locator("fieldset", has=radios.first)
    assert group.get_attribute("aria-describedby") is None


def test_server_only_error_clears_when_its_field_is_edited(page, component_origin):
    """An error only the server can check (an outcome that doesn't fit the
    request) clears from its field, with its message and its summary item,
    on the first edit of that field; the server checks again on save."""
    page.goto(component_origin + FOLLOWUP_ITEM)
    answer_with(page, component_origin, FOLLOWUP_UPDATE, 200, "/followup-item-refused")
    page.get_by_label("Contact status").select_option("resolved")
    page.get_by_label("Outcome", exact=True).select_option("joined")
    page.locator(FOLLOWUP_SAVE).click()
    outcome = page.locator("#followup-outcome")
    message = page.locator("#followup-outcome-error")
    has_text(message, "Left the Ministry doesn't apply to a request to join.")
    assert outcome.get_attribute("aria-invalid") == "true"
    # Outcome's tip (#1014) still describes it, before the error.
    assert (
        outcome.get_attribute("aria-describedby")
        == "followup-outcome-tip followup-outcome-error"
    )
    # The family's refused mark (UI-A-006, #3072): the error edge doubled by
    # an inset shadow, so the box keeps its size.
    assert "0px 0px 0px 1px inset" in outcome.evaluate(
        "node => getComputedStyle(node).boxShadow"
    )
    outcome.select_option("joined")
    assert outcome.get_attribute("aria-invalid") == "false"
    assert outcome.get_attribute("aria-describedby") == "followup-outcome-tip"
    hidden(message)
    assert page.locator("[data-error-summary]").count() == 0


@pytest.mark.parametrize(
    ("path", "server_only", "browser_checked"),
    [
        ("/parish-settings-invalid", "#id_online_giving_url", "#id_name"),
        ("/setup-parish-invalid", "#id_website", None),
    ],
)
def test_django_form_errors_clear_when_edited(
    page, component_origin, path, server_only, browser_checked
):
    """Django-rendered forms (settings, the setup wizard) follow the same
    rule: a field the server marked clears its border and its message on
    the first edit, and leaves every other mark alone."""
    page.goto(component_origin + path)
    field = page.locator(server_only)
    assert field.get_attribute("aria-invalid") == "true"
    message = page.locator(f"{server_only}_error")
    visible(message)
    assert f"{server_only[1:]}_error" in field.get_attribute("aria-describedby")
    field.fill("https://giving.example.org")
    assert field.get_attribute("aria-invalid") == "false"
    hidden(message)
    assert f"{server_only[1:]}_error" not in (
        field.get_attribute("aria-describedby") or ""
    )
    if browser_checked:
        other = page.locator(browser_checked)
        assert other.get_attribute("aria-invalid") == "true"
        visible(page.locator(f"{browser_checked}_error"))
        other.fill("Sample Parish")
        assert other.get_attribute("aria-invalid") == "false"
        hidden(page.locator(f"{browser_checked}_error"))


def test_browser_marked_field_clears_once_valid(page, component_origin):
    """A field the browser marked on leaving it (a required field left
    empty) clears as soon as its value is valid, without leaving it."""
    page.goto(component_origin + "/parish-settings")
    name = page.locator("#id_name")
    name.fill("")
    name.blur()
    assert name.get_attribute("aria-invalid") == "true"
    name.focus()
    name.type("S")
    assert name.get_attribute("aria-invalid") == "false"


def test_followup_conflict_is_shown_whole_and_sent_once(page, component_origin):
    """A stale save (409) answers with the conflict page, which lacks the
    request panel, so it is shown whole, as a native submission shows it,
    and the POST is never sent again."""
    page.goto(component_origin + FOLLOWUP_ITEM)
    answer_with(page, component_origin, FOLLOWUP_UPDATE, 409, "/followup-error-409")
    posts = count_requests(page, "POST", "/record/")
    page.locator(FOLLOWUP_SAVE).click()
    has_text(page.locator("h1"), "Ministry requests unavailable")
    visible(page.get_by_text("This request changed. Nothing was saved.", exact=False))
    assert posts == [component_origin + FOLLOWUP_UPDATE]


def test_a_stale_save_shows_the_notes_that_were_not_saved(page, component_origin):
    """Under the notice and above the links, whole, to copy and not to edit; as wide
    as its panel, as the form's box is (#4359)."""
    page.goto(component_origin + FOLLOWUP_ITEM)
    answer_with(page, component_origin, FOLLOWUP_UPDATE, 409, UNSAVED)
    page.locator(FOLLOWUP_SAVE).click()
    has_text(page.locator("h1"), "Ministry requests unavailable")
    notes = page.get_by_label("Notes", exact=True)
    visible(notes)
    assert notes.input_value().startswith("Called <twice> & left word. Called")
    assert len(notes.input_value()) == 5000
    happened = page.get_by_label("What happened", exact=True)
    assert happened.input_value() == "\nShe asked\nto wait"
    assert not notes.is_editable() and not happened.is_editable()
    link = page.get_by_role("link", name="Reload this request")
    alert, box, after, body = (
        place.bounding_box()
        for place in (
            page.get_by_role("alert"),
            notes,
            link,
            page.locator(".followup-unsaved .panel-body > div").first,
        )
    )
    assert alert["y"] < box["y"] < after["y"]
    assert abs(box["width"] - body["width"]) < 1
