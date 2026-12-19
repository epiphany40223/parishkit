"""Browser checks of the shared Help panel (#2616, UI-R-006).

Run as the toggletip's are (``shared_ui.toggletip``): the page,
``help_panel.html``, is static and belongs to no product, and each product's
browser job runs every check in each of its engines, through a thin test file
(``tests/<product>/browser/test_help_panel*.py``). Topics come from ``Server``,
a stub of the endpoint a product writes; ``answer_problems`` is that
endpoint's contract, which a product's own tests may hold its answers to.
This package imports no product.
"""

import contextlib
import json

from .toggletip import (
    AXE_RUN,
    CSP,
    HERE,
    PROBE,
    SCHEMES,
    STATIC,
    TYPES,
    WIDTHS,
    Elements,
    heard,
    is_live,
    tab,
    until,
)

ORIGIN = "http://help.test"
KEY = "parishkit-help:/help/"
# The topic the check page's own Help control opens (help_panel.html).
OWN = "/help/requests/"
# Where the panel floats over the page (60rem and wider), and over its
# controls or, on the widest, clear of them.
FLOATING = (960, 1366, 1440, 1920)
NARROW = tuple(width for width in WIDTHS if width < 960)
READ_HEADERS = {"x-parishkit-read": "passive", "x-parishkit-region": "help"}
LOADING = "Loading this topic…"
FAILED = "This topic could not be loaded. Open it in full page (new tab)"
SIGNED_OUT = "Your session ended. Sign in again in a new tab, then open Help again."
LONG = "<p>Read the list, then choose what to do with each.</p>" * 30
TOPICS = {
    "requests": f"""<h3>Requests help</h3>
<p>Decide each request. <a href="/help/limits/">Limits</a>,
<a href="#help-requests-stages">Stages</a>, <a href="/elsewhere/">a page</a>,
<a href="/help/">All topics</a></p>{LONG}
<h4 id="help-requests-several">Several at once</h4>{LONG}
<h4 id="help-requests-stages" tabindex="-1">Stages</h4>{LONG}""",
    "limits": "<h3>Limits help</h3><p>How limits work.</p>",
}


# ---- The contracts --------------------------------------------------------


def contract_problems(html):
    """List what in a page breaks the Help panel's markup contract
    (docs/specs/ui-conventions/spec.md, Family components)."""
    elements = Elements(html).found
    problems = []

    def having(name):
        """The elements with the attribute."""
        return [each for each in elements if name in each["attrs"]]

    def named(each):
        """Whether the element has a name of its own."""
        return bool(
            each["attrs"].get("aria-label")
            or each["attrs"].get("aria-labelledby")
            or each["text"].strip()
        )

    for each in elements:
        for name in each["attrs"]:
            if name == "style" or name.startswith("on"):
                problems.append(f"{each['tag']}: {name} attribute (UI-S-001)")
    panels = having("data-help-panel")
    if len(panels) != 1:
        return [*problems, "not one panel"]
    (panel,) = panels
    attrs = panel["attrs"]
    if panel["tag"] != "aside" or not attrs.get("id"):
        problems.append("the panel is not an <aside> with an id")
    if "help-panel" not in (attrs.get("class") or "").split():
        problems.append("no help-panel class")
    if "hidden" not in attrs:
        problems.append("the panel is not hidden")
    base = attrs.get("data-help-base") or ""
    if not (base.startswith("/") and base.endswith("/")):
        problems.append("data-help-base does not start and end with a slash")
    if any(is_live(each) for each in [panel, *panel["parents"]]):
        problems.append("the panel is in a live region")
    for name in ("heading", "body", "topic", "close"):
        found = having(f"data-help-{name}")
        if len(found) != 1 or panel not in found[0]["parents"]:
            problems.append(f"not one data-help-{name} in the panel")
            continue
        part = found[0]
        if name == "heading":
            if part["tag"] not in ("h2", "h3") or not part["text"].strip():
                problems.append("the panel's heading is not a heading with words")
            if part["attrs"].get("tabindex") != "-1":
                problems.append("the panel's heading cannot take focus")
            if attrs.get("aria-labelledby") != part["attrs"].get("id", ""):
                problems.append("the panel is not named by its heading")
        if name == "body" and (
            part["attrs"].get("tabindex") != "0"
            or not part["attrs"].get("role")
            or not part["attrs"].get("aria-label")
        ):
            problems.append("the body is not a named, focusable scroll box")
        if name == "topic" and having("data-help-body")[:1] != [
            each for each in part["parents"] if "data-help-body" in each["attrs"]
        ]:
            problems.append("the topic is not in the body")
        if name == "close" and (
            part["tag"] != "button"
            or part["attrs"].get("type") != "button"
            or not named(part)
        ):
            problems.append("Close is not a named <button type=button>")
    states = having("data-help-state")
    if sorted(each["attrs"]["data-help-state"] for each in states) != [
        "failed",
        "loading",
        "signed-out",
    ]:
        problems.append("the states are not loading, failed and signed-out")
    for each in states:
        if "hidden" not in each["attrs"] or not each["text"].strip():
            problems.append(f"{each['attrs']['data-help-state']}: no words, or shown")
        if panel not in each["parents"] or any(
            map(is_live, [each, *each["parents"], *inside(elements, each)])
        ):
            problems.append(f"{each['attrs']['data-help-state']}: out of place or live")
    if not any(panel in each["parents"] for each in having("data-help-full")):
        problems.append("no link to the topic's full page")
    toggles = having("data-help-toggle")
    if len(toggles) != 1:
        problems.append("not one Help control")
    for each in toggles:
        if each["tag"] != "button" or each["attrs"].get("type") != "button":
            problems.append("the Help control is not a <button type=button>")
        if each["attrs"].get("aria-expanded") != "false":
            problems.append("the Help control's aria-expanded is not false")
        if each["attrs"].get("aria-controls") != attrs.get("id"):
            problems.append("the Help control does not name the panel")
        if not named(each):
            problems.append("the Help control has no name")
        if not is_topic(each["attrs"]["data-help-toggle"], base):
            problems.append("the Help control names no topic")
    for each in having("data-help-open"):
        if each["tag"] != "a" or not is_topic(each["attrs"].get("href"), base):
            problems.append("a help link does not link a topic")
        if not named(each):
            problems.append("a help link has no name")
    return problems


def inside(elements, around):
    """The elements in ``around``."""
    return [each for each in elements if around in each["parents"]]


def is_topic(address, base):
    """Whether the address is a topic's: under the panel's base."""
    path = (address or "").partition("#")[0]
    return path.startswith(base) and len(path) > len(base)


def answer_problems(status, headers, body):
    """List what in the answer to a topic's read breaks its contract (the
    same section). ``headers`` is any mapping; ``body`` is text."""
    headers = {name.lower(): value for name, value in dict(headers).items()}
    problems = []
    if headers.get("cache-control") != "no-store":
        problems.append("the answer may be stored")
    if "set-cookie" in headers:
        problems.append("a passive read set a cookie")
    kind = headers.get("content-type", "").partition(";")[0].strip()
    if status == 401:
        if kind != "application/json" or error_of(body) != "signed_out":
            problems.append("the signed-out answer is not the standard JSON")
        return problems
    if 300 <= status < 400:
        problems.append("the answer is a redirect")
    if status != 200:
        if "x-parishkit-region" in headers:
            problems.append("a refusal says it is the panel's topic")
        return problems
    if kind != "text/html" or headers.get("x-parishkit-region") != "help":
        problems.append("the topic does not say it is the panel's fragment")
    elements = Elements(body).found
    if not elements or elements[0]["tag"] != "h3":
        problems.append("the topic does not begin with its title")
    ids = [each["attrs"]["id"] for each in elements if "id" in each["attrs"]]
    if len(ids) != len(set(ids)):
        problems.append("two ids are the same")
    if not all(i.startswith("help-") and not i.startswith("help-panel") for i in ids):
        problems.append("an id may be the page's own")
    for each in elements:
        if each["tag"] in BANNED:
            problems.append(f"a <{each['tag']}> in the topic")
        for name, value in each["attrs"].items():
            if name == "style" or name.startswith("on"):
                problems.append("a style or event-handler attribute (UI-S-001)")
            if name.startswith("data-help-"):
                problems.append("an attribute of the panel's own")
            allowed = ("/", "#", "https://") if name == "href" else ("/",)
            if name in ("href", "src") and not (value or "").startswith(allowed):
                problems.append(f"{name} is not an absolute path")
        if is_live(each):
            problems.append("a live region in the topic")
    return problems


BANNED = {"html", "body", "head", "script", "style", "link", "meta", "base"}
BANNED |= {"form", "iframe", "object", "embed"}


def error_of(body):
    """The refusal a JSON answer names; other words beside it are allowed."""
    try:
        return json.loads(body).get("error")
    except (ValueError, AttributeError):
        return None


# ---- The page and its server ----------------------------------------------


class Server:
    """Serves the page and the family's files, and answers topics as a
    product's endpoint must, or as ``plan`` says a topic fails."""

    FILES = {
        "/": HERE / "help_panel.html",
        "/accent.css": HERE / "accent.css",
        "/help_panel.css": HERE / "help_panel.css",
        **{
            f"/parishkit/{name}": STATIC / "parishkit" / name
            for name in (
                "parishkit.css",
                "toggletip.css",
                "toggletip.js",
                "help.css",
                "help.js",
                "icons.svg",
            )
        },
    }

    def __init__(self):
        self.reads, self.held, self.plan = [], [], {}
        self.policy = True

    def topic(self, path):
        """The stub endpoint: (status, headers, body) for a topic's read."""
        slug = path.removeprefix("/help/").strip("/")
        headers = {"Cache-Control": "no-store"}
        plan = self.plan.get(slug, "ready")
        if plan == "signed-out":
            kind = {"Content-Type": "application/json"}
            # A product may add words of its own.
            words = {"error": "signed_out", "message": "Your session ended."}
            return 401, headers | kind, json.dumps(words)
        kind = {"Content-Type": "text/html; charset=utf-8"}
        if plan == "missing" or slug not in TOPICS:
            return 404, headers | kind, "<h1>Not found</h1>"
        region = {"X-ParishKit-Region": "help"}
        return 200, headers | kind | region, TOPICS[slug]

    def __call__(self, route):
        """Answer one request of the page."""
        request = route.request
        path = request.url.removeprefix(ORIGIN).partition("?")[0].partition("#")[0]
        sent = request.headers
        if path.startswith("/help/") and sent.get("x-parishkit-read"):
            self.reads.append((request.method, path, sent))
            plan = self.plan.get(path.removeprefix("/help/").strip("/"))
            if plan == "hold":
                self.held.append(route)
            elif plan == "network":
                route.abort()
            elif callable(plan):
                plan(route)
            else:
                status, headers, body = self.topic(path)
                route.fulfill(status=status, headers=headers, body=body)
            return
        if path in self.FILES:
            file = self.FILES[path]
            body = file.read_bytes()
            kind = TYPES[file.suffix]
        else:
            body, kind = b"<!DOCTYPE html><title>Elsewhere</title>", TYPES[".html"]
        route.fulfill(
            body=body,
            content_type=kind,
            headers={"Content-Security-Policy": f"{CSP}; connect-src 'self'"}
            if self.policy
            else {},
        )

    def let_go(self):
        """Answer the reads held back, as they would have been."""
        for route in self.held:
            path = route.request.url.removeprefix(ORIGIN)
            status, headers, body = self.topic(path)
            # A read the page gave up is gone.
            with contextlib.suppress(Exception):
                route.fulfill(status=status, headers=headers, body=body)
        self.held.clear()

    def paths(self):
        """The topics read, in order."""
        return [path.removeprefix("/help/").strip("/") for _, path, _ in self.reads]


