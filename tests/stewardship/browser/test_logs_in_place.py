"""System logs' cross-links filter in place (#519 PR 3).

The related-entries, same-actor and same-campaign icons (#1065) each send
their filter in a POST body, as before. The page is served at the address its forms post
to (log_components.LIVE), so the answer is this same page, and a route
answers each POST with the fixture page the filter leads to. Each test sets
a mark outside every region, which only a full page load could lose.
"""

from uuid import UUID

import pytest

from .log_components import LIVE
from .test_in_place import MARK, MARKED, VIEWPORT, count_requests, scroll_below
from .test_system_logs import TABLE_TOP, posted
from .waits import eventually, has_count, has_text, painted, same_place, visible

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)

AUDIT = UUID(int=300)
# Whether the focused element is inside the viewport.
ON_SCREEN = """() => {
    const box = document.activeElement.getBoundingClientRect();
    return box.top >= 0 && box.bottom <= window.innerHeight;
}"""
# How far below the viewport's top the element with an id sits.
TOP = "(id) => document.getElementById(id).getBoundingClientRect().top"
PARAGRAPH = "(selector) => document.querySelector(selector).getBoundingClientRect().top"
# Low enough that the filtered page, with one entry, can still scroll as far
# as it takes to keep the button in its place.
LOW = {"width": 1280, "height": 400}
# What each filtered answer's navigator says, read after the message.
COUNT = "Showing 1–1 of 1"
DEBUG = UUID(int=100)
# The filter form's visible fields as the page draws them: each field's
# value, or whether a checkbox is ticked, and whether "Filter by identifier"
# is open.
FILTERS = """(root) => {
    const form = root.getElementById("table-filters");
    const fields = {};
    [...form.elements].forEach((field) => {
        if (!field.name || field.type === "hidden" || field.type === "submit") return;
        fields[field.name] = field.type === "checkbox" ? field.checked : field.value;
    });
    fields.identifiers = form.querySelector("#log-identifier-filters").open;
    return fields;
}"""


def answer_with(page, origin, fixture):
    """Answer every POST to the page's own address with ``fixture``."""
    page.route(
        "**" + LIVE,
        lambda route: (
            route.fulfill(response=route.fetch(url=origin + fixture, method="GET"))
            if route.request.method == "POST"
            else route.continue_()
        ),
    )


def fixture_filters(page, origin, fixture):
    """The filter form's fields as ``fixture`` draws them, read from a
    parsed copy of that page."""
    return page.evaluate(
        f"""async (url) => {{
        const text = await (await fetch(url)).text();
        return ({FILTERS})(new DOMParser().parseFromString(text, "text/html"));
    }}""",
        origin + fixture,
    )


def stays_in_place(page, id, before):
    """Assert that the button ``id`` is still ``before`` px below the
    viewport's top, now and once the browser could have scrolled by itself:
    WebKit's scroll anchoring did about 50 ms after the swap (#4291)."""
    assert same_place(page.evaluate(TOP, id), before, tolerance=2)
    page.wait_for_timeout(300)
    painted(page)
    assert same_place(page.evaluate(TOP, id), before, tolerance=2)


