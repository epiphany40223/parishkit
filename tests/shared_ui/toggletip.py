"""Browser checks of the shared "i" toggletip (#2610, UI-R-005).

The page, ``toggletip.html``, is static and belongs to no product. Each
product's browser job runs every check here in each of its engines, through a
thin test file (``tests/<product>/browser/test_toggletip*.py``) that passes
its own browser and its own pinned axe-core. This package imports no product.
"""

import contextlib
import sys
from html.parser import HTMLParser
from pathlib import Path

import parishkit.ui

HERE = Path(__file__).parent
STATIC = Path(parishkit.ui.__file__).parent / "static"
ORIGIN = "http://toggletip.test"
# Every widest and narrowest width UI-A-002 and the component rules name.
WIDTHS = (320, 641, 700, 760, 1440)
SCHEMES = ("light", "dark")
# A product's own policy or stricter (UI-S-001).
CSP = (
    "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; "
    "base-uri 'none'; form-action 'none'"
)
TYPES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".svg": "image/svg+xml",
}
# Counts listeners on the document and window, and what the live region says.
PROBE = """(() => {
  const listeners = new Map();
  window.listenerCount = () => [...listeners.values()].reduce((a, b) => a + b, 0);
  for (const target of [document, window]) {
    const {addEventListener: add, removeEventListener: remove} = target;
    const key = (type, f, o) => [type, f, Boolean(o && (o === true || o.capture))];
    const entries = [];
    const at = (k) => entries.findIndex((e) => e.every((v, i) => v === k[i]));
    target.addEventListener = function (type, f, o) {
      if (at(key(type, f, o)) < 0) entries.push(key(type, f, o));
      listeners.set(target, entries.length);
      return add.call(target, type, f, o);
    };
    target.removeEventListener = function (type, f, o) {
      const found = at(key(type, f, o));
      if (found >= 0) entries.splice(found, 1);
      listeners.set(target, entries.length);
      return remove.call(target, type, f, o);
    };
  }
  window.heard = [];
  window.violations = [];
  document.addEventListener("securitypolicyviolation",
    (event) => window.violations.push(event.violatedDirective));
  document.addEventListener("DOMContentLoaded", () => {
    new MutationObserver((records) => {
      const live = (node) => (node.nodeType === 1 ? node : node.parentElement)
        ?.closest("[aria-live], [role=status], [role=alert], output");
      for (const record of records) {
        if (record.type === "childList" && live(record.target)) {
          for (const node of record.addedNodes) window.heard.push(node.textContent);
        }
      }
    }).observe(document, {subtree: true, childList: true});
  });
})()"""
AXE_RUN = """async () => (await axe.run(document, {
    runOnly: {type: 'tag',
              values: ['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa', 'wcag22aa']}
})).violations.map(({id, nodes}) => ({id, targets: nodes.map(n => n.target)}))"""


# ---- The markup contract --------------------------------------------------


class Elements(HTMLParser):
    """Every element of a page, with its attributes and its ``aria-label`` or
    text, enough for ``contract_problems``."""

    # What announces changes inside it, unless it says aria-live="off".
    LIVE = {"status", "alert", "log", "timer", "marquee"}
    VOID = {"area", "base", "br", "col", "hr", "img", "input", "link", "meta"}

    def __init__(self, html):
        super().__init__()
        self.found, self.stack = [], []
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        element = {"tag": tag, "attrs": dict(attrs), "text": ""}
        element["parents"] = list(self.stack)
        self.found.append(element)
        if tag not in self.VOID:
            self.stack.append(element)

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag not in self.VOID:
            self.stack.pop()

    def handle_endtag(self, tag):
        # An end tag that nothing opened closes nothing.
        if any(each["tag"] == tag for each in self.stack):
            while self.stack.pop()["tag"] != tag:
                pass

    def handle_data(self, data):
        for element in self.stack:
            element["text"] += data


def is_live(element):
    """Whether a change inside the element is announced."""
    attrs = element["attrs"]
    if "aria-live" in attrs:
        return attrs["aria-live"] != "off"
    return element["tag"] == "output" or attrs.get("role") in Elements.LIVE


def next_sibling(elements, element):
    """The element right after it, with the same parent, or None."""
    depth = len(element["parents"])
    for each in elements[elements.index(element) + 1 :]:
        if len(each["parents"]) <= depth:
            return each if len(each["parents"]) == depth else None
    return None