@contextlib.contextmanager
def opened(
    browser,
    *,
    width=1366,
    height=800,
    script="",
    remember=None,
    remembered_on=OWN,
    **options,
):
    """The check page in a context of its own, and its server; fails on any
    page error. ``remember`` is an address the browser already holds, from
    the page whose own topic is ``remembered_on`` (this one)."""
    server = Server()
    server.plan.update(options.pop("plan", {}))
    server.policy = options.pop("policy", True)
    context = browser.new_context(
        viewport={"width": width, "height": height},
        reduced_motion=options.pop("reduced_motion", "reduce"),
        **options,
    )
    try:
        context.route(f"{ORIGIN}/**", server)
        page = context.new_page()
        page.set_default_timeout(10_000)
        problems = []
        page.on("pageerror", lambda error: problems.append(str(error)))
        page.add_init_script(script + PROBE)
        if remember is not None:
            page.goto(f"{ORIGIN}/elsewhere/")
            hold(page, remember, remembered_on)
        page.goto(f"{ORIGIN}/")
        assert page.evaluate("document.documentElement.hasAttribute('data-help-ready')")
        yield page, server
        assert problems == []
        assert page.evaluate("window.violations") == []
    finally:
        server.let_go()
        context.close()


def is_open(page):
    """Whether the panel is open; the Help control agrees."""
    shown = page.locator("#help-panel").is_visible()
    expanded = page.locator("#help").get_attribute("aria-expanded")
    assert expanded == ("true" if shown else "false")
    return shown


def memory(page):
    """What is remembered: the topic's path and section, or None. The page it
    was opened on is always this one."""
    value = page.evaluate("(key) => localStorage.getItem(key)", KEY)
    if value is None:
        return None
    address, own = value.split(" ")
    assert own == OWN
    return address


def hold(page, address, remembered_on=OWN):
    """The browser holds ``address``, left open on the page whose own topic
    is ``remembered_on``."""
    page.evaluate(
        "([key, value]) => localStorage.setItem(key, value)",
        [KEY, f"{address} {remembered_on}"],
    )


def focused(page):
    """What has focus: its id, or what else tells it."""
    return page.evaluate("""() => { const at = document.activeElement;
        return at.id || at.getAttribute('aria-controls')
          || at.getAttribute('aria-label') || at.textContent.trim().slice(0, 30)
          || at.tagName; }""")


def ready(page, title="Requests help"):
    """Wait for the topic to be in the panel."""
    until(
        page,
        "(title) => { const at = document.querySelector('[data-help-topic]');"
        " return !at.hidden && at.textContent.startsWith(title); }",
        title,
    )


def state(page):
    """Which one thing the panel shows: a state's name, or "ready"."""
    shown = page.evaluate("""() => [
        ...[...document.querySelectorAll('[data-help-state]')]
          .filter((each) => !each.hidden).map((each) => each.dataset.helpState),
        ...(document.querySelector('[data-help-topic]').hidden ? [] : ['ready'])]""")
    assert len(shown) == 1, shown
    return shown[0]


def in_state(page, name):
    """Wait for the panel to show the state ``name``."""
    until(
        page,
        "(name) => { const at = document.querySelector('[data-help-state=\"' + name"
        " + '\"]'); return at && !at.hidden; }",
        name,
    )
    assert state(page) == name


def ask(page, control="#help", title="Requests help"):
    """Open the panel from a control and wait for its topic."""
    page.locator(control).click()
    ready(page, title)
    assert is_open(page)


def focus(page, name):
    """A script's focus on the element, as a page's own code moves it."""
    page.evaluate("(id) => document.getElementById(id).focus()", name)


def layout(page):
    """Every element's box but the panel's and the live regions', and the
    page's scroll sizes and positions."""
    return page.evaluate("""() => [
        ...[...document.querySelectorAll('body *')]
          .filter((e) => !e.closest('.help-panel, [data-help-said], [data-tip-said]'))
          .map((e) => {
            const r = e.getBoundingClientRect();
            return [e.tagName, e.id, r.x, r.y, r.width, r.height,
                    e.scrollWidth, e.scrollHeight, e.scrollLeft, e.scrollTop];
          }),
        [scrollX, scrollY, document.documentElement.scrollWidth,
         document.documentElement.scrollHeight],
    ]""")


# How much of the focused element the panel hides: the sampled points of its
# box, in the window, that are the panel's, over all of them; null for one
# that is in the panel or is the page itself.
HIDDEN = """() => {
    const at = document.activeElement, panel = document.getElementById('help-panel');
    if (at === document.body || panel.contains(at)) return null;
    const r = at.getBoundingClientRect();
    let hidden = 0, all = 0;
    for (const fx of [.02, .25, .5, .75, .98]) for (const fy of [.1, .5, .9]) {
      const x = r.left + r.width * fx, y = r.top + r.height * fy;
      if (x < 0 || y < 0 || x >= innerWidth || y >= innerHeight) continue;
      all += 1;
      const hit = document.elementFromPoint(x, y);
      if (hit && panel.contains(hit)) hidden += 1;
    }
    return [hidden, all];
}"""


# ---- The checks: opening and closing --------------------------------------


def check_opens_at_its_heading(browser):
    """A press of the Help control opens the page's topic: focus is on the
    panel's heading, visible, before the topic has come; its aria agrees."""
    for motion in ("reduce", "no-preference"):
        with opened(browser, reduced_motion=motion, plan={"requests": "hold"}) as (
            page,
            server,
        ):
            assert not is_open(page)
            assert server.reads == []
            page.locator("#help").click()
            assert focused(page) == "help-panel-heading"
            assert page.locator("#help-panel-heading").is_visible()
            assert is_open(page)
            aside = page.get_by_role("complementary", name="Help", exact=True)
            assert aside.count() == 1
            assert page.locator("#help").get_attribute("aria-controls") == "help-panel"
            assert state(page) == "loading"
            server.let_go()
            ready(page)
            # The topic's coming moves no focus.
            assert focused(page) == "help-panel-heading"
            at = page.locator("#help-panel")
            until(page, "!document.querySelector('.help-panel').getAnimations().length")
            box = at.bounding_box()
            assert box["y"] == 0 and box["height"] == 800 and box["width"] == 432
            # The place help.css gives a 60rem window's scrollbar gutter.
            assert 1366 - 20 <= box["x"] + box["width"] <= 1366


def check_closes_and_returns_focus(browser):
    """Escape, Close and the Help control close it, forget it, and give focus
    to the control that opened it; and it opens again. Escape with focus in
    the page leaves focus there (Administrator, 2026-12-09, #2616)."""
    with opened(browser, width=1920) as (page, server):
        for opener in ("help", "several-help"):
            for way in ("escape", "close", "help", "escape in the page"):
                ask(page, f"#{opener}")
                assert memory(page).startswith("/help/requests/")
                if way == "escape":
                    page.keyboard.press("Escape")
                elif way == "close":
                    page.locator("[data-help-close]").click()
                elif way == "help":
                    page.locator("#help").click()
                else:
                    page.locator("#stage").click()
                    assert is_open(page)
                    page.keyboard.press("Escape")
                assert not is_open(page), (opener, way)
                expected = "stage" if way == "escape in the page" else opener
                assert focused(page) == expected, way
                assert memory(page) is None, way
        # A topic already here is not read again.
        assert server.paths() == ["requests"]


def check_escape_gives_back_only_the_panels_focus(browser):
    """UI-R-006 (Administrator, 2026-12-09, #2616): Escape closes the panel
    wherever focus is, and gives focus back to the Help control only from
    in the panel. A person typing in a page field stays there, words and
    caret kept; so does one in a search field whose Escape is the panel's.
    Focus on no control, as a press on a blank spot of the panel leaves it,
    goes to the Help control, so the next Tab has a place to start."""
    with opened(browser, width=1920) as (page, _):
        # In the panel: its heading, a link in its topic, Close.
        for name in ("heading", "link", "close"):
            ask(page)
            if name == "link":
                page.locator("[data-help-topic] a", has_text="Limits").focus()
            elif name == "close":
                page.locator("[data-help-close]").focus()
            page.keyboard.press("Escape")
            assert not is_open(page), name
            assert focused(page) == "help", name
            assert memory(page) is None, name
        # On no control: a press on the blank between the panel's heading
        # and Close, which leaves the place a Tab starts from in the panel.
        ask(page)
        blank = page.evaluate("""() => {
            const heading = document.getElementById('help-panel-heading')
              .getBoundingClientRect();
            const close = document.querySelector('[data-help-close]')
              .getBoundingClientRect();
            return {x: (heading.right + close.left) / 2,
                    y: (close.top + close.bottom) / 2}; }""")
        page.mouse.click(blank["x"], blank["y"])
        assert page.evaluate("document.activeElement === document.body")
        assert is_open(page)
        page.keyboard.press("Escape")
        assert not is_open(page)
        assert focused(page) == "help"
        assert memory(page) is None
        # In a page field, typed in by keys after a press put focus there.
        ask(page)
        page.locator("#stage").click()
        page.keyboard.type("Half typ")
        page.keyboard.press("ArrowLeft")
        page.keyboard.press("Escape")
        assert not is_open(page)
        assert focused(page) == "stage"
        assert memory(page) is None
        page.keyboard.type("e")
        assert page.locator("#stage").input_value() == "Half tyep"
        # Put there by the keyboard, the same.
        page.locator("#stage").fill("")
        ask(page)
        page.locator("#stage").focus()
        page.keyboard.type("Typed")
        page.keyboard.press("Escape")
        assert not is_open(page)
        assert focused(page) == "stage"
        assert page.locator("#stage").input_value() == "Typed"
        # A search field whose Escape the browser did not use (keyup).
        ask(page)
        page.locator("#q").fill("Half typed")
        page.locator("#q").focus()
        page.evaluate("""() => { const at = document.getElementById('q');
            for (const type of ['keydown', 'keyup']) at.dispatchEvent(
              new KeyboardEvent(type, {key: 'Escape', bubbles: true,
                cancelable: true})); }""")
        assert not is_open(page)
        assert focused(page) == "q"
        # On the page's other help link, which opened it: focus stays too.
        ask(page, "#several-help")
        page.locator("#stage").focus()
        page.keyboard.press("Escape")
        assert focused(page) == "stage"


