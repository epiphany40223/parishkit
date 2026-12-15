"""Try this email as real Families acts in place (#519 PR 7c, #3227 PR C).

The page is served at its real addresses (family_test_components). Add and
Remove change the hidden list of chosen Families and post its check
quietly; a route answers that POST with the page the view renders. The
fixture server answers Send with its redirect back to the page. Each test
sets a mark outside every region, which only a full page load could lose,
and checks it, the reader's place and focus (UI-R-010), what moved
(UI-R-011) and the POSTs sent.
"""

from urllib.parse import parse_qs

import pytest

from .family_test_components import (
    ADDED_ONE,
    ADDED_TWO,
    CHECK,
    CHOSEN,
    CHOSEN_NONE,
    CHOSEN_ONE,
    DENIED,
    PENDING,
    PENDING_SETTLED,
    PICK,
    PICK_FIND,
    RECIPIENT,
    SEND,
    SEND_NONE,
    SEND_TWO,
    SENT,
    UNSENDABLE,
    pick_answer,
)
from .test_components import axe_violations
from .test_in_place import MARK, MARKED, count_requests
from .waits import (
    eventually,
    focused,
    has_text,
    hidden,
    painted,
    recorded,
    visible,
)

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)

VIEWPORT = {"width": 1280, "height": 720}
FOCUSED = "selector => document.activeElement === document.querySelector(selector)"
ADD_FIRST = "Add Example 1, Anna and Ben"
ADD_SECOND = "Add Example 2, Anna and Ben"
# Where the controls the reader uses sit, to show a check moves none of them.
PLACES = """() => {
    const top = (selector) => {
        const node = document.querySelector(selector);
        return node ? Math.round(node.getBoundingClientRect().top + scrollY) : null;
    };
    return {
        search: top("#family-test-search"),
        status: top("[data-find-family-added]"),
        table: top("#family-test-chosen table"),
        results: top("#family-test-search-results"),
    };
}"""


def answer_checks(page, origin, address, *fixtures, hold=False):
    """Answer the page's checks (POSTs to ``address``) with ``fixtures`` in
    turn, as the view renders them; return each POST's fields.

    With ``hold`` the first answer waits until the test calls the returned
    release(), so a second Add can be made while a check is on its way.
    """
    posts = []
    waiting = []
    answers = list(fixtures)

    def answer(route):
        """Fulfil a POST with the next fixture; let the page's own load through."""
        if route.request.method != "POST":
            route.continue_()
            return
        posts.append(parse_qs(route.request.post_data or "", keep_blank_values=True))
        fixture = answers.pop(0) if len(answers) > 1 else answers[0]
        reply = route.fetch(url=origin + fixture, method="GET")
        if hold and not waiting and len(posts) == 1:
            waiting.append(lambda: route.fulfill(response=reply))
            return
        route.fulfill(response=reply)

    page.route(lambda url: url.split("#")[0] == origin + address, answer)

    def release():
        """Send the held first answer."""
        waiting.pop()()

    return posts, release


def answer_search(page):
    """Answer every Add a Family search with the Add answer."""
    body = pick_answer()
    page.route(
        "**" + PICK_FIND + "*",
        lambda route: route.fulfill(
            status=200, content_type="text/html; charset=utf-8", body=body
        ),
    )


def search(page, origin, address):
    """Open ``address``, mark it and search Add a Family for "examp"."""
    page.set_viewport_size(VIEWPORT)
    answer_search(page)
    page.goto(origin + address)
    page.evaluate(MARK)
    page.get_by_role("searchbox", name="Add a Family").fill("examp")
    results = page.locator("#family-test-search-results")
    visible(results)
    return results


def families_posted(post):
    """The DUIDs a check posted, in order."""
    return post["families"][0].split()