def contract_problems(html):
    """List what in a page breaks the toggletip's markup contract
    (docs/specs/ui-conventions/spec.md, Family components)."""
    elements = Elements(html).found
    problems, by_id = [], {}
    for each in elements:
        by_id.setdefault(each["attrs"].get("id"), []).append(each)
        for name in each["attrs"]:
            if name == "style" or name.startswith("on"):
                problems.append(f"{each['tag']}: {name} attribute (UI-S-001)")
    controlled = set()
    for button in (e for e in elements if "data-tip-toggle" in e["attrs"]):
        attrs = button["attrs"]
        target = attrs.get("aria-controls")
        if button["tag"] != "button" or attrs.get("type") != "button":
            problems.append(f"{target}: not a <button type=button>")
        if "tip-toggle" not in (attrs.get("class") or "").split():
            problems.append(f"{target}: no tip-toggle class")
        if attrs.get("aria-expanded") != "false":
            problems.append(f"{target}: aria-expanded is not false")
        if not (attrs.get("aria-label") or button["text"].strip()):
            problems.append(f"{target}: the button has no name")
        if any(each["tag"] == "label" for each in button["parents"]):
            problems.append(f"{target}: the button is in a label")
        notes = by_id.get(target, []) if target else []
        if len(notes) != 1 or target in controlled:
            problems.append(f"{target}: aria-controls names no note of its own")
            continue
        controlled.add(target)
        (note,) = notes
        if "hidden" not in note["attrs"]:
            problems.append(f"{target}: the note is not hidden")
        if "tip-note" not in (note["attrs"].get("class") or "").split():
            problems.append(f"{target}: no tip-note class")
        if not note["text"].strip():
            problems.append(f"{target}: the note is empty")
        if {"aria-live", "role"} & set(note["attrs"]):
            problems.append(f"{target}: the note has a role or is live")
        if next_sibling(elements, button) is not note:
            problems.append(f"{target}: the note does not directly follow its button")
        if any(is_live(each) for each in [*button["parents"], *note["parents"]]):
            problems.append(f"{target}: in a live region")
        around = [each["attrs"].get("id") for each in note["parents"]]
        for word in (attrs.get("aria-describedby") or "").split():
            if word in (target, *around):
                problems.append(f"{target}: the note describes its own button")
    for note in elements:
        name = note["attrs"].get("id")
        classes = (note["attrs"].get("class") or "").split()
        if "tip-note" in classes and name not in controlled:
            problems.append(f"{name}: a note with no button")
    return problems


# ---- The page -------------------------------------------------------------


def answer(route):
    """Serve the page, its stylesheets and the family's files; nothing else."""
    path = route.request.url.removeprefix(ORIGIN).partition("?")[0]
    allowed = {
        "/": HERE / "toggletip.html",
        "/accent.css": HERE / "accent.css",
        **{
            f"/parishkit/{name}": STATIC / "parishkit" / name
            for name in (
                "parishkit.css",
                "comfortable.css",
                "toggletip.css",
                "toggletip.js",
                "icons.svg",
            )
        },
    }
    if path not in allowed:
        route.fulfill(status=404, body="")
        return
    file = allowed[path]
    route.fulfill(
        body=file.read_bytes(),
        content_type=TYPES[file.suffix],
        headers={"Content-Security-Policy": CSP},
    )


@contextlib.contextmanager
def opened(browser, *, width=1440, height=900, script="", **options):
    """The check page in a context of its own; fails on any page error."""
    context = browser.new_context(
        viewport={"width": width, "height": height},
        reduced_motion=options.pop("reduced_motion", "no-preference"),
        **options,
    )
    try:
        context.route(f"{ORIGIN}/**", answer)
        page = context.new_page()
        page.set_default_timeout(10_000)
        problems = []
        page.on("pageerror", lambda error: problems.append(str(error)))
        page.add_init_script(script + PROBE)
        page.goto(f"{ORIGIN}/")
        assert page.evaluate("document.documentElement.hasAttribute('data-tips')")
        yield page
        assert problems == []
        assert page.evaluate("window.violations") == []
    finally:
        context.close()


def until(page, script, arg=None):
    """Wait for the script to be true, asked from here: wait_for_function
    asks in the page with eval, which the policy refuses (#1155)."""
    for _ in range(200):
        if page.evaluate(script, arg):
            return
        page.wait_for_timeout(50)
    raise AssertionError(f"never true: {script}")


def tab(page, back=False):
    """Press Tab (or Shift+Tab). WebKit on macOS skips links and, going back,
    buttons, as Safari does by default; there Option reaches them (#1043)."""
    webkit = page.context.browser.browser_type.name == "webkit"
    key = "Shift+Tab" if back else "Tab"
    page.keyboard.press(f"Alt+{key}" if webkit and sys.platform == "darwin" else key)


def toggle(page, name):
    """The button of the tip ``name``."""
    return page.locator(f'[aria-controls="{name}-tip"]')


def is_open(page, name):
    """Whether the tip ``name`` is open; its state, note and popover agree."""
    shown = page.locator(f"#{name}-tip").is_visible()
    expanded = toggle(page, name).get_attribute("aria-expanded")
    assert expanded == ("true" if shown else "false"), name
    return shown


def focused(page):
    """What has focus: an id, or the name of a tip's button."""
    return page.evaluate("""() => document.activeElement.id
        || document.activeElement.getAttribute('aria-controls')
        || document.activeElement.tagName""")


def heard(page):
    """What live regions have said, without what emptied them."""
    return [text for text in page.evaluate("window.heard") if text]


def count_open(page):
    """How many notes show."""
    return page.locator(".tip-note:visible").count()


def box(page, name):
    """The note's box, in viewport pixels."""
    return page.locator(f"#{name}-tip").bounding_box()


