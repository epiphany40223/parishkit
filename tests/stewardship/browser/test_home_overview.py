"""Home as an overview dashboard (#1673; admin-portal spec "Home page").

At a laptop window (1366 x 768) with the menu open, a busy Administrator's
Home shows the Needs attention row, the campaign strip, the response tiles,
Getting started (compact since #3028) and every Next steps card without
scrolling; at 390 px nothing scrolls sideways. Each count line links the
page that lists its items.

The fold depends on the fonts: CI's Linux engines draw DejaVu Sans, wider
than macOS's system font, so text wraps onto more lines there. Measure a
layout change in the Linux engines too (the playwright/python image with
fonts-dejavu-core), not only on macOS.
"""

import pytest

from parishkit.stewardship.help.rendering import topic_url

from .campaign_work_components import HOME_HELD
from .conftest import NOW
from .home_overview_components import (
    CLOSED_OVERVIEW_PATH,
    DRAFT_ENDING_PATH,
    DRAFT_LATE_PATH,
    DRAFT_PATH,
    LAST_WEEK_PATH,
    LEADERLESS_PATH,
    MEMBERSHIPS_ENDING_PATH,
    MISSING_PATH,
    NEW_LEADERS_PATH,
    PATH,
    STOPPED_PATH,
    STOPPED_REMINDER_PATH,
    UPDATE_FAILED_PATH,
    UPDATES_BARRED_PATH,
    UPDATES_HOLD_PATH,
    UPDATES_OFF_PATH,
    UPDATES_OFFSITE_PATH,
    UPDATES_SETTINGS_PATH,
)
from .home_start_components import DRAFT_LEADERS_PATH
from .home_steps_components import HEALTH_PATH
from .review_work_components import HOME_LATER_PATH as REVIEW_HOME_LATER
from .review_work_components import HOME_PATH as REVIEW_HOME_PATH
from .test_family_response import expect
from .test_in_place import MARK, MARKED
from .test_review_live import TICK, answer_checks
from .waits import eventually, has_text, painted, same_place

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)
AXE = """async () => (await axe.run(document, {
  runOnly: {type: 'tag', values: ['wcag2a','wcag2aa','wcag21aa','wcag22aa']}
})).violations.map(({id,impact}) => ({id,impact}))"""
# The bottom of each overview region, in page coordinates; for Next steps,
# its heading's: its cards are checked on their own (STEP_BOTTOMS).
BOTTOMS = """() => Object.fromEntries([
  ['alerts', '.home-alerts'], ['campaign', '[data-home-campaign]'],
  ['tiles', '[data-home-participation]'], ['start', '[data-getting-started]'],
  ['steps', '#next-steps-heading'],
].map(([name, selector]) => {
  const box = document.querySelector(selector).getBoundingClientRect();
  return [name, box.bottom + scrollY];
}))"""
# The bottom of each Next steps card, in page coordinates.
STEP_BOTTOMS = """() => [...document.querySelectorAll(
  '[data-next-steps] [data-link-card]'
)].map((card) => card.getBoundingClientRect().bottom + scrollY)"""


@pytest.mark.parametrize(
    ("path", "lines"),
    [
        (PATH, 3),
        (LEADERLESS_PATH, 3),
        (MISSING_PATH, 4),
        (STOPPED_PATH, 4),
        (STOPPED_REMINDER_PATH, 4),
        (NEW_LEADERS_PATH, 4),
        (MEMBERSHIPS_ENDING_PATH, 4),
        (LAST_WEEK_PATH, 4),
        (CLOSED_OVERVIEW_PATH, 3),
        (DRAFT_PATH, 3),
        (DRAFT_ENDING_PATH, 4),
        (DRAFT_LATE_PATH, 4),
    ],
)
def test_overview_fits_a_laptop_window(page, component_origin, axe_source, path, lines):
    """Every overview region ends above the fold at 1366 x 768, menu open,
    Next steps' heading and every one of its cards included: Getting
    started, before it (#2994), is one compact row (#3028). So it does with
    the no-leader fact (#3801), which may stay all campaign, and with a
    fourth line of Needs attention, campaign Ministries gone from ParishSoft
    (#3885), a stopped send (#4051), new leaders (#4064) or memberships that
    end too early (#4152); in the campaign's
    last week, with the fact, the missing Ministries and its own line;
    after the close, with its eight cards (#527); and in a Testing draft, with
    the memberships that end too early (#4170)."""
    page.set_viewport_size({"width": 1366, "height": 768})
    page.goto(component_origin + path)
    assert page.locator(".admin-nav, nav").first.is_visible()
    expect(page.locator(".home-alerts > li")).to_have_count(lines)
    bottoms = page.evaluate(BOTTOMS)
    assert all(bottom <= 768 for bottom in bottoms.values()), bottoms
    cards = page.evaluate(STEP_BOTTOMS)
    assert cards and max(cards) <= 768, cards
    page.evaluate(axe_source)
    assert page.evaluate(AXE) == []


