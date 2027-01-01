"""The Users page, New and Edit user, in real browsers (#952 slice 5).

The Users tab (#3146; the tabs themselves are test_users_tabs.py's): one
table whose rows stay one line (a long address or Name is cut short with an
ellipsis only where the table has no room for it, and shown whole in its
title), sorted on the server in place;
Delete through the shared dialog, then an in-place redraw; New user's Email
lookup filling the Name from ParishSoft without overwriting a typed one; the
reader's own row without Delete and their own lower roles unavailable, with
the reason; Last successful sign-in in the compact parish format; and a
change whose status can no longer be read settling at once. Pages and POST
answers are user_components'.
"""

import json
from urllib.parse import parse_qs

import pytest

from parishkit.stewardship.accounts import google_account_help
from parishkit.stewardship.accounts.user_views import TEST_VOIDED

from .test_components import axe_violations
from .test_page_help import serve_topics
from .user_components import (
    EDIT,
    EDIT_ONLY,
    EDIT_OWN,
    EDIT_PLEDGES,
    HELP_LIST,
    LEADERS_TAB,
    LEADERS_WIDE,
    LIST,
    LIST_ORDINARY,
    LIST_PENDING,
    LIST_PLEDGES,
    LIST_VOIDS,
    LONG_EMAIL,
    LONG_NAME,
    NAMES,
    NEW,
    NEW_TAKEN,
    NEW_VOIDS,
    PENDING,
    PLEDGES_EMAIL,
    SINGLE,
    SUGGESTED,
)
from .waits import eventually, has_attribute, hidden, styled, visible

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)
# Whether a .cell-ellipsis is cut short: its value needs more than its one
# clamped line.
CUT = "node => node.scrollHeight > node.clientHeight + 1"
PAGES = (LIST, SINGLE, NEW, EDIT, EDIT_ONLY, EDIT_OWN, LIST_PLEDGES, EDIT_PLEDGES)
# Whether the user form's Review is held unavailable.
REVIEW_HELD = "document.querySelector('#user-entry-form button[type=submit]').disabled"


def rows(page):
    """The Users table's body rows, top to bottom."""
    return page.locator("table.users-table tbody tr")


def emails(page):
    """Each row's address, top to bottom."""
    return [text.strip() for text in rows(page).locator("th").all_inner_texts()]


def watch(page):
    """Fail on any script error, and mark the page so a reload shows."""
    failures = []
    page.on("pageerror", lambda error: failures.append(str(error)))
    page.evaluate("window.notReloaded = true")
    return failures


@pytest.mark.parametrize("width", [320, 1280])
def test_pages_fit_the_screen_and_are_accessible(
    page, component_origin, axe_source, width
):
    """No sideways page scroll and no axe violation, phone width and desktop."""
    page.set_viewport_size({"width": width, "height": 900})
    for path in PAGES:
        page.goto(component_origin + path)
        assert page.evaluate(
            "document.documentElement.scrollWidth <= window.innerWidth"
        ), path
        assert axe_violations(page, axe_source) == [], path


def test_rows_are_one_line_with_ellipsis_and_tooltips(page, component_origin):
    """A long address and Name are cut short, whole in the text; the tip that
    shows them whole is tested in test_cut_values.py."""
    page.set_viewport_size({"width": 1280, "height": 900})
    page.goto(component_origin + LIST)
    assert emails(page) == [
        LONG_EMAIL,
        "admin@example.org",
        "leader@example.org",
        "second@example.org",
    ]
    heights = rows(page).evaluate_all(
        "rows => rows.map(row => row.getBoundingClientRect().height)"
    )
    # One line each: every row is as tall as the others, within a pixel.
    assert max(heights) - min(heights) <= 1, heights
    for value in (LONG_EMAIL, LONG_NAME):
        cell = page.locator(".cell-ellipsis", has_text=value)
        assert cell.text_content() == value
        assert cell.evaluate(CUT)
    # Edit is a link to the user's own page. The reader's own row has no
    # Delete even though another Administrator remains; the other one has.
    admin = rows(page).nth(1)
    assert (
        admin.get_by_role("link", name="Edit admin@example.org")
        .get_attribute("href")
        .startswith("/admin/users/")
    )
    assert admin.get_by_role("button", name="Delete admin@example.org").count() == 0
    visible(rows(page).nth(3).get_by_role("button", name="Delete second@example.org"))
    visible(page.get_by_text("you can't delete yourself", exact=False))
    # No row has a Sign-in activity control (Administrator, 2026-10-11); the
    # link above the table opens System logs.
    assert (
        page.locator("table.users-table").get_by_text("Sign-in activity").count() == 0
    )
    # Its only forms are the deletable rows' own Delete forms (#2779).
    assert page.locator("table.users-table form:not([id^='user-delete-'])").count() == 0
    visible(page.get_by_role("link", name="See sign-in activity in System logs"))
    # Never signed in.
    assert "Never" in rows(page).nth(3).inner_text()


