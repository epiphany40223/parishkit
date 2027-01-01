"""The Mail pages on the converted base (A5m of #2420).

Pause and resume mail, the Mail queue (with Stop this send and Send to the
rest), Family email history, Family portal availability and Families on the
form now (#2766), Sent mail (with its bulk bar), Mail message, Refused
addresses, Refused address and Held emails (#2770), and Report emails, a
report send's saved copy and its saved request, New and Edit report
email, and the saved daily and weekly report pages from before the report
emails (#2771), stand on admin-page.html in the family look. Each state
here loads no ui-v1.css, fits 1366 and 320 px with no sideways page scroll (UI-R-030),
passes axe in light and dark (UI-A-002), and keeps the heading the base
draws. Their behaviour (previews,
Confirm, Stop this send and Send to the rest in place, polls and re-reads,
filters, bulk actions, answers, clearance and held-email decisions) is in
their own browser tests (test_send_progress.py, test_delivery_pause.py,
test_auto_refresh.py, test_sent_mail_filters.py, test_outgoing_mail.py,
test_delivery_outcome.py, test_refused_addresses.py, test_held_emails.py,
test_report_emails_page.py, test_report_email_preview.py,
test_report_email_test.py, test_report_email_copy.py,
test_report_email_editor.py, test_daily_digest.py, test_weekly_digest.py)
and the database tests, unchanged. A saved copy's email as it was sent stays light in
either scheme, as a recipient reads it.
"""

import pytest

from .delivery_components import BULK_ACTION, CLEARED
from .held_emails_components import PAGE as HELD
from .held_emails_components import PREVIEW as HELD_PREVIEW
from .held_emails_components import SIGNED_OUT as HELD_REFUSED
from .report_email_copy_components import ITEM as COPY_ITEM
from .report_email_copy_components import PAGE as COPY
from .report_email_copy_components import STAFF as COPY_STAFF
from .report_email_editor_components import (
    EDIT,
    EDIT_SKIPPED,
    NEW,
    NEW_DAILY,
    WEEKLY,
    review_answer,
)
from .report_emails_components import PAGE as REPORTS
from .report_emails_components import STAFF as REPORTS_STAFF
from .send_history_components import PAGE as HISTORY
from .send_progress_components import (
    FINISHED,
    PAGE,
    REST_PAGE,
    REST_PREVIEW,
    STOP_PAGE,
    STOP_PREVIEW,
    TESTING,
)
from .test_admin_notices import open_page
from .test_components import axe_violations
from .test_report_email_editor import BROKEN_WORDS, open_review

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)