def test_the_last_week_line_makes_the_panel_no_taller(page, component_origin):
    """The line on extending the end date (#527) takes its room from the
    panel's own spacing in a laptop window, and links Campaign settings; on a
    phone it wraps, with no sideways scroll."""
    page.set_viewport_size({"width": 1366, "height": 768})
    page.goto(component_origin + PATH)
    usual = page.locator("[data-home-campaign]").bounding_box()["height"]
    page.goto(component_origin + LAST_WEEK_PATH)
    line = page.locator("[data-home-extend]")
    expect(line.get_by_role("link", name="Campaign settings")).to_have_attribute(
        "href", "/admin/campaign/settings/"
    )
    now = page.locator("[data-home-campaign]").bounding_box()["height"]
    assert now <= usual + 0.5, (usual, now)
    page.set_viewport_size({"width": 320, "height": 844})
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")


def test_overview_counts_link_their_pages(page, component_origin):
    """Each count line and link card names its count and links its page."""
    page.set_viewport_size({"width": 1366, "height": 768})
    page.goto(component_origin + PATH)
    alerts = page.get_by_role("list", name="Needs attention")
    expect(alerts.locator("[data-home-health]")).to_have_text(
        "Error 2 system problems. See System health"
    )
    expect(alerts.get_by_role("link", name="See System health")).to_have_attribute(
        "href", "/admin/system/health/"
    )
    expect(alerts.locator("[data-home-failed-tasks]")).to_contain_text(
        "3 background tasks failed in the past 24 hours."
    )
    expect(alerts.get_by_role("link", name="See automation notices")).to_have_attribute(
        "href", "/admin/users/automation/#automation-notices"
    )
    campaign = page.get_by_role("region", name="Stewardship 2027")
    expect(campaign.locator("[data-days-left] dd")).to_have_text("51 days")
    tiles = page.get_by_role("list", name="Family participation")
    expect(tiles.locator("[data-stat]")).to_have_count(3)
    expect(campaign.get_by_role("link", name="Response dashboard")).to_have_attribute(
        "href", "/admin/reports/responses/"
    )
    steps = page.get_by_role("list", name="Next steps")
    # The name says what is counted, so no note repeats it (#3885).
    roster = steps.get_by_role(
        "link", name="Ministry requests to enter by hand 12", exact=True
    )
    expect(roster).to_be_visible()
    assert "link-card-attention" in roster.locator("..").get_attribute("class")
    # Sent mail's other-mode link sits beside the card's own link, so the
    # card keeps its two lines (#1576).
    mail = steps.get_by_role("link", name="Sent mail 2 may not have arrived")
    other = steps.get_by_role("link", name="1 in Testing may not have arrived")
    expect(other).to_have_attribute(
        "href", "/admin/mail/sent/?state=needs_review&mode=testing"
    )
    main_box, other_box = mail.bounding_box(), other.bounding_box()
    assert other_box["x"] >= main_box["x"] + main_box["width"] - 0.5
    assert other_box["y"] < main_box["y"] + main_box["height"]


# Whether the heading a link leads to is in the window with nothing over it.
IN_VIEW = """() => {
  const heading = document.querySelector('#ministry-catalog-heading');
  const box = heading.getBoundingClientRect();
  if (box.top < 0 || box.bottom > innerHeight) return false;
  const middle = document.elementFromPoint(box.left + 5, (box.top + box.bottom) / 2);
  return middle !== null && (heading === middle || heading.contains(middle));
}"""


