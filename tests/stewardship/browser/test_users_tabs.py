"""The Users page's three tabs, in real browsers (#3146).

Users, Leaders to add and Email leaders are the shared tabs (test_tabs.py,
ui-conventions "Tabs"), each label with its table's row count, and these
tests check on this page what the shared script does for every page with
tabs. Every count follows a change applied on any tab, and so does a panel
drawn before the change: it is read again, once, when its tab is next
chosen, at the address it was last shown at, its ticked rows kept; without
a change it is not. An import and the email after it stay on Leaders to
add. A dialog is never open on a tab that is not shown. The tables and
their reviews are tested in test_users_page.py, test_leader_import_page.py,
test_leader_import_then_email.py and test_leader_emails_page.py.
"""

import pytest

from .test_components import axe_violations
from .test_tabs import tab_requests
from .user_components import (
    EMAILS_TAB,
    FOLLOWED,
    FOLLOWED_EMAILED,
    IMPORT,
    LEADERS,
    LEADERS_TAB,
    LIST,
    LIST_FOLLOW,
)
from .waits import eventually, has_attribute, hidden, painted, styled, visible

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)
LABELS = (
    "[...document.querySelectorAll('[role=tab]')]"
    ".map(tab => tab.textContent.trim().replace(/\\s+/g, ' '))"
)
OPEN_DIALOGS = "document.querySelectorAll('dialog[open]').length"
ADDRESS = "location.pathname + location.search"


def tab(page, key):
    """The tab with ``key``."""
    return page.locator(f"#user-tabs-tab-{key}")


def panel(page, key):
    """The panel of the tab with ``key``."""
    return page.locator(f"#user-tabs-panel-{key}")


def open_users(page, origin, address=LIST, *, width=1280):
    """Open ``address``, failing on script errors, marked against a reload."""
    page.set_viewport_size({"width": width, "height": 900})
    page.goto(origin + address)
    styled(page)
    failures = []
    page.on("pageerror", lambda error: failures.append(str(error)))
    page.evaluate("window.notReloaded = true")
    return failures


def choose(page, key):
    """Choose the tab ``key`` and wait for its table."""
    tab(page, key).click()
    has_attribute(tab(page, key), "aria-selected", "true")
    visible(panel(page, key).locator("table").first)


def import_ann(page, *, then):
    """Import Ann Jones on Leaders to add and end its email step with ``then``."""
    ann = LEADERS[0]
    page.get_by_role("checkbox", name=f"Select Jones, Ann ({ann['email']})").check()
    page.get_by_role("button", name="Import selected").click()
    dialog = page.locator("#leader-review")
    visible(dialog)
    dialog.get_by_role("button", name="Apply").click()
    visible(dialog.get_by_role("button", name=then))
    dialog.get_by_role("button", name=then).click()
    hidden(dialog)


def serve(page, origin, wanted, fixture):
    """Answer each fetch (never a page load) of an address ``wanted`` accepts
    with ``fixture``, as the server would after a change."""

    def answer(route):
        """Fulfil a fetch from the fixture; let a page load through."""
        if route.request.resource_type == "document":
            route.continue_()
        else:
            route.fulfill(response=route.fetch(url=origin + fixture))

    page.route(wanted, answer)


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("width", [320, 390, 641, 700, 760, 1366])
def test_each_tab_opens_in_place_with_its_count(
    page, component_origin, axe_source, width, scheme
):
    """Users first, New user above the sign-in activity link; each tab opens
    its own table in place, moving nothing above it, with no sideways scroll
    and no axe violation."""
    page.emulate_media(color_scheme=scheme, reduced_motion="reduce")
    failures = open_users(page, component_origin, width=width)
    assert page.evaluate(LABELS) == ["Users 4", "Leaders to add 3", "Email leaders 2"]
    users = panel(page, "users")
    new = users.get_by_role("link", name="New user").bounding_box()
    activity = users.get_by_role("link", name="See sign-in activity in System logs")
    table = users.locator("#users-table").bounding_box()
    assert new["y"] < activity.bounding_box()["y"] < table["y"]
    # One table at a time: the others are not even drawn.
    assert page.locator("main table").count() == 1
    top = page.evaluate(
        "document.querySelector('[role=tablist]').getBoundingClientRect().top"
        " + window.scrollY"
    )
    for key, region in (("leaders", "#leaders-table"), ("emails", "#emails-table")):
        choose(page, key)
        visible(panel(page, key).locator(region))
        assert page.evaluate(ADDRESS) == f"{LIST}?tab={key}"
        assert page.locator("[role=tabpanel]:not([hidden])").count() == 1
        assert page.evaluate(
            "document.documentElement.scrollWidth <= window.innerWidth"
        ), key
        assert axe_violations(page, axe_source) == [], key
    assert top == page.evaluate(
        "document.querySelector('[role=tablist]').getBoundingClientRect().top"
        " + window.scrollY"
    )
    assert page.evaluate("window.notReloaded === true")
    assert not failures


