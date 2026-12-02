"""sync.js's status lines in a browser: one renderer draws each line from
its controls' reasons and its last outcome (Sync UI spec; UI-R-010,
UI-R-011, UI-R-013, UI-R-022).

The lines here are made on a module's page through window.ParishKitSync,
the API every page script uses, so each rule is checked on its own; the
module pages' and the other pages' own tests check them in use.
"""

import pytest
from playwright.sync_api import expect

from .conftest import ENGINES, description, expect_console, line_html, visit, where
from .test_axe import WIDTHS
from .test_modules_table_browser import three

pytestmark = [
    pytest.mark.parametrize("browser_engine", ENGINES, indirect=True),
    pytest.mark.usefixtures("fake_module"),
]

MODULE = "/modules/fake-module/"
WAIT = "Wait for the current change to finish."

# Two controls sharing a line (its outcome part live, its reason part
# not), one whose line a page script owns, and a line of its own (pm).
PROBE = (
    """() => {
  const box = document.createElement("div");
  box.id = "probe";
  box.innerHTML =
    '<button type="button" id="pa" data-reason-line="pl"></button>' +
    '<button type="button" id="pb" data-reason-line="pl"></button>' +
    'PARTED' +
    '<button type="button" id="po" data-reason-line="pown"></button>' +
    'OWNED' + 'MOVED';
  document.querySelector(".cf-main").appendChild(box);
}""".replace("PARTED", line_html("pl"))
    .replace("OWNED", line_html("pown", attrs=" data-reason-owner"))
    .replace("MOVED", line_html("pm"))
)


def probe(page, app):
    """The module's page with the probe's controls and lines."""
    visit(page, app.url(MODULE))
    page.evaluate(PROBE)


STEPS = """([script, args]) => {
  const sync = window.ParishKitSync;
  const el = (id) => document.getElementById(id);
  const steps = {
    say: (id, text, kind) => sync.say(el(id), text, kind),
    add: (id, reason, words) => {
      if (words !== undefined) {
        el(id).setAttribute("data-reason-" + reason, words);
      }
      sync.addReason(el(id), reason);
    },
    remove: (id, reason) => sync.removeReason(el(id), reason),
  };
  steps[script](...args);
}"""

LINE = """(id) => {
  const line = document.getElementById(id);
  const drawn = window.ParishKitSync.lineText(line);
  return [line.textContent, line.className, drawn.text === line.textContent];
}"""


def run(page, script, *args):
    """Run one step (say, add or remove) through ParishKitSync on the
    probe's elements, by id."""
    page.evaluate(STEPS, [script, list(args)])


def line(page, id_="pl"):
    """A line's text, its classes and whether the renderer draws exactly
    that (window.ParishKitSync.lineText)."""
    return page.evaluate(LINE, id_)


def test_an_outcome_stays_while_a_change_waits(page, app):
    """The wait of another change comes and goes around an outcome: the
    line says both, then the outcome again (modules spec, M1)."""
    probe(page, app)
    run(page, "say", "pl", "Saved.", "ok")
    run(page, "add", "pa", "wait")
    assert line(page) == ["Saved. " + WAIT, "status-line status-ok", True]
    run(page, "remove", "pa", "wait")
    assert line(page) == ["Saved.", "status-line status-ok", True]


def test_the_controls_next_step_replaces_the_outcome(page, app):
    """Any other change of a control's reasons is its next step (its
    prerequisite, its own request working): the outcome goes, as it
    always has; an outcome said while a reason holds is followed by it."""
    probe(page, app)
    run(page, "say", "pl", "Saved.", "ok")
    run(page, "add", "pa", "prerequisite", "No changes to save.")
    assert line(page) == ["No changes to save.", "status-line", True]
    run(page, "say", "pl", "Saved.", "ok")
    assert line(page) == ["Saved. No changes to save.", "status-line status-ok", True]
    run(page, "remove", "pa", "prerequisite")
    assert line(page) == ["", "status-line", True]
    run(page, "say", "pl", "Saved.", "ok")
    run(page, "add", "pa", "busy", "Saving…")
    assert line(page)[0] == "Saving…"
    assert page.locator("#pl .spinner").count() == 1


