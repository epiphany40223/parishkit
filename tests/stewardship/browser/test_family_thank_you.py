"""The Family Thank You page (#3092, #3627).

Under the "Thank you!" heading and its success notice, the page says who
the confirmation email comes from, only when the server queued one, then
what a Submit put onto a newer form could not keep (#3371, tested in
``test_family_response.py``), then the parish's Thank You text. It has no
recap of the response (Administrator,
#3627): the Family saw every answer on Review just before. Testing draws the
same page as Production under its banner (#289). Its words are true for
every reader: the Family, a household adult, Staff in an Open form session
(#3096) and a tester.
"""

import pytest

from ..test_financial_answers import CHECK
from .test_components import axe_violations
from .test_family_assisted import MARK
from .test_family_financial import financial_form
from .test_family_response import expect, prepare, review, show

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
SUBMITTED = "Your response was submitted. You are now signed out."
PARISH_TEXT = "<p>Thank you for helping our parish.</p>"
CANNOT = (
    "Because of financial limitations, I/we cannot contribute financially at this time."
)
# What the page drew, top to bottom, with an email line.
WITH_RECEIPT = [
    "H1.fam-subject",
    "DIV.notice notice-success family-thanks",
    "P.family-receipt",
    "DIV.content-block",
]


def thanks_form():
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


def no_recap(page):
    """Nothing of the response is recapped: no panel, pledge or Ministry."""
    expect(page.locator(".family-recap")).to_have_count(0)
    expect(page.get_by_role("region", name="Your response")).to_have_count(0)
    shown = page.locator("#family-flow").inner_text()
    for words in ("pledge", "asked to join", "Food pantry", "will be in touch"):
        assert words not in shown


@pytest.mark.parametrize(
    ("width", "scheme"), [(320, "light"), (390, "light"), (1366, "dark")]
)
def test_the_notice_and_email_line_without_a_recap(
    page, component_origin, axe_source, width, scheme
):
    """A pledge with its schedule, two Ministries joined and a queued receipt:
    the notice, the email line and the parish's text, and no recap."""
    page.set_viewport_size({"width": width, "height": 768 if width == 1366 else 844})
    page.emulate_media(color_scheme=scheme)
    sent = submit(
        page,
        component_origin,
        form=thanks_form(),
        reply={"accepted": True, "confirmation": FROM},
        joins=("Food pantry", "Greeters"),
        amount="1,000.01",
    )
    assert sent["ministries"]["members"]["3"]["join"] == [9, 11]
    assert order(page) == WITH_RECEIPT
    expect(page.locator(".family-thanks")).to_have_text(SUBMITTED)
    expect(page.locator(".family-receipt")).to_have_text(RECEIPT)
    no_recap(page)
    # The parish's text follows; the Family's own addresses never show.
    expect(page.locator(".content-block")).to_have_text(
        "Thank you for helping our parish."
    )
    assert "alex@example.org" not in page.locator("body").inner_text()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert axe_violations(page, axe_source) == []


def test_a_link_in_the_parish_text_opens_a_new_tab(page, component_origin):
    """As on the form's pages (#4048): Back from the same tab would show the
    sign-in page. Email links stay as they are, and headings go under the h1."""
    form = thanks_form()
    form["content"]["thank_you"] = (
        '<h1>Give</h1><p><a href="/about/">Give online</a> or '
        '<a href="mailto:office@example.org">write to us</a>. &lt;b&gt;</p>'
    )
    reply = {"accepted": True, "confirmation": None}
    submit(page, component_origin, form=form, reply=reply, amount="1200")
    link = page.get_by_role("link", name="Give online")
    expect(link).to_have_attribute("rel", "noopener noreferrer")
    assert page.get_by_role("link", name="write to us").get_attribute("target") is None
    expect(page.get_by_role("heading", name="Give", level=2)).to_be_visible()
    expect(page.locator(".content-block")).to_contain_text("<b>")
    with page.context.expect_page() as opened:
        link.click()
    opened.value.wait_for_load_state()
    assert opened.value.url == component_origin + "/about/"
    expect(page.locator(".family-thanks")).to_have_text(SUBMITTED)