def in_viewport(page, name):
    """The note is whole: inside the viewport, with nothing cut off."""
    at = box(page, name)
    # The root's own width leaves out a reserved scrollbar gutter, which
    # clientWidth counts while no scrollbar is drawn in it.
    width, height = page.evaluate(
        "(() => { const root = document.documentElement;"
        " return [root.offsetWidth, root.clientHeight]; })()"
    )
    assert at["x"] >= 0 and at["x"] + at["width"] <= width + 0.5, (name, at)
    assert at["y"] >= 0 and at["y"] + at["height"] <= height + 0.5, (name, at)
    assert page.locator(f"#{name}-tip").evaluate(
        "n => n.scrollWidth <= n.clientWidth && n.scrollHeight <= n.clientHeight"
    ), name


def on_top(page, name):
    """Nothing is drawn over the note: every point sampled in it is its own."""
    at = box(page, name)
    covered = page.evaluate(
        """([id, x, y, w, h]) => {
            const note = document.getElementById(id), out = [];
            for (const fx of [.05, .25, .5, .75, .95]) {
              for (const fy of [.1, .5, .9]) {
                const hit = document.elementFromPoint(x + w * fx, y + h * fy);
                if (!note.contains(hit)) out.push([fx, fy, hit && hit.tagName]);
              }
            }
            return out;
        }""",
        [f"{name}-tip", at["x"], at["y"], at["width"], at["height"]],
    )
    assert covered == [], name


def layout(page):
    """Every element's box but the notes' and the live region's, and the
    page's scroll sizes and positions."""
    return page.evaluate("""() => [
        ...[...document.querySelectorAll('body *')]
          .filter((e) => !e.closest('.tip-note, [data-tip-said]'))
          .map((e) => {
            const r = e.getBoundingClientRect();
            return [e.tagName, e.id, r.x, r.y, r.width, r.height,
                    e.scrollWidth, e.scrollHeight, e.scrollLeft, e.scrollTop];
          }),
        [scrollX, scrollY, document.documentElement.scrollWidth,
         document.documentElement.scrollHeight],
    ]""")


def wait_closed(page, name):
    """Wait for the tip to close itself: an observer does it, a frame after
    what it saw (a closing dialog hides the note before that)."""
    until(
        page,
        "(id) => document.querySelector(`[aria-controls=${id}]`)"
        ".getAttribute('aria-expanded') === 'false'",
        f"{name}-tip",
    )
    assert not is_open(page, name)


# ---- The checks -----------------------------------------------------------


def check_opens_by_press_and_is_said_once(browser):
    """A press opens and closes the note; its words are said once, by the one
    live region, and leave it; the note is never itself live."""
    with opened(browser) as page:
        regions = page.locator("[aria-live], [role=status], [role=alert], output")
        assert regions.count() == 1
        toggle(page, "sender").click()
        assert is_open(page, "sender")
        assert focused(page) == "sender-tip"
        assert heard(page) == ["Shown as the From name."]
        assert regions.count() == 1
        until(page, "document.querySelector('[data-tip-said]').textContent === ''")
        assert is_open(page, "sender")
        toggle(page, "sender").click()
        assert not is_open(page, "sender")
        assert focused(page) == "sender-tip"
        assert heard(page) == ["Shown as the From name."]
        # A press that does not focus the button (as in Safari, or by
        # assistive technology) still leaves focus on it, opening and closing.
        for opens in (True, False):
            page.evaluate("document.activeElement.blur()")
            toggle(page, "sender").evaluate("(button) => button.click()")
            assert is_open(page, "sender") is opens
            assert focused(page) == "sender-tip"
        page.evaluate("window.heard.pop()")
        # Open again: said again, once. Another tip: only its own words.
        toggle(page, "sender").click()
        toggle(page, "search").click()
        assert not is_open(page, "sender") and is_open(page, "search")
        words = heard(page)
        assert words[:2] == ["Shown as the From name."] * 2
        assert len(words) == 3 and words[2].startswith("Finds records")
        # A closed note says nothing more.
        page.keyboard.press("Escape")
        assert page.locator("[data-tip-said]").text_content() == ""
        assert heard(page) == words


def check_opens_by_keyboard_and_escape_closes(browser):
    """Enter and Space open and close; Escape closes; focus never moves."""
    with opened(browser) as page:
        toggle(page, "sender").focus()
        for key in ("Enter", "Space"):
            page.keyboard.press(key)
            assert is_open(page, "sender"), key
            page.keyboard.press(key)
            assert not is_open(page, "sender"), key
        # The Escape that closes it is its own; with nothing open, the page's.
        page.evaluate("""() => document.addEventListener('keydown',
            (event) => { window.escaped = event.key; })""")
        page.keyboard.press("Enter")
        page.keyboard.press("Escape")
        assert not is_open(page, "sender")
        assert focused(page) == "sender-tip"
        assert page.evaluate("window.escaped") == "Enter"
        page.keyboard.press("Escape")
        assert page.evaluate("window.escaped") == "Escape"


def check_hover_and_focus_alone_never_open(browser):
    """Only a press or a key opens it."""
    with opened(browser) as page:
        toggle(page, "sender").hover()
        toggle(page, "sender").focus()
        page.wait_for_timeout(300)
        assert count_open(page) == 0
        assert heard(page) == []