def check_by_keyboard(browser):
    """Real keys: Enter and Space open it; Tab goes from its heading through
    it, and Shift+Tab back out to the page; Enter on Close closes it."""
    with opened(browser, width=1920) as (page, _):
        for key in ("Enter", "Space"):
            page.locator("#help").focus()
            page.keyboard.press(key)
            assert is_open(page)
            assert focused(page) == "help-panel-heading"
            page.keyboard.press("Escape")
            assert focused(page) == "help"
        page.keyboard.press("Enter")
        ready(page)
        tab(page)
        assert focused(page) == "Close help"
        tab(page)
        assert focused(page) == "Help topic"
        for words in ("Limits", "Stages", "a page", "All topics"):
            tab(page)
            assert focused(page) == words
        tab(page)
        assert focused(page) == "All help topics"
        tab(page)
        assert focused(page).startswith("Open in full page")
        page.locator("[data-help-close]").focus()
        tab(page, back=True)
        # The heading takes focus only as it opens: next is the page.
        assert focused(page) == "last"
        assert is_open(page)
        page.locator("[data-help-close]").focus()
        page.keyboard.press("Enter")
        assert not is_open(page)
        assert focused(page) == "help"


def check_it_is_said_once(browser):
    """One polite region says that it loads and the topic's title; nothing
    in the panel is live; a topic already here says nothing more."""
    with opened(browser, width=1920, plan={"requests": "hold"}) as (page, server):
        regions = "[aria-live], [role=status], [role=alert], output"
        assert page.locator(f"#help-panel :is({regions})").count() == 0
        region = page.locator("[data-help-said]")
        assert region.count() == 1
        assert region.get_attribute("aria-live") == "polite"
        page.locator("#help").click()
        assert heard(page) == [LOADING]
        assert page.locator("[data-help-body]").get_attribute("aria-busy") == "true"
        server.let_go()
        ready(page)
        assert heard(page) == [LOADING, "Requests help"]
        assert page.locator("[data-help-body]").get_attribute("aria-busy") == "false"
        until(page, "document.querySelector('[data-help-said]').textContent === ''")
        page.keyboard.press("Escape")
        page.locator("#help").click()
        assert heard(page) == [LOADING, "Requests help"]
        # A panel that closed says nothing more.
        server.plan["limits"] = "hold"
        page.locator("[data-help-topic] a", has_text="Limits").click()
        assert region.text_content() == LOADING
        page.keyboard.press("Escape")
        assert region.text_content() == ""


def check_escape_is_not_always_its_own(browser):
    """A note open over it takes Escape first; so does a control that
    prevents its default; a key of an input method is not Escape."""
    with opened(browser, width=1920) as (page, _):
        ask(page)
        page.locator('[aria-controls="stage-tip"]').click()
        assert is_open(page) and page.locator("#stage-tip").is_visible()
        page.keyboard.press("Escape")
        assert not page.locator("#stage-tip").is_visible()
        assert is_open(page)
        assert focused(page) == "stage-tip"
        page.evaluate("""() => document.getElementById('stage').addEventListener(
            'keydown', (event) => event.preventDefault(), {once: true})""")
        page.locator("#stage").focus()
        page.keyboard.press("Escape")
        assert is_open(page)
        page.evaluate("""() => document.getElementById('stage').dispatchEvent(
            new KeyboardEvent('keydown', {key: 'Escape', bubbles: true,
              cancelable: true, isComposing: true}))""")
        assert is_open(page)
        page.keyboard.press("Escape")
        assert not is_open(page)


def check_escape_in_order(browser):
    """What else an Escape may be for comes first, one thing at a time: a
    popover Escape closes, a search field it empties, a page's handler that
    prevents its default however late it was added. A popover it does not
    close is not in the way."""
    with opened(browser, width=1920) as (page, _):
        ask(page)
        page.evaluate("""() => { for (const kind of ['auto', 'manual']) {
            const menu = document.createElement('div');
            menu.id = kind;
            menu.popover = kind;
            menu.textContent = 'Menu';
            document.getElementById('later').append(menu); } }""")
        page.evaluate("document.getElementById('auto').showPopover()")
        page.keyboard.press("Escape")
        assert page.evaluate(
            "!document.getElementById('auto').matches(':popover-open')"
        )
        assert is_open(page)
        page.evaluate("document.getElementById('manual').showPopover()")
        page.keyboard.press("Escape")
        assert not is_open(page)
        page.evaluate("document.getElementById('manual').hidePopover()")
        ask(page)
        page.evaluate("""() => document.addEventListener('keydown', (event) => {
            if (event.key === 'Escape') event.preventDefault(); }, {once: true})""")
        page.keyboard.press("Escape")
        assert is_open(page)
        # Not again for the same key.
        page.keyboard.press("Escape")
        assert not is_open(page)
        ask(page)
        page.locator("#q").fill("Half typed")
        page.locator("#q").click()
        page.keyboard.press("Escape")
        # Emptied, where the browser does that; else the key was the panel's.
        assert is_open(page) is (page.locator("#q").input_value() == "")
        page.keyboard.press("Escape")
        assert not is_open(page)
        # Either way, as they are told apart.
        for emptied in (True, False):
            ask(page)
            page.locator("#q").fill("Half typed")
            page.evaluate(
                """(emptied) => { const at = document.getElementById('q');
                    const key = (type) => at.dispatchEvent(new KeyboardEvent(type,
                      {key: 'Escape', bubbles: true, cancelable: true}));
                    window.went = key('keydown');
                    if (emptied) at.value = '';
                    key('keyup'); }""",
                emptied,
            )
            assert page.evaluate("window.went")
            assert is_open(page) is emptied
            if emptied:
                page.keyboard.press("Escape")
        # A key that ends an input method's words, as Safari sends it.
        ask(page)
        page.evaluate("""() => { const event = new KeyboardEvent('keydown',
            {key: 'Escape', bubbles: true, cancelable: true});
            Object.defineProperty(event, 'keyCode', {value: 229});
            document.getElementById('stage').dispatchEvent(event); }""")
        assert is_open(page)


def check_returned_focus_is_in_view(browser):
    """Focus that goes back to a control out of view brings it just into
    view (UI-A-005), in the page and in a box that scrolls; one in view
    moves nothing."""
    with opened(browser, width=1920, height=500) as (page, _):
        for way in ("Escape", "Close"):
            ask(page)
            page.evaluate("scrollTo(0, 400)")
            if way == "Escape":
                page.keyboard.press("Escape")
            else:
                page.locator("[data-help-close]").click()
            assert focused(page) == "help"
            at = page.locator("#help").bounding_box()
            assert -1 <= at["y"] <= 2, (way, at)
        page.evaluate("scrollTo(0, 0)")
        # From memory, on a page that was scrolled.
        ask(page)
        page.reload()
        ready(page)
        page.evaluate("scrollTo(0, 400)")
        page.locator("[data-help-close]").click()
        assert -1 <= page.locator("#help").bounding_box()["y"] <= 2
        page.evaluate("""() => { const box = document.getElementById('table');
            box.style.width = '20rem';
            const link = document.getElementById('several-help').cloneNode(true);
            link.id = 'in-box';
            document.querySelector('.actions-cell').append(link); }""")
        page.evaluate("document.getElementById('table').scrollLeft = 10000")
        ask(page, "#in-box")
        page.evaluate("document.getElementById('table').scrollLeft = 0")
        page.keyboard.press("Escape")
        assert focused(page) == "in-box"
        box = page.locator("#table").bounding_box()
        at = page.locator("#in-box").bounding_box()
        assert at["x"] + at["width"] <= box["x"] + box["width"] + 1


def check_printing(browser):
    """Printing does not close it, though paper is narrower than 60rem, nor
    print it, nor cut the page short."""
    with opened(browser) as (page, _):
        ask(page)
        page.locator("#plain").click()
        page.evaluate("document.activeElement.blur()")
        page.emulate_media(media="print")
        page.set_viewport_size({"width": 720, "height": 800})
        page.wait_for_timeout(100)
        assert page.evaluate(
            "getComputedStyle(document.documentElement).overflowY"
        ) in (
            "visible",
            "auto",
        )
        assert not page.locator("#help-panel").is_visible()
        page.set_viewport_size({"width": 1366, "height": 800})
        page.emulate_media(media="null")
        page.wait_for_timeout(100)
        assert is_open(page)
        if page.context.browser.browser_type.name == "chromium":
            page.pdf()
            page.wait_for_timeout(100)
            assert is_open(page)


def check_opening_moves_nothing(browser):
    """No element moves, changes size or scrolls, opening or closing, at any
    width (UI-R-011)."""
    for width in (*NARROW, *FLOATING):
        with opened(browser, width=width, height=700) as (page, _):
            for scroll in (0, 10):
                page.evaluate("(y) => scrollTo(0, y)", scroll)
                before = layout(page)
                # As a press does, with no scroll of a test's own first.
                page.evaluate("document.getElementById('help').click()")
                ready(page)
                assert layout(page) == before, (width, scroll)
                page.keyboard.press("Escape")
                assert not is_open(page)
                assert layout(page) == before, (width, scroll)