def test_no_email_line_without_a_receipt(page, component_origin):
    """No email line when the server queued no receipt (no deliverable address)."""
    page.set_viewport_size({"width": 390, "height": 844})
    submit(
        page,
        component_origin,
        form=thanks_form(),
        reply={"accepted": True, "confirmation": None},
        joins=("Food pantry",),
        amount="1200",
    )
    expect(page.locator(".family-receipt")).to_have_count(0)
    assert "confirmation email" not in page.locator("main").inner_text()
    assert order(page) == [
        "H1.fam-subject",
        "DIV.notice notice-success family-thanks",
        "DIV.content-block",
    ]
    no_recap(page)


@pytest.mark.parametrize("amount", ["0", CANNOT])
def test_the_same_page_without_a_pledge_or_a_ministry_to_join(
    page, component_origin, axe_source, amount
):
    """A zero pledge, or "cannot contribute", and no Ministry joined: the same
    page. Continuing in a current Ministry is not joining one."""
    page.set_viewport_size({"width": 390, "height": 844})
    sent = submit(
        page,
        component_origin,
        form=thanks_form(),
        reply={"accepted": True, "confirmation": FROM},
        amount=amount,
    )
    assert sent["ministries"]["members"]["3"]["join"] == []
    assert order(page) == WITH_RECEIPT
    assert axe_violations(page, axe_source) == []


def test_without_the_financial_and_ministry_modules(page, component_origin):
    """A census-only form; an old reply without ``confirmation`` draws no
    email line."""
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


def test_testing_draws_the_same_page_under_its_banner(page, component_origin):
    """Only the banner differs (#289)."""
    page.set_viewport_size({"width": 390, "height": 844})
    shown = {}
    for testing in (True, False):
        page.goto("about:blank")
        submit(
            page,
            component_origin,
            form=thanks_form(),
            reply={"accepted": True, "confirmation": FROM},
            testing=testing,
            joins=("Food pantry",),
            amount="1200",
        )
        banner = page.get_by_text("Testing mode:", exact=False)
        expect(banner).to_have_count(1 if testing else 0)
        no_recap(page)
        shown[testing] = page.locator("#family-flow").inner_html()
    assert shown[True] == shown[False]


def test_open_form_staff_read_words_true_for_them(page, component_origin, axe_source):
    """In a session Open form started (#3096) Staff read the page: the email
    goes to the household's address on file, never "you", under the Open
    form notice."""
    page.set_viewport_size({"width": 390, "height": 844})
    submit(
        page,
        component_origin,
        form=thanks_form(),
        reply={"accepted": True, "confirmation": FROM},
        assisted=True,
        joins=("Food pantry",),
        amount="1200",
    )
    expect(page.get_by_text(MARK, exact=True)).to_be_visible()
    expect(page.locator(".family-receipt")).to_have_text(RECEIPT)
    no_recap(page)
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
        form=thanks_form(),
        reply={"accepted": True, "confirmation": FROM | {"held": True}},
        amount="1200",
    )
    expect(page.locator(".family-receipt")).to_have_text(HELD)


def test_a_fault_in_the_email_line_never_hides_the_parish_text(page, component_origin):
    """A fault while drawing the email line after the response was accepted
    (here a From name no string can be made of) leaves the line out, but the
    parish's text is still drawn and the submission is reported done, not
    uncertain."""
    page.set_viewport_size({"width": 390, "height": 844})
    # An object whose toString is not a function cannot become a string.
    broken = {"address": FROM["address"], "name": {"toString": 0}}
    submit(
        page,
        component_origin,
        form=thanks_form(),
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
    expect(page.locator(".family-thanks")).to_have_text(SUBMITTED)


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
        form=thanks_form(),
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
        "DIV.content-block",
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
    no_recap(page)
    assert axe_violations(page, axe_source) == []
    assert page.evaluate(
        "document.documentElement.scrollWidth <= document.documentElement.clientWidth"
    )
