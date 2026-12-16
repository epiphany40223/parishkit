"""Actual mobile financial editor/review/rebase without draft or provider writes."""

import re
from copy import deepcopy

import pytest

from parishkit.stewardship.responses.financial_inputs import (
    financial_definition,
    financial_inputs,
    giving_observation,
)
from parishkit.stewardship.responses.financial_presentation import (
    financial_presentation,
)

from ..financial_factory import CAMPAIGN, configuration, cursor, record
from ..test_financial_answers import CHECK, OTHER
from .test_components import axe_violations
from .test_family_ministry import begin, ministry_form
from .test_family_response import expect, household, review, show, unseen
from .waits import painted, same_place

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)


def financial_form(*, census=False, ministry=False, available=True):
    """Use the actual scoped Python presenter for the synthetic browser boundary."""
    form = ministry_form(census=census)
    if not ministry:
        form["ministries"] = None
        form["modules"].remove("ministry")
    form["modules"].append("financial")
    form["effective_member_count"] = 1
    values = configuration()
    # A Stewardship year label that disagrees with the 2055 period (#1923):
    # the pledge is still labeled by its period.
    values["year_label"] = "2054"
    values["share_options"] = [
        {"id": CHECK, "label": "{{ pronoun }} will send a check", "free_text": False},
        {
            "id": OTHER,
            "label": "{{ pronoun }} will share another way",
            "free_text": True,
        },
    ]
    definition = financial_definition(values, campaign_id=CAMPAIGN)
    inputs = financial_inputs(
        definition,
        giving_observation(cursor(definition), definition) if available else None,
        family_duid=1,
        pledges=[record("1200.00")],
        contributions=[record("500.00")],
    )
    form["financial"] = financial_presentation(
        inputs, None, parish_name="Sample Parish"
    )
    return form


def final_submit(page):
    """Both deliberate actions are necessary, even after a refreshed response."""
    review(page)
    page.get_by_role("button", name="Submit to Sample Parish").click()


def test_review_says_a_period_already_begun_began(page, component_origin):
    """A pledge for a period that began before the Family answers (#3256):
    Review says it began, with the period's own first day, and the Financial
    page states the same dates and the comparison year's history."""
    from playwright.sync_api import expect

    form = financial_form()
    form["today"] = "2055-01-20"
    # Nothing is submitted here.
    begin(page, component_origin, form, lambda request: None)
    main = page.locator("main")
    expect(
        show(page, page.get_by_text("This pledge is for the stewardship period of"))
    ).to_contain_text("January 1, 2055 – December 31, 2055")
    expect(main).to_contain_text("towards your 2026 pledge of $1,200.")
    show(page, page.get_by_label("Annual pledge in dollars")).fill("1200")
    show(page, page.get_by_label("Pledge frequency")).select_option("monthly")
    show(page, page.get_by_label("I will send a check", exact=True)).check()
    review(page)
    began = page.get_by_text("This pledge began on", exact=False)
    expect(began.locator("strong")).to_contain_text("January 1, 2055")
    assert page.get_by_text("This pledge starts on", exact=False).count() == 0


@pytest.mark.parametrize("stale_edit", [False, True])
def test_retained_terminal_ministry_eligibility_without_census(
    page, component_origin, stale_edit
):
    """Private eligibility excludes Ministry answers; stale edits need discard."""
    fresh = financial_form(ministry=True)
    fresh["effective_member_count"] = 0
    fresh["ministries"]["members"] = {}
    form = financial_form(ministry=True) if stale_edit else fresh
    submissions, errors = [], []
    page.on("pageerror", lambda error: errors.append(str(error)))

    def submit(route):
        """A refreshed form never automatically submits the remaining pledge."""
        submissions.append(route.request.post_data_json["answers"])
        if stale_edit and len(submissions) == 1:
            route.fulfill(status=409, json={"error": "review_required", "form": fresh})
        else:
            route.fulfill(json={"accepted": True})

    begin(page, component_origin, form, submit)
    show(page, page.get_by_label("Annual pledge in dollars")).fill("25")
    show(page, page.get_by_label("Pledge frequency")).select_option("annual")
    show(page, page.locator(f"#financial-option-{CHECK}")).check()
    if stale_edit:
        show(
            page,
            page.get_by_role("group", name="Choir", include_hidden=True).get_by_label(
                "Stop participating in this ministry"
            ),
        ).check()
        final_submit(page)
        expect(
            show(
                page,
                page.get_by_role(
                    "button",
                    name="Discard unavailable Ministry edits",
                    include_hidden=True,
                ),
            )
        ).to_be_visible()
        review(page)
        assert page.get_by_role("button", name="Submit to Sample Parish").count() == 0
        assert len(submissions) == 1
        show(
            page,
            page.get_by_role(
                "button", name="Discard unavailable Ministry edits", include_hidden=True
            ),
        ).click()
    assert page.get_by_role("group", name="Household", include_hidden=True).count() == 0
    assert page.get_by_text("Ministry participation", exact=True).count() == 0
    final_submit(page)
    expect(
        show(page, page.get_by_role("heading", name="Thank you!", include_hidden=True))
    ).to_be_visible()
    assert submissions[-1]["ministries"] == {"members": {}, "proposed_members": {}}
    assert submissions[-1]["members"] == {"3": {}}
    assert submissions[-1]["financial"]["annual_pledge"] == "25"
    assert not errors