def check_the_page_stays_usable(browser):
    """No scrim and nothing inert: with the panel open the page's controls
    work and keep what was typed; on top, the panel's own points are its."""
    with opened(browser) as (page, _):
        page.evaluate("""() => document.getElementById('plain')
            .addEventListener('click', () => { window.presses = 1; })""")
        page.locator("#stage").fill("Half typed")
        ask(page)
        hidden = "[inert], [aria-hidden=true]:not(svg, .spinner)"
        assert page.locator(hidden).count() == 0
        page.locator("#plain").click()
        assert page.evaluate("window.presses") == 1
        page.locator("#stage").click()
        page.keyboard.press("End")
        page.keyboard.type("!")
        assert is_open(page)
        assert page.locator("#stage").input_value() == "Half typed!"
        covered = page.evaluate("""() => {
            const panel = document.getElementById('help-panel');
            const r = panel.getBoundingClientRect(), out = [];
            for (const fx of [.02, .5, .98]) for (const fy of [.02, .3, .6, .98]) {
              const hit = document.elementFromPoint(
                r.left + r.width * fx, r.top + r.height * fy);
              if (!panel.contains(hit)) out.push([fx, fy, hit && hit.id]);
            }
            return out;
        }""")
        assert covered == []


def check_a_section_link(browser):
    """A link by a heading opens the topic at its section: focus goes on to
    it, unless the person has moved on, and back to the link on closing. A
    link that went away gives focus to the Help control."""
    at_top = """(id) => { const body = document.querySelector('[data-help-body]');
        const gap = document.getElementById(id).getBoundingClientRect().top
          - body.getBoundingClientRect().top; return gap >= 0 && gap < 60; }"""
    with opened(browser, plan={"requests": "hold"}) as (page, server):
        page.locator("#several-help").click()
        assert focused(page) == "help-panel-heading"
        server.let_go()
        ready(page)
        assert focused(page) == "help-requests-several"
        assert page.evaluate(at_top, "help-requests-several")
        # The section is heard as it takes focus, so not its topic's title.
        assert heard(page) == [LOADING]
        assert memory(page) == "/help/requests/#help-requests-several"
        assert page.url == f"{ORIGIN}/"
        page.keyboard.press("Escape")
        assert focused(page) == "several-help"
        # The topic is here: the same, at once.
        page.keyboard.press("Enter")
        assert focused(page) == "help-requests-several"
        page.evaluate("document.getElementById('several-help').remove()")
        page.keyboard.press("Escape")
        assert not is_open(page)
        assert focused(page) == "help"
    with opened(browser, width=1920, plan={"requests": "hold"}) as (page, server):
        page.locator("#several-help").click()
        page.locator("#stage").click()
        server.let_go()
        ready(page)
        assert focused(page) == "stage"
        assert page.evaluate(at_top, "help-requests-several")


def check_from_a_toggletips_note(browser):
    """A link in an "i" note: focus moving into the panel closes the note,
    so closing the panel gives focus to the note's button."""
    with opened(browser) as (page, _):
        tip = page.locator('[aria-controls="stage-tip"]')
        for press in ("pointer", "key"):
            for way in ("Escape", "Close"):
                tip.click()
                if press == "pointer":
                    page.locator("#stage-link").click()
                else:
                    tab(page)
                    assert focused(page) == "stage-link"
                    page.keyboard.press("Enter")
                ready(page)
                assert is_open(page)
                assert focused(page) == "help-requests-stages"
                assert not page.locator("#stage-tip").is_visible()
                assert tip.get_attribute("aria-expanded") == "false"
                if way == "Escape":
                    page.keyboard.press("Escape")
                else:
                    page.locator("[data-help-close]").click()
                assert not is_open(page)
                assert focused(page) == "stage-tip", (press, way)


def check_links_in_the_panel(browser):
    """A topic's link to a topic opens it in the panel, one to its own
    section goes there; any other, and a new tab, are the browser's. The
    opener stays what it was."""
    with opened(browser, width=1920) as (page, server):
        ask(page, "#several-help")
        links = page.locator("[data-help-topic] a")
        page.evaluate("""() => { window.went = [];
            document.addEventListener('click', (event) => {
              const link = event.target.closest('a');
              if (link && !event.defaultPrevented) {
                window.went.push(link.getAttribute('href'));
                event.preventDefault();
              }
            }); }""")
        links.filter(has_text="Stages").click()
        assert focused(page) == "help-requests-stages"
        assert server.paths() == ["requests"]
        assert page.url == f"{ORIGIN}/"
        for words, href in (("a page", "/elsewhere/"), ("All topics", "/help/")):
            links.filter(has_text=words).click()
            assert page.evaluate("window.went.pop()") == href
        for modifier in ("Control", "Meta", "Shift", "Alt"):
            links.filter(has_text="Limits").evaluate(
                "(link, key) => link.dispatchEvent(new MouseEvent('click', {"
                "bubbles: true, cancelable: true, [key]: true}))",
                {"Control": "ctrlKey", "Meta": "metaKey"}.get(
                    modifier, f"{modifier.lower()}Key"
                ),
            )
            assert page.evaluate("window.went.pop()") == "/help/limits/", modifier
        for name, value in (("target", "_blank"), ("download", "")):
            link = links.filter(has_text="Limits")
            link.evaluate("(a, [n, v]) => a.setAttribute(n, v)", [name, value])
            link.click()
            assert page.evaluate("window.went.pop()") == "/help/limits/", name
            link.evaluate("(a, n) => a.removeAttribute(n)", name)
        links.filter(has_text="Limits").click()
        assert focused(page) == "help-panel-heading"
        ready(page, "Limits help")
        assert page.evaluate("window.went.length") == 0
        assert memory(page) == "/help/limits/"
        full = page.locator("#help-panel .help-panel-foot [data-help-full]")
        assert full.evaluate("(link) => link.pathname") == "/help/limits/"
        page.keyboard.press("Escape")
        assert focused(page) == "several-help"
        # The next press of the Help control is the page's own topic.
        ask(page)
        assert server.paths() == ["requests", "limits", "requests"]


def check_an_answer_too_late(browser):
    """Only the topic last asked for is shown, and none in a closed panel."""
    with opened(browser, width=1920, plan={"requests": "hold"}) as (page, server):
        page.locator("#help").click()
        page.evaluate("""() => { const link = document.getElementById('several-help');
            link.href = '/help/limits/'; link.click(); }""")
        ready(page, "Limits help")
        server.let_go()
        page.wait_for_timeout(200)
        ready(page, "Limits help")
        page.keyboard.press("Escape")
        page.locator("#help").click()
        assert state(page) == "loading"
        # Back to what it holds, while another is still out.
        page.evaluate("document.getElementById('several-help').click()")
        ready(page, "Limits help")
        server.let_go()
        page.wait_for_timeout(200)
        ready(page, "Limits help")
        page.locator("#help").click()
        assert not is_open(page)
        page.locator("#help").click()
        assert state(page) == "loading"
        page.keyboard.press("Escape")
        said = heard(page)
        server.let_go()
        page.wait_for_timeout(200)
        assert not is_open(page)
        assert state(page) == "loading"
        assert heard(page) == said and FAILED not in said


# ---- The checks: focus is never left under it -----------------------------


def check_keyboard_focus_is_never_hidden(browser):
    """WCAG 2.2, 2.4.11, with real keys: wherever Tab or Shift+Tab lands in
    the page, at any width, the panel hides no part of a control; it closes
    over those it covers, stays open by the rest, and keeps its memory."""
    for width in (*NARROW, *FLOATING):
        with opened(browser, width=width) as (page, _):
            page.evaluate("document.getElementById('help').click()")
            ready(page)
            # Open again as each key goes down, wherever focus is: the key
            # moves it under an open panel.
            page.evaluate("""() => document.addEventListener('keydown', () => {
                document.getElementById('help-panel').hidden = false; }, true)""")
            for back in (False, True):
                stayed, closed, seen = [], [], set()
                page.evaluate(
                    "(back) => { const at = document.getElementById("
                    "back ? 'last' : 'skip'); at.focus(); }",
                    back,
                )
                for _ in range(40):
                    tab(page, back)
                    page.wait_for_timeout(30)
                    at = focused(page)
                    if page.evaluate(
                        "document.activeElement === document.body"
                        " || document.getElementById('help-panel')"
                        ".contains(document.activeElement)"
                    ):
                        break
                    if at in seen:
                        break
                    seen.add(at)
                    hidden, points = page.evaluate(HIDDEN)
                    # Focus scrolls it into place a frame or more later.
                    for _wait in range(40):
                        if hidden == 0 or at in ("table", "main"):
                            break
                        page.wait_for_timeout(50)
                        hidden, points = page.evaluate(HIDDEN)
                    is_shown = page.locator("#help-panel").is_visible()
                    (stayed if is_shown else closed).append(at)
                    assert points, (width, at)
                    if at in ("table", "main"):
                        assert hidden < points, (width, at)
                    else:
                        assert hidden == 0, (width, at, back)
                    assert memory(page) == "/help/requests/"
                assert len(seen) > 8, (width, seen)
                if width < 960:
                    assert stayed == [], width
                elif width in (1366, 1440):
                    assert {"row-action", "straddle", "far"} <= set(closed)
                    assert ("right" in closed) is (width == 1366)
                    assert {"stage", "plain", "row-link", "table"} <= set(stayed)
                elif width == 1920:
                    assert closed == [], width


def check_focus_under_it_closes_it(browser):
    """Keyboard focus on a covered control closes the panel and stays; the
    remembered state is kept, so the next page opens it again."""
    with opened(browser) as (page, server):
        ask(page)
        page.locator("#plain").focus()
        assert is_open(page)
        tab(page)
        assert focused(page) == "right"
        assert not is_open(page)
        assert memory(page) == "/help/requests/"
        page.reload()
        ready(page)
        assert is_open(page)
        # Opened again by a person, it is a panel like any other.
        page.evaluate("document.getElementById('help').click()")
        assert not is_open(page)
        assert memory(page) is None


def check_script_focus_under_it_closes_it(browser):
    """Focus a script moves onto a covered control closes the panel too,
    whatever the last input, and stays: one returned to a control, an error
    summary, a closing dialog's. A heading counts by its words."""
    with opened(browser) as (page, _):
        for name in ("right", "errors", "edge-heading", "straddle"):
            for last in ("key", "press"):
                ask(page)
                if last == "press":
                    page.locator("#plain").click()
                else:
                    page.locator("#plain").focus()
                    page.keyboard.press("Enter")
                assert is_open(page)
                focus(page, name)
                assert not is_open(page), (name, last)
                assert focused(page) == name
                assert memory(page) == "/help/requests/"
        # In the press's own handler, whatever was pressed.
        for when in ("mousedown", "mouseup", "click"):
            ask(page)
            page.evaluate(
                """(when) => document.getElementById('plain').addEventListener(when,
                    () => document.getElementById('right').focus(), {once: true})""",
                when,
            )
            page.locator("#plain").click()
            until(page, "document.getElementById('help-panel').hidden")
            page.mouse.move(1, 1)
        # A heading whose box, not its words, runs under the panel; the box
        # around the page; a table's region in part.
        for name in ("wide-heading", "main", "table"):
            ask(page)
            focus(page, name)
            assert is_open(page), name
            page.keyboard.press("Escape")


