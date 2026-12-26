"""The Admin shell's status line and banners on a phone (#3426).

The #3078 review (A-12) found the page's heading about 300 px down a
320 x 568 screen: the Background work and Families on the form now counts
took two lines, the Testing banner four with its link on a fifth, and the
"Not sure it arrived" warning pushed the heading further still. Below the
family notice's 40rem the counts now read "Work 1 · On the form now 0" on
one line, the warning's link "Review needed: 2", and the Testing banner
"Testing mode · Operating mode", its redirect address being on Operating
mode's section of Parish settings. Measured in the Linux image (DejaVu,
with the classic scrollbar's gutter), the heading moved from 281 to 200 px
with the Testing banner alone and from 353 to 250 px with the warning too.

The full words stay in the page, visually hidden, so every link and banner
keeps the accessible name a desktop gives it, each link's shown words are
a run of that name (WCAG 2.5.3, Label in Name), and each count's number is
the one element both forms show, so ui-v1.js's in-place updates keep them
in step. At 768 px and wider nothing changes. Nor does anything run past
the page's edge at 320 px when the reader's text is twice as large, where a
link that may not wrap is wider than its notice, nor a word or a help
topic's badge longer than its line (#3899), nor a long button, a badge or a
list on the other Admin pages (#3913). The pages are
``notice_components``' phone pages: an Administrator in Testing with both
counts, without and with the warning for the operating mode's email.
"""

import json
import re

import pytest

from .notice_components import PHONE_PATH, PHONE_REVIEW_PATH
from .setup_help_components import PARISH as SETUP_PARISH
from .test_filter_bar_larger_text import LARGER_TEXT
from .waits import eventually, visible

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)