DIGEST = "Daily campaign digest — November 2, 2026"
# Each page state and its heading.
PAGES = {
    "/delivery-pause": "Pause and resume mail",
    "/delivery-resume-check": "Pause and resume mail",
    "/delivery-resolve-stuck": "Pause and resume mail",
    "/delivery-testing-resume": "Pause and resume mail",
    PAGE: "Mail queue",
    FINISHED: "Mail queue",
    TESTING: "Mail queue",
    STOP_PAGE: "Mail queue",
    STOP_PREVIEW: "Mail queue",
    REST_PAGE: "Mail queue",
    REST_PREVIEW: "Mail queue",
    HISTORY: "Family email history",
    "/family-portal": "Family portal availability",
    "/presence": "Families on the form now",
    "/deliveries-names": "Sent mail",
    "/deliveries-holds": "Sent mail",
    BULK_ACTION: "Sent mail",
    BULK_ACTION + "-result": "Sent mail",
    "/delivery": "Initial invitation to Castellanos, Maximiliana",
    "/delivery-failed": "Initial invitation to Castellanos, Maximiliana",
    "/delivery-failed-leaving": "Report email",
    "/delivery-unknown-leaving": "Report email",
    "/delivery-waiting-leaving": "Report email",
    "/delivery-cancelled-leaving": "Report email",
    "/delivery-unknown-paused": "Initial invitation to Castellanos, Maximiliana",
    "/delivery-note-only": "Initial invitation to Castellanos, Maximiliana",
    "/delivery-bounce-unavailable": "Initial invitation to Castellanos, Maximiliana",
    "/delivery-cancelled": "Initial invitation to Castellanos, Maximiliana",
    "/delivery-cancelled-missing": "Reminder to Castellanos, Maximiliana",
    "/delivery-cancelled-overtaken": "Reminder to Castellanos, Maximiliana",
    "/delivery-sending": "Initial invitation to Castellanos, Maximiliana",
    "/delivery-awaiting": "Initial invitation to Castellanos, Maximiliana",
    "/delivery-updating": "Initial invitation to Castellanos, Maximiliana",
    "/deliveries-stuck": "Sent mail",
    "/deliveries-waits": "Sent mail",
    "/delivery-delivered-refused": "Initial invitation to Castellanos, Maximiliana",
    "/delivery-bounced-all": "Initial invitation to Castellanos, Maximiliana",
    "/delivery-bounced-reminder": "Initial invitation to Castellanos, Maximiliana",
    "/delivery-in-doubt": "Initial invitation to Castellanos, Maximiliana",
    "/delivery-refusals": "Refused addresses",
    "/delivery-refusal": "Refused address",
    "/delivery-refusal-nobody": "Refused address",
    "/delivery-refusal-busy": "Refused address",
    "/delivery-refusal-long": "Refused address",
    CLEARED: "Refused address",
    HELD: "Held emails",
    HELD_PREVIEW: "Held emails",
    HELD_REFUSED: "Held emails",
    REPORTS: "Report emails",
    REPORTS_STAFF: "Report emails",
    COPY: "Daily report — October 8, 2054",
    COPY_STAFF: "Daily report — October 8, 2054",
    COPY_ITEM: "Saved request",
    NEW: "New report email",
    NEW_DAILY: "New report email",
    EDIT: "Weekly report",
    EDIT_SKIPPED: "Daily report",
    "/daily-digest": DIGEST,
    "/daily-digest-unknown": DIGEST,
    "/daily-digest-comparison": DIGEST,
    "/daily-digest-funnel": DIGEST,
    "/weekly-digest": "Weekly report",
    "/weekly-digest-testing": "Weekly report",
    "/weekly-detail": "Weekly report item",
}
# Edit report email's content editor asks for the generated plain text,
# which this offline server does not answer (test_content_editor.py tests
# it); that refused request is the page's only expected problem.
PLAIN_TEXT = "/admin/content/plain-text"

# The page's own layout: whether ui-v1.css is loaded, whether the page
# scrolls sideways, every element whose right edge passes the page column's
# (outside a table's own scroll region and a saved copy's email, which
# scrolls in its own box; a chart's drawing is clipped to its svg, which
# is checked), what follows the page header, and each family
# notice whose icon is not beside its text.
LAYOUT = """() => {
  const column = document.querySelector('main .page').getBoundingClientRect();
  const past = [...document.querySelectorAll('main .page *')]
    .filter((el) => el.checkVisibility())
    .filter((el) => !el.closest('.table-scroll, .visually-hidden')
      && !el.parentElement.closest('.report-email-copy'))
    .filter((el) => !(el.closest('svg') && el.tagName.toLowerCase() !== 'svg'))
    .filter((el) => el.getBoundingClientRect().right > column.right + 0.5)
    .map((el) => el.tagName + '.' + el.className);
  const header = document.querySelector('main .page-header');
  const apart = [...document.querySelectorAll('.mail-page .notice')]
    .filter((n) => n.checkVisibility() && n.querySelector(':scope > .icon'))
    .filter((n) => {
      const icon = n.querySelector(':scope > .icon').getBoundingClientRect();
      const body = n.querySelector(':scope > .notice-body').getBoundingClientRect();
      return !(icon.right <= body.left && icon.top < body.bottom);
    })
    .map((n) => n.textContent.trim().slice(0, 30));
  return {
    classic: [...document.styleSheets]
      .some((s) => (s.href || '').includes('ui-v1.css')),
    sideways: document.documentElement.scrollWidth > window.innerWidth,
    past: past.slice(0, 5),
    heading: header.querySelector('h1').textContent.trim(),
    apart,
  };
}"""