@pytest.mark.parametrize("width", [320, 1366])
def test_the_gone_ministries_line_leads_to_its_panel(
    page, component_origin, axe_source, width
):
    """See which (#3885) brings the panel's heading into view, on a phone
    below the top bar that stays on screen; nothing scrolls sideways."""
    page.set_viewport_size({"width": width, "height": 768})
    page.goto(component_origin + MISSING_PATH)
    alerts = page.get_by_role("list", name="Needs attention")
    expect(alerts.locator("[data-home-missing-ministries]")).to_contain_text(
        "Warning 12 campaign Ministries are no longer in ParishSoft."
    )
    assert page.evaluate(IN_VIEW) is False
    alerts.get_by_role(
        "link", name="See which campaign Ministries are no longer in ParishSoft"
    ).click()
    eventually(page, IN_VIEW)
    panel = page.get_by_role("region", name="ParishSoft Ministry changes")
    expect(panel.get_by_role("heading", level=3)).to_have_text(
        "Other changes in the past 7 days"
    )
    expect(panel.get_by_role("alert")).to_have_count(0)
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.evaluate(axe_source)
    assert page.evaluate(AXE) == []


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("width", [320, 390, 1366])
@pytest.mark.parametrize(
    ("path", "words"),
    [
        (
            STOPPED_PATH,
            "Warning The invitation was stopped. 1,031 Families have not got it. "
            "See Mail queue",
        ),
        (
            STOPPED_REMINDER_PATH,
            "A reminder was stopped. 1 Family has not got it. See Mail queue",
        ),
    ],
)
def test_a_stopped_send_leads_to_mail_queue(
    page, component_origin, axe_source, path, words, width, scheme
):
    """The line (#4051) stands third, after what failed, and links the place
    that has Send to the rest; nothing scrolls sideways, in either scheme."""
    page.emulate_media(color_scheme=scheme)
    page.set_viewport_size({"width": width, "height": 844})
    page.goto(component_origin + path)
    line = page.get_by_role("list", name="Needs attention").locator("> li").nth(2)
    expect(line).to_have_text(words)
    expect(line.get_by_role("link", name="See Mail queue")).to_have_attribute(
        "href", "/admin/mail/queue/#send-stop"
    )
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.evaluate(axe_source)
    assert page.evaluate(AXE) == []


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("width", [320, 1366])
@pytest.mark.parametrize("path", [NEW_LEADERS_PATH, DRAFT_LEADERS_PATH])
def test_new_leaders_lead_to_their_import(
    page, component_origin, axe_source, path, width, scheme
):
    """The line (#4064) stands after what failed, or a draft's late start, without
    a state word, and links Leaders to add, in a draft too; nothing scrolls sideways, in
    either scheme."""
    page.emulate_media(color_scheme=scheme)
    page.set_viewport_size({"width": width, "height": 844})
    page.goto(component_origin + path)
    lines = page.get_by_role("list", name="Needs attention").locator("> li")
    line = lines.nth(2) if path == NEW_LEADERS_PATH else lines.last
    expect(line).to_have_text(
        "71 new Ministry leaders in ParishSoft can't sign in yet. See Leaders to add"
    )
    expect(line.get_by_role("link", name="See Leaders to add")).to_have_attribute(
        "href", "/admin/users/?tab=leaders"
    )
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.evaluate(axe_source)
    assert page.evaluate(AXE) == []


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("width", [320, 1366])
def test_memberships_that_end_too_early_lead_to_the_help(
    page, component_origin, axe_source, width, scheme
):
    """The line (#4152) says how many and from when, and links the help section
    that says the rest. Nothing scrolls sideways, in either scheme."""
    page.emulate_media(color_scheme=scheme)
    page.set_viewport_size({"width": width, "height": 844})
    page.goto(component_origin + MEMBERSHIPS_ENDING_PATH)
    line = page.locator("[data-home-memberships-ending]")
    expect(line).to_have_text(
        "Warning 1,972 Ministry memberships end too early, from September 30, 2026. "
        "See what to do"
    )
    expect(line.get_by_role("link", name="See what to do")).to_have_attribute(
        "href", topic_url("ministries", "ending")
    )
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.evaluate(axe_source)
    assert page.evaluate(AXE) == []


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("width", [320, 1366])
def test_failed_tasks_lead_to_the_failed_emails_first(
    page, component_origin, axe_source, width, scheme
):
    """Sent mail's Failed list, then the tasks (#4415); nothing scrolls
    sideways, in either scheme."""
    page.emulate_media(color_scheme=scheme)
    page.set_viewport_size({"width": width, "height": 844})
    page.goto(component_origin + PATH)
    line = page.locator("[data-home-failed-tasks]")
    expect(line).to_have_text(
        "Error 3 background tasks failed in the past 24 hours. "
        "See failed emails · See failed tasks"
    )
    for name, target in (
        ("See failed emails", "/admin/mail/sent/?state=permanent_failure"),
        ("See failed tasks", "/admin/system/background/?state=failed"),
    ):
        link = line.get_by_role("link", name=name)
        expect(link).to_have_attribute("href", target)
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.evaluate(axe_source)
    assert page.evaluate(AXE) == []