# The text a sighted reader sees in an element: its text nodes, less any
# under display: none, visibility other than visible, or a clip (the
# visually hidden full words and retry hint), with white space collapsed.
SHOWN_TEXT = """(selector) => {
  const root = document.querySelector(selector);
  const hidden = (el) => {
    if (getComputedStyle(el).visibility !== 'visible') return true;
    for (let e = el; e; e = e.parentElement) {
      const style = getComputedStyle(e);
      if (style.display === 'none' || style.clipPath !== 'none'
          || (style.clip && style.clip !== 'auto')) return true;
      if (e === root) break;
    }
    return false;
  };
  const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
  const parts = [];
  for (let node = walker.nextNode(); node; node = walker.nextNode()) {
    if (!hidden(node.parentElement)) parts.push(node.textContent);
  }
  return parts.join('').replace(/\\s+/g, ' ').trim();
}"""
# The status links' tops, and the heading's top in the window.
TOPS = """() => ({
  links: [...document.querySelectorAll('.page-status a')]
    .map((a) => Math.round(a.getBoundingClientRect().top)),
  heading: document.querySelector('main h1').getBoundingClientRect().top,
})"""
# Whether the page scrolls sideways, and each drawn element that runs past
# the window's right edge (less the scrollbar's gutter), or past its own
# notice's. The visually hidden words' own boxes count, since one can widen
# the page all the same; what such a box clips (its overflow is hidden)
# cannot, so it does not count.
PAST = """() => {
  const right = (el) => el.getBoundingClientRect().right;
  const width = document.documentElement.clientWidth;
  const clipped = (el) => {
    for (let up = el.parentElement; up && !up.matches('main'); up = up.parentElement) {
      if (getComputedStyle(up).overflowX !== 'visible') return true;
    }
    return false;
  };
  return {
    sideways: document.documentElement.scrollWidth > width,
    past: [...document.querySelectorAll('main *')]
      .filter((el) => el.checkVisibility() && !clipped(el))
      .filter((el) => right(el) > 0.5 + Math.min(
        width, right(el.closest('.page-notice') || document.documentElement)))
      .map((el) => `${el.tagName}.${el.className}: ${right(el)} of ${width}`),
  };
}"""
FITS = {"sideways": False, "past": []}
# A word of 40 letters, wider than a 320 px window at 200% text, and what
# puts it into a box as a paragraph and as a link, so that a check of long
# words never depends on what the page happens to say.
LONG_WORD = "incomprehensibilities" + "misunderstandings" + "ab"
PLANT = """(box, word) => {
  for (const tag of ['p', 'a']) {
    const part = document.createElement(tag);
    part.textContent = word;
    box.append(part);
  }
}"""
# Puts a badge of the given class into a box, on a line of its own.
BADGE = """(box, name) => {
  const line = document.createElement('p');
  const badge = document.createElement('span');
  badge.className = name;
  badge.textContent = 'No longer in this campaign';
  line.append(badge);
  box.append(line);
}"""
# The Admin pages a long button, a badge, the selection bar or a list once
# made wider than a phone's window at 200% text (#3913), each a fixture
# under /page-help/.
CLEARED = [
    "artwork-settings",
    "automation-access",
    "backup-key",
    "campaign-create",
    "campaign-mail",
    "campaign-mail-families",
    "campaign-settings",
    "census-changes",
    "content-catalog",
    "content-editor",
    "daily-digest",
    "delivery-control",
    "followup-item",
    "go-live",
    "hosted-files",
    "information",
    "integration-parishsoft",
    "limitations-report",
    "mail-queue",
    "ministry-requests",
    "ministry-requests-leader",
    "parish-logos",
    "past-campaigns",
    "pledges",
    "report-email-copy-item",
    "schedule-calendar",
    "schedule-dates",
    "schedule-list",
    "schedule-new",
    "setup-finishing",
    "share-options",
    "system-health",
    "update-parishsoft",
]
# One or two pages for each other cause that once did (#3913): the wizards'
# action rows, a long word in a list or a notice, the test email's time, the
# backup key's choice of computer, a field's error lines, a live end date and
# the Finish campaign counts. Some thirty more pages share each kind of row.
CLEARED_STEPS = [
    "/campaign-stepper-suggested",
    "/campaign-stepper-editor-keep",
    "/setup-check-ready",
    "/setup-slack-step",
    "/go-live-back",
    "/content-catalog-resave",
    "/content-catalog-resave?tab=emails",
    "/security-home",
    "/admin/campaign/content/test/00000000-0000-0000-0000-000000001519/?sent=1",
    "/backup-key-code",
    "/backup-set-up",
    "/campaign-settings-live",
    "/finish-campaign",
]
BANNER = "[data-testing-banner]"
STATUS = ".page-status"
WARNING = "[data-delivery-warning]"
# What a reader sees, by width: the short forms below 40rem, the full ones
# from there up (unchanged from before #3426).
SHOWN = {
    "phone": {
        STATUS: "Work 1 · On the form now 0",
        BANNER: "Testing mode · Operating mode",
        WARNING: "Review needed: 2",
    },
    "desktop": {
        STATUS: "Background work: 1 (running: 1) Families on the form now: 0",
        BANNER: (
            "Testing mode All outgoing email is redirected to: "
            "testing@example.org. Operating mode"
        ),
        WARNING: "Not sure it arrived — review needed: 2",
    },
}
# Each link's accessible name, the same at every width.
NAMES = {
    "[data-background-indicator]": "Background work: 1 (running: 1)",
    "[data-presence-indicator]": "Families on the form now: 0",
    "[data-delivery-here]": "Not sure it arrived — review needed: 2",
}
# The Testing banner's visible Operating mode link: inline after the title
# on a phone, the notice's action from 40rem up.
BANNER_LINK = {
    "phone": "[data-testing-banner] .words-short a",
    "desktop": "[data-testing-banner] > .notice-action",
}


def words(text):
    """``text`` as WCAG 2.5.3's Label in Name compares it: lower case, with
    punctuation dropped and white space collapsed."""
    return " ".join(re.sub(r"[^\w\s]", " ", text.lower()).split())


def assert_label_in_name(page, names):
    """Each link's shown words (``names`` maps its selector to its
    accessible name) are a run of whole words of its name, so a voice
    control user can say what they see (WCAG 2.5.3, UI-A-001)."""
    for selector, name in names.items():
        shown = page.evaluate(SHOWN_TEXT, selector)
        assert shown and f" {words(shown)} " in f" {words(name)} ", (
            selector,
            shown,
            name,
        )