def check_a_closing_dialogs_focus_closes_it(browser):
    """A dialog that closes gives focus back to its opener; under the panel,
    that closes the panel. Escape closes the dialog alone."""
    with opened(browser) as (page, _):
        focus(page, "open-dialog")
        ask(page, "#several-help")
        page.evaluate("""() => {
            const dialog = document.getElementById('dialog');
            document.getElementById('open-dialog').focus({preventScroll: true});
            document.getElementById('help-panel').hidden = false;
            document.getElementById('help').setAttribute('aria-expanded', 'true');
            dialog.showModal(); }""")
        page.keyboard.press("Escape")
        until(page, "!document.getElementById('dialog').open")
        assert focused(page) == "open-dialog"
        assert not is_open(page)
        assert memory(page) == "/help/requests/#help-requests-several"
    with opened(browser, width=1000) as (page, _):
        ask(page)
        page.evaluate("document.getElementById('dialog').showModal()")
        # Controls drawn over the panel are not under it.
        page.locator("#limit").focus()
        assert is_open(page)
        page.keyboard.press("Escape")
        until(page, "!document.getElementById('dialog').open")
        assert is_open(page)
        assert memory(page) == "/help/requests/"


def check_pointer_use_leaves_it_open(browser):
    """A press that gives focus to a control partly under the panel, itself
    or by its label, leaves it open; a script that then puts focus there
    again closes it. (A label's press to a control wholly under it closes
    it: ``check_a_label_to_a_control_wholly_under_it``.)"""
    with opened(browser) as (page, _):
        ask(page)
        box = page.locator("#straddle").bounding_box()
        page.mouse.click(box["x"] + 20, box["y"] + box["height"] / 2)
        assert focused(page) == "straddle"
        assert is_open(page)
        page.keyboard.type("kept")
        # Scrolling or resizing, with the control in use by the pointer.
        page.mouse.wheel(0, 40)
        page.set_viewport_size({"width": 1360, "height": 800})
        page.wait_for_timeout(100)
        assert is_open(page)
        page.locator("#plain").focus()
        page.locator("label[for=straddle]").click()
        assert focused(page) == "straddle"
        assert is_open(page)
        page.locator("#plain").focus()
        focus(page, "straddle")
        assert not is_open(page)
        ask(page)
        # Pressed again, it has focus already: the press gave it nothing.
        for _press in range(2):
            page.mouse.click(box["x"] + 20, box["y"] + box["height"] / 2)
        assert is_open(page)
        page.locator("#plain").focus()
        focus(page, "straddle")
        assert not is_open(page)
    # A finger's press.
    with opened(browser, width=1366, has_touch=True) as (page, _):
        ask(page)
        box = page.locator("#straddle").bounding_box()
        page.touchscreen.tap(box["x"] + 20, box["y"] + box["height"] / 2)
        until(page, "document.activeElement.id === 'straddle'")
        assert is_open(page)


def wholly_under(page, name):
    """Whether all of the element's inline place is under the open panel."""
    return page.evaluate(
        """(id) => { const at = document.getElementById(id).getBoundingClientRect();
            const over = document.getElementById('help-panel').getBoundingClientRect();
            return at.left >= over.left && at.right <= over.right; }""",
        name,
    )


def check_a_label_to_a_control_wholly_under_it(browser):
    """UI-R-006 (Administrator, 2026-12-09, #2616): a press on a label that
    gives focus to a control wholly under the panel closes it, as keyboard
    focus there does; focus stays on the control and the memory is kept. A
    label whose control is in view leaves it open."""
    with opened(browser) as (page, _):
        ask(page)
        assert wholly_under(page, "far")
        page.locator("#stage-label").click()
        assert focused(page) == "stage"
        assert is_open(page)
        page.locator("#far-label").click()
        assert page.locator("#far").is_checked()
        # WebKit on a Mac gives a checkbox no focus from its label; then
        # nothing under the panel has focus, and it stays open.
        if focused(page) == "far":
            assert not is_open(page)
            assert memory(page) == "/help/requests/"
        else:
            assert page.context.browser.browser_type.name == "webkit"
            assert is_open(page)
        # A text field, which every engine gives focus from its label.
        page.evaluate("""() => { const field = document.createElement('input');
            field.id = 'far-text';
            field.style.width = '6rem';
            document.getElementById('far').after(field);
            const line = document.createElement('p');
            const label = document.createElement('label');
            label.htmlFor = 'far-text';
            label.id = 'far-text-label';
            label.textContent = 'Far text';
            line.append(label);
            document.getElementById('far-label').closest('p').after(line); }""")
        page.keyboard.press("Escape")
        ask(page)
        assert wholly_under(page, "far-text")
        page.locator("#far-text-label").click()
        assert focused(page) == "far-text"
        assert not is_open(page)
        assert memory(page) == "/help/requests/"
        page.keyboard.type("kept")
        assert page.locator("#far-text").input_value() == "kept"


def check_a_wide_label_that_holds_its_control(browser):
    """A label that holds its control is what the person sees of it: one
    that straddles the panel's edge is partly in view, so a press on its
    words there leaves the panel open, though the control at its far end is
    wholly under it; a script's later focus there closes it (UI-R-006)."""
    with opened(browser) as (page, _):
        page.evaluate("""() => { const label = document.createElement('label');
            label.id = 'wide-label';
            label.style.display = 'flex';
            const words = document.createElement('span');
            words.id = 'wide-words';
            words.textContent = 'Wide';
            const field = document.createElement('input');
            field.id = 'wide';
            field.style.width = '6rem';
            field.style.marginInlineStart = 'auto';
            label.append(words, field);
            const line = document.createElement('div');
            line.append(label);
            document.getElementById('far-label').closest('p').after(line); }""")
        ask(page)
        assert wholly_under(page, "wide")
        assert not wholly_under(page, "wide-label")
        page.locator("#wide-words").click()
        assert focused(page) == "wide"
        assert is_open(page)
        page.locator("#plain").focus()
        focus(page, "wide")
        assert not is_open(page)


def check_a_press_that_ends_elsewhere(browser):
    """A press that gave no focus (the control had it) and sent no click does
    not make a script's later focus on that control the pointer's."""
    with opened(browser) as (page, _):
        box = page.locator("#straddle").bounding_box()
        for ending in ("mouseup", "pointercancel"):
            ask(page)
            page.mouse.click(box["x"] + 20, box["y"] + box["height"] / 2)
            page.evaluate(
                """(ending) => {
                    document.getElementById('straddle').dispatchEvent(
                      new MouseEvent('mousedown', {bubbles: true}));
                    document.body.dispatchEvent(new MouseEvent(ending,
                      {bubbles: true})); }""",
                ending,
            )
            page.locator("#plain").focus()
            assert is_open(page)
            focus(page, "straddle")
            assert not is_open(page), ending


def check_the_window_left_and_come_back_to(browser):
    """Coming back to the window sends focus again to the control that has
    it: if the pointer put it there, the panel stays; focus moved there by a
    script, while away or after, closes it."""
    back = """() => document.activeElement.dispatchEvent(
        new FocusEvent('focusin', {bubbles: true}))"""
    with opened(browser) as (page, _):
        ask(page)
        box = page.locator("#straddle").bounding_box()
        page.mouse.click(box["x"] + 20, box["y"] + box["height"] / 2)
        for _time in range(2):
            page.evaluate("window.dispatchEvent(new Event('blur'))")
            page.evaluate(back)
            assert is_open(page)
        # With no window left, it is a focus like any other.
        page.evaluate(back)
        assert not is_open(page)
        ask(page)
        page.mouse.click(box["x"] + 20, box["y"] + box["height"] / 2)
        page.evaluate("window.dispatchEvent(new Event('blur'))")
        focus(page, "right")
        assert not is_open(page)
        ask(page)
        page.mouse.click(box["x"] + 20, box["y"] + box["height"] / 2)
        page.evaluate("window.dispatchEvent(new Event('blur'))")
        focus(page, "plain")
        assert is_open(page)
        focus(page, "straddle")
        assert not is_open(page)


def check_what_moves_under_it_closes_it(browser):
    """A focused control that a scroll, a sliding panel or a smaller window
    puts under the panel closes it."""
    with opened(browser, width=1920) as (page, _):
        ask(page)
        page.locator("#right").focus()
        assert is_open(page)
        page.set_viewport_size({"width": 1366, "height": 800})
        until(page, "document.getElementById('help-panel').hidden")
        assert focused(page) == "right"
        assert memory(page) == "/help/requests/"
    with opened(browser) as (page, _):
        # A table that stands under the panel, its action out of view past it.
        page.evaluate("""() => { const at = document.getElementById('table');
            at.style.marginLeft = '60rem'; at.style.width = '12rem'; }""")
        ask(page)
        page.evaluate("""() => document.getElementById('row-action')
            .focus({preventScroll: true})""")
        page.wait_for_timeout(200)
        assert is_open(page)
        page.evaluate("document.getElementById('table').scrollLeft = 10000")
        until(page, "document.getElementById('help-panel').hidden")
        assert focused(page) == "row-action"
    with opened(browser) as (page, _):
        # A window's own event, with nothing else to tell of the move.
        ask(page)
        page.locator("#plain").focus()
        page.wait_for_timeout(200)
        page.evaluate("""() => { document.getElementById('plain').style.transform
            = 'translateX(70rem)'; }""")
        page.wait_for_timeout(200)
        assert is_open(page)
        page.evaluate("window.dispatchEvent(new Event('resize'))")
        assert not is_open(page)
    with opened(browser) as (page, _):
        # A control that a redrawn page makes wider.
        ask(page)
        page.locator("#q").focus()
        assert is_open(page)
        page.evaluate("document.getElementById('q').style.width = '70rem'")
        until(page, "document.getElementById('help-panel').hidden")
        assert focused(page) == "q"
    with opened(browser, reduced_motion="no-preference") as (page, _):
        # Focus that lands under where it will be, as it slides in.
        page.evaluate("""() => { document.getElementById('help').click();
            document.getElementById('straddle').focus(); }""")
        until(page, "document.getElementById('help-panel').hidden")
        assert focused(page) == "straddle"