def check_a_press_outside_closes_and_goes_on(browser):
    """A press on a field closes the note and gives the field focus; one on
    the page's background closes it."""
    with opened(browser) as page:
        toggle(page, "sender").click()
        page.locator("h1").click()
        assert not is_open(page, "sender")
        toggle(page, "total").click()
        page.locator("#search").click()
        assert not is_open(page, "total")
        assert focused(page) == "search"
        # The press does what it does anyway: one press, not two.
        page.evaluate("""() => document.getElementById('open-dialog')
            .addEventListener('click', () => { window.presses = 1; })""")
        toggle(page, "total").click()
        page.locator("#open-dialog").click()
        assert not is_open(page, "total")
        assert page.evaluate("window.presses") == 1


def check_a_drag_or_a_scrolling_finger_keeps_it_open(browser):
    """Selecting the note's words and ending outside it leaves the note open.
    A press the browser cancels (a finger scrolling the page) is forgotten,
    so a pointerup after it closes nothing."""
    with opened(browser) as page:
        toggle(page, "search").click()
        at = box(page, "search")
        page.mouse.move(at["x"] + 20, at["y"] + 20)
        page.mouse.down()
        page.mouse.move(at["x"] + at["width"] + 60, at["y"] + at["height"] + 60)
        page.mouse.up()
        assert is_open(page, "search")
        page.evaluate("""() => {
            const at = document.querySelector('h1');
            for (const type of ['pointerdown', 'pointercancel', 'pointerup']) {
              const init = {bubbles: true, isPrimary: true};
              at.dispatchEvent(new PointerEvent(type, init));
            }
        }""")
        assert is_open(page, "search")


# Sends a tap as pointer events alone, as iPhone and iPad Safari send a tap
# on plain text (no click follows): ``types`` at ``target``, from the primary
# pointer or not, and with a mouse's main button (0) unless ``button`` says.
TAP = """([target, types, primary, button = 0]) => {
    const at = document.querySelector(target);
    for (const type of types) {
      const init = {bubbles: true, isPrimary: primary, button};
      at.dispatchEvent(new PointerEvent(type, init));
    }
}"""
PRESS = ["pointerdown", "pointerup"]


def check_a_tap_with_no_click_closes(browser):
    """A tap outside, or on the note, closes it though no click follows it
    (#2706, #2727). Focus stays where it was. A press the browser cancels (a
    finger scrolling the page) is forgotten, so a pointerup after it closes
    nothing, and a second finger's press, a second finger lifting while the
    first is down, or a right or middle mouse button closes nothing. A note
    that is itself focusable is still the note."""
    with opened(browser) as page:
        toggle(page, "sender").click()
        page.evaluate(TAP, ["h1", ["pointerdown"], True])
        page.evaluate(TAP, ["h1", PRESS, False])
        assert is_open(page, "sender")
        page.evaluate(TAP, ["h1", ["pointercancel"], True])
        for number, name in ((1, "middle"), (2, "right")):
            for target in ("h1", "#sender-tip"):
                page.evaluate(TAP, [target, PRESS, True, number])
                assert is_open(page, "sender"), (name, target)
                page.locator(target).click(button=name)
                assert is_open(page, "sender"), (name, target)
        # A real press may have selected a word and focused <main>.
        page.evaluate("getSelection().removeAllRanges()")
        toggle(page, "sender").focus()
        for target in ("h1", "#sender-tip"):
            cancelled = ["pointerdown", "pointercancel", "pointerup"]
            page.evaluate(TAP, [target, cancelled, True])
            assert is_open(page, "sender"), target
            page.evaluate(TAP, [target, PRESS, False])
            assert is_open(page, "sender"), target
            page.evaluate(TAP, [target, PRESS, True])
            assert not is_open(page, "sender"), target
            assert focused(page) == "sender-tip", target
            toggle(page, "sender").click()
        # A press that begins on the note and ends outside it is neither.
        page.evaluate(TAP, ["#sender-tip", ["pointerdown"], True])
        page.evaluate(TAP, ["#sender", ["pointerup"], True])
        assert is_open(page, "sender")
        page.evaluate("document.getElementById('sender-tip').tabIndex = -1")
        page.evaluate(TAP, ["#sender-tip", PRESS, True])
        assert not is_open(page, "sender")


