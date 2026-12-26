"""Readable Admin mail tables in a real browser (#931).

Sent mail names each Family beside its DUID, and Family email history
has fewer, wider columns. At phone width a table scrolls inside its own
region and the page never scrolls sideways; at desktop width no date or
time cell wraps. Layout is the same in every engine, so Chromium suffices.
"""

import pytest

from .delivery_components import MORGAN_TIMELINE
from .send_history_components import PAGE as HISTORY
from .waits import eventually

pytestmark = pytest.mark.parametrize("browser_engine", ["chromium"], indirect=True)

OUTGOING = "/deliveries-names"
# Refused addresses, with its Family name and recording email (#935).
REFUSALS = "/delivery-refusals"

# Every time cell of the table, and whether any spans more than one line.
# A single-line inline element has exactly one client rect; a wrapped one has
# one per line, so this needs no assumption about the line height.
WRAPPED_TIMES = """table => [...table.querySelectorAll('tbody time')]
    .filter(node => node.getClientRects().length !== 1)
    .map(node => node.textContent)"""


def open_at(page, origin, path, width):
    """Load ``path`` at ``width`` and return its one data table."""
    page.set_viewport_size({"width": width, "height": 900})
    page.goto(origin + path)
    # The local-time script has rewritten every time before measuring.
    eventually(
        page,
        "[...document.querySelectorAll('time[data-local-instant]')]"
        ".every(node => node.textContent !== node.getAttribute('datetime'))",
    )
    return page.locator("table.data-table")


def assert_accessible(page, axe_source):
    """The page passes the same axe rules as the other Admin pages."""
    page.evaluate(axe_source)
    assert (
        page.evaluate("""async () => (await axe.run(document, {
        runOnly: {type: 'tag', values: ['wcag2a','wcag2aa','wcag21aa','wcag22aa']}
    })).violations.map(({id,impact}) => ({id,impact}))""")
        == []
    )


@pytest.mark.parametrize("path", [OUTGOING, HISTORY, REFUSALS])
def test_a_phone_scrolls_the_table_not_the_page(
    page, component_origin, axe_source, path
):
    """At 320 px the page fits the screen; any extra width is the table's."""
    table = open_at(page, component_origin, path, 320)
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    region = page.locator(".table-scroll")
    assert region.evaluate("node => node.scrollWidth > node.clientWidth")
    # Even squeezed, no date or time breaks across lines.
    assert table.evaluate(WRAPPED_TIMES) == []
    assert_accessible(page, axe_source)


@pytest.mark.parametrize("path", [OUTGOING, HISTORY, REFUSALS])
def test_a_desktop_never_wraps_dates(page, component_origin, axe_source, path):
    """At 1280 px the table fits beside the Admin menu without scrolling, and
    every date and time cell reads on one line."""
    table = open_at(page, component_origin, path, 1280)
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert page.locator(".table-scroll").evaluate(
        "node => node.scrollWidth <= node.clientWidth"
    )
    assert table.locator("tbody time").count() >= (1 if path == REFUSALS else 3)
    assert table.evaluate(WRAPPED_TIMES) == []
    # Cells wrap only between words: no heading breaks inside a word, so
    # each heading word is no wider than its cell.
    assert (
        table.evaluate("""table => [...table.querySelectorAll('thead th')]
            .filter(th => th.scrollWidth > th.clientWidth)
            .map(th => th.textContent.trim())""")
        == []
    )
    assert_accessible(page, axe_source)


