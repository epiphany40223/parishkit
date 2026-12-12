"""A refused group of choices on Create the campaign and Campaign settings
says its refusal after its choices, in a reserved line, and is marked at the
group (#3065, #3066).

Django draws a refused checkbox group's error list between its legend and
its boxes, and only while refused, so the first tick that cleared it moved
the boxes under the pointer (UI-R-011). The groups (the campaign modules,
the Ministry leader roles, and the Families section's Basic presets, Family
groups and Member statuses) now say it in a reserved line after their
choices that keeps its room when it clears, the group is described by the
line and outlined, never marked by colour alone (UI-A-006), and every
choice is marked, so the first choice clears every mark and the line
together. Each group is checked as the page draws its refusal and as a
refused Review answered in place fills the line (showFieldErrors); the
modules on Campaign settings too.

The groups of boxes also say "at least one" live (sayRequireOne, #2009):
unticking the last box shows the words in the same line, marks every box,
outlines the group and moves nothing; a tick, or the group being hidden,
takes it all back. Tabbing from one box to another says nothing yet.

The outline stays clear of whatever is drawn just above the group (it ran
through Registered to this parish's tip over the Family groups, #3066
review).

The error summary above the form leaves when its last item clears, as
every cleared refusal's does (#592), which can move the whole form up; the
claim checked here is that the group keeps its size, its choices their
place in it and what follows the group its place after it.
"""

from typing import NamedTuple

import pytest

from . import campaign_create_components as create
from . import campaign_settings_components as settings
from .review_helpers import answer_reviews
from .test_campaign_create import fill, watch
from .test_campaign_families import opened
from .test_refused_admin_fields import (
    LOOK,
    OUTLINE,
    clipped_by,
    expect,
    forced,
    look,
    rest,
    within,
)
from .waits import eventually, focused, same_place

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)

MODULES = "Choose at least one of Census, Ministry and Financial stewardship."


class Group(NamedTuple):
    """A refused group: its fieldset's id; the page drawn refused for it;
    its words; the summary's link text; which choice the first change
    picks on that page (one the drawn refusal left unticked); and the same
    in place, on the unrefused page a refused Review answers (one not yet
    chosen)."""

    group_id: str
    path: str
    words: str
    link: str
    first: int
    first_in_place: int


GROUPS = {
    "modules": Group(
        "campaign-modules", create.MODULES_REFUSED, MODULES, MODULES, 0, 1
    ),
    "settings-modules": Group(
        "campaign-modules", settings.DRAFT_MODULES_REFUSED, MODULES, MODULES, 0, 1
    ),
    "leader-roles": Group(
        "id_ministry_leader_roles",
        create.ROLES_REFUSED,
        "Choose at least one role.",
        "Ministry leader roles: Choose at least one role.",
        0,
        0,
    ),
    "family-groups": Group(
        "id_families_groups",
        create.FAMILIES_GROUPS_REFUSED,
        "Choose at least one Family group.",
        "In any of these Family groups: Choose at least one Family group.",
        0,
        1,
    ),
    "member-statuses": Group(
        "id_families_statuses",
        create.FAMILIES_STATUSES_REFUSED,
        "Choose at least one Member status.",
        "With at least one Member whose status is: Choose at least one Member status.",
        0,
        1,
    ),
    "basic-families": Group(
        "id_families_preset",
        create.FAMILIES_PRESET_REFUSED,
        "Choose which Families this campaign is sent to.",
        "Families in this campaign: Choose which Families this campaign is sent to.",
        1,
        1,
    ),
}
FAMILY_GROUPS = ("family-groups", "member-statuses", "basic-families")
CHOICES = "input[type=checkbox], input[type=radio]"

# The first element after a node, in document order, that is drawn and not
# inside it: what follows the group on the page.
AFTER = """(node) => {
  for (let up = node; up; up = up.parentElement) {
    for (let next = up.nextElementSibling; next; next = next.nextElementSibling) {
      if (next.getClientRects().length) return next;
    }
  }
  return null;
}"""

