"""Real mobile Ministry controls and final-only payloads in all browser engines."""

from copy import deepcopy

import pytest

from parishkit.stewardship.responses.member_names import told_apart

from ..test_member_names import CASES
from .test_family_response import (
    CHANGED,
    expect,
    form_payload,
    household,
    prepare,
    review,
    review_answer,
    show,
)

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)


def ministry_form(*, census=True):
    """Match the scoped HTTP contract without external parish or provider data."""
    form = form_payload()
    form["modules"] = ["census", "ministry"] if census else ["ministry"]
    form["ministries"] = {
        "options": [{"id": 4, "name": "Choir"}, {"id": 9, "name": "Food pantry"}],
        "members": {"3": {"current": [4], "join": [], "leave": []}},
        "proposed_members": {},
    }
    if not census:
        form["household"] = None
        form["family"] = {"mailingName": "Sample Family"}
        form["members"][0].update(fields=[], display_name="Alex Example")
        form["new_member_fields"] = []
        form["max_proposed_members"] = 0
    return form


def begin(page, origin, form, submit):
    """Override only the complete authorized form, preserving actual browser JS."""
    prepare(page, origin, form=form, submit=submit)


SERVE = (
    "Because of physical limitations, Alex cannot participate in any ministries "
    "at this time."
)


@pytest.mark.parametrize(
    ("census", "service"), [(True, True), (False, True), (True, False)]
)
def test_the_ministry_choices_open_under_their_heading(
    page, component_origin, census, service
):
    """The "cannot participate" box opens the card, and the choices follow it.

    The leader-contact notice that used to open the panel is gone
    (Administrator, 2026-12-10, on #2998). The "cannot participate" box is in
    the Ministry card, after its heading and before its question (#3459).
    Behind the card's Change details, the panel's heading comes first, then
    the first Ministry row, once per Member page, at 320px with no horizontal
    overflow.
    """
    page.set_viewport_size({"width": 320, "height": 900})
    form = ministry_form(census=census)
    if service:
        form["service"] = {
            "talent_options": [],
            "members": {"3": {"cannot_serve": False}},
            "proposed_members": {},
        }
    begin(page, component_origin, form, None)
    heading = page.get_by_role("heading", name="Ministry choices", include_hidden=True)
    show(page, heading)
    expect(heading).to_be_visible()
    expect(page.locator(".ministry-panel .notice")).to_have_count(0)
    expect(page.get_by_text("leaders will see")).to_have_count(0)
    # Without census the form has only the person's whole name (#3090).
    serve = SERVE if census else SERVE.replace("Alex", "Alex Example")
    choir = page.get_by_role("group", name="Choir", include_hidden=True)
    card = page.locator("#member-3-ministry-card")
    order = [card.get_by_role("heading"), card.get_by_role("group"), heading, choir]
    if service:
        expect(page.get_by_label(serve)).to_have_count(1)
        order.insert(1, page.get_by_label(serve))
    tops = [item.bounding_box()["y"] for item in order]
    assert tops == sorted(tops) and len(set(tops)) == len(tops)
    # Reading order (screen readers) matches the visual order.
    handles = [item.element_handle() for item in order]
    assert page.evaluate(
        """items => items.every((item, i) => i === 0 ||
          (items[i - 1].compareDocumentPosition(item) &
           Node.DOCUMENT_POSITION_FOLLOWING))""",
        handles,
    )
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")