@pytest.mark.parametrize("width", [320, 641, 760, 1366])
def test_an_address_is_whole_where_the_table_has_room(page, component_origin, width):
    """#3146: at laptop width an address the page once cut at a fixed 14rem
    shows whole, beside the Names, with no scrolling; at every width each
    row stays one line and the page never scrolls sideways."""
    page.set_viewport_size({"width": width, "height": 900})
    page.goto(component_origin + LIST_ORDINARY)
    styled(page)
    heights = rows(page).evaluate_all(
        "rows => rows.map(row => row.getBoundingClientRect().height)"
    )
    assert max(heights) - min(heights) <= 1, heights
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    if width == 1366:
        address = page.locator(".cell-ellipsis", has_text=PLEDGES_EMAIL)
        assert address.evaluate("node => node.getBoundingClientRect().width") > 224
        cells = page.locator("#users-table tbody .cell-ellipsis")
        assert not any(cells.evaluate_all(f"cells => cells.map({CUT})"))
        box = page.locator("#users-table .table-scroll")
        assert box.evaluate("node => node.scrollWidth <= node.clientWidth")


@pytest.mark.parametrize("width", [390, 960, 1280])
def test_a_short_value_is_never_cut_for_another_column(page, component_origin, width):
    """#3146: a leader of many Ministries has a list that would take every
    spare pixel; each Member's name and ordinary address stay whole beside
    it, and no short value holds more room than it needs while the table is
    out of room."""
    page.set_viewport_size({"width": width, "height": 900})
    page.goto(component_origin + LEADERS_WIDE + LEADERS_TAB)
    styled(page)
    cells = page.locator("#leaders-table tbody .cell-ellipsis")
    assert cells.count() == 4
    assert not any(cells.evaluate_all(f"cells => cells.map({CUT})"))
    if width < 1280:
        widths = cells.evaluate_all(
            "cells => cells.map(cell => cell.getBoundingClientRect().width)"
        )
        assert max(widths) < 192, widths


def test_last_sign_in_uses_the_compact_parish_format(page, component_origin):
    """The compact parish format in the browser's zone, as dense tables show it.

    The page fixture's browser is in Los Angeles; the sign-in was 15:04 UTC,
    and the default parish style is US long (Administrator, 2026-10-11).
    """
    page.goto(component_origin + LIST)
    cell = page.locator("table.users-table time[data-local-instant]").first
    assert cell.get_attribute("data-compact") is not None
    eventually(
        page,
        "document.querySelector('table.users-table time').textContent"
        " === 'Sep 19, 2026 8:04 AM'",
    )
    # The machine-readable time stays the instant itself.
    assert cell.get_attribute("datetime").startswith("2026-09-19T15:04")


def test_role_heading_sorts_in_place(page, component_origin):
    """Role sorts by level, Administrators first, without a reload."""
    page.set_viewport_size({"width": 1280, "height": 900})
    page.goto(component_origin + LIST)
    failures = watch(page)
    page.locator('th[data-sort-column="role"] .sort-link').click()
    has_attribute(
        page.locator('th[data-sort-column="role"]'), "aria-sort", "descending"
    )
    eventually(
        page,
        "document.querySelector('table.users-table tbody tr th').textContent"
        ".includes('admin@example.org')",
    )
    assert emails(page)[-1] == "leader@example.org"
    assert "users_sort=-role" in page.url
    assert page.evaluate("window.notReloaded === true")
    assert not failures