def test_overview_has_no_sideways_scroll_on_a_phone(page, component_origin):
    """At 390 px the count lines, strip, tiles and cards stack."""
    page.set_viewport_size({"width": 390, "height": 844})
    page.goto(component_origin + PATH)
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")


# The campaign strip's facts at their longest, in its order: a scheduled
# campaign (its Status and "Opens in" are the longest of theirs) and the
# default date format's widest dates and times.
LONGEST = [
    ("Status", "Scheduled"),
    ("Dates", "May 30, 2026 – May 30, 2026"),
    ("Opens in", "300 days"),
    ("Next Family mailing", "May 30, 2026 10:00 AM"),
    ("ParishSoft data as of", "May 30, 2026 10:00 AM"),
    ("Ministries with no leader", "200"),
]
# Writes them into the strip; the last fact's link keeps its element.
LENGTHEN = """facts => {
  const drawn = [...document.querySelectorAll('.home-facts > div')];
  if (drawn.length !== facts.length) throw new Error(`${drawn.length} facts`);
  drawn.forEach((fact, index) => {
    const name = fact.querySelector('dt');
    (name.querySelector('a') || name).textContent = facts[index][0];
    fact.querySelector('dd').textContent = facts[index][1];
  });
}"""
FACT_TOPS = """() => [...document.querySelectorAll('.home-facts > div')]
  .map((fact) => fact.getBoundingClientRect().top)"""


@pytest.mark.parametrize("width", [320, 1366])
def test_ministries_with_no_leader_are_a_fact_of_the_campaign(
    page, component_origin, axe_source, width
):
    """Two campaign Ministries nobody leads (#3801) are the campaign strip's
    last fact, its words a 24 px target (UI-A-004) linking Leaders by Ministry.
    On a laptop the strip stays one row, with every fact at its longest too;
    on a phone nothing scrolls sideways."""
    page.set_viewport_size({"width": width, "height": 900})
    page.goto(component_origin + LEADERLESS_PATH)
    fact = page.locator(".home-facts > div").last
    expect(fact.locator("dt")).to_have_text("Ministries with no leader")
    expect(fact.locator("dd")).to_have_text("2")
    link = fact.get_by_role("link", name="Ministries with no leader")
    expect(link).to_have_attribute("href", "/admin/parish/ministries/?tab=by-ministry")
    box = link.bounding_box()
    assert box["width"] >= 24 and box["height"] >= 24, box
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.evaluate(axe_source)
    assert page.evaluate(AXE) == []
    if width == 1366:
        tops = page.evaluate(FACT_TOPS)
        assert len(tops) == 6 and len(set(tops)) == 1, tops
    page.evaluate(LENGTHEN, LONGEST)
    if width == 1366:
        tops = page.evaluate(FACT_TOPS)
        assert len(set(tops)) == 1, tops
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")


# A draft's facts at their longest: its mailing's label is the longer one
# (#3885), and it counts the Ministries with no leader too (#4227).
DRAFT_LONGEST = [
    ("Status", "Draft"),
    *LONGEST[1:3],
    ("Next Family mailing, once live", "May 30, 2026 10:00 AM"),
    *LONGEST[4:],
]


def test_a_drafts_longer_mailing_label_keeps_the_strip_to_one_row(
    page, component_origin
):
    """The words "once live" (#3885) cost Home no second row on a laptop, with
    the Ministries that have no leader yet (#4227)."""
    page.set_viewport_size({"width": 1366, "height": 768})
    page.goto(component_origin + DRAFT_PATH)
    expect(page.locator("[data-home-leaderless] dd")).to_have_text("71")
    page.evaluate(LENGTHEN, DRAFT_LONGEST)
    tops = page.evaluate(FACT_TOPS)
    assert len(tops) == 6 and len(set(tops)) == 1, tops
    # So do the words once the invitation's time has passed (#4455).
    late = [
        *DRAFT_LONGEST[:3],
        ("Invitation goes out", "As soon as you go live"),
        *DRAFT_LONGEST[4:],
    ]
    page.evaluate(LENGTHEN, late)
    tops = page.evaluate(FACT_TOPS)
    assert len(tops) == 6 and len(set(tops)) == 1, tops


