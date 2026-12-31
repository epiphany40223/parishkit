"""An Admin page is hidden once its session is over (#4061; session-v1.js).

On a shared computer the next person must not read what a tab left open still
shows. Only the "signed out" dialog stays; the page comes back as it was, with
what was typed, for the same person, and loads afresh for another. The status
endpoint is a route here, whose answer each test changes.
"""

import re
from datetime import timedelta

import pytest

from .conftest import NOW, PAGE_USER
from .in_place_components import BACKGROUND, BACKGROUND_LATER
from .live_status_components import CHANGE_RUNNING
from .paper import printed
from .pledges_components import EDITED, EDITED_NOTICE
from .pledges_components import PATH as PLEDGES
from .review_worklist_components import ACCEPTED
from .review_worklist_components import PATH as WORKLIST
from .setup_signout_components import COLLECTING
from .test_components import axe_violations
from .waits import (
    _unanswered,
    eventually,
    focused,
    has_attribute,
    has_text,
    has_value,
    hidden,
    recorded,
    visible,
)

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)

# A long page with typed fields, tips and a Review dialog.
PAGE = "/campaign-settings"
SOMEBODY_ELSE = "00000000-0000-4000-8000-000000009999"
SIGNED_OUT = (401, {"state": "signed_out"})
TYPED = "A name nobody saved"
TITLE = "Campaign settings"
HIDDEN_TITLE = "You've been signed out"

# Whatever of the page is not invisible, its generated content included, by
# the computed style, which print, find and screen readers go by too.
SHOWN = """() => [...document.body.querySelectorAll('*')]
  .filter((node) => !node.closest('.session-dialog'))
  .filter((node) => [null, '::before', '::after'].some((part) => {
    const style = getComputedStyle(node, part);
    return style.visibility !== 'hidden'
      && (part === null || !['none', 'normal'].includes(style.content));
  }))
  .map((node) => node.outerHTML.slice(0, 120))"""
# Where everything stands, and how far the page is scrolled.
PLACES = """() => [scrollX, scrollY, document.documentElement.scrollHeight,
  ...[...document.body.querySelectorAll('*')]
    .filter((node) => !node.closest('.session-dialog'))
    .map((node) => {
      const box = node.getBoundingClientRect();
      return [box.x, box.y, box.width, box.height].map(Math.round).join();
    })]"""


# The header's count of background work.
TOTAL = "[data-background-total]"
# Every form token on the page, once each.
TOKENS = """() => [...new Set([...document.querySelectorAll(
  'input[name=csrfmiddlewaretoken]')].map((input) => input.value))]"""


def signed_in(user=PAGE_USER, minutes=0, token="b" * 64):
    """The status of ``user``'s session, active ``minutes`` after NOW."""
    seen = NOW + timedelta(minutes=minutes)
    answer = {
        "state": "active",
        "server_now": seen.isoformat(),
        "idle_deadline": (seen + timedelta(hours=1)).isoformat(),
        "absolute_deadline": (NOW + timedelta(hours=12)).isoformat(),
    }
    if user:
        answer |= {"user": user, "csrf_token": token}
    return 200, answer


