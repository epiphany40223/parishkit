"""Browser checks of the family's notice and skip link (#2643).

The page, ``components.html``, is static and belongs to no product; it loads
the family layer (``parishkit.css``) alone, as a product's pages without the
shell do (Stewardship's Family pages). Each product's browser job runs every
check here in each of its engines through a thin test file, as it does the
shell's (``shell.py``, whose page server and helpers these reuse).

- Notices (UI conventions, "Family components"): the icon in a column of its
  own beside the text at every width, 320 px included with a classic
  scrollbar's room reserved (#2420 decision 2); below 40rem an action under
  the text, lined up with it, and at the notice's end from 40rem, taking at
  most half the notice, so in a narrow panel or dialog on a wide window the
  text keeps a readable width; a notice without an icon, or with its action
  hidden, gives its text the room; nothing past the notice's padding; each
  kind in its own colours, a plain one neutral; a notice without a body
  keeps its flex row.
- The skip link, ``.pk-skip-link``, without the shell (UI-A-005, UI-A-004).

``notice_problems`` is the notice check itself, for any page: the products'
own browser tests run it on their real pages.
"""

from .shell import AXE_RUN, SCHEMES, no_sideways_scroll, opened, tab

PATH = "/components"
# 320 px less a classic scrollbar's 16 px (Linux keeps that room, macOS
# draws its scrollbar over the page), 320 px, a tablet and a laptop.
WIDTHS = (304, 320, 700, 1366)
# The notices with a body on the page, and each one's colour token.
KINDS = {
    "no-action": "accent-soft",
    "short-action": "warning-soft",
    "long-action": "danger-soft",
    "button-action": "danger-soft",
    "spinner": "accent-soft",
    "plain": "surface-subtle",
    "no-icon": "warning-soft",
    "hidden-action": "accent-soft",
    "narrow-panel": "danger-soft",
}
# Room for rounding, in CSS pixels.
SLACK = 0.5
# The narrowest a notice's text may be: a few words to a line. Before
# #2643's review, a long action in a 20rem panel on a wide window took its
# whole line and left the text 0 px.
READABLE = 64
# Each visible notice with a body: the boxes of its padding, its icon (or
# spinner), its body and its action, whether the window is 40rem or wider,
# and how many of its parts run past its padding. A part of a pixel or less
# (a visually hidden word) does not count, nor a turning spinner, whose box
# grows past its square as it turns.
LAYOUT = """() => {
  const box = (el) => {
    if (!el) return null;
    const {left, right, top, bottom} = el.getBoundingClientRect();
    return {left, right, top, bottom};
  };
  return [...document.querySelectorAll('.notice')]
    .filter((n) => n.querySelector(':scope > .notice-body') && n.checkVisibility())
    .map((notice) => {
      const style = getComputedStyle(notice);
      const outer = box(notice);
      const inner = {
        left: outer.left + parseFloat(style.borderLeftWidth)
          + parseFloat(style.paddingLeft),
        right: outer.right - parseFloat(style.borderRightWidth)
          - parseFloat(style.paddingRight),
      };
      const past = [...notice.querySelectorAll('*:not(.spinner)')]
        .filter((el) => el.checkVisibility())
        .map((el) => el.getBoundingClientRect())
        .filter((r) => r.width > 1 && r.height > 1)
        .filter((r) => r.left < inner.left - 0.5 || r.right > inner.right + 0.5);
      return {
        name: notice.id || notice.className,
        wide: matchMedia('(min-width: 40rem)').matches,
        inner,
        lead: box(notice.querySelector(':scope > :is(.icon, .spinner)')),
        body: box(notice.querySelector(':scope > .notice-body')),
        action: box([...notice.querySelectorAll(':scope > .notice-action')]
          .find((el) => el.checkVisibility())),
        past: past.length,
      };
    });
}"""
# A token's colour as the page draws it, and a notice's background.
TOKEN = """(name) => {
  const probe = document.createElement('div');
  probe.style.background = `var(--${name})`;
  document.body.append(probe);
  const colour = getComputedStyle(probe).backgroundColor;
  probe.remove();
  return colour;
}"""


def notice_layouts(page):
    """The layout of each visible notice with a body (LAYOUT)."""
    return page.evaluate(LAYOUT)