@pytest.mark.parametrize("width", [320, 1366])
def test_the_updates_line_is_quiet_and_last(page, component_origin, axe_source, width):
    """Home ends with the installed version and updates (#3553), its times in
    the browser's own zone, one line on a laptop and wrapped on a phone; a
    failed update is a Needs attention warning as well."""
    page.set_viewport_size({"width": width, "height": 900})
    page.goto(component_origin + PATH)
    line = page.locator("[data-home-updates]")
    # NOW less five hours, and less twelve days, in Los Angeles.
    expect(line).to_contain_text("Last check for updates: Sep 10, 2026 12:00 AM")
    expect(line).to_contain_text("Last update: Aug 29, 2026 5:00 AM")
    steps = page.locator("[data-next-steps]").bounding_box()
    assert line.bounding_box()["y"] >= steps["y"] + steps["height"]
    if width == 1366:
        tops = line.locator("div").evaluate_all(
            "(all) => all.map((one) => one.getBoundingClientRect().top)"
        )
        assert len(tops) == 3 and len(set(tops)) == 1, tops
    assert page.locator("[data-home-update-trouble]").count() == 0
    page.goto(component_origin + UPDATE_FAILED_PATH)
    alerts = page.get_by_role("list", name="Needs attention")
    expect(alerts.locator("[data-home-update-trouble]")).to_contain_text(
        "Warning The update to version 1.62.0 failed (September 10, 2026"
    )
    # A newer one that is not old enough: the row's longest words (#3214).
    expect(page.locator("[data-home-new-version]")).to_contain_text(
        "New version: 1.63.0 is not installed before Sep 12, 2026 5:00 AM"
    )
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.evaluate(axe_source)
    assert page.evaluate(AXE) == []


@pytest.mark.parametrize("width", [320, 1366])
def test_the_updates_line_says_that_checks_are_off(
    page, component_origin, axe_source, width
):
    """With checks turned off (#3641) the row says so in place of the last
    check, as of a time in the browser's own zone, and nothing needs
    attention."""
    page.set_viewport_size({"width": width, "height": 900})
    page.goto(component_origin + UPDATES_OFF_PATH)
    line = page.locator("[data-home-updates]")
    expect(line).to_contain_text(
        "Checks for updates: turned off (as of Sep 10, 2026 12:00 AM"
    )
    expect(line).not_to_contain_text("Last check for updates")
    expect(line).to_contain_text("Last update: Aug 29, 2026 5:00 AM")
    assert page.locator("[data-home-update-trouble]").count() == 0
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.evaluate(axe_source)
    assert page.evaluate(AXE) == []


@pytest.mark.parametrize("width", [320, 1366])
def test_updates_on_hold_are_quiet_and_unused_settings_are_not(
    page, component_origin, axe_source, width
):
    """The hold (#3214) is one more fact of the quiet row, as of a time in the
    browser's own zone. Settings that the updater cannot use are a warning, or
    an error while nothing is installed (#4058)."""
    page.set_viewport_size({"width": width, "height": 900})
    page.goto(component_origin + UPDATES_HOLD_PATH)
    expect(page.locator("[data-home-updates]")).to_contain_text(
        "Installing updates: on hold for the campaign (as of Sep 10, 2026 4:50 AM"
    )
    # And which version waits meanwhile, as quietly (#3214, P-21).
    waits = page.locator("[data-home-updates] [data-home-new-version]")
    expect(waits).to_contain_text(
        "New version: 1.62.0 is ready to install (found Sep 7, 2026 5:00 AM"
    )
    assert page.locator("[data-home-update-trouble]").count() == 0
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.evaluate(axe_source)
    assert page.evaluate(AXE) == []
    alert = page.get_by_role("list", name="Needs attention").locator(
        "[data-home-update-trouble]"
    )
    for path, first, last in (
        (
            UPDATES_SETTINGS_PATH,
            "Warning The server can’t use the saved update settings. The server goes "
            "by the last ones that worked. It last looked at September 10, 2026",
            "Save good settings on Updates. See Updates. Ask IT: If this comes back, "
            "the update log on the server says why.",
        ),
        (
            UPDATES_BARRED_PATH,
            "Error The server can’t use the saved update settings. The server "
            "installs no updates, not even security fixes. It last looked at",
            "See Updates. Ask IT: Follow “The update policy” in the deployment guide.",
        ),
    ):
        page.goto(component_origin + path)
        expect(alert).to_contain_text(first)
        expect(alert).to_contain_text(last)
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        for scheme in ("light", "dark"):
            page.emulate_media(color_scheme=scheme, reduced_motion="reduce")
            page.evaluate(axe_source)
            assert page.evaluate(AXE) == [], (path, scheme)
    page.emulate_media(color_scheme="light")