def test_a_tab_is_read_once_until_a_change_is_applied(page, component_origin):
    """Email leaders, sorted and with a row ticked, is not read again when
    chosen again. After an import applied on Leaders to add, every label's
    count is right at once and Email leaders is read again when chosen, once,
    at its sorted address, with the new leader listed and the row still
    ticked."""
    serve(
        page,
        component_origin,
        lambda url: "emails_sort" in url,
        LIST_FOLLOW + EMAILS_TAB,
    )
    failures = open_users(page, component_origin, LIST_FOLLOW)
    choose(page, "emails")
    emails = panel(page, "emails")
    with page.expect_response(lambda response: "emails_sort" in response.url):
        emails.locator('th[data-sort-column="name"] .sort-link').click()
    eventually(page, f"({ADDRESS}).includes('emails_sort')")
    address = page.evaluate(ADDRESS)
    young = emails.get_by_role(
        "checkbox", name="Select Young, Cy (cy.young@example.org)"
    )
    young.check()
    choose(page, "leaders")
    requests = tab_requests(page)
    # No change applied: chosen again with no request, as it was left.
    choose(page, "emails")
    assert page.evaluate(ADDRESS) == address
    assert requests == []
    assert young.is_checked()
    choose(page, "leaders")
    import_ann(page, then="Not now")
    assert page.evaluate(LABELS) == ["Users 4", "Leaders to add 2", "Email leaders 3"]
    page.unroute_all(behavior="wait")
    serve(
        page,
        component_origin,
        lambda url: "emails_sort" in url,
        FOLLOWED + EMAILS_TAB,
    )
    requests.clear()
    choose(page, "emails")
    visible(emails.get_by_role("checkbox", name="Select Jones, Ann", exact=False))
    assert requests == [component_origin + address]
    assert young.is_checked()
    assert page.evaluate(ADDRESS) == address
    choose(page, "leaders")
    choose(page, "emails")
    assert len(requests) == 1
    page.unroute_all(behavior="wait")
    assert page.evaluate("window.notReloaded === true")
    assert not failures


# The worst moment for an answer (#4148): its text arrives while the browser
# reports sizes, so the script awaiting it goes on right after a size
# observer's callback, inside that frame's reports. The observed box lies
# deeper than anything on the page: whatever the script then changes or
# observes is too shallow to be reported in that frame, which is an error.
ANSWERS_AMID_SIZES = """(() => {
  window.sizeErrors = [];
  window.answersHeld = 0;
  window.addEventListener("error", (event) => {
    if (event.message.includes("ResizeObserver")) window.sizeErrors.push(event.message);
  });
  const text = Response.prototype.text;
  Response.prototype.text = async function () {
    const words = await text.call(this);
    await new Promise((resolve) => {
      const top = document.createElement("div");
      top.style.cssText = "position: fixed; inset: 0 auto auto 0; width: 1px";
      let box = top;
      for (let depth = 0; depth < 60; depth += 1) {
        box = box.appendChild(document.createElement("div"));
      }
      box.style.height = "1px";
      document.body.append(top);
      new ResizeObserver((_, observer) => {
        observer.disconnect();
        window.answersHeld += 1;
        resolve();
      }).observe(box);
    });
    return words;
  };
})();"""