def test_delete_asks_names_the_user_and_redraws_in_place(
    page, component_origin, axe_source
):
    """The dialog names address, Name and role; Delete posts one user."""
    page.set_viewport_size({"width": 1280, "height": 900})
    page.goto(component_origin + LIST)
    failures = watch(page)
    delete = page.get_by_role("button", name="Delete leader@example.org")
    identifier = delete.get_attribute("value")
    # The row's own form, which only pk-admin post submits (#2779): the
    # button inside it is no submitter, so only the dialog acts here.
    own = page.locator(f"form#user-delete-{identifier}")
    assert own.locator("input[type=hidden]").evaluate_all(
        "inputs => inputs.map(input => input.name).sort()"
    ) == ["base_digest", "csrfmiddlewaretoken", "user_id"]
    assert own.get_attribute("data-pk-confirm") == "destructive"
    assert own.locator("[type=submit]").count() == 0
    delete.click()
    dialog = page.locator("dialog[data-confirm-dialog]")
    visible(dialog)
    assert dialog.locator("h2").inner_text() == (
        "Delete leader@example.org (Leader, Lee, Ministry leader)?"
    )
    assert "can no longer sign in" in dialog.inner_text()
    # Their role in ParishSoft would bring them back (#4227).
    assert "otherwise Import all adds them again." in dialog.inner_text()
    assert axe_violations(page, axe_source) == []
    # Another role's dialog keeps the usual words.
    dialog.get_by_role("button", name="Cancel", exact=True).click()
    page.get_by_role("button", name=f"Delete {LONG_EMAIL}").click()
    visible(dialog)
    assert "can be added again later as a new user." in dialog.inner_text()
    # A report email names a user, not an address (#4302).
    assert "If you add them again, choose the new user there." in dialog.inner_text()
    assert "Import all" not in dialog.inner_text()
    dialog.get_by_role("button", name="Cancel", exact=True).click()
    delete.click()
    visible(dialog)
    with page.expect_request(lambda request: request.method == "POST") as sent:
        dialog.get_by_role("button", name="Delete", exact=True).click()
    fields = parse_qs(sent.value.post_data or "")
    assert fields["user_id"] == [identifier]
    assert fields["base_digest"] == ["a" * 64]
    assert set(fields) == {"csrfmiddlewaretoken", "base_digest", "user_id"}
    hidden(dialog)
    eventually(
        page, "document.querySelectorAll('table.users-table tbody tr').length === 3"
    )
    assert "leader@example.org" not in emails(page)
    assert page.evaluate("window.notReloaded === true")
    assert not failures


@pytest.mark.parametrize("width", [320, 1366])
def test_the_dialogs_say_that_the_test_email_no_longer_counts(
    page, component_origin, axe_source, width
):
    """New user's and Delete's dialogs hold the note whole beside their buttons, and
    the Users page itself looks as it does without it (#4500)."""
    page.set_viewport_size({"width": width, "height": 900})
    heights = []
    for address in (LIST, LIST_VOIDS):
        page.goto(component_origin + address)
        heights.append(page.evaluate("document.documentElement.scrollHeight"))
    assert heights[0] == heights[1]
    page.get_by_role("button", name="Delete leader@example.org").click()
    deletion = page.locator("dialog#user-delete")
    visible(deletion)
    visible(deletion.get_by_text(str(TEST_VOIDED), exact=True))
    visible(deletion.get_by_role("button", name="Delete", exact=True))
    assert axe_violations(page, axe_source) == []
    page.goto(component_origin + NEW_VOIDS)
    page.locator("#id_email").fill("new@example.org")
    page.locator("#id_name").fill("Smith, Ann")
    eventually(page, REVIEW_HELD, False)
    page.get_by_role("button", name="Add the user").click()
    review = page.get_by_role("dialog", name="Add this user?")
    visible(review)
    visible(review.locator("#user-review-test"))
    assert review.locator("#user-review-test").inner_text() == str(TEST_VOIDED)
    assert "user-review-test" in review.get_attribute("aria-describedby")
    assert page.evaluate(
        "document.documentElement.scrollWidth <= document.documentElement.clientWidth"
    )
    assert axe_violations(page, axe_source) == []