# ---- The checks: what is remembered ---------------------------------------


def check_it_is_remembered(browser):
    """Open at another topic, it opens there again as its page reloads, with
    no focus taken and nothing said; closing that gives focus to the Help
    control, Escape too with focus on no control (#2616); and the next page
    starts closed."""
    with opened(browser, width=1920) as (page, server):
        ask(page)
        page.locator("[data-help-topic] a", has_text="Limits").click()
        ready(page, "Limits help")
        for way in ("Escape", "Close", "Help"):
            if way != "Escape":
                page.locator("#help").click()
                ready(page)
                page.locator("[data-help-topic] a", has_text="Limits").click()
                ready(page, "Limits help")
            page.reload()
            ready(page, "Limits help")
            assert is_open(page)
            assert focused(page) in ("BODY", "Skip to content") or page.evaluate(
                "document.activeElement === document.body"
            )
            assert heard(page) == []
            assert page.locator("[data-help-arriving]").count() == 0
            assert memory(page) == "/help/limits/"
            if way == "Escape":
                page.keyboard.press("Escape")
            elif way == "Close":
                page.locator("[data-help-close]").click()
            else:
                page.locator("#help").click()
            assert not is_open(page)
            assert focused(page) == "help", way
            page.reload()
            page.wait_for_timeout(200)
            assert not is_open(page)
        assert all(sent.items() >= READ_HEADERS.items() for _, _, sent in server.reads)


def check_another_page_opens_at_its_own_topic(browser):
    """Left open on another page, it opens at this page's own topic, never
    the other page's, with no focus taken and nothing said (#3196); an
    address with no page does the same, and a page that comes back as it was
    left stays at its own topic, reading nothing again."""
    shown_again = """() => window.dispatchEvent(
        new PageTransitionEvent('pageshow', {persisted: true}))"""
    for elsewhere in ("/help/limits/", "/help/requests/#help-requests-stages", ""):
        with opened(
            browser, width=1920, remember="/help/limits/", remembered_on=elsewhere
        ) as (page, server):
            ready(page)
            assert is_open(page)
            assert server.paths() == ["requests"], elsewhere
            assert heard(page) == []
            assert page.evaluate("document.activeElement === document.body")
            # It is this page's now, so the page it was opened on opens at
            # its own topic too when the person goes back there.
            assert memory(page) == OWN
            # Closed here, it stays closed.
            page.locator("[data-help-close]").click()
            assert memory(page) is None
            page.reload()
            page.wait_for_timeout(200)
            assert not is_open(page)
    with opened(browser, width=1920) as (page, server):
        ask(page)
        count = len(server.paths())
        hold(page, "/help/limits/", "/help/limits/")
        page.evaluate(shown_again)
        page.wait_for_timeout(200)
        assert is_open(page)
        assert len(server.paths()) == count


def check_a_remembered_section(browser):
    """It opens at the section, and still takes no focus."""
    with opened(
        browser, width=1920, remember="/help/requests/#help-requests-stages"
    ) as (page, _):
        ready(page)
        assert page.evaluate("document.querySelector('[data-help-body]').scrollTop") > 0
        assert page.evaluate("document.activeElement === document.body")
        assert page.evaluate("[scrollX, scrollY]") == [0, 0]


def check_no_storage_means_closed(browser):
    """Storage that is missing or refused, or that holds no topic's address,
    starts the page closed, reads nothing, and breaks nothing."""
    refused = """Object.defineProperty(window, 'localStorage', {configurable: true,
        get() { throw new DOMException('refused', 'SecurityError'); }});"""
    missing = """Object.defineProperty(window, 'localStorage', {configurable: true,
        value: undefined});"""
    full = """Storage.prototype.setItem = () => {
        throw new DOMException('full', 'QuotaExceededError'); };"""
    for script in (refused, missing, full):
        with opened(browser, script=script, width=1920) as (page, server):
            assert not is_open(page) and server.reads == []
            ask(page)
            page.keyboard.press("Escape")
            assert focused(page) == "help"
            ask(page)
            page.reload()
            page.wait_for_timeout(200)
            assert not is_open(page)
    for stored in (
        "",
        "http://elsewhere.test/help/limits/",
        "//elsewhere.test/help/limits/",
        "/elsewhere/",
        "/help/",
        "/help/limits/?x=1",
        "/help/../elsewhere/",
        "/help/%2e%2e/elsewhere/",
        "javascript:alert(1)",
        "http://[",
    ):
        with opened(browser, remember=stored, width=1920) as (page, server):
            page.wait_for_timeout(100)
            assert not is_open(page), stored
            assert server.reads == [], stored


def check_not_reopened_over_focus(browser):
    """A control a page gives focus as it loads is not covered by the panel
    it remembers, whichever comes first; the state is kept."""
    early = """new MutationObserver((_, me) => {
            const at = document.getElementById('right');
            if (at && document.getElementById('help-panel')) {
              me.disconnect();
              at.focus();
              // Not even for a moment.
              const panel = document.getElementById('help-panel');
              window.showedOver = false;
              new MutationObserver(() => {
                window.showedOver ||= !panel.hidden;
              }).observe(panel, {attributes: true, attributeFilter: ['hidden']});
            }
        }).observe(document, {childList: true, subtree: true});"""
    for script, name in ((early, "right"), ("", "right"), ("", "straddle")):
        with opened(browser, remember="/help/limits/", script=script) as (page, _):
            if script:
                assert page.evaluate("window.showedOver") is False
            if not script:
                ready(page, "Limits help")
                focus(page, name)
            assert focused(page) == name
            assert not is_open(page)
            assert memory(page) == "/help/limits/"


def check_the_back_button(browser):
    """A page that comes back as it was left follows what was remembered
    since: closed if it was closed, open at the other topic if it changed."""
    shown_again = """() => window.dispatchEvent(
        new PageTransitionEvent('pageshow', {persisted: true}))"""
    with opened(browser, width=1920) as (page, _):
        ask(page)
        hold(page, "/help/limits/")
        page.evaluate(shown_again)
        ready(page, "Limits help")
        assert is_open(page)
        page.evaluate("(key) => localStorage.removeItem(key)", KEY)
        page.evaluate(shown_again)
        assert not is_open(page)
        hold(page, "/help/limits/")
        # Nothing changed: focus in it stays, and nothing is read again.
        ask(page, "#several-help")
        count = len(page.evaluate("performance.getEntriesByType('resource')"))
        page.evaluate(shown_again)
        assert is_open(page)
        assert focused(page) == "help-requests-several"
        assert count == len(page.evaluate("performance.getEntriesByType('resource')"))
        page.keyboard.press("Escape")
        assert focused(page) == "several-help"
        hold(page, "/help/limits/")
        # An ordinary load's own event changes nothing.
        page.evaluate("window.dispatchEvent(new PageTransitionEvent('pageshow'))")
        assert not is_open(page)
        page.set_viewport_size({"width": 700, "height": 800})
        page.evaluate(shown_again)
        assert not is_open(page)
        assert memory(page) == "/help/limits/"


# ---- The checks: below 60rem ----------------------------------------------


def check_a_sheet_below_60rem(browser):
    """Full height and width, Close at its top, the page behind it still; it
    opens only when asked for, and focus outside it closes it."""
    for width in (*NARROW, 959):
        with opened(browser, width=width, height=640, remember="/help/limits/") as (
            page,
            server,
        ):
            page.wait_for_timeout(100)
            assert not is_open(page) and server.reads == []
            assert memory(page) == "/help/limits/"
            page.evaluate("scrollTo(0, 10)")
            page.evaluate("document.getElementById('help').click()")
            ready(page)
            assert is_open(page)
            assert focused(page) == "help-panel-heading"
            box = page.locator("#help-panel").bounding_box()
            inner = page.evaluate("document.documentElement.offsetWidth")
            assert (box["x"], box["y"], box["height"]) == (0, 0, 640)
            assert inner <= box["width"] <= width
            closing = page.locator("[data-help-close]").bounding_box()
            assert closing["y"] < 20 and closing["width"] >= 24
            assert page.evaluate(
                "document.documentElement.scrollWidth"
                " <= document.documentElement.clientWidth"
            )
            topic = page.locator("[data-help-body]")
            assert topic.evaluate("(b) => b.scrollWidth <= b.clientWidth")
            # A wheel over it scrolls the topic and never the page.
            page.mouse.move(width / 2, 300)
            page.mouse.wheel(0, 300)
            until(page, "document.querySelector('[data-help-body]').scrollTop > 0")
            for _ in range(8):
                page.mouse.wheel(0, 4000)
            # Nor over what does not scroll in it.
            page.mouse.move(width / 2, 15)
            page.mouse.wheel(0, 400)
            page.wait_for_timeout(150)
            assert page.evaluate("scrollY") == 10
            page.locator("[data-help-close]").click()
            assert not is_open(page)
            assert focused(page) == "help"
            assert page.evaluate("scrollY") == 10
            page.evaluate("scrollTo(0, 120)")
            assert page.evaluate("scrollY") == 120
            page.evaluate("document.getElementById('help').click()")
            focus(page, "stage")
            assert not is_open(page)
            assert focused(page) == "stage"
            assert memory(page) == "/help/requests/"


def check_a_window_that_narrows(browser):
    """A floating panel becomes a sheet only if the person is in it; else it
    closes and is remembered. A wide page does not bring it back by itself."""
    with opened(browser, width=1366) as (page, _):
        ask(page)
        page.set_viewport_size({"width": 700, "height": 800})
        page.wait_for_timeout(150)
        assert is_open(page)
        page.locator("[data-help-close]").click()
        page.set_viewport_size({"width": 1366, "height": 800})
        ask(page)
        page.locator("#plain").click()
        page.evaluate("document.activeElement.blur()")
        assert is_open(page)
        page.set_viewport_size({"width": 700, "height": 800})
        until(page, "document.getElementById('help-panel').hidden")
        assert memory(page) == "/help/requests/"
        page.set_viewport_size({"width": 1366, "height": 800})
        page.wait_for_timeout(100)
        assert not is_open(page)


# ---- The checks: the read -------------------------------------------------