def test_a_shared_line_says_its_controls_highest_reason(page, app):
    """Two controls on one line: the line says the highest reason either
    has (REASONS order), whichever changed last."""
    probe(page, app)
    run(page, "add", "pa", "prerequisite", "Tick a row first.")
    run(page, "add", "pb", "wait")
    assert line(page)[0] == WAIT
    run(page, "add", "pa", "prerequisite")
    assert line(page)[0] == WAIT
    run(page, "remove", "pb", "wait")
    assert line(page)[0] == "Tick a row first."
    assert (
        page.evaluate("document.getElementById('pb').getAttribute('aria-disabled')")
        is None
    )
    assert (
        page.evaluate("document.getElementById('pa').getAttribute('aria-disabled')")
        == "true"
    )


def test_a_line_its_page_script_owns_shows_only_what_it_says(page, app):
    """A line marked data-reason-owner: its control's reasons make it
    unavailable, and only what the owner says is drawn, as the line's
    reason: in its reason part, never announced, and the control's
    description."""
    probe(page, app)
    page.evaluate("window.ParishKitSync.say(document.getElementById('pown'), 'Mine.')")
    page.evaluate(
        "window.ParishKitSync.addReason(document.getElementById('po'), 'wait')"
    )
    assert line(page, "pown") == ["Mine.", "status-line", True]
    assert page.locator("#pown-outcome").text_content() == ""
    assert page.locator("#pown-reason").text_content() == "Mine."
    assert description(page, "#po") == ["Mine."]
    assert (
        page.evaluate("document.getElementById('po').getAttribute('aria-disabled')")
        == "true"
    )


def test_an_outcome_moves_with_its_kind_and_leaves_reasons(page, app):
    """moveOutcome takes the outcome (words and kind) to another line; the
    reasons drawn on the first stay there."""
    probe(page, app)
    run(page, "add", "pa", "wait")
    run(page, "say", "pl", "Reverted.", "ok")
    page.evaluate(
        "window.ParishKitSync.moveOutcome(document.getElementById('pl'),"
        " document.getElementById('pm'))"
    )
    assert line(page) == [WAIT, "status-line", True]
    assert line(page, "pm") == ["Reverted.", "status-line status-ok", True]


def test_an_announcement_waits_and_the_words_do_not(page, app):
    """announce repeats a line's words in the page's polite region a
    moment later; the line has its words at once."""
    probe(page, app)
    run(page, "say", "pl", "Saved.", "ok")
    page.evaluate("window.ParishKitSync.announce(document.getElementById('pl'))")
    assert line(page)[0] == "Saved."
    page.wait_for_timeout(200)
    announcer = page.locator("#pk-announcer")
    assert announcer.get_attribute("role") == "status"
    assert announcer.text_content() == "Saved."


def test_only_a_change_in_the_shown_reason_clears_the_outcome(page, app):
    """A reason of lower priority than the one shown, added or taken
    away, changes nothing the person sees, so the outcome stays; a higher
    one is the control's next state, and the outcome goes (review item
    4)."""
    probe(page, app)
    run(page, "add", "pa", "reload", "Reload the page.")
    run(page, "say", "pl", "Saved.", "ok")
    assert line(page)[0] == "Saved. Reload the page."
    run(page, "add", "pa", "prerequisite", "No changes to save.")
    assert line(page)[0] == "Saved. Reload the page."
    run(page, "remove", "pa", "prerequisite")
    assert line(page)[0] == "Saved. Reload the page."
    run(page, "add", "pa", "held", "Finish the other step first.")
    assert line(page)[0] == "Finish the other step first."
    assert line(page)[2]


def test_a_declared_page_never_invents_a_line(context, app):
    """On a page that declares its lines (data-lines-declared, the module
    pages), a control with no line to say why it is unavailable gets no
    invented one: it is unavailable, and the page says on the console
    that its markup is wrong (which every other test fails on, see
    conftest's ``watch``). Elsewhere, the line is made after the control,
    as before."""
    expect_console(context, "ParishKitSync: no status line for lost")
    app.sign_in(context)
    page = context.new_page()
    errors = []
    page.on("console", lambda message: errors.append(message.text))
    visit(page, app.url(MODULE))
    lines = "document.querySelectorAll('.status-line').length"
    before = page.evaluate(lines)
    page.evaluate(
        "() => { const button = document.createElement('button');"
        " button.id = 'lost'; button.type = 'button';"
        " document.querySelector('.cf-main').appendChild(button);"
        " window.ParishKitSync.addReason(button, 'wait'); }"
    )
    assert page.evaluate(lines) == before
    assert page.locator("#lost").get_attribute("aria-disabled") == "true"
    assert [e for e in errors if e.startswith("ParishKitSync: no status line for lost")]
    page.evaluate(
        "() => { const button = document.createElement('button');"
        " button.id = 'elsewhere'; button.type = 'button';"
        " document.body.appendChild(button);"
        " window.ParishKitSync.addReason(button, 'wait'); }"
    )
    assert page.evaluate(lines) == before + 1
    page.close()


