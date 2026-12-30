"""Pages and emails and its pages on the converted base (#2773).

A5c part 3 of #2420: Pages and emails, the page and email editor with its
review, Content history and its Saved versions, Preview and test email
and Try this email as real Families stand on admin-page.html in the family look.
Each state here loads no ui-v1.css or stepper-v1.css, fits 1366 and 320 px
with no sideways page scroll (UI-R-030), passes axe in light and dark
(UI-A-002), keeps the heading the base draws, and keeps a family notice's icon
beside its text. An email sample stays in the light scheme in dark, as the
email is read, and its plain text wraps on a phone. The dialogs (Delete
email templates, the editor's review, which scrolls in its body with its
title and buttons in view) and the open Add a Family results fit
too. Their behaviour (the change gate, the review and Apply, Save and go
back and Keep as is and go back inside the wizard, the test send's
in-place status, the chosen-Family search) is the existing browser and
database tests', unchanged.
"""

import pytest

from ..test_stewardship_accent import COLORS as FAMILY_COLORS
from . import campaign_test_components as mail_test
from . import content_catalog_components as catalog
from . import content_page_components as content
from . import content_review_components as editor
from . import family_test_components as family_test
from . import stepper_components as stepper
from .review_helpers import answer_reviews
from .test_admin_notices import open_page
from .test_components import axe_violations
from .test_dark_scheme import rgb
from .test_schedule_list import generated_text
from .waits import available, visible

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)

CATALOG = "Pages and emails"
HISTORY = "Content history"
VERSIONS = "Saved versions"
MAIL = "Preview and test email"
FAMILIES = "Try this email as real Families"
# Each page state and its heading.
PAGES = {
    catalog.CATALOG: CATALOG,
    catalog.CATALOG + catalog.EMAILS: CATALOG,
    catalog.CATALOG + catalog.OUTSIDE_TAB: CATALOG,
    stepper.CONTENT: CATALOG,
    "/content-settings": "Confirmation email",
    "/content-settings-gated": "Confirmation email",
    "/content-settings-page": "Family welcome",
    editor.EDITOR: "Reminder",
    editor.REFUSED: "Reminder",
    content.EDITOR_DEFAULT: "Reminder",
    content.EDITOR_STALE: "Reminder",
    content.EDITOR_BLOCKED: "Reminder",
    content.EDITOR_INITIAL: "Initial invitation",
    stepper.EDITOR: "Welcome page",
    stepper.EDITOR_DIRECT: "Welcome page",
    stepper.EDITOR_DIRECT_REFUSED: "Welcome page",
    stepper.EDITOR_KEEP: "Welcome page",
    content.HISTORY: HISTORY,
    content.HISTORY_EMPTY: HISTORY,
    content.HISTORY_EMAIL: VERSIONS,
    content.HISTORY_CURRENT: VERSIONS,
    content.HISTORY_GONE: VERSIONS,
    "/content-history": VERSIONS,
    mail_test.PAGE: MAIL,
    mail_test.SETTLED: MAIL,
    "/campaign-mail-unknown": MAIL,
    "/campaign-mail-pending": MAIL,
    mail_test.WIZARD: MAIL,
    family_test.CHECK: FAMILIES,
    family_test.CHOSEN: FAMILIES,
    family_test.UNSENDABLE: FAMILIES,
    family_test.SENT: FAMILIES,
    family_test.PENDING: FAMILIES,
    family_test.PICK: FAMILIES,
    content.FAMILY_NOTICES: FAMILIES,
    content.FAMILY_LINKS: FAMILIES,
}