@pytest.mark.parametrize("width", [320, 1366])
def test_updates_that_wait_for_off_site_copies_link_the_page(
    page, component_origin, axe_source, width
):
    """One more fact of the quiet row (#4014), with the page that ends it; and the
    warning that the server could not install updates links it too."""
    page.set_viewport_size({"width": width, "height": 900})
    page.goto(component_origin + UPDATES_OFFSITE_PATH)
    line = page.locator("[data-home-updates]")
    expect(line).to_contain_text("waiting until off-site backup copies are set up.")
    # Not "ready": the updater refuses it by hand too.
    expect(line).to_contain_text("New version: 1.62.0 (found Sep 7, 2026 5:00 AM")
    for place in (line, page.locator("[data-home-update-trouble]")):
        link = place.get_by_role("link", name="Set up off-site backups")
        expect(link).to_have_attribute("href", "/admin/system/integrations/backup/")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.evaluate(axe_source)
    assert page.evaluate(AXE) == []


# Each split card's box, its links' boxes in DOM order and its panel's box,
# each as [left, top, right, bottom].
SPLIT_CARDS = """() => {
  const box = node => {
    const r = node.getBoundingClientRect();
    return [r.left, r.top, r.right, r.bottom];
  };
  return [...document.querySelectorAll('.link-card-split')].map(card => ({
    card: box(card), links: [...card.querySelectorAll(':scope > a')].map(box),
    panel: box(card.closest('.panel')),
  }));
}"""
# Firefox and WebKit report client rectangles a fraction of a pixel apart.
FRACTION = 0.5
BORDER = 1


def inside(inner, outer):
    """Whether box ``inner`` lies in box ``outer``, give or take FRACTION."""
    return (
        inner[0] >= outer[0] - FRACTION
        and inner[1] >= outer[1] - FRACTION
        and inner[2] <= outer[2] + FRACTION
        and inner[3] <= outer[3] + FRACTION
    )


@pytest.mark.parametrize(
    ("width", "size", "stacked"),
    [(320, "100%", True), (320, "200%", True), (1366, "100%", False)],
)
def test_split_card_holds_both_its_links(page, component_origin, width, size, stacked):
    """Sent mail's card is as tall as both its links (#3568), on a phone, where
    the second goes below the first, at 200% text too, and beside it on a
    laptop: each link lies inside the card, the card inside its panel, and
    the links leave no empty strip between them or under the last."""
    page.set_viewport_size({"width": width, "height": 768})
    page.goto(component_origin + PATH)
    page.evaluate("size => { document.documentElement.style.fontSize = size; }", size)
    page.evaluate("document.fonts.ready.then(() => true)")
    painted(page)
    cards = page.evaluate(SPLIT_CARDS)
    assert len(cards) == 1, cards
    card, (own, other), panel = cards[0]["card"], cards[0]["links"], cards[0]["panel"]
    assert inside(own, card) and inside(other, card), cards
    assert inside(card, panel), cards
    # The second link starts where the first ends, below it or beside it,
    # and reaches the card's bottom border.
    edge = 1 if stacked else 0
    assert same_place(other[edge], own[edge + 2]), cards
    assert same_place(other[3], card[3] - BORDER), cards


# Each Review work half's label as drawn: innerText applies text-transform,
# so it reads the case a sighted reader sees.
KICKERS = """() => [...document.querySelectorAll('.review-work-kicker')].map(el => {
  const style = getComputedStyle(el);
  return [el.innerText, style.textTransform, style.letterSpacing];
})"""
# The separator between the halves, read the same way.
SEPARATORS = KICKERS.replace(".review-work-kicker", ".review-work-or")


