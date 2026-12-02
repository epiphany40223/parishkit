"""The runtime trip-wire itself (tripwire.js, added to every context by
conftest.py): a script other than sync.js that writes a status line or
makes a control unavailable is said on the console, however it reached
the element; sync.js's own writes, and a test's, are not.

The offending script is a page script served from the page's own origin
(``/pk-probe.js``, answered by the test), as a component would be.
"""

import pytest

from .conftest import ENGINES, expect_console, visit
from .test_modules_browser import until

pytestmark = [
    pytest.mark.parametrize("browser_engine", ENGINES, indirect=True),
    pytest.mark.usefixtures("fake_module"),
]

MODULE = "/modules/fake-module/"
TRIPPED = "ParishKitSync: tripwire:"

# A control and its line, drawn in two parts, made by the test.
PROBE = """() => {
  const box = document.createElement("div");
  box.id = "probe";
  box.innerHTML =
    '<button type="button" id="pa" data-reason-line="pl"></button>' +
    '<p class="status-line" id="pl" data-line-parts>' +
    '<span id="pls" class="status-words">' +
    '<span id="pl-outcome" data-line-part="outcome" role="status"></span>' +
    '<span id="pl-reason" data-line-part="reason"></span></span></p>' +
    '<p id="plain"></p>';
  document.querySelector(".cf-main").appendChild(box);
}"""

# Each forbidden write, as a page script would make it: the line reached
# through an alias the static check can't follow.
WRITES = {
    "textContent": 'el.textContent = "x";',
    "inner span": 'el.firstChild.textContent = "x";',
    "innerHTML": 'el.innerHTML = "<b>x</b>";',
    "append": 'el.append("x");',
    "appendChild": 'el.appendChild(document.createTextNode("x"));',
    "className": 'el.className = "status-line status-ok";',
    "class attribute": 'el.setAttribute("class", "status-line");',
    "classList": 'el.classList.add("status-ok");',
    "outcome": 'el.setAttribute("data-outcome", "Saved.");',
    "dataset outcome": 'el.dataset.outcome = "Saved.";',
    "aria-disabled": 'button.setAttribute("aria-disabled", "true");',
    "toggled aria-disabled": 'button.toggleAttribute("aria-disabled", true);',
    "ariaDisabled": 'button.ariaDisabled = "true";',
    "shown reason": 'button.dataset.shownReason = "busy";',
    "text node": 'el.firstChild.appendChild(document.createTextNode("")); '
    'el.firstChild.lastChild.data = "x";',
    # Through a built-in that calls back (its frame, between the write and
    # the script, has no address in any engine).
    "through a built-in": '[el].forEach(function (line) { line.textContent = "x"; });',
    # The line's parts, each found by a computed id.
    "outcome part": 'document.getElementById(["pl", "outcome"].join("-"))'
    '.textContent = "x";',
    "reason part": 'document.getElementById(["pl", "reason"].join("-")).append("x");',
    "reason part's text": 'document.getElementById(["pl", "reason"].join("-"))'
    '.appendChild(document.createTextNode("x"));',
}


def run_script(page, body):
    """Runs ``body`` as a page script from the page's origin, with ``el``
    the probe's line and ``button`` its control (found by a computed id,
    so no lookup names them)."""
    source = (
        'var el = document.getElementById(["p", "l"].join(""));'
        'var button = document.getElementById(["p", "a"].join(""));' + body
    )
    page.route(
        "**/pk-probe.js",
        lambda route: route.fulfill(
            status=200, content_type="text/javascript", body=source
        ),
    )
    page.evaluate(
        "() => new Promise((done) => { const s = document.createElement('script');"
        " s.src = '/pk-probe.js'; s.onload = done; document.head.appendChild(s); })"
    )


def messages(page):
    """Every trip-wire message the page said, from now on."""
    said = []
    page.on("console", lambda m: m.text.startswith(TRIPPED) and said.append(m.text))
    return said


@pytest.mark.parametrize("write", list(WRITES))
def test_a_page_scripts_write_trips_the_wire(page, app, write):
    """Each forbidden write by a page script, through an alias, is said
    on the console, naming the script and the element."""
    expect_console(page.context, TRIPPED)
    visit(page, app.url(MODULE))
    page.evaluate(PROBE)
    said = messages(page)
    run_script(page, WRITES[write])
    until(page, lambda: said)
    assert "pk-probe.js" in said[0]
    assert "#pl" in said[0] or "#pa" in said[0] or "#pls" in said[0]


def test_sync_js_and_the_tests_own_writes_do_not(page, app):
    """sync.js's writes (an outcome said, a reason added and lifted,
    through the API a page script calls), a test's own, and a page
    script's write to an element that is no line, are not problems."""
    visit(page, app.url(MODULE))
    page.evaluate(PROBE)
    said = messages(page)
    run_script(
        page,
        "var sync = window.ParishKitSync; sync.say(el, 'Saved.', 'ok');"
        "sync.addReason(button, 'wait'); sync.removeReason(button, 'wait');"
        "document.getElementById('plain').textContent = 'fine';",
    )
    page.evaluate("document.getElementById('pl').textContent = 'a test may'")
    page.wait_for_timeout(100)
    assert said == []
