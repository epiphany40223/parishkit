"""The Family Thank You page's recap (#3092).

Under the "Thank you!" heading and its success notice, the page says who
the confirmation email comes from, only when the server queued one, then
"Your response": the pledge and its schedule in Review's words, and each
Member's Ministries to join with the promise that someone will be in
touch. A part with nothing in it is left out, and Testing draws the
same page as Production under its banner (#289). Its words are true for
every reader: the Family, a household adult, Staff in an Open form session
(#3096) and a tester.
"""

from copy import deepcopy

import pytest

from ..test_financial_answers import CHECK
from .test_components import axe_violations
from .test_family_assisted import MARK
from .test_family_financial import financial_form
from .test_family_ministry import ministry_form
from .test_family_response import expect, prepare, review, show
from .test_member_requests import fill_new

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)

FROM = {"name": "Sample Parish Stewardship", "address": "stewardship@example.org"}
RECEIPT = (
    "A confirmation email is on its way to the household's email address on "
    "file, from Sample Parish Stewardship (stewardship@example.org). If it "
    "doesn't arrive soon, check the spam folder."
)
# While delivery is paused the receipt waits for resume (#3092).
HELD = (
    "A confirmation email will be sent to the household's email address on "
    "file, from Sample Parish Stewardship (stewardship@example.org). If it "
    "doesn't arrive, check the spam folder."
)
ONE = "Someone from the ministry will be in touch."
EACH = "Someone from each ministry will be in touch."
PARISH_TEXT = "<p>Thank you for helping our parish.</p>"
CANNOT = (
    "Because of financial limitations, I/we cannot contribute financially at this time."
)


def recap_form():
    """A Ministry and Financial form whose one Member may join two Ministries."""
    form = financial_form(ministry=True)
    form["ministries"]["options"].append({"id": 11, "name": "Greeters"})
    form["content"]["thank_you"] = PARISH_TEXT
    return form


def submit(
    page,
    origin,
    *,
    form,
    reply,
    testing=False,
    assisted=False,
    joins=(),
    amount=None,
    before=None,
):
    """Answer the form as a Family would, submit it, and wait for Thank you.

    ``joins`` are the Ministries to join, by name; ``amount`` is the annual
    pledge, paid monthly by check when positive, or ``CANNOT`` to check
    "cannot contribute"; ``reply`` is the server's accepted reply;
    ``assisted`` opens a session Open form started (#3096); ``before``, if
    given, answers more of the form before Review.
    """
    form["testing"] = testing
    sent = []

    def accept(route):
        """Record what the tab sent and accept it."""
        sent.append(route.request.post_data_json["answers"])
        route.fulfill(json=reply)

    prepare(page, origin, form=form, submit=accept, testing=testing, assisted=assisted)
    if before:
        before(page)
    for name in joins:
        join = show(page, page.get_by_text("Join more ministries", exact=True))
        # The disclosure stays open while its boxes are checked.
        if not join.evaluate("summary => summary.parentElement.open"):
            join.click()
        page.get_by_label("Search ministries").fill(name)
        page.get_by_role("checkbox", name=name, exact=True).check()
    if amount == CANNOT:
        show(page, page.get_by_label(CANNOT)).check()
    elif amount is not None:
        show(page, page.get_by_label("Annual pledge in dollars")).fill(amount)
        if amount != "0":
            page.get_by_label("Pledge frequency").select_option("monthly")
            page.locator(f"#financial-option-{CHECK}").check()
    assert review(page)
    page.get_by_role(
        "button", name="Submit test response" if testing else "Submit to Sample Parish"
    ).click()
    heading = page.get_by_role("heading", name="Thank you!", level=1)
    expect(heading).to_be_focused()
    return sent[0]


def order(page):
    """The Thank You page's parts, top to bottom, by tag and class."""
    return page.locator("#family-flow > *").evaluate_all(
        "nodes => nodes.map((n) => n.tagName + (n.className ? '.' + n.className : ''))"
    )