# A saved copy holds the email as it was sent, whose inline styles the
# page's style policy drops (#1946): each refusal is a console error there,
# by design; every engine's words for it name style-src. Each refusal is
# also recorded from the start of the page's load, with whether its element
# is inside the email, so a refusal anywhere else still fails.
EMAIL_STYLES = "style-src"
EMAIL_PAGES = {COPY, COPY_STAFF}
RECORD_REFUSALS = """
window.pkRefusals = [];
document.addEventListener('securitypolicyviolation', (event) => {
  const target = event.target;
  window.pkRefusals.push({
    directive: event.violatedDirective,
    email: target instanceof Element && target.closest('.report-email-copy') !== null,
  });
}, true);
"""


def check_refusals(page, path, problems):
    """Every refusal of the page's style policy is of an inline style inside
    a saved copy's email, which only the saved copy has; the console errors
    they print are dropped there, and no more of them than there are such
    refusals. Returns the page's other problems."""
    refusals = page.evaluate("window.pkRefusals")
    assert [
        refusal
        for refusal in refusals
        if not (refusal["email"] and refusal["directive"].startswith("style-src"))
    ] == []
    if path not in EMAIL_PAGES:
        assert refusals == []
        return problems
    assert refusals
    styles = [text for text in problems if EMAIL_STYLES in text]
    assert len(styles) <= len(refusals)
    return [text for text in problems if EMAIL_STYLES not in text]


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("width", [320, 1366])
@pytest.mark.parametrize("path", sorted(PAGES))
def test_a_mail_page_fits_and_passes_axe_on_the_family_base(
    page, component_origin, axe_source, path, width, scheme
):
    """UI-R-030 and UI-A-002 on the converted base: no classic sheet, no
    sideways scroll, nothing past the page column, and no axe violation,
    with the base's heading; a notice's icon
    stays beside its text, at 320 px too (Family components)."""
    page.add_init_script(RECORD_REFUSALS)
    problems = open_page(page, component_origin, path, width=width, scheme=scheme)
    layout = page.evaluate(LAYOUT)
    assert layout == {
        "classic": False,
        "sideways": False,
        "past": [],
        "heading": PAGES[path],
        "apart": [],
    }
    assert axe_violations(page, axe_source) == []
    problems = [text for text in problems if not text.endswith(PLAIN_TEXT)]
    assert check_refusals(page, path, problems) == []


# The email's background and text colour beside the family's light surface
# and text, resolved in a probe that keeps the light scheme, so the email
# is compared with what a recipient sees.
EMAIL_LOOK = """(email) => {
    const probe = document.createElement("div");
    probe.style.setProperty("color-scheme", "light");
    probe.style.setProperty("background-color", "var(--surface)");
    probe.style.setProperty("color", "var(--text)");
    document.querySelector("main .page").append(probe);
    const read = (node) => {
        const style = getComputedStyle(node);
        return [style.backgroundColor, style.color];
    };
    const light = read(probe);
    probe.remove();
    return [read(email), light, getComputedStyle(email).colorScheme];
}"""


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("width", [320, 1366])
def test_a_saved_copys_email_stays_light(
    page, component_origin, axe_source, width, scheme
):
    """Show the email as it was sent opens the email in the light scheme
    in either page scheme (#2771), as a recipient reads it, inside the page
    column, axe-clean."""
    open_page(page, component_origin, COPY, width=width, scheme=scheme)
    page.locator("[data-copy-email] > summary").click()
    email = page.locator("[data-copy-email] .report-email-copy")
    email.wait_for()
    look, light, color_scheme = email.evaluate(EMAIL_LOOK)
    assert color_scheme == "light"
    assert look == light
    assert page.evaluate(LAYOUT)["sideways"] is False
    assert page.evaluate(LAYOUT)["past"] == []
    assert axe_violations(page, axe_source) == []


