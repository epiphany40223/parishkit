"""Every converted form page draws its Django field groups one way (#2804).

The shared .form-fields (stewardship-parts.css) is on Campaign settings and
Create the campaign, the page and email editor, the options pages, the
schedule pages, Setup, Parish settings (and Parish logos and Hosted files)
and Integrations (Administrator decision, 2026-12-18, #2804 step 5c). On
each, a label row (a label with its "i") is exactly the "i"'s 1.5rem, a
plain label is as tall (#1630, #1851), a field's reserved error line and
Django's own error list sit under the box (UI-R-011, the family's Fields),
and a checkbox beside its label sits at the family check's .2rem.

The looks decided on 2026-12-21 (#2804 step 8's questions, under the
Administrator's rule that a minor look follows the recommendation) are
read here too, on every form page that draws them: a date or time box is
15rem at most, a segmented pair's legend and the repeat rule's "On these
days" stand 4 px over their choices, a pair without a help line after it
has a field group's 16 px under it, and a pair's segments share its row
equally, stacked one to a line where the row is too narrow.
"""

import pytest

from .test_filter_bar_larger_text import LARGER_TEXT, ROOT_SIZE
from .test_report_email_editor import BROKEN_WORDS
from .test_schedule_fields import choose_repeating, repeat
from .waits import painted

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


# The sizes the decisions of 2026-12-21 are read at: a laptop, and a 320 px
# phone with the text doubled.
SIZES = [(1366, "100%"), (320, "200%")]
# The root's text size as drawn, so a doubled run is known to be doubled.
ROOT_FONT = "getComputedStyle(document.documentElement).fontSize"


def open_form(page, origin, path, width, size):
    """Open a form page at a width and a text size, with its page errors
    gathered; the New schedule pane is first made a weekly Repeating
    reminder, so its rule's days and From and Until are drawn."""
    failures = []
    page.on("pageerror", lambda error: failures.append(str(error)))
    if size != "100%":
        page.add_init_script(LARGER_TEXT.replace("SIZE", size))
    page.set_viewport_size({"width": width, "height": 900})
    page.goto(origin + path)
    if size != "100%":
        assert page.evaluate(ROOT_FONT) == ROOT_SIZE[size]
    if path == SCHEDULE_PANE:
        choose_repeating(page)
        repeat(page, "frequency").select_option("weekly")
    painted(page)
    return failures


SCHEDULE_PANE = "/schedule-editor-mail"
# Each shown date or time box on a form page (the shared .form-fields, the
# report editor's form, and Ministry follow-up's short fields): its name,
# its greatest width as drawn and in rem, its own width in rem, how far it
# runs past the element holding it and past the page, whether it sits in a
# refresh schedule row, which lays its boxes out in a line of words, in a
# follow-up column, whose 15rem sets its width, or in a table's cell, whose
# column sets its width.
DATE_BOXES = """() => {
  const rem = parseFloat(getComputedStyle(document.documentElement).fontSize);
  return [...document.querySelectorAll(
      ':is(.form-fields, .report-email-form, .followup-page .field-row)'
      + ' :is(input[type=date], input[data-time-entry=time])')]
    .filter((box) => box.getClientRects().length > 0)
    .map((box) => {
      const rect = box.getBoundingClientRect();
      return {name: box.name || box.id,
        cap: getComputedStyle(box).maxWidth,
        most: parseFloat(getComputedStyle(box).maxWidth) / rem,
        width: rect.width / rem,
        past: rect.right - box.parentElement.getBoundingClientRect().right,
        pastPage: rect.right - document.documentElement.clientWidth,
        row: Boolean(box.closest('.schedule-row-fields')),
        column: Boolean(box.closest('.followup-page')),
        cell: Boolean(box.closest('td'))};
    });
}"""
# The form pages with date or time boxes, each with the least it must draw:
# Campaign settings and Create the campaign (the campaign dates), a
# schedule's email (its send date and time), the New schedule pane while
# Repeating (From, Until and Send time), New report email refused for a
# one-time send (its date and time), Refresh from ParishSoft's settings
# (its rule rows' times) and a Ministry request (its contact date and
# time).
DATE_PAGES = {
    "/campaign-settings-editor-refused": 2,
    "/campaign-create-refused": 2,
    "/schedule-edit": 2,
    SCHEDULE_PANE: 3,
    "/report-email-new-refused": 2,
    "/integration-parishsoft-full": 1,
    "/followup-item": 2,
}