@pytest.mark.parametrize("census", [True, False])
def test_mobile_ministry_edit_review_and_definitive_submit(
    page, component_origin, axe_source, census
):
    """Search is on-demand, current roster cannot be joined, and no draft is sent."""
    page.set_viewport_size({"width": 320, "height": 900})
    submissions, errors = [], []
    page.on("pageerror", lambda error: errors.append(str(error)))

    def submit(route):
        """Record the final aggregate before acknowledging and clearing the tab."""
        submissions.append(route.request.post_data_json["answers"])
        route.fulfill(json={"accepted": True})

    begin(page, component_origin, ministry_form(census=census), submit)
    expect(
        show(page, page.get_by_text("Ministry participation", exact=True))
    ).to_be_visible()
    if not census:
        assert page.get_by_label("First name (required)").count() == 0
        assert page.get_by_role("group", name="Household").count() == 0
        assert page.get_by_role("button", name="Add a household member").count() == 0
        assert "Envelope number" not in page.locator("main").inner_text()
    assert page.get_by_label("Search ministries").count() == 0
    show(
        page,
        page.get_by_role("group", name="Choir", include_hidden=True).get_by_label(
            "Stop"
        ),
    ).check()
    show(page, page.get_by_text("Join more ministries", exact=True)).click()
    show(page, page.get_by_label("Search ministries")).fill("pantry")
    show(
        page,
        page.get_by_role(
            "checkbox", name="Food pantry", exact=True, include_hidden=True
        ),
    ).check()
    assert (
        page.get_by_role(
            "checkbox", name="Choir", exact=True, include_hidden=True
        ).count()
        == 0
    )
    page.evaluate(axe_source)
    assert (
        page.evaluate("""async () => (await axe.run(document, {
      runOnly: {type: 'tag', values: ['wcag2a','wcag2aa','wcag21aa','wcag22aa']}
    })).violations.map(v => v.id)""")
        == []
    )
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    review(page)
    expect(review_answer(page, "Stopping ministry")).to_have_text("Choir")
    expect(review_answer(page, "Joining ministry")).to_have_text("Food pantry")
    page.get_by_role("button", name="Back to edit").click()
    expect(
        page.get_by_role("group", name="Choir", include_hidden=True).get_by_label(
            "Stop"
        )
    ).to_be_checked()
    assert not submissions
    review(page)
    page.get_by_role("button", name="Submit to Sample Parish").click()
    expect(
        show(
            page,
            page.get_by_role(
                "heading", name="Thank you!", exact=True, include_hidden=True
            ),
        )
    ).to_be_visible()
    assert submissions[0]["ministries"] == {
        "members": {"3": {"join": [9], "leave": [4]}},
        "proposed_members": {},
    }
    if not census:
        assert submissions[0]["family"] == {}
        assert submissions[0]["members"] == {"3": {}}
    assert page.evaluate("localStorage.length + sessionStorage.length") == 0
    assert not errors


def test_a_refused_submit_shows_the_current_ministries(page, component_origin):
    """#3371: the page takes the current form's list and choices, and says why."""
    form = ministry_form(census=False)
    fresh = deepcopy(form)
    fresh["ministries"]["options"] = [{"id": 4, "name": "Choir"}]
    submissions = []

    def submit(route):
        """First Submit is refused with the current form; the next is accepted."""
        submissions.append(route.request.post_data_json["answers"])
        if len(submissions) == 1:
            route.fulfill(status=409, json={"error": "review_required", "form": fresh})
        else:
            route.fulfill(json={"accepted": True})

    begin(page, component_origin, form, submit)
    show(page, page.get_by_text("Join more ministries", exact=True)).click()
    show(
        page,
        page.get_by_role(
            "checkbox", name="Food pantry", exact=True, include_hidden=True
        ),
    ).check()
    review(page)
    page.get_by_role("button", name="Submit to Sample Parish").click()
    expect(page.locator("#family-flow-message")).to_have_text(CHANGED)
    assert "Food pantry" not in page.locator("main").inner_text()
    review(page)
    page.get_by_role("button", name="Submit to Sample Parish").click()
    expect(
        show(
            page,
            page.get_by_role(
                "heading", name="Thank you!", exact=True, include_hidden=True
            ),
        )
    ).to_be_visible()
    assert submissions[1]["ministries"]["members"]["3"] == {"join": [], "leave": []}


def test_terminal_choice_omits_all_in_step_ministry_edits(page, component_origin):
    """Terminal confirmation disables Ministry controls and excludes their payload."""
    submissions = []

    def submit(route):
        """Capture only the definitive aggregate sent by the actual component."""
        submissions.append(route.request.post_data_json["answers"])
        route.fulfill(json={"accepted": True})

    begin(page, component_origin, ministry_form(), submit)
    show(page, page.get_by_text("Join more ministries", exact=True)).click()
    show(
        page,
        page.get_by_role(
            "checkbox", name="Food pantry", exact=True, include_hidden=True
        ),
    ).check()
    household(page, "moved_household")
    assert page.get_by_text("Ministry participation", exact=True).count() == 0
    review(page)
    assert "Food pantry" not in page.locator("main").inner_text()
    page.get_by_role("button", name="Submit to Sample Parish").click()
    expect(
        show(page, page.get_by_role("heading", name="Thank you!", include_hidden=True))
    ).to_be_visible()
    assert submissions[0]["ministries"] == {"members": {}, "proposed_members": {}}