def test_add_checks_the_family_in_place(page, component_origin):
    """Add posts one quiet check and swaps in the Chosen Families row, Ready,
    and Send with its count: no reload, focus kept where it was, the search
    and its results where they were, and the status line naming the
    Family."""
    results = search(page, component_origin, CHECK)
    posts, _ = answer_checks(page, component_origin, CHECK, ADDED_ONE)
    before = page.evaluate(PLACES)
    add = results.get_by_role("button", name=ADD_FIRST)
    add.click()
    has_text(page.locator("[data-find-family-added]"), "Added Example 1, Anna and Ben.")
    row = page.locator("#family-test-chosen tbody tr")
    has_text(row.locator("th"), "Example 1, Anna and Ben")
    visible(row.get_by_text("Ready"))
    visible(page.get_by_role("button", name="Send 1 test email"))
    has_text(page.locator("#family-test-count"), "1 of 10 chosen")
    visible(results)
    # A press on a result keeps focus where it was (find-family-v1.js), so
    # the next Family can be typed at once; the quiet check keeps it there.
    focused(page.get_by_role("searchbox", name="Add a Family"))
    assert page.evaluate(PLACES) == before
    assert page.evaluate(MARKED) == "kept"
    assert len(posts) == 1 and posts[0]["action"] == ["preview"]
    assert families_posted(posts[0]) == ["101"]
    assert page.url == component_origin + CHECK


def test_a_second_add_during_a_check_is_kept(page, component_origin):
    """A second Add while the first check is on its way is not lost: once
    the first answer is in, the list is checked again with both."""
    results = search(page, component_origin, CHECK)
    posts, release = answer_checks(
        page, component_origin, CHECK, ADDED_ONE, ADDED_TWO, hold=True
    )
    results.get_by_role("button", name=ADD_FIRST).click()
    recorded(page, posts, 1)
    status = page.locator("[data-find-family-added]")
    has_text(status, "Checking Example 1, Anna and Ben…")
    results.get_by_role("button", name=ADD_SECOND).click()
    has_text(status, "Checking Example 2, Anna and Ben…")
    release()
    visible(page.get_by_role("button", name="Send 2 test emails"))
    has_text(status, "Added Example 2, Anna and Ben.")
    assert [families_posted(post) for post in posts] == [["101"], ["101", "102"]]
    # Adding a Family already chosen says so and posts nothing.
    results.get_by_role("button", name=ADD_FIRST).click()
    has_text(
        page.locator("[data-find-family-added]"),
        "Example 1, Anna and Ben is already chosen.",
    )
    painted(page)
    assert len(posts) == 2


def test_remove_checks_in_place_and_moves_focus(page, component_origin):
    """Remove, named for its row (UI-R-032), posts the list without that
    Family; focus moves to the Remove in its place, and after the last one
    to Add a Family. Nothing above the table moves."""
    page.set_viewport_size(VIEWPORT)
    page.goto(component_origin + CHOSEN)
    page.evaluate(MARK)
    posts, _ = answer_checks(page, component_origin, CHOSEN, CHOSEN_ONE, CHOSEN_NONE)
    before = page.evaluate(PLACES)
    first = page.get_by_role("button", name="Remove Example 1, Anna and Ben")
    assert first.get_attribute("title") == "Remove Example 1, Anna and Ben"
    first.click()
    status = page.locator("[data-find-family-added]")
    has_text(status, "Removed Example 1, Anna and Ben.")
    second = page.get_by_role("button", name="Remove Example 2, Anna and Ben")
    focused(second)
    hidden(page.get_by_role("button", name="Remove Example 1, Anna and Ben"))
    visible(page.get_by_role("button", name="Send 1 test email"))
    page.keyboard.press("Enter")
    has_text(status, "Removed Example 2, Anna and Ben.")
    visible(page.get_by_text("No Families chosen yet. Find one above and select Add."))
    eventually(page, FOCUSED, arg="#family-test-search")
    send = page.get_by_role("button", name="Send test emails")
    assert send.get_attribute("aria-disabled") == "true"
    has_text(page.locator("#family-test-reason"), "Choose at least one Family first.")
    assert send.get_attribute("aria-describedby") == "family-test-reason"
    after = page.evaluate(PLACES)
    assert (after["search"], after["status"], after["table"]) == (
        before["search"],
        before["status"],
        before["table"],
    )
    assert page.evaluate(MARKED) == "kept"
    assert [families_posted(post) for post in posts] == [["102"], []]


