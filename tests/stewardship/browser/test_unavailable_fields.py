"""An unavailable field looks unavailable in light and dark (#3094).

In dark the family's sunken fill (``--surface-sunken``) is barely darker
than the work area, so an unavailable field that kept its 3:1 control edge
looked like one to type in; only a select's dimmer text told them apart.
Its edge now fades to ``--border-unavailable`` (the divider in dark, the
control edge in light, whose sunken fill already reads as unavailable), and
an unavailable box's words take the unavailable label colour, whether its
label wraps the box or sits beside it (#3247). One look on
every page (UI-R-013), its words still at 4.5:1 (UI-A-001). Two marks
outrank the faded edge: a focused ``aria-disabled`` field keeps the focus
edge (so Sync's focusable unavailable fields keep a whole ring), and a
refused and unavailable field keeps its whole error look.

Each control is measured available and unavailable in place, on the Family
form (the family's .input, .select, .textarea and .check) and on converted
Admin form pages (plain controls, which stewardship-parts.css draws): the
Live campaign settings, whose locked settings are disabled where they stand,
and the report editor for a plain textarea. The Family form's home address,
disabled while a changed record waits for a choice, is checked as it is
drawn. A closed campaign's settings show a locked list box's chosen items.
"""

import re

import pytest

from ..census_factory import address
from .campaign_settings_components import LIVE, LOCKED
from .content_review_components import EDITOR
from .report_email_editor_components import NEW
from .test_family_pages import paged_form
from .test_family_response import expect, form_payload, prepare, review, show

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)

# A control's look: its edge, fill and words, and, for a box, its label's
# words and the first painted background behind them.
LOOK = """(node) => {
  // A box's words: the label around it, or the one beside it (#3247).
  const words = node.type === "checkbox"
    ? node.closest("label") || document.querySelector(`label[for="${node.id}"]`)
    : node;
  const clear = (colour) => /^rgba\\(.*, 0\\)$|transparent/.test(colour);
  let behind = words;
  while (behind && clear(getComputedStyle(behind).backgroundColor)) {
    behind = behind.parentElement;
  }
  const style = getComputedStyle(node);
  return {edge: style.borderTopColor, edgeStyle: style.borderTopStyle,
    fill: style.backgroundColor, shadow: style.boxShadow,
    outline: style.outlineStyle + " " + style.outlineColor,
    colour: getComputedStyle(words).color,
    behind: getComputedStyle(behind || document.body).backgroundColor};
}"""

# Each case: the page, the control, and its kind. The Admin page's locked
# settings start disabled; the rest start available.
FAMILY = [
    ("#family-home_address-line1", "input"),
    ("#family-home_address-country", "select"),
    ("#additional-information", "textarea"),
    ("#family-email_opt_out", "checkbox"),
]
ADMIN = [
    (LIVE, "#id_name", "input"),
    (LIVE, "#id_timezone", "select"),
    (NEW, "#report-text", "textarea"),
    (LIVE, "#id_ministry_leader_roles_0", "checkbox"),
    # A box whose label sits beside it, not around it (#3247), by arm of the
    # selector (see BESIDE): the label row after the box, the label right
    # after the box, and Django's field group (label, help line, the box).
    (LIVE, "#id_census", "checkbox"),
    (NEW, "#report-content_required", "checkbox"),
    (EDITOR, "#id_show_banner", "checkbox"),
]
# Each beside-the-box case, with the markup that puts it on its arm of the
# selector, so the structure cannot drift to another arm unseen.
BESIDE = [
    (LIVE, "#id_census", "#id_census + .label-row > label"),
    (NEW, "#report-content_required", "#report-content_required + label"),
    (EDITOR, "#id_show_banner", "label ~ .helptext + #id_show_banner"),
]


def rgb(colour):
    """A computed colour as ``(r, g, b)`` in 0 to 255, from ``rgb()`` or
    ``color(srgb …)``, whichever the engine reports."""
    numbers = [float(n) for n in re.findall(r"[\d.]+", colour)]
    if colour.startswith("color("):
        return tuple(round(n * 255) for n in numbers[:3])
    return tuple(numbers[:3])


def luminance(colour):
    """WCAG relative luminance of a computed colour."""
    linear = [
        c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4
        for c in (channel / 255 for channel in rgb(colour))
    ]
    return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]


def contrast(first, second):
    """WCAG contrast ratio of two computed colours."""
    high, low = sorted((luminance(first), luminance(second)), reverse=True)
    return (high + 0.05) / (low + 0.05)