# The page's own layout, as test_schedule_pages.py reads it: whether a
# classic sheet is loaded, whether the page scrolls sideways, every element
# whose right edge passes the page column's (outside a table's or a tab row's
# own scroll region), the heading, each family notice whose icon is not beside its
# text, and, with the stepper, whether its action row's primary sits at the
# row's end.
LAYOUT = """() => {
  const column = document.querySelector('main .page').getBoundingClientRect();
  const past = [...document.querySelectorAll('main .page *')]
    .filter((el) => el.checkVisibility())
    .filter((el) => !el.closest('.table-scroll, .tabs-list'))
    .filter((el) => !el.closest('.visually-hidden, .setup-sr-only'))
    .filter((el) => el.getBoundingClientRect().right > column.right + 0.5)
    .map((el) => el.tagName + '.' + el.className);
  const header = document.querySelector('main .page-header');
  const apart = [...document.querySelectorAll('.content-page .notice')]
    .filter((n) => n.checkVisibility() && n.querySelector(':scope > .icon'))
    .filter((n) => {
      const icon = n.querySelector(':scope > .icon').getBoundingClientRect();
      const body = n.querySelector(':scope > .notice-body').getBoundingClientRect();
      return !(icon.right <= body.left && icon.top < body.bottom);
    })
    .map((n) => n.textContent.trim().slice(0, 30));
  const row = document.querySelector('#campaign-step-actions');
  const next = row?.querySelector(':scope > [data-nav-slot="next"]');
  return {
    classic: [...document.styleSheets]
      .some((s) => /ui-v1\\.css|stepper-v1\\.css/.test(s.href || '')),
    sideways: document.documentElement.scrollWidth > window.innerWidth,
    past: past.slice(0, 5),
    heading: header.querySelector('h1').textContent.trim(),
    apart,
    primaryAtEnd: !next || Math.abs(
      next.getBoundingClientRect().right - row.getBoundingClientRect().right
    ) < 1,
  };
}"""

EXPECTED = {
    "classic": False,
    "sideways": False,
    "past": [],
    "apart": [],
    "primaryAtEnd": True,
}


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("width", [320, 1366])
@pytest.mark.parametrize("path", sorted(PAGES))
def test_a_content_page_fits_and_passes_axe_on_the_family_base(
    page, component_origin, axe_source, path, width, scheme
):
    """UI-R-030 and UI-A-002 on the converted base: no classic sheet, no
    sideways scroll, nothing past the page column, and no axe violation,
    with the base's heading; a notice's icon stays beside its text at 320 px
    too, and the stepper's primary keeps the action row's end (UI-R-040)."""
    # The editor asks for its generated plain text.
    generated_text(page)
    problems = open_page(page, component_origin, path, width=width, scheme=scheme)
    heading = PAGES[path]
    assert page.evaluate(LAYOUT) == EXPECTED | {"heading": heading}
    assert axe_violations(page, axe_source) == []
    assert problems == []