def test_send_is_unavailable_with_its_reason(page, component_origin):
    """With nothing chosen, Send test emails is unavailable, described by
    "Choose at least one Family first." (UI-R-013). A chosen Family that
    can't be tried shows a warning badge with its reason, and Send waits
    until it is removed (#3227 D7, D16); the allowance shows when fewer than
    ten remain (D13)."""
    page.set_viewport_size(VIEWPORT)
    page.goto(component_origin + PICK)
    send = page.get_by_role("button", name="Send test emails")
    # Unavailable but focusable (aria-disabled, never disabled).
    assert send.get_attribute("aria-disabled") == "true"
    assert send.get_attribute("disabled") is None
    send.focus()
    focused(send)
    assert send.get_attribute("aria-describedby") == "family-test-reason"
    has_text(page.locator("#family-test-reason"), "Choose at least one Family first.")
    assert page.locator("#family-test-available").count() == 0
    page.goto(component_origin + UNSENDABLE)
    row = page.locator("#family-test-chosen tbody tr").nth(1)
    visible(row.get_by_text("Can't be tried"))
    has_text(row.locator("td .help"), "Waiting for the next ParishSoft update.")
    send = page.get_by_role("button", name="Send test emails")
    assert send.get_attribute("aria-disabled") == "true"
    has_text(
        page.locator("#family-test-reason"),
        "Remove the Families marked Can't be tried, then send.",
    )
    has_text(
        page.locator("#family-test-available"),
        "You can send 3 more now; at most 10 can be on their way at once.",
    )


def test_send_follows_its_redirect_in_place(page, component_origin):
    """Send posts once (a double click included), follows the redirect back
    to the page and swaps in Open and try: no reload, the requested notice
    focused and read out, each test by name with its status, the Next panel
    and Try more Families. The step indicator is outside the regions, so
    only a reload would change it."""
    page.set_viewport_size(VIEWPORT)
    page.goto(component_origin + SEND)
    page.evaluate(MARK)
    posts = count_requests(page, "POST", SEND)
    # No acknowledgement checkbox holds Send (#3227): it is ready at once.
    assert page.locator("main input[type=checkbox]").count() == 0
    page.get_by_role("button", name="Send 1 test email").dblclick()
    notice = (
        f"4 test emails requested for {RECIPIENT}. Their progress updates below "
        "by itself."
    )
    has_text(page.locator("div.visually-hidden[role=status]"), notice)
    eventually(page, FOCUSED, arg="#family-test-sent")
    hidden(page.get_by_role("heading", name="Choose Families"))
    tests = page.locator("#family-tests")
    visible(tests.get_by_role("heading", name="Test emails"))
    for words in ("Delivered", "Still sending", "Not sure it arrived", "Waiting"):
        visible(tests.get_by_text(words, exact=True))
    visible(tests.get_by_role("link", name="settle it on Sent mail", exact=True))
    visible(tests.get_by_role("link", name="Settle it on Sent mail", exact=True))
    visible(page.get_by_role("heading", name="Next: open the email and try the form"))
    visible(page.get_by_text("When you're done, delete these emails"))
    visible(page.get_by_role("button", name="Try more Families"))
    assert page.evaluate(MARKED) == "kept"
    assert posts == [component_origin + SEND]
    assert page.url == component_origin + SENT + "#family-test-review"


def test_send_waits_for_a_check_on_its_way(page, component_origin):
    """Send pressed while an Add's check is on its way sends nothing (#3227
    review): Send is held, still focusable (aria-disabled) and described by
    the status line's "Checking …", until the answer for the list asked
    for is in; then it sends that list. After the send, Try more Families
    posts only its own empty check: no earlier list comes back by itself.
    """
    page.set_viewport_size(VIEWPORT)
    answer_search(page)
    posts = []
    held = []

    def answer(route):
        """Hold the Add's check; answer Try more Families' empty one; let
        Send through to the fixture server, which redirects it."""
        if route.request.method != "POST":
            route.continue_()
            return
        fields = parse_qs(route.request.post_data or "", keep_blank_values=True)
        posts.append(fields)
        if fields["action"] == ["confirm"]:
            route.continue_()
        elif fields["families"] == [""]:
            reply = route.fetch(url=component_origin + SEND_NONE, method="GET")
            route.fulfill(response=reply)
        else:
            reply = route.fetch(url=component_origin + SEND_TWO, method="GET")
            held.append(lambda: route.fulfill(response=reply))

    page.route(lambda url: url.split("#")[0] == component_origin + SEND, answer)
    page.goto(component_origin + SEND)
    page.evaluate(MARK)
    page.get_by_role("searchbox", name="Add a Family").fill("examp")
    results = page.locator("#family-test-search-results")
    visible(results)
    results.get_by_role("button", name=ADD_SECOND).click()
    recorded(page, posts, 1)
    status = page.locator("[data-find-family-added]")
    has_text(status, "Checking Example 2, Anna and Ben…")
    send = page.get_by_role("button", name="Send 1 test email")
    assert send.get_attribute("aria-disabled") == "true"
    assert send.get_attribute("aria-describedby") == "family-test-added"
    # Neither a click nor Enter sends while the check is on its way.
    send.click(force=True)
    send.focus()
    page.keyboard.press("Enter")
    painted(page)
    assert [post["action"] for post in posts] == [["preview"]]
    held.pop()()
    has_text(status, "Added Example 2, Anna and Ben.")
    send = page.get_by_role("button", name="Send 2 test emails")
    visible(send)
    assert send.get_attribute("aria-disabled") is None
    assert send.get_attribute("aria-describedby") is None
    send.click()
    more = page.get_by_role("button", name="Try more Families")
    visible(more)
    more.click()
    visible(page.get_by_role("heading", name="Choose Families"))
    visible(page.get_by_text("No Families chosen yet. Find one above and select Add."))
    # Long enough for a stray re-check (posted from a timer after the swap).
    painted(page)
    page.evaluate("() => new Promise((done) => setTimeout(done, 300))")
    assert [(post["action"][0], post.get("families")) for post in posts] == [
        ("preview", ["101 102"]),
        ("confirm", None),
        ("preview", [""]),
    ]
    # Send sent the review of the list the reader asked for (SEND_TWO's).
    assert posts[1]["preview"] == ["signed-review-two"]
    assert page.evaluate(MARKED) == "kept"


