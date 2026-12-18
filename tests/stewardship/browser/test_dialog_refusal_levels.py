"""A dialog's refusal line and the signed-out refusal, at their levels (#3198).

The confirmation and review dialogs (components/confirm-dialog.html) say why
an action was not done below their buttons (ui-v1.js refuseConfirm). That
line is the family's refusal notice at the level the refused answer's status
gives, as a refusal drawn as a page or beside a control is
(test_refusal_notices.py, test_refusal_levels_in_place.py): an outage (503)
or too many attempts (429) the warning notice with the warning icon,
anything else the error notice with the error icon and role="alert". A
message that comes without a refused answer has a level of its own: a server
that could not be reached, and a change saved but not applied yet, are
warnings; a status that can no longer be read and a change that did not
apply are errors. A warning's words are said in the dialog's own live
region, since the page's is inert behind it, and the notice then has no
role, so they are said once (UI-R-025, #3360). Here too: the buttons do not
move, nothing passes the window, axe finds nothing, a classic page's dialog
draws the notice as a converted page's does, and the signed-out refusal has
its icon in a region and is one notice in a dialog. Last, each refusal on
the pages #3360 touched is said once, counting every live region. Which
level each gets is test_refusal_levels.py's.
"""

import json

import pytest

from .backup_test_components import PAGE as INTEGRATION
from .conftest import NOW
from .content_catalog_components import FAILED
from .content_catalog_components import REFUSED as CATALOG
from .family_test_components import SEND as FAMILY_TEST
from .held_emails_components import SIGNED_OUT as HELD_SIGNED_OUT
from .hosted_file_components import CLASSIC as FILES
from .restore_review_components import SIGNED_OUT as RESTORE_SIGNED_OUT
from .setup_live_components import LOAD_AGAIN
from .system_health_components import (
    ACCEPT_REFUSED,
    BACKUP_PAGE,
    BACKUP_SIGNED_OUT,
)
from .test_admin_notices import open_page
from .test_components import axe_violations
from .test_family_test_in_place import ADD_SECOND, search_one
from .test_in_place import MARK, MARKED
from .test_refusal_levels_in_place import (
    CODES,
    ERROR,
    FOCUSED_ERROR,
    LEVELS,
    NOTE,
    SAID_WARNING,
    WARNING,
    WORDS,
    drawn,
    refuse,
)
from .test_refusal_notices import read
from .test_review_dialog import fill_new, review
from .test_system_health import _routed as health_routed
from .user_components import LIST_PENDING, NEW_PENDING, PENDING, REVIEW_POST
from .user_components import NEW_REFUSED as NEW
from .waits import eventually, focused, hidden, same_place, styled, visible

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)

ERROR_LINE = "dialog[open] [data-confirm-error]"
SAID = "dialog[open] [data-confirm-said]"
UNREACHABLE = (
    "The server could not be reached. Reload the page to check whether this was done."
)
UNREVIEWED = (
    "The server could not be reached, so nothing was reviewed. Try again in a moment."
)
WAITING = "The change is saved but not applied yet, so the list is unchanged for now."


# Every live region: a status, an alert or an aria-live element.
LIVE = '[role="status"], [role="alert"], [aria-live]'
# The live regions that hold ``words``, outside anything hidden.
LIVE_HOLDING = f"""(words) => [...document.querySelectorAll('{LIVE}')]
  .filter((node) => !node.closest('[hidden]') && node.textContent.includes(words))
  .map((node) => node.textContent.trim())"""
# Each live region's text now (empty while hidden), to compare with later.
SNAPSHOT_LIVE = f"""() => {{
  window.liveBefore = new Map([...document.querySelectorAll('{LIVE}')]
    .map((node) => [node, node.closest('[hidden]') ? '' : node.textContent.trim()]));
}}"""
# The live regions, outside anything hidden, whose text is new since
# SNAPSHOT_LIVE: what a screen reader says. Unlike CHANGED_SPOKEN, an alert
# counts too.
SAID_SINCE = f"""() => [...document.querySelectorAll('{LIVE}')]
  .filter((node) => !node.closest('[hidden]') && node.textContent.trim()
    && node.textContent.trim() !== window.liveBefore.get(node))
  .map((node) => node.textContent.trim())"""


def answer_posts(page, answer):
    """Answer the page's POSTs with each of ``answer`` in turn: a status, as
    the JSON refusal of that status, or None for no answer at all."""
    queue = list(answer)

    def respond(route):
        """Refuse or drop a POST; pass anything else on."""
        if route.request.method != "POST":
            route.fallback()
            return
        status = queue.pop(0)
        if status is None:
            route.abort()
            return
        body = json.dumps({"errors": [{"code": CODES[status]}]})
        route.fulfill(status=status, content_type="application/json", body=body)

    page.route("**/*", respond)


