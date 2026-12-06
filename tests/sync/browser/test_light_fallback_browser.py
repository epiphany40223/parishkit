"""Sync in a browser without ``light-dark()`` (UI-B-001, #2691).

Safari before 17.5, Chrome before 123 and Firefox before 120 are within the
browser floor but have no ``light-dark()``. Sync gives them the light scheme:
``sync.css`` imports the family's ``fallback-light.css`` and gives its own
``light-dark()`` values their light values in ``@supports not (color:
light-dark(…))`` blocks. A representative set of pages must then look as it
does in the light scheme of a browser that has the function (the per-token
check runs on each of them, so a token left without a fallback fails on
any page).

How such a browser is emulated: every stylesheet the page loads (those
``sync.css`` imports included) goes through a Playwright route that renames
``light-dark(`` to an unknown function. The engine then does what an old one
does with the real name: a declaration that uses it directly is dropped when
parsed; a custom property holding it is kept (custom properties are not
dropped at parse time) but var() of it is invalid at computed-value time, so
the property using it falls back to inherited or initial (an outline to
currentcolor, an accent background to transparent), and each ``@supports not
(color: light-dark(…))`` test is true. Stubbing ``CSS.supports`` from script would
not do: the stylesheet's own ``@supports`` tests and token values are the
engine's, not script's, and no Sync script asks about ``light-dark()``.

Each page is compared with itself in an unmodified browser in the light
scheme: every element's (and its ``::before`` and ``::after``'s) computed
colours, the keyboard focus ring, and the value each ``light-dark()`` token
resolves to. The emulated browser sits on a light device, and on a dark device
with Dark pinned (the hardest case: the dark device and the ``[data-theme]``
specificity contest). A last test removes the fallback and checks the
comparison then fails, so it cannot pass vacuously.
"""

import re
from pathlib import Path

import pytest
from django.contrib.staticfiles import finders
from test_ui_family_layer import rules, strip_comments

from .conftest import ENGINES, visit
from .test_setup_browser import claimed

pytestmark = pytest.mark.parametrize("browser_engine", ENGINES, indirect=True)

# What the route renames light-dark( to: a function no engine knows.
UNKNOWN = "pk-no-light-dark("
# The sheets that declare light-dark() values on the pages compared.
SHEETS = (
    "parishkit/parishkit.css",
    "parishkit/shell.css",
    "sync/sync.css",
    "sync/components/signin.css",
)

# (name, path, signed in, status, provider configured): a representative
# set, to keep the run short. Sign-in with a configured provider has the
# sign-in logo and an accent button; the dashboard has the shell with its
# brand logo, a sidebar link and an accent button. (A setup step is below.)
PAGES = [
    ("sign-in-with-provider", "/sign-in/", False, 200, True),
    ("dashboard", "/", True, 200, False),
]

# The emulated browser's settings: the device's scheme, and whether Dark is
# pinned (the attribute theme.js renders for a stored choice).
VARIANTS = [("light", False), ("dark", True)]

# The colour properties compared on every element and its ::before and
# ::after. color-scheme is not among them: the fallback pins it to "light"
# where the family declares "light dark", which draws the same on a light
# device (and is checked on its own, see ROOT_SCHEME).
SNAPSHOT = """() => {
  const props = ["color", "background-color", "background-image",
    "border-top-color", "border-right-color", "border-bottom-color",
    "border-left-color", "outline-color", "text-decoration-color",
    "caret-color", "accent-color", "fill", "stroke", "box-shadow",
    "text-shadow", "opacity"];
  const read = (style) => props.map((p) => p + ": " + style.getPropertyValue(p));
  return [...document.querySelectorAll(":root, body, body *")].map((el, i) => [
    i + " " + el.tagName.toLowerCase() + (el.id ? "#" + el.id : "")
      + [...el.classList].map((c) => "." + c).join(""),
    read(getComputedStyle(el)),
    read(getComputedStyle(el, "::before")),
    read(getComputedStyle(el, "::after")),
  ]);
}"""

# The focus ring on the skip link, which every page has (base.html), once
# focused after a key press, so it is a keyboard focus (:focus-visible).
FOCUS_RING = """() => {
  const el = document.activeElement;
  const style = getComputedStyle(el);
  return [el.className, el.matches(":focus-visible"), style.outlineStyle,
          style.outlineWidth, style.outlineColor];
}"""

