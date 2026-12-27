"""The page-wide notices and the account at the sidebar's foot (#2663).

Step A1 of #2420 makes the Admin pages' standing banners and status the
family's compact notices, at the top of the shell's page column above the
page's own heading, and shows the signed-in person's name and role at the
sidebar's foot. On a page with every notice showing (``notice_components``):
each fits at 1366 and 320 px, light and dark, with no sideways scrolling
and no axe violation; each keeps its landmark and its name, and its icon
beside its text; and the account fits the sidebar, even with a long name.
That a failed poll moves nothing is test_header_status_unavailable.py's,
and that Acknowledge acts in place test_acknowledge_in_place.py's.
"""

import pytest

from .notice_components import (
    LONG_NAME,
    LONG_PATH,
    PATH,
    STAFF_PATH,
    STILL_NAME,
    STILL_PATH,
    STILL_QUERY,
)
from .test_components import axe_violations
from .waits import eventually, visible

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)

# Each standing banner's landmark name, in page order.
LANDMARKS = [
    "Testing mode",
    "Debug logging is on in Production",
    "Restore review",
    # In Testing, the pause holds Testing email (#531).
    "Testing email is paused.",
    "Family portal closed",
    "Production preparation",
    "An integration key change is in progress",
    "Critical problems in the past 24 hours",
]
# Each notice's icon and its text: where they sit, and whether the text
# column starts after the icon on the icon's own line.
PLACES = """() => [...document.querySelectorAll('.page-notices .notice')]
  .filter((notice) => notice.checkVisibility())
  .map((notice) => {
    const icon = notice.querySelector(':scope > .icon').getBoundingClientRect();
    const body = notice.querySelector(':scope > .notice-body').getBoundingClientRect();
    const box = notice.getBoundingClientRect();
    return {
      text: notice.textContent.trim().slice(0, 30),
      beside: icon.right <= body.left
        && icon.top < body.bottom && body.top < icon.bottom,
      inside: box.left >= 0 && box.right <= document.documentElement.clientWidth,
      // Every link, button and paragraph ends within the notice itself.
      within: [...notice.querySelectorAll('*')]
        .filter((el) => el.checkVisibility())
        .every((el) => el.getBoundingClientRect().right <= box.right + 0.5),
    };
  })"""


def open_page(page, origin, path, *, width, scheme="light"):
    """Open ``path`` at ``width``; its errors and refused requests are
    collected on the returned list."""
    problems = []
    page.on(
        "console",
        lambda m: (
            m.type == "error"
            and not m.text.startswith("Failed to load resource")
            and problems.append(m.text)
        ),
    )
    page.on("pageerror", lambda error: problems.append(str(error)))
    page.on(
        "response",
        lambda r: r.status >= 400 and problems.append(f"{r.status} {r.url}"),
    )
    page.emulate_media(color_scheme=scheme, reduced_motion="reduce")
    page.set_viewport_size({"width": width, "height": 900})
    page.goto(origin + path)
    visible(page.locator("main h1"))
    return problems


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("width", [1366, 320])
def test_every_notice_fits_and_is_accessible(
    page, component_origin, axe_source, width, scheme
):
    """Every notice above the page's heading, each banner a named landmark,
    each icon beside its text, nothing past the window's edge, and no axe
    violation in either scheme."""
    problems = open_page(page, component_origin, PATH, width=width, scheme=scheme)
    assert page.evaluate(
        "document.documentElement.scrollWidth <= document.documentElement.clientWidth"
    )
    notices = page.locator(".page-notices")
    header = page.locator("main .page-header").bounding_box()
    assert notices.bounding_box()["y"] + notices.bounding_box()["height"] <= header["y"]
    names = [
        aside.get_attribute("aria-label")
        or page.locator("#" + aside.get_attribute("aria-labelledby")).inner_text()
        for aside in notices.locator("aside").all()
    ]
    assert names == LANDMARKS
    for name in LANDMARKS:
        visible(page.get_by_role("complementary", name=name))
    # The critical-problems notice, the recorded two-action exception
    # (#2678): both buttons and the help line; no problem here links a tile
    # of its own, so the general System health link stays.
    critical = page.get_by_role("complementary", name=LANDMARKS[-1])
    assert [
        text.strip() for text in critical.get_by_role("button").all_inner_texts()
    ] == ["View these events in System logs", "Acknowledge"]
    visible(critical.locator(".help"))
    visible(
        critical.get_by_role(
            "link", name="See what needs attention now in System health"
        )
    )
    # The delivery warning keeps its live region.
    region = notices.locator("[role=status]")
    assert region.get_attribute("aria-live") == "polite"
    visible(region.locator("[data-delivery-warning]"))
    # The two delivery links share a top (no stray margin on the second).
    tops = page.evaluate(
        "() => [...document.querySelectorAll('[data-delivery-warning] a')]"
        ".filter((a) => a.checkVisibility()).map((a) => a.getBoundingClientRect())"
    )
    assert len(tops) == 2
    if width > 600:
        assert tops[0]["top"] == pytest.approx(tops[1]["top"], abs=0.5)
    places = page.evaluate(PLACES)
    assert len(places) == 9
    assert [
        place
        for place in places
        if not (place["beside"] and place["inside"] and place["within"])
    ] == []
    assert axe_violations(page, axe_source) == []
    assert problems == []


