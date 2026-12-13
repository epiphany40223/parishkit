"""Every caution about what cannot be undone looks the same (UI-R-024, #3050).

Each place that says what an action cannot undo draws the family's
irreversible caution (parishkit/irreversible-caution.html): the warning
notice with the warning icon. On a converted page the family layer draws
it; on a classic page the classic bridge gives it the same look
(classic-bridge.css, 5). Each case opens its page at its real address
(the component pages), and its dialog if the caution is in one, and
checks, in the light and dark schemes, the warning tone, its line all
round, the warning icon in a column of its own beside the words, and an
axe-clean page. Delete scheduled email's caution,
said only for a schedule that has sent email, is decided before the
dialog's first frame, so it never appears or vanishes in an open dialog
(UI-R-011). On a classic page the icon sits against the first line as on
a converted one. That no other template draws such a caution is the static
guard's (tests/test_ui_irreversible_caution.py).
"""

import re
from pathlib import Path

import pytest

import parishkit.ui as ui

from .automation_components import ACCESS
from .go_live_components import CONFIRM, GO_LIVE
from .hosted_file_components import LIBRARY
from .live_status_components import CHANGE_STUCK
from .past_campaign_components import PAGE as PAST_CAMPAIGNS
from .publication_components import CHECKED as UPDATE_CHECKED
from .schedule_list_components import EDIT_SENT
from .schedule_list_components import LIST as SCHEDULES
from .test_components import axe_violations
from .waits import eventually, visible

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)

VIEWPORT = {"width": 1366, "height": 900}
# Prepare, ready, with Stop go-live (go_live_components' prepare pages).
PREPARE_READY = "/go-live-prepare-ready"
FAMILY = (Path(ui.__file__).parent / "static/parishkit/parishkit.css").read_text(
    encoding="utf-8"
)


def scheme_colour(token, scheme):
    """The family token's colour in ``scheme`` as a browser computes it."""
    pair = re.search(rf"--{token}: light-dark\((#\w{{6}}), (#\w{{6}})\);", FAMILY)
    value = pair[1] if scheme == "light" else pair[2]
    return "rgb({}, {}, {})".format(*(int(value[i : i + 2], 16) for i in (1, 3, 5)))


def button(name):
    """Opens a dialog with the page's button ``name``."""
    return lambda page: page.get_by_role("button", name=name, exact=True).click()


def review_changes(page):
    """Edit scheduled email: change the time, then Review changes."""
    page.locator('[name="schedule-time"]').fill("10:30")
    page.get_by_role("button", name="Review changes").click()


def cancel_change(page):
    """Change status's Cancel this change, in its live region."""
    page.locator("#change-status").get_by_role(
        "button", name="Cancel this change"
    ).click()


# Each caution: its page, how its dialog opens, and its words.
CAUTIONS = {
    # The confirmation dialog's caution, on classic pages: Delete hosted
    # files, Remove past campaign years, and Change status's Cancel this
    # change...
    "hosted-files": (
        LIBRARY,
        button("Delete parish-picnic"),
        "This cannot be undone. If any chosen file is in use, nothing is deleted.",
    ),
    "past-campaigns": (
        PAST_CAMPAIGNS,
        button("Remove 2025"),
        "This cannot be undone, but the year's file can be imported again later.",
    ),
    "change-cancel": (
        CHANGE_STUCK,
        cancel_change,
        "A cancelled change cannot be resumed. To change the end date later, "
        "review it again on Campaign settings.",
    ),
    # ...and on converted pages: Revoke automation sessions, and Delete
    # scheduled email's marked caution.
    "automation-access": (
        ACCESS,
        button("Revoke launch <assistant>"),
        "This cannot be undone. If the work still needs a session, approve a new one.",
    ),
    "schedule-delete": (
        SCHEDULES,
        button("Delete Reminder 2"),
        "Email already sent is never recalled, and Family codes and links "
        "already emailed keep working.",
    ),
    # Review answers drawn into the shared review dialog, all on converted
    # pages: the schedule review, the go-live reviews and Update
    # ParishSoft's.
    "schedule-changes": (
        EDIT_SENT,
        review_changes,
        "Email already sent cannot be recalled.",
    ),
    "go-live-start": (
        GO_LIVE,
        button("Start go-live"),
        "Deleted Testing data cannot be restored, even if you stop going live later.",
    ),
    "go-live-confirm": (
        CONFIRM,
        button("Confirm Production"),
        "Families can open the form and emails start being sent. This cannot be "
        "undone after the campaign starts.",
    ),
    "production-cancel": (
        "/production-scheduled",
        button("Cancel go-live"),
        "Testing data deleted earlier is not restored; going live again starts "
        "from Check.",
    ),
    "go-live-stop": (
        PREPARE_READY,
        button("Stop go-live"),
        "Testing data already deleted is not restored.",
    ),
    "update-parishsoft": (
        UPDATE_CHECKED,
        button("Update 2 changes"),
        "This cannot be undone from here.",
    ),
    # A caution on the page itself, beside its button (no dialog): Cancel
    # setup on Initial setup, a classic page, and on Finishing setup, a
    # converted one (the Administrator's call, 2026-12-11).
    "setup-cancel": (
        "/setup",
        None,
        "Cancel permanently ends this attempt and clears its temporary "
        "settings. A new login is required to restart.",
    ),
    "setup-finishing-cancel": (
        "/setup-installation",
        None,
        "This will permanently end your initial setup attempt.",
    ),
}