def test_review_work_halves_are_labelled_in_sentence_case(page, component_origin):
    """Review work's One at a time and In bulk labels, and the "or" between
    them, are sentence case, with no uppercase or extra letter-spacing (the
    Administrator, 2026-12-09)."""
    page.set_viewport_size({"width": 1366, "height": 768})
    page.goto(component_origin + REVIEW_HOME_PATH)
    assert page.evaluate(KICKERS) == [
        ["One at a time", "none", "normal"],
        ["In bulk", "none", "normal"],
    ]
    assert page.evaluate(SEPARATORS) == [["or", "none", "normal"]]


# Home in other states: the warning count line, a Review work split, and a
# first campaign held by campaign work.
STATES = [PATH, HEALTH_PATH, REVIEW_HOME_PATH, HOME_HELD]


@pytest.mark.parametrize("path", STATES)
@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("width", [320, 1440])
def test_converted_home_passes_axe_in_both_schemes(
    page, component_origin, axe_source, width, scheme, path
):
    """UI-A-002 on the converted Home (#2757): each state axe-clean at 320
    and 1440 px in light and dark, nothing scrolls sideways, and the Getting
    started card's compact row marks the active campaign's part in words
    (#3028)."""
    page.emulate_media(color_scheme=scheme)
    page.set_viewport_size({"width": width, "height": 900})
    page.goto(component_origin + path)
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    if path == PATH:
        here = page.get_by_role("region", name="Getting started").locator(
            ".home-start-here"
        )
        expect(here).to_contain_text("You are here: During the campaign")
    page.evaluate(axe_source)
    assert page.evaluate(AXE) == [], path


# Home's own panels' headings (the panels directly in .home), in DOM order,
# each with its top in page coordinates.
PANELS = """() => [...document.querySelectorAll(
  '.home > section.panel > .panel-header h2'
)].map((h) => [h.textContent.trim(), h.getBoundingClientRect().top + scrollY])"""
# The level of every heading drawn in main, in DOM order.
LEVELS = """() => [...document.querySelectorAll('main :is(h1, h2, h3, h4, h5, h6)')]
  .filter((h) => h.getClientRects().length > 0).map((h) => Number(h.tagName[1]))"""
# The orientation boxes come before Review work (#2994).
ORDER = ["Stewardship 2027", "Getting started", "Next steps", "Review work"]


def panel_order(page):
    """Home's panel headings in DOM order, once they are checked to be drawn
    top to bottom in that same order (UI-A-001's reading-order criteria,
    WCAG SC 1.3.2 and 2.4.3: the reading order is the order on screen)."""
    panels = page.evaluate(PANELS)
    tops = [top for _name, top in panels]
    assert tops == sorted(tops) and len(set(tops)) == len(tops), panels
    return [name for name, _top in panels]


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("width", [320, 1366])
def test_orientation_boxes_come_before_review_work(
    page, component_origin, width, scheme
):
    """Getting started, then Next steps, come before Review work (#2994), in
    the DOM and on screen, and stay there after Review work's cards update
    in place (ui-v1.js, [data-live-items]) with no reload; the headings never
    skip a level."""
    page.emulate_media(color_scheme=scheme)
    page.set_viewport_size({"width": width, "height": 900})
    page.clock.install(time=NOW)
    page.goto(component_origin + REVIEW_HOME_PATH)
    page.mouse.move(1, 1)
    # Marked so a reload would show, as test_review_live checks.
    page.evaluate(MARK)
    assert panel_order(page) == ORDER
    levels = page.evaluate(LEVELS)
    assert levels[0] == 1, levels
    steps = [after - before for before, after in zip(levels, levels[1:], strict=False)]
    assert max(steps) <= 1, levels
    # Someone else accepts one census change: a minute on, the To review
    # card counts one fewer, redrawn in place, and no panel moves.
    checks = answer_checks(page, component_origin, "/admin/", REVIEW_HOME_LATER)
    census = page.locator('[data-review-work] [data-review-stream="census"]')
    card = census.locator("[data-link-card]").filter(has_text="To review")
    has_text(card.locator(".link-card-count"), "1,234")
    page.clock.fast_forward(TICK)
    has_text(card.locator(".link-card-count"), "1,233")
    assert len(checks) == 1
    assert page.evaluate(MARKED) == "kept"
    assert panel_order(page) == ORDER