def test_the_reader_cannot_delete_or_demote_themselves(page, component_origin):
    """Own row: no Delete; own Edit: lower roles unavailable, the reason said.

    As the only Administrator, and with another Administrator present.
    """
    page.goto(component_origin + SINGLE)
    admin = rows(page).nth(0)
    assert admin.get_by_role("button", name="Delete admin@example.org").count() == 0
    visible(admin.get_by_role("link", name="Edit admin@example.org"))
    visible(page.get_by_text("you can't delete yourself", exact=False))
    for path in (EDIT_ONLY, EDIT_OWN):
        page.goto(component_origin + path)
        roles = page.get_by_role("group", name="Role")
        assert roles.get_by_label("Administrator").is_checked()
        assert roles.get_by_label("Staff").is_disabled()
        assert roles.get_by_label("Ministry leader").is_disabled()
        reason = page.locator("#user-roles-reason")
        assert "This is your own user" in reason.inner_text(), path
        assert reason.get_attribute("id") in roles.get_attribute("aria-describedby")
    # Another user's Edit page reserves the same line, empty.
    page.goto(component_origin + EDIT)
    assert page.locator("#user-roles-reason").inner_text() == ""
    assert page.get_by_role("group", name="Role").get_by_label("Staff").is_enabled()


def test_a_refused_status_read_settles_change_status(page, component_origin):
    """A 403 status read ends the wait with a plain final status, in place."""
    page.goto(component_origin + PENDING)
    failures = watch(page)
    region = page.locator("[data-live-status]")
    assert region.get_attribute("data-live-pending") is not None
    visible(page.get_by_text("Applying your change", exact=False))
    page.route(
        "**" + PENDING,
        lambda route: route.fulfill(status=403, body="Forbidden"),
    )
    eventually(
        page,
        "!document.querySelector('[data-live-status]')"
        ".hasAttribute('data-live-pending')",
    )
    visible(page.get_by_role("heading", name="Status unavailable"))
    assert "no longer has access" in region.inner_text()
    assert "Applying your change" not in region.inner_text()
    assert region.get_attribute("data-live-state") == "unknown"
    assert page.locator(".live-status-problem").is_hidden()
    assert page.evaluate("window.notReloaded === true")
    assert not failures


def test_a_refused_status_read_ends_the_delete_dialogs_wait(page, component_origin):
    """The dialog stops following a status it can no longer read, and says so."""
    page.set_viewport_size({"width": 1280, "height": 900})
    page.goto(component_origin + LIST_PENDING)
    failures = watch(page)
    reads = []

    def status(route):
        """The first read is the redirect's answer; the next is refused."""
        reads.append(route.request.url)
        if len(reads) == 1:
            route.continue_()
        else:
            route.fulfill(status=403, body="Forbidden")

    page.route("**" + PENDING, status)
    page.get_by_role("button", name="Delete leader@example.org").click()
    dialog = page.locator("dialog[data-confirm-dialog]")
    visible(dialog)
    dialog.get_by_role("button", name="Delete", exact=True).click()
    error = dialog.locator("[data-confirm-error]")
    visible(error)
    assert "can no longer be checked" in error.inner_text()
    assert len(reads) == 2
    assert "leader@example.org" in emails(page)
    assert not failures


