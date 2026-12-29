"""The look of what the rules rewritten for speed draw (#4264).

A dozen rules with ``:has()`` made one tick on a long list restyle the whole
page, so each now finds its elements another way (test_has_rules.py says why
and keeps it so). These are the values the old rules gave, in every engine:
on the real pages where a template carries a new class or attribute, and on
small samples of the shared parts' markup elsewhere.
"""

import pytest

from .schedule_list_components import LIST

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)

# Each selector's computed values as [name, value] in order. A value that
# starts "--" is the colour of that token, resolved on the same page.
READ = r"""(wanted) => {
    const probe = document.createElement("i");
    document.querySelector(".page").append(probe);
    const colour = (value) => {
        probe.style.setProperty("color", `var(${value})`);
        return getComputedStyle(probe).color;
    };
    const wrong = [];
    for (const [selector, values] of Object.entries(wanted)) {
        const found = document.querySelectorAll(selector);
        if (!found.length) wrong.push([selector, "is not on the page"]);
        for (const node of found) {
            const style = getComputedStyle(node);
            for (const [name, value] of Object.entries(values)) {
                const want = value.startsWith("--") ? colour(value) : value;
                // WebKit keeps lengths in 64ths of a pixel: 3.2px is 3.1875px.
                const is = style.getPropertyValue(name).replace(
                    /^[\d.]+(?=px$)/, (length) => Math.round(length * 10) / 10);
                if (is !== want) wrong.push([selector, name, is, want]);
            }
        }
    }
    probe.remove();
    return wrong;
}"""
CLEAR = "rgba(0, 0, 0, 0)"
ADD = """(html) =>
    document.querySelector(".page").insertAdjacentHTML("beforeend", html)"""

SAMPLES = """
<div class="notice" id="plain"><p>One</p><blockquote>Two</blockquote></div>
<div class="notice" id="bodied"><div class="notice-body">One</div>
  <blockquote>Two</blockquote></div>
<section class="panel" id="bare"><p>One</p><blockquote>Two</blockquote></section>
<section class="panel" id="whole"><div class="panel-header"><h2>One</h2></div>
  <div class="panel-body">Two</div><div class="panel-footer">Three</div></section>
<div class="field-error-line" id="sized"><span class="field-error-size">A long
  refusal</span><ul class="errorlist"><li>Refused</li></ul></div>
<div class="form-fields" id="checked"><div><label for="box">Send</label>
  <div class="helptext">Help</div><ul class="errorlist"><li>Refused</li></ul>
  <input type="checkbox" id="box"></div></div>
<form id="working"><button type="button" class="btn is-busy" aria-disabled="true">
  Save</button><button type="button" class="btn plain" aria-disabled="true">Other
  </button><button type="button" class="btn btn-primary" aria-disabled="true">Go
  </button><button type="button" class="btn btn-quiet" aria-disabled="true">Back
  </button></form>
<form id="idle"><button type="button" class="btn" aria-disabled="true">Save
  </button></form>
<div aria-busy="true" id="region"><button type="button" class="btn plain"
  aria-disabled="true">Save</button><button type="button"
  class="btn decision-button" aria-disabled="true">Accept</button></div>
<fieldset class="choice-pair" id="pair"><legend>Pair</legend>
  <div class="choice-pair-options"><label><input type="radio" name="pair">One
  </label><label><input type="radio" name="pair" disabled>Two</label></div>
</fieldset>
"""
KEPT = {"background-color": "--surface", "color": "--text", "cursor": "progress"}
# The s2, s3 and s4 steps are 8, 12 and 16 px.
SAMPLE_VALUES = {
    "#plain": {"display": "block"},
    "#plain > blockquote": {"margin-bottom": "0px"},
    "#bodied": {"display": "grid"},
    "#bare": {"padding-top": "16px"},
    "#bare > blockquote": {"margin-top": "12px"},
    "#whole": {"padding-top": "0px"},
    "#whole > :not(.panel-header)": {"margin-top": "0px"},
    "#sized > *": {
        "grid-row-start": "1",
        "grid-column-start": "1",
        "min-width": "0px",
    },
    "#checked > div": {"display": "grid"},
    "#box": {
        "grid-row-start": "1",
        "grid-column-start": "1",
        "margin-top": "3.2px",
    },
    "#checked label": {"grid-row-start": "1", "grid-column-start": "2"},
    "#checked .helptext": {"grid-row-start": "2", "grid-column-start": "2"},
    "#checked .errorlist": {"grid-row-start": "3", "grid-column-start": "2"},
    "#working .is-busy": KEPT,
    "#working .plain": KEPT,
    "#working .btn-primary": {
        "background-color": "--accent",
        "color": "--accent-on",
        "cursor": "progress",
    },
    "#working .btn-quiet": {
        "background-color": CLEAR,
        "border-top-color": CLEAR,
        "cursor": "progress",
    },
    "#idle .btn": {"cursor": "not-allowed"},
    "#region .plain": KEPT,
    "#region .decision-button": {
        "background-color": "--surface-sunken",
        "color": "--text-subtle",
        "cursor": "not-allowed",
    },
    "#pair input:not(:disabled)": {"cursor": "pointer"},
    "#pair input:disabled": {"cursor": "not-allowed"},
}