def test_sent_mail_names_each_recipient(page, component_origin):
    """When leads (#932's order) and opens the email; Recipient names the
    Family, its DUID in the next column, or the Administrator by Users-page
    Name, else address, and lists everything sent to them (#1562). When is
    one time, as in a log; Mode and Provider attempts are gone."""
    table = open_at(page, component_origin, OUTGOING, 1280)
    headings = table.locator("thead th")
    assert [text.split("\n")[0].strip() for text in headings.all_inner_texts()] == [
        "When",
        "Recipient",
        "Family DUID",
        "Purpose",
        "Delivery",
    ]
    # When is the default sort, newest first, so its heading reverses it.
    # The headings are POST forms: the filters are private state (#1562).
    assert headings.nth(0).get_attribute("aria-sort") == "descending"
    for column, sort in ((0, "changed"), (1, "name"), (2, "duid")):
        field = headings.nth(column).locator("form input[name=sort]")
        assert field.get_attribute("value") == sort
    rows = table.locator("tbody tr")
    assert [rows.nth(i).locator("td").first.inner_text() for i in range(4)] == [
        "Castellanos, Maximiliana and Bartholomew",
        "Not in ParishSoft",
        "Morgan Administrator",
        "pat@example.org",
    ]
    assert [rows.nth(i).locator("td").nth(1).inner_text() for i in range(4)] == [
        "12345",
        "4021",
        "—",
        "—",
    ]
    assert [rows.nth(i).locator("td").nth(2).inner_text() for i in range(4)] == [
        "Initial invitation",
        "Initial invitation",
        "Daily Administrator report",
        "Security notice",
    ]
    # When: the one time of the email's current state, on one line, heading
    # the row and opening that email's page.
    when = rows.nth(0).locator("th")
    assert when.locator("time").count() == 1
    assert when.evaluate("node => node.getClientRects().length") == 1
    assert when.locator("a").get_attribute("href").startswith("/admin/mail/sent/")
    assert "Changed" not in table.inner_text()

    # Recipient lists everything sent to that recipient, in the same mode:
    # a link-styled button posting it, never a link (#1562). A current
    # user's name is the exception: it links that user's Timeline (#1885).
    def posted(row, name):
        """The recipient and mode a row's Recipient button posts."""
        form = (
            rows.nth(row)
            .locator("form")
            .filter(has=page.get_by_role("button", name=name))
        )
        assert form.get_attribute("method") == "post"
        return [
            form.locator(f"input[name={field}]").get_attribute("value")
            for field in ("recipient", "mode")
        ]

    assert posted(0, "Castellanos, Maximiliana and Bartholomew") == [
        "12345",
        "production",
    ]
    assert rows.nth(2).get_by_role("button").count() == 0
    link = rows.nth(2).get_by_role("link", name="Morgan Administrator")
    assert link.get_attribute("href") == MORGAN_TIMELINE
    assert table.locator("a[href*=recipient]").count() == 0
    # A Family the latest data no longer has shows the shared badge (#1216),
    # boxed so it does not read as a name.
    gone = rows.nth(1).locator('td .status-badge[data-source-status="missing"]')
    assert gone.inner_text() == "Not in ParishSoft"
    assert gone.evaluate("node => getComputedStyle(node).borderTopStyle") == "solid"


def test_family_email_history_puts_the_dates_first(page, component_origin):
    """When leads; mode and progress are muted lines under the email."""
    table = open_at(page, component_origin, HISTORY, 1280)
    assert table.locator("thead th").count() == 7
    # Seven columns fit beside the Admin menu at laptop width.
    assert page.locator(".table-scroll").evaluate(
        "node => node.scrollWidth <= node.clientWidth"
    )
    first = table.locator("tbody tr").first
    when = first.locator("td").first
    assert when.locator("dt").all_inner_texts()[:2] == ["Scheduled", "First email"]
    assert when.locator("time").count() == 2  # the reminder has no result yet
    detail = first.locator("th .cell-detail").first
    assert detail.inner_text() == "Production"
    # The muted line is lighter than the name above it.
    assert detail.evaluate("node => getComputedStyle(node).color") != first.locator(
        "th"
    ).evaluate("node => getComputedStyle(node).color")