# What each light-dark() token resolves to, read through a probe element on
# its selector: [token, raw value, resolved colour or shadow].
RESOLVE = """(tokens) => tokens.map(([selector, token]) => {
  const probe = document.createElement("div");
  if (selector !== ":root") { probe.className = selector.slice(1); }
  const prop = token.includes("shadow") ? "box-shadow" : "background-color";
  probe.style.setProperty(prop, "var(" + token + ")");
  document.body.append(probe);
  const style = getComputedStyle(probe);
  const found = [selector + " " + token, style.getPropertyValue(token).trim(),
                 style.getPropertyValue(prop)];
  probe.remove();
  return found;
})"""

ROOT_SCHEME = "getComputedStyle(document.documentElement).colorScheme"


def light_dark_tokens():
    """``(selector, token)`` for each light-dark() custom property the
    compared sheets declare outside their fallbacks; a selector is
    ``:root`` or one class (the logo boxes)."""
    found = set()
    for name in SHEETS:
        css = strip_comments(Path(finders.find(name)).read_text(encoding="utf-8"))
        for selectors, pairs in rules(re.sub(r"@import[^;]*;", "", css)):
            for token, value in pairs:
                if "light-dark(" in value and token.startswith("--"):
                    found.update((selector, token) for selector in selectors)
    # A token also declared on ::backdrop (the scrim) has no probe element
    # there; its :root declaration is the one the probe reads.
    found = {(selector, token) for selector, token in found if selector != "::backdrop"}
    for selector, _ in found:
        assert selector == ":root" or re.fullmatch(r"\.[\w-]+", selector), selector
    assert len(found) >= 31, found
    return sorted(found)


TOKENS = light_dark_tokens()


def without_light_dark(context, drop=""):
    """Route every stylesheet through a rewrite that hides light-dark() from
    the engine (see the module docstring); ``drop`` is text also removed,
    for the check that a missing fallback is caught. Returns the stylesheet
    names rewritten, with how many uses each had.

    The sheet is read from the staticfiles finders (the file the server
    would send), not fetched through the route: WebKit now and then left a
    page's load waiting on a stylesheet passed through ``route.fetch``.
    """
    rewritten = {}

    def rewrite(route):
        """Serve the sheet's file with light-dark( renamed."""
        name = route.request.url.split("/static/", 1)[1].split("?", 1)[0]
        path = finders.find(name)
        assert path, name
        text = Path(path).read_text(encoding="utf-8")
        rewritten[name] = text.count("light-dark(")
        if drop:
            text = text.replace(drop, "")
        route.fulfill(
            status=200,
            content_type="text/css; charset=utf-8",
            body=text.replace("light-dark(", UNKNOWN),
        )

    context.route("**/static/**/*.css", rewrite)
    return rewritten


def look(browser_engine, prepare, status, scheme="light", pinned=False, **old):
    """Open a page in a fresh context (``prepare`` gives it its session and
    returns the page's address, which must answer ``status``; with ``old``,
    through ``without_light_dark``) and return what it looks
    like: the colours, the focus ring, the tokens' values, the root's
    colour scheme, and the sheets rewritten."""
    context = browser_engine.new_context(
        viewport={"width": 1440, "height": 900},
        color_scheme=scheme,
        reduced_motion="reduce",
    )
    try:
        rewritten = without_light_dark(context, **old) if old else {}
        page = context.new_page()
        visit(page, prepare(context), status)
        # A page's scripts may still be filling it in (a region fetched in
        # place); both sides are compared once the network is quiet.
        page.wait_for_load_state("networkidle")
        if pinned:
            page.evaluate("document.documentElement.dataset.theme = 'dark'")
        colours = page.evaluate(SNAPSHOT)
        resolved = page.evaluate(RESOLVE, TOKENS)
        page.keyboard.press("Shift")
        page.locator("[data-skip-link]").focus()
        ring = page.evaluate(FOCUS_RING)
        return {
            "colours": colours,
            "ring": ring,
            "resolved": resolved,
            "scheme": page.evaluate(ROOT_SCHEME),
            "rewritten": rewritten,
        }
    finally:
        context.close()


