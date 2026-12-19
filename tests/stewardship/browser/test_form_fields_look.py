"""Every converted form page draws its Django field groups one way (#2804).

The shared .form-fields (stewardship-parts.css) is on Campaign settings and
Create the campaign, the page and email editor, the options pages, the
schedule pages, Setup, Parish settings (and Parish logos and Hosted files)
and Integrations (Administrator decision, 2026-12-18, #2804 step 5c). On
each, a label row (a label with its "i") is exactly the "i"'s 1.5rem, a
plain label is as tall (#1630, #1851), a field's reserved error line and
Django's own error list sit under the box (UI-R-011, the family's Fields),
and a checkbox beside its label sits at the family check's .2rem.
"""

import pytest

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)

# A box a field group's error lines follow; a hidden input is none.
BOX = "input:not([type=checkbox], [type=hidden]), select, textarea, .secret-field"

# What each form page draws, read in one pass: the label rows' heights and
# how many lines their words take, the plain labels' heights and least
# heights (a visually hidden label, or one placed out of the flow, takes no
# room of its own, the family's own .label keeps its look, and the refresh
# schedule's Basic list radios keep their line's height, the documented
# exceptions), each error line or list beside a box with whether it starts
# below the box, and each checkbox row's box offset (a checkbox beside a
# box of another kind is that field's own part, as in the editor's folds).
READ = """(box) => {
  const shown = (el) => el.getClientRects().length > 0;
  const height = (el) => el.getBoundingClientRect().height;
  const all = (selector) => [...document.querySelectorAll(selector)].filter(shown);
  const lines = (el) => {
    const range = document.createRange();
    range.selectNodeContents(el);
    const tops = [...range.getClientRects()].map((rect) => Math.round(rect.top));
    return new Set(tops).size;
  };
  return {
    rows: all('.form-fields .label-row:has(> .toggletip)')
      .map((row) => [height(row), lines(row.querySelector('label') || row),
        row.textContent.trim()]),
    labels: all('.form-fields label:not(.label, .visually-hidden, :has(> input))')
      .filter((label) => !label.parentElement.matches('.label-row')
        && !label.closest('.schedule-basic-list')
        && getComputedStyle(label).position !== 'absolute')
      .map((label) => [height(label), getComputedStyle(label).minHeight,
        label.textContent.trim()]),
    errors: all(`.form-fields div:has(> :is(${box}))
        > :is(.field-error-line, .errorlist)`).map((line) => {
        const own = [...line.parentElement.children].find((el) => el.matches(box));
        const words = line.matches('.errorlist') ? !line.hidden
          : Boolean(line.querySelector('.errorlist:not([hidden])'));
        return [line.className, line.getBoundingClientRect().top
          - own.getBoundingClientRect().bottom, words];
      }),
    checks: all('.form-fields div:has(> input[type=checkbox]):not(:has(> '
        + ':is(select, textarea, input:not([type=checkbox], [type=hidden]))))'
        + ' > input[type=checkbox]').map((check) => getComputedStyle(check).marginTop),
  };
}"""

# The form families' pages, each with the least it must draw of each part,
# so losing a part cannot quietly shrink what the test covers: label rows
# holding an "i", plain labels, error lines beside a box, of which shown
# (a refused field's words), and checkboxes beside their labels.
# The integrations page opens in Advanced, its Basic list unshown.
CASES = {
    "campaign-settings": ("/campaign-settings-editor-refused", 5, 4, 1, 1, 1),
    "campaign-refused": ("/campaign-create-refused", 1, 8, 3, 3, 1),
    "editor": ("/content-review-refused", 0, 1, 2, 1, 1),
    "options-images": ("/artwork-refused-image", 0, 5, 1, 1, 0),
    "options-workgroup": ("/reminder-workgroup-refused", 1, 0, 1, 1, 0),
    "schedule-refused": ("/schedule-editor-time-error", 2, 4, 2, 1, 0),
    "schedule-email": ("/schedule-edit", 2, 2, 1, 0, 1),
    "setup-credential": ("/setup-credential", 1, 0, 1, 0, 0),
    "setup-slack": ("/setup-slack-step", 2, 1, 1, 0, 1),
    "parish-settings": ("/parish-settings-invalid", 1, 5, 4, 1, 0),
    "parish-logos": ("/branding-dialog-settled-advanced", 4, 0, 4, 0, 0),
    "integrations": ("/integration-parishsoft-full", 2, 1, 1, 0, 1),
    "integrations-refused": ("/integration-dialog-refused", 2, 0, 2, 0, 0),
}