# The room between a group's outline (its box grown by the outline's
# offset and width) and the bottom of the element drawn just before the
# group (not inside it; a visually hidden legend is not drawn there).
ROOM_ABOVE = """(node) => {
  const drawn = (back) => back.getClientRects().length
    && !back.matches(".visually-hidden");
  let above = null;
  for (let up = node; up && !above; up = up.parentElement) {
    let back = up.previousElementSibling;
    while (back && !drawn(back)) back = back.previousElementSibling;
    above = back;
  }
  const style = getComputedStyle(node);
  const reach = parseFloat(style.outlineOffset) + parseFloat(style.outlineWidth);
  const top = node.getBoundingClientRect().top - reach;
  return top - above.getBoundingClientRect().bottom;
}"""


def places(group):
    """The group's size, each choice's place and size in it, and the place
    of what follows it, relative to the group."""
    outer = look(group)
    choices = group.locator(CHOICES)
    following = group.evaluate_handle(AFTER).as_element()
    return {
        "size": outer["box"][2:],
        "choices": [
            within(look(choices.nth(index)), outer) for index in range(choices.count())
        ],
        "after": within(following.evaluate(LOOK), outer)[:2],
    }


def outlined(group, line):
    """The group outlined in the error colour (never colour alone: the
    outline and the words), uncut by any clipping ancestor and clear of
    what is drawn above it."""
    mark = look(group)
    assert mark["outline"] == OUTLINE
    assert mark["outlineColor"] == look(line)["colour"]
    assert clipped_by(group) == []
    assert group.evaluate(ROOM_ABOVE) >= 1


def says(page, group, line, words):
    """The group says ``words``: in its line after every choice, every
    choice marked, the group described by the line and outlined."""
    expect(line).to_be_visible()
    expect(line).to_have_text(words)
    choices = group.locator(CHOICES)
    assert choices.count() >= 2
    for index in range(choices.count()):
        expect(choices.nth(index)).to_have_attribute("aria-invalid", "true")
    assert line.get_attribute("id") in group.get_attribute("aria-describedby").split()
    # The line is inside the group, after its last choice.
    assert group.evaluate("(node, line) => node.contains(line)", line.element_handle())
    last = choices.nth(choices.count() - 1).bounding_box()
    assert line.bounding_box()["y"] >= last["y"] + last["height"]
    rest(page)
    outlined(group, line)


def cleared(group, line):
    """After the first choice: no choice marked, the line hidden and no
    longer describing the group, and the outline gone."""
    expect(group.locator('[aria-invalid="true"]')).to_have_count(0)
    expect(line).to_be_hidden()
    described = (group.get_attribute("aria-describedby") or "").split()
    assert line.get_attribute("id") not in described
    assert look(group)["outline"][0] == "none"


@pytest.mark.parametrize("name", list(GROUPS))
@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_a_refused_group_says_it_after_its_choices(
    page, component_origin, scheme, name
):
    """The page as the server draws it refused for the group: marked at the
    group, outlined in forced colours too, the summary's link taking focus
    to the first choice, and the first choice clearing every mark and the
    line with nothing in or after the group moving (UI-R-011)."""
    refused = GROUPS[name]
    page.emulate_media(color_scheme=scheme)
    page.goto(component_origin + refused.path)
    failures = watch(page)
    group = page.locator(f"#{refused.group_id}")
    line = page.locator(f"#{refused.group_id}_error")
    says(page, group, line, refused.words)
    if forced(page, scheme):
        assert look(group)["outline"] == OUTLINE
    page.emulate_media(color_scheme=scheme, forced_colors="none")

    choices = group.locator(CHOICES)
    page.locator("[data-error-summary]").get_by_role("link", name=refused.link).click()
    focused(choices.first)
    rest(page)
    before = places(group)
    choices.nth(refused.first).click()
    cleared(group, line)
    rest(page)
    assert same_place(places(group), before)
    assert not failures