# Sets a control's state, optionally focuses it, reads its look, then puts it
# back. ``how`` is "disabled" (the property) or "aria" (aria-disabled, which
# stays focusable); ``invalid`` marks it refused.
DRAW = """(node, {how, invalid, focus}) => {
  const was = {disabled: node.disabled,
    aria: node.getAttribute("aria-disabled"),
    invalid: node.getAttribute("aria-invalid")};
  node.disabled = how === "disabled";
  if (how === "aria") node.setAttribute("aria-disabled", "true");
  if (invalid) node.setAttribute("aria-invalid", "true");
  if (focus) node.focus();
  const look = (LOOK)(node);
  if (focus) node.blur();
  node.disabled = was.disabled;
  for (const [name, value] of [["aria-disabled", was.aria],
                               ["aria-invalid", was.invalid]]) {
    if (value === null) node.removeAttribute(name);
    else node.setAttribute(name, value);
  }
  return look;
}""".replace("LOOK", LOOK)


def drawn(page, selector, how=None, invalid=False, focus=False):
    """The control's look in the given state, with the pointer away."""
    page.mouse.move(0, 0)
    page.evaluate("document.activeElement?.blur()")
    return page.locator(selector).evaluate(
        DRAW, {"how": how, "invalid": invalid, "focus": focus}
    )


def looks(page, selector, how="disabled"):
    """The control's ``(available, unavailable)`` looks, measured in place
    with the pointer and focus elsewhere; its state is put back after."""
    return drawn(page, selector), drawn(page, selector, how)


def unavailable_problems(available, unavailable, kind, scheme):
    """Name each way the unavailable look fails to read as unavailable in
    ``scheme``, or fails UI-A-001."""
    problems = []
    if unavailable["colour"] == available["colour"]:
        problems.append("words unchanged")
    if kind == "checkbox":
        if contrast(unavailable["colour"], unavailable["behind"]) < 4.5:
            problems.append("words below 4.5:1")
        return problems
    if contrast(unavailable["colour"], unavailable["fill"]) < 4.5:
        problems.append("words below 4.5:1")
    if contrast(available["edge"], available["fill"]) < 3:
        problems.append("available edge below 3:1")
    if unavailable["edgeStyle"] != available["edgeStyle"]:
        problems.append("edge style changed")
    if scheme == "dark":
        # The fill alone is about 1.05:1 from the work area: the edge fades.
        if contrast(unavailable["edge"], unavailable["fill"]) >= 1.5:
            problems.append("edge not faded")
    else:
        # Light is as it was: the control edge, on a fill that differs.
        if unavailable["edge"] != available["edge"]:
            problems.append("light edge changed")
        if contrast(unavailable["fill"], available["fill"]) < 1.1:
            problems.append("fill too close")
    return problems


def family_form(page, origin, scheme):
    """Open the Family form, every module on, in ``scheme`` at 390 px."""
    page.emulate_media(color_scheme=scheme)
    page.set_viewport_size({"width": 390, "height": 844})
    prepare(page, origin, form=paged_form())


@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_family_form_fields_look_unavailable(page, component_origin, scheme):
    """Each family control on the Family form, available then unavailable."""
    family_form(page, component_origin, scheme)
    found = {}
    for selector, kind in FAMILY:
        if kind == "textarea":
            # Additional information is past Financial, whose annual pledge
            # is required before Next leaves it; zero is a valid answer.
            show(page, page.get_by_label("Annual pledge in dollars")).fill("0")
        show(page, page.locator(selector))
        available, unavailable = looks(page, selector)
        found[selector] = unavailable_problems(available, unavailable, kind, scheme)
    assert found == {selector: [] for selector, _ in FAMILY}


@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_a_home_address_waiting_for_a_choice_looks_unavailable(
    page, component_origin, scheme
):
    """The home address, disabled by its group until the Family chooses
    between its edit and a changed record, is drawn as a field disabled by
    itself is, and unlike an available one."""
    page.emulate_media(color_scheme=scheme)
    page.set_viewport_size({"width": 390, "height": 844})
    fresh = form_payload()
    fresh["household"]["fields"][0]["value"] = address(line1="Other home")
    prepare(
        page,
        component_origin,
        submit=lambda route: route.fulfill(
            status=409, json={"error": "review_required", "form": fresh}
        ),
    )
    show(page, page.locator("#family-home_address-line1")).fill("My edit")
    page.locator("#family-home_address-city").fill("Louisville")
    page.locator("#family-home_address-region").select_option("KY")
    page.locator("#family-home_address-postal_code").fill("40223")
    assert review(page)
    page.get_by_role("button", name="Submit to Sample Parish").click()
    choice = page.locator('[data-conflict="family.home_address"]')
    expect(choice).to_be_visible()
    waiting = {}
    for part in ("line1", "country"):
        control = page.locator(f"#family-home_address-{part}")
        expect(control).to_be_disabled()
        page.mouse.move(0, 0)
        waiting[part] = control.evaluate(LOOK)
    choice.get_by_role("radio", name="Use my edit:").check()
    for part, found in waiting.items():
        available, unavailable = looks(page, f"#family-home_address-{part}")
        assert found == unavailable, part
        assert found != available, part