def opened(page, origin, path, width=1280):
    """Open ``path``, with no motion to catch a value half way."""
    page.emulate_media(reduced_motion="reduce")
    page.set_viewport_size({"width": width, "height": 900})
    page.goto(origin + path)


def test_the_shared_parts_look_as_before(page, component_origin):
    """A notice and a panel with and without the family's parts, a reserved
    error line, a checkbox row, busy buttons and a pair's unavailable
    choice."""
    opened(page, component_origin, LIST)
    page.evaluate(ADD, SAMPLES)
    assert page.evaluate(READ, SAMPLE_VALUES) == []
    # The other notice's last part keeps the margin its own rules give it.
    margin = "(node) => getComputedStyle(node).marginBottom"
    assert page.locator("#bodied > blockquote").evaluate(margin) != "0px"


def test_a_ticked_schedule_and_the_page_status(page, component_origin):
    """A ticked row is tinted from end to end, its pinned cell with it, and
    no other; a count that can't be read hides its numbers."""
    opened(page, component_origin, LIST)
    row = "tr:has(input[data-select-row])"
    page.locator(f"{row} input[data-select-row]").first.check()
    ticked, plain = f"{row}:has(:checked)", f"{row}:not(:has(:checked))"
    assert (
        page.evaluate(
            READ,
            {
                ticked: {"background-color": "--accent-soft"},
                f"{ticked} > .table-actions": {"background-color": "--accent-soft"},
                f"{ticked} > :not(.table-actions)": {"background-color": CLEAR},
                f"{plain} > :not(.table-actions)": {"background-color": CLEAR},
                "[data-count-shown]": {"visibility": "visible"},
            },
        )
        == []
    )
    tint = page.evaluate(
        """() => [...document.querySelectorAll("tr:has(input[data-select-row])")]
            .map((row) => getComputedStyle(row).backgroundColor)"""
    )
    assert tint.count(tint[0]) == 1
    # In one step, so that no answer of a poll comes between.
    shown = page.evaluate(
        """() => [...document.querySelectorAll(".page-status a")].map((link) => {
            const gone = link.querySelector(
                "[data-background-unavailable], [data-presence-unavailable]");
            gone.hidden = false;
            const seen = (node) => getComputedStyle(node).visibility;
            return [seen(link.firstElementChild), seen(gone)];
        })"""
    )
    assert shown and all(one == ["hidden", "visible"] for one in shown)


def test_the_actions_heading_is_pinned_and_padded(page, component_origin):
    """The heading over a phone's pinned actions is drawn as its cells."""
    opened(page, component_origin, "/users", 320)
    drawn = {
        "position": "sticky",
        "right": "0px",
        "z-index": "1",
        "padding-left": "8px",
        "padding-right": "8px",
    }
    table = ".table-scroll > table:has(.table-actions .btn-icon)"
    heading = f"{table} > thead > tr > :last-child"
    other = f"{table} > thead > tr > :first-child"
    assert (
        page.evaluate(
            READ,
            {
                heading: drawn,
                f"{table} > tbody > tr > .table-actions": drawn,
                other: {"position": "static", "padding-left": "12px"},
            },
        )
        == []
    )


@pytest.mark.parametrize("path", ["/hub-actions", "/hub-pledge"])
def test_a_hub_row_starts_at_its_top(page, component_origin, path):
    """Every row that holds a Stage cell of its own, which its template marks
    with a class; a change's further lines, which hold none, do not."""
    opened(page, component_origin, path)
    found = page.evaluate(
        """() => [...document.querySelectorAll(".data-table tbody tr")].map((row) => [
            row.querySelector(":scope > .hub-stage") !== null,
            ...new Set([...row.cells].filter((cell) => !cell.hasAttribute("rowspan"))
                .map((cell) => getComputedStyle(cell).verticalAlign))])"""
    )
    assert [True, "top"] in found
    assert all(one == ([True, "top"] if one[0] else [False, "middle"]) for one in found)


def test_a_lone_search_and_an_emails_preview(page, component_origin):
    """The Pledges search, beside Stage alone, is wide; and the parts of a
    report email's Preview stand a step apart (stewardship-mail.css)."""
    opened(page, component_origin, "/pledges-every")
    wide = {".worklist-filters > .worklist-search": {"flex-basis": "384px"}}
    assert page.evaluate(READ, wide) == []
    opened(page, component_origin, "/report-emails")
    page.evaluate(
        ADD,
        """<div data-review-body id="preview"><p class="notice">Updating</p>
        <p class="notice notice-warning"><span class="notice-body">Testing</span></p>
        <dl class="report-preview-recipients"><dt>To</dt><dd>Nobody</dd></dl>
        <div class="segmented-choice">Show</div><div data-preview-email>Email</div>
        <pre data-preview-text>Text</pre></div>""",
    )
    spaced = {"#preview > :not(:first-child)": {"margin-top": "12px"}}
    assert page.evaluate(READ, spaced) == []