@pytest.mark.parametrize(
    "name, fixture, sent, message, address",
    [
        (
            "related",
            "/logs-related",
            {"correlation": [str(UUID(int=302))]},
            "Related entries shown.",
            "",
        ),
        (
            "campaign",
            "/logs-campaign",
            {"applied": ["yes"], "audit": ["yes"], "campaign": [str(UUID(int=303))]},
            "Audit records for the same campaign shown.",
            "?applied=yes&audit=yes",
        ),
    ],
)
def test_cross_link_filters_in_place(
    page, component_origin, name, fixture, sent, message, address
):
    """A cross-link sends its filter once in a POST body and swaps the list
    in place: no reload, the address showing only the filters a link may
    carry (#536, never the identifier), focus on the same entry's button in
    the filtered list, the message and the new count announced. The filter
    form then shows the filters applied, "Filter by identifier" opened, so
    the next Apply keeps them. That opens above the list, yet the button
    stays under the pointer (UI-R-011, #4291)."""
    page.set_viewport_size(LOW)
    page.goto(component_origin + LIVE)
    page.evaluate(MARK)
    button = f"#log-audit-{AUDIT}-{name}"
    scroll_below(page, button)
    before = page.evaluate(TOP, button[1:])
    answer_with(page, component_origin, fixture)
    posts = count_requests(page, "POST", LIVE)
    with page.expect_request(lambda request: request.method == "POST") as request:
        page.locator(button).click()
    assert posted(request.value) == sent
    visible(page.locator("#table").get_by_text(COUNT).first)
    assert page.evaluate(MARKED) == "kept"
    stays_in_place(page, button[1:], before)
    assert page.evaluate(ON_SCREEN)
    assert page.evaluate("document.activeElement.id") == button[1:]
    has_text(page.get_by_role("status").filter(has_text=message), f"{message} {COUNT}")
    assert page.url == component_origin + LIVE + address
    assert len(posts) == 1
    filters = page.evaluate(f"() => ({FILTERS})(document)")
    assert filters == fixture_filters(page, component_origin, fixture)
    assert filters["identifiers"] is True
    apply = page.get_by_role("button", name="Apply filters")
    assert apply.is_enabled()
    # The next Apply sends the filter the cross-link applied. Wait for its
    # answer too: the route fetches the fixture and fulfils the POST, and a
    # fulfil still in flight when the context closes fails a later test's
    # setup or teardown with "Fetch response has been disposed".
    with page.expect_response(
        lambda response: response.request.method == "POST"
    ) as answer:
        apply.click()
    fields = posted(answer.value.request)
    for key, value in sent.items():
        assert fields[key] == value


def test_a_cross_link_holds_its_place_when_entries_above_it_go(page, component_origin):
    """Three entries above the pressed button are filtered away, more than
    "Filter by identifier" adds, so the page scrolls up and the button stays
    under the pointer, focused (UI-R-011, #4291)."""
    page.set_viewport_size(LOW)
    page.goto(component_origin + LIVE)
    page.evaluate(MARK)
    button = f"log-audit-{UUID(int=310)}-actor"
    offset = scroll_below(page, f"#{button}")
    before = page.evaluate(TOP, button)
    answer_with(page, component_origin, "/logs-login-actor")
    page.locator(f"#{button}").click()
    visible(page.locator("#table").get_by_text(COUNT).first)
    assert page.evaluate(MARKED) == "kept"
    stays_in_place(page, button, before)
    assert 0 < page.evaluate("window.scrollY") < offset
    assert page.evaluate("document.activeElement.id") == button
    assert page.evaluate(ON_SCREEN)


@pytest.mark.parametrize("below", [0, 10])
def test_a_cross_link_holds_its_place_under_a_kept_paragraph(
    page, component_origin, below
):
    """The paragraph between "Filter by identifier" and the list, which no
    answer redraws, is the first thing in the window, so the browser's scroll
    anchoring can hold on to it: it moves by all that opens above it. The
    browser adds no second scroll to the page's own (UI-R-011, #4291)."""
    page.set_viewport_size(LOW)
    page.goto(component_origin + LIVE)
    page.evaluate(MARK)
    kept = ".log-filter-panel + p.help"
    offset = scroll_below(page, kept, above=below)
    painted(page)
    button = f"log-debug-{DEBUG}-related"
    before = page.evaluate(TOP, button)
    top = page.evaluate(PARAGRAPH, kept)
    assert -1 <= top <= below + 1 and before < LOW["height"] - 40
    answer_with(page, component_origin, "/logs-first")
    page.locator(f"#{button}").click()
    visible(page.locator("#table").get_by_text(COUNT).first)
    assert page.evaluate(MARKED) == "kept"
    stays_in_place(page, button, before)
    assert page.evaluate("window.scrollY") > offset
    assert page.evaluate("document.activeElement.id") == button


