"""A critical problem recorded while an Admin page is open (#3766).

The Background work poll brings the kinds of problem that are open; one that
the page's banner does not name shows as a button in a place kept free for it
(critical-live.html), and the button draws the banner on the page. The clock
is the test's, so each poll is brought forward; Home's answer is a component
page's.
"""

import pytest

from .conftest import NOW
from .in_place_components import BACKGROUND, BACKGROUND_LATER
from .menu_components import PATH as TALL_MENU
from .security_components import BANNER, CLEARED
from .test_admin_notices import open_page
from .test_auto_refresh import IDLE, counts
from .test_components import axe_violations
from .test_in_place import MARK, MARKED
from .waits import eventually, focused, has_text, hidden, painted, recorded, visible

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)

FORM = "/campaign-settings"
SOURCE = {"event": "source_refresh_invalid", "label": "ParishSoft refresh failed"}
MAIL = {"event": "mail_provider_failed", "label": "Email sending failed"}
TITLE = "Critical problems in the past 24 hours"
# Where every control and heading stands, the notice's own place left out.
PLACES = """() => [...document.querySelectorAll(
    'a, button, input, select, textarea, h1, h2, p')]
  .filter((node) => !node.closest('[data-critical-live]') && node.checkVisibility())
  .map((node) => {
    const box = node.getBoundingClientRect();
    return [box.x, box.y, box.width, box.height].map(Math.round).join();
  })"""
# The controls that the notice's button lies over.
COVERED = """() => {
  const over = document.querySelector('[data-critical-live-show]')
    .getBoundingClientRect();
  return [...document.querySelectorAll('a, button, input, select, textarea')]
    .filter((node) => !node.closest('[data-critical-live]') && node.checkVisibility())
    .filter((node) => !node.closest('main'))
    .filter((node) => {
      const box = node.getBoundingClientRect();
      const bar = node.closest('#sidebar')?.getBoundingClientRect();
      const bottom = bar ? Math.min(box.bottom, bar.bottom) : box.bottom;
      return box.width > 0 && box.left < over.right && over.left < box.right
        && box.top < over.bottom && over.top < bottom;
    }).map((node) => node.outerHTML);
}"""
# Collect what the page's polite regions say about a new problem.
HEAR = """() => {
  window.heard = [];
  let last = '';
  new MutationObserver(() => {
    const text = [...document.querySelectorAll('main > [role=status]')]
      .map((node) => node.textContent.trim())
      .find((said) => said.startsWith('New critical problem')) || '';
    if (text && text !== last) window.heard.push(text);
    last = text;
  }).observe(document.body, {childList: true, subtree: true, characterData: true});
}"""


class Site:
    """The answers of a pretend server, and what the page asked of it.

    While ``held`` is a list, the polls' answers wait in it to be called."""

    def __init__(self, page, origin):
        """Answer the poll and Home; every test changes ``critical``."""
        self.page, self.origin = page, origin
        self.critical, self.status, self.home = [], 200, BANNER
        self.polls, self.held = [], None
        page.clock.install(time=NOW)
        page.route("**/admin/background/counts", lambda route: self._counts(route))
        page.route("**/admin/", lambda route: self._home(route))

    def _counts(self, route):
        self.polls.append(route.request.headers.get("x-parishkit-read"))
        work = ("queued", "running", "retry_wait", "abandoned", "active")
        answer = {
            "counts": dict.fromkeys(work, 3),
            "delivery_unknown": 0,
            "delivery_unknown_other": 0,
        }
        if self.critical is not None:
            answer["critical"] = self.critical
        if self.held is None:
            route.fulfill(status=self.status, json=answer)
        else:
            self.held.append(lambda: route.fulfill(status=self.status, json=answer))

    def _home(self, route):
        if self.home is None:
            route.fulfill(status=503, content_type="text/html", body="Not now")
            return
        body = self.page.request.get(self.origin + self.home).text()
        route.fulfill(status=200, content_type="text/html; charset=utf-8", body=body)

    def poll(self):
        """Bring the page's next poll forward and let it read the answer."""
        asked = len(self.polls)
        with self.page.expect_response("**/admin/background/counts") as answer:
            self.page.clock.fast_forward(30000)
        answer.value.finished()
        recorded(self.page, self.polls, asked + 1)