def refused_in_place(page, origin, name, fixture=None):
    """Open the unrefused page and choose its button, whose Review the
    server answers with ``fixture`` (the page refused for the group, by
    default), status 400, shown in place on the form."""
    fixture = fixture or GROUPS[name].path
    if name == "settings-modules":
        answer_reviews(page, origin, fixture, 400, address=settings.DRAFT)
        page.goto(origin + settings.DRAFT)
        failures = watch(page)
        page.get_by_label("Campaign name").fill("Renamed campaign")
        page.get_by_role("button", name="Save", exact=True).click()
        expect(page.locator("[data-error-summary]")).to_be_visible()
        return failures
    path = create.FAMILIES if name in FAMILY_GROUPS else create.PAGE
    answer_reviews(page, origin, fixture, 400, address=path)
    if path == create.FAMILIES:
        opened(page, origin)
    else:
        page.goto(origin + path)
    failures = watch(page)
    fill(page)
    if name == "leader-roles":
        page.get_by_label("Ministry stewardship").check()
    if name in ("family-groups", "member-statuses"):
        page.locator("#families-mode-advanced").check()
    page.get_by_role("button", name="Create the campaign").click()
    expect(page.locator("[data-error-summary]")).to_be_visible()
    return failures


@pytest.mark.parametrize("name", list(GROUPS))
def test_a_refused_review_in_place_says_it_at_the_group(page, component_origin, name):
    """A Review refused for the group fills the group's own line in place,
    marks every choice and describes the group, as the drawn page does; the
    first choice then clears it all with nothing in or after the group
    moving."""
    refused = GROUPS[name]
    failures = refused_in_place(page, component_origin, name)
    group = page.locator(f"#{refused.group_id}")
    line = page.locator(f"#{refused.group_id}_error")
    says(page, group, line, refused.words)
    # The answer's list is the group's own line, not a list placed beside
    # a control.
    assert page.locator("[data-review-placed]").count() == 0
    before = places(group)
    group.locator(CHOICES).nth(refused.first_in_place).click()
    cleared(group, line)
    rest(page)
    assert same_place(places(group), before)
    assert not failures


def test_a_longer_refusal_keeps_its_room_when_it_clears(page, component_origin):
    """A leader role the roster no longer offers (a ParishSoft refresh
    between drawing the page and posting it) is refused in Django's longer
    words, three lines at 320 px where the roles' line reserves one. The
    answer brings an invisible copy of them (data-refusal-size), so the
    line keeps their room when the first tick clears them: nothing after
    the group moves (#3066 review)."""
    page.set_viewport_size({"width": 320, "height": 800})
    failures = refused_in_place(
        page, component_origin, "leader-roles", create.ROLE_GONE
    )
    group = page.locator("#id_ministry_leader_roles")
    line = page.locator("#id_ministry_leader_roles_error")
    words = (
        f"Select a valid choice. {create.GONE_ROLE} is not one of the available "
        "choices."
    )
    says(page, group, line, words)
    reserved = page.locator("#id_ministry_leader_roles .field-error-line")
    expect(reserved.locator("[data-refusal-size]")).to_have_text(words)
    height = reserved.bounding_box()["height"]
    assert height > 2 * line.locator("li").evaluate(
        "(node) => parseFloat(getComputedStyle(node).lineHeight)"
    )
    before = places(group)
    group.locator(CHOICES).first.click()
    cleared(group, line)
    rest(page)
    assert same_place(places(group), before)
    assert same_place(reserved.bounding_box()["height"], height)
    assert not failures


def open_modules(page, origin):
    """Create the campaign: Census is ticked."""
    page.goto(origin + create.PAGE)


def open_settings_modules(page, origin):
    """Campaign settings' draft: Census is ticked."""
    page.goto(origin + settings.DRAFT)


def open_roles(page, origin):
    """Create the campaign with Ministry stewardship ticked: both roles
    are ticked."""
    page.goto(origin + create.PAGE)
    page.get_by_label("Ministry stewardship").check()


def hide_roles(page):
    """Untick Ministry stewardship, which hides its roles."""
    page.get_by_label("Ministry stewardship").uncheck()


def open_advanced(page, origin):
    """The Families section in Advanced, the rest of the form filled in:
    Active and the Active group are ticked."""
    opened(page, origin)
    fill(page)
    page.locator("#families-mode-advanced").check()