def test_new_user_fills_the_name_from_parishsoft(page, component_origin):
    """Leaving Email fills the first name, suggests the rest, says so."""
    page.goto(component_origin + NEW)
    failures = watch(page)
    roles = page.get_by_role("group", name="Role")
    assert roles.get_by_label("Ministry leader").is_checked()
    name = page.get_by_label("Name", exact=True)
    help_line = page.locator("[data-names-help]")
    before = help_line.bounding_box()["y"]
    with page.expect_request(lambda request: request.method == "POST") as sent:
        page.get_by_label("Email", exact=True).fill("ann@example.org")
        page.get_by_label("Email", exact=True).press("Tab")
    # The address travels in the POST body, never in a URL.
    assert "ann" not in sent.value.url
    assert parse_qs(sent.value.post_data)["email"] == ["ann@example.org"]
    eventually(
        page,
        "document.querySelector('[data-user-name]').value === "
        + json.dumps(SUGGESTED[0]),
    )
    assert help_line.inner_text() == "Suggested from ParishSoft: Smith, Ann; Smith, Bob"
    assert (
        page.locator("#user-names option").evaluate_all(
            "options => options.map(option => option.value)"
        )
        == SUGGESTED
    )
    # The help line was there all along: nothing below it moved.
    assert help_line.bounding_box()["y"] == before
    # A Name the Administrator typed is never overwritten.
    name.fill("Typed, Name")
    page.get_by_label("Email", exact=True).fill("bob@example.org")
    with page.expect_request(lambda request: request.method == "POST"):
        page.get_by_label("Email", exact=True).press("Tab")
    eventually(
        page,
        "document.querySelector('[data-names-help]').textContent.startsWith('Suggested')",
    )
    assert name.input_value() == "Typed, Name"
    # Review posts the form as the page draws it; the review opens in the
    # shared review dialog (#750, test_review_dialog).
    with page.expect_request(lambda request: request.method == "POST") as review:
        page.get_by_role("button", name="Add the user").click()
    fields = parse_qs(review.value.post_data)
    assert fields["action"] == ["preview"] and fields["role"] == ["ministry_leader"]
    dialog = page.get_by_role("dialog", name="Add this user?")
    visible(dialog)
    visible(dialog.get_by_role("button", name="Apply"))
    assert not failures


def test_an_address_already_a_user_is_marked_at_the_field(page, component_origin):
    """The lookup's error shows at Email and clears on the next edit."""
    page.goto(component_origin + NEW_TAKEN)
    email = page.get_by_label("Email", exact=True)
    email.fill("staff@example.org")
    email.press("Tab")
    has_attribute(page.locator("[data-user-email]"), "aria-invalid", "true")
    error = page.locator("[data-email-error]")
    visible(error)
    assert "already a user" in error.inner_text()
    assert error.get_attribute("id") in email.get_attribute("aria-describedby")
    email.fill("other@example.org")
    hidden(error)
    assert email.get_attribute("aria-invalid") != "true"


def test_a_pasted_invisible_character_is_taken_out(page, component_origin):
    """The live check never refuses an address for something unseen (#4330),
    and leaving the field looks the cleaned address up, once: WebKit fires no
    change event for a value that a script set."""
    page.goto(component_origin + NEW)
    failures = watch(page)
    lookups = HeldLookups(page)
    email = page.get_by_label("Email", exact=True)
    lookups.ask("\u200ba\u200bnn@exam\u00adple.org\ufeff")
    assert email.input_value() == "ann@example.org"
    # Time for a second request, which must not come.
    page.wait_for_timeout(300)
    (route,) = lookups.routes
    assert "ann%40example.org" in route.request.post_data
    lookups.answer(200, {"error": None, "names": SUGGESTED})
    help_says(page, "Suggested from ParishSoft")
    assert page.get_by_label("Name", exact=True).input_value() == SUGGESTED[0]
    # Coming back and leaving again asks nothing new.
    email.focus()
    email.press("Tab")
    page.wait_for_timeout(300)
    assert lookups.routes == []
    assert email.get_attribute("aria-invalid") != "true"
    hidden(page.locator("[data-email-error]"))
    assert not failures


def test_edit_shows_the_address_and_each_identity(page, component_origin):
    """Email is shown, not editable; disabled identities are named."""
    page.goto(component_origin + EDIT)
    assert page.locator("input[name=email]").count() == 0
    visible(page.get_by_text("leader@example.org", exact=True).first)
    visible(page.get_by_text("is disabled and can't sign in", exact=False))
    section = page.locator("#user-sign-in-activity")
    assert section.get_by_role("button").count() == 2
    assert page.get_by_label("Name", exact=True).input_value() == "Leader, Lee"


