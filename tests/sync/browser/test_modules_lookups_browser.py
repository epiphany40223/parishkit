"""Check now in a browser, and its states under axe (#2217), against the
made-up calendars module (``fake_module.planned``). No service is asked: the
test ends each lookup itself.

Sync UI spec, "Collection table"; UI-R-010 to UI-R-013, UI-A-002, UI-A-004.
"""

import re

import pytest
from playwright.sync_api import expect

from parishkit.sync.modules import lookups, names, references
from parishkit.sync.modules.lookups import Answer
from parishkit.sync.modules.names import Found
from parishkit.sync.secrets import slots

from ..fake_module.planned import PATHS
from ..test_modules_hooks import add
from ..test_modules_lookups import CHECKING, HALL, MODULE, PAGE, ROOM, connect
from .conftest import ENGINES, STILL, axe_violations, description, visit
from .test_modules_browser import SCHEMES, WIDTHS

pytestmark = pytest.mark.parametrize("browser_engine", ENGINES, indirect=True)

BUTTON = "#ct-check-now-calendars"
LINE = "#ct-check-status-calendars"
OUTCOME = f"{LINE}-outcome"
NOTICE = "#ct-broken-calendars"
POLLED = "#ct-checking-calendars"


@pytest.fixture(autouse=True)
def planned(settings):
    """Install the planned modules, with no lookup remembered."""
    settings.SYNC_MODULES = PATHS
    lookups.reset()
    yield
    lookups.reset()


@pytest.fixture
def begun(monkeypatch):
    """Each lookup begun, never run by itself. The module has a credential
    and two calendars, which no one has looked up."""
    found = []
    monkeypatch.setattr(lookups, "begin", lambda *args: found.append(args))
    monkeypatch.setattr(lookups, "_threads", 0)
    monkeypatch.setattr(lookups, "THREADS", 99)  # none of them ever ends
    connect()
    for use in (ROOM, HALL):
        add(MODULE, "calendars", calendar=use.id)
    return found


def answered(lookup, answer):
    """End ``lookup`` with what the service said."""
    names.saw(
        "calendar",
        answer.found,
        asked=names.timezone.now(),
        complete=False,
        gone=answer.gone,
        unsure=answer.unsure,
    )
    with lookups._lock:
        lookup.unsure = bool(answer.unsure)
        lookups.settle(lookup, lookups.DONE, lookups.said(lookup, answer))


def failed(lookup, words):
    """End ``lookup`` with why it came to nothing."""
    with lookups._lock:
        lookups.settle(lookup, lookups.FAILED, words)


def read_now(page):
    """Let the page read how the check stands now, in place of after its wait.
    Its clock must be installed (``page.clock``). The waits themselves are in
    test_polling_browser.py."""
    page.clock.run_for(3000)


def tops(page):
    """Where the button, the toolbar's line and the table are."""
    page.evaluate(STILL)
    return page.evaluate(
        """(ids) => ids.map((each) => window.scrollY +
            document.querySelector(each).getBoundingClientRect().top)""",
        [BUTTON, "#ct-nav-status-calendars", "#ct-frame-calendars"],
    )


def rows(page):
    """The calendars the table lists."""
    return page.locator("#ct-calendars th.ct-name a")


def test_check_now_says_what_google_said_in_place(page, app, begun):
    """The line says that the check runs, then what came of it; the notice,
    the counts and the names follow, in the view that the page shows."""
    visit(page, app.url(f"{PAGE}?q=example"))
    expect(page.locator(NOTICE)).to_contain_text("haven't been checked yet")
    page.locator(BUTTON).click()
    expect(page.locator(OUTCOME)).to_have_text(CHECKING)
    expect(page.locator(BUTTON)).to_be_focused()
    expect(page.locator(f"{LINE} .spinner")).to_be_visible()
    ((lookup, ids, _),) = begun
    assert ids == {ROOM.id, HALL.id}
    answered(lookup, Answer({ROOM.id: Found("Room 1")}, gone={HALL.id}))
    expect(page.locator(OUTCOME)).to_have_text("Checked with Google Calendar.")
    expect(page.locator(NOTICE)).to_contain_text("1 calendar can no longer be found.")
    expect(page.locator("#ct-count-broken-calendars")).to_have_text("1")
    expect(page.locator(POLLED)).to_have_count(0)
    # It searches by name now, as the page asks: Room 1 has no "example".
    expect(page).to_have_url(app.url(f"{PAGE}?q=example"))
    page.locator("#ct-search-calendars").fill("")
    expect(rows(page).filter(has_text="Room 1")).to_have_count(1)