# A closed disclosure draws nothing, so a case whose fields sit in one opens
# it first, and names a label row it must then find: the refresh schedule's
# "Edit as text" holds the Full refresh times row.
OPENS = {"integrations": ("details.schedule-text > summary", "Full refresh times")}


@pytest.mark.parametrize("case", CASES)
def test_form_fields_draw_one_way(page, component_origin, case):
    """Label rows and plain labels are 1.5rem, errors follow their box, and
    a checkbox sits .2rem down, on each form page."""
    path, rows, labels, errors, shown, checks = CASES[case]
    failures = []
    page.on("pageerror", lambda error: failures.append(str(error)))
    page.set_viewport_size({"width": 1366, "height": 900})
    page.goto(component_origin + path)
    if case in OPENS:
        summary, row = OPENS[case]
        page.locator(summary).click()
        assert page.locator(summary).evaluate("(node) => node.parentElement.open")
    found = page.evaluate(READ, BOX)
    if case in OPENS:
        assert any(words.startswith(row) for *_, words in found["rows"]), found["rows"]
    assert len(found["rows"]) >= rows, found["rows"]
    for height, lines, words in found["rows"]:
        # One line of words: exactly 1.5rem; more: never less.
        assert height > 23.5 and (lines > 1 or height < 24.5), (words, height)
    assert len(found["labels"]) >= labels, found["labels"]
    for height, least, words in found["labels"]:
        # Never shorter than a label row, whatever else its sheet gives it.
        assert least == "24px" and height > 23.5, (words, least, height)
    assert len(found["errors"]) >= errors, found["errors"]
    assert sum(1 for *_, on in found["errors"] if on) >= shown, found["errors"]
    assert all(gap >= -0.5 for _, gap, _ in found["errors"]), found["errors"]
    assert len(found["checks"]) >= checks, found["checks"]
    # .2rem: WebKit keeps lengths in 1/64 px, so it reads 3.1875px.
    offsets = [float(top.removesuffix("px")) for top in found["checks"]]
    assert all(abs(offset - 3.2) < 0.05 for offset in offsets), offsets
    assert not failures


# The refused Send time's list, its box and its reading line: where each
# starts and ends.
TIME_LINES = """() => {
  const box = document.querySelector('[name="schedules-0-time"]');
  const list = document.getElementById(`${box.id}_error`);
  const reading = document.getElementById(`${box.id}_reading`);
  const edges = (el) => {
    const rect = el.getBoundingClientRect();
    return [rect.top, rect.bottom];
  };
  return {box: edges(box), list: edges(list), reading: edges(reading)};
}"""


def test_a_refused_time_shows_its_error_directly_under_the_box(page, component_origin):
    """The server's refusal of a Send time sits right under the box, its
    empty reading line after it, never under that line (#2804, UI-R-011)."""
    failures = []
    page.on("pageerror", lambda error: failures.append(str(error)))
    page.set_viewport_size({"width": 1366, "height": 900})
    page.goto(component_origin + "/schedule-editor-time-error")
    found = page.evaluate(TIME_LINES)
    # The list's own top margin (--s1, 4px) and no more.
    gap = found["list"][0] - found["box"][1]
    assert -0.5 < gap < 6, found
    assert found["reading"][0] >= found["list"][1] - 0.5, found
    assert not failures