def test_proposed_member_can_select_ministry_without_source_identity(
    page, component_origin
):
    """New local household UUID and Ministry intent travel in the same final answer."""
    from .test_member_requests import fill_new

    submissions = []

    def submit(route):
        """Capture local identity without invoking any upstream Member creation."""
        submissions.append(route.request.post_data_json["answers"])
        route.fulfill(json={"accepted": True})

    begin(page, component_origin, ministry_form(), submit)
    identifier = fill_new(page)
    show(page, page.get_by_text("Join a ministry", exact=True).last).click()
    show(page, page.locator(f"#ministry-{identifier}-join-9")).check()
    review(page)
    page.get_by_role("button", name="Submit to Sample Parish").click()
    expect(
        show(page, page.get_by_role("heading", name="Thank you!", include_hidden=True))
    ).to_be_visible()
    assert submissions[0]["ministries"]["proposed_members"] == {
        identifier: {"join": [9]}
    }
    assert identifier in submissions[0]["proposed_members"]


# Where an element sits in the page (not the window), so a scroll that
# brings it into view does not count as movement.
PAGE_PLACE = """e => { const box = e.getBoundingClientRect();
  return [box.left + scrollX, box.top + scrollY]; }"""


@pytest.mark.parametrize("width", [320, 1366])
def test_stopping_is_amber_and_joins_are_a_bulleted_list(page, component_origin, width):
    """Stopping uses the attention colour; each joined ministry is its own line.

    Choosing Stop changes only colours: the Stop choice under the pointer and
    "Join more ministries" below it do not move (#736, #2668).
    """
    page.set_viewport_size({"width": width, "height": 900})
    form = ministry_form(census=False)
    form["ministries"]["options"].append({"id": 11, "name": "Greeters"})
    begin(page, component_origin, form, None)
    choir = page.get_by_role("group", name="Choir", include_hidden=True)
    stop = show(page, choir.get_by_label("Stop"))
    join = page.get_by_text("Join more ministries", exact=True)
    before = [stop.evaluate(PAGE_PLACE), join.evaluate(PAGE_PLACE)]
    stop.check()
    expect(choir).to_have_class("ministry-row stopping")
    after = [stop.evaluate(PAGE_PLACE), join.evaluate(PAGE_PLACE)]
    assert after == [pytest.approx(place, abs=0.5) for place in before]
    # The family's warning tint (#2648).
    amber = page.evaluate(
        "getComputedStyle(document.documentElement)"
        ".getPropertyValue('--warning-soft').trim()"
    )
    background = choir.evaluate("e => getComputedStyle(e).backgroundColor")
    probe = page.evaluate(
        "c => { const e = document.createElement('div'); e.style.background = c;"
        " document.body.append(e); const v = getComputedStyle(e).backgroundColor;"
        " e.remove(); return v; }",
        amber,
    )
    assert background == probe
    page.get_by_text("Join more ministries", exact=True).click()
    for name in ("Food pantry", "Greeters"):
        page.get_by_role("checkbox", name=name, exact=True).check()
    items = page.locator(".ministry-joining li")
    expect(items).to_have_text(["Food pantry", "Greeters"])


def test_join_disclosure_reads_the_same_on_a_touch_only_device(page, component_origin):
    """No "Tap" or "Click": "Join more ministries" on every device (#2668)."""
    page.add_init_script(
        """(() => {
          const real = window.matchMedia.bind(window);
          window.matchMedia = (query) => query === '(pointer: coarse)' ?
            {matches: true, media: query} : query === '(any-pointer: fine)' ?
            {matches: false, media: query} : real(query);
        })();"""
    )
    begin(page, component_origin, ministry_form(census=False), None)
    expect(
        show(page, page.get_by_text("Join more ministries", exact=True))
    ).to_be_visible()


def test_repaired_ministry_names_fit_a_phone_screen(page, component_origin):
    """#341: a capped 512-character name and a DUID fallback render cleanly."""
    page.set_viewport_size({"width": 320, "height": 900})
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    long_name = "Choir " + "x" * 505 + "…"
    form = ministry_form(census=False)
    form["ministries"]["options"] = [
        {"id": 4, "name": long_name},
        {"id": 9, "name": "Ministry 9"},
    ]
    begin(page, component_origin, form, None)
    expect(
        show(page, page.get_by_role("group", name=long_name, include_hidden=True))
    ).to_be_visible()
    show(page, page.get_by_text("Join more ministries", exact=True)).click()
    show(page, page.get_by_label("Search ministries")).fill("Ministry 9")
    expect(
        show(
            page,
            page.get_by_role(
                "checkbox", name="Ministry 9", exact=True, include_hidden=True
            ),
        )
    ).to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    assert not errors