class Site:
    """The page, its status answers (``answer``; None is no connection, a
    list holds the requests back), and the loads of the page itself."""

    def __init__(self, page, origin, path=PAGE):
        """Open ``path`` signed in, with a text typed in its name field."""
        self.page, self.answer, self.asked, self.loads = page, signed_in(), [], []
        page.clock.install(time=NOW)
        _unanswered(page)  # notes every request from here on
        page.route("**/admin/session/status", self._status)
        page.on("request", self._request)
        page.goto(origin + path)
        self.dialog = page.locator("dialog.session-dialog")
        self.ended = page.locator("#session-expired")
        self.name = page.locator("#id_name")

    def _status(self, route):
        self.asked.append(route.request.method)
        assert route.request.headers["x-parishkit-read"] == "passive"
        if self.answer is None:
            route.abort("failed")
        elif isinstance(self.answer, list):
            self.answer.append(route)
        else:
            route.fulfill(status=self.answer[0], json=self.answer[1])

    def _request(self, request):
        if request.is_navigation_request():
            self.loads.append(request.method)

    def come_back(self, event="visibilitychange"):
        """Come back to the tab, or to its window, or to it with Back, and
        wait until the page has asked."""
        asked = len(self.asked)
        self.page.evaluate(
            """(type) => {
              if (type === 'pageshow') window.dispatchEvent(
                new PageTransitionEvent(type, {persisted: true}));
              else (type === 'focus' ? window : document)
                .dispatchEvent(new Event(type));
            }""",
            event,
        )
        recorded(self.page, self.asked, asked + 1)

    def is_hidden(self):
        """The dialog shows, and nothing else of the page."""
        visible(self.ended)
        eventually(self.page, SHOWN, [])
        assert self.page.title() == HIDDEN_TITLE

    def is_shown(self):
        """The page shows, with what was typed, and no dialog."""
        hidden(self.dialog)
        visible(self.name)
        has_value(self.name, TYPED)
        assert self.page.title() == TITLE
        assert self.page.locator("html[data-signed-out]").count() == 0


def left_open(page, origin):
    """The page with a typed text, scrolled down, focus in the text's field."""
    site = Site(page, origin)
    site.name.fill(TYPED)
    page.evaluate("window.scrollTo(0, 120)")
    focused(site.name)
    return site


@pytest.mark.parametrize("event", ["visibilitychange", "focus", "pageshow"])
def test_a_page_left_open_is_hidden_and_comes_back_as_it_was(
    page, component_origin, event
):
    """After a sign-out in another tab only the dialog is left; signed in
    again as the same person, the page is as it was, to the pixel."""
    background(page, {"fixture": ""})
    site = left_open(page, component_origin)
    run(page, 31)  # the header's first poll, which changes its width
    has_text(page.locator(TOTAL).first, "12")
    asked = len(site.asked)  # Firefox focuses the window at load
    before = page.evaluate(PLACES)
    site.answer = SIGNED_OUT
    page.clock.fast_forward(31_000)  # a window's focus asks at most this often
    assert len(site.asked) == asked
    site.come_back(event)
    site.is_hidden()
    assert page.evaluate(PLACES) == before
    again = site.ended.get_by_role("link", name="Sign in again (new tab)")
    focused(again)
    has_attribute(again, "target", "_blank")
    page.keyboard.press("Escape")
    site.is_hidden()
    site.answer = signed_in()
    site.come_back(event)
    site.is_shown()
    focused(site.name)
    assert page.evaluate(PLACES) == before
    # The forms take the new sign-in's token, or saving would be refused.
    assert page.evaluate(TOKENS) == ["b" * 64]
    assert site.loads == ["GET"]
    # The next warning is itself again, not described as the end.
    site.answer = None  # this server's clock stands still: it says no more
    page.clock.fast_forward(56 * 60 * 1000)
    visible(page.locator("#session-warning"))
    has_attribute(site.dialog, "aria-labelledby", "session-dialog-title")
    has_attribute(site.dialog, "aria-describedby", "session-dialog-message")