@pytest.mark.parametrize(
    ("width", "scheme"), [(320, "light"), (390, "light"), (1366, "dark")]
)
def test_recap_names_the_pledge_ministries_and_email(
    page, component_origin, axe_source, width, scheme
):
    """A pledge with its schedule, two Ministries joined and a queued receipt."""
    page.set_viewport_size({"width": width, "height": 768 if width == 1366 else 844})
    page.emulate_media(color_scheme=scheme)
    sent = submit(
        page,
        component_origin,
        form=recap_form(),
        reply={"accepted": True, "confirmation": FROM},
        joins=("Food pantry", "Greeters"),
        amount="1,000.01",
    )
    assert sent["ministries"]["members"]["3"]["join"] == [9, 11]
    assert order(page) == [
        "H1.fam-subject",
        "DIV.notice notice-success family-thanks",
        "P.family-receipt",
        "SECTION.panel family-recap",
        "DIV.content-block",
    ]
    expect(page.locator(".family-receipt")).to_have_text(RECEIPT)
    recap = page.get_by_role("region", name="Your response")
    expect(recap.get_by_role("heading", level=2)).to_have_text("Your response")
    # Review's own words for the pledge and its schedule (moneyDisplay and
    # installment): "about" when the payments are not exact.
    expect(recap.locator("p").first).to_have_text(
        "Your 2055 pledge: $1,000.01 (approximately $83.33 per month; the final "
        "payment may differ slightly)"
    )
    expect(recap.get_by_text("Alex Example asked to join:", exact=True)).to_be_visible()
    expect(recap.locator("li")).to_have_text(["Food pantry", "Greeters"])
    expect(recap.locator("p").last).to_have_text(EACH)
    # The parish's text follows; the Family's own addresses never show.
    expect(page.locator(".content-block")).to_have_text(
        "Thank you for helping our parish."
    )
    assert "alex@example.org" not in page.locator("body").inner_text()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert axe_violations(page, axe_source) == []


def test_one_ministry_and_an_exact_pledge_without_a_receipt(page, component_origin):
    """No email line when the server queued no receipt (no deliverable address)."""
    page.set_viewport_size({"width": 390, "height": 844})
    submit(
        page,
        component_origin,
        form=recap_form(),
        reply={"accepted": True, "confirmation": None},
        joins=("Food pantry",),
        amount="1200",
    )
    expect(page.locator(".family-receipt")).to_have_count(0)
    assert "confirmation email" not in page.locator("main").inner_text()
    recap = page.get_by_role("region", name="Your response")
    expect(recap.locator("p").first).to_have_text(
        "Your 2055 pledge: $1,200 ($100 per month)"
    )
    expect(recap.locator("li")).to_have_text(["Food pantry"])
    expect(recap.locator("p").last).to_have_text(ONE)


@pytest.mark.parametrize("amount", ["0", CANNOT])
def test_no_recap_without_a_pledge_or_a_ministry_to_join(
    page, component_origin, axe_source, amount
):
    """A zero pledge, or "cannot contribute", and no Ministry joined: no "Your response"
    panel at all (conditional fields), only the email line when one is sent.
    Continuing in a current Ministry is not joining one."""
    page.set_viewport_size({"width": 390, "height": 844})
    sent = submit(
        page,
        component_origin,
        form=recap_form(),
        reply={"accepted": True, "confirmation": FROM},
        amount=amount,
    )
    assert sent["ministries"]["members"]["3"]["join"] == []
    assert order(page) == [
        "H1.fam-subject",
        "DIV.notice notice-success family-thanks",
        "P.family-receipt",
        "DIV.content-block",
    ]
    expect(page.get_by_role("region", name="Your response")).to_have_count(0)
    assert axe_violations(page, axe_source) == []