def test_an_answer_amid_size_reports_raises_no_error(page, component_origin):
    """A tab's panel and an import's steps are drawn outside the browser's
    size reports, though each answer arrives in the middle of them."""
    page.add_init_script(ANSWERS_AMID_SIZES)
    failures = open_users(page, component_origin, LIST_FOLLOW)
    errors = {}
    choose(page, "leaders")
    painted(page)
    errors["tab"] = page.evaluate("window.sizeErrors.splice(0)")
    held = page.evaluate("window.answersHeld")
    assert held
    import_ann(page, then="Not now")
    painted(page)
    errors["import"] = page.evaluate("window.sizeErrors.splice(0)")
    assert page.evaluate("window.answersHeld") > held
    assert errors == {"tab": [], "import": []}
    assert not failures


def test_an_import_and_its_email_need_no_other_tab(page, component_origin):
    """Both steps, the line that says so and Email them now stay on Leaders
    to add; Email leaders then says the email is on its way."""
    failures = open_users(page, component_origin, LIST_FOLLOW + LEADERS_TAB)
    import_ann(page, then="Not now")
    slot = page.locator("#leaders-outcome-action")
    slot.get_by_role("button", name="Email them now").click()
    dialog = page.locator("#leader-review")
    visible(dialog)
    dialog.get_by_role("button", name="Send 1 email").click()
    hidden(dialog)
    eventually(
        page, "/emailed at/.test(document.getElementById('leaders-outcome').title)"
    )
    assert page.evaluate(ADDRESS) == LIST_FOLLOW + LEADERS_TAB
    has_attribute(tab(page, "leaders"), "aria-selected", "true")
    serve(
        page,
        component_origin,
        lambda url: url.split("#")[0] == component_origin + LIST_FOLLOW + EMAILS_TAB,
        FOLLOWED_EMAILED + EMAILS_TAB,
    )
    choose(page, "emails")
    visible(panel(page, "emails").get_by_text("· Still sending (queued)"))
    # That tab's own line stays empty: the reader sent it from the other.
    assert page.locator("#emails-outcome").inner_text() == ""
    page.unroute_all(behavior="wait")
    assert page.evaluate("window.notReloaded === true")
    assert not failures


def test_a_dialog_is_never_open_on_a_tab_that_is_not_shown(page, component_origin):
    """A review whose tab the reader left is dropped when it answers, so it
    never holds the page unseen, and can be asked for again; with a review
    open, Back leaves its tab, and the dialog, as they are."""
    failures = open_users(page, component_origin)
    choose(page, "leaders")
    held = []
    page.route("**" + IMPORT, lambda route: held.append(route))
    everyone = page.get_by_role("button", name="Import all")
    with page.expect_request("**" + IMPORT):
        everyone.click()
    choose(page, "users")
    with page.expect_response("**" + IMPORT):
        held[0].continue_()
    eventually(page, "!document.getElementById('leader-import').inert")
    assert page.evaluate(OPEN_DIALOGS) == 0
    page.unroute("**" + IMPORT)
    choose(page, "leaders")
    everyone.click()
    dialog = page.get_by_role("dialog", name="Import 2 Ministry leaders?")
    visible(dialog)
    page.go_back()
    # The refused switch puts the shown tab's own address back, so a reload
    # and later visits open this tab, not the one Back named.
    page.wait_for_timeout(300)
    assert page.evaluate(ADDRESS) == LIST + LEADERS_TAB
    visible(dialog)
    has_attribute(tab(page, "leaders"), "aria-selected", "true")
    dialog.get_by_role("button", name="Cancel").click()
    hidden(dialog)
    choose(page, "users")
    choose(page, "leaders")
    assert page.evaluate(ADDRESS) == LIST + LEADERS_TAB
    visible(panel(page, "leaders").locator("#leaders-table"))
    assert not failures


def test_a_sort_brings_its_own_tabs_count_up_to_date(page, component_origin):
    """Counts follow every answer taken in place, not only an applied one:
    a user deleted elsewhere is gone from the sorted table and the label."""
    open_users(page, component_origin)
    serve(
        page,
        component_origin,
        lambda url: "users_sort" in url,
        "/users-one-deleted",
    )
    page.locator('th[data-sort-column="role"] .sort-link').click()
    eventually(page, f"({LABELS})[0] === 'Users 3'")
    assert page.evaluate(LABELS)[1:] == ["Leaders to add 3", "Email leaders 2"]
    page.unroute_all(behavior="wait")