class HeldLookups:
    """New user's lookup answers, held until the test releases each one.

    Each POST to the lookup is kept unanswered, so the page shows its
    "Looking up" state, until ``answer`` fulfills the oldest one.
    """

    def __init__(self, page):
        """Intercept the page's lookup POSTs."""
        self.page, self.routes = page, []
        page.route("**" + NAMES, lambda route: self.routes.append(route))

    def ask(self, email):
        """Leave Email holding ``email``, and wait for its held request."""
        held = len(self.routes)
        field = self.page.get_by_label("Email", exact=True)
        field.fill(email)
        field.press("Tab")
        deadline = 50
        while len(self.routes) == held and deadline:
            self.page.wait_for_timeout(100)
            deadline -= 1
        assert len(self.routes) > held, "the lookup was not sent"

    def answer(self, status, body):
        """Answer the oldest held lookup with ``status`` and JSON ``body``."""
        self.routes.pop(0).fulfill(
            status=status, content_type="application/json", body=json.dumps(body)
        )


def help_says(page, start):
    """Wait until the Name's help line starts with ``start``."""
    eventually(
        page,
        "document.querySelector('[data-names-help]').textContent.startsWith("
        + json.dumps(start)
        + ")",
    )


@pytest.mark.parametrize("width", [320, 1280])
def test_role_choices_never_move_while_the_lookup_answers(
    page, component_origin, width
):
    """Waiting, many names, none, an error and a failure: Role stays put (#736)."""
    page.set_viewport_size({"width": width, "height": 900})
    page.goto(component_origin + NEW)
    failures = watch(page)
    roles = page.get_by_role("group", name="Role")
    help_line = page.locator("[data-names-help]")
    place = roles.bounding_box()
    height = help_line.bounding_box()["height"]

    def unmoved(state):
        """The Role fieldset and the help line's height are as they were."""
        now = roles.bounding_box()
        assert (now["x"], now["y"]) == (place["x"], place["y"]), state
        assert help_line.bounding_box()["height"] == height, state
        # The whole words are in the title, whatever the line can show.
        assert help_line.get_attribute("title") == help_line.text_content(), state

    lookups = HeldLookups(page)
    lookups.ask("ann@example.org")
    help_says(page, "Looking up")
    unmoved("waiting")
    many = [f"Montgomery-Fitzwilliam {number}, Bartholomew" for number in range(8)]
    lookups.answer(200, {"error": None, "names": many})
    help_says(page, "Suggested from ParishSoft")
    unmoved("many names")
    # A long answer is cut short with an ellipsis, never wrapped.
    assert help_line.evaluate("node => node.scrollWidth > node.clientWidth")
    assert help_line.evaluate("node => getComputedStyle(node).textOverflow") == (
        "ellipsis"
    )
    lookups.ask("nobody@example.org")
    lookups.answer(200, {"error": None, "names": []})
    help_says(page, "No ParishSoft Member")
    unmoved("no names")
    lookups.ask("staff@example.org")
    # Longer than the real message, so it would wrap at 320 px in every
    # browser font: the error line must stay one line high (#736).
    lookups.answer(
        200,
        {
            "error": "This address is already a user, so add a different address.",
            "names": [],
        },
    )
    visible(page.locator("[data-email-error]"))
    unmoved("already a user")
    error = page.locator("[data-email-error] li")
    assert error.get_attribute("title") == error.text_content()
    lookups.ask("busy@example.org")
    lookups.answer(429, {"error": None, "names": []})
    help_says(page, "Couldn't look up")
    unmoved("refused")
    assert not failures