def check_the_read_is_passive(browser):
    """One GET, with the passive header (UI-S-003), to the topic's own page
    address without its section; opening again reads nothing again. The stub
    endpoint keeps the contract it documents."""
    with opened(browser, width=1920) as (page, server):
        ask(page, "#several-help")
        page.keyboard.press("Escape")
        ask(page)
        ((method, path, sent),) = server.reads
        assert (method, path) == ("GET", "/help/requests/")
        assert sent.items() >= READ_HEADERS.items()
        # Left alone, it reads nothing more.
        page.wait_for_timeout(500)
        assert len(server.reads) == 1
    for plan in ("ready", "missing", "signed-out"):
        server = Server()
        server.plan["requests"] = plan
        assert answer_problems(*server.topic("/help/requests/")) == [], plan


def failing(page, server, words, name):
    """A press of Help that ends in the state ``name``, said once."""
    count = len(server.reads)
    page.evaluate("window.heard.length = 0")
    page.locator("#help").click()
    in_state(page, name)
    shown = page.locator(f'[data-help-state="{name}"]')
    assert shown.is_visible()
    assert " ".join(shown.text_content().split()) == words
    assert heard(page) == [LOADING, words]
    assert is_open(page)
    assert focused(page) == "help-panel-heading"
    assert page.locator("#stage").input_value() == "Half typed"
    full = page.locator("#help-panel .help-panel-foot [data-help-full]")
    assert full.evaluate("(link) => link.pathname") == "/help/requests/"
    # It is not read again by itself.
    page.wait_for_timeout(300)
    assert len(server.reads) == count + 1
    page.keyboard.press("Escape")
    assert focused(page) == "help"


def check_a_failed_read_says_so(browser):
    """A read that fails says so in the panel, once, with the topic's full
    page; nothing else on the page changes; asking again reads again."""

    def fulfil(**answer):
        """An answer that is not the panel's fragment."""
        return lambda route: route.fulfill(**answer)

    html = {"Content-Type": "text/html"}
    region = {"X-ParishKit-Region": "help"}
    plans = {
        "network": "network",
        "missing": "missing",
        "error": fulfil(status=500, body="<h1>Error</h1>", headers=html | region),
        "a whole page": fulfil(body="<h1>Sign in</h1>", headers=html),
        "another region": fulfil(
            body="<h3>Rows</h3>", headers=html | {"X-ParishKit-Region": "rows"}
        ),
        "not HTML": fulfil(
            body="<h3>Rows</h3>", headers={"Content-Type": "application/json"} | region
        ),
        "nothing": fulfil(body=" ", headers=html | region),
        "a 401 of another kind": fulfil(status=401, body="<h1>No</h1>", headers=html),
        "a 401 of another JSON": fulfil(
            status=401,
            body='{"error": "other"}',
            headers={"Content-Type": "application/json"},
        ),
        "no content": fulfil(status=204, headers=html | region),
    }
    with opened(browser, width=1920) as (page, server):
        page.locator("#stage").fill("Half typed")
        for name, plan in plans.items():
            server.plan["requests"] = plan
            try:
                failing(page, server, FAILED, "failed")
            except AssertionError as error:
                raise AssertionError(name) from error
        link = page.locator('[data-help-state="failed"] [data-help-full]')
        assert link.evaluate("(link) => link.pathname") == "/help/requests/"
        del server.plan["requests"]
        ask(page)
        assert state(page) == "ready"


def check_no_answer_is_a_failure(browser):
    """A read that gets no answer stops after a while, and says so."""
    with opened(browser, width=1920, plan={"requests": "hold"}) as (page, server):
        page.clock.install()
        warned = []
        page.on("console", lambda message: warned.append(message.text))
        page.locator("#help").click()
        page.clock.fast_forward(19_000)
        assert state(page) == "loading"
        page.clock.fast_forward(2_000)
        in_state(page, "failed")
        assert heard(page) == [LOADING, FAILED]
        assert any("20000 ms" in text for text in warned)


def check_a_signed_out_read_says_so(browser):
    """The standard 401 says the session ended, in the panel, once, and the
    page keeps its edits and reads nothing more by itself."""
    with opened(browser, width=1920, plan={"requests": "signed-out"}) as (
        page,
        server,
    ):
        page.locator("#stage").fill("Half typed")
        for _ in range(2):
            failing(page, server, SIGNED_OUT, "signed-out")
        assert all(method == "GET" for method, _, _ in server.reads)
        assert all(sent.items() >= READ_HEADERS.items() for _, _, sent in server.reads)
        assert page.url == f"{ORIGIN}/"
        # Signed in again, asking again works.
        server.plan.clear()
        ask(page)
    with opened(
        browser, width=1920, remember="/help/limits/", plan={"limits": "signed-out"}
    ) as (page, server):
        # From memory too, with no focus taken.
        in_state(page, "signed-out")
        assert heard(page) == [SIGNED_OUT]
        assert page.evaluate("document.activeElement === document.body")
        assert len(server.reads) == 1


def check_nothing_in_an_answer_runs(browser):
    """What a topic may not have is taken out, and nothing in it runs, with
    the page's policy and without (UI-S-001)."""
    body = """<h3>Requests help</h3><script>window.ran = 1</script>
        <style>h1 { display: none }</style><p id="help-p" onclick="window.ran = 2"
        style="display: none" data-help-toggle="/help/limits/">Words</p>
        <a id="help-a" href="javascript:window.ran = 3">A link</a>
        <img alt="" src="/none.png" onerror="window.ran = 4">
        <form><input></form><iframe srcdoc="<p>x"></iframe>
        <svg><a xlink:href="javascript:window.ran = 5"><text>S</text></a></svg>
        <math><mi>x</mi></math>
        <a id="help-b" href=" JaVaScRiPt:window.ran = 6">Another link</a>"""
    for policy in (True, False):
        with opened(browser, width=1920, policy=policy) as (page, server):
            server.plan["requests"] = lambda route: route.fulfill(
                body=body,
                headers={"Content-Type": "text/html", "X-ParishKit-Region": "help"},
            )
            ask(page)
            page.locator("#help-p").click()
            page.locator("#help-a").click()
            page.locator("#help-b").click()
            page.wait_for_timeout(100)
            assert page.evaluate("window.ran === undefined"), policy
            left = (
                "script, style, form, iframe, svg, math, [onclick], [style], "
                "[data-help-toggle], [href^='javascript' i], [href*='javascript:' i]"
            )
            # The topic only: the panel's own frame has icons.
            assert page.locator(f"[data-help-topic] :is({left})").count() == 0
            assert page.locator("h1").is_visible()
            assert is_open(page)
            # What the parser says of a policy is not the page's doing.
            page.evaluate("window.violations.length = 0")


# ---- The checks: in a dialog, drawn later, and its look -------------------


def check_in_a_modal_dialog(browser):
    """Opened from a dialog, the panel is in it, so it can be used (the rest
    of the page is inert); Escape closes the panel first; focus returns."""
    for width in (700, 1366):
        with opened(browser, width=width, plan={"limits": "hold"}) as (page, server):
            page.evaluate("document.getElementById('dialog').showModal()")
            page.locator("#dialog-help").focus()
            # Where it is heard, before its words.
            assert page.locator("#dialog > [data-help-said]").count() == 1
            page.keyboard.press("Enter")
            assert focused(page) == "help-panel-heading"
            server.let_go()
            server.plan.clear()
            ready(page, "Limits help")
            assert page.locator("#dialog > #help-panel").count() == 1
            assert heard(page) == [LOADING, "Limits help"]
            box = page.locator("#help-panel").bounding_box()
            assert (box["y"], box["height"]) == (0, 800)
            page.locator("#help-panel .help-panel-body").click()
            page.keyboard.press("Escape")
            assert not page.locator("#help-panel").is_visible()
            assert page.evaluate("document.getElementById('dialog').open")
            assert focused(page) == "dialog-help"
            assert page.locator("body > #help-panel").count() == 1
            # From a note in it.
            page.locator('[aria-controls="limit-tip"]').click()
            page.locator("#limit-link").click()
            ready(page)
            assert page.locator("#limit-tip").is_hidden()
            page.locator("[data-help-close]").click()
            assert focused(page) == "limit-tip"
            # The dialog closes around it: it goes home, still open; a sheet
            # that nobody asked for there closes, and is remembered.
            page.locator("#dialog-help").click()
            ready(page, "Limits help")
            page.evaluate("document.getElementById('plain').focus()")
            page.evaluate("document.getElementById('dialog').close()")
            page.evaluate("document.activeElement.blur()")
            until(page, "document.querySelector('body > #help-panel') !== null")
            assert is_open(page) is (width > 960)
            assert memory(page) == "/help/limits/"
            assert page.locator("body > [data-help-said]").count() == 1
            if width > 960:
                # Focus on no control goes to the Help control (#2616).
                page.keyboard.press("Escape")
                assert not is_open(page)
                assert focused(page) == "help"
            # Its opener gone, focus stays in the dialog.
            page.evaluate("document.getElementById('dialog').showModal()")
            page.locator("#dialog-help").click()
            page.evaluate("document.getElementById('dialog-help').hidden = true")
            page.keyboard.press("Escape")
            assert page.evaluate(
                "document.activeElement.closest('dialog, body').id === 'dialog'"
            )
            page.evaluate("document.getElementById('dialog-help').hidden = false")
            # The dialog is removed with it: it comes home all the same.
            page.locator("#dialog-help").click()
            assert page.locator("#dialog > #help-panel").count() == 1
            page.evaluate("document.getElementById('dialog').remove()")
            until(page, "document.querySelector('body > #help-panel') !== null")
            assert is_open(page) is (width > 960)
            assert page.evaluate("""() => { scrollTo(0, 50);
                return scrollY === 50; }""")


def check_a_box_that_says_it_is_modal(browser):
    """Only a modal <dialog> makes the page inert, so only it takes the panel
    in; one that merely says so leaves it home, and its Escape is its own."""
    with opened(browser, width=1920) as (page, _):
        page.evaluate("""() => { const box = document.createElement('div');
            box.id = 'box';
            box.setAttribute('role', 'dialog');
            box.setAttribute('aria-modal', 'true');
            box.setAttribute('aria-label', 'Box');
            const link = document.getElementById('several-help').cloneNode(true);
            link.id = 'in-box';
            box.append(link);
            document.getElementById('later').append(box); }""")
        ask(page, "#in-box")
        assert page.locator("body > #help-panel").count() == 1
        page.locator("#in-box").focus()
        page.keyboard.press("Escape")
        assert is_open(page)
        page.evaluate("document.getElementById('box').hidden = true")
        page.wait_for_timeout(100)
        assert is_open(page)


