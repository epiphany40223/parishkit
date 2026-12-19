"""Real terminal/local-Member controls and no drafts."""

from uuid import UUID

import pytest

from .test_family_response import (
    answer,
    expect,
    household,
    review,
    show,
)
from .test_member_census import start

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)


def capture(submissions):
    """Keep synthetic answers only in the test's definitive Submit capture."""

    def submit(route):
        """Respond without a provider or persistent draft endpoint."""
        submissions.append(route.request.post_data_json["answers"])
        route.fulfill(json={"accepted": True})

    return submit


def fill_new(page):
    """Find the new local UUID from its labeled control, then fill required data."""
    add = show(
        page,
        page.get_by_role(
            "button", name="Add a household member", exact=True, include_hidden=True
        ),
    )
    # Begin returns before the asynchronous form fetch/render necessarily does.
    # Capture the baseline only after its controls exist, not before click's wait.
    expect(add).to_be_visible()
    controls = page.locator('input[id$="-first_name"]')
    before = set(controls.evaluate_all("rows => rows.map(row => row.id)"))
    add.click()
    expect(controls).to_have_count(len(before) + 1)
    # Found by its new id, not its place: adding a second person must not
    # accidentally refill an existing one.
    added = set(controls.evaluate_all("rows => rows.map(row => row.id)")) - before
    assert len(added) == 1
    control = page.locator("#" + added.pop())
    identity = control.get_attribute("id")[len("member-") : -len("-first_name")]
    assert str(UUID(identity)) == identity
    control.fill("New")
    show(page, page.locator(f"#member-{identity}-last_name")).fill("Household")
    show(page, page.locator(f"#member-{identity}-birth_date-unknown")).check()
    show(page, page.locator(f"#member-{identity}-gender")).select_option("Unspecified")
    return identity


def assert_accessible(page, axe_source):
    """Use the test-only debugger injection without relaxing production CSP."""
    page.evaluate(axe_source)
    assert not page.evaluate(
        "async () => (await axe.run(document, {runOnly: {type: 'tag', "
        "values: ['wcag2a', 'wcag2aa', 'wcag21aa', 'wcag22aa']}})).violations"
    )


@pytest.mark.parametrize("width", [320, 1280])
def test_terminal_confirmation_skips_ordinary_fields_review_back_and_submit(
    page, component_origin, axe_source, width
):
    page.set_viewport_size({"width": width, "height": 900})
    submitted, errors = [], []
    page.on("pageerror", lambda error: errors.append(str(error)))
    start(page, component_origin, submit=capture(submitted))
    show(page, page.locator("#member-3-email")).fill("invalid and discarded")
    # An answer not confirmed is dropped by "Lives in this household" (#3051).
    household(page, "moved_household", confirm=False)
    household(page, "current")
    expect(page.locator("#member-3-confirmed-current")).to_be_checked()
    household(page, "deceased_status")
    expect(page.locator("#member-3-email")).to_have_count(0)
    show(page, page.get_by_label("Date of death (optional)")).fill("2026-01-01")
    assert_accessible(page, axe_source)
    review(page)
    # Review shows the date in the parish format, like every other date.
    expect(
        page.locator(".review-panel", has_text="Has passed away").locator("dd")
    ).to_have_text(["Has passed away", "January 1, 2026"])
    assert submitted == []
    page.get_by_role("button", name="Back to edit").click()
    expect(page.get_by_label("Date of death (optional)")).to_have_value("2026-01-01")
    review(page)
    page.get_by_role("button", name="Submit to Sample Parish").click()
    expect(
        show(page, page.get_by_role("heading", name="Thank you!", include_hidden=True))
    ).to_be_visible()
    assert submitted[0]["members"] == {
        "3": {"deceased_status": True, "confirmed": True, "death_date": "2026-01-01"}
    }
    assert submitted[0]["proposed_members"] == {}
    assert errors == []