def admin_page(page, url):
    """Open an Admin form page, unless already there, with its folded fields
    (a text's plain-text version and HTML source, #3268) unfolded."""
    if page.url != url:
        page.goto(url)
        page.locator("details.editor-fold").evaluate_all(
            "(folds) => folds.forEach((fold) => { fold.open = true; })"
        )


@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_admin_form_fields_look_unavailable(page, component_origin, scheme):
    """Each plain control on a converted Admin form page, available then
    unavailable."""
    page.emulate_media(color_scheme=scheme)
    found = {}
    for path, selector, kind in ADMIN:
        admin_page(page, component_origin + path)
        expect(page.locator(selector)).to_be_visible()
        available, unavailable = looks(page, selector)
        found[selector] = unavailable_problems(available, unavailable, kind, scheme)
    assert found == {selector: [] for _, selector, _ in ADMIN}


@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_a_live_campaigns_locked_settings_have_the_one_look(
    page, component_origin, scheme
):
    """Each locked setting of a live campaign (a text, a menu, a list box and
    its options) has the unavailable words' colour every other page draws
    (UI-R-013), not a darker one of Campaign settings' own (#2804)."""
    page.emulate_media(color_scheme=scheme)
    page.goto(component_origin + LIVE)
    expect(page.locator("#id_name")).to_be_disabled()
    expected, found = page.evaluate(
        """() => {
          const probe = document.createElement('p');
          probe.style.color = 'var(--text-subtle)';
          document.querySelector('.page').append(probe);
          const expected = getComputedStyle(probe).color;
          probe.remove();
          const locked = [...document.querySelectorAll(
            '.campaign-form :is(input:not([type=hidden]), select, textarea):disabled, '
            + '.campaign-form select:disabled option')];
          return [expected, locked.map(
            (node) => [node.tagName, getComputedStyle(node).color])];
        }"""
    )
    assert {"INPUT", "SELECT", "OPTION"} <= {tag for tag, _ in found}
    assert {colour for _, colour in found} == {expected}


# Each shown locked list box's chosen items: their words, their colour and
# what they are drawn on (the box's fill where an item has none of its
# own), and the box's fill.
CHOSEN = """() => [...document.querySelectorAll('main select[multiple]:disabled')]
  .filter((box) => box.checkVisibility()).flatMap((box) => {
    const fill = getComputedStyle(box).backgroundColor;
    const clear = (colour) => /^rgba\\(.*, 0\\)$|transparent/.test(colour);
    return [...box.selectedOptions].map((item) => {
      const style = getComputedStyle(item);
      return [item.textContent.trim(), style.color,
        clear(style.backgroundColor) ? fill : style.backgroundColor, fill];
    });
  })"""


@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_a_locked_list_boxs_chosen_items_still_read(page, component_origin, scheme):
    """A closed campaign's locked list boxes (its Ministries and its funds)
    show which items were chosen, and their words read at 4.5:1 on what
    they are drawn on (UI-A-001), in both schemes. Chromium draws a chosen
    item on its own grey, under which the unavailable words fell short
    (#2804); WebKit paints its own grey under a chosen item whatever the
    page asks, so there this reads the colours the page sets."""
    page.emulate_media(color_scheme=scheme)
    page.goto(component_origin + LOCKED)
    expect(page.locator("#id_fund_duids")).to_be_disabled()
    found = page.evaluate(CHOSEN)
    assert {"Offertory", "Food pantry"} <= {words for words, *_ in found}
    failures = [
        (words, colour, behind)
        for words, colour, behind, fill in found
        if contrast(colour, behind) < 4.5 or rgb(behind) == rgb(fill)
    ]
    assert failures == []


@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_family_aria_disabled_fields_look_unavailable(page, component_origin, scheme):
    """``aria-disabled`` (Sync's focusable unavailable fields, UI-R-013)
    draws the same unavailable look as ``disabled`` on every family control."""
    family_form(page, component_origin, scheme)
    found = {}
    for selector, kind in FAMILY:
        if kind == "textarea":
            show(page, page.get_by_label("Annual pledge in dollars")).fill("0")
        show(page, page.locator(selector))
        available, unavailable = looks(page, selector, "aria")
        found[selector] = unavailable_problems(available, unavailable, kind, scheme)
        if kind != "checkbox":
            assert unavailable == drawn(page, selector, "disabled"), selector
    assert found == {selector: [] for selector, _ in FAMILY}