def notice_problems(page):
    """What breaks the family's notice layout on the page as shown, one line
    per fault: an icon not beside its text, on the text's first line; with
    no icon, text that does not start at the notice's padding; an action
    not under the text and lined up with it below 40rem, or not at the
    notice's end beside the text from 40rem; with no visible action, text
    that does not reach the notice's end; text narrower than READABLE; a
    part past the notice's padding."""
    problems = []
    for notice in notice_layouts(page):
        name, lead, body = notice["name"], notice["lead"], notice["body"]
        action, inner = notice["action"], notice["inner"]
        if not lead and abs(body["left"] - inner["left"]) > 1:
            problems.append(f"{name}: the text does not start the notice {body}")
        if not action and abs(body["right"] - inner["right"]) > 1:
            problems.append(f"{name}: the text does not reach the end {body}")
        if body["right"] - body["left"] < READABLE:
            problems.append(f"{name}: the text is too narrow to read {body}")
        if lead and not (
            lead["right"] <= body["left"] + SLACK
            and lead["bottom"] > body["top"]
            and lead["top"] < body["top"] + 24
        ):
            problems.append(f"{name}: the icon is not beside the text {lead} {body}")
        if action and notice["wide"]:
            if not (
                action["top"] < body["bottom"]
                and action["left"] >= body["right"] - SLACK
                and abs(action["right"] - inner["right"]) <= 1
            ):
                problems.append(f"{name}: the action is not at the end {action} {body}")
        elif action and not (
            action["top"] >= body["bottom"] - SLACK
            and abs(action["left"] - body["left"]) <= 1
        ):
            problems.append(f"{name}: the action is not under the text {action} {body}")
        if notice["past"]:
            problems.append(f"{name}: {notice['past']} parts run past its padding")
    return problems


def check_the_notice_layout(browser):
    """At every width, in both schemes: every notice's icon beside its text,
    its action under the text (narrow) or at its end (wide), nothing past
    its padding, and no sideways scroll."""
    for width in WIDTHS:
        for scheme in SCHEMES:
            with opened(browser, path=PATH, width=width, color_scheme=scheme) as page:
                shown = [notice["name"] for notice in notice_layouts(page)]
                assert shown == list(KINDS), (width, scheme, shown)
                problems = notice_problems(page)
                assert problems == [], (width, scheme, problems)
                assert no_sideways_scroll(page), (width, scheme)


def check_a_notice_in_a_narrow_dialog(browser):
    """A notice in a 24rem dialog, open over the page, keeps the layout at
    every width: on a wide window its long action takes at most half the
    notice and its text keeps a readable width (READABLE). The 20rem
    panel's notice is on the page, so check_the_notice_layout covers it."""
    for width in WIDTHS:
        with opened(browser, path=PATH, width=width) as page:
            page.evaluate("document.getElementById('dialog').showModal()")
            shown = [notice["name"] for notice in notice_layouts(page)]
            assert "narrow-dialog" in shown, (width, shown)
            problems = notice_problems(page)
            assert problems == [], (width, problems)


def check_the_notice_colours(browser):
    """The layout leaves each kind's colours alone: a danger or warning
    notice keeps its own, and a plain one stays neutral."""
    for scheme in SCHEMES:
        with opened(browser, path=PATH, width=320, color_scheme=scheme) as page:
            for notice, token in KINDS.items():
                drawn = page.evaluate(
                    "(id) => getComputedStyle(document.getElementById(id))"
                    ".backgroundColor",
                    notice,
                )
                assert drawn == page.evaluate(TOKEN, token), (scheme, notice)


def check_a_notice_without_a_body_keeps_its_row(browser):
    """A notice that is a line of words and links (no .notice-body) is not
    set in grid cells: it keeps the family's flex row."""
    with opened(browser, path=PATH, width=320) as page:
        display = page.evaluate(
            "getComputedStyle(document.getElementById('text-only')).display"
        )
        assert display == "flex"


def check_the_skip_link_without_the_shell(browser):
    """UI-A-005 and UI-A-004 on a page with the family layer alone: out of
    view until Tab reaches it first; then in view at the top left, on top,
    at least 24 px square and a control's height; Enter leads to main."""
    for width in WIDTHS:
        with opened(browser, path=PATH, width=width) as page:
            skip = page.locator(".pk-skip-link")
            box = skip.bounding_box()
            assert box["y"] + box["height"] <= 0, (width, box)
            tab(page)
            assert page.evaluate(
                "document.activeElement.classList.contains('pk-skip-link')"
            ), width
            box = skip.bounding_box()
            assert 0 <= box["x"] <= 16 and 0 <= box["y"] <= 16, (width, box)
            control = page.evaluate(
                "parseFloat(getComputedStyle(document.documentElement)"
                ".getPropertyValue('--control-h')) * 16"
            )
            assert box["width"] >= 24 and box["height"] >= max(24, control), (
                width,
                box,
            )
            on_top = page.evaluate(
                "([x, y]) => document.elementFromPoint(x, y)"
                ".closest('.pk-skip-link') !== null",
                [box["x"] + box["width"] / 2, box["y"] + box["height"] / 2],
            )
            assert on_top, width
            page.keyboard.press("Enter")
            assert page.evaluate("location.hash") == "#main", width


def check_no_axe_violations(browser, axe_source):
    """UI-A-002: WCAG 2.2 AA at every width in light and dark."""
    for width in WIDTHS:
        for scheme in SCHEMES:
            with opened(browser, path=PATH, width=width, color_scheme=scheme) as page:
                page.evaluate(axe_source)
                assert page.evaluate(AXE_RUN) == [], (width, scheme)


CHECKS = (
    check_the_notice_layout,
    check_a_notice_in_a_narrow_dialog,
    check_the_notice_colours,
    check_a_notice_without_a_body_keeps_its_row,
    check_the_skip_link_without_the_shell,
)