def ask(page, name):
    """Open the confirmation dialog of the button ``name``; its Delete."""
    page.get_by_role("button", name=name, exact=True).click()
    visible(page.locator("dialog[open][data-confirm-dialog]"))
    return page.locator("dialog[open]").get_by_role("button", name="Delete", exact=True)


def check_line(page, level, words):
    """The open dialog's one refusal notice: at ``level`` with its icon
    beside ``words``. A warning's words are said in the dialog's own live
    region, so the notice, and every line in it, has no role; an error's
    role="alert" is read by itself, and saying it again would repeat it.
    Either way, one live region holds the words (UI-R-025, #3360)."""
    from playwright.sync_api import expect  # imported late: collection needs no browser

    line = page.locator(ERROR_LINE)
    expect(line).to_contain_text(words)
    if level is WARNING:
        assert drawn(page, ERROR_LINE) == SAID_WARNING
        assert line.locator("[role]").count() == 0
        expect(page.locator(SAID)).to_contain_text(words)
    else:
        assert drawn(page, ERROR_LINE) == level
        assert page.locator(SAID).text_content() == ""
    holding = page.evaluate(LIVE_HOLDING, words)
    assert len(holding) == 1, holding
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    return line


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("width", [320, 1366])
@pytest.mark.parametrize("status", [503, 429, 409, 400, 403])
def test_a_refused_action_is_drawn_at_its_status_level(
    page, component_origin, axe_source, status, width, scheme
):
    """Delete in an email table's confirmation, refused: the notice at its
    status's level below the buttons, which stay where they were, focus on
    Cancel, no reload and no axe violation."""
    open_page(page, component_origin, CATALOG, width=width, scheme=scheme)
    styled(page)
    page.evaluate(MARK)
    answer_posts(page, [status])
    accept = ask(page, "Delete Last call")
    before = accept.bounding_box()
    accept.click()
    check_line(page, LEVELS[status], WORDS[status])
    after = accept.bounding_box()
    assert same_place(after["x"], before["x"]) and same_place(after["y"], before["y"])
    focused(page.locator("dialog[open] [data-confirm-cancel]"))
    assert page.evaluate(MARKED) == "kept"
    assert axe_violations(page, axe_source) == []


@pytest.mark.parametrize("width", [320, 1366])
@pytest.mark.parametrize("status", [503, 409])
def test_a_refused_review_and_apply_take_their_status_levels(
    page, component_origin, axe_source, status, width
):
    """The review dialog (New user): a refused Review opens it on its title
    with the notice in it, and a refused Apply shows the notice in it, the
    buttons where they were and focus on Cancel."""
    page.set_viewport_size({"width": width, "height": 900})
    fill_new(page, component_origin, NEW)
    styled(page)
    answer_posts(page, [status])
    dialog = review(page)
    check_line(page, LEVELS[status], WORDS[status])
    focused(dialog.locator("[data-review-title]"))
    assert axe_violations(page, axe_source) == []
    dialog.locator("[data-confirm-cancel]").click()
    hidden(dialog)
    page.unroute("**/*")
    # The accepted review shows no refusal, and nothing is left to say.
    review(page)
    hidden(dialog.locator("[data-confirm-error]"))
    assert page.locator(SAID).text_content() == ""
    answer_posts(page, [status])
    cancel = dialog.locator("[data-confirm-cancel]")
    before = cancel.bounding_box()
    dialog.get_by_role("button", name="Apply").click()
    check_line(page, LEVELS[status], WORDS[status])
    after = cancel.bounding_box()
    assert same_place(after["x"], before["x"]) and same_place(after["y"], before["y"])
    focused(cancel)
    assert axe_violations(page, axe_source) == []


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("width", [320, 1366])
def test_an_unreachable_server_is_a_warning(
    page, component_origin, axe_source, width, scheme
):
    """No answer to the action: it may have been done, so the reader is told
    to look again, not that it failed."""
    open_page(page, component_origin, CATALOG, width=width, scheme=scheme)
    styled(page)
    answer_posts(page, [None])
    ask(page, "Delete Last call").click()
    check_line(page, WARNING, UNREACHABLE)
    assert axe_violations(page, axe_source) == []


