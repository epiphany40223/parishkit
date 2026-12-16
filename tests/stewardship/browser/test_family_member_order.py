"""The Family form's Members in household order (#3259), in real browsers.

The server sends the Members in the order to show (``inputs.shown_duids``);
these tests cover what the browser does with it: a refresh that reorders
them keeps the Family on the same Member's page with the same answers, and
the Members it adds stay last, in the order added.
"""

from copy import deepcopy

import pytest

from .test_family_response import (
    current_page,
    expect,
    form_payload,
    prepare,
    review,
    show,
)
from .test_member_requests import fill_new

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)

NAMES = {"3": "Cy", "4": "Wanda", "5": "Hal"}


def household_form(*order):
    """A form listing ``NAMES``' Members in ``order``, with no page after them."""
    form = form_payload()
    (pattern,) = form["members"]
    form["members"] = []
    for key in order:
        person = deepcopy(pattern) | {"id": key}
        for field in person["fields"]:
            if field["name"] == "first_name":
                field["value"] = NAMES[key]
        form["members"].append(person)
    form["additional_enabled"] = False
    return form


def member_pages(page):
    """The Member pages' keys, in step order."""
    return page.locator('[data-page^="member-"]').evaluate_all(
        "pages => pages.map(page => page.dataset.page)"
    )


def test_a_refresh_that_reorders_members_keeps_the_page_and_the_answers(
    page, component_origin
):
    """The child became an adult in ParishSoft while the form was open: the
    Family stays on that Member's page, now the first, and each Member keeps
    their own edit."""
    submissions = []
    fresh = household_form("3", "5", "4")

    def submit(route):
        """Ask for one review of the reordered form, then accept."""
        submissions.append(route.request.post_data_json)
        if len(submissions) == 1:
            error = {"error": "review_required", "form": fresh}
            route.fulfill(status=409, json=error)
        else:
            route.fulfill(json={"accepted": True})

    prepare(page, component_origin, submit=submit, form=household_form("5", "4", "3"))
    for key in ("5", "4", "3"):
        field = show(page, page.locator(f"#member-{key}-nickname"))
        field.fill(f"Nick {key}")
    assert member_pages(page) == ["member-5", "member-4", "member-3"]
    assert current_page(page) == "member-3"
    review(page)
    page.get_by_role("button", name="Submit to Sample Parish").click()
    expect(page.locator("#family-flow-message")).to_contain_text("records or a")
    assert member_pages(page) == ["member-3", "member-5", "member-4"]
    assert current_page(page) == "member-3"
    shown = page.locator('[data-page="member-3"]')
    expect(shown.locator("h1")).to_have_text("Cy Sample")
    expect(page.locator("[data-family-step]")).to_contain_text("Step 3 of 6: Cy")
    for key in ("3", "4", "5"):
        assert page.locator(f"#member-{key}-first_name").input_value() == NAMES[key]
        assert page.locator(f"#member-{key}-nickname").input_value() == f"Nick {key}"
    review(page)
    titles = page.locator("main h2").all_inner_texts()
    people = [title for title in titles if title.endswith("Sample")]
    assert people == ["Cy Sample", "Hal Sample", "Wanda Sample"]
    page.get_by_role("button", name="Submit to Sample Parish").click()
    expect(page.get_by_role("heading", name="Thank you!", exact=True)).to_be_visible()
    sent = submissions[-1]["answers"]["members"]
    assert {key: entry["nickname"] for key, entry in sent.items()} == {
        key: f"Nick {key}" for key in NAMES
    }


def test_added_members_stay_last_in_the_order_added(page, component_origin):
    """Their local ids ascend as they are added, so every list by id, here
    and after Submit, keeps the order."""
    submissions = []

    def submit(route):
        """Keep what was sent."""
        submissions.append(route.request.post_data_json)
        route.fulfill(json={"accepted": True})

    prepare(page, component_origin, submit=submit, form=household_form("5", "3"))
    added = [fill_new(page) for _ in range(4)]
    assert added == sorted(added) and len(set(added)) == 4
    pages = ["member-5", "member-3", *(f"member-{key}" for key in added)]
    assert member_pages(page) == pages
    review(page)
    page.get_by_role("button", name="Submit to Sample Parish").click()
    expect(page.get_by_role("heading", name="Thank you!", exact=True)).to_be_visible()
    assert sorted(submissions[0]["answers"]["proposed_members"]) == added