def open_page(page, origin, path, width, height=900):
    """Open ``path`` at ``width`` x ``height`` in light, with fonts loaded.
    A path no fixture serves fails by its name."""
    page.emulate_media(color_scheme="light", reduced_motion="reduce")
    page.set_viewport_size({"width": width, "height": height})
    response = page.goto(origin + path)
    assert response.ok, (path, response.status)
    visible(page.locator("main h1"))
    eventually(page, "() => document.fonts.status === 'loaded'")


@pytest.mark.parametrize(
    ("path", "limit"),
    # Measured 199.5 and 249.5 in all three engines in the Linux image; a
    # few pixels' room. Before #3426: 281 and 353.
    [(PHONE_PATH, 205), (PHONE_REVIEW_PATH, 255)],
)
def test_the_heading_starts_within_the_first_screen(
    page, component_origin, path, limit
):
    """At 320 x 568 the counts share one line, the Testing banner is on
    the first screen above the heading, never hidden, and the heading
    starts within ``limit`` px of the window's top. The banner's inline
    Operating mode link is a 24 px target (UI-A-004)."""
    open_page(page, component_origin, path, 320, 568)
    tops = page.evaluate(TOPS)
    assert len(tops["links"]) == 2 and tops["links"][0] == tops["links"][1]
    assert tops["heading"] <= limit, tops
    banner = page.get_by_role("complementary", name="Testing mode")
    visible(banner)
    box = banner.bounding_box()
    assert box["y"] + box["height"] <= tops["heading"]
    link = page.locator(BANNER_LINK["phone"]).bounding_box()
    assert link["height"] >= 24 and link["width"] >= 24, link
    assert page.evaluate(
        "document.documentElement.scrollWidth <= document.documentElement.clientWidth"
    )


@pytest.mark.parametrize(("font", "root"), [("100%", "16px"), ("200%", "32px")])
def test_nothing_runs_past_the_page_at_larger_text(page, component_origin, font, root):
    """At 320 px, at normal text and at twice its size, nothing passes the
    page's edge or its own notice's and the page never scrolls sideways
    (UI-A-001): with the Testing banner, both counts and the "Not sure it
    arrived" warning, then with both counts failed and the warning's second
    link, the other mode's, shown too."""
    from playwright.sync_api import expect

    from .conftest import NOW

    reads = {"fail": False}

    def presence(route):
        """Answer the presence poll, or fail it once ``reads`` says so."""
        if reads["fail"]:
            route.abort()
        else:
            route.fulfill(content_type="application/json", body='{"count": 0}')

    def counts(route):
        """Answer the background poll with both modes' warning, or fail it."""
        if reads["fail"]:
            route.abort()
            return
        work = {"queued": 1, "running": 0, "retry_wait": 0, "abandoned": 0}
        body = {
            "counts": work | {"active": 0},
            "delivery_unknown": 2,
            "delivery_unknown_other": 1,
        }
        route.fulfill(content_type="application/json", body=json.dumps(body))

    page.clock.install(time=NOW)
    page.route(lambda url: "/admin/presence?format=count" in url, presence)
    page.route("**/admin/background/counts", counts)
    # The reader's larger text, set before any page script runs.
    page.add_init_script(LARGER_TEXT.replace("SIZE", font))
    open_page(page, component_origin, PHONE_REVIEW_PATH, 320, 568)
    # The text really is larger, not only asked to be.
    size = page.evaluate("getComputedStyle(document.documentElement).fontSize")
    assert size == root
    visible(page.locator(BANNER))
    visible(page.locator("[data-delivery-here]"))
    assert page.evaluate(PAST) == FITS

    # One good background poll brings the other mode's link; the next polls
    # fail.
    page.clock.fast_forward(30000)
    visible(page.locator("[data-delivery-other]"))
    assert page.evaluate(PAST) == FITS
    reads["fail"] = True
    page.clock.fast_forward(30000)
    for indicator in ("[data-background-indicator]", "[data-presence-indicator]"):
        dash = page.locator(f"{indicator} [data-count-failed]")
        expect(dash).to_have_css("visibility", "visible")
    visible(page.locator("[data-delivery-other]"))
    assert page.evaluate(PAST) == FITS