def test_print_find_and_a_screen_reader_get_the_dialog_alone(page, component_origin):
    """What is invisible is on no paper, in no search and in no reading."""
    site = left_open(page, component_origin)
    find = "(text) => { getSelection().removeAllRanges(); return window.find(text); }"
    words = "Campaign time zone"
    assert words in page.locator("body").aria_snapshot()
    assert page.evaluate(find, words) is True
    prints = page.context.browser.browser_type.name == "chromium"  # it alone has pdf()
    if prints:
        assert "Campaigntimezone" in printed(page.pdf())
    site.answer = SIGNED_OUT
    site.come_back()
    site.is_hidden()
    assert page.evaluate(find, words) is False
    # Playwright's snapshot of the body leaves out all that is in an invisible
    # element, the dialog too, which browsers do not: Chromium's own tree.
    secret = "Campaign|Included|Example, Morgan|" + TYPED
    read = site.dialog.aria_snapshot()
    assert HIDDEN_TITLE in read and "Sign in again" in read
    assert not re.search(secret, page.locator("body").aria_snapshot())
    if prints:
        tree = page.context.new_cdp_session(page).send("Accessibility.getFullAXTree")
        read = " ".join(
            str(node[part].get("value", ""))
            for node in tree["nodes"]
            if not node["ignored"]
            for part in ("name", "value")
            if part in node
        )
        assert HIDDEN_TITLE in read and "Sign in again" in read
        assert not re.search(secret, read), read
    page.emulate_media(media="print")
    site.is_hidden()
    if prints:
        pdf = page.pdf()
        assert len(re.findall(rb"/Type\s*/Page\b", pdf)) == 1
        paper, dialog = printed(pdf), re.sub(r"\s", "", site.ended.inner_text())
        assert "Signinagain" in paper
        assert not re.search("Campaign|Included|Morgan", paper), paper
        assert len(paper) <= len(dialog) + 20, (paper, dialog)


def test_open_tips_and_dialogs_are_hidden_and_never_in_the_way(page, component_origin):
    """A tip and a dialog that were open go with the page, and one that a
    script opens afterwards does not keep the way to sign in out of reach."""
    site = left_open(page, component_origin)
    page.locator('[aria-controls="id_census_tip"]').click()
    visible(page.locator("#id_census_tip"))
    show = "(id) => document.getElementById(id).showModal()"
    page.evaluate(show, "campaign-review")
    visible(page.locator("#campaign-review"))
    site.answer = SIGNED_OUT
    site.come_back()
    site.is_hidden()
    again = site.ended.get_by_role("link", name="Sign in again")
    again.click(trial=True)
    # Closed and opened again at once, between two of the page's own looks.
    page.evaluate("document.getElementById('campaign-review').close()")
    page.evaluate(show, "campaign-review")
    page.clock.run_for(1_500)
    again.click(trial=True)
    focused(again)
    site.is_hidden()
    site.answer = signed_in()
    site.come_back()
    hidden(site.dialog)
    visible(page.locator("#campaign-review"))


@pytest.mark.parametrize("noticed", [True, False], ids=["hidden", "not noticed"])
def test_for_another_person_the_page_loads_afresh(page, component_origin, noticed):
    """Also when nobody looked at the tab between the two sign-ins. Nothing
    that was typed is left, and nothing is posted."""
    site = left_open(page, component_origin)
    if noticed:
        site.answer = SIGNED_OUT
        site.come_back()
        site.is_hidden()
    site.answer = signed_in(SOMEBODY_ELSE)
    with page.expect_navigation():
        site.come_back()
    has_value(site.name, "Sample campaign")
    assert site.loads == ["GET", "GET"]
    assert page.locator("html[data-signed-out]").count() == 0


def test_an_answer_that_names_nobody_leaves_the_page_hidden(page, component_origin):
    """So do no connection and a server error."""
    site = left_open(page, component_origin)
    site.answer = SIGNED_OUT
    site.come_back()
    site.is_hidden()
    for answer in (signed_in(user=None), None, (503, {"state": "unavailable"})):
        site.answer = answer
        site.come_back()
        page.clock.run_for(2_000)
        site.is_hidden()
    # It goes on asking by itself while it is in view.
    site.answer = signed_in()
    page.clock.run_for(31_000)
    site.is_shown()


def test_an_answer_from_before_the_end_does_not_bring_the_page_back(
    page, component_origin
):
    """A slow check sent while the session lasted says nothing about now."""
    site = left_open(page, component_origin)
    site.answer = held = []
    site.come_back()
    page.clock.fast_forward(31_000)
    site.answer = SIGNED_OUT
    site.come_back()
    site.is_hidden()
    assert len(held) == 1
    held[0].fulfill(status=200, json=signed_in()[1])
    page.clock.run_for(2_000)
    site.is_hidden()


