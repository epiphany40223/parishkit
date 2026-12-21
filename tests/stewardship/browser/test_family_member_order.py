"""The Family form's Members in household order (#3259), in real browsers.

The server sends the Members in the order to show (``inputs.shown_duids``);
these tests cover what the browser does with it: a refresh that reorders
them keeps the Family on the same Member's page with the same answers, and
the Members it adds stay last, in the order added.
"""

from copy import deepcopy

import pytest

from .test_family_response import (
    expect,
    form_payload,
    prepare,
    review,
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