@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_a_focused_aria_disabled_field_keeps_the_focus_edge(
    page, component_origin, scheme
):
    """A focused ``aria-disabled`` field keeps the focus colour on its edge,
    as an available focused field has, so the ring is whole (not a grey or
    near-invisible edge against the ring)."""
    family_form(page, component_origin, scheme)
    # Open the household's fields (#3090) by keyboard: after a press, Firefox
    # draws no focus ring on a select that a script then focuses.
    show(page, page.locator("#member-household-card-edit")).focus()
    page.keyboard.press("Space")
    for selector, kind in FAMILY:
        if kind == "checkbox":
            continue
        if kind == "textarea":
            show(page, page.get_by_label("Annual pledge in dollars")).fill("0")
        show(page, page.locator(selector))
        focused = drawn(page, selector, focus=True)
        unavailable = drawn(page, selector, "aria", focus=True)
        assert unavailable["edge"] == focused["edge"], selector
        assert unavailable["outline"] == focused["outline"], selector
        # And the unavailable fill and words stay.
        assert unavailable["fill"] != focused["fill"], selector


@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_a_refused_unavailable_field_keeps_its_whole_error_look(
    page, component_origin, scheme
):
    """A refused field that is also unavailable keeps the red edge and its
    inset line, as the refused available field has; the Family form for both
    ``disabled`` and ``aria-disabled``, and Admin plain controls."""
    family_form(page, component_origin, scheme)
    for selector, kind in FAMILY:
        if kind == "checkbox":
            continue
        if kind == "textarea":
            show(page, page.get_by_label("Annual pledge in dollars")).fill("0")
        show(page, page.locator(selector))
        refused = drawn(page, selector, invalid=True)
        assert refused["edge"] != drawn(page, selector)["edge"], selector
        for how in ("disabled", "aria"):
            both = drawn(page, selector, how, invalid=True)
            assert both["edge"] == refused["edge"], (selector, how)
            assert both["shadow"] == refused["shadow"], (selector, how)
            assert both["fill"] != refused["fill"], (selector, how)
    for path, selector, kind in ADMIN:
        if kind == "checkbox":
            continue
        admin_page(page, component_origin + path)
        expect(page.locator(selector)).to_be_visible()
        refused = drawn(page, selector, invalid=True)
        assert refused["edge"] != drawn(page, selector)["edge"], selector
        both = drawn(page, selector, "disabled", invalid=True)
        assert both["edge"] == refused["edge"], selector
        assert both["shadow"] == refused["shadow"], selector


@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_an_unavailable_box_dims_the_label_beside_it(page, component_origin, scheme):
    """A box with its label beside it, not around it (#3247), dims its words
    for ``disabled`` and for ``aria-disabled``, as a wrapped label's do, so
    in dark (where a browser may draw an unavailable unticked box like an
    available one) the words still say so. Each arm of the selector is
    measured: the label row after the box (Campaign settings' Census), the
    label right after it (a report's checkbox), and a label before it with
    a help line between (Django's field group, as on the Content page)."""
    page.emulate_media(color_scheme=scheme)
    found = {}
    for path, selector, arm in BESIDE:
        page.goto(component_origin + path)
        box = page.locator(selector)
        expect(box).to_be_visible()
        # The label really is outside the box, so this is not the wrapped
        # case, and the markup is the arm this case stands for.
        assert box.evaluate("(node) => node.closest('label') === null"), selector
        assert page.locator(arm).count() == 1, arm
        for how in ("disabled", "aria"):
            available, unavailable = looks(page, selector, how)
            found[(selector, how)] = unavailable_problems(
                available, unavailable, "checkbox", scheme
            )
    assert found == {(s, h): [] for _, s, _ in BESIDE for h in ("disabled", "aria")}


@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_an_aria_disabled_box_dims_the_label_around_it(page, component_origin, scheme):
    """A label that wraps the box dims for ``aria-disabled`` as for
    ``disabled`` (#3247: the spec promises both states for both layouts)."""
    page.emulate_media(color_scheme=scheme)
    page.goto(component_origin + LIVE)
    selector = "#id_ministry_leader_roles_0"
    expect(page.locator(selector)).to_be_visible()
    assert page.locator(selector).evaluate("(node) => node.closest('label') !== null")
    available, unavailable = looks(page, selector, "aria")
    assert unavailable_problems(available, unavailable, "checkbox", scheme) == []