def test_cross_link_without_its_entry_focuses_the_list(page, component_origin):
    """When the filtered list no longer shows the entry the cross-link was
    chosen from, focus goes to the list itself, still without a reload."""
    page.set_viewport_size(VIEWPORT)
    page.goto(component_origin + LIVE)
    page.evaluate(MARK)
    scroll_below(page, f"#log-debug-{DEBUG}-actor")
    answer_with(page, component_origin, "/logs-actor")
    page.locator(f"#log-debug-{DEBUG}-actor").click()
    message = "Entries by the same actor shown."
    has_text(page.get_by_role("status").filter(has_text=message), f"{message} {COUNT}")
    assert page.evaluate(MARKED) == "kept"
    assert page.evaluate("document.activeElement.id") == "table"
    assert page.get_by_label("Actor identifier").input_value() == str(UUID(int=900))


def test_sorting_keeps_unapplied_filters(page, component_origin):
    """Only a cross-link rewrites the visible filters: a sort keeps what the
    reader has typed but not applied."""
    page.goto(component_origin + LIVE)
    page.get_by_label("Event or action type").fill("task_failed")
    answer_with(page, component_origin, "/logs-live-oldest")
    page.get_by_role("button", name="sort ascending").click()
    visible(page.locator("#table th[data-sort-column='time'][aria-sort=ascending]"))
    assert page.get_by_label("Event or action type").input_value() == "task_failed"


def test_cross_link_without_an_answer_falls_back_to_the_ordinary_post(
    page, component_origin
):
    """A cross-link only reads, so when its fetch gets no answer at all it is
    submitted the ordinary way (a full load of the filtered page), as a
    table's POST is; a save would never be sent again."""
    page.goto(component_origin + LIVE)
    page.evaluate(MARK)
    sent = []

    def answer(route):
        """Drop the in-place fetch; answer the ordinary submission."""
        if route.request.method != "POST":
            route.continue_()
            return
        sent.append(route.request.post_data)
        if len(sent) == 1:
            route.abort()
        else:
            response = route.fetch(url=component_origin + "/logs-related", method="GET")
            route.fulfill(response=response)

    page.route("**" + LIVE, answer)
    # The fallback is a full navigation to the same address, so wait for it
    # rather than polling the page while the old document is torn down: an
    # evaluate that lands mid-teardown raises instead of answering (#2464).
    with page.expect_navigation():
        page.locator(f"#log-audit-{AUDIT}-related").click()
    # The ordinary load replaced the page, mark and all.
    assert page.evaluate(MARKED) is None
    visible(page.locator("#table").get_by_text(COUNT).first)
    assert len(sent) == 2 and sent[0] == sent[1]


def test_the_address_follows_applied_filters_without_identifiers(
    page, component_origin
):
    """After an in-place Apply the address bar shows the page's own link
    (#536): the Ministry, never the search text or the correlation
    identifier, so a bookmark or reload keeps what a link may carry. No
    reload happens."""
    page.goto(component_origin + LIVE)
    page.evaluate(MARK)
    answer_with(page, component_origin, "/logs-searched")
    page.locator("#log-text").fill("lag")
    with page.expect_request(lambda request: request.method == "POST") as request:
        page.get_by_role("button", name="Apply filters").click()
    assert posted(request.value)["text"] == ["lag"]
    link = page.get_by_role("link", name="Link to these filters")
    visible(
        page.locator("#log-link").get_by_text("search and identifier filters are left")
    )
    assert page.evaluate(MARKED) == "kept"
    expected = "?applied=yes&info=yes&warning=yes&error=yes&audit=yes&ministry=42"
    eventually(page, "() => window.location.search", expected)
    assert link.get_attribute("href") == LIVE + expected
    assert str(UUID(int=302)) not in page.url and "lag" not in page.url