@pytest.mark.parametrize(
    "answer",
    [None, (503, {"state": "unavailable"}), (502, {}), []],
    ids=["no connection", "unavailable", "restart", "no answer"],
)
def test_a_failed_check_hides_nothing(page, component_origin, answer):
    """A server that can't be asked has ended no session."""
    site = left_open(page, component_origin)
    site.answer = answer
    for event in ("visibilitychange", "pageshow"):
        page.clock.fast_forward(31_000)
        site.come_back(event)
        page.clock.run_for(2_000)
        site.is_shown()


def test_a_computer_that_slept_asks_before_anything_is_hidden(page, component_origin):
    """Past the deadline the page knew, another tab may have kept the session."""
    site = left_open(page, component_origin)
    site.answer = signed_in(minutes=120)
    page.clock.fast_forward(120 * 60 * 1000)
    for _ in range(3):
        run(page, 1)
        site.is_shown()
    assert site.asked


def test_a_deadline_that_passed_unasked_is_put_right(page, component_origin):
    """With no connection past its deadline the page says "signed out" and is
    hidden; once the server says that the session goes on, it shows again."""
    site = left_open(page, component_origin)
    site.answer = None
    page.clock.fast_forward(56 * 60 * 1000)
    visible(page.locator("#session-warning"))
    assert page.locator("html[data-signed-out]").count() == 0
    page.clock.fast_forward(5 * 60 * 1000)
    site.is_hidden()
    site.answer = signed_in(minutes=62)
    page.clock.run_for(31_000)
    site.is_shown()


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("width", [1366, 320])
def test_the_dialog_over_a_hidden_page_passes_axe(
    page, component_origin, axe_source, scheme, width
):
    """The dialog fits, reads well and names what it is about."""
    page.emulate_media(color_scheme=scheme)
    page.set_viewport_size({"width": width, "height": 800})
    site = left_open(page, component_origin)
    site.answer = SIGNED_OUT
    site.come_back()
    site.is_hidden()
    has_attribute(
        site.dialog, "aria-describedby", "session-ended-other session-ended-next"
    )
    box = site.dialog.bounding_box()
    assert box["x"] >= 0 and box["x"] + box["width"] <= width
    page.clock.resume()
    assert axe_violations(page, axe_source) == []


def test_a_sign_out_nobody_noticed_leaves_the_forms_working(page, component_origin):
    """Signed out and in again elsewhere before this tab is looked at: the
    page stays, and its forms take the new token."""
    site = left_open(page, component_origin)
    assert page.evaluate(TOKENS) == ["a" * 64]
    site.come_back()
    eventually(page, TOKENS, ["b" * 64])
    site.is_shown()


def test_a_save_refused_signed_out_is_saved_after_signing_in(page, component_origin):
    """A review list's Save, pressed after a sign-out nobody noticed (#4460):
    the refusal makes the page look and hide; back, the editor holds
    what was typed, and the same Save, with the new token, records it."""
    from parishkit.stewardship.accounts.role_refusal import signed_out_response

    site = Site(page, component_origin, PLEDGES)
    site.answer = signed_in(token="a" * 64)  # the page's own, until the end
    posts = []

    def answer(route):
        """Refuse the first post, save the next."""
        if route.request.method != "POST":
            route.fallback()
            return
        posts.append(route.request.post_data)
        if len(posts) == 1:
            route.fulfill(
                status=403,
                content_type="application/json",
                body=signed_out_response().content.decode(),
            )
        else:
            route.fulfill(
                response=route.fetch(url=component_origin + EDITED, method="GET")
            )

    page.route("**/admin/reports/financial/pledges/", answer)
    row = page.locator("#pledges-row-00000000-0000-0000-0000-000000000003")
    row.locator('[data-row-action="edit"]').click()
    editor = page.locator("#pledges-edit-dialog-00000000-0000-0000-0000-000000000003")
    amount = editor.get_by_label("Annual pledge in dollars")
    amount.fill("1,500")
    save = editor.get_by_role("button", name="Save")
    # Firefox focuses the window at load, which plans a check. Every engine
    # makes it here, and has its answer before the sign-out.
    page.evaluate("window.dispatchEvent(new Event('focus'))")
    run(page, 31)
    recorded(page, site.asked, 1)
    site.answer = SIGNED_OUT
    save.click()
    recorded(page, posts, 1)
    has_text(editor.locator("[data-confirm-error]"), re.compile("sign-in has ended"))
    run(page, 31)  # the page asks at most this often
    site.is_hidden()
    site.answer = signed_in(minutes=1)
    site.come_back()
    hidden(site.dialog)
    visible(editor)
    has_value(amount, "1,500")
    save.click()
    has_text(page.locator("#pledges-notice"), EDITED_NOTICE)
    old, new = ("csrfmiddlewaretoken=" + letter * 64 for letter in "ab")
    assert old in posts[0] and posts[1] == posts[0].replace(old, new)