def test_a_control_is_described_by_exactly_why_it_is_unavailable(page, app):
    """A control is described by the words that say why it is
    unavailable now, and nothing else (UI-R-013): its prerequisite's
    words, from the line's reason part; another reason's that replaces
    it; the working words of a request out on its line, from the outcome
    part; and once its last reason goes, no description at all, even
    where the page's markup named the line's reason part (pa) or a line
    has words for another control (pb). A page's own description (a help
    paragraph) stays throughout."""
    probe(page, app)
    page.evaluate(
        "() => { const box = document.getElementById('probe');"
        " box.insertAdjacentHTML('beforeend',"
        " '<input type=radio id=pr data-inplace-status=pl aria-describedby=ph>"
        "<p id=ph>Help.</p>');"
        " document.getElementById('pa')"
        ".setAttribute('aria-describedby', 'pl-reason'); }"
    )
    for control in ("pr", "pa"):
        run(page, "add", control, "prerequisite", "Tick a row first.")
        assert description(page, f"#{control}")[0] == "Tick a row first."
        run(page, "add", control, "wait")
        assert description(page, f"#{control}")[0] == WAIT
        run(page, "add", "pb", "busy", "Saving…")
        assert description(page, f"#{control}")[0] == "Saving…"
        assert description(page, "#pb") == ["Saving…"]
        run(page, "remove", "pb", "busy")
        assert description(page, "#pb") == []
        run(page, "remove", control, "wait")
        run(page, "remove", control, "prerequisite")
        run(page, "add", "pb", "prerequisite", "Not this one.")
        assert description(page, "#pb") == ["Not this one."]
        assert description(page, f"#{control}") == (
            ["Help."] if control == "pr" else []
        )
        run(page, "remove", "pb", "prerequisite")
    assert description(page, "#pa") == []
    assert description(page, "#pr") == ["Help."]


def test_an_invented_line_is_cleared_and_used_again(page, app):
    """A control outside a page that declares its lines, with no line of
    its own, gets one made after it (``ensureLine``). When its last reason
    lifts the line is cleared, though the description that linked it has
    gone, and the next reason uses the same line again: lifting and adding
    never leaves a line behind (UI-R-011; review F3)."""
    visit(page, app.url(MODULE))
    page.evaluate(
        "() => { const button = document.createElement('button');"
        " button.id = 'pi'; button.type = 'button';"
        " button.setAttribute('data-reason-wait', 'Wait a moment.');"
        " document.body.appendChild(button); }"
    )
    lines = "document.querySelectorAll('.status-line').length"
    before = page.evaluate(lines)
    words = "() => document.getElementById('pi').nextElementSibling.textContent"
    for _ in range(2):
        run(page, "add", "pi", "wait")
        assert page.evaluate(lines) == before + 1
        assert page.evaluate(words) == "Wait a moment."
        described = page.locator("#pi").get_attribute("aria-describedby")
        assert described and described.startswith("unavailable-reason-")
        assert description(page, "#pi") == ["Wait a moment."]
        run(page, "remove", "pi", "wait")
        assert page.evaluate(lines) == before + 1
        assert page.evaluate(words) == ""
        assert page.locator("#pi").get_attribute("aria-describedby") is None


# ---- A line in two parts (review r9 L4) ---------------------------------------

# Each part's words, whether the line itself is live, and whether the
# reason part is inside a live region.
PARTS = """() => {
  const part = (which) =>
    document.querySelector('#pl [data-line-part="' + which + '"]');
  const live = '[role="status"], [aria-live]';
  return {
    said: part("outcome").textContent,
    why: part("reason").textContent,
    lineLive: document.getElementById("pl").matches(live),
    whyLive: part("reason").closest(live) !== null,
    saidLive: part("outcome").getAttribute("role"),
  };
}"""