@pytest.mark.parametrize(("zone", "shown"), [("Asia/Tokyo", False), ("UTC", True)])
def test_a_followed_links_other_zone_is_noted(
    browser_engine, component_origin, zone, shown
):
    """A link's days are in the zone it was made in (#536): the page says so
    only when that is not this browser's zone."""
    context = browser_engine.new_context(timezone_id=zone)
    try:
        page = context.new_page()
        page.goto(component_origin + "/logs-linked-tokyo")
        note = page.locator("[data-link-zone]")
        assert note.count() == 1
        if shown:
            visible(note.get_by_text("days in Asia/Tokyo", exact=False))
        else:
            assert note.is_hidden()
    finally:
        context.close()


# The upper navigator, and where it and the Time heading sit in the
# viewport.
UPPER = "#table > .table-nav:first-child"
PLACES = f"""() => [
    document.querySelector("{UPPER}").getBoundingClientRect().top,
    document.querySelector("#table thead").getBoundingClientRect().top,
]"""


@pytest.mark.parametrize("width", [320, 1366])
def test_the_paging_limit_notice_comes_below_the_navigator(
    page, component_origin, width
):
    """Next onto the last page paging reaches adds the paging limit's notice
    (#3134) below the upper navigator, never above it, so Next stays under
    the pointer (UI-R-011); the table below makes room for it."""
    page.set_viewport_size({"width": width, "height": 800})
    page.goto(component_origin + "/logs-live-long")
    page.evaluate(MARK)
    answer_with(page, component_origin, "/logs-live-depth")
    scroll_below(page, UPPER)
    before = page.evaluate(PLACES)
    page.locator(f"{UPPER} [data-table-next]").click()
    visible(page.locator("#table [data-depth-limited]"))
    after = page.evaluate(PLACES)
    assert page.evaluate(MARKED) == "kept"
    assert after[0] == pytest.approx(before[0], abs=0.5)
    assert after[1] > before[1] + 20


@pytest.mark.parametrize("width", [320, 1366])
def test_the_other_zone_notice_leaves_without_moving_the_table(
    page, component_origin, width
):
    """A followed link's other-zone notice goes with any in-place answer,
    here a new Rows per page (#3134). It sits below the upper navigator, and
    its slot keeps its room until the page loads again, so neither the
    navigator nor the sort heading below it moves (UI-R-011)."""
    page.set_viewport_size({"width": width, "height": 800})
    page.goto(component_origin + "/logs-linked-tokyo")
    note = page.locator("#table [data-link-zone]")
    visible(note)
    page.evaluate(MARK)
    answer_with(page, component_origin, LIVE)
    scroll_below(page, UPPER)
    before = page.evaluate(PLACES)
    page.locator(f"{UPPER} select[data-page-size]").select_option("50")
    has_count(note, 0)
    after = page.evaluate(PLACES)
    assert page.evaluate(MARKED) == "kept"
    assert after == pytest.approx(before, abs=0.5)


# Where each filter control sits, so a choice that moved anything shows.
BOXES = """() => [...document.getElementById("table-filters").querySelectorAll(
    "input:not([type=hidden]), select, button"
)].map((node) => {
    const box = node.getBoundingClientRect();
    return [node.name || node.textContent.trim(), box.x, box.y, box.width, box.height];
})"""