def test_try_more_families_returns_to_choose_in_place(page, component_origin):
    """Try more Families posts an empty check whose answer is Choose and
    send: no reload, and Add a Family takes focus, ready for the next."""
    page.set_viewport_size(VIEWPORT)
    answer_search(page)
    page.goto(component_origin + SENT)
    page.evaluate(MARK)
    posts, _ = answer_checks(page, component_origin, SEND, PICK)
    page.get_by_role("button", name="Try more Families").click()
    visible(page.get_by_role("heading", name="Choose Families"))
    eventually(page, FOCUSED, arg="#family-test-search")
    hidden(page.get_by_role("heading", name="Next: open the email and try the form"))
    assert page.evaluate(MARKED) == "kept"
    assert len(posts) == 1 and posts[0]["families"] == [""]
    # The box the answer brought is set up: it searches and adds.
    page.get_by_role("searchbox", name="Add a Family").fill("examp")
    visible(page.locator("#family-test-search-results"))


def test_a_refused_send_shows_the_error_page_whole(page, component_origin):
    """A Send the server refuses (403, its error page, which has no region
    of this page) is shown whole, as a native submission would show it, and
    was sent once."""
    page.set_viewport_size(VIEWPORT)
    page.goto(component_origin + DENIED)
    posts = count_requests(page, "POST", DENIED)
    page.get_by_role("button", name="Send 1 test email").click()
    visible(page.get_by_role("heading", name="Not allowed", level=1))
    hidden(page.locator("#family-test-review"))
    assert posts == [component_origin + DENIED]


def test_tests_update_without_touching_the_search(page, component_origin):
    """The tests update by themselves while one is on its way, and the page
    has no Refresh status link (#1586). Only their section is replaced, so
    the Add a Family search being typed is kept."""
    from .test_live_status_in_place import answer_reads, refresh_controls

    page.set_viewport_size(VIEWPORT)
    reads = answer_reads(page, component_origin, PENDING, PENDING_SETTLED)
    page.goto(component_origin + PENDING)
    page.evaluate(MARK)
    assert refresh_controls(page).count() == 0
    field = page.get_by_role("searchbox", name="Add a Family")
    field.fill("Exa")
    hidden(page.get_by_text("Sending test emails…"))
    assert len(reads) == 1
    assert field.input_value() == "Exa"
    assert page.evaluate(MARKED) == "kept"


@pytest.mark.parametrize("width", [320, 700, 1440])
@pytest.mark.parametrize("address", [PICK, CHOSEN, UNSENDABLE, SENT])
def test_each_step_fits_and_passes_axe(
    page, component_origin, axe_source, width, address
):
    """Choose and send (empty, chosen, a Family that can't be tried) and
    Open and try fit the window with no sideways scroll and pass axe, at a
    phone, a narrow desktop (641 to 760 px) and a wide one."""
    page.set_viewport_size({"width": width, "height": 900})
    page.goto(component_origin + address)
    painted(page)
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    assert axe_violations(page, axe_source) == []