def to_basic(page):
    """Switch the Families section to Basic, which hides Advanced: no
    preset equals an emptied group, so the shared dialog asks first."""
    page.locator("#families-mode-basic").click()
    page.locator("#families-mode-no-basic").get_by_role(
        "button", name="Switch to Basic"
    ).click()
    expect(page.locator("#families-mode-basic")).to_be_checked()


class Live(NamedTuple):
    """A group of boxes the page checks live: how to open the page with
    some ticked, its fieldset's id, its words, and how to hide it (None
    when it is never hidden)."""

    open: object
    group_id: str
    words: str
    hide: object


LIVE = {
    "modules": Live(open_modules, "campaign-modules", MODULES, None),
    "settings-modules": Live(open_settings_modules, "campaign-modules", MODULES, None),
    "leader-roles": Live(
        open_roles, "id_ministry_leader_roles", "Choose at least one role.", hide_roles
    ),
    "family-groups": Live(
        open_advanced,
        "id_families_groups",
        "Choose at least one Family group.",
        to_basic,
    ),
    "member-statuses": Live(
        open_advanced,
        "id_families_statuses",
        "Choose at least one Member status.",
        to_basic,
    ),
}


def untick_all(group):
    """Untick every ticked box in ``group``; return their indexes."""
    boxes = group.locator("input[type=checkbox]")
    ticked = [index for index in range(boxes.count()) if boxes.nth(index).is_checked()]
    assert ticked
    for index in ticked:
        boxes.nth(index).uncheck()
    return ticked


@pytest.mark.parametrize("name", list(LIVE))
def test_unticking_the_last_box_says_it_live_at_the_group(page, component_origin, name):
    """Unticking a group's last box says its words in its reserved line at
    once, marks every box, describes and outlines the group, and moves
    nothing; ticking one again clears it all, and so does hiding the group
    (sayRequireOne, #2009). In the Families section the count line then
    shows no count rather than the same words again (#3066 review)."""
    live = LIVE[name]
    live.open(page, component_origin)
    failures = watch(page)
    group = page.locator(f"#{live.group_id}")
    line = page.locator(f"#{live.group_id}_error")
    expect(line).to_be_hidden()
    rest(page)
    before = places(group)

    ticked = untick_all(group)
    says(page, group, line, live.words)
    assert same_place(places(group), before)
    if live.group_id.startswith("id_families"):
        eventually(
            page, "document.querySelector('[data-families-count]').textContent", ""
        )
        assert live.words not in page.locator("[data-families-preview]").inner_text()
        expect(page.locator("#settings-complete-hint")).to_contain_text(live.words)

    group.locator("input[type=checkbox]").nth(ticked[0]).check()
    cleared(group, line)
    rest(page)
    assert same_place(places(group), before)

    if live.hide is not None:
        untick_all(group)
        expect(line).to_be_visible()
        live.hide(page)
        expect(group).to_be_hidden()
        expect(line).to_be_hidden()
        expect(group.locator('[aria-invalid="true"]')).to_have_count(0)
        described = (group.get_attribute("aria-describedby") or "").split()
        assert line.get_attribute("id") not in described
    assert not failures


def test_tabbing_through_an_empty_group_says_nothing_yet(page, component_origin):
    """A group that starts with no box ticked says nothing and marks no box
    while focus moves from one of its boxes to the next (the keyboard user
    is still on the way to the box they mean); leaving the group says it
    and marks every box (#3066 review)."""
    open_advanced(page, component_origin)
    group = page.locator("#id_families_groups")
    line = page.locator("#id_families_groups_error")
    boxes = group.locator("input[type=checkbox]")
    # As a group starts empty when the parish has no group a preset names:
    # no change event, so the group is not yet reached.
    group.evaluate(
        "(node) => node.querySelectorAll('input')"
        ".forEach((box) => { box.checked = false; })"
    )
    for index in range(boxes.count()):
        boxes.nth(index).focus()
        expect(line).to_be_hidden()
    expect(group.locator('[aria-invalid="true"]')).to_have_count(0)
    page.locator("#id_families_statuses_0").focus()
    expect(line).to_be_visible()
    expect(line).to_have_text("Choose at least one Family group.")
    expect(group.locator('[aria-invalid="true"]')).to_have_count(boxes.count())