def test_a_window_clicked_early_asks_a_little_later(page, component_origin):
    """A focus soon after the last check plans one, however many follow."""
    site = left_open(page, component_origin)
    site.answer = SIGNED_OUT
    page.clock.run_for(5_000)
    for _ in range(3):
        page.evaluate("window.dispatchEvent(new Event('focus'))")
    page.clock.run_for(10_000)
    assert not site.asked
    page.clock.run_for(20_000)
    site.is_hidden()
    assert len(site.asked) == 1


def pass_time(page, milliseconds):
    """Let the page's clock go on by ``milliseconds``, once its load has ended.

    Playwright leaves a page out of run_for without a word while a load of it
    is under way, also one that will bring no new page: on a slow machine the
    answer comes only after run_for, and no time passes for the page.
    """
    due = page.evaluate("Date.now()") + milliseconds
    for _ in range(100):
        page.clock.run_for(milliseconds)
        if page.evaluate("Date.now()") >= due:
            return
        page.wait_for_timeout(50)
    raise AssertionError("the page's load never ended")


def run(page, seconds):
    """Let ``seconds`` pass, five at a time (the rest at the end), with each
    request answered in between, as in life: one long run_for outruns them."""
    waiting = _unanswered(page)
    while seconds > 0:
        page.clock.run_for(min(seconds, 5) * 1_000)
        seconds -= 5
        page.wait_for_timeout(50)
        for _ in range(100):
            if not waiting:
                break
            page.wait_for_timeout(50)
        assert not waiting


def answers(page, origin, address, state):
    """Answer the page's reads of ``address`` with ``state``'s fixture, or
    refuse them while it has none; returns the reads. Its load goes through."""
    reads = []

    def answer(route):
        if route.request.resource_type == "document":
            route.continue_()
            return
        reads.append(route.request.url)
        if state["fixture"] is None:
            route.fulfill(status=403, content_type="text/html", body="<p>No</p>")
        else:
            route.fulfill(
                response=route.fetch(url=origin + state["fixture"], method="GET")
            )

    page.route(lambda url: re.split("[#?]", url)[0] == origin + address, answer)
    return reads


def background(page, state, refused=True):
    """Answer the header's poll, or refuse it while ``state`` has no fixture
    (never, unless ``refused``); returns the polls."""
    polls = []

    def answer(route):
        polls.append(route.request.url)
        work = ("queued", "running", "retry_wait", "abandoned", "active")
        route.fulfill(
            status=401 if refused and state["fixture"] is None else 200,
            json={
                "counts": dict.fromkeys(work, 3),
                "delivery_unknown": 0,
                "delivery_unknown_other": 0,
            },
        )

    page.route("**/admin/background/counts", answer)
    return polls


REFUSED = "Couldn't check for updates. Reload the page or sign in again."