def test_a_reason_is_drawn_outside_the_lines_live_region(page, app):
    """An outcome is drawn in the line's outcome part, its live region;
    a reason's words in its reason part, which is not live, after a
    space; the line reads as both. A request's working words are its
    outcome, drawn in the outcome part with the spinner before both
    parts."""
    probe(page, app)
    run(page, "say", "pl", "Saved.", "ok")
    run(page, "add", "pa", "wait")
    parts = page.evaluate(PARTS)
    assert parts == {
        "said": "Saved.",
        "why": " " + WAIT,
        "lineLive": False,
        "whyLive": False,
        "saidLive": "status",
    }
    assert line(page) == ["Saved. " + WAIT, "status-line status-ok", True]
    run(page, "remove", "pa", "wait")
    run(page, "add", "pb", "wait")
    run(page, "add", "pa", "busy", "Saving…")
    parts = page.evaluate(PARTS)
    assert (parts["said"], parts["why"]) == ("Saving…", "")
    assert page.locator("#pl > .spinner").count() == 1


def test_a_reason_coming_and_going_never_redraws_the_outcome(page, app):
    """The outcome part is drawn only when the outcome changes: a reason
    coming and going around it changes nothing in the live region, so a
    screen reader never hears the outcome again for it."""
    probe(page, app)
    run(page, "say", "pl", "Saved.", "ok")
    page.evaluate(
        """() => { window.pkChanges = 0;
        new MutationObserver((records) => { window.pkChanges += records.length; })
          .observe(document.getElementById("pl-outcome"),
            { childList: true, characterData: true, subtree: true }); }"""
    )
    page.evaluate(
        """() => { window.pkReasons = 0;
        new MutationObserver((records) => { window.pkReasons += records.length; })
          .observe(document.getElementById("pl-reason"),
            { childList: true, characterData: true, subtree: true }); }"""
    )
    # Waits: they come and go around an outcome without replacing it
    # (``setReasons``), each with its own words, so the reason part
    # changes three times and the outcome part never.
    run(page, "add", "pa", "wait")
    run(page, "add", "pb", "wait", "Wait for the import to finish.")
    run(page, "remove", "pa", "wait")
    assert line(page)[0] == "Saved. Wait for the import to finish."
    run(page, "remove", "pb", "wait")
    page.evaluate("() => new Promise((done) => setTimeout(done))")
    assert page.evaluate("window.pkChanges") == 0
    assert page.evaluate("window.pkReasons") > 0
    assert line(page)[0] == "Saved."


# A control the server drew unavailable for its prerequisite, its line
# with an outcome the server drew too (a request answered without
# JavaScript), as a page would render them before sync.js starts.
DRAWN = (
    '<button type="button" id="pq" aria-disabled="true"'
    ' data-unavailable="prerequisite" data-reason-line="ql"'
    ' aria-describedby="ql-reason"></button>'
    '<p class="status-line status-ok" id="ql" data-line-parts>'
    '<span class="status-words">'
    '<span id="ql-outcome" data-line-part="outcome" role="status">Saved.</span>'
    '<span id="ql-reason" data-line-part="reason"> No changes to save.</span>'
    "</span></p>"
)


def test_a_drawn_prerequisite_is_the_words_in_its_reason_part(page, app):
    """The words a control's prerequisite comes back with, once a higher
    reason lifts, are the ones the server drew in its line's reason part,
    never its outcome's with them (review r10 verification LOW 5); the
    control is described by them alone."""
    page.route(
        "**" + MODULE,
        lambda route: route.fulfill(
            response=(answer := route.fetch()),
            body=answer.text().replace("</main>", DRAWN + "</main>", 1),
        ),
    )
    visit(page, app.url(MODULE))
    page.unroute("**" + MODULE)
    pq = page.locator("#pq")
    expect(pq).to_have_attribute("data-reason-prerequisite", "No changes to save.")
    assert description(page, "#pq") == ["No changes to save."]
    run(page, "add", "pq", "wait")
    assert description(page, "#pq") == [WAIT]
    run(page, "remove", "pq", "wait")
    assert page.locator("#ql-reason").text_content().strip() == "No changes to save."
    assert description(page, "#pq") == ["No changes to save."]