# Report emails' own table: whether it scrolls in its region, and each word
# of a report's name, schedule and recipients drawn on more than one line,
# but for an email address, which alone may break anywhere rather than
# widen the table.
REPORT_TABLE = """() => {
  const region = document.querySelector('#report-emails-table .table-scroll');
  const cells = document.querySelectorAll(
    '.report-email-table > tbody > tr:not(.report-sends-row) > :nth-child(-n+3)');
  const broken = [];
  for (const cell of cells) {
    const walker = document.createTreeWalker(cell, NodeFilter.SHOW_TEXT);
    for (let node = walker.nextNode(); node; node = walker.nextNode()) {
      for (const match of node.data.matchAll(/\\S+/g)) {
        const range = document.createRange();
        range.setStart(node, match.index);
        range.setEnd(node, match.index + match[0].length);
        const tops = [...range.getClientRects()].map((r) => Math.round(r.top));
        const lines = new Set(tops);
        if (lines.size > 1 && !match[0].includes('@')) broken.push(match[0]);
      }
    }
  }
  return {scrolls: region.scrollWidth > region.clientWidth, broken};
}"""


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("width", [320, 1366, 1440])
def test_report_emails_table_keeps_words_whole(page, component_origin, width, scheme):
    """Report emails' table (#2771) breaks no report's name, schedule or
    recipients inside a word ("Weekl" / "y report"), but a long outside
    address may break rather than widen it; at 1366 and 1440 px its seven
    columns and six row actions fit without scrolling, and at 320 px it
    scrolls in its own region, never the page (UI-R-030)."""
    open_page(page, component_origin, REPORTS, width=width, scheme=scheme)
    table = page.evaluate(REPORT_TABLE)
    assert table == {"scrolls": width == 320, "broken": []}
    assert page.evaluate(LAYOUT)["sideways"] is False


# The editor's review dialog: its width, whether its body scrolls with its
# buttons in view, and the before and after table's words drawn on more
# than one line and whether it scrolls in its own region.
REVIEW = """() => {
  const dialog = document.querySelector('#report-review');
  const body = dialog.querySelector('[data-review-body]');
  const region = dialog.querySelector('.table-scroll');
  const box = (el) => el.getBoundingClientRect();
  const rem = parseFloat(getComputedStyle(document.documentElement).fontSize);
  return {
    width: box(dialog).width / rem,
    scrolls: body.scrollHeight > body.clientHeight,
    buttons: box(dialog.querySelector('[data-confirm-accept]')).bottom
      <= window.innerHeight,
    table: region.scrollWidth > region.clientWidth,
  };
}"""


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("width", [320, 1366])
def test_the_editors_review_scrolls_in_its_body(
    page, component_origin, axe_source, width, scheme
):
    """New report email's review dialog (#2771) is the long-review dialog:
    up to 44rem wide, its answer scrolling in its body while Apply and
    Cancel stay in view; the before and after table breaks no word mid-way
    ("Admini" / "strators") and, on a phone, scrolls in its own region
    (UI-R-030), never the page; axe-clean."""
    answer = review_answer(WEEKLY)
    page.route(
        component_origin + "/admin/reports/report-emails/new/",
        lambda route: route.fulfill(status=200, body=answer, content_type="text/html"),
    )
    open_page(page, component_origin, NEW, width=width, scheme=scheme)
    dialog = open_review(page)
    review = page.evaluate(REVIEW)
    if width == 1366:
        assert review["width"] == pytest.approx(44, abs=0.1)
    assert review["scrolls"] and review["buttons"]
    assert review["table"] == (width == 320)
    assert dialog.locator(".report-review-table td").evaluate_all(BROKEN_WORDS) == []
    assert page.evaluate(LAYOUT)["sideways"] is False
    assert axe_violations(page, axe_source) == []


# Each shown segmented pair's legend and the room between it and its "i",
# with --s2's length, both in px.
LEGEND_TIPS = """() => {
  const probe = document.createElement('div');
  probe.style.width = 'var(--s2)';
  document.querySelector('main .page').append(probe);
  const s2 = probe.getBoundingClientRect().width;
  probe.remove();
  const tips = [...document.querySelectorAll(
    'fieldset.choice-pair > legend + .toggletip')];
  return {
    s2,
    gaps: tips.filter((tip) => tip.getClientRects().length).map((tip) => [
      tip.previousElementSibling.textContent,
      tip.querySelector('.tip-toggle').getBoundingClientRect().left
        - tip.previousElementSibling.getBoundingClientRect().right,
    ]),
  };
}"""