def check_a_press_on_the_note_closes_unless_selecting(browser):
    """A click on the note's words closes it, and a drag that selects some of
    them keeps it open (Stewardship's rule, both products: #2727). Its link
    still goes where it goes; its click (not a press with no click) closes
    the note too."""
    with opened(browser) as page:
        toggle(page, "search").click()
        page.locator("#search-tip").click()
        assert not is_open(page, "search")
        toggle(page, "search").click()
        at = box(page, "search")
        middle = at["y"] + at["height"] / 2
        page.mouse.move(at["x"] + 12, middle)
        page.mouse.down()
        page.mouse.move(at["x"] + at["width"] - 12, middle, steps=5)
        page.mouse.up()
        assert page.evaluate("!getSelection().isCollapsed")
        assert is_open(page, "search")
        # With words selected, a press with no click on them leaves it open.
        # A click on them closes it when the selection is gone as the click
        # comes, as Stewardship's does. Chromium and WebKit clear it only
        # after the click, so there the first click keeps it open and the
        # next one closes it.
        page.evaluate(TAP, ["#search-tip", PRESS, True])
        assert is_open(page, "search")
        page.evaluate("""() => document.addEventListener('click', () => {
            window.selected = !getSelection().isCollapsed;
        }, {capture: true, once: true})""")
        page.mouse.click(at["x"] + at["width"] / 2, middle)
        assert is_open(page, "search") is page.evaluate("window.selected")
        if is_open(page, "search"):
            page.mouse.click(at["x"] + at["width"] / 2, middle)
        assert not is_open(page, "search")
        toggle(page, "search").click()
        page.evaluate("getSelection().removeAllRanges()")
        page.evaluate(TAP, ["#search-tip", PRESS, True])
        assert not is_open(page, "search")
        # A tap on the note's link, with no click, leaves it to the link.
        toggle(page, "total").click()
        page.evaluate(TAP, ["#total-link", PRESS, True])
        assert is_open(page, "total")
        page.locator("#total-link").click()
        until(page, "location.hash === '#main'")
        assert not is_open(page, "total")


def check_focus_moving_on_keeps_it_open(browser):
    """Focus moving on leaves the note open, as Stewardship's does (#2610):
    Escape closes it, and returns focus to the button only from the tip; it
    reaches nothing else unless focus is in another layer (a dialog opened
    since). A press outside still closes it and leaves focus where it went."""
    with opened(browser) as page:
        toggle(page, "total").click()
        page.locator("#total-link").focus()
        assert is_open(page, "total")
        page.keyboard.press("Escape")
        assert not is_open(page, "total")
        assert focused(page) == "total-tip"
        page.keyboard.press("Enter")
        assert is_open(page, "total")
        page.locator("#search").focus()
        assert is_open(page, "total")
        # With focus moved on in the note's own layer (the page), Escape
        # closes the note alone and leaves focus where it is; with nothing
        # open, the next one is the page's.
        page.evaluate("""() => document.addEventListener('keydown',
            (event) => { window.escaped = event.key; })""")
        page.keyboard.press("Escape")
        assert not is_open(page, "total")
        assert focused(page) == "search"
        assert page.evaluate("window.escaped") is None
        page.keyboard.press("Escape")
        assert page.evaluate("window.escaped") == "Escape"
        # A dialog opened while a note is open still closes on Escape.
        toggle(page, "sender").click()
        page.evaluate("document.getElementById('dialog').showModal()")
        assert is_open(page, "sender")
        page.keyboard.press("Escape")
        assert not is_open(page, "sender")
        assert not page.evaluate("document.getElementById('dialog').open")
        toggle(page, "sender").click()
        page.locator("#main").focus()
        assert is_open(page, "sender")
        page.locator("#search").click()
        assert not is_open(page, "sender")
        assert focused(page) == "search"


def check_tab_goes_into_the_note_and_out(browser):
    """Real keys: Tab from the button reaches the note's link and Shift+Tab
    comes back; Tab past it, or Shift+Tab before it, moves focus on; none of
    them closes it (#2610). Escape then closes it and leaves focus there."""
    with opened(browser) as page:
        toggle(page, "total").focus()
        page.keyboard.press("Enter")
        steps = ((False, "total-link"), (True, "total-tip"), (False, "total-link"))
        for back, reached in steps:
            tab(page, back)
            assert focused(page) == reached
            assert is_open(page, "total")
        tab(page)
        assert focused(page) == "table"
        assert is_open(page, "total")
        page.keyboard.press("Escape")
        assert not is_open(page, "total")
        assert focused(page) == "table"
        # Backwards, out of the button.
        toggle(page, "total").focus()
        page.keyboard.press("Enter")
        tab(page, back=True)
        assert focused(page) == "search"
        assert is_open(page, "total")
        page.keyboard.press("Escape")
        assert not is_open(page, "total")
        # Nothing to reach in the note.
        toggle(page, "sender").focus()
        page.keyboard.press("Enter")
        tab(page)
        assert focused(page) == "sender"
        assert is_open(page, "sender")
        page.keyboard.press("Escape")
        assert not is_open(page, "sender")
        assert focused(page) == "sender"
        # Closed, its link is not in the way.
        toggle(page, "total").focus()
        tab(page)
        assert focused(page) == "table"


def check_focus_in_a_note_that_closes_itself(browser):
    """A note that closes with focus in it, as its button scrolls out of
    view, gives focus to its button and does not scroll back to it."""
    with opened(browser, height=700) as page:
        toggle(page, "total").click()
        page.locator("#total-link").focus()
        page.evaluate("scrollTo(0, 2000)")
        wait_closed(page, "total")
        assert focused(page) == "total-tip"
        assert page.evaluate("scrollY") > 300