# The line's mark (its spinner or icon) is the one kept from before.
SAME_MARK = """() => {
  const marks = document.querySelectorAll("#pl > .spinner, #pl > .icon");
  return marks.length === 1 && marks[0] === window.pkMark;
}"""
KEEP_MARK = """() => {
  window.pkMark = document.querySelector("#pl > .spinner, #pl > .icon");
}"""


def test_a_lines_mark_is_made_once_for_its_kind(page, app):
    """The spinner, or an icon, is the line's own, made once for its kind:
    a reason coming and going while a request works, or its working words
    changing ("Still saving…"), never makes the spinner again, so it never
    starts its turn over; an outcome of the same kind keeps its icon
    (review r10 verification LOW 2). A new kind brings a new mark."""
    probe(page, app)
    run(page, "add", "pa", "busy", "Saving…")
    page.evaluate(KEEP_MARK)
    run(page, "add", "pb", "wait")
    page.evaluate(
        "() => { const pa = document.getElementById('pa');"
        " pa.setAttribute('data-reason-busy', 'Still saving…');"
        " window.ParishKitSync.addReason(pa, 'busy'); }"
    )
    run(page, "remove", "pb", "wait")
    assert page.locator("#pl").text_content() == "Still saving…"
    assert page.evaluate(SAME_MARK)
    run(page, "remove", "pa", "busy")
    run(page, "say", "pl", "Saved.", "ok")
    page.evaluate(KEEP_MARK)
    assert page.locator("#pl > .icon").count() == 1
    run(page, "add", "pb", "wait")
    run(page, "say", "pl", "Saved again.", "ok")
    run(page, "remove", "pb", "wait")
    assert page.evaluate(SAME_MARK)
    run(page, "say", "pl", "Not saved.", "error")
    assert page.locator("#pl > .icon").count() == 1
    assert not page.evaluate(SAME_MARK)


def test_reason_words_in_a_live_region_are_said_on_the_console(context, app):
    """A line whose reason part is inside a live region (the line itself
    made live) gets a control's reason: sync.js still draws it, and says
    on the console that the page's markup is wrong (which every other
    browser test fails on)."""
    expect_console(context, "ParishKitSync: reason words in a live region on plive")
    app.sign_in(context)
    page = context.new_page()
    errors = []
    page.on("console", lambda message: errors.append(message.text))
    visit(page, app.url(MODULE))
    page.evaluate(
        """(line) => { const box = document.querySelector(".cf-main");
        box.insertAdjacentHTML("beforeend",
          '<button type="button" id="plc" data-reason-line="plive"></button>' + line);
        window.ParishKitSync.addReason(document.getElementById("plc"), "wait"); }""",
        line_html("plive", attrs=' role="status"'),
    )
    assert page.locator("#plive").text_content() == WAIT
    assert [e for e in errors if e.startswith("ParishKitSync: reason words in a live")]
    page.close()


def test_a_line_without_its_parts_is_never_drawn(context, app):
    """A status line in one part (as lines were before review r9 L4) is
    never drawn: its words are nowhere, rather than in a live region or
    over what the page drew, and sync.js says on the console that the
    page's markup is wrong (which every other browser test fails on)."""
    expect_console(context, "ParishKitSync: a status line without its two parts: plone")
    app.sign_in(context)
    page = context.new_page()
    errors = []
    page.on("console", lambda message: errors.append(message.text))
    visit(page, app.url(MODULE))
    page.evaluate(
        """() => { const box = document.querySelector(".cf-main");
        box.insertAdjacentHTML("beforeend",
          '<button type="button" id="ponc" data-reason-line="plone"></button>' +
          '<p class="status-line" id="plone"></p>');
        window.ParishKitSync.addReason(document.getElementById("ponc"), "wait");
        window.ParishKitSync.say(document.getElementById("plone"), "Saved.", "ok"); }"""
    )
    assert page.locator("#plone").text_content() == ""
    assert page.locator("#plone").get_attribute("class") == "status-line"
    assert [e for e in errors if e.startswith("ParishKitSync: a status line without")]
    page.close()


# ---- Two parts move nothing (review r9 L4; UI-R-011) ---------------------------