def test_without_the_financial_and_ministry_modules(page, component_origin):
    """A census-only form has neither part; an old reply without
    ``confirmation`` draws no email line."""
    form = financial_form()
    form["financial"] = None
    form["modules"].remove("financial")
    form["content"]["thank_you"] = PARISH_TEXT
    submit(page, component_origin, form=form, reply={"accepted": True})
    assert order(page) == [
        "H1.fam-subject",
        "DIV.notice notice-success family-thanks",
        "DIV.content-block",
    ]


def test_testing_draws_the_same_recap_under_its_banner(page, component_origin):
    """Testing answers count for the recap; only the banner differs (#289)."""
    page.set_viewport_size({"width": 390, "height": 844})
    shown = {}
    for testing in (True, False):
        page.goto("about:blank")
        submit(
            page,
            component_origin,
            form=recap_form(),
            reply={"accepted": True, "confirmation": FROM},
            testing=testing,
            joins=("Food pantry",),
            amount="1200",
        )
        banner = page.get_by_text("Testing mode:", exact=False)
        expect(banner).to_have_count(1 if testing else 0)
        expect(page.get_by_role("region", name="Your response")).to_be_visible()
        shown[testing] = page.locator("#family-flow").inner_html()
    assert shown[True] == shown[False]
    assert "Food pantry" in shown[True] and "$1,200" in shown[True]


def test_open_form_staff_read_words_true_for_them(page, component_origin, axe_source):
    """In a session Open form started (#3096) Staff read the page: the email
    goes to the household's address on file and the ministry will be in
    touch, never "you", under the Open form notice."""
    page.set_viewport_size({"width": 390, "height": 844})
    submit(
        page,
        component_origin,
        form=recap_form(),
        reply={"accepted": True, "confirmation": FROM},
        assisted=True,
        joins=("Food pantry",),
        amount="1200",
    )
    expect(page.get_by_text(MARK, exact=True)).to_be_visible()
    expect(page.locator(".family-receipt")).to_have_text(RECEIPT)
    recap = page.get_by_role("region", name="Your response")
    expect(recap.locator("p").last).to_have_text(ONE)
    shown = page.locator("main").inner_text()
    assert "contact you" not in shown and "you will receive" not in shown
    assert axe_violations(page, axe_source) == []


def test_a_held_receipt_will_be_sent(page, component_origin):
    """A receipt queued while delivery is paused waits for resume, so the
    line says it will be sent, not that it is on its way."""
    page.set_viewport_size({"width": 390, "height": 844})
    submit(
        page,
        component_origin,
        form=recap_form(),
        reply={"accepted": True, "confirmation": FROM | {"held": True}},
        amount="1200",
    )
    expect(page.locator(".family-receipt")).to_have_text(HELD)


@pytest.mark.parametrize(("second_joins", "contact"), [(9, ONE), (4, EACH)])
def test_two_members_and_a_new_one_ask_to_join(
    page, component_origin, second_joins, contact
):
    """Each Member who joins is named, a new (proposed) Member too, by the
    name the Family typed. The contact line counts distinct Ministries: one,
    however many Members join it, is "the ministry"; two are "each ministry"."""
    page.set_viewport_size({"width": 390, "height": 844})
    form = ministry_form()
    second = deepcopy(form["members"][0])
    second["id"] = "4"
    second["relationship"] = "Spouse"
    next(f for f in second["fields"] if f["name"] == "first_name")["value"] = "Sam"
    form["members"].append(second)
    # Both existing Members' joins come with the form, as a re-submission's
    # would; the new Member's is checked on the page.
    form["ministries"]["members"]["3"]["join"] = [9]
    form["ministries"]["members"]["4"] = {
        "current": [],
        "join": [second_joins],
        "leave": [],
    }
    form["content"]["thank_you"] = PARISH_TEXT
    added = []

    def join_new(page):
        """Add a household member and ask to join Food pantry for them."""
        identifier = fill_new(page)
        added.append(identifier)
        show(page, page.get_by_text("Join more ministries", exact=True).last).click()
        show(page, page.locator(f"#ministry-{identifier}-join-9")).check()

    sent = submit(
        page,
        component_origin,
        form=form,
        reply={"accepted": True, "confirmation": None},
        before=join_new,
    )
    assert sent["ministries"]["members"]["3"]["join"] == [9]
    assert sent["ministries"]["members"]["4"]["join"] == [second_joins]
    assert sent["ministries"]["proposed_members"] == {added[0]: {"join": [9]}}
    recap = page.get_by_role("region", name="Your response")
    for name in ("Alex Sample", "Sam Sample", "New Household"):
        expect(recap.get_by_text(f"{name} asked to join:", exact=True)).to_be_visible()
    second = "Food pantry" if second_joins == 9 else "Choir"
    expect(recap.locator("li")).to_have_text(["Food pantry", second, "Food pantry"])
    expect(recap.locator("p").last).to_have_text(contact)