def test_sign_in_activity_applies_in_place(page, component_origin):
    """Choosing Sign-in activity (#953) moves nothing: the five level boxes
    stay in place, greyed and unsent, and Apply waits, saying why, while
    Audit record is unticked. Apply then sends the choice in the POST body
    and lists the sign-in entries in place: no reload, the choice kept, and
    the address carrying it so a bookmark keeps it. Same actor on one of
    them then keeps the choice. The hint's line is reserved, so the table
    never moves as it comes and goes."""
    page.set_viewport_size(VIEWPORT)
    page.goto(component_origin + LIVE)
    page.evaluate(MARK)
    levels = ("debug", "info", "warning", "error", "critical")

    def box(level):
        """The filter form's checkbox for one level."""
        return page.locator(f"#table-filters input[name={level}]")

    activity = page.get_by_label("Activity", exact=True)
    audit = page.get_by_label("Audit record", exact=True)
    apply = page.get_by_role("button", name="Apply filters")
    hint = page.locator("#log-filter-hint")
    before = page.evaluate(BOXES)
    top = page.evaluate(TABLE_TOP)
    activity.select_option("sign_in")
    assert page.evaluate(BOXES) == before
    for level in levels:
        assert box(level).is_disabled(), level
    assert audit.is_enabled() and apply.is_enabled() and hint.text_content() == ""
    # Audit record unticked: Apply waits, its hint saying to tick it.
    audit.uncheck()
    assert apply.is_disabled()
    assert hint.text_content() == (
        "This activity is made of audit records only; tick Audit record."
    )
    # The hint's line was reserved, so the table did not move (#953).
    assert page.evaluate(TABLE_TOP) == top
    # All activity gives the levels back, ticks kept; a level then counts.
    activity.select_option("")
    for level in levels:
        assert box(level).is_enabled(), level
    assert apply.is_enabled() and hint.text_content() == ""
    activity.select_option("sign_in")
    assert apply.is_disabled()
    audit.check()
    assert apply.is_enabled() and hint.text_content() == ""
    assert page.evaluate(BOXES) == before and page.evaluate(TABLE_TOP) == top
    answer_with(page, component_origin, "/logs-sign-in")
    with page.expect_request(lambda request: request.method == "POST") as request:
        apply.click()
    sent = posted(request.value)
    assert sent["activity"] == ["sign_in"] and sent["audit"] == ["yes"]
    # The disabled level boxes are not sent; the server ignores levels then.
    assert not set(levels) & set(sent)
    visible(page.locator("#table").get_by_text(COUNT).first)
    assert page.evaluate(MARKED) == "kept"
    assert page.locator("#table tbody").get_by_text("admin_login").count() == 1
    assert page.get_by_label("Activity", exact=True).input_value() == "sign_in"
    eventually(
        page,
        "() => window.location.search",
        "?activity=sign_in&applied=yes&audit=yes",
    )
    # Same actor on a sign-in entry sends the actor with the choice, so it
    # lists that person's sign-in activity, still in place.
    with page.expect_request(lambda request: request.method == "POST") as request:
        page.locator(f"#log-audit-{UUID(int=310)}-actor").click()
    assert posted(request.value) == {
        "actor": [str(UUID(int=311))],
        "activity": ["sign_in"],
    }
    # The status may still hold the Apply's count when this one is added,
    # so the message is looked for within it.
    from playwright.sync_api import expect

    message = "Entries by the same actor shown."
    expect(page.get_by_role("status").filter(has_text=message)).to_contain_text(
        f"{message} {COUNT}"
    )
    assert page.evaluate(MARKED) == "kept"
    assert page.get_by_label("Activity", exact=True).input_value() == "sign_in"


def test_a_cross_link_clearing_the_activity_gives_the_levels_back(
    page, component_origin
):
    """Show related entries sends no Activity (#953), so its answer shows
    All activity; the level boxes the Sign-in choice had greyed out come
    back, ticked as the answer draws them, and the next Apply sends them."""
    page.set_viewport_size(VIEWPORT)
    page.goto(component_origin + LIVE)
    page.get_by_label("Activity", exact=True).select_option("sign_in")
    levels = page.locator("#table-filters .log-level-choices input:disabled")
    assert levels.count() == 5
    answer_with(page, component_origin, "/logs-related")
    page.locator(f"#log-audit-{AUDIT}-related").click()
    visible(page.locator("#table").get_by_text(COUNT).first)
    eventually(page, "() => document.getElementById('log-activity').value", "")
    assert levels.count() == 0
    filters = page.evaluate(f"() => ({FILTERS})(document)")
    assert filters == fixture_filters(page, component_origin, "/logs-related")
    apply = page.get_by_role("button", name="Apply filters")
    with page.expect_response(
        lambda response: response.request.method == "POST"
    ) as answer:
        apply.click()
    sent = posted(answer.value.request)
    # The answer's default kinds, levels included, and no activity.
    for kind in ("info", "warning", "error", "audit"):
        assert sent[kind] == ["yes"], kind
    assert sent.get("activity", [""]) == [""]