@pytest.mark.parametrize("kind", ["moved_household", "deceased_status"])
@pytest.mark.parametrize("action", ["join", "leave"])
def test_concurrent_terminal_request_requires_explicit_ministry_discard(
    page, component_origin, kind, action
):
    """An unchanged household status cannot silently discard a stale Ministry edit."""
    form = financial_form(census=True, ministry=True)
    fresh = deepcopy(form)
    fresh["members"][0]["request"] = {kind: True, "confirmed": True}
    if kind == "deceased_status":
        fresh["members"][0]["request"]["death_date"] = ""
    submissions = []

    def submit(route):
        """The first attempt returns another response's now-terminal household."""
        submissions.append(route.request.post_data_json["answers"])
        if len(submissions) == 1:
            route.fulfill(status=409, json={"error": "review_required", "form": fresh})
        else:
            route.fulfill(json={"accepted": True})

    begin(page, component_origin, form, submit)
    show(page, page.get_by_label("Annual pledge in dollars")).fill("0")
    if action == "join":
        show(page, page.get_by_text("Join more ministries", exact=True)).click()
        show(
            page,
            page.get_by_role(
                "checkbox", name="Food pantry", exact=True, include_hidden=True
            ),
        ).check()
    else:
        show(
            page,
            page.get_by_role("group", name="Choir", include_hidden=True).get_by_label(
                "Stop participating in this ministry"
            ),
        ).check()
    final_submit(page)
    expect(page.locator("#member-3-confirmed-" + kind)).to_be_checked()
    expect(
        show(
            page,
            page.get_by_role(
                "button", name="Discard unavailable Ministry edits", include_hidden=True
            ),
        )
    ).to_be_visible()
    review(page)
    assert page.get_by_role("button", name="Submit to Sample Parish").count() == 0
    assert len(submissions) == 1
    show(
        page,
        page.get_by_role(
            "button", name="Discard unavailable Ministry edits", include_hidden=True
        ),
    ).click()
    final_submit(page)
    expect(
        show(page, page.get_by_role("heading", name="Thank you!", include_hidden=True))
    ).to_be_visible()
    assert submissions[-1]["ministries"]["members"] == {}
    assert submissions[-1]["members"]["3"][kind] is True


