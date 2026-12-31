"""A long list is redrawn with no more searching than a short one (#4464).

Counted, never timed, so a slow machine fails nothing: how often the page is
searched from its start while an answer is put in. Work done once per row
over the whole page grew with the square of the rows, and froze the browser
for 12 of 18 seconds at 2,600 rows.
"""

import pytest

from .census_components import HUNDRED, LONGEST, PATH
from .test_table_sorting import fulfil_post_with
from .waits import eventually, has_count

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)
ROWS = "#table tbody tr"
IDLE = "() => !document.querySelector('[aria-busy=true]')"
# Counts each search of the whole page: a field's ``labels`` reads the page
# from its start, as the document's own queries do. ``mixed`` counts a value's
# height read after a Show all was written, which lays the page out again.
COUNT = """(() => {
  const work = window.__work = {labels: 0, queries: 0, mixed: 0};
  for (const kind of [HTMLInputElement, HTMLSelectElement, HTMLTextAreaElement]) {
    const own = Object.getOwnPropertyDescriptor(kind.prototype, 'labels');
    Object.defineProperty(kind.prototype, 'labels', {...own,
      get() { work.labels += 1; return own.get.call(this); }});
  }
  for (const name of ['querySelectorAll', 'querySelector']) {
    const own = Document.prototype[name];
    Document.prototype[name] = function (...given) {
      if (this === document) work.queries += 1;
      return own.apply(this, given);
    };
  }
  let written = false;
  const toggle = DOMTokenList.prototype.toggle;
  DOMTokenList.prototype.toggle = function (name, ...rest) {
    if (name === 'cell-more-unneeded' && !written) {
      written = true;
      queueMicrotask(() => { written = false; });
    }
    return toggle.call(this, name, ...rest);
  };
  const height = Object.getOwnPropertyDescriptor(Element.prototype, 'scrollHeight');
  Object.defineProperty(Element.prototype, 'scrollHeight', {...height,
    get() {
      if (written && this.matches('.value-clamp')) work.mixed += 1;
      return height.get.call(this);
    }});
})()"""


def redraw(page, origin, answer, rows):
    """What one redraw of the list with ``rows`` rows costs."""
    page.goto(origin + PATH)
    fulfil_post_with(page, f"**{PATH}", origin, lambda request: answer)
    page.evaluate("Object.assign(window.__work, {labels: 0, queries: 0, mixed: 0})")
    page.locator("select[data-page-size]").first.select_option("100")
    has_count(page.locator(ROWS), rows)
    eventually(page, IDLE)
    # The parts that measure do so in the frames after the answer.
    page.evaluate(
        "() => new Promise((done) => requestAnimationFrame(() =>"
        " requestAnimationFrame(() => setTimeout(done, 0))))"
    )
    page.unroute_all()
    return page.evaluate("window.__work")


def test_a_redraw_searches_the_page_as_often_for_every_length(page, component_origin):
    """100 rows, each with its forms and dialogs, against 25."""
    page.add_init_script(COUNT)
    few = redraw(page, component_origin, PATH, 25)
    many = redraw(page, component_origin, HUNDRED, 100)
    assert many["labels"] == few["labels"] == 0
    assert many["mixed"] == few["mixed"] == 0
    # A few more or less, as timers fall; one per row would be 75 more.
    assert abs(many["queries"] - few["queries"]) < 25, (few, many)


def test_a_list_past_a_thousand_offers_no_all(page, component_origin):
    """All is back, in place, once the filters leave fewer rows."""
    page.goto(component_origin + LONGEST)
    sizes = page.locator("select[data-page-size]").first.locator("option")
    assert sizes.all_text_contents() == ["25", "50", "100", "250"]
    fulfil_post_with(page, f"**{PATH}", component_origin, lambda request: PATH)
    page.get_by_role("button", name="Apply filters").click()
    has_count(sizes, 5)


def test_a_redrawn_note_still_says_when_it_is_required(page, component_origin):
    """The words beside every note an answer brought follow that note's own
    rule, which is what the search was for (#1681)."""
    page.goto(component_origin + PATH)
    fulfil_post_with(page, f"**{PATH}", component_origin, lambda request: HUNDRED)
    page.locator("select[data-page-size]").first.select_option("100")
    has_count(page.locator(ROWS), 100)
    eventually(page, IDLE)
    choose = """(value) => {
      const rule = '[data-required-when$="-choice=reopen"]';
      return [...document.querySelectorAll(rule)].map((note) => {
        const choice = document.getElementById(note.dataset.requiredWhen.split('=')[0]);
        choice.value = value;
        choice.dispatchEvent(new Event('change', {bubbles: true}));
        return `${note.required} ${note.labels[0].textContent}`;
      });
    }"""
    needed = page.evaluate(choose, "reopen")
    assert len(needed) > 100 and set(needed) == {"true Note (required)"}
    assert set(page.evaluate(choose, "")) == {"false Note (optional)"}