@pytest.fixture
def site(page, component_origin):
    """The pretend server behind ``page``."""
    return Site(page, component_origin)


def button(page):
    """The notice's button, whatever it says."""
    return page.locator("[data-critical-live-show]")


def kinds(page):
    """The problems that the button's accessible name says."""
    return button(page).locator("[data-critical-live-kinds]").text_content()


def fill_in(page):
    """Type into the form's first field with the page scrolled a little, so the
    banner's place at its top is out of view; return the field."""
    field = page.get_by_label("Campaign name")
    field.fill("Words nobody has saved")
    painted(page)
    page.evaluate("window.scrollBy(0, 250)")
    painted(page)
    assert page.evaluate("window.scrollY") >= 250
    return field


@pytest.mark.parametrize("width", [1280, 320])
def test_a_new_problem_shows_on_an_open_page_and_moves_nothing(page, site, width):
    """Within one poll, with a field being typed in: the button says so, no
    control or text moves or is covered, focus and the typed words stay, and
    it is said once however many polls repeat it. The button then draws the
    banner here, in place, and the notice is gone for good."""
    page.set_viewport_size({"width": width, "height": 700})
    page.goto(site.origin + FORM)
    page.evaluate(MARK)
    page.evaluate(HEAR)
    field = fill_in(page)
    site.poll()
    hidden(button(page))
    before = page.evaluate(PLACES)
    site.critical = [SOURCE]
    site.poll()
    visible(button(page))
    has_text(button(page).locator("[data-critical-live-text]"), "New critical problem")
    assert SOURCE["label"] in kinds(page)
    painted(page)
    assert page.evaluate(PLACES) == before
    assert page.evaluate(COVERED) == []
    focused(field)
    has_text(
        page.get_by_role("status").filter(has_text="New critical problem:"),
        "New critical problem: ParishSoft refresh failed.",
    )
    site.poll()
    site.poll()
    assert page.evaluate("window.heard") == [
        "New critical problem: ParishSoft refresh failed."
    ]
    # The poll is automatic: it never counts as the reader's activity.
    assert set(site.polls) == {"passive"}

    button(page).click()
    visible(page.get_by_role("complementary", name=TITLE))
    title = page.locator("#critical-events-title")
    focused(title)
    painted(page)
    assert 0 <= title.bounding_box()["y"] < 700
    hidden(button(page))
    assert field.input_value() == "Words nobody has saved"
    assert page.evaluate(MARKED) == "kept"
    assert page.url == site.origin + FORM
    # The banner's own form carries what this banner shows.
    assert page.locator('#critical-events input[name="shown"]').input_value() == (
        "signed"
    )
    site.poll()
    painted(page)
    hidden(button(page))


def test_the_notice_goes_when_the_problem_does(page, site):
    """Acknowledged elsewhere or ended, the next poll takes it away; the same
    kind failing again is new, and is said again. Several are counted. After
    the sign-in ended nothing is left to see and the page asks no more."""
    page.set_viewport_size({"width": 1280, "height": 700})
    page.goto(site.origin + FORM)
    page.evaluate(HEAR)
    said = page.get_by_role("status").filter(has_text="New critical problem:")
    site.critical = [SOURCE]
    site.poll()
    visible(button(page))
    has_text(said, "New critical problem: ParishSoft refresh failed.")
    site.critical = []
    site.poll()
    hidden(button(page))
    site.critical = [MAIL, SOURCE]
    site.poll()
    has_text(
        button(page).locator("[data-critical-live-text]"), "2 new critical problems"
    )
    has_text(
        said,
        "New critical problem: Email sending failed, ParishSoft refresh failed.",
    )
    assert len(page.evaluate("window.heard")) == 2
    # A keyboard reader on the button keeps their place until they leave it.
    button(page).focus()
    site.critical = []
    site.poll()
    painted(page)
    visible(button(page))
    page.keyboard.press("Shift+Tab")
    page.clock.run_for(10)
    hidden(button(page))
    site.critical = [MAIL]
    site.poll()
    visible(button(page))
    site.status = 403
    site.poll()
    hidden(button(page))
    asked = len(site.polls)
    page.clock.fast_forward(120000)
    painted(page)
    assert len(site.polls) == asked