# (the line, its control, how its page is opened): the form's line, a
# confirm dialog's line and the switch's, as the module page draws them.
REAL_LINES = {
    "form": ("#cf-status", "#cf-save"),
    "dialog": ("#ct-dialog-status-rules", "#ct-dialog-go-rules"),
    "switch": ("#switch-status-fake-module", "#switch-fake-module-off"),
}

# Each state a line goes through, set through sync.js's API on its
# control (``c``) and line (``l``).
STATES = {
    "outcome": "sync.say(l, 'Saved.', 'ok')",
    "outcome and reason": "sync.say(l, 'Saved.', 'ok'); sync.addReason(c, 'wait')",
    "reason": "sync.addReason(c, 'wait')",
    "working": "c.setAttribute('data-reason-busy', 'Saving…');"
    " sync.addReason(c, 'busy')",
}

SET = """([line, control, code]) => {
  const sync = window.ParishKitSync;
  const l = document.querySelector(line), c = document.querySelector(control);
  new Function("sync", "l", "c", code)(sync, l, c);
}"""

# The line drawn in one part, as before review r9 L4: its icon or spinner,
# then its words as one text (the test's own write; the trip-wire lets a
# test write).
ONE_PART = """(selector) => {
  const line = document.querySelector(selector);
  const mark = line.querySelector(":scope > .icon, :scope > .spinner");
  const words = line.textContent;
  line.removeAttribute("data-line-parts");
  line.textContent = "";
  if (mark) line.appendChild(mark);
  line.appendChild(document.createTextNode(words));
}"""

# The line's height and the reserved one (its min-height).
HEIGHTS = """(selector) => {
  const line = document.querySelector(selector);
  return [line.getBoundingClientRect().height,
          parseFloat(getComputedStyle(line).minHeight)];
}"""

# The first element drawn after the line in the page (what would move).
NEXT = """(selector) => {
  let el = document.querySelector(selector);
  while (el) {
    let next = el.nextElementSibling;
    while (next && !next.getClientRects().length) next = next.nextElementSibling;
    if (next) {
      next.setAttribute("data-pk-next", "");
      return true;
    }
    el = el.parentElement;
  }
  return false;
}"""


def show_line(page, app, which):
    """The module page (its three rules) with ``which`` line on show, a
    row's Delete dialog open for the dialog's; marks what follows it."""
    visit(page, app.url(MODULE))
    if which == "dialog":
        page.get_by_role("button", name="Delete readers@example.org").click()
        expect(page.locator("#ct-dialog-rules")).to_be_visible()
    assert page.evaluate(NEXT, REAL_LINES[which][0])


@pytest.mark.parametrize("width", WIDTHS)
@pytest.mark.parametrize("which", list(REAL_LINES))
def test_a_lines_two_parts_move_nothing(browser_engine, app, which, width):
    """The form's line, a confirm dialog's and the switch's, at 1440 and
    320 px: in every state (an outcome, an outcome and a reason, a
    reason, working words) the line in two parts is exactly as tall, and
    what follows it exactly where, as the same words drawn in one part
    (as before review r9 L4); its reserved height holds both parts filled,
    so it is exactly that tall in every state, and whatever fills or
    empties a part, neither the line nor anything after it moves
    (UI-R-011; review r10 Run 1: the module page's switch moved along its
    header as its words grew)."""
    line, control = REAL_LINES[which]
    context = browser_engine.new_context(
        viewport={"width": width, "height": 900}, reduced_motion="reduce"
    )
    app.sign_in(context)
    page = context.new_page()
    three()
    try:
        show_line(page, app, which)
        still = [line, "[data-pk-next]"]
        first = where(page, still)
        reserved = page.evaluate(HEIGHTS, line)
        assert reserved[0] >= reserved[1] > 0
        for state, code in STATES.items():
            show_line(page, app, which)
            page.evaluate(SET, [line, control, code])
            two = (where(page, still), page.evaluate(HEIGHTS, line))
            assert abs(two[1][0] - reserved[0]) < 0.5, state  # both parts fit
            assert two[0] == first, state  # nothing moved
            page.evaluate(ONE_PART, line)
            one = (where(page, still), page.evaluate(HEIGHTS, line))
            assert two == one, state
    finally:
        context.close()