@pytest.mark.parametrize(
    ("path", "box"),
    # Each page, and the box a long word is put into: a flex row of the help
    # centre (which has the filter too), two topics' text, the second with
    # the longest badge, and the column of a page that is not help, where
    # only the shell's own rule breaks it.
    [
        ("/admin/help/", ".help-phase-head > h3"),
        ("/admin/help/refresh-from-parishsoft/", ".help-body"),
        ("/admin/help/review-work/", ".help-body"),
        (SETUP_PARISH, ".page"),
    ],
)
def test_the_shell_never_scrolls_sideways_at_larger_text(
    page, component_origin, path, box
):
    """At 320 px and 200% text a long word and a badge wrap in the shell's
    page column, so the page never scrolls sideways (UI-A-001, #3899)."""
    page.add_init_script(LARGER_TEXT.replace("SIZE", "200%"))
    open_page(page, component_origin, path, 320, 568)
    size = page.evaluate("getComputedStyle(document.documentElement).fontSize")
    assert size == "32px"
    page.locator(box).first.evaluate(PLANT, LONG_WORD)
    assert page.evaluate(PAST) == FITS
    if path == "/admin/help/review-work/":
        # The badge really is longer than its line, so it had to wrap.
        badge = page.locator(".help-audience > .badge")
        assert badge.evaluate(
            "el => el.clientHeight >= 2 * parseFloat(getComputedStyle(el).lineHeight)"
        )


def test_no_cleared_page_scrolls_sideways_at_larger_text(page, component_origin):
    """At 320 px and 200% text a long button and a badge wrap, the
    selection bar and the lists fit their box, and a wizard's buttons take a
    line each, on the pages they once widened (UI-A-001, #3913). One window
    opens them all, to stay quick."""
    page.add_init_script(LARGER_TEXT.replace("SIZE", "200%"))
    wide = {}
    for path in [*(f"/page-help/{name}" for name in CLEARED), *CLEARED_STEPS]:
        open_page(page, component_origin, path, 320, 568)
        size = page.evaluate("getComputedStyle(document.documentElement).fontSize")
        assert size == "32px"
        found = page.evaluate(PAST)
        # The backup key's Copy buttons, inside a numbered list, stand a few
        # pixels into the scrollbar's gutter, which scrolls nothing.
        if path == "/backup-key-code" and not found["sideways"]:
            continue
        if found != FITS:
            wide[path] = found
    assert wide == {}


def test_a_status_badge_wraps_at_larger_text(page, component_origin):
    """At 320 px and 200% text a status badge and a stage chip outside a
    table wrap (UI-A-001, #3913). They are put in by hand, with a Family's
    own words, since no page's fixture shows such long ones."""
    page.add_init_script(LARGER_TEXT.replace("SIZE", "200%"))
    open_page(page, component_origin, "/page-help/information", 320, 568)
    for name in ("status-badge", "stage-chip"):
        page.locator(".page").evaluate(BADGE, name)
    visible(page.locator(".page > p > .stage-chip"))
    assert page.evaluate(PAST) == FITS