def test_proposed_add_edit_remove_and_submit_are_tab_only(
    page, component_origin, axe_source
):
    submitted = []
    start(page, component_origin, submit=capture(submitted))
    identity = fill_new(page)
    assert_accessible(page, axe_source)
    review(page)
    expect(
        page.locator(".review-panel").get_by_role(
            "heading", name="New Household", exact=True
        )
    ).to_be_visible()
    page.get_by_role("button", name="Back to edit").click()
    show(page, page.locator(f"#member-{identity}-first_name")).fill("Corrected")
    show(
        page,
        page.get_by_role("button", name="Remove proposed member", include_hidden=True),
    ).click()
    answer(page)
    expect(page.locator(f"#member-{identity}-first_name")).to_have_count(0)
    replacement = fill_new(page)
    assert replacement != identity
    assert submitted == []
    assert page.evaluate("localStorage.length + sessionStorage.length") == 0
    review(page)
    page.get_by_role("button", name="Submit to Sample Parish").click()
    expect(
        show(page, page.get_by_role("heading", name="Thank you!", include_hidden=True))
    ).to_be_visible()
    assert set(submitted[0]["proposed_members"]) == {replacement}
    assert submitted[0]["proposed_members"][replacement]["birth_date"] == "unknown"


# The server's own birth/death ordering message (member_requests.py, #3089).
DEATH_ERROR = (
    "Enter a valid date of death, not before the birth date or in the future, "
    "or leave it blank."
)


def test_death_date_error_maps_to_control_and_future_is_inline(page, component_origin):
    def submit(route):
        """Return a server-owned birth/death ordering error without private dates."""
        route.fulfill(
            status=422,
            json={
                "error": "validation",
                "fields": {"members.3.death_date": DEATH_ERROR},
            },
        )

    start(page, component_origin, submit=submit)
    household(page, "deceased_status")
    show(page, page.get_by_label("Date of death (optional)")).fill("2026-09-14")
    assert not review(page)
    expect(page.locator("#member-3-death_date-inline-error")).to_contain_text("future")
    show(page, page.get_by_label("Date of death (optional)")).fill("1950-01-01")
    review(page)
    page.get_by_role("button", name="Submit to Sample Parish").click()
    expect(page.locator("#member-3-death_date-error")).to_contain_text(
        "not before the birth date"
    )
    show(
        page,
        page.get_by_role(
            "link",
            name="Date of death (optional): " + DEATH_ERROR,
            include_hidden=True,
        ),
    ).click()
    expect(page.locator("#member-3-death_date")).to_be_focused()


@pytest.mark.parametrize("width", [390, 1280])
@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_proposed_member_shows_no_parish_record_taglines(
    page, component_origin, width, scheme
):
    """A new person has no parish record to compare with (#1675).

    Its page marks none of its fields Updated (#2648) or "Not available in
    parish records", and Review gives no old value; an existing Member's
    edit still is marked, and is in their box on Review.
    """
    page.set_viewport_size({"width": width, "height": 900})
    page.emulate_media(color_scheme=scheme)
    start(page, component_origin)
    show(page, page.locator("#member-3-middle_name")).fill("Al")
    identity = fill_new(page)
    show(page, page.locator(f"#member-{identity}-email")).fill("new@example.org")
    section = page.locator(f"#member-section-{identity}")
    expect(section.get_by_text("Not available in parish records")).to_have_count(0)
    expect(section.locator(".family-updated")).to_have_count(0)
    expect(page.locator("#member-3-middle_name-status")).to_have_text(
        "Updated from parish records"
    )
    review(page)
    panels = page.locator(".review-panel")
    added = panels.filter(has=page.get_by_role("heading", name="New Household"))
    expect(added.get_by_text("new@example.org")).to_be_visible()
    expect(added.get_by_text("Was:")).to_have_count(0)
    expect(added.get_by_text("parish records")).to_have_count(0)
    existing = panels.filter(has=page.get_by_role("heading", name="Alex Sample"))
    expect(existing.locator(".review-box dt")).to_have_text(["Middle name"])
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