def test_a_failed_check_says_why_and_lets_the_person_try_again(page, app, begun):
    """And changes nothing."""
    visit(page, app.url(PAGE))
    page.locator(BUTTON).click()
    expect(page.locator(OUTCOME)).to_have_text(CHECKING)
    failed(begun[0][0], "Google refused it.")
    expect(page.locator(OUTCOME)).to_have_text("Google refused it.")
    expect(page.locator(f"{LINE} .spinner")).to_have_count(0)
    expect(page.locator(POLLED)).to_have_count(0)
    expect(page.locator(NOTICE)).to_contain_text("haven't been checked yet")
    page.locator(BUTTON).click()
    expect(page.locator(OUTCOME)).to_contain_text("was asked a moment ago.")
    assert len(begun) == 1


def test_a_check_without_a_clear_answer_warns(page, app, begun):
    """In the warning's tone; it is over, and the notice no longer says
    that nobody checked."""
    visit(page, app.url(PAGE))
    page.locator(BUTTON).click()
    expect(page.locator(OUTCOME)).to_have_text(CHECKING)
    answered(begun[0][0], Answer({HALL.id: Found("Hall")}, unsure={ROOM.id}))
    expect(page.locator(OUTCOME)).to_have_text(
        "Google Calendar gave no clear answer about 1 calendar."
    )
    expect(page.locator(LINE)).to_have_class(re.compile(r"\bstatus-warn\b"))
    expect(page.locator(POLLED)).to_have_count(0)
    expect(page.locator(NOTICE)).to_contain_text(
        "Sync couldn't tell whether 1 calendar still exists."
    )
    expect(page.locator(f"{NOTICE} time")).to_be_visible()


@pytest.mark.parametrize("pressed", ["calendars", "halls"])
def test_every_table_shows_what_a_check_found(page, app, begun, settings, pressed):
    """A check asks about all that the module uses, so each table of it that
    the page has reads itself again, not only the one where it was pressed."""
    settings.SYNC_MODULES = ["sync.fake_module.planned.TWO_TABLES"]
    add(MODULE, "halls", calendar=HALL.id)
    visit(page, app.url(PAGE))
    page.locator(f"#ct-check-now-{pressed}").click()
    line = page.locator(f"#ct-check-status-{pressed}-outcome")
    expect(line).to_have_text(CHECKING)
    answered(begun[0][0], Answer({ROOM.id: Found("Room 1")}, gone={HALL.id}))
    expect(line).to_have_text("Checked with Google Calendar.")
    for table in ("calendars", "halls"):
        expect(page.locator(f"#ct-broken-{table}")).to_contain_text(
            "1 calendar can no longer be found."
        )
        expect(page.locator(f"#ct-count-broken-{table}")).to_have_text("1")


def test_a_page_opened_during_a_check_follows_it(page, app, begun):
    """Also one whose check this process doesn't know any more, as after a
    restart."""
    lookup = lookups.start(MODULE, "calendar", [ROOM.id], lambda: "credential")
    visit(page, app.url(PAGE))
    expect(page.locator(OUTCOME)).to_have_text(CHECKING)
    assert lookup.state == lookups.RUNNING
    lookups.reset()
    expect(page.locator(OUTCOME)).to_have_text(lookups.INTERRUPTED)


def test_the_page_can_be_used_while_a_check_runs(page, app, begun):
    """A check holds nothing: a change saves, and the line goes on."""
    visit(page, app.url(PAGE))
    page.locator(BUTTON).click()
    expect(page.locator(OUTCOME)).to_have_text(CHECKING)
    page.locator("#ct-search-calendars").fill("hall")
    expect(rows(page)).to_have_count(1)
    page.get_by_role("checkbox", name=re.compile("^Select hall|^Select Cal")).check()
    page.locator("#ct-delete-calendars").click()
    page.locator("#ct-dialog-go-calendars").click()
    expect(page.locator("#ct-status-calendars")).to_contain_text("Deleted")
    expect(page.locator(OUTCOME)).to_have_text(CHECKING)
    answered(begun[0][0], Answer({ROOM.id: Found("Room 1")}))
    expect(page.locator(OUTCOME)).to_have_text("Checked with Google Calendar.")


def test_without_a_credential_it_says_where_to_choose_one(page, app, begun):
    """Unavailable, its reason its description (UI-R-013)."""
    slots.unbind(MODULE, "google", actor="admin@example.org")
    visit(page, app.url(PAGE))
    assert description(page, BUTTON) == [
        "Choose the Google Workspace credential first."
    ]
    page.locator(BUTTON).click(force=True)
    expect(page.locator(BUTTON)).to_have_attribute("aria-disabled", "true")
    page.get_by_role("link", name="Google Workspace credential").click()
    expect(page).to_have_url(re.compile(r"/credentials/\?"))
    assert begun == []