def in_sight(heading):
    """Whether what a heading ends with is inside it, not taken by its ellipsis."""
    return heading.evaluate(
        """e => { const last = e.lastElementChild || e;
          const right = (node) => node.getBoundingClientRect().right;
          return last.scrollWidth <= last.clientWidth &&
            right(last) <= right(e) + 0.5; }"""
    )


def namesakes(form, last="Sample"):
    """Make ``form``'s Member a father and son with one name; what it calls them."""
    [father] = form["members"]
    son = deepcopy(father) | {"id": "5"}
    names = [f"Alex {last} (born 1960)", f"Alex {last} Jr. (born 1990)"]
    form["members"] = [father, son]
    form["ministries"]["members"]["5"] = {"current": [], "join": [], "leave": []}
    for person, name in zip(form["members"], names, strict=True):
        person["display_name"] = name
        if person["fields"]:
            person["told_apart"] = ["suffix", "birth_date"]
        for field in person["fields"]:
            known = {"last_name": last}
            if person is son:
                known |= {"suffix": "Jr.", "birth_date": "1990-03-04"}
            field["value"] = known.get(field["name"], field["value"])
    return names


@pytest.mark.parametrize("width", [320, 390])
@pytest.mark.parametrize("census", [True, False])
def test_namesakes_have_different_titles(page, component_origin, census, width):
    """A father and son with one long name are told apart in the page titles and
    on Review (#4180), also by eye on a phone. The census form follows what is
    typed over, on the one line that keeps the fields where they are (#2679)."""
    page.set_viewport_size({"width": width, "height": 900})
    form = ministry_form(census=census)
    names = namesakes(form, "Montgomery-Fitzgerald")
    begin(page, component_origin, form, None)
    headings = [page.locator(f'[data-page="member-{key}"] h1') for key in (3, 5)]
    for heading, name in zip(headings, names, strict=True):
        expect(heading).to_have_text(name)
        show(page, heading)
        assert in_sight(heading)
        if not census:
            assert heading.evaluate("e => e.scrollWidth <= e.clientWidth")
        expect(page.get_by_role("heading", level=1, name=name)).to_have_count(1)
    if census:
        height = headings[1].bounding_box()["height"]
        suffix = show(page, page.locator("#member-5-suffix"))
        for typed in ("", "III"):
            suffix.fill(typed)
            names[1] = " ".join(
                filter(None, ["Alex Montgomery-Fitzgerald", typed, "(born 1990)"])
            )
            expect(headings[1]).to_have_text(names[1])
            assert in_sight(headings[1])
            assert headings[1].bounding_box()["height"] == pytest.approx(
                height, abs=0.5
            )
    review(page)
    for name in names:
        expect(page.get_by_role("heading", name=name, exact=True)).to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")


def test_the_page_writes_each_name_as_the_server_does(page, component_origin):
    """``memberName`` and ``shown_name`` are twins (#4180): one list for both."""
    form = ministry_form()
    [first] = form["members"]
    form["members"], expected = [], {}
    for people, names in CASES:
        apart = told_apart(dict(enumerate(people)))
        for number, (given, last, suffix, year) in enumerate(people):
            if not names[number]:
                continue  # without any name the page says "Household member 1"
            person = deepcopy(first) | {"id": str(100 + len(expected))}
            person["told_apart"] = list(apart.get(number, ()))
            known = {"first_name": given, "last_name": last, "suffix": suffix}
            known["birth_date"] = f"{year}-02-03" if year else ""
            for field in person["fields"]:
                field["value"] = known.get(field["name"], field["value"])
            form["members"].append(person)
            expected[person["id"]] = names[number]
    form["ministries"]["members"] = {
        key: {"current": [], "join": [], "leave": []} for key in expected
    }
    begin(page, component_origin, form, None)
    for key, name in expected.items():
        expect(page.locator(f'[data-page="member-{key}"] h1')).to_have_text(name)