@pytest.mark.parametrize("width", [320, 1366])
@pytest.mark.parametrize("path", [NEW, EDIT, EDIT_SKIPPED])
def test_a_pairs_legend_keeps_room_before_its_tip(page, component_origin, path, width):
    """On New, Edit and a skipped send's Edit (#2771) each segmented pair's
    legend ("Frequency", "As of") stands at least --s2 before its "i", as
    the shared legend rule spaces it, never touching it."""
    open_page(page, component_origin, path, width=width)
    found = page.evaluate(LEGEND_TIPS)
    assert found["s2"] > 0 and found["gaps"]
    assert [g for g in found["gaps"] if g[1] < found["s2"] - 0.5] == []


@pytest.mark.parametrize("width", [320, 1366])
def test_next_sends_keep_words_whole(page, component_origin, width):
    """Edit's Next sends table (#2771) breaks no word mid-way ("Weekl" /
    "y report"); on a phone it scrolls in its own region, never the
    page."""
    open_page(page, component_origin, EDIT, width=width)
    table = page.locator("#report-schedule-preview .table-scroll")
    assert table.locator("td").evaluate_all(BROKEN_WORDS) == []
    assert table.evaluate("el => el.scrollWidth > el.clientWidth") == (width == 320)
    assert page.evaluate(LAYOUT)["sideways"] is False


# A recipient chip's Remove: its classes and the look the family's
# secondary button gives it.
CHIP_REMOVES = """() => [...document.querySelectorAll('[data-chip-remove]')]
  .map((button) => {
    const style = getComputedStyle(button);
    const height = button.getBoundingClientRect().height;
    return [button.className, style.backgroundColor, style.borderTopColor, height];
  })"""


def test_an_added_chip_looks_like_a_drawn_one(page, component_origin):
    """A recipient chip the page script adds (#2771) has the {% button %}
    tag's secondary classes, the family's "btn" too, so its Remove looks
    exactly like a chip's the server drew."""
    open_page(page, component_origin, EDIT, width=1366)
    group = "All Staff (group, 1 person now)"
    page.get_by_label("Add a recipient").fill(group)
    page.get_by_role("button", name="Add", exact=True).first.click()
    page.get_by_role("button", name=f"Remove {group}").wait_for()
    drawn, added = page.evaluate(CHIP_REMOVES)
    assert added[0] == "button-secondary btn"
    assert added == drawn


# The daily report's date slider and chart tip, and the table navigator's
# page size label, in the family look.
DIGEST_LOOK = """() => {
  const slider = getComputedStyle(document.querySelector('#digest-day'));
  const tip = document.querySelector('[data-digest-tip]');
  tip.hidden = false;
  tip.classList.add('digest-tip-open');
  const probe = document.createElement('div');
  probe.style.setProperty('background-color', 'var(--surface)');
  probe.style.setProperty('color', 'var(--text)');
  document.querySelector('main .page').append(probe);
  const probed = getComputedStyle(probe);
  const surface = [probed.backgroundColor, probed.color];
  probe.remove();
  return {
    slider: [slider.borderTopStyle, slider.maxWidth],
    tip: [getComputedStyle(tip).backgroundColor, getComputedStyle(tip).color],
    surface,
  };
}"""


@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_the_daily_reports_own_parts_take_the_family_look(
    page, component_origin, scheme
):
    """On the saved daily report (#2771) the date slider is a range, not a
    text box, and the chart's tip is the family's surface and text in either
    scheme. (The table navigator's look is test_table_paging.py's.)"""
    open_page(page, component_origin, "/daily-digest", width=1366, scheme=scheme)
    page.locator("[data-digest-controls]").wait_for()
    look = page.evaluate(DIGEST_LOOK)
    assert look["slider"] == ["none", "none"]
    assert look["tip"] == look["surface"]