@pytest.mark.parametrize("width", [1366, 320])
def test_staff_see_their_notices(page, component_origin, axe_source, width):
    """Staff get the Testing indicator and a closed Family portal with no
    link to the switch, and no count but their own."""
    problems = open_page(page, component_origin, STAFF_PATH, width=width)
    notices = page.locator(".page-notices")
    visible(page.get_by_role("complementary", name="Testing mode"))
    assert "redirected" not in notices.inner_text()
    closed = page.get_by_role("complementary", name="Family portal closed")
    visible(closed)
    assert closed.get_by_role("link").count() == 0
    assert notices.locator("[data-presence-indicator], [role=status]").count() == 0
    assert page.evaluate(
        "document.documentElement.scrollWidth <= document.documentElement.clientWidth"
    )
    assert axe_violations(page, axe_source) == []
    assert problems == []


@pytest.mark.parametrize("width", [1366, 320])
def test_the_account_sits_at_the_sidebars_foot(page, component_origin, width):
    """The person's name and role under Appearance, with Sign out on its own
    row below them, inside the sidebar; a long name wraps there."""
    open_page(page, component_origin, LONG_PATH, width=width)
    if width < 960:
        page.get_by_role("button", name="Menu").click()
        visible(page.locator("#sidebar"))
    sidebar = page.locator("#sidebar").bounding_box()
    account = page.locator("#sidebar .account")
    name = account.locator(".account-name")
    assert name.inner_text() == LONG_NAME
    assert account.locator(".account-role").inner_text() == "Administrator"
    name_box = name.bounding_box()
    signout = account.get_by_role("button", name="Sign out").bounding_box()
    switch = page.locator("#sidebar .appearance").bounding_box()
    assert switch["y"] + switch["height"] <= account.bounding_box()["y"]
    assert signout["y"] >= name_box["y"] + name_box["height"]
    for box in (name_box, signout, account.bounding_box()):
        assert sidebar["x"] <= box["x"] and box["x"] + box["width"] <= (
            sidebar["x"] + sidebar["width"] + 0.5
        )
    assert page.evaluate(
        "document.documentElement.scrollWidth <= document.documentElement.clientWidth"
    )


# The words the page's live regions hold now.
SAID = """() => [...document.querySelectorAll('[role=status]')]
  .map((region) => region.textContent.trim())
  .filter((text) => /signed in/.test(text))"""


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("width", [1280, 390, 320])
def test_a_second_choice_of_account_is_told_whose_session_it_is(
    page, component_origin, axe_source, width, scheme
):
    """#4024: the first notice names the person in view at every width and
    offers Sign out; a live region says it, it moves nothing when the script
    runs, and a reload doesn't show it again."""
    address = STILL_PATH + STILL_QUERY
    heading = page.locator("main h1")
    # Where the heading stands before the script has run.
    page.route("**/ui-v1.js", lambda route: route.abort())
    open_page(page, component_origin, address, width=width, scheme=scheme)
    eventually(page, "document.fonts.status", "loaded")
    before = heading.bounding_box()
    assert page.evaluate("location.search") == STILL_QUERY
    page.unroute("**/ui-v1.js")

    problems = open_page(page, component_origin, address, width=width, scheme=scheme)
    name = f"You are still signed in as {STILL_NAME}"
    words = f"{name} To use another account, sign out first."
    eventually(page, SAID, [words])
    eventually(page, "location.pathname + location.search", STILL_PATH)
    eventually(page, "document.fonts.status", "loaded")
    assert heading.bounding_box() == before
    notice = page.get_by_role("complementary", name=name)
    visible(notice)
    assert page.locator(".page-notices > *").first.get_attribute(
        "aria-labelledby"
    ) == notice.get_attribute("aria-labelledby")
    box = notice.bounding_box()
    assert box["y"] >= 0 and box["y"] + box["height"] <= before["y"]
    button = notice.get_by_role("button", name="Sign out")
    visible(button)
    assert button.bounding_box()["height"] >= 24
    assert [p for p in page.evaluate(PLACES) if not (p["beside"] and p["within"])] == []
    assert page.evaluate(
        "document.documentElement.scrollWidth <= document.documentElement.clientWidth"
    )
    assert axe_violations(page, axe_source) == []
    assert problems == []
    page.reload()
    visible(heading)
    assert page.locator("[data-still-signed-in]").count() == 0