# The longest words of each tone the line can be given.
LONGEST = [
    "Google doesn't let this credential read calendars. Grant it the two "
    "read-only calendar scopes.",
    "The Google Calendar API is off in this credential's Google Cloud project. "
    "Turn it on there.",
]


@pytest.mark.parametrize("width", [*WIDTHS, 1000, 700, 420])
def test_no_state_moves_the_table(browser_engine, app, begun, width):
    """From the page's first drawing to the longest words (UI-R-011). On a
    phone only the usual ones have room, so that no gap stands above the
    table all the time (Sync UI spec, "Exceptions")."""
    phone = width < 600
    context = browser_engine.new_context(
        viewport={"width": width, "height": 900}, reduced_motion="reduce"
    )
    app.sign_in(context)
    page = context.new_page()
    try:
        page.clock.install()
        visit(page, app.url(PAGE))
        before = tops(page)
        # The button that isn't shown keeps its place, but no line on a phone.
        hidden = page.locator(f"{NOTICE} .notice-action.ct-held")
        expect(hidden).to_have_count(1)
        assert (hidden.bounding_box() is None) == phone
        page.locator(BUTTON).click()
        expect(page.locator(OUTCOME)).to_have_text(CHECKING)
        assert tops(page) == pytest.approx(before, abs=0.5)
        for words in LONGEST:
            failed(begun[-1][0], words)
            read_now(page)
            expect(page.locator(OUTCOME)).to_have_text(words)
            if not phone:
                assert tops(page) == pytest.approx(before, abs=0.5), words
            lookups.reset()
            page.locator(BUTTON).click()
            expect(page.locator(OUTCOME)).to_have_text(CHECKING)
            assert tops(page) == pytest.approx(before, abs=0.5)
        both = {ROOM.id: Found("Room 1"), HALL.id: Found("Hall")}
        answered(begun[-1][0], Answer(both))
        read_now(page)
        expect(page.locator(OUTCOME)).to_have_text("Checked with Google Calendar.")
        expect(page.locator(NOTICE)).to_contain_text("No calendar is missing.")
        if not phone:
            assert tops(page) == pytest.approx(before, abs=0.5)
        before = tops(page)  # a phone's notice is a line shorter now
        lookups.reset()
        page.locator(BUTTON).click()
        expect(page.locator(OUTCOME)).to_have_text(CHECKING)
        answered(begun[-1][0], Answer({}, unsure={ROOM.id}))
        read_now(page)
        expect(page.locator(OUTCOME)).to_contain_text("no clear answer")
        assert tops(page) == pytest.approx(before, abs=0.5)
    finally:
        context.close()


STATES = ["unset", "unchecked", "running", "failed", "done", "unsure"]


@pytest.mark.parametrize("scheme", SCHEMES)
@pytest.mark.parametrize("width", WIDTHS)
@pytest.mark.parametrize("state", STATES)
def test_check_states_have_no_axe_violations(
    browser_engine, app, axe_source, begun, state, width, scheme
):
    """Each state, at each width, in each scheme: no page scrolls sideways
    and every new control is a full-size target (UI-A-004)."""
    if state == "unset":
        slots.unbind(MODULE, "google", actor="admin@example.org")
    context = browser_engine.new_context(
        viewport={"width": width, "height": 900},
        color_scheme=scheme,
        reduced_motion="reduce",
    )
    app.sign_in(context)
    page = context.new_page()
    try:
        visit(page, app.url(PAGE))
        if state not in ("unset", "unchecked"):
            page.locator(BUTTON).click()
            expect(page.locator(OUTCOME)).to_have_text(CHECKING)
        if state == "failed":
            failed(begun[0][0], LONGEST[0])
            expect(page.locator(OUTCOME)).to_have_text(LONGEST[0])
        if state == "done":
            found = {ROOM.id: Found("Room 1"), HALL.id: Found("Hall")}
            answered(begun[0][0], Answer(found))
            expect(page.locator(NOTICE)).to_contain_text("No calendar is missing.")
            assert references.name(ROOM) == "Room 1"
        if state == "unsure":
            answered(begun[0][0], Answer({}, unsure={ROOM.id, HALL.id}))
            expect(page.locator(NOTICE)).to_contain_text("couldn't tell")
        assert page.evaluate(
            "document.documentElement.scrollWidth <= window.innerWidth"
        )
        small = page.evaluate(
            """() => Array.from(document.querySelectorAll(".ct-check-bar .btn"))
              .map((el) => el.getBoundingClientRect())
              .filter((box) => box.width < 24 || box.height < 24).length"""
        )
        assert small == 0
        assert axe_violations(page, axe_source) == []
    finally:
        context.close()