def test_attempt_history_is_one_table_of_short_rows(page, component_origin):
    """An email's own page lists its attempt history as one table, one row
    per recorded change (#934), not one panel each: When leads, as in a log,
    newest first, and every row stays one line at laptop width."""
    table = open_at(page, component_origin, "/delivery-attempts", 1280)
    history = page.locator("#delivery-history")
    # The Admin evidence above keeps its panels; no attempt is one.
    assert history.locator("section.panel", has_text="Acceptance unknown").count() == 0
    assert table.count() == 1
    # Captioned for screen readers (the heading names it on screen), with
    # When heading each row, as in the other data tables.
    caption = table.locator("caption")
    assert caption.inner_text() == "Attempt history"
    assert "visually-hidden" in (caption.get_attribute("class") or "").split()
    assert table.locator('tbody th[scope="row"] time').count() == 4
    assert [text.strip() for text in table.locator("thead th").all_inner_texts()] == [
        "When",
        "Attempt",
        "What happened",
        "State",
    ]
    rows = table.locator("tbody tr")
    assert rows.count() == 4
    assert [row.locator("td").nth(0).inner_text() for row in rows.all()] == [
        "2",
        "2",
        "1",
        "1",
    ]
    assert rows.first.locator("td").nth(1).inner_text() == "Acceptance unknown"
    times = table.locator("tbody time").evaluate_all(
        "nodes => nodes.map(node => node.getAttribute('datetime'))"
    )
    assert times == sorted(times, reverse=True)
    # Short rows: every cell reads on one line.
    assert (
        table.evaluate("""table => [...table.querySelectorAll('tbody th, tbody td')]
            .filter(cell => cell.getClientRects().length !== 1
                || cell.getBoundingClientRect().height > 2.2 * parseFloat(
                    getComputedStyle(cell).lineHeight))
            .map(cell => cell.textContent)""")
        == []
    )
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")


def test_emails_that_failed_before_they_were_sent_are_tried_again_at_once(
    page, component_origin
):
    """Select all matching, one note, Try again now: the bar is one row that
    never moves, the review is counted, and the result, in place, says how many
    were left out and why (#3916)."""
    from .test_outgoing_mail import BAR, SEND, answer_posts, hint, open_bulk, rows
    from .waits import visible

    page.set_viewport_size({"width": 1366, "height": 800})
    sent = answer_posts(
        page,
        component_origin,
        [
            ("/deliveries-bulk-stuck-review", 200),
            ("/deliveries-bulk-stuck-result", 200),
        ],
    )
    failures = open_bulk(page, component_origin, "-stuck")
    again = page.get_by_role("button", name="Try again now")
    before = page.evaluate(BAR)
    assert len({top for _left, top in before}) == 1
    first = rows(page).nth(0)
    top = first.bounding_box()["y"]
    # A row with a box needs no "Open it to see what to do".
    assert page.get_by_text("Open it to see").count() == 0
    first.check()
    assert again.is_enabled() and page.get_by_role("button", name=SEND).is_disabled()
    assert hint(page).startswith("Only Try again now is for the selected emails")
    # The reason line's two lines were reserved, so no row moved (UI-R-011).
    assert first.bounding_box()["y"] == top
    page.get_by_role("button", name="Select all 34 matching").click()
    assert again.is_enabled() and page.evaluate(BAR) == before
    assert first.bounding_box()["y"] == top
    again.click()
    dialog = page.get_by_role("dialog", name="Try 34 emails again now?")
    visible(dialog.get_by_text("so nobody gets a second copy"))
    accept = dialog.get_by_role("button", name="Try 34 emails again")
    assert accept.is_disabled()
    dialog.get_by_label("Evidence or reason, recorded on every email").fill("Repaired.")
    accept.click()
    # The page has no result line until the answer is drawn.
    visible(page.locator("#delivery-bulk-notice li").last)
    eventually(
        page,
        "document.getElementById('delivery-bulk-outcome').textContent"
        ".startsWith('Trying 31 emails again. 3 skipped. Applied at')",
    )
    assert sent[0]["kind"] == ["retry_unsent"] and sent[0]["scope"] == ["matching"]
    assert sent[1]["preview"] == ["signed-stuck"] and sent[1]["note"] == ["Repaired."]
    assert page.locator("#delivery-bulk-notice li").all_inner_texts() == [
        "2: The Family has already responded, so it is not sent again.",
        "1: It changed since the review, for example because somebody else already "
        "handled it.",
    ]
    # The two left have no box, so their rows say to open them.
    assert page.get_by_text("Open it to see what to do").count() == 2
    assert page.evaluate("window.notReloaded") is True
    assert not failures