def test_an_unreachable_review_is_a_warning(page, component_origin, axe_source):
    """No answer to Review: nothing was sent, and waiting is all it takes."""
    page.set_viewport_size({"width": 1366, "height": 900})
    fill_new(page, component_origin, NEW)
    styled(page)
    page.route("**" + REVIEW_POST, lambda route: route.abort())
    review(page)
    check_line(page, WARNING, UNREVIEWED)
    assert axe_violations(page, axe_source) == []


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("kind", ["confirm", "review"])
def test_a_change_saved_but_not_applied_yet_is_a_warning(
    page, component_origin, axe_source, kind, scheme
):
    """A change still waiting after half a minute: saved, and only waiting
    clears it, so a warning, with the link to its status. The link is not
    part of what is said."""
    page.emulate_media(color_scheme=scheme, reduced_motion="reduce")
    page.set_viewport_size({"width": 1366, "height": 900})
    page.clock.install()
    if kind == "confirm":
        page.goto(component_origin + LIST_PENDING)
        styled(page)
        accept = ask(page, "Delete leader@example.org")
    else:
        fill_new(page, component_origin, NEW_PENDING)
        styled(page)
        accept = review(page).get_by_role("button", name="Apply")
    with page.expect_response(lambda answer: answer.url.endswith(PENDING)):
        accept.click()
    # Past CONFIRM_WAIT_MS, once the dialog follows the pending change.
    line = page.locator(ERROR_LINE)
    for _ in range(40):
        page.clock.fast_forward(2000)
        if line.is_visible():
            break
    check_line(page, WARNING, WAITING)
    visible(line.get_by_role("link", name="See the change's status"))
    assert page.locator(SAID).text_content() == WAITING
    assert axe_violations(page, axe_source) == []


def test_a_status_that_can_no_longer_be_read_is_an_error(page, component_origin):
    """The sign-in or the access ended while the change was followed:
    waiting never clears that."""
    open_page(page, component_origin, LIST_PENDING, width=1366)
    reads = []

    def status(route):
        """The redirect's own answer is read; the next read is refused."""
        reads.append(route.request.url)
        if len(reads) == 1:
            route.continue_()
        else:
            route.fulfill(status=403, body="Forbidden")

    page.route("**" + PENDING, status)
    ask(page, "Delete leader@example.org").click()
    check_line(page, ERROR, "its status can no longer be checked")


def test_a_change_that_did_not_apply_is_an_error(page, component_origin, axe_source):
    """A recorded change that failed: the error, and its status's link."""
    open_page(page, component_origin, FAILED, width=1366)
    styled(page)
    ask(page, "Delete Last call").click()
    line = check_line(page, ERROR, "Not applied")
    visible(line.get_by_role("link", name="See the change's status"))
    assert axe_violations(page, axe_source) == []


def test_a_later_refusal_takes_its_own_level(page, component_origin):
    """An outage, then a changed record, in the same dialog: the second is
    the error, and the first one's words are no longer there to be said."""
    open_page(page, component_origin, CATALOG, width=1366)
    answer_posts(page, [503, 409])
    ask(page, "Delete Last call").click()
    check_line(page, WARNING, WORDS[503])
    page.locator("dialog[open] [data-confirm-cancel]").click()
    accept = ask(page, "Delete Last call")
    hidden(page.locator("dialog[open] [data-confirm-error]"))
    assert page.locator(SAID).text_content() == ""
    accept.click()
    check_line(page, ERROR, WORDS[409])


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("status", [503, 409])
def test_a_classic_pages_dialog_draws_the_notice_as_a_converted_pages(
    page, component_origin, status, scheme
):
    """The same refusal in a dialog on a classic page (Hosted files' table
    on admin-base.html, since the page converted, #3072) and a converted one
    (Pages and emails): the same colours, line, corners, room, type and
    icon."""
    looks = []
    for path, name in ((FILES, "Delete parish-map"), (CATALOG, "Delete Last call")):
        open_page(page, component_origin, path, width=1366, scheme=scheme)
        styled(page)
        answer_posts(page, [status])
        ask(page, name).click()
        check_line(page, LEVELS[status], WORDS[status])
        looks.append(read(page, ERROR_LINE)["look"])
        page.unroute("**/*")
    assert looks[0] == looks[1]


