"""sync.js's status lines in a browser: one renderer draws each line from
its controls' reasons and its last outcome (Sync UI spec; UI-R-010,
UI-R-011, UI-R-013, UI-R-022).

The lines here are made on a module's page through window.ParishKitSync,
the API every page script uses, so each rule is checked on its own; the
module pages' and the other pages' own tests check them in use.
"""

import pytest

from .conftest import ENGINES, visit

pytestmark = [
    pytest.mark.parametrize("browser_engine", ENGINES, indirect=True),
    pytest.mark.usefixtures("fake_module"),
]

MODULE = "/modules/fake-module/"
WAIT = "Wait for the current change to finish."

# Two controls sharing a line, and one whose line a page script owns.
PROBE = """() => {
  const box = document.createElement("div");
  box.id = "probe";
  box.innerHTML =
    '<button type="button" id="pa" data-reason-line="pl"></button>' +
    '<button type="button" id="pb" data-reason-line="pl"></button>' +
    '<p class="status-line" id="pl" role="status"></p>' +
    '<button type="button" id="po" data-reason-line="pown"></button>' +
    '<p class="status-line" id="pown" role="status" data-reason-owner></p>';
  document.querySelector(".cf-main").appendChild(box);
}"""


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


def test_a_line_its_page_script_owns_shows_only_its_outcomes(page, app):
    """A line marked data-reason-owner: its control's reasons make it
    unavailable, and only what the owner says is drawn."""
    probe(page, app)
    page.evaluate("window.ParishKitSync.say(document.getElementById('pown'), 'Mine.')")
    page.evaluate(
        "window.ParishKitSync.addReason(document.getElementById('po'), 'wait')"
    )
    assert line(page, "pown") == ["Mine.", "status-line", True]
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
        " document.getElementById('pown'))"
    )
    assert line(page) == [WAIT, "status-line", True]
    assert line(page, "pown") == ["Reverted.", "status-line status-ok", True]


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
    conftest's ``page``). Elsewhere, the line is made after the control,
    as before."""
    app.sign_in(context)
    page = context.new_page()  # not the fixture's: this one breaks the rule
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


def test_a_description_added_for_a_reason_goes_with_it(page, app):
    """A control whose line only its reasons need (a switch's choice) is
    described by the line while it is unavailable, and not once the last
    reason goes; a description the page drew stays (UI-R-013)."""
    probe(page, app)
    page.evaluate(
        "() => { const box = document.getElementById('probe');"
        " box.insertAdjacentHTML('beforeend',"
        " '<input type=radio id=pr data-inplace-status=pl>');"
        " document.getElementById('pa').setAttribute('aria-describedby', 'pl'); }"
    )
    described = "(id) => document.getElementById(id).getAttribute('aria-describedby')"
    for control in ("pr", "pa"):
        run(page, "add", control, "wait")
        assert page.evaluate(described, control) == "pl"
        run(page, "remove", control, "wait")
    assert page.evaluate(described, "pr") is None
    assert page.evaluate(described, "pa") == "pl"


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
        run(page, "remove", "pi", "wait")
        assert page.evaluate(lines) == before + 1
        assert page.evaluate(words) == ""
        assert page.locator("#pi").get_attribute("aria-describedby") is None