@pytest.mark.parametrize("width, size", SIZES)
@pytest.mark.parametrize("path", DATE_PAGES)
def test_a_date_or_time_box_is_15rem_on_every_form_page(
    page, component_origin, path, width, size
):
    """A date or time box is 15rem at most on every form page, one shared
    rule, where Campaign settings' dates were 12rem (decided 2026-12-21,
    #2804). At a laptop's width each is 15rem wide, but the refresh
    schedule's rule rows, which keep their 7.5rem boxes in a line of words,
    capped at their field's width instead, and a box in a table's cell, as
    wide as its column lets it be. Ministry follow-up's contact date and
    time, which were 12rem and 14rem, are 15rem too, as wide as their
    columns. On a phone with doubled text none is wider, nor runs past
    what holds it or the page (New report email's date and the rule rows'
    times ran past their fields by 70 to 131 px, and the follow-up's 12rem
    columns, 384 px there, past the page)."""
    failures = open_form(page, component_origin, path, width, size)
    boxes = page.evaluate(DATE_BOXES)
    assert len(boxes) >= DATE_PAGES[path], boxes
    for box in boxes:
        if box["row"]:
            assert box["cap"] == "100%", box
        elif not box["column"]:
            assert abs(box["most"] - 15) < 0.01, box
        assert box["past"] <= 0.5, box
        assert box["pastPage"] <= 0.5, box
        assert box["width"] < 15.03, box
        if width == 1366 and box["row"]:
            assert abs(box["width"] - 7.5) < 0.03, box
        elif width == 1366 and not box["cell"]:
            assert abs(box["width"] - 15) < 0.03, box
    assert not failures


# A legend's head, for check_legend_room(): its foot, its "i" button's top
# and foot (when an "i" follows the legend), and the top of what follows
# them (``next``), in px.
HEAD = """
  const head = (legend, next) => {
    const tip = legend.nextElementSibling;
    const button = tip && tip.matches('.toggletip') && tip.querySelector('.tip-toggle');
    const box = button && button.getBoundingClientRect();
    return {legend: legend.getBoundingClientRect().bottom,
      tip: box ? [box.top, box.bottom] : null,
      next: next.getBoundingClientRect().top};
  };
"""


def check_legend_room(rem, found, what):
    """A legend over its choices stands .25rem over what follows it (``found``
    is HEAD's head()), and an "i" beside it adds at most a fraction of a
    pixel, as its negative margins keep its line no taller.

    Where the legend's words and its "i" do not fit side by side (a phone
    with doubled text and a one-word legend as long as the report editor's
    Frequency, whose word cannot wrap), the floated legend leaves the "i"
    no room on its line, so the "i" takes the next line, a legend's room
    under it, and
    what follows starts under that line: no more than .25rem under the "i",
    and over it by at most the .25rem its negative margin lets its round
    target reach. Measuring that from the legend's foot counted the "i"'s
    whole line as the legend's room (56 px where 8 px was expected)."""
    legend, tip, top = found["legend"], found["tip"], found["next"]
    if tip and (tip[0] + tip[1]) / 2 > legend:
        assert tip[0] >= legend - 0.5, what
        assert -0.25 * rem - 0.5 <= top - tip[1] <= 0.25 * rem + 0.75, what
    else:
        assert abs(top - legend - 0.25 * rem) <= 0.75, what


