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
from .test_family_response import (
    CHANGED,
    expect,
    household,
    review,
    review_answer,
    show,
    unseen,
)
from .waits import painted, same_place

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)

PLEDGE = "Your 2055 pledge"


def financial_form(
    *,
    census=False,
    ministry=False,
    available=True,
    read=None,
    pledge="1200.00",
    given="500.00",
    compared=None,
    period=None,
):
    """Use the actual scoped Python presenter for the synthetic browser boundary.

    ``read`` is the day the giving data was read (the factory's own when
    None); ``pledge`` and ``given`` are the one comparison pledge and gift, or
    None for no such record. ``compared`` is the comparison period's first and
    last day, calendar 2026 when None; ``period`` the commitment period's,
    calendar 2055 when None.
    """
    form = ministry_form(census=census)
    if not ministry:
        form["ministries"] = None
        form["modules"].remove("ministry")
    form["modules"].append("financial")
    form["effective_member_count"] = 1
    values = configuration()
    if compared:
        start, end = compared
        values["financial"] |= {"comparison_start": start, "comparison_end": end}
    if period:
        start, end = period
        values["financial"] |= {"start": start, "end": end}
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
    observation = None
    if available:
        observation = giving_observation(cursor(definition, read=read), definition)
        assert observation is not None
    inputs = financial_inputs(
        definition,
        observation,
        family_duid=1,
        pledges=[record(pledge)] if pledge else [],
        contributions=[record(given)] if given else [],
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
    expect(review_answer(page, "Began")).to_have_text("January 1, 2055")
    assert review_answer(page, "Starts").count() == 0


def test_retained_terminal_ministry_eligibility_without_census(page, component_origin):
    """Private eligibility excludes Ministry answers."""
    fresh = financial_form(ministry=True)
    fresh["effective_member_count"] = 0
    fresh["ministries"]["members"] = {}
    submissions, errors = [], []
    page.on("pageerror", lambda error: errors.append(str(error)))

    def submit(route):
        """Record the answers and accept them."""
        submissions.append(route.request.post_data_json["answers"])
        route.fulfill(json={"accepted": True})

    begin(page, component_origin, fresh, submit)
    show(page, page.get_by_label("Annual pledge in dollars")).fill("25")
    show(page, page.get_by_label("Pledge frequency")).select_option("annual")
    show(page, page.locator(f"#financial-option-{CHECK}")).check()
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
    expect(review_answer(page, "Your 2055 pledge")).to_have_text(
        re.compile(r"^\$1,000\.01 \(approximately \$83\.33 per month;")
    )
    # The start year agrees with the label, not the Stewardship year label.
    expect(review_answer(page, "Starts")).to_contain_text("2055")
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
            "Stop"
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
    expect(review_answer(page, PLEDGE)).to_have_text(re.compile(r"^\$25 \("))


def test_refused_submit_shows_the_current_pledge_and_methods(page, component_origin):
    """#3371: the only way to give the Family chose is gone, so it must choose.

    The Submit is refused, and the page shows the current form: its pledge,
    not the one typed, and only the methods still offered; the Family submits
    again from there.
    """
    form = financial_form()
    form["financial"]["answers"] = {
        "annual_pledge": "12.00",
        "frequency": "annual",
        "shares": {CHECK: ""},
    }
    fresh = deepcopy(form)
    fresh["baseline"] = "fresh-baseline"
    fresh["financial"]["options"] = fresh["financial"]["options"][:1]
    submissions = []

    def submit(route):
        """Refuse the first Submit with the current form; accept the next."""
        submissions.append(route.request.post_data_json)
        if len(submissions) == 1:
            route.fulfill(status=409, json={"error": "review_required", "form": fresh})
        else:
            route.fulfill(json={"accepted": True})

    begin(page, component_origin, form, submit)
    show(page, page.get_by_label("Annual pledge in dollars")).fill("25.00")
    show(page, page.get_by_label("I will share another way", exact=True)).check()
    # A paste can bring control characters unseen, which the server refuses (#3986).
    page.get_by_label("Details for I will share another way").evaluate(
        "(e, text) => { e.value = text; e.dispatchEvent(new Event('input')); }",
        "Stock\x0bgift\x01",
    )
    final_submit(page)
    expect(page.locator("#family-flow-message")).to_have_text(CHANGED)
    expect(show(page, page.get_by_label("Annual pledge in dollars"))).to_have_value(
        "12.00"
    )
    expect(page.get_by_label("I will share another way", exact=True)).to_have_count(0)
    final_submit(page)
    expect(
        show(page, page.get_by_role("heading", name="Thank you!", include_hidden=True))
    ).to_be_visible()
    assert submissions[0]["answers"]["financial"]["shares"][OTHER] == "Stock\ngift"
    assert submissions[1]["baseline"] == "fresh-baseline"
    assert submissions[1]["answers"]["financial"]["annual_pledge"] == "12.00"
    assert submissions[1]["answers"]["financial"]["shares"] == {CHECK: ""}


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
    expect(review_answer(page, PLEDGE)).to_have_text("$6,000 ($500 per month)")
    # Fields and their lines don't overlap: each starts below the previous.
    page.get_by_role("button", name="Back to edit").click()
    show(page, page.get_by_label("Annual pledge in dollars"))
    # Read at once: a scroll between two readings would move one of them.
    boxes = page.evaluate(
        """() => ["annual_pledge", "frequency", "installment"].map((name) => {
          const box = document.getElementById(`financial-${name}`)
            .getBoundingClientRect();
          return {top: box.top, bottom: box.bottom, height: box.height};
        })"""
    )
    assert all(box["height"] for box in boxes), boxes
    for above, below in zip(boxes, boxes[1:], strict=False):
        assert above["bottom"] + 8 <= below["top"], boxes


FULL_YEAR = " That is for a full year of payments, from January 1, 2055."


@pytest.mark.parametrize(
    ("today", "period", "sentence"),
    [
        ("2054-12-31", None, ""),
        ("2055-01-01", None, FULL_YEAR),
        ("2055-12-31", None, FULL_YEAR),
        ("2055-06-30", ("2055-07-01", "2056-06-30"), ""),
        (
            "2055-07-01",
            ("2055-07-01", "2056-06-30"),
            " That is for a full year of payments, from July 1, 2055.",
        ),
    ],
    ids=["day-before", "first-day", "last-day", "july-day-before", "july-first-day"],
)
def test_a_payment_of_a_period_already_begun_is_for_a_full_year(
    page, component_origin, today, period, sentence
):
    """#4173: from the period's first day, by the server's date (this browser's
    clock is years earlier), an amount per week, month or quarter says that it
    is for a full year of payments; one a year, $0 and Review never do."""
    form = financial_form(period=period)
    form["today"] = today
    begin(page, component_origin, form, None)
    pledge = show(page, page.get_by_label("Annual pledge in dollars"))
    frequency = page.get_by_label("Pledge frequency")
    payment = page.locator("#financial-installment")
    pledge.fill("1200")
    expect(payment).to_have_text(
        "Enter a pledge and select a frequency to see the amount of each payment."
    )
    for choice, words in {
        "weekly": f"Approximately $23.08 per week.{sentence} The annual total "
        "remains $1,200; the final payment may differ slightly.",
        "quarterly": f"$300 per quarter.{sentence}",
        "annual": "$1,200 per year.",
        "monthly": f"$100 per month.{sentence}",
    }.items():
        frequency.select_option(choice)
        expect(payment).to_have_text(words)
    page.get_by_label("I will send a check", exact=True).check()
    review(page)
    years = "2055–2056" if period else "2055"
    expect(review_answer(page, f"Your {years} pledge")).to_have_text(
        "$1,200 ($100 per month)"
    )
    assert "full year of payments" not in page.locator("main").inner_text()
    page.get_by_role("button", name="Back to edit").click()
    show(page, pledge).fill("0")
    expect(payment).to_be_hidden()
    expect(payment).not_to_contain_text("full year")
    pledge.fill("1200")
    frequency.select_option("monthly")
    page.locator("#financial-cannot-give").check()
    assert "full year of payments" not in page.locator("main").inner_text()


# Record each text that an element gains: what a screen reader hears of a polite
# status, or what is written anew in the payment's line.
HEAR = """(region) => {
  window.heard = [];
  new MutationObserver((changes) => changes.forEach((change) =>
    change.addedNodes.forEach((added) => window.heard.push(added.textContent.trim()))
  )).observe(region, {childList: true, subtree: true});
}"""


@pytest.mark.parametrize("size", [(390, 844), (1366, 900)], ids=["phone", "laptop"])
def test_the_full_year_sentence_moves_nothing_and_is_said_with_its_line(
    page, component_origin, axe_source, size
):
    """#4173: once the period has begun, neither a frequency nor an amount moves
    the share methods (UI-R-011). Typing says nothing: the line is heard once as
    the amount is left, and once for each frequency (#4229)."""
    page.set_viewport_size({"width": size[0], "height": size[1]})
    form = financial_form()
    form["today"] = "2055-01-20"
    begin(page, component_origin, form, None)
    pledge = show(page, page.get_by_label("Annual pledge in dollars"))
    frequency = page.get_by_label("Pledge frequency")
    payment = page.locator("#financial-installment")
    pledge.fill("1200")

    def room():
        """How far the share methods are below the frequency; both are drawn.
        Read at once: Firefox scrolls the page a little after a field is filled,
        and two readings around that would differ by it (#4199)."""
        return page.evaluate(
            """() => { const [one, two] = ["#financial-frequency", ".share-group"]
                .map((name) => document.querySelector(name).getBoundingClientRect());
              return one.height && two.height ? two.top - one.top : null; }"""
        )

    place = room()
    status = page.locator(".financial-conditional [role=status]")
    status.evaluate(HEAR)
    frequency.select_option("monthly")
    expect(payment).to_have_text("$100 per month." + FULL_YEAR)
    assert same_place(room(), place)
    expect(status).to_have_text("$100 per month." + FULL_YEAR)
    assert same_place(room(), place)
    pledge.press("End")
    for key in ("0", "1"):
        pledge.press(key)
        assert same_place(room(), place), key
    expect(payment).to_contain_text("Approximately $10,000.08 per month.")
    said = ["$100 per month." + FULL_YEAR]
    assert page.evaluate("window.heard") == said
    pledge.blur()
    said.append(payment.inner_text())
    expect(status).to_have_text(said[-1])
    frequency.select_option("quarterly")
    expect(payment).to_contain_text("per quarter." + FULL_YEAR)
    assert same_place(room(), place)
    said.append(payment.inner_text())
    expect(status).to_have_text(said[-1])
    # The observer's records are delivered before the next evaluate.
    assert page.evaluate("window.heard") == said
    # What was said goes, and the invisible copy that keeps the room is nobody's
    # to read, so a reader meets the sentence once.
    page.clock.fast_forward(6_000)
    expect(status).to_have_text("")
    assert page.locator("#financial-section").aria_snapshot().count("full year") == 1
    assert axe_violations(page, axe_source) == []
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    frequency.select_option("annual")
    expect(payment).not_to_contain_text("full year")
    assert same_place(room(), place)


def test_uneven_weekly_payments_are_approximate(page, component_origin):
    """$1,000 a year weekly doesn't divide evenly, so it says "Approximately"."""
    begin(page, component_origin, financial_form(), None)
    show(page, page.get_by_label("Annual pledge in dollars")).fill("1000")
    page.get_by_label("Pledge frequency").select_option("weekly")
    installment = page.locator("#financial-installment")
    expect(installment).to_contain_text("Approximately $19.23 per week.")
    page.get_by_label("I will send a check", exact=True).check()
    review(page)
    expect(review_answer(page, PLEDGE)).to_have_text(
        re.compile(r"^\$1,000 \(approximately \$19\.23 per week;")
    )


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
    expect(review_answer(page, PLEDGE)).to_have_text("$0")
    assert review_answer(page, "Starts").count() == 0
    assert review_answer(page, "Began").count() == 0


@pytest.mark.parametrize(
    ("read", "pledge", "given", "sentence"),
    [
        (
            "2026-12-30",
            "1200.00",
            "500.00",
            "As of December 30, 2026, you have contributed $500 towards your 2026 "
            "pledge of $1,200.",
        ),
        (
            "2026-12-31",
            "1200.00",
            "500.00",
            "As of December 31, 2026, you have contributed $500 towards your 2026 "
            "pledge of $1,200.",
        ),
        (
            "2027-01-01",
            "1200.00",
            "500.00",
            "As of January 1, 2027, our records show that you contributed $500 "
            "towards your 2026 pledge of $1,200.",
        ),
        (
            "2026-12-31",
            None,
            "500.00",
            "As of December 31, 2026, you have contributed $500 in 2026.",
        ),
        (
            "2027-01-12",
            None,
            "500.00",
            "As of January 12, 2027, our records show that you contributed $500 "
            "in 2026.",
        ),
        (
            "2027-01-12",
            "1200.00",
            None,
            "As of January 12, 2027, our records show that you contributed $0 "
            "towards your 2026 pledge of $1,200.",
        ),
        (None, "1200.00", "500.00", None),
    ],
    ids=[
        "day-before",
        "last-day",
        "day-after",
        "last-day-no-pledge",
        "after-no-pledge",
        "after-no-gift",
        "no-data",
    ],
)
def test_the_history_of_an_ended_period_reads_as_past(
    page, component_origin, read, pledge, given, sentence
):
    """#4161: the giving data's own date decides the words, whatever the
    browser's clock says: after the comparison period's last day the history
    is told as past, and on that day still as present."""
    form = financial_form(
        available=read is not None, read=read, pledge=pledge, given=given
    )
    begin(page, component_origin, form, None)
    panel = show(page, page.locator("#financial-section"))
    history = panel.locator("p").filter(has_text="As of ")
    if sentence is None:
        expect(history).to_have_count(0)
        expect(panel.locator(".notice.notice-info")).to_have_text(
            "We can't show your giving history right now. You can still make your "
            "pledge."
        )
    else:
        expect(history).to_have_text(sentence)


@pytest.mark.parametrize(
    ("read", "sentence"),
    [
        (
            "2027-06-30",
            "As of June 30, 2027, you have contributed $500 towards your "
            "2026–2027 pledge of $1,200.",
        ),
        (
            "2027-07-01",
            "As of July 1, 2027, our records show that you contributed $500 "
            "towards your 2026–2027 pledge of $1,200.",
        ),
    ],
    ids=["last-day", "day-after"],
)
def test_an_ended_period_reads_as_past_from_july_to_june(
    page, component_origin, read, sentence
):
    """#4161: the period's own last day decides, not the calendar year's."""
    form = financial_form(read=read, compared=("2026-07-01", "2027-06-30"))
    begin(page, component_origin, form, None)
    panel = show(page, page.locator("#financial-section"))
    expect(panel.locator("p").filter(has_text="As of ")).to_have_text(sentence)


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
    if records == "partial":
        form["financial"]["pledge"]["available"] = False
    shown = {
        "history": [HISTORY, PERIOD],
        "partial": [HISTORY, UNAVAILABLE, PERIOD],
        "none": [UNAVAILABLE, PERIOD],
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
            for hidden in (HISTORY, UNAVAILABLE, PERIOD, "Annual pledge"):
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