def check_a_panel_opened_from_the_note(browser):
    """A panel (a stub of a help panel) that the note's link opens takes
    focus, and the link's activation closes the note; closed by one Escape,
    the panel gives focus back by the spec's rule, to the note's button."""
    with opened(browser) as page:
        page.evaluate("""() => {
            const panel = document.createElement('section');
            panel.id = 'panel';
            panel.hidden = true;
            const heading = document.createElement('h2');
            heading.id = 'panel-heading';
            heading.tabIndex = -1;
            heading.textContent = 'Help';
            panel.append(heading);
            document.body.append(panel);
            let opener = null;
            document.getElementById('total-link').addEventListener('click', (event) => {
              event.preventDefault();
              opener = event.currentTarget;
              panel.hidden = false;
              heading.focus();
            });
            document.addEventListener('keydown', (event) => {
              if (event.key !== 'Escape' || panel.hidden) return;
              panel.hidden = true;
              const note = opener.closest('.tip-note');
              (note ? document.querySelector(
                `[data-tip-toggle][aria-controls="${note.id}"]`) : opener).focus();
            });
        }""")
        for press in ("pointer", "key"):
            toggle(page, "total").click()
            if press == "pointer":
                page.locator("#total-link").click()
            else:
                tab(page)
                page.keyboard.press("Enter")
            assert focused(page) == "panel-heading", press
            assert not is_open(page, "total")
            page.keyboard.press("Escape")
            assert page.locator("#panel").is_hidden(), press
            assert focused(page) == "total-tip", press
            assert not is_open(page, "total")


def check_a_button_out_of_view_pressed_without_a_pointer(browser):
    """Assistive technology may press a button it has not scrolled to: it is
    brought into view, so its note stays and is said."""
    with opened(browser, height=700) as page:
        toggle(page, "bottom").evaluate("(button) => button.click()")
        page.wait_for_timeout(300)
        assert is_open(page, "bottom")
        in_viewport(page, "bottom")
        assert heard(page) == [
            "There is no room below, so this shows above its button."
        ]


def check_opening_moves_nothing(browser):
    """No element moves, changes size or scrolls, at any width (UI-R-011)."""
    for width in WIDTHS:
        with opened(browser, width=width, height=700) as page:
            for name in ("sender", "search", "total", "family", "scroll", "bottom"):
                button = toggle(page, name)
                button.scroll_into_view_if_needed()
                before = layout(page)
                button.click()
                assert is_open(page, name)
                assert layout(page) == before, (width, name)
                page.keyboard.press("Escape")
                assert layout(page) == before, (width, name)


def check_the_note_stays_in_the_viewport(browser):
    """Whole inside the viewport at every width, over everything: at the
    right edge, at the page's foot (above its button), in a sticky heading."""
    for width in WIDTHS:
        with opened(browser, width=width, height=640) as page:
            for name in ("sender", "search", "total", "family", "bottom"):
                button = toggle(page, name)
                button.scroll_into_view_if_needed()
                button.click()
                in_viewport(page, name)
                on_top(page, name)
                at, anchor = box(page, name), button.bounding_box()
                if name == "bottom":
                    assert at["y"] + at["height"] <= anchor["y"]
                else:
                    assert at["y"] >= anchor["y"] + anchor["height"]
            # The narrowest page with the comfortable size's larger words.
            page.evaluate("document.documentElement.dataset.density = 'comfortable'")
            toggle(page, "search").scroll_into_view_if_needed()
            toggle(page, "search").click()
            in_viewport(page, "search")


def check_right_to_left(browser):
    """In a right-to-left page the note's end edge is its button's."""
    with opened(browser) as page:
        page.evaluate("document.documentElement.dir = 'rtl'")
        toggle(page, "sender").click()
        in_viewport(page, "sender")
        at, anchor = box(page, "sender"), toggle(page, "sender").bounding_box()
        assert abs(at["x"] + at["width"] - anchor["x"] - anchor["width"]) < 1


def check_it_follows_its_button(browser):
    """It keeps beside its button as the page scrolls or is resized, and
    closes when its button scrolls out of view."""
    with opened(browser, height=700) as page:
        toggle(page, "search").click()
        before = box(page, "search")["y"]
        page.evaluate("scrollTo(0, 60)")
        until(
            page,
            "(y) => Math.abs(document.getElementById('search-tip')"
            ".getBoundingClientRect().y - (y - 60)) < 1",
            before,
        )
        page.set_viewport_size({"width": 400, "height": 700})
        until(
            page,
            "document.getElementById('search-tip').getBoundingClientRect().right"
            " <= document.documentElement.clientWidth",
        )
        page.evaluate("scrollTo(0, 2000)")
        wait_closed(page, "search")
        # A scrolling box's button, out of the box but not of the page.
        toggle(page, "scroll").click()
        assert is_open(page, "scroll")
        page.evaluate("document.getElementById('scroller').scrollTop = 400")
        wait_closed(page, "scroll")