def test_a_banner_that_names_the_problem_is_enough(page, site):
    """A kind the page's banner names as going on is not told again, another
    kind is; Acknowledge on this page starts anew."""
    page.set_viewport_size({"width": 1280, "height": 700})
    page.goto(site.origin + BANNER)
    site.critical = [SOURCE]
    site.poll()
    painted(page)
    hidden(button(page))
    site.critical = [MAIL, SOURCE]
    site.poll()
    visible(button(page))
    assert MAIL["label"] in kinds(page)
    assert SOURCE["label"] not in kinds(page)
    page.locator("#critical-events").get_by_role("button", name="Acknowledge").click()
    hidden(page.get_by_text(TITLE))
    hidden(button(page))
    site.critical = [SOURCE]
    site.poll()
    visible(button(page))


def test_a_page_that_reads_itself_again_leaves_it_to_the_notice(page, site):
    """Background work's own timed read brings the banner before the poll
    does: it is not drawn and nothing moves; the poll that was already on its
    way still tells of the problem, once. A later read by the page may take a
    drawn banner away again."""
    region = '<div id="critical-events" data-in-place-region data-admin-chrome>'
    plain = page.request.get(site.origin + BACKGROUND_LATER).text()
    banner = page.request.get(site.origin + BANNER).text()
    banner = banner[banner.index(region) :].split("</aside></div>")[0]
    assert plain.count(region + "</div>") == 1
    named = plain.replace(region + "</div>", banner + "</aside></div>")
    answers, reads = [named], []

    def answer(route):
        """Answer the page's own reads; its first load goes through."""
        if route.request.resource_type == "document":
            route.continue_()
            return
        reads.append(route.request.url)
        route.fulfill(content_type="text/html; charset=utf-8", body=answers[0])

    page.route(
        lambda url: url.split("#")[0] == site.origin + BACKGROUND,
        lambda route: answer(route),
    )
    page.set_viewport_size({"width": 1280, "height": 700})
    page.goto(site.origin + BACKGROUND)
    page.evaluate(HEAR)
    shown = page.get_by_role("complementary", name=TITLE)
    top = page.locator("#table").bounding_box()["y"]
    site.critical, site.held = [SOURCE], []
    page.clock.fast_forward(31000)
    has_text(page.locator("#background-counts"), counts(2))
    recorded(page, site.held, 1)
    hidden(shown)
    hidden(button(page))
    site.held.pop()()
    site.held = None
    visible(button(page))
    said = page.get_by_role("status").filter(has_text="New critical problem:")
    has_text(said, "New critical problem: ParishSoft refresh failed.")
    for _ in range(2):
        asked = len(reads)
        site.poll()
        recorded(page, reads, asked + 1)
        eventually(page, IDLE)
        painted(page)
        visible(button(page))
        hidden(shown)
    assert page.locator("#table").bounding_box()["y"] == top
    assert len(page.evaluate("window.heard")) == 1

    button(page).click()
    visible(shown)
    hidden(button(page))
    # Read again with the banner it shows, it stays; without, it goes.
    asked = len(reads)
    site.poll()
    recorded(page, reads, asked + 1)
    eventually(page, IDLE)
    painted(page)
    visible(shown)
    answers[0], site.critical = plain, []
    site.poll()
    hidden(shown)
    painted(page)
    hidden(button(page))


def test_a_banner_taller_than_the_window_shows_its_title(page, site):
    """In a low window the focused title is in view below the top bar, not
    the end of the banner."""
    page.set_viewport_size({"width": 320, "height": 400})
    page.goto(site.origin + FORM)
    fill_in(page)
    site.critical = [SOURCE]
    site.poll()
    button(page).click()
    title = page.locator("#critical-events-title")
    focused(title)
    painted(page)
    bar = page.locator(".topbar").bounding_box()
    box = title.bounding_box()
    assert (
        page.locator("#critical-events").bounding_box()["height"] > 400 - bar["height"]
    )
    assert box["y"] >= bar["y"] + bar["height"]
    assert box["y"] + box["height"] <= 400