# An email sample's own colours, the page's surface and text in the light
# scheme, and whether its plain text stays inside the sample's panel.
SAMPLE = """() => {
  const probe = document.createElement('div');
  probe.style.cssText = 'color-scheme: light; background-color: var(--surface);'
    + ' color: var(--text)';
  document.querySelector('main .page').append(probe);
  const probed = getComputedStyle(probe);
  const light = [probed.backgroundColor, probed.color];
  probe.remove();
  const sample = document.querySelector('.content-sample');
  const style = getComputedStyle(sample);
  const details = sample.nextElementSibling;
  details.open = true;
  const panel = sample.closest('.panel').getBoundingClientRect();
  const text = details.querySelector('pre').getBoundingClientRect();
  return {
    sample: [style.backgroundColor, style.color],
    light,
    inside: text.right <= panel.right + 0.5,
  };
}"""


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("width", [320, 1366])
@pytest.mark.parametrize("path", [content.HISTORY_EMAIL, mail_test.PAGE])
def test_an_email_sample_stays_light_and_its_plain_text_wraps(
    page, component_origin, path, width, scheme
):
    """The sample shows the email as a Family reads it, in the light scheme
    whatever the page's, and its plain-text version wraps inside its panel
    on a phone, so a long line never scrolls the page sideways."""
    open_page(page, component_origin, path, width=width, scheme=scheme)
    found = page.evaluate(SAMPLE)
    assert found["sample"] == found["light"]
    # The fixed light values too, so the check fails if the tokens stopped
    # resolving per scheme and the probe followed the page's.
    light = FAMILY_COLORS["light"]
    assert found["sample"] == [rgb(light["surface"]), rgb(light["text"])]
    assert found["inside"]
    assert page.evaluate(LAYOUT)["sideways"] is False


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("width", [320, 1366])
def test_the_editors_review_scrolls_in_its_body(
    page, component_origin, axe_source, width, scheme
):
    """Preview changes opens the review dialog inside the window, at the
    review width on a laptop; its title and buttons stay in view while the
    long review (two samples and the schedules) scrolls in its body, and
    axe finds nothing (UX conventions, "Review dialog")."""
    answer_reviews(page, component_origin, editor.REVIEW, address=editor.EDITOR)
    generated_text(page)
    problems = open_page(
        page, component_origin, editor.EDITOR, width=width, scheme=scheme
    )
    pane = page.locator("[data-content-editor]")
    pane.click()
    page.keyboard.press("End")
    page.keyboard.type(" Thank you.")
    preview = page.get_by_role("button", name="Preview changes")
    available(preview)
    preview.click()
    dialog = page.get_by_role("dialog", name="Review changes to Reminder")
    visible(dialog)
    found = dialog.evaluate(
        """(dialog) => {
          const box = dialog.getBoundingClientRect();
          const body = dialog.querySelector('.dialog-body');
          const inView = (el) => {
            const r = el.getBoundingClientRect();
            return r.top >= box.top && r.bottom <= box.bottom
              && r.top >= 0 && r.bottom <= window.innerHeight;
          };
          return {
            left: box.left, right: box.right, width: box.width,
            scrolls: body.scrollHeight > body.clientHeight,
            title: inView(dialog.querySelector('h2')),
            apply: inView(dialog.querySelector('[data-confirm-accept]')),
            cancel: inView(dialog.querySelector('[data-confirm-cancel]')),
          };
        }"""
    )
    assert found["left"] >= 0 and found["right"] <= width
    assert found["scrolls"] and found["title"] and found["apply"] and found["cancel"]
    if width == 1366:
        # The review dialog's 44rem, not the confirmation dialog's 34rem.
        assert round(found["width"]) == 704
    assert axe_violations(page, axe_source) == []
    assert problems == []


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("width", [320, 1366])
def test_the_delete_dialog_and_the_family_search_fit(
    page, component_origin, axe_source, width, scheme
):
    """Pages and emails' Delete confirmation opens in the family's dialog
    look inside the window, and Try this email as real Families' open Add
    a Family results stay inside the page column over the Chosen Families
    table, which does not move; both pass axe."""
    problems = open_page(
        page,
        component_origin,
        catalog.CATALOG + catalog.EMAILS,
        width=width,
        scheme=scheme,
    )
    page.get_by_role("button", name="Delete Last call").click()
    dialog = page.locator("#email-reminder-delete")
    visible(dialog)
    box = dialog.bounding_box()
    assert box["x"] >= 0 and box["x"] + box["width"] <= width
    assert axe_violations(page, axe_source) == []
    assert problems == []

    answer = family_test.pick_answer()
    page.route(
        "**" + family_test.PICK_FIND + "*",
        lambda route: route.fulfill(
            status=200, content_type="text/html; charset=utf-8", body=answer
        ),
    )
    problems = open_page(
        page, component_origin, family_test.PICK, width=width, scheme=scheme
    )
    duids = page.locator("#family-test-chosen table")
    before = duids.bounding_box()
    page.locator("#family-test-search").fill("examp")
    results = page.locator("#family-test-search-results")
    visible(results)
    visible(results.get_by_role("button", name="Add Example 1, Anna and Ben"))
    assert duids.bounding_box() == before
    column = page.locator("main .page").bounding_box()
    found = results.bounding_box()
    assert found["x"] >= column["x"] - 0.5
    assert found["x"] + found["width"] <= column["x"] + column["width"] + 0.5
    assert page.evaluate(LAYOUT)["sideways"] is False
    assert axe_violations(page, axe_source) == []
    assert problems == []