def test_a_filled_name_is_cleared_when_the_address_has_none(page, component_origin):
    """A Name filled for an earlier address goes; a typed Name stays."""
    page.goto(component_origin + NEW)
    failures = watch(page)
    name = page.get_by_label("Name", exact=True)
    lookups = HeldLookups(page)
    lookups.ask("ann@example.org")
    lookups.answer(200, {"error": None, "names": SUGGESTED})
    eventually(
        page,
        "document.querySelector('[data-user-name]').value === "
        + json.dumps(SUGGESTED[0]),
    )
    # No match: the filled Name is cleared.
    lookups.ask("nobody@example.org")
    lookups.answer(200, {"error": None, "names": []})
    help_says(page, "No ParishSoft Member")
    assert name.input_value() == ""
    # A failed lookup clears a filled Name too.
    lookups.ask("ann@example.org")
    lookups.answer(200, {"error": None, "names": SUGGESTED})
    help_says(page, "Suggested from ParishSoft")
    assert name.input_value() == SUGGESTED[0]
    lookups.ask("broken@example.org")
    lookups.answer(503, {"errors": []})
    help_says(page, "Couldn't look up")
    assert name.input_value() == ""
    # An address already a user clears it as well.
    lookups.ask("ann@example.org")
    lookups.answer(200, {"error": None, "names": SUGGESTED})
    help_says(page, "Suggested from ParishSoft")
    lookups.ask("staff@example.org")
    lookups.answer(200, {"error": "This address is already a user.", "names": []})
    visible(page.locator("[data-email-error]"))
    assert name.input_value() == ""
    # A Name the Administrator typed is kept, whatever the answer.
    name.fill("Typed, Name")
    lookups.ask("other@example.org")
    lookups.answer(200, {"error": None, "names": []})
    help_says(page, "No ParishSoft Member")
    assert name.input_value() == "Typed, Name"
    assert not failures


def test_edit_review_waits_for_a_change(page, component_origin):
    """Edit user's Save is unavailable until the Name or role changes (#921)."""
    page.goto(component_origin + EDIT)
    review = page.get_by_role("button", name="Save", exact=True)
    hint = page.locator("[data-unchanged-hint]")
    eventually(page, REVIEW_HELD)
    visible(hint)
    name = page.get_by_label("Name", exact=True)
    name.fill("Leader, Lee B")
    eventually(page, REVIEW_HELD, False)
    assert hint.evaluate("node => getComputedStyle(node).visibility") == "hidden"
    # Back to the saved Name: unavailable again.
    name.fill("Leader, Lee")
    eventually(page, REVIEW_HELD)
    page.get_by_role("group", name="Role").get_by_label("Staff").check()
    eventually(page, REVIEW_HELD, False)
    assert review.is_enabled()