@pytest.mark.parametrize(
    "census,ministry,width",
    [
        (False, False, 320),
        (False, False, 1280),
        (True, False, 320),
        (False, True, 320),
        (True, True, 320),
    ],
)
def test_financial_modules_mobile_final_only_and_accessible(
    page, component_origin, axe_source, census, ministry, width
):
    """Every financial module combination uses exact cents and one final payload."""
    page.set_viewport_size({"width": width, "height": 900})
    submissions, errors = [], []
    page.on("pageerror", lambda error: errors.append(str(error)))

    def submit(route):
        """Capture the sole answer-bearing request from the real component."""
        submissions.append(route.request.post_data_json["answers"])
        route.fulfill(json={"accepted": True})

    begin(
        page, component_origin, financial_form(census=census, ministry=ministry), submit
    )
    expect(page.get_by_label("Annual pledge in dollars")).to_have_value("")
    # One sentence of giving history, in whole dollars (#256); the prior
    # pledge and the refresh time are not repeated (#267).
    history = page.get_by_text("you have contributed", exact=False)
    expect(history).to_contain_text(
        re.compile(r"you have contributed \$500 towards your 2026 pledge of \$1,200\.")
    )
    assert "Parish records for" not in page.locator("main").inner_text()
    assert "Giving records last refreshed" not in page.locator("main").inner_text()
    show(page, page.get_by_label("Annual pledge in dollars")).fill("1,000.01")
    show(page, page.get_by_label("Pledge frequency")).select_option("monthly")
    expect(page.locator("#financial-installment")).to_contain_text("$83.33")
    show(page, page.get_by_label("I will send a check", exact=True)).check()
    show(page, page.get_by_label("I will share another way", exact=True)).check()
    show(page, page.get_by_label("Details for I will share another way")).fill(
        "Stock gift"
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
    pledge_line = page.get_by_text(
        re.compile(
            r"^Your 2055 pledge: \$1,000\.01 \(approximately \$83\.33 per month;"
        )
    )
    expect(show(page, pledge_line)).to_be_visible()
    # The start year agrees with the label, not the Stewardship year label.
    starts = page.get_by_text("This pledge starts on", exact=False)
    expect(starts.locator("strong")).to_contain_text("2055")
    for gone in ("Upcoming stewardship period", "Nothing is saved", "Parish records"):
        assert gone not in page.locator("main").inner_text()
    page.get_by_role("button", name="Back to edit").click()
    assert not submissions
    expect(page.get_by_label("Details for I will share another way")).to_have_value(
        "Stock gift"
    )
    final_submit(page)
    expect(
        show(
            page,
            page.get_by_role(
                "heading", name="Thank you!", exact=True, include_hidden=True
            ),
        )
    ).to_be_visible()
    assert submissions[0]["financial"] == {
        "annual_pledge": "1,000.01",
        "frequency": "monthly",
        "shares": {CHECK: "", OTHER: "Stock gift"},
        "cannot_give": False,
    }
    assert page.evaluate("localStorage.length + sessionStorage.length") == 0
    assert not errors


def test_financial_validation_zero_and_unavailable(page, component_origin):
    """Invalid amounts block navigation; unknown source does not block a zero pledge."""
    submissions = []

    def submit(route):
        """The zero pledge remains an intentional submitted value, not missing data."""
        submissions.append(route.request.post_data_json["answers"])
        route.fulfill(json={"accepted": True})

    begin(page, component_origin, financial_form(available=False), submit)
    expect(
        show(
            page,
            page.get_by_text("We can't show your giving history", exact=False),
        )
    ).to_be_visible()
    assert "$0.00" not in page.locator("main").inner_text()
    for invalid in ("", "-1", "1e2", "1.001", "1,23", "1000000000"):
        show(page, page.get_by_label("Annual pledge in dollars")).fill(invalid)
        assert not review(page)
        assert page.get_by_role("button", name="Submit to Sample Parish").count() == 0
        expect(page.get_by_label("Annual pledge in dollars")).to_have_attribute(
            "aria-invalid", "true"
        )
    show(page, page.get_by_label("Annual pledge in dollars")).fill("1")
    assert not review(page)
    expect(page.get_by_label("Pledge frequency")).to_have_attribute(
        "aria-invalid", "true"
    )
    show(page, page.get_by_label("Annual pledge in dollars")).fill("0")
    final_submit(page)
    expect(
        show(page, page.get_by_role("heading", name="Thank you!", include_hidden=True))
    ).to_be_visible()
    assert submissions[0]["financial"] == {
        "annual_pledge": "0",
        "frequency": "",
        "shares": {},
        "cannot_give": False,
    }


def test_terminal_and_proposed_counts_preserve_financial_answers(
    page, component_origin
):
    """All-terminal households keep pledge/choices; a proposed Member counts again."""
    from .test_member_requests import fill_new

    begin(
        page,
        component_origin,
        financial_form(census=True, ministry=True),
        lambda route: route.fulfill(json={"accepted": True}),
    )
    show(page, page.get_by_label("Annual pledge in dollars")).fill("25.00")
    show(page, page.get_by_label("Pledge frequency")).select_option("annual")
    show(page, page.get_by_label("I will send a check", exact=True)).check()
    show(
        page,
        page.get_by_role("group", name="Choir", include_hidden=True).get_by_label(
            "Stop participating in this ministry"
        ),
    ).check()
    review(page)
    page.get_by_role("button", name="Back to edit").click()
    household(page, "moved_household")
    assert page.get_by_text("Ministry participation", exact=True).count() == 0
    expect(
        page.get_by_label("This household will send a check", exact=True)
    ).to_be_checked()
    expect(page.get_by_label("Annual pledge in dollars")).to_have_value("25.00")
    fill_new(page)
    expect(page.get_by_label("I will send a check", exact=True)).to_be_checked()
    fill_new(page)
    expect(page.get_by_label("We will send a check", exact=True)).to_be_checked()
    review(page)
    expect(
        show(page, page.get_by_text(re.compile(r"^Your \S+ pledge: \$25[ (]")))
    ).to_be_visible()


@pytest.mark.parametrize("changed", ["pledge", "removed", "text_requirement"])
def test_financial_stale_response_preserves_edits_and_requires_resolution(
    page, component_origin, changed
):
    """No stale Submit or removed/config-changed choice can silently overwrite data."""
    form = financial_form()
    form["financial"]["answers"] = {
        "annual_pledge": "12.00",
        "frequency": "annual",
        "shares": {},
    }
    fresh = deepcopy(form)
    if changed == "pledge":
        fresh["financial"]["answers"]["annual_pledge"] = "30.00"
    elif changed == "removed":
        fresh["financial"]["options"] = fresh["financial"]["options"][:1]
    else:
        fresh["financial"]["options"][1]["free_text"] = False
    submissions = []

    def submit(route):
        """The refreshed baseline is not an accepted response or an automatic retry."""
        submissions.append(route.request.post_data_json["answers"])
        route.fulfill(
            status=409, json={"error": "review_required", "form": fresh}
        ) if len(submissions) == 1 else route.fulfill(json={"accepted": True})

    begin(page, component_origin, form, submit)
    show(page, page.get_by_label("Annual pledge in dollars")).fill("25.00")
    show(page, page.get_by_label("I will share another way", exact=True)).check()
    show(page, page.get_by_label("Details for I will share another way")).fill(
        "Keep this note"
    )
    final_submit(page)
    review(page)
    assert page.get_by_role("button", name="Submit to Sample Parish").count() == 0
    assert len(submissions) == 1
    if changed == "pledge":
        # An unresolved conflict has no error line of its own, so the note
        # beside the buttons still explains the block (#295).
        expect(page.locator("[data-nav-error]")).to_have_text(
            "Make a choice above first."
        )
        show(
            page,
            page.get_by_role(
                "radio", name="Use my edit", exact=False, include_hidden=True
            ),
        ).check()
    elif changed == "removed":
        # The required confirmation has its own error line (the note names
        # the first problem, the now-empty share group).
        expect(page.locator(f"#financial-removed-{OTHER}-error")).to_be_visible()
        # Confirmation removes its own control immediately; click, rather than
        # waiting for a checked state on a control that must no longer exist.
        show(
            page, page.get_by_label("Remove this unavailable method before continuing")
        ).click()
        # A positive pledge still needs a share method once the old one is gone.
        show(page, page.locator(f"#financial-option-{CHECK}")).check()
    else:
        # Its own error line explains the block; no second visible note.
        expect(page.locator(f"#financial-discard-{OTHER}-error")).to_be_visible()
        assert unseen(page.locator("[data-nav-error]"))
        show(
            page, page.get_by_label("Discard this note and keep the selected method")
        ).click()
    final_submit(page)
    expect(
        show(page, page.get_by_role("heading", name="Thank you!", include_hidden=True))
    ).to_be_visible()
    assert submissions[1]["financial"]["annual_pledge"] == "25.00"
    assert submissions[1]["financial"]["shares"] == (
        {CHECK: ""}
        if changed == "removed"
        else {OTHER: "" if changed == "text_requirement" else "Keep this note"}
    )


def test_deselected_removed_method_cannot_create_an_unresolvable_conflict(
    page, component_origin
):
    """A concurrent note edit cannot block a valid withdrawal of a removed method."""
    form = financial_form()
    form["financial"]["answers"] = {
        "annual_pledge": "0.00",
        "frequency": "",
        "shares": {OTHER: "Old note"},
    }
    fresh = deepcopy(form)
    fresh["financial"]["options"] = fresh["financial"]["options"][:1]
    fresh["financial"]["answers"]["shares"][OTHER] = "Another session note"
    submissions = []

    def submit(route):
        """A new explicit Submit is required even when removal resolves itself."""
        submissions.append(route.request.post_data_json["answers"])
        if len(submissions) == 1:
            route.fulfill(status=409, json={"error": "review_required", "form": fresh})
        else:
            route.fulfill(json={"accepted": True})

    begin(page, component_origin, form, submit)
    # Share methods apply to a positive pledge; replace the old note's method.
    show(page, page.get_by_label("Annual pledge in dollars")).fill("10")
    show(page, page.get_by_label("Pledge frequency")).select_option("annual")
    show(page, page.locator(f"#financial-option-{CHECK}")).check()
    show(page, page.get_by_label("I will share another way", exact=True)).uncheck()
    final_submit(page)
    expect(page.locator(".family-nav")).to_be_visible()
    assert len(submissions) == 1
    final_submit(page)
    expect(
        show(page, page.get_by_role("heading", name="Thank you!", include_hidden=True))
    ).to_be_visible()
    assert submissions[1]["financial"]["shares"] == {CHECK: ""}


@pytest.mark.parametrize("count,label", [(0, "This household"), (1, "I"), (2, "We")])
def test_financial_only_uses_private_effective_count(
    page, component_origin, count, label
):
    """A disabled census exposes no private requests, but wording counts them."""
    form = financial_form()
    form["effective_member_count"] = count
    begin(
        page,
        component_origin,
        form,
        lambda route: route.fulfill(json={"accepted": True}),
    )
    # Share methods appear only for a positive pledge.
    show(page, page.get_by_label("Annual pledge in dollars")).fill("10")
    expect(
        show(page, page.get_by_label(label + " will send a check", exact=True))
    ).to_be_visible()


@pytest.mark.parametrize("width", [390, 1280])
def test_exact_payments_are_not_called_approximate(page, component_origin, width):
    """$6,000 monthly is exactly $500; only uneven splits say "Approximately"."""
    page.set_viewport_size({"width": width, "height": 900})
    begin(page, component_origin, financial_form(), None)
    show(page, page.get_by_label("Annual pledge in dollars")).fill("6000")
    page.get_by_label("Pledge frequency").select_option("monthly")
    installment = page.locator("#financial-installment")
    expect(installment).to_have_text("$500 per month.")
    page.get_by_label("Annual pledge in dollars").fill("1000.01")
    page.get_by_label("Annual pledge in dollars").dispatch_event("input")
    expect(installment).to_contain_text("Approximately $83.33 per month.")
    expect(installment).to_contain_text("the final payment may differ slightly")
    page.get_by_label("Annual pledge in dollars").fill("6000")
    page.get_by_label("Annual pledge in dollars").dispatch_event("input")
    page.get_by_label("I will send a check", exact=True).check()
    review(page)
    expect(
        page.get_by_text(re.compile(r"^Your \S+ pledge: \$6,000 \(\$500 per month\)$"))
    ).to_be_visible()
    # Fields and their lines don't overlap: each starts below the previous.
    page.get_by_role("button", name="Back to edit").click()
    show(page, page.get_by_label("Annual pledge in dollars"))
    boxes = [
        page.locator(selector).bounding_box()
        for selector in (
            "#financial-annual_pledge",
            "#financial-frequency",
            "#financial-installment",
        )
    ]
    for above, below in zip(boxes, boxes[1:], strict=False):
        assert above["y"] + above["height"] + 8 <= below["y"]


def test_uneven_weekly_payments_are_approximate(page, component_origin):
    """$1,000 a year weekly doesn't divide evenly, so it says "Approximately"."""
    begin(page, component_origin, financial_form(), None)
    show(page, page.get_by_label("Annual pledge in dollars")).fill("1000")
    page.get_by_label("Pledge frequency").select_option("weekly")
    installment = page.locator("#financial-installment")
    expect(installment).to_contain_text("Approximately $19.23 per week.")
    page.get_by_label("I will send a check", exact=True).check()
    review(page)
    expect(
        page.get_by_text(
            re.compile(r"^Your \S+ pledge: \$1,000 \(approximately \$19\.23 per week;")
        )
    ).to_be_visible()


def test_zero_pledge_has_no_start_date_and_history_names_the_year(
    page, component_origin
):
    """No start date for $0; without a prior pledge, giving is "in <year>"."""
    form = financial_form()
    form["financial"]["pledge"] = {"available": True, "amount": "0.00", "display": "$0"}
    begin(page, component_origin, form, None)
    history = page.get_by_text("you have contributed", exact=False)
    expect(history).to_contain_text(re.compile(r"you have contributed \$500 in \d{4}"))
    show(page, page.get_by_label("Annual pledge in dollars")).fill("0")
    review(page)
    expect(page.get_by_text(re.compile(r"^Your \S+ pledge: \$0$"))).to_be_visible()
    assert page.get_by_text("This pledge starts on", exact=False).count() == 0
    assert page.get_by_text("This pledge began on", exact=False).count() == 0


def test_blank_pledge_asks_plainly_and_bad_input_shows_the_format(
    page, component_origin
):
    """Empty: "Enter an annual pledge."; not an amount: how to write one."""
    begin(page, component_origin, financial_form(), None)
    pledge = show(page, page.get_by_label("Annual pledge in dollars"))
    error = page.locator("#financial-annual-hint")
    pledge.fill("")
    assert not review(page)
    expect(error).to_have_text("Enter an annual pledge.")
    # One notice: the inline line, not also a visible note by the buttons.
    assert unseen(page.locator("[data-nav-error]"))
    expect(pledge).to_be_focused()
    for value in ("abc", "1.001", "-5"):
        pledge.fill(value)
        pledge.blur()
        expect(error).to_have_text("Enter a dollar amount, like 1200 or 1200.50.")
    for value in ("1000000000", "1,000,000,000.00"):
        pledge.fill(value)
        pledge.blur()
        expect(error).to_have_text("Enter an annual pledge under $1,000,000,000.")
    assert "$0.00" not in page.locator("main").inner_text()


def test_financial_page_reads_checkbox_history_period_then_pledge(
    page, component_origin
):
    """#295, #3276: the checkbox, then all it hides: history, one period
    sentence, then the pledge field."""
    begin(page, component_origin, financial_form(), None)
    section = show(page, page.locator("#financial-section"))
    text = section.inner_text()
    order = [
        "Because of financial limitations",
        "As of ",
        "This pledge is for the stewardship period of January 1, 2055 – "
        "December 31, 2055. This form records your intention only. It does not "
        "take a payment or ask for bank or card details.",
        "Annual pledge",
    ]
    positions = [text.index(part) for part in order]
    assert positions == sorted(positions), text
    for gone in ("Upcoming stewardship period", "does not take effect", "began on"):
        assert gone not in text


LIMITATION = (
    "Because of financial limitations, I/we cannot contribute financially at this time."
)
HISTORY = "As of "
UNAVAILABLE = "your giving history right now. You can still make your pledge."
CHANGED = "Financial records or choices changed."
PERIOD = "This pledge is for the stewardship period"


def panel_words(page):
    """The lines a sighted Family reads in the pledge panel (the legends for
    screen readers only are left out)."""
    panel = page.locator("#financial-section")
    lines = [line.strip() for line in panel.inner_text().splitlines()]
    return [line for line in lines if line and line != "Financial stewardship"]


@pytest.mark.parametrize("opened", [False, True], ids=["ticked-here", "already-ticked"])
@pytest.mark.parametrize(
    ("records", "text"),
    [
        ("history", "<p>Please consider your gift.</p>" * 6),
        ("partial", ""),
        ("none", "<p>Please consider your gift.</p>" * 6),
    ],
    ids=["history", "partial-no-text", "none"],
)
@pytest.mark.parametrize("size", [(390, 844), (1366, 900)], ids=["phone", "laptop"])
def test_cannot_contribute_leaves_only_the_heading_and_the_box(
    page, component_origin, axe_source, size, records, text, opened
):
    """#3276: while the box is ticked, the panel is its heading and the box;
    the giving history, its notices and the period hide with the pledge, from
    screen readers too. The parish's text stays, and the box never moves."""
    page.set_viewport_size({"width": size[0], "height": size[1]})
    form = financial_form(available=records != "none")
    form["content"]["financial"] = text
    form["financial"]["refreshed"] = True
    if records == "partial":
        form["financial"]["pledge"]["available"] = False
    shown = {
        "history": [HISTORY, CHANGED, PERIOD],
        "partial": [HISTORY, UNAVAILABLE, CHANGED, PERIOD],
        "none": [UNAVAILABLE, CHANGED, PERIOD],
    }[records]
    if opened:
        form["financial"]["answers"] = {
            "annual_pledge": "",
            "frequency": "",
            "shares": {},
            "cannot_give": True,
        }
    begin(page, component_origin, form, None)
    box = show(page, page.locator("#financial-cannot-give"))
    panel = page.locator("#financial-section")
    parish = page.locator('[data-page="financial"] .content-block')

    def check(ticked):
        """The panel's words, on screen and for a screen reader."""
        expect(box).to_be_checked(checked=ticked)
        words, spoken = panel_words(page), panel.aria_snapshot()
        if ticked:
            assert words == ["Your 2055 pledge", LIMITATION]
            for hidden in (HISTORY, UNAVAILABLE, CHANGED, PERIOD, "Annual pledge"):
                assert hidden not in spoken, spoken
        else:
            joined = "\n".join(words)
            places = [joined.index(part) for part in (LIMITATION, *shown)]
            assert places == sorted(places), joined
            assert all(part in spoken for part in shown), spoken
            expect(page.get_by_label("Annual pledge in dollars")).to_be_visible()
        # The parish's text is above the panel, whole, either way.
        expect(parish).to_have_count(1 if text else 0)
        if text:
            expect(parish.locator("p")).to_have_count(6)
            expect(parish.locator("p").last).to_be_visible()

    check(opened)
    if not opened:
        page.get_by_label("Annual pledge in dollars").fill("1200")
    for ticked in (not opened, opened):
        painted(page)
        place = box.bounding_box()
        above = parish.bounding_box() if text else None
        box.click()
        check(ticked)
        painted(page)
        assert same_place(box.bounding_box(), place), ticked
        if text:
            assert same_place(parish.bounding_box(), above), ticked
        expect(box).to_be_focused()
        assert axe_violations(page, axe_source) == []
    if not opened:
        expect(page.get_by_label("Annual pledge in dollars")).to_have_value("1200")


# Scroll the window so the "cannot contribute" box sits 80 px down the screen,
# as far as the page allows; return how far the page is then scrolled.
BOX_NEAR_TOP = """() => {
  const box = document.getElementById("financial-cannot-give");
  window.scrollBy(0, box.getBoundingClientRect().top - 80);
  return window.scrollY;
}"""


@pytest.mark.parametrize(
    ("text", "pledged"),
    [("<p>Thank you for your generosity.</p>" * 30, True), ("", True), ("", False)],
    ids=["long-text", "no-text", "page-end"],
)
def test_cannot_contribute_stays_where_it_is_ticked(
    page, component_origin, text, pledged
):
    """#3251: on a scrolled phone page, ticking "cannot contribute" hides the
    pledge, and unticking shows it again, without moving the box (UI-R-011).

    The change rebuilds the form, and the window loses its place if the
    rebuild is measured half done (as with Members on the form) or ends in a
    shorter page. Without parish text or a pledge the page is short, so it is
    scrolled to its very end, where getting any shorter would move the box.
    """
    page.set_viewport_size({"width": 390, "height": 844})
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    form = financial_form(census=True, ministry=True)
    form["content"]["financial"] = text
    begin(page, component_origin, form, None)
    annual = show(page, page.get_by_label("Annual pledge in dollars"))
    if pledged:
        annual.fill("1200")
        page.get_by_label("Pledge frequency").select_option("monthly")
        page.get_by_label("I will send a check", exact=True).check()
        page.get_by_label("I will share another way", exact=True).check()
    box = page.locator("#financial-cannot-give")
    for ticked in (True, False):
        painted(page)
        assert page.evaluate(BOX_NEAR_TOP) > 0, "the page is scrolled"
        painted(page)
        place = box.bounding_box()
        box.click()
        expect(box).to_be_checked(checked=ticked)
        expect(annual).to_be_visible(visible=not ticked)
        painted(page)
        found = box.bounding_box()
        assert same_place(found, place), (ticked, found, place)
        expect(box).to_be_focused()
    # Unticking brought the Family's pledge back.
    expect(annual).to_have_value("1200" if pledged else "")
    assert errors == []


@pytest.mark.parametrize(
    ("choice", "ticked"),
    [("Use updated records: cannot contribute", True), ("Use my edit", False)],
    ids=["updated-records", "my-edit"],
)
def test_choosing_which_pledge_to_keep_leaves_the_box_in_place(
    page, component_origin, choice, ticked
):
    """#3251: settling "Choose which value to keep" on the same box holds it too.

    Another device ticked "cannot contribute" while this tab changed the
    pledge. The choice redraws the form like the box itself does, so the box
    it is about must not jump on a scrolled phone page (UI-R-011).
    """
    page.set_viewport_size({"width": 390, "height": 844})
    form = financial_form()
    # Long text above the panel, so the page scrolls well past its top.
    form["content"]["financial"] = "<p>Thank you for your generosity.</p>" * 30
    form["financial"]["answers"] = {
        "annual_pledge": "12.00",
        "frequency": "annual",
        "shares": {CHECK: ""},
    }
    fresh = deepcopy(form)
    fresh["financial"]["answers"] = {
        "annual_pledge": "",
        "frequency": "",
        "shares": {},
        "cannot_give": True,
    }
    begin(
        page,
        component_origin,
        form,
        lambda route: route.fulfill(
            status=409, json={"error": "review_required", "form": fresh}
        ),
    )
    annual = show(page, page.get_by_label("Annual pledge in dollars"))
    annual.fill("25.00")
    final_submit(page)
    box = show(page, page.locator("#financial-cannot-give"))
    expect(box).to_be_disabled()
    # Until it is settled the choice stays, under the box that another device
    # ticked; the giving history and the pledge it hides are gone (#3276).
    choose = page.locator('[data-conflict="financial.cannot_give"]')
    expect(choose).to_be_visible()
    history = page.get_by_text("you have contributed", exact=False)
    expect(history).to_be_hidden()
    expect(annual).to_be_hidden()
    painted(page)
    assert page.evaluate(BOX_NEAR_TOP) > 0, "the page is scrolled"
    painted(page)
    place = box.bounding_box()
    page.get_by_role("radio", name=choice, exact=False).click()
    # The settled choice leaves the page, and the box it was about takes over.
    expect(choose).to_have_count(0)
    expect(box).to_be_checked(checked=ticked)
    expect(history).to_be_visible(visible=not ticked)
    expect(box).to_be_focused()
    painted(page)
    found = box.bounding_box()
    assert same_place(found, place), (found, place)


# The form's kept height, where the window is, and how far it can scroll.
ROOM = """() => ({
  kept: document.getElementById("family-flow").style.minHeight,
  scrolled: window.scrollY,
  scrollable: document.documentElement.scrollHeight - window.innerHeight,
})"""


@pytest.mark.parametrize("size", [(390, 844), (1366, 900)], ids=["phone", "desktop"])
def test_a_page_that_fits_the_window_gains_no_blank_scroll(
    page, component_origin, size
):
    """#3251: the height kept for a still page counts what sits below the form.

    Ticking the box at the top of a page that then fits the window must leave
    nothing to scroll: the button row below the form takes its share.
    """
    page.set_viewport_size({"width": size[0], "height": size[1]})
    form = financial_form()
    form["content"]["financial"] = ""
    begin(page, component_origin, form, None)
    box = show(page, page.locator("#financial-cannot-give"))
    page.evaluate("window.scrollTo(0, 0)")
    painted(page)
    # Dispatched, so the click itself cannot scroll the box into view.
    box.dispatch_event("click")
    expect(box).to_be_checked()
    painted(page)
    room = page.evaluate(ROOM)
    assert room["scrolled"] == 0, room
    assert room["scrollable"] <= 0, room


def test_a_failed_redraw_leaves_no_tall_blank_page(page, component_origin):
    """#3251: an error part way through an anchored redraw cleans up after it.

    The form is held a window taller while it is redrawn. If that fails, the
    Family must see the top of the page at its natural height, not a long
    blank one, and the error is still reported.
    """
    page.set_viewport_size({"width": 390, "height": 844})
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    form = financial_form(census=True, ministry=True)
    form["content"]["financial"] = "<p>Thank you for your generosity.</p>" * 30
    begin(page, component_origin, form, None)
    box = show(page, page.locator("#financial-cannot-give"))
    painted(page)
    assert page.evaluate(BOX_NEAR_TOP) > 0, "the page is scrolled"
    # The pledge frequency is a select, so the redraw fails on that page.
    page.evaluate(
        """() => {
          const create = document.createElement.bind(document);
          document.createElement = (name, ...rest) => {
            if (name === "select") throw new Error("forced redraw failure");
            return create(name, ...rest);
          };
        }"""
    )
    box.click()
    painted(page)
    room = page.evaluate(ROOM)
    assert (room["kept"], room["scrolled"]) == ("", 0), room
    assert len(errors) == 1 and "forced redraw failure" in errors[0], errors