def check_in_a_modal_dialog(browser):
    """Drawn over the dialog, said inside it (the rest of the page is inert),
    and Escape closes the note before the dialog."""
    for width in (320, 1440):
        with opened(browser, width=width, height=640) as page:
            page.evaluate("document.getElementById('dialog').showModal()")
            toggle(page, "limit").click()
            assert is_open(page, "limit")
            in_viewport(page, "limit")
            on_top(page, "limit")
            assert page.locator("#dialog [data-tip-said]").count() == 1
            assert page.locator("[data-tip-said]").count() == 1
            (words,) = heard(page)
            assert words.startswith("The most that may be sent")
            page.keyboard.press("Escape")
            assert not is_open(page, "limit")
            assert page.evaluate("document.getElementById('dialog').open")
            assert focused(page) == "limit-tip"
            # A dialog that closes takes its open note with it.
            page.keyboard.press("Enter")
            assert is_open(page, "limit")
            page.evaluate("document.getElementById('dialog').close()")
            wait_closed(page, "limit")
            # Outside it again, the region comes back to the page.
            toggle(page, "sender").click()
            assert page.locator("body > [data-tip-said]").count() == 1
            assert heard(page)[-1] == "Shown as the From name."


def check_escape_in_a_dialog_with_focus_moved_on(browser):
    """In a modal dialog, with focus moved on from the note to a field in
    the same dialog, Escape closes the note alone: the dialog stays open and
    focus stays on the field. The next Escape is the dialog's."""
    with opened(browser) as page:
        page.evaluate("document.getElementById('dialog').showModal()")
        toggle(page, "limit").click()
        page.locator("#limit").focus()
        assert is_open(page, "limit")
        page.keyboard.press("Escape")
        assert not is_open(page, "limit")
        assert page.evaluate("document.getElementById('dialog').open")
        assert focused(page) == "limit"
        page.keyboard.press("Escape")
        assert not page.evaluate("document.getElementById('dialog').open")


def check_the_live_region_is_there_before_the_words(browser):
    """In a dialog the region is in place once its button has focus or is
    pressed, before the note opens: a region that arrives with its words may
    not be said."""
    with opened(browser) as page:
        page.evaluate("document.getElementById('dialog').showModal()")
        toggle(page, "limit").focus()
        assert page.locator("#dialog [data-tip-said]").count() == 1
        page.evaluate("document.getElementById('dialog').close()")
        toggle(page, "sender").dispatch_event("pointerdown")
        assert page.locator("body > [data-tip-said]").count() == 1
        assert heard(page) == []


def check_many_and_later_tips(browser):
    """Tips drawn after the page loaded work with no call; many of them add
    no listener; only one is open at a time; one removed while open leaves
    nothing behind."""
    with opened(browser) as page:
        idle = page.evaluate("listenerCount()")
        page.evaluate("""() => {
            const later = document.getElementById('later');
            for (let n = 0; n < 200; n += 1) {
              const tip = document.querySelector('.tip-line').cloneNode(true);
              tip.querySelector('label').removeAttribute('for');
              tip.querySelector('label').id = 'n' + n + '-label';
              const button = tip.querySelector('button');
              button.setAttribute('aria-controls', 'n' + n + '-tip');
              button.setAttribute('aria-describedby', 'n' + n + '-label');
              const note = tip.querySelector('.tip-note');
              note.id = 'n' + n + '-tip';
              note.textContent = 'Note ' + n;
              later.append(tip);
            }
        }""")
        assert page.evaluate("listenerCount()") == idle
        for name in ("n0", "n150", "n199"):
            toggle(page, name).click()
            assert is_open(page, name)
            assert count_open(page) == 1
        assert heard(page) == ["Note 0", "Note 150", "Note 199"]
        assert page.evaluate("listenerCount()") > idle
        page.evaluate("document.getElementById('later').replaceChildren()")
        until(page, "(idle) => listenerCount() === idle", idle)
        assert count_open(page) == 0
        toggle(page, "sender").click()
        assert is_open(page, "sender")
        # The note alone removed: its button does not claim to show it.
        page.evaluate("document.getElementById('sender-tip').remove()")
        until(page, "(idle) => listenerCount() === idle", idle)
        assert toggle(page, "sender").get_attribute("aria-expanded") == "false"


def check_loading_it_twice_changes_nothing(browser):
    """A second copy of the script adds no listener and no live region."""
    with opened(browser) as page:
        idle = page.evaluate("listenerCount()")
        page.evaluate("""() => new Promise((done) => {
            const again = document.createElement('script');
            again.src = '/parishkit/toggletip.js?again';
            again.onload = done;
            document.head.append(again);
        })""")
        assert page.evaluate("listenerCount()") == idle
        assert page.locator("[data-tip-said]").count() == 1
        toggle(page, "sender").click()
        assert is_open(page, "sender")


def check_without_popovers(browser):
    """A browser without popovers still shows the note, fixed, in the
    viewport, over the page."""
    absent = """for (const name of ['showPopover', 'hidePopover', 'popover']) {
        delete HTMLElement.prototype[name]; }"""
    for width in (320, 1440):
        with opened(browser, width=width, height=640, script=absent) as page:
            assert not page.evaluate("'showPopover' in HTMLElement.prototype")
            for name in ("search", "family"):
                toggle(page, name).click()
                in_viewport(page, name)
                # A sticky heading's note may lose an edge (toggletip.css).
                if name != "family":
                    on_top(page, name)
                page.keyboard.press("Escape")
                assert not is_open(page, name)
            page.evaluate("document.getElementById('dialog').showModal()")
            toggle(page, "limit").click()
            in_viewport(page, "limit")
            page.keyboard.press("Escape")
            assert not is_open(page, "limit")