@pytest.mark.parametrize("width", [320, 768, 1366])
def test_short_words_on_a_phone_and_the_same_names(page, component_origin, width):
    """A phone shows the short words and a desktop the full ones, as
    before; every link, the banner and the live warning keep their names
    and words for a screen reader, each link's shown words are in its name,
    and one Operating mode link shows."""
    open_page(page, component_origin, PHONE_REVIEW_PATH, width)
    form = "phone" if width < 640 else "desktop"
    for selector, text in SHOWN[form].items():
        assert page.evaluate(SHOWN_TEXT, selector) == text, selector
    from playwright.sync_api import expect

    names = NAMES | {BANNER_LINK[form]: "Operating mode"}
    for selector, name in names.items():
        expect(page.locator(selector)).to_have_accessible_name(name)
    assert_label_in_name(page, names)
    # The redirect sentence is still in the banner's landmark, and the
    # warning's live region announces the full words.
    banner = page.get_by_role("complementary", name="Testing mode")
    assert "All outgoing email is redirected to: testing@example.org." in (
        banner.aria_snapshot()
    )
    expect(banner.get_by_role("link", name="Operating mode")).to_have_count(1)
    assert "Not sure it arrived — review needed: 2" in (
        page.get_by_role("status").filter(has=page.locator(WARNING)).aria_snapshot()
    )
    # The counts' links still share a line.
    links = page.evaluate(TOPS)["links"]
    assert links[0] == links[1]


def test_in_place_updates_keep_both_forms(page, component_origin):
    """At 320 px each poll's numbers show in the short words and the
    accessible names alike; a failed poll shows a dash in the short words,
    the failure in the names and moves nothing, and the next good poll
    brings the numbers back."""
    from playwright.sync_api import expect

    from .conftest import NOW

    answers = {"presence": 7, "counts": (9, 3, 5)}

    def presence(route):
        """Answer the presence poll, or fail it while answers say so."""
        if answers["presence"] is None:
            route.abort()
        else:
            body = json.dumps({"count": answers["presence"]})
            route.fulfill(content_type="application/json", body=body)

    def counts(route):
        """Answer the background poll: queued, running and the warning."""
        if answers["counts"] is None:
            route.abort()
            return
        queued, running, unknown = answers["counts"]
        body = {
            "counts": {
                "queued": queued,
                "running": running,
                "retry_wait": 0,
                "abandoned": 0,
                "active": running,
            },
            "delivery_unknown": unknown,
            "delivery_unknown_other": 0,
        }
        route.fulfill(content_type="application/json", body=json.dumps(body))

    page.clock.install(time=NOW)
    page.route(lambda url: "/admin/presence?format=count" in url, presence)
    page.route("**/admin/background/counts", counts)
    open_page(page, component_origin, PHONE_REVIEW_PATH, 320, 568)
    background = page.locator("[data-background-indicator]")
    here = page.locator("[data-delivery-here]")
    # The presence poll runs at load, the background poll on its timer.
    expect(page.locator("[data-presence-count]")).to_have_text("7")
    page.clock.fast_forward(30000)
    expect(page.locator("[data-background-total]")).to_have_text("12")
    assert page.evaluate(SHOWN_TEXT, STATUS) == "Work 12 · On the form now 7"
    assert page.evaluate(SHOWN_TEXT, WARNING) == "Review needed: 5"
    expect(background).to_have_accessible_name("Background work: 12 (running: 3)")
    expect(page.locator("[data-presence-indicator]")).to_have_accessible_name(
        "Families on the form now: 7"
    )
    expect(here).to_have_accessible_name("Not sure it arrived — review needed: 5")
    before = page.evaluate(TOPS)

    answers.update(presence=None, counts=None)
    page.clock.fast_forward(30000)
    failed = {
        "[data-background-indicator]": (
            "Background work: unavailable Open the list to retry."
        ),
        "[data-presence-indicator]": (
            "Families on the form: unavailable Open the list to retry."
        ),
    }
    for selector, name in failed.items():
        expect(page.locator(selector)).to_have_accessible_name(name)
    assert page.evaluate(SHOWN_TEXT, STATUS) == "Work – · On the form –"
    assert_label_in_name(page, failed)
    assert page.evaluate(TOPS) == before

    answers.update(presence=2, counts=(1, 1, 0))
    page.clock.fast_forward(30000)
    expect(background).to_have_accessible_name("Background work: 2 (running: 1)")
    expect(page.locator("[data-presence-indicator]")).to_have_accessible_name(
        "Families on the form now: 2"
    )
    assert page.evaluate(SHOWN_TEXT, STATUS) == "Work 2 · On the form now 2"
    # No email left to review: the warning goes, as on a desktop.
    expect(page.locator(WARNING)).to_be_hidden()