def test_activity_groups_grey_the_levels_only_when_audit_only(page, component_origin):
    """Configuration changes, Reports and downloads, Security events and
    Family portal activity are audit records only (#953), so, like Sign-in
    activity, each greys the five level boxes and Apply waits for Audit
    record. Family mail and ParishSoft refreshes hold operational entries
    too, so the levels stay enabled and Apply needs no audit tick. Switching
    groups moves nothing. Apply then sends the group with the ticked levels
    and lists its entries in place, the address carrying the choice."""
    page.set_viewport_size(VIEWPORT)
    page.goto(component_origin + LIVE)
    page.evaluate(MARK)
    levels = ("debug", "info", "warning", "error", "critical")

    def enabled():
        """Whether each level box is enabled, in the filter row's order."""
        return [
            page.locator(f"#table-filters input[name={level}]").is_enabled()
            for level in levels
        ]

    activity = page.get_by_label("Activity", exact=True)
    audit = page.get_by_label("Audit record", exact=True)
    apply = page.get_by_role("button", name="Apply filters")
    hint = page.locator("#log-filter-hint")
    before = page.evaluate(BOXES)
    top = page.evaluate(TABLE_TOP)
    activity.select_option("configuration")
    assert enabled() == [False] * 5
    audit.uncheck()
    assert apply.is_disabled()
    assert hint.text_content() == (
        "This activity is made of audit records only; tick Audit record."
    )
    # The later groups are audit records only too.
    for group in ("downloads", "security", "family_portal"):
        activity.select_option(group)
        assert enabled() == [False] * 5, group
        assert apply.is_disabled(), group
    for group in ("family_mail", "parishsoft"):
        activity.select_option(group)
        assert enabled() == [True] * 5, group
        # The ticked levels count, so Apply needs no audit tick.
        assert apply.is_enabled() and hint.text_content() == "", group
    assert page.evaluate(BOXES) == before and page.evaluate(TABLE_TOP) == top
    answer_with(page, component_origin, "/logs-parishsoft")
    with page.expect_request(lambda request: request.method == "POST") as request:
        apply.click()
    sent = posted(request.value)
    assert sent["activity"] == ["parishsoft"] and "audit" not in sent
    assert {"info", "warning", "error"} <= set(sent)
    visible(page.locator("#table").get_by_text(COUNT).first)
    assert page.evaluate(MARKED) == "kept"
    assert activity.input_value() == "parishsoft"
    assert enabled() == [True] * 5
    eventually(
        page,
        "() => window.location.search",
        "?activity=parishsoft&applied=yes&info=yes&warning=yes&error=yes",
    )


def test_refused_input_greys_audit_record_and_waits_for_a_level(page, component_origin):
    """Refused input is operational entries only (#2114): while it is
    chosen Audit record is greyed and unsent, the levels stay enabled, and
    Apply waits until a level is ticked. Choosing it moves nothing."""
    page.set_viewport_size(VIEWPORT)
    page.goto(component_origin + LIVE)
    levels = ("debug", "info", "warning", "error", "critical")
    activity = page.get_by_label("Activity", exact=True)
    audit = page.get_by_label("Audit record", exact=True)
    apply = page.get_by_role("button", name="Apply filters")
    before = page.evaluate(BOXES)
    top = page.evaluate(TABLE_TOP)
    activity.select_option("refused_input")
    assert audit.is_disabled()
    for level in levels:
        assert page.locator(f"#table-filters input[name={level}]").is_enabled()
    for level in levels:
        page.locator(f"#table-filters input[name={level}]").uncheck()
    # Audit record is still ticked, but greyed and unsent, so it counts for
    # nothing.
    assert audit.is_checked() and apply.is_disabled()
    page.locator("#table-filters input[name=info]").check()
    assert apply.is_enabled()
    assert page.evaluate(BOXES) == before and page.evaluate(TABLE_TOP) == top
    activity.select_option("")
    assert audit.is_enabled()