@pytest.mark.parametrize(
    "address, fixture, before, after",
    [
        (BACKGROUND, BACKGROUND_LATER, "Running: 1", "Running: 2"),
        (
            CHANGE_RUNNING,
            "/live-running-applied",
            "Applying your change",
            "Applied: your change is saved",
        ),
        (WORKLIST, ACCEPTED, None, "Ready to update"),
    ],
    ids=["re-read", "status", "worklist"],
)
def test_a_page_in_view_hides_itself_and_goes_on_afterwards(
    page, component_origin, address, fixture, before, after
):
    """Nobody touches the page: the refusal of its own reads makes it ask,
    once. Shown again, all that was refused goes on without a reload."""
    state = {"fixture": None}
    reads = answers(page, component_origin, address, state)
    # On the worklist only its own check, a minute on, is refused.
    polls = background(page, state, refused=address != WORKLIST)
    page.set_viewport_size({"width": 1366, "height": 900})
    site = Site(page, component_origin, address)
    page.mouse.move(1, 1)
    site.answer = SIGNED_OUT
    run(page, 70)
    site.is_hidden()
    asked, polled, read = len(site.asked), len(polls), len(reads)
    assert asked <= 2
    # Hidden, the page asks for its person and for nothing else.
    run(page, 95)
    assert len(site.asked) - asked in (3, 4)
    assert (len(polls), len(reads)) == (polled, read)
    state["fixture"] = fixture
    site.answer = signed_in(minutes=3)
    site.come_back()
    hidden(site.dialog)
    run(page, 65)
    visible(page.locator("main").get_by_text(after).first)
    if before:
        hidden(page.locator("main").get_by_text(before).first)
    has_text(page.locator(TOTAL).first, "12")
    hidden(page.get_by_text(REFUSED))
    assert site.loads == ["GET"]


def test_a_refused_read_alone_hides_nothing(page, component_origin):
    """As after a changed role: the session goes on. It is asked once for the
    refusal (and in Firefox once for the window's focus at load)."""
    state = {"fixture": None}
    polls = background(page, state)
    site = left_open(page, component_origin)
    run(page, 125)
    site.is_shown()
    assert len(site.asked) in (1, 2) and len(polls) <= 2


def test_a_setup_page_promises_no_return_and_loads_afresh(page, component_origin):
    """A setup ends with its sign-in, whoever signs in next."""
    site = Site(page, component_origin, COLLECTING)
    site.answer = SIGNED_OUT
    site.come_back()
    site.is_hidden()
    has_text(
        page.locator("#session-ended-next"),
        "This page is hidden and can't be used any more. Sign in again in the "
        "new tab that opens, then open the setup overview.",
    )
    site.answer = signed_in()
    with page.expect_navigation():
        site.come_back()
    eventually(page, "() => document.readyState", "complete")
    assert site.loads == ["GET", "GET"]
    assert page.locator("html[data-signed-out]").count() == 0


def test_a_fresh_load_that_never_comes_ends_in_the_dialog(page, component_origin):
    """Stopped or stuck, it leaves no blank page without a word."""
    site = left_open(page, component_origin)
    # The browser stays on the page it has, as after the reader's Stop.
    page.route(component_origin + PAGE, lambda route: route.fulfill(status=204))
    site.answer = signed_in(SOMEBODY_ELSE)
    site.come_back()
    eventually(page, SHOWN, [])
    hidden(site.dialog)
    pass_time(page, 11_000)
    site.is_hidden()
    assert site.loads == ["GET", "GET"]
    page.unroute(component_origin + PAGE)
    with page.expect_navigation():  # the next check tries again
        page.clock.run_for(25_000)
    has_value(site.name, "Sample campaign")


def test_a_clock_set_back_does_not_stop_the_checks(page, component_origin):
    """The page in view still finds its person; the countdown's last words
    are gone from the ended dialog."""
    site = left_open(page, component_origin)
    site.answer = None
    page.clock.fast_forward(56 * 60 * 1000)
    said = page.locator("[data-session-announce]")
    has_text(said, "You'll be signed out in 4 minutes because of inactivity.")
    site.answer = SIGNED_OUT
    page.clock.run_for(35_000)
    site.is_hidden()
    has_text(said, "")
    page.clock.set_system_time(NOW)
    site.answer = signed_in()
    page.clock.run_for(3_000)
    site.is_shown()