SIGNED_OUT = {
    "accept": (ACCEPT_REFUSED + "signed_out", "accept-refused", ERROR),
    "held": (HELD_SIGNED_OUT, "restore-refused", FOCUSED_ERROR),
    "restore": (RESTORE_SIGNED_OUT, "restore-refused", FOCUSED_ERROR),
}


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("width", [320, 1366])
@pytest.mark.parametrize("region", sorted(SIGNED_OUT))
def test_a_signed_out_refusal_in_a_region_has_the_error_icon(
    page, component_origin, axe_source, region, width, scheme
):
    """A step refused because the sign-in ended: the error notice with the
    error icon beside its words, and the way to sign in again."""
    path, hook, level = SIGNED_OUT[region]
    open_page(page, component_origin, path, width=width, scheme=scheme)
    styled(page)
    selector = f'main [data-{hook}="signed_out"]'
    assert drawn(page, selector) == level
    notice = page.locator(selector)
    assert "Your sign-in has ended" in notice.inner_text()
    visible(notice.get_by_role("link", name="Sign in again"))
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert axe_violations(page, axe_source) == []


@pytest.mark.parametrize("width", [320, 1366])
def test_a_signed_out_refusal_in_a_dialog_is_one_notice(
    page, component_origin, axe_source, width
):
    """The dialog's line is the notice, with one icon; only its sentence is
    the alert, not the region around it."""
    page.set_viewport_size({"width": width, "height": 900})
    health_routed(page, component_origin, {"preview": (403, BACKUP_SIGNED_OUT)})
    page.goto(component_origin + BACKUP_PAGE + "#health-backups")
    styled(page)
    page.locator("#backup-now").get_by_role(
        "button", name="Take a backup now", exact=True
    ).click()
    line = page.locator(ERROR_LINE)
    visible(line)
    assert drawn(page, ERROR_LINE) == ("danger", None, "i-error")
    assert line.locator(".notice").count() == 0
    assert line.locator("svg").count() == 1
    alert = line.locator('p[role="alert"][data-backup-refused="signed_out"]')
    assert alert.count() == 1 and "Nothing was requested." in alert.inner_text()
    visible(alert.get_by_role("link", name="Sign in again"))
    eventually(page, "document.querySelector('dialog[open]').matches(':modal')")
    assert axe_violations(page, axe_source) == []


# The refusals on the pages #3360 touched, by where the refusal is shown.
SAID_ONCE = [
    ("test-access", 503),
    ("test-access", 409),
    ("load-again", 503),
    ("dialog", 503),
    ("dialog", 409),
    ("family-test", 503),
    ("family-test", 409),
]


@pytest.mark.parametrize(("where", "status"), SAID_ONCE)
def test_each_refusal_is_said_once(page, component_origin, where, status):
    """Each refusal's words are in exactly one live region that changed,
    counting alerts too: a control's in-place refusal (Integration settings'
    Test access, setup's Load again), a dialog's (Delete in Pages and
    emails) and the Family test's refused Add, whose status line says the
    reason, so its notice has no role at either level and the page's live
    region says nothing (UI-R-025, #3360). Before, a warning was said twice
    beside a control and in a dialog, and the refused Add two or three
    times."""
    from playwright.sync_api import expect  # imported late: collection needs no browser

    if where == "family-test":
        results, _field, shown = search_one(page, component_origin, FAMILY_TEST, 2)
        # The search's own count is said before the snapshot.
        expect(
            page.locator(".find-family-pick [data-find-family-status]")
        ).not_to_be_empty()
        refuse(page, component_origin, FAMILY_TEST, [status])
        press = results.get_by_role("button", name=ADD_SECOND)
    elif where == "dialog":
        open_page(page, component_origin, CATALOG, width=1366)
        answer_posts(page, [status])
        press = ask(page, "Delete Last call")
        shown = page.locator(ERROR_LINE)
    else:
        path, name = {
            "test-access": (INTEGRATION, "Test access"),
            "load-again": (LOAD_AGAIN, "Load again"),
        }[where]
        # The setup page's times are the fixture clock's, as in
        # test_refusal_levels_in_place.py.
        page.clock.install(time=NOW)
        open_page(page, component_origin, path, width=1366)
        refuse(page, component_origin, path, [status])
        press = page.get_by_role("button", name=name, exact=True)
        shown = page.locator(f"main {NOTE}")
    page.evaluate(SNAPSHOT_LIVE)
    press.click()
    expect(shown).to_contain_text(WORDS[status])
    # Past ui-v1.js's short announcement delay and the status line's.
    page.wait_for_timeout(300)
    said = page.evaluate(SAID_SINCE)
    assert len(said) == 1 and WORDS[status] in said[0], said
    if where == "family-test":
        note = page.locator(f"#family-test-chosen {NOTE}")
        expect(note).to_contain_text(WORDS[status])
        assert note.get_attribute("role") is None