def check_a_dialog_opened_over_it(browser):
    """A link in a dialog opened over the open panel brings the panel in."""
    with opened(browser, width=1920) as (page, _):
        ask(page)
        page.evaluate("document.getElementById('dialog').showModal()")
        page.locator("#dialog-help").click()
        ready(page, "Limits help")
        assert page.locator("#dialog > #help-panel").count() == 1
        page.keyboard.press("Escape")
        assert page.evaluate("document.getElementById('dialog').open")
        assert focused(page) == "dialog-help"


def check_links_drawn_later(browser):
    """A help link drawn after the page loaded works with no call, many add
    no listener, and a second copy of the script changes nothing. A page's
    own handler for links, even one added first, sees it already handled."""
    first = """document.addEventListener('click', (event) => {
        const link = event.target.closest('[data-help-open]');
        if (link && !event.defaultPrevented) window.unhandled = link.id; });"""
    with opened(browser, width=1920, script=first) as (page, _):
        idle = page.evaluate("listenerCount()")
        page.evaluate("""() => { for (let n = 0; n < 50; n += 1) {
            const link = document.getElementById('several-help').cloneNode(true);
            link.id = 'later-' + n;
            document.getElementById('later').append(link); } }""")
        page.evaluate("""() => new Promise((done) => {
            const again = document.createElement('script');
            again.src = '/parishkit/help.js?again';
            again.onload = done;
            document.head.append(again);
        })""")
        assert page.evaluate("listenerCount()") == idle
        assert page.locator("[data-help-said]").count() == 1
        ask(page, "#later-30")
        assert focused(page) == "help-requests-several"
        page.keyboard.press("Escape")
        assert focused(page) == "later-30"
        assert page.evaluate("window.unhandled === undefined")
        assert page.evaluate("listenerCount()") == idle


def check_without_a_panel(browser):
    """A page with no panel, or a link that is no topic's, is left alone."""
    script = """new MutationObserver((_, me) => {
        const at = document.getElementById('help-panel');
        if (at) { at.remove(); me.disconnect(); }
    }).observe(document, {childList: true, subtree: true});"""
    context = browser.new_context()
    try:
        context.route(f"{ORIGIN}/**", Server())
        page = context.new_page()
        problems = []
        page.on("pageerror", lambda error: problems.append(str(error)))
        page.add_init_script(script + PROBE)
        page.goto(f"{ORIGIN}/")
        page.locator("#several-help").click()
        page.wait_for_url(f"{ORIGIN}/help/requests/*")
        assert problems == []
    finally:
        context.close()
    with opened(browser, width=1920) as (page, server):
        page.evaluate("document.getElementById('several-help').href = '/elsewhere/'")
        page.locator("#several-help").click()
        page.wait_for_url(f"{ORIGIN}/elsewhere/")
        assert server.reads == []
        page.goto(f"{ORIGIN}/")


def check_look(browser):
    """Targets of 24 px; nothing moves under reduced motion, and a panel a
    person opens slides in otherwise; forced colours keep its edge; from
    right to left it is at the other side."""
    with opened(browser, reduced_motion="no-preference") as (page, _):
        page.evaluate("document.getElementById('help').click()")
        assert page.evaluate(
            "document.getElementById('help-panel').getAnimations().length"
        )
        # Once: not again when it is shown again without being opened.
        until(page, "!document.querySelector('[data-help-arriving]')")
        page.evaluate("""() => { const at = document.getElementById('help-panel');
            document.querySelector('main').append(at); }""")
        assert not page.evaluate(
            "document.getElementById('help-panel').getAnimations().length"
        )
    with opened(browser) as (page, _):
        page.evaluate("document.getElementById('help').click()")
        assert page.evaluate("document.getAnimations().length") == 0
        ready(page)
        small = page.evaluate("""() => [...document.querySelectorAll(
            '.help-panel-top button, .help-panel-foot a')]
            .map((each) => each.getBoundingClientRect())
            .filter((box) => box.height < 24 || box.width < 24).length""")
        assert small == 0
    with opened(browser, forced_colors="active") as (page, _):
        ask(page)
        edge = page.locator("#help-panel").evaluate(
            "(e) => [getComputedStyle(e).borderInlineStartWidth,"
            " getComputedStyle(e).borderInlineStartColor]"
        )
        assert edge[0] == "1px" and edge[1] != "rgba(0, 0, 0, 0)"
    with opened(browser) as (page, _):
        page.evaluate("document.documentElement.dir = 'rtl'")
        ask(page)
        box = page.locator("#help-panel").bounding_box()
        # A scrollbar's gutter may stand at that side.
        assert 0 <= box["x"] <= 20 and box["width"] == 432
        focus(page, "plain")
        shown = page.locator("#help-panel").is_visible()
        assert page.evaluate(HIDDEN)[0] == 0
        assert shown
        # What ends its line is under it, at the left.
        focus(page, "far")
        assert not is_open(page)
        assert focused(page) == "far"
    with opened(browser) as (page, _):
        ask(page)
        page.emulate_media(media="print")
        assert not page.locator("#help-panel").is_visible()


def check_a_very_short_window(browser):
    """A laptop at 400% zoom: the whole panel scrolls, to the section asked
    for, and nothing of it is out of reach."""
    with opened(browser, width=341, height=190) as (page, _):
        page.evaluate("document.getElementById('several-help').click()")
        ready(page)
        at = page.locator("#help-requests-several").bounding_box()
        assert 0 <= at["y"] < 60
        page.evaluate("document.getElementById('help-panel').scrollTop = 1e6")
        foot = page.locator(".help-panel-foot").bounding_box()
        assert foot["y"] + foot["height"] <= 191
        page.locator("[data-help-close]").focus()
        # WebKit may scroll to it a moment after the focus (#3462).
        until(
            page,
            "document.querySelector('[data-help-close]')"
            ".getBoundingClientRect().top >= 0",
        )
    with opened(browser, width=341, height=400) as (page, _):
        page.evaluate("document.getElementById('help').click()")
        ready(page)
        assert page.locator(".help-panel-foot").bounding_box()["y"] < 400


def check_wide_things_in_a_topic(browser):
    """An image fits the panel; a wide table keeps its words whole and
    scrolls in the body, which takes focus; neither widens the page."""
    cells = "<td>Responsibilities</td>" * 8
    body = f"""<h3>Requests help</h3><p><img alt="A list" src="/parishkit/icons.svg"
        width="2000" height="400"></p><table><tr>{cells}</tr></table>"""
    with opened(browser, width=320) as (page, server):
        server.plan["requests"] = lambda route: route.fulfill(
            body=body,
            headers={"Content-Type": "text/html", "X-ParishKit-Region": "help"},
        )
        page.evaluate("document.getElementById('help').click()")
        ready(page)
        image, panel = (
            page.locator(f"#help-panel{each}").bounding_box() for each in (" img", "")
        )
        assert image["x"] + image["width"] <= panel["x"] + panel["width"]
        assert page.locator("#help-panel td").first.evaluate(
            "(cell) => cell.getBoundingClientRect().height < 60"
        )
        assert page.locator("[data-help-body]").evaluate(
            "(b) => b.scrollWidth > b.clientWidth"
        )
        assert page.evaluate(
            "document.documentElement.scrollWidth"
            " <= document.documentElement.clientWidth"
        )


def check_the_contract_holds_when_rendered(browser):
    """The page's own markup, as the browser serialises it, keeps the
    contract before anything opens."""
    with opened(browser) as (page, _):
        # The scripts' own live regions are not the page's markup.
        assert contract_problems(page.content()) == []


def check_no_axe_violations(browser, axe_source):
    """WCAG 2.2 AA at every width in light and dark: closed, loading, with a
    topic, failed, signed out, and in a modal dialog."""
    for width in WIDTHS:
        for scheme in SCHEMES:
            with opened(browser, width=width, color_scheme=scheme) as (page, server):
                page.evaluate(axe_source)

                def passes(*where, page=page, at=(width, scheme)):
                    """No violation as the page is now."""
                    assert page.evaluate(AXE_RUN) == [], (*at, *where)

                passes("closed")
                server.plan["requests"] = "hold"
                page.locator("#help").click()
                passes("loading")
                server.let_go()
                ready(page)
                passes("ready")
                page.keyboard.press("Escape")
                page.locator("#several-help").click()
                passes("section")
                page.keyboard.press("Escape")
                for plan, name in (("network", "failed"), ("signed-out",) * 2):
                    server.plan["limits"] = plan
                    page.evaluate(
                        "document.getElementById('several-help').href = '/help/limits/'"
                    )
                    page.locator("#several-help").click()
                    in_state(page, name)
                    passes(name)
                    page.keyboard.press("Escape")
                server.plan.clear()
                page.evaluate("document.getElementById('dialog').showModal()")
                page.locator("#dialog-help").click()
                ready(page, "Limits help")
                passes("dialog")


CHECKS = (
    check_opens_at_its_heading,
    check_closes_and_returns_focus,
    check_escape_gives_back_only_the_panels_focus,
    check_by_keyboard,
    check_it_is_said_once,
    check_escape_is_not_always_its_own,
    check_escape_in_order,
    check_returned_focus_is_in_view,
    check_printing,
    check_opening_moves_nothing,
    check_the_page_stays_usable,
    check_a_section_link,
    check_from_a_toggletips_note,
    check_links_in_the_panel,
    check_an_answer_too_late,
    check_keyboard_focus_is_never_hidden,
    check_focus_under_it_closes_it,
    check_script_focus_under_it_closes_it,
    check_a_closing_dialogs_focus_closes_it,
    check_pointer_use_leaves_it_open,
    check_a_label_to_a_control_wholly_under_it,
    check_a_wide_label_that_holds_its_control,
    check_a_press_that_ends_elsewhere,
    check_the_window_left_and_come_back_to,
    check_what_moves_under_it_closes_it,
    check_it_is_remembered,
    check_another_page_opens_at_its_own_topic,
    check_a_remembered_section,
    check_no_storage_means_closed,
    check_not_reopened_over_focus,
    check_the_back_button,
    check_a_sheet_below_60rem,
    check_a_window_that_narrows,
    check_the_read_is_passive,
    check_a_failed_read_says_so,
    check_no_answer_is_a_failure,
    check_a_signed_out_read_says_so,
    check_nothing_in_an_answer_runs,
    check_in_a_modal_dialog,
    check_a_dialog_opened_over_it,
    check_a_box_that_says_it_is_modal,
    check_links_drawn_later,
    check_without_a_panel,
    check_look,
    check_a_very_short_window,
    check_wide_things_in_a_topic,
    check_the_contract_holds_when_rendered,
)