# Each shown segmented pair (fieldset.choice-pair): its id, its legend's
# head (HEAD) over its options, its own margin under it, whether a help
# line follows it, its segments' boxes and the room each segment's longest
# word needs (the word and the segment's side padding), and its options'
# frame and fieldset's edges. Then each repeat rule's room from its legend
# ("On these days") to its days. Lengths in px, with the rem.
PAIRS = (
    """() => {
  const rem = parseFloat(getComputedStyle(document.documentElement).fontSize);
  const shown = (el) => el && el.getClientRects().length > 0;"""
    + HEAD
    + """
  const longest = (label) => {
    const style = getComputedStyle(label);
    let most = 0;
    const walker = document.createTreeWalker(label, NodeFilter.SHOW_TEXT);
    for (let node = walker.nextNode(); node; node = walker.nextNode()) {
      for (const match of node.data.matchAll(/\\S+/g)) {
        const range = document.createRange();
        range.setStart(node, match.index);
        range.setEnd(node, match.index + match[0].length);
        most = Math.max(most, range.getBoundingClientRect().width);
      }
    }
    return most + parseFloat(style.paddingLeft) + parseFloat(style.paddingRight);
  };
  const pairs = [...document.querySelectorAll('main fieldset.choice-pair')]
    .filter(shown).map((pair) => {
      const legend = pair.querySelector(':scope > legend');
      const options = pair.querySelector(':scope > .choice-pair-options');
      const frame = options.getBoundingClientRect();
      const next = pair.nextElementSibling;
      return {id: pair.id,
        head: head(legend, options),
        under: parseFloat(getComputedStyle(pair).marginBottom),
        help: Boolean(next && next.matches('.help')),
        segments: [...options.querySelectorAll(':scope > label')].map((label) => {
          const box = label.getBoundingClientRect();
          return {left: box.left, right: box.right, top: box.top,
            width: box.width, needs: longest(label)};
        }),
        frame: [frame.left, frame.right, options.clientWidth],
        fieldset: pair.getBoundingClientRect().right};
    });
  const days = [...document.querySelectorAll('main fieldset:has(> .repeat-days)')]
    .filter(shown).map((group) => group.querySelector(':scope > .repeat-days')
      .getBoundingClientRect().top
      - group.querySelector(':scope > legend').getBoundingClientRect().bottom);
  return {rem, pairs, days};
}"""
)
# The pages with segmented pairs, each with the least pairs and repeat
# rules it must draw: New report email (Start from, Sends, As of), New
# refused for a weekly rule with no day (Sends, Frequency, As of and the
# weekdays), the New schedule pane while Repeating (Sends and its days),
# Create the campaign's Families in Advanced (Registered to this parish)
# and Review one at a time's start (Stream and Filters).
PAIR_PAGES = {
    "/report-email-new": (3, 0),
    "/report-email-new-groups-refused": (3, 1),
    SCHEDULE_PANE: (1, 1),
    "/campaign-create-families-groups-refused": (1, 0),
    "/review-wizard": (2, 0),
}


@pytest.mark.parametrize("width, size", SIZES)
@pytest.mark.parametrize("path", PAIR_PAGES)
def test_a_pairs_legend_room_and_segments_are_one_look(
    page, component_origin, path, width, size
):
    """On every page that draws a segmented pair (decided 2026-12-21,
    #2804):

    - its legend stands 4 px (.25rem) over its options, as the repeat
      rule's "On these days" does over its days, where the schedule pages
      and Create the campaign's Registered pair had 8 px; with an "i"
      beside the legend, the "i"'s own line may add a fraction of a pixel,
      and an "i" with no room beside its legend takes the line under it
      (check_legend_room());
    - it has a field group's 16 px (1rem) under it, or 4 px where its own
      help line follows, the report editor's Sends and Frequency included
      (they had 4 px);
    - its segments (Start from's three too) are equally wide, side by side
      at a laptop's width and one to a line, as wide as the widest, on a
      phone with doubled text, never breaking a word; each stays inside
      its frame, and the frame inside its fieldset, wherever its longest
      word fits the frame. A choice of four or more options is no pair
      and keeps its own widths: Review one at a time's Stream here, whose
      sample offers all five streams."""
    failures = open_form(page, component_origin, path, width, size)
    found = page.evaluate(PAIRS)
    rem, pairs, days = found["rem"], found["pairs"], found["days"]
    least_pairs, least_days = PAIR_PAGES[path]
    assert len(pairs) >= least_pairs, pairs
    assert len(days) >= least_days, days
    for room in days:
        assert abs(room - 0.25 * rem) <= 0.5, (days, rem)
    for pair in pairs:
        what = (path, pair)
        check_legend_room(rem, pair["head"], what)
        assert abs(pair["under"] - (0.25 if pair["help"] else 1) * rem) < 0.1, what
        segments = pair["segments"]
        if len(segments) > 3:
            continue
        widths = [segment["width"] for segment in segments]
        assert max(widths) - min(widths) <= 0.5, what
        if width == 1366:
            assert len({round(segment["top"]) for segment in segments}) == 1, what
        else:
            lefts = [segment["left"] for segment in segments]
            assert max(lefts) - min(lefts) <= 0.5, what
            tops = [segment["top"] for segment in segments]
            assert tops == sorted(tops) and len(set(map(round, tops))) == len(tops), (
                what
            )
        left, right, inner = pair["frame"]
        if all(segment["needs"] <= inner + 0.5 for segment in segments):
            assert right <= pair["fieldset"] + 0.5, what
            for segment in segments:
                assert segment["left"] >= left - 0.5, what
                assert segment["right"] <= right + 0.5, what
    labels = page.locator("main fieldset.choice-pair > .choice-pair-options > label")
    assert labels.evaluate_all(BROKEN_WORDS) == []
    assert not failures