def test_a_problem_waits_for_a_dialog_or_the_drawer_to_close(page, site):
    """Behind either the page is inert and a screen reader would not hear it:
    the first poll after it tells of the problem, once."""
    page.set_viewport_size({"width": 320, "height": 700})
    page.goto(site.origin + FORM)
    page.evaluate(HEAR)
    said = page.get_by_role("status").filter(has_text="New critical problem:")
    page.evaluate(
        """() => {
          const dialog = document.createElement('dialog');
          dialog.id = 'in-the-way';
          dialog.innerHTML = '<button>Stay</button>';
          document.body.append(dialog);
          dialog.showModal();
        }"""
    )
    site.critical = [SOURCE]
    site.poll()
    painted(page)
    hidden(button(page))
    page.evaluate("document.getElementById('in-the-way').close()")
    site.poll()
    visible(button(page))
    has_text(said, "New critical problem: ParishSoft refresh failed.")
    page.get_by_role("button", name="Menu", exact=True).click()
    eventually(page, "() => Boolean(document.querySelector('main').closest('[inert]'))")
    site.critical = [MAIL, SOURCE]
    site.poll()
    painted(page)
    assert MAIL["label"] not in kinds(page)
    page.keyboard.press("Escape")
    eventually(
        page, "() => Boolean(document.querySelector('main').closest('[inert]'))", False
    )
    site.poll()
    has_text(said, "New critical problem: Email sending failed.")
    assert len(page.evaluate("window.heard")) == 2


def test_a_banner_that_cannot_be_read_loses_nothing(page, site):
    """The button says so and works again; the page and the typed words stay.
    When somebody else acknowledged meanwhile, it says that none is waiting."""
    page.set_viewport_size({"width": 1280, "height": 700})
    page.goto(site.origin + FORM)
    field = fill_in(page)
    site.critical = [SOURCE]
    site.poll()
    # Each message is said before the next act, so that no two join.
    has_text(
        page.get_by_role("status").filter(has_text="New critical problem:"),
        "New critical problem: ParishSoft refresh failed.",
    )
    site.home = None
    button(page).click()
    has_text(
        button(page).locator("[data-critical-live-text]"), "Couldn't show it. Try again"
    )
    has_text(
        page.get_by_role("status").filter(has_text="Couldn't show"),
        "Couldn't show the critical problem. Try again.",
    )
    assert page.url == site.origin + FORM
    assert field.input_value() == "Words nobody has saved"
    site.home = CLEARED
    button(page).click()
    hidden(button(page))
    focused(page.locator("main h1"))
    has_text(
        page.get_by_role("status").filter(has_text="No critical problem"),
        "No critical problem is waiting now.",
    )
    assert field.input_value() == "Words nobody has saved"


def test_a_server_that_sends_no_list_changes_nothing(page, site):
    """An answer of a release without the list still updates the counts."""
    page.set_viewport_size({"width": 1280, "height": 700})
    page.goto(site.origin + FORM)
    site.critical = None
    site.poll()
    has_text(page.locator("[data-background-total]"), "12")
    hidden(button(page))


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("width", [1280, 320])
def test_the_notice_fits_and_is_accessible(page, site, axe_source, width, scheme):
    """Inside the window, over no control, with no axe violation; at 320 px
    also with text twice as large."""
    problems = open_page(page, site.origin, FORM, width=width, scheme=scheme)
    site.critical = [MAIL, SOURCE]
    site.poll()
    visible(button(page))
    assert axe_violations(page, axe_source) == []
    if width == 320:
        page.evaluate("document.documentElement.style.fontSize = '200%'")
        painted(page)
    box = button(page).bounding_box()
    assert box["x"] >= 0 and box["x"] + box["width"] <= width
    assert box["y"] >= 0 and box["y"] + box["height"] <= 900
    assert page.evaluate(COVERED) == []
    assert problems == []


def test_a_menu_taller_than_the_window_ends_above_the_notice(page, site):
    """The menu scrolls on its own; its last control is reached above the
    notice's place, which is as free without a notice."""
    page.set_viewport_size({"width": 1280, "height": 600})
    page.goto(site.origin + TALL_MENU)
    sidebar = page.locator("#sidebar")
    assert sidebar.evaluate("bar => bar.scrollHeight > bar.clientHeight")
    sidebar.evaluate("bar => bar.scrollTo(0, bar.scrollHeight)")
    painted(page)
    last = sidebar.get_by_role("button", name="Sign out")
    before = last.bounding_box()
    site.critical = [SOURCE]
    site.poll()
    visible(button(page))
    assert last.bounding_box() == before
    assert before["y"] + before["height"] <= button(page).bounding_box()["y"]
    assert page.evaluate(COVERED) == []