def test_a_fault_in_the_recap_never_hides_the_parish_text(page, component_origin):
    """A fault while drawing the recap after the response was accepted (here a
    From name no string can be made of) leaves the recap out, but the parish's
    text is still drawn and the submission is reported done, not uncertain."""
    page.set_viewport_size({"width": 390, "height": 844})
    # An object whose toString is not a function cannot become a string.
    broken = {"address": FROM["address"], "name": {"toString": 0}}
    submit(
        page,
        component_origin,
        form=recap_form(),
        reply={"accepted": True, "confirmation": broken},
        joins=("Food pantry",),
        amount="1200",
    )
    assert order(page) == [
        "H1.fam-subject",
        "DIV.notice notice-success family-thanks",
        "DIV.content-block",
    ]
    expect(page.locator(".content-block")).to_have_text(
        "Thank you for helping our parish."
    )
    shown = page.locator("main").inner_text()
    assert "could not confirm" not in shown
    expect(page.locator(".family-thanks")).to_have_text(
        "Your response was submitted. You are now signed out."
    )


@pytest.mark.parametrize("told", [True, False], ids=["told", "not-told"])
@pytest.mark.parametrize(("width", "assisted"), [(320, False), (1366, True)])
def test_a_response_kept_without_its_ministries(
    page, component_origin, axe_source, width, assisted, told
):
    """The server kept everything but the Ministry changes (#3307): the page says
    which part was not saved and what to do, in place of the plain success, and
    promises no Ministry's call. It says that the parish knows only when it does."""
    page.set_viewport_size({"width": width, "height": 844})
    submit(
        page,
        component_origin,
        form=recap_form(),
        reply={"accepted": True, "confirmation": FROM}
        | {"unsaved": "ministry", "told": told},
        assisted=assisted,
        joins=("Food pantry",),
        amount="1200",
    )
    assert order(page)[:4] == [
        "H1.fam-subject",
        "DIV.notice notice-warning family-thanks",
        "P.family-receipt",
        "SECTION.panel family-recap",
    ]
    notice = page.locator(".family-thanks").inner_text()
    assert "your changes to ministries were not saved" in notice
    assert notice.rstrip().endswith("You are now signed out.")
    assert ("been told" in notice) is told
    if assisted:
        assert ("so please tell them" in notice) is not told
        assert "Make those changes in Ministry requests" in notice
        assert "parish office" not in notice
    else:
        assert "don't need to submit again" in notice
        assert ("so please call the parish office at" in notice) is not told
        assert ("If nobody is in touch, call the parish office at" in notice) is told
    recap = page.get_by_role("region", name="Your response").inner_text()
    assert "pledge" in recap and "asked to join" not in recap and ONE not in recap
    assert axe_violations(page, axe_source) == []
    assert page.evaluate(
        "document.documentElement.scrollWidth <= document.documentElement.clientWidth"
    )