# Each shown legend over a group of choices that is not a segmented pair,
# by its words: its head (HEAD) over the first shown part after it and its
# "i" (its choices, or the help line or note they start with). Create the
# campaign's choice groups (leader roles, Family groups, Member statuses),
# a series reminder's Apply this edit to and Delete, and Refresh from
# ParishSoft's Basic schedule. A section's heading is no such legend.
LEGENDS = (
    """() => {
  const rem = parseFloat(getComputedStyle(document.documentElement).fontSize);
  const shown = (el) => el && el.getClientRects().length > 0;"""
    + HEAD
    + """
  const groups = ':is(.campaign-form fieldset.choice-group, fieldset.schedule-series,'
    + ' .schedule-delete fieldset, #refresh-schedule fieldset.editor-mode-panel)';
  const legends = [...document.querySelectorAll(`main ${groups} > legend`)]
    .filter((legend) => shown(legend) && !legend.matches('.visually-hidden'))
    .map((legend) => {
      let next = legend.nextElementSibling;
      while (next && (next.matches('.toggletip') || !shown(next))) {
        next = next.nextElementSibling;
      }
      return {words: legend.textContent.trim(), head: head(legend, next)};
    });
  return {rem, legends};
}"""
)
# The pages with such legends, each with the least it must draw: Create
# the campaign's Families in Advanced (Family groups and Member statuses),
# Edit of a series reminder (Apply this edit to and Delete) and Refresh
# from ParishSoft's settings opened in Basic (Basic schedule).
LEGEND_PAGES = {
    "/campaign-create-families-groups-refused": 2,
    "/schedule-edit-series": 2,
    "/refresh-schedule-basic": 1,
}


@pytest.mark.parametrize("width, size", SIZES)
@pytest.mark.parametrize("path", LEGEND_PAGES)
def test_a_legend_stands_4px_over_its_choices(
    page, component_origin, path, width, size
):
    """Every legend over a group of choices stands 4 px (.25rem) over them,
    as a segmented pair's does (decided 2026-12-21, #2804): Create the
    campaign's choice groups, a series reminder's Apply this edit to and
    Delete, and Basic schedule had 8 px. An "i" beside the legend adds at
    most a fraction of a pixel, and one with no room beside it takes the
    line under it (check_legend_room()). Section headings (Campaign's
    module and Families sections, Ministry follow-up's parts) keep their
    step and are not read here."""
    failures = open_form(page, component_origin, path, width, size)
    found = page.evaluate(LEGENDS)
    legends = found["legends"]
    assert len(legends) >= LEGEND_PAGES[path], legends
    for legend in legends:
        check_legend_room(found["rem"], legend["head"], (path, legend))
    assert not failures