# What draws the caution: its box, its line on every side, its room, and its
# icon and words side by side.
LOOK = """(node) => {
    const look = getComputedStyle(node);
    const icon = node.querySelector(':scope > svg.icon');
    const words = node.querySelector(':scope > .notice-body');
    const sides = ['Top', 'Right', 'Bottom', 'Left'];
    const box = icon.getBoundingClientRect();
    const text = words.getBoundingClientRect();
    return {
        background: look.backgroundColor,
        lines: [...new Set(sides.map((side) => look[`border${side}Color`]))],
        widths: [...new Set(sides.map((side) => look[`border${side}Width`]))],
        radius: look.borderTopLeftRadius,
        padding: look.padding,
        size: look.fontSize,
        display: look.display,
        icon: getComputedStyle(icon).color,
        sprite: icon.querySelector('use').getAttribute('href').split('#')[1],
        silent: icon.getAttribute('aria-hidden'),
        iconSize: [box.width, box.height],
        beside: box.right <= text.left && box.top < text.bottom
            && box.top >= node.getBoundingClientRect().top,
    };
}"""
# Where the icon stands below the caution's top edge, in CSS pixels.
ICON_OFFSET = """(node) => node.querySelector(':scope > svg.icon')
    .getBoundingClientRect().top - node.getBoundingClientRect().top"""


def opened(page, origin, case, scheme):
    """The caution of ``case`` in ``scheme``, its dialog opened if it has
    one."""
    address, open_dialog, words = CAUTIONS[case]
    page.set_viewport_size(VIEWPORT)
    page.emulate_media(color_scheme=scheme, reduced_motion="reduce")
    page.goto(origin + address)
    scope = page
    if open_dialog is not None:
        open_dialog(page)
        scope = page.locator("dialog[open]")
        visible(scope)
    caution = scope.locator("[data-irreversible-caution]")
    visible(caution)
    assert words in caution.inner_text()
    return caution


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("case", sorted(CAUTIONS))
def test_each_caution_is_the_familys_warning_notice(
    page, component_origin, axe_source, case, scheme
):
    """The warning tone, a line all round in the warning border, the
    family's room, corners and size, and the warning icon, hidden from
    assistive technology, in a column of its own beside the words; the
    page with the dialog open is axe-clean."""
    caution = opened(page, component_origin, case, scheme)
    assert caution.evaluate(LOOK) == {
        "background": scheme_colour("warning-soft", scheme),
        "lines": [scheme_colour("warning-border", scheme)],
        "widths": ["1px"],
        "radius": "8px",
        "padding": "12px 16px",
        "size": "14px",
        "display": "grid",
        "icon": scheme_colour("warning", scheme),
        "sprite": "i-warning",
        "silent": "true",
        "iconSize": [16, 16],
        "beside": True,
    }
    assert axe_violations(page, axe_source) == []


# The converted pages' cases, which the classic pages' are measured against.
CONVERTED_CASES = (
    "automation-access",
    "go-live-confirm",
    "go-live-start",
    "go-live-stop",
    "production-cancel",
    "schedule-changes",
    "schedule-delete",
    "setup-finishing-cancel",
    "update-parishsoft",
)


@pytest.mark.parametrize("case", sorted(set(CAUTIONS) - set(CONVERTED_CASES)))
def test_a_classic_cautions_icon_sits_as_on_a_converted_page(
    page, component_origin, case
):
    """On a classic page ui-v1.css's .notice > :first-child would take the
    family's top offset off the icon; the bridge gives it back, so the icon
    stands as far below the caution's top edge as on a converted page,
    within half a pixel."""
    converted = [
        opened(page, component_origin, name, "light").evaluate(ICON_OFFSET)
        for name in CONVERTED_CASES
    ]
    classic = opened(page, component_origin, case, "light").evaluate(ICON_OFFSET)
    assert max(converted) - min(converted) <= 0.5
    assert abs(classic - converted[0]) <= 0.5, (classic, converted)


# Read in the first frame after the opening click, before anything is
# painted: whether the dialog is open, whether its marked caution is shown,
# and where its buttons stand.
FIRST_FRAME = """() => document.addEventListener('click', () => {
    requestAnimationFrame(() => {
        const dialog = document.getElementById('schedule-delete');
        window.firstFrame = {
            open: dialog.open,
            hidden: dialog.querySelector('[data-confirm-caution-marked]').hidden,
            accept: dialog.querySelector('[data-confirm-accept]')
                .getBoundingClientRect().top,
        };
    });
}, {capture: true, once: true})"""
SETTLED = """() => {
    const dialog = document.getElementById('schedule-delete');
    return {
        open: dialog.open,
        hidden: dialog.querySelector('[data-confirm-caution-marked]').hidden,
        accept: dialog.querySelector('[data-confirm-accept]')
            .getBoundingClientRect().top,
    };
}"""


@pytest.mark.parametrize(
    ("row", "shown"), [("Delete Reminder 2", True), ("Delete Reminder 1", False)]
)
def test_the_marked_caution_is_decided_before_the_dialog_shows(
    page, component_origin, row, shown
):
    """Delete scheduled email says its caution only for a schedule that has
    sent email (R40b). It is shown or hidden before the dialog's first
    frame, and nothing in the open dialog moves after it."""
    page.set_viewport_size(VIEWPORT)
    page.goto(component_origin + SCHEDULES)
    page.evaluate(FIRST_FRAME)
    page.get_by_role("button", name=row, exact=True).click()
    visible(page.locator("#schedule-delete"))
    eventually(page, "() => window.firstFrame !== undefined")
    first = page.evaluate("() => window.firstFrame")
    assert first["open"] is True
    assert first["hidden"] is (not shown)
    page.wait_for_timeout(300)
    assert page.evaluate(SETTLED) == first