# The colours of the highlight in the sample's subject, its body and the
# legend (#3291), and whether each is the system's Mark in forced colours.
HIGHLIGHTS = """() => {
  const colours = (mark) => {
    const style = getComputedStyle(mark);
    return [style.backgroundColor, style.color];
  };
  const subject = document.querySelector('.content-sample-subject mark');
  const body = document.querySelector('.content-sample mark');
  const legend = document.querySelector('.content-sample-legend mark');
  const probe = document.createElement('span');
  document.body.append(probe);
  const system = ['Mark', 'MarkText'].map((name) => {
    probe.style.color = name;
    return getComputedStyle(probe).color;
  });
  probe.remove();
  return {
    subject: subject && colours(subject),
    body: body && colours(body),
    legend: legend && colours(legend),
    system,
  };
}"""


@pytest.mark.parametrize("mode", ["light", "dark", "forced"])
def test_a_family_value_in_the_subject_is_highlighted_like_the_body(
    page, component_origin, mode
):
    """On Preview and test email, a Family value in the email's subject has
    the amber of the body's and the legend's highlight, not the browser's
    own bright yellow (#3291), in both schemes; in forced colours all three
    are the system's Mark and MarkText (UI-A-006)."""
    scheme = "dark" if mode == "dark" else "light"
    open_page(page, component_origin, mail_test.PAGE, width=1366, scheme=scheme)
    if mode == "forced":
        page.emulate_media(forced_colors="active")
        assert page.evaluate("matchMedia('(forced-colors: active)').matches")
    visible(page.locator(".content-sample-subject mark").first)
    found = page.evaluate(HIGHLIGHTS)
    assert found["subject"] is not None, "the sample's subject holds no highlight"
    assert found["subject"] == found["body"] == found["legend"]
    if mode == "forced":
        assert found["subject"] == found["system"]
    else:
        # Not the browser's own yellow mark (UA stylesheet: yellow on black).
        assert found["subject"][0] != "rgb(255, 255, 0)"


# Where the versions and the sample stand, which version is marked, and whether
# the saved text stays inside its panel when it is open.
VERSIONS_LAYOUT = """() => {
  const box = (selector) => document.querySelector(selector).getBoundingClientRect();
  const list = box('[aria-labelledby="content-history-versions"]');
  const sample = box('[aria-labelledby="content-history-sample"]');
  const chosen = document.querySelectorAll('.content-version-list [aria-current]');
  const saved = document.querySelector('.content-saved');
  saved.open = true;
  return {
    beside: list.right <= sample.left && Math.abs(list.top - sample.top) < 1,
    under: list.bottom <= sample.top,
    marked: [...chosen].map((link) => link.getAttribute('aria-current')),
    edged: getComputedStyle(chosen[0].closest('li')).boxShadow !== 'none',
    inside: [...saved.querySelectorAll('pre')]
      .every((pre) => pre.getBoundingClientRect().right <= sample.right + 0.5),
  };
}"""


@pytest.mark.parametrize("width", [320, 1280])
def test_a_texts_versions_stand_beside_the_chosen_one(page, component_origin, width):
    """Saved versions (#4402): the versions beside the sample on a laptop and
    above it on a phone, the chosen one marked by more than colour (UI-A-006),
    and the saved text wraps in its panel."""
    open_page(page, component_origin, content.HISTORY_EMAIL, width=width)
    found = page.evaluate(VERSIONS_LAYOUT)
    assert found == {
        "beside": width == 1280,
        "under": width == 320,
        "marked": ["page"],
        "edged": True,
        "inside": True,
    }
    assert page.evaluate(LAYOUT)["sideways"] is False


def test_an_earlier_versions_words_can_be_selected_as_saved(page, component_origin):
    """The saved text opens from the keyboard and is selected whole, with its
    placeholders and not the sample's made-up name."""
    open_page(page, component_origin, content.HISTORY_EMAIL, width=1280)
    summary = page.get_by_text("Saved text, to copy")
    summary.focus()
    page.keyboard.press("Enter")
    source = page.locator(".content-saved pre").nth(1)
    visible(source)
    selected = source.evaluate(
        """(pre) => {
          getSelection().selectAllChildren(pre);
          return getSelection().toString();
        }"""
    )
    assert "{{ family_name }}" in selected and "Sample Family" not in selected