def differences(expected, got):
    """The first few computed values that differ, element by element, for a
    readable failure (an element count that differs is a difference too)."""
    found = []
    if len(expected) != len(got):
        found.append(f"{len(expected)} elements, now {len(got)}")
    for want, have in zip(expected, got, strict=False):
        if want[0] != have[0]:
            found.append(f"{want[0]} is now {have[0]}")
            continue
        for part, (a, b) in enumerate(zip(want[1:], have[1:], strict=True)):
            where = ("", "::before", "::after")[part]
            found += [
                f"{want[0]}{where}: {x} -> {y}"
                for x, y in zip(a, b, strict=True)
                if x != y
            ]
    return found[:20]


def resolved(look):
    """``look``'s tokens and the colour or shadow each resolves to."""
    return [(token, value) for token, _, value in look["resolved"]]


def check(browser_engine, prepare, status, signin=False):
    """Compare the page ``prepare`` opens in each emulated old browser
    (``VARIANTS``) with the same page in light in an unmodified browser."""
    reference = look(browser_engine, prepare, status)
    name, focus_visible, style, width, colour = reference["ring"]
    assert (name, focus_visible, style, width) == ("pk-skip-link", True, "solid", "2px")
    assert colour == "rgb(37, 99, 235)"  # Sync's light --focus
    for scheme, pinned in VARIANTS:
        old = look(browser_engine, prepare, status, scheme, pinned, drop="")
        label = f"{scheme} device" + (", Dark pinned" if pinned else "")
        # The emulation took: the family, shell and Sync sheets came through
        # the rewrite with their light-dark() uses (and signin.css on sign-in).
        wanted = {"parishkit/parishkit.css", "parishkit/shell.css", "sync/sync.css"}
        wanted |= {"sync/components/signin.css"} if signin else set()
        assert {s for s, uses in old["rewritten"].items() if uses} >= wanted, label
        assert differences(reference["colours"], old["colours"]) == [], label
        assert old["ring"] == reference["ring"], label
        # What each token resolves to matches (its raw text differs: the
        # literal here, the light-dark() there).
        assert resolved(old) == resolved(reference), label
        # Each token a loaded sheet declares holds its fallback's literal,
        # never the unknown function (which would resolve to nothing).
        assert [t for t, raw, _ in old["resolved"] if UNKNOWN in raw] == [], label
        assert old["scheme"] == "light", label


@pytest.mark.usefixtures("fake_module")
@pytest.mark.parametrize(
    "name, path, signed_in, status, provider", PAGES, ids=[p[0] for p in PAGES]
)
def test_every_page_is_light_without_light_dark(
    browser_engine, app, name, path, signed_in, status, provider
):
    """Each page, without light-dark(), looks as it does in light with it."""
    if provider:
        app.configure_provider()

    def prepare(context):
        """Sign the context in if the page needs it; the page's address."""
        if signed_in:
            app.sign_in(context)
        return app.url(path)

    check(browser_engine, prepare, status, signin=path == "/sign-in/")


SETUP_PAGES = ["provider"]


@pytest.mark.setup_unfinished
@pytest.mark.parametrize("name", SETUP_PAGES)
def test_setup_pages_are_light_without_light_dark(browser_engine, app, name):
    """A first-run setup step (wizard.css on the family layer) too, with a
    claimed code."""

    def prepare(context):
        """A fresh code, claimed up to the step."""
        return claimed(context, app, name)

    check(browser_engine, prepare, 200)


def test_a_missing_fallback_is_caught(browser_engine, app):
    """Without fallback-light.css, the same comparison finds the page's
    colours and focus ring changed, so the checks above are not vacuous."""

    def prepare(context):
        """A signed-in dashboard."""
        app.sign_in(context)
        return app.url("/")

    reference = look(browser_engine, prepare, 200)
    broken = look(
        browser_engine,
        prepare,
        200,
        drop='@import url("../parishkit/fallback-light.css");',
    )
    assert differences(reference["colours"], broken["colours"]) != []
    assert resolved(broken) != resolved(reference)
    assert broken["scheme"] == "light dark"