def test_google_account_guidance_shows_where_sign_in_fails(page, component_origin):
    """A refused leader sees their address; the Administrator the guidance.

    The no-access page (#2116) names the address Google verified and says
    a different address needs a Google Account, in its own wording rather
    than the shared guidance; the Admin sign-in page (#2115) and the other
    refusals show neither. On Users, the line under the table counts the
    Ministry leader who never signed in, and the page's Help shows the
    guidance (#1593) for the Administrator to pass on, in the users topic
    (#3196).
    """
    page.goto(component_origin + "/denied-admin")
    heading = page.get_by_role("heading", level=1)
    assert heading.inner_text() == "No access with this account"
    visible(page.locator("strong").get_by_text("outsider@example.net"))
    visible(page.get_by_text("It doesn't have to be a Gmail address"))
    visible(page.get_by_role("button", name="Sign in with a different account"))
    visible(page.get_by_role("link", name="Family campaign portal"))
    for path in (
        "/login",
        "/denied",
        "/denied-admin",
        "/denied-admin-default",
        "/denied-admin-unfinished",
        "/denied-admin-limited",
    ):
        page.goto(component_origin + path)
        guidance = page.get_by_text("Sign in with the email address the parish")
        assert guidance.count() == 0, path
    page.set_viewport_size({"width": 320, "height": 900})
    page.goto(component_origin + LIST)
    line = page.locator("#users-never-signed-in")
    assert line.inner_text() == "1 Ministry leader has never signed in."
    # The line keeps one height at 320 px in every form (count 1, the longest
    # plural, and none), so the table below it never moves (#736).
    heights = set()
    for text in (
        "1 Ministry leader has never signed in.",
        "112 Ministry leaders and 12 Staff users have never signed in.",
        "Every Ministry leader and Staff user has signed in.",
    ):
        line.evaluate("(el, t) => { el.textContent = t; }", text)
        heights.add(line.bounding_box()["height"])
    assert len(heights) == 1, heights
    page.set_viewport_size({"width": 1280, "height": 900})
    serve_topics(page, [])
    page.goto(component_origin + HELP_LIST)
    page.locator("[data-help-toggle]").click()
    panel = page.get_by_role("complementary", name="Help")
    visible(panel.get_by_text(str(google_account_help.WHICH_ADDRESS)))


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("width", [320, 1366])
def test_family_pledges_follows_the_role_and_moves_nothing(
    page, component_origin, axe_source, width, scheme
):
    """The Family pledges box is offered only while Staff is chosen (#3018,
    conditional fields); Administrator and Ministry leader say why in the
    same place, which keeps one height, so Save never moves (no layout
    shift). A hidden box is disabled, so it is not sent. Accessible in light
    and dark, at a phone's width and a desktop's."""
    page.set_viewport_size({"width": width, "height": 900})
    page.emulate_media(color_scheme=scheme)
    page.goto(component_origin + EDIT_PLEDGES)
    failures = watch(page)
    box = page.get_by_label("Can see individual Family pledges")
    always = page.locator("#user-pledges-always")
    leaders = page.locator("#user-pledges-not-offered")
    place = page.locator("#user-pledges")
    save = page.get_by_role("button", name="Save", exact=True)
    visible(box)
    assert box.is_checked() and box.is_enabled()
    assert not always.is_visible() and not leaders.is_visible()
    assert axe_violations(page, axe_source) == [], "staff"

    def boxes():
        """The place's and Save's page boxes (a check may scroll the page)."""
        return [
            node.evaluate(
                "node => { const r = node.getBoundingClientRect();"
                " return [r.left + scrollX, r.top + scrollY, r.width, r.height]; }"
            )
            for node in (place, save)
        ]

    start = boxes()
    roles = page.get_by_role("group", name="Role")
    for role, shown in (
        ("Administrator", always),
        ("Ministry leader", leaders),
        ("Staff", box),
    ):
        roles.get_by_label(role, exact=True).check()
        visible(shown)
        # Within half a pixel: Firefox adds subpixel float noise.
        now = boxes()
        assert all(
            abs(a - b) < 0.5
            for box, first in zip(now, start, strict=True)
            for a, b in zip(box, first, strict=True)
        ), (role, now, start)
        # Offered only for Staff: elsewhere it is not shown and not sent.
        eventually(
            page,
            "document.getElementById('id_pledges').disabled",
            role != "Staff",
        )
        assert axe_violations(page, axe_source) == [], role
    # Back on Staff the box keeps its tick.
    assert box.is_checked()
    assert page.evaluate("window.notReloaded") is True
    assert not failures


def test_unticking_family_pledges_reviews_yes_to_no(page, component_origin):
    """Save is offered once the box changes; the compact review says
    "Family pledges: Yes → No" (#3018)."""
    page.goto(component_origin + EDIT_PLEDGES)
    failures = watch(page)
    eventually(page, REVIEW_HELD)
    page.get_by_label("Can see individual Family pledges").uncheck()
    eventually(page, REVIEW_HELD, False)
    page.get_by_role("button", name="Save", exact=True).click()
    dialog = page.get_by_role("dialog")
    visible(dialog)
    summary = dialog.locator("#user-review-summary")
    visible(summary)
    text = " ".join(summary.inner_text().split())
    assert "Family pledges" in text and "Yes" in text and "No" in text, text
    assert dialog.locator("#user-review-pledges").count() == 0
    assert page.evaluate("window.notReloaded") is True
    assert not failures


def test_a_designated_staff_users_role_has_a_family_pledges_chip(
    page, component_origin
):
    """Only the designated Staff user's Role cell has the chip (#3018); an
    Administrator holds it by role and has none. Rows stay one line."""
    page.set_viewport_size({"width": 1366, "height": 900})
    page.goto(component_origin + LIST_PLEDGES)
    assert emails(page) == [
        LONG_EMAIL,
        "admin@example.org",
        PLEDGES_EMAIL,
    ]
    chips = [
        row.get_by_text("Family pledges", exact=True).count()
        for row in rows(page).all()
    ]
    assert chips == [0, 0, 1]
    heights = rows(page).evaluate_all(
        "rows => rows.map(row => row.getBoundingClientRect().height)"
    )
    assert max(heights) - min(heights) <= 1, heights