def check_targets(browser):
    """24 px drawn, and the family's small control size to press (44 px in
    the comfortable size), never over the field under the label."""
    sizes = """(button) => {
        const own = button.getBoundingClientRect();
        const target = getComputedStyle(button, '::before');
        return [own.width, own.height, parseFloat(target.width),
                parseFloat(target.height)];
    }"""
    with opened(browser, width=320) as page:
        button = toggle(page, "sender")
        for density, control in (("", 32), ("comfortable", 44)):
            page.evaluate(
                "(d) => { document.documentElement.dataset.density = d; }", density
            )
            # The border is inside the 24 px, so ::before starts 1 px in.
            width, height, target_width, target_height = button.evaluate(sizes)
            assert (width, height) == (24, 24)
            assert target_width >= control - 2 and target_height >= control - 2
            line = page.locator(".tip-line").first.bounding_box()
            label = page.locator("#sender-label").bounding_box()
            assert line["height"] == label["height"]
            field = page.locator("#sender").bounding_box()
            at = button.bounding_box()
            assert (
                page.evaluate(
                    "([x, y]) => document.elementFromPoint(x, y).id",
                    [at["x"] + 12, field["y"] + 2],
                )
                == "sender"
            )


def check_forced_colours_and_motion(browser):
    """The open state and the note's edge show without backgrounds, and
    nothing ever animates, whatever the motion preference."""
    with opened(browser, forced_colors="active") as page:
        edge = "(e) => getComputedStyle(e).borderTopColor"
        button = toggle(page, "sender")
        highlight = page.evaluate("""() => {
            const sample = document.createElement('i');
            sample.style.color = 'Highlight';
            document.getElementById('later').append(sample);
            return getComputedStyle(sample).color;
        }""")
        assert button.evaluate(edge) != highlight
        button.click()
        # Away from it: an engine may highlight a hovered button by itself.
        page.mouse.move(1, 1)
        if page.evaluate("matchMedia('(forced-colors: active)').matches"):
            assert button.evaluate("(e) => getComputedStyle(e).color") == highlight
            assert button.evaluate(edge) == highlight
        note = page.locator("#sender-tip")
        assert note.evaluate("(e) => getComputedStyle(e).borderTopWidth") == "1px"
        assert note.evaluate(edge) not in ("transparent", "rgba(0, 0, 0, 0)")
    for motion in ("reduce", "no-preference"):
        with opened(browser, reduced_motion=motion) as page:
            toggle(page, "sender").click()
            in_viewport(page, "sender")
            assert page.evaluate("document.getAnimations().length") == 0


def check_the_contract_holds_when_rendered(browser):
    """The page's own markup, as the browser serialises it, keeps the
    contract before anything opens."""
    with opened(browser) as page:
        assert contract_problems(page.content()) == []


def check_no_axe_violations(browser, axe_source):
    """WCAG 2.2 AA at every width in light and dark, closed and with a note
    open, in the page and in a modal dialog."""
    for width in WIDTHS:
        for scheme in SCHEMES:
            with opened(browser, width=width, color_scheme=scheme) as page:
                page.evaluate(axe_source)
                at = (width, scheme)
                assert page.evaluate(AXE_RUN) == [], at
                for name in ("search", "total"):
                    toggle(page, name).click()
                    assert is_open(page, name)
                    assert page.evaluate(AXE_RUN) == [], (*at, name)
                page.keyboard.press("Escape")
                page.evaluate("document.getElementById('dialog').showModal()")
                toggle(page, "limit").click()
                assert page.evaluate(AXE_RUN) == [], (*at, "dialog")


CHECKS = (
    check_opens_by_press_and_is_said_once,
    check_opens_by_keyboard_and_escape_closes,
    check_hover_and_focus_alone_never_open,
    check_a_press_outside_closes_and_goes_on,
    check_a_drag_or_a_scrolling_finger_keeps_it_open,
    check_a_tap_with_no_click_closes,
    check_a_press_on_the_note_closes_unless_selecting,
    check_focus_moving_on_keeps_it_open,
    check_tab_goes_into_the_note_and_out,
    check_focus_in_a_note_that_closes_itself,
    check_a_panel_opened_from_the_note,
    check_a_button_out_of_view_pressed_without_a_pointer,
    check_opening_moves_nothing,
    check_the_note_stays_in_the_viewport,
    check_right_to_left,
    check_it_follows_its_button,
    check_in_a_modal_dialog,
    check_escape_in_a_dialog_with_focus_moved_on,
    check_the_live_region_is_there_before_the_words,
    check_many_and_later_tips,
    check_loading_it_twice_changes_nothing,
    check_without_popovers,
    check_targets,
    check_forced_colours_and_motion,
    check_the_contract_holds_when_rendered,
)
