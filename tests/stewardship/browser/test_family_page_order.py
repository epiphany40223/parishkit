"""The Family form follows a parish's own page order (#1063).

The rule itself is tested without a browser (``../test_family_page_order.py``).
Here one other order is walked: Back and Next, the step count, focus, Review
and its Edit buttons, an added person and a refused Submit. The people come
last in it, so Add a household member and Next to Review share a page.
"""

import pytest

from .test_family_card_required import ASK
from .test_family_pages import next_page, paged_form, step_text, step_titles
from .test_family_response import expect, prepare, review, show
from .test_member_requests import fill_new

ORDER = ["additional", "financial", "closing", "people"]
TITLES = [
    "Welcome",
    "Additional information",
    "Financial stewardship",
    "Closing",
    "Family information",
    "Alex Sample",
]
one_engine = pytest.mark.parametrize("browser_engine", ["chromium"], indirect=True)
every_engine = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)


def ordered_form(order=ORDER):
    """Every page on, in ``order``."""
    form = paged_form()
    form["content"]["closing"] = "<p>Thank you for reading.</p>"
    form["page_order"] = order
    return form


def opened(page, origin, form, submit=None):
    """Load ``form`` and return the page errors seen from then on."""
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    prepare(page, origin, form=form, submit=submit)
    expect(page.locator("[data-step-link]").first).to_be_attached()
    return errors


@every_engine
def test_pages_and_review_follow_the_order_on_a_phone(page, component_origin):
    """Next, the count and focus, then Review's sections and an Edit button."""
    page.set_viewport_size({"width": 390, "height": 844})
    errors = opened(page, component_origin, ordered_form())
    assert step_titles(page) == TITLES
    total = len(TITLES) + 1
    for number, title in enumerate(TITLES, 1):
        assert step_text(page) == f"Step {number} of {total}: {title}"
        expect(page.locator(":focus")).to_have_text(title)
        if title == "Additional information":
            page.locator("#additional-information").fill("A note")
        if title == "Financial stewardship":
            page.get_by_label("Annual pledge in dollars").fill("0")
        if title == "Alex Sample":
            # The last page now, and Next still stops at its unanswered card.
            page.get_by_role("button", name="Next", exact=True).click()
            expect(page.locator("#member-3-card-error")).to_have_text(ASK)
            assert step_text(page) == f"Step {number} of {total}: {title}"
        next_page(page)
    expect(page.get_by_role("heading", name="Review and submit")).to_be_focused()
    expect(page.locator(".review-panel h2")).to_have_text(
        [
            "Additional information",
            "Financial stewardship",
            "Family information",
            "Alex Sample",
        ]
    )
    page.get_by_role("button", name="Edit Additional information", exact=True).click()
    assert step_text(page) == f"Step 2 of {total}: Additional information"
    expect(page.locator("#additional-information")).to_be_focused()
    expect(page.locator("#additional-information")).to_have_value("A note")
    page.get_by_role("button", name="Back", exact=True).click()
    expect(page.locator(":focus")).to_have_text("Welcome")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert not errors


@one_engine
def test_an_added_person_follows_the_people_and_is_sent(page, component_origin):
    """The new page is the last one; browser history and Review still work."""
    sent = []

    def submit(route):
        """Keep the answers."""
        sent.append(route.request.post_data_json["answers"])
        route.fulfill(json={"accepted": True})

    errors = opened(page, component_origin, ordered_form(), submit)
    show(page, page.get_by_label("Annual pledge in dollars")).fill("0")
    added = fill_new(page)
    keys = page.locator("[data-page]").evaluate_all(
        "pages => pages.map(page => page.dataset.page)"
    )
    assert keys == [
        "intro",
        "additional",
        "financial",
        "closing",
        "household",
        "member-3",
        f"member-{added}",
    ]
    assert review(page)
    expect(page.locator(".review-panel h2").last).to_have_text("New Household")
    page.go_back()
    expect(page.locator(f'[data-page="member-{added}"]')).to_be_visible()
    page.locator("[data-step-review]").click()
    page.get_by_role("button", name="Submit to Sample Parish").click()
    expect(page.get_by_role("heading", name="Thank you!", exact=True)).to_be_visible()
    assert list(sent[0]["proposed_members"]) == [added]
    assert not errors


@one_engine
@pytest.mark.parametrize("own", [(), ("own_1", "own_2")], ids=["built-in", "own"])
def test_a_refused_submit_lists_its_errors_in_the_order(page, component_origin, own):
    """The first page with an error opens, and each link opens its own, also with
    the parish's own pages before and among them, which have none."""
    form = ordered_form([*own[:1], *ORDER[:2], *own[1:], *ORDER[2:]])
    form["own_pages"] = [{"key": key, "title": f"Page {key[-1]}"} for key in own]
    form["content"] |= {key: "<p>Words.</p>" for key in own}
    refusal = {
        "error": "validation",
        "fields": {
            "members.3.first_name": "Review this name.",
            "financial.annual_pledge": "Review this pledge.",
            "additional_information": "Review this note.",
        },
    }
    opened(
        page,
        component_origin,
        form,
        lambda route: route.fulfill(status=422, json=refusal),
    )
    show(page, page.get_by_label("Annual pledge in dollars")).fill("0")
    assert review(page)
    page.get_by_role("button", name="Submit to Sample Parish").click()
    links = page.locator("#family-flow-message a")
    targets = ["additional-information", "financial-annual_pledge"]
    targets.append("member-3-first_name")
    expect(links).to_have_count(3)
    assert links.evaluate_all("rows => rows.map(row => row.hash.slice(1))") == targets
    expect(page.locator('[data-page="additional"]')).to_be_visible()
    for index, target in enumerate(targets):
        links.nth(index).click()
        expect(page.locator(f"#{target}")).to_be_focused()


@one_engine
@pytest.mark.parametrize(
    ("order", "off", "expected"),
    [
        # Unknown and doubled pages are passed over, missing ones come after.
        (
            ["own-1", "closing", "closing", "additional"],
            None,
            ["Closing", "Additional information", "Family information"]
            + ["Alex Sample", "Financial stewardship"],
        ),
        # A page that is off isn't shown; the others keep their order.
        (
            ORDER,
            "financial",
            ["Additional information", "Closing", "Family information", "Alex Sample"],
        ),
    ],
)
def test_every_page_shows_once_whatever_the_order_names(
    page, component_origin, order, off, expected
):
    """An order this script can't follow whole still gives a whole form."""
    form = ordered_form(order)
    if off:
        form[off] = None
        form["modules"].remove(off)
    errors = opened(page, component_origin, form)
    assert step_titles(page) == ["Welcome", *expected]
    assert not errors
