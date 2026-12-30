"""Real Family JS under CSP, with synthetic boundary responses and no providers."""

import re
from copy import deepcopy
from datetime import timedelta
from uuid import uuid4

import pytest

from parishkit.stewardship.responses.census import (
    ADDRESS_LIMITS,
    FORM_FIELDS,
    blank_address,
    country_choices,
    us_region_choices,
    us_regions,
)
from parishkit.stewardship.responses.inputs import MEMBER_FIELDS

from ..census_factory import member
from .conftest import NOW
from .waits import recorded

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)


def expect(locator):
    """Load the optional browser assertion library only after explicit opt-in."""
    from playwright.sync_api import expect as browser_expect

    return browser_expect(locator)


def current_page(page):
    """The key of the form page the Family is looking at."""
    return page.locator("[data-page]:not([hidden])").get_attribute("data-page")


def answer_cards(page):
    """Choose All correct on every unanswered card of the page shown (#3319).

    Next stops on a Member's card without an answer. A card the test already
    answered, or that opened on Change details, keeps its answer. A page
    without cards is left alone.
    """
    page.locator("[data-page]:not([hidden])").evaluate(
        """e => e.querySelectorAll('.member-card').forEach((card) => {
          if (card.querySelector('input:checked')) return;
          card.querySelector('input[value=ok]').click();
        })"""
    )


def advance(page, *, required=True):
    """Select Next once and return whether the form moved to the following page.

    Next checks the page being left, so its cards are answered first
    (``answer_cards``). By default a blocked Next fails the test; with
    ``required=False`` the caller handles it.
    """
    before = current_page(page)
    answer_cards(page)
    page.locator("[data-page-next]").dispatch_event("click")
    moved = current_page(page) != before
    assert moved or not required, f"Next did not leave the {before} page"
    return moved


def answer(page, *, yes=True):
    """Answer the form's question in its dialog (#2648), as a Family would.

    The form asks in a native <dialog>, not window.confirm: ``yes`` chooses
    its confirming button, otherwise the safe one. The dialog then closes.
    """
    dialog = page.locator("#family-dialog")
    expect(dialog).to_be_visible()
    dialog.locator("[data-dialog-yes]" if yes else "[data-dialog-no]").click()
    expect(dialog).to_be_hidden()


def locked(link):
    """Whether a step-bar segment is not yet available (#330)."""
    return link.get_attribute("aria-disabled") == "true"


def show(page, locator):
    """Open the Family form page that holds ``locator`` and return it.

    The form shows one page at a time; other pages stay in the DOM but hidden.
    This uses the page's own step-bar segment, so it follows the same code path
    as a Family jumping to a page. A Family cannot jump past the furthest page
    reached (#330), so a later page is reached with Next first, as a Family
    would. It dispatches the clicks directly: these tests exercise their own
    behavior, and real navigation is covered in test_family_pages.py.
    """
    key = locator.first.evaluate("e => e.closest('[data-page]')?.dataset.page || ''")
    if key and not locator.first.is_visible():
        link = page.locator(f'[data-step-link="{key}"]')
        while locked(link):
            advance(page)
        link.dispatch_event("click")
    reveal(page, locator)
    return locator


def reveal(page, locator):
    """Show a Member field hidden behind its card or More name fields (#2668),
    or a section's unchanged details on Review (#3088).

    As a Family would: choose the card's Change details, then open More
    name fields or the unchanged details, when ``locator`` is inside one while it is
    closed.
    """
    closed = locator.first.evaluate(
        """e => ({
          card: e.closest('[data-member-details][hidden]')?.dataset.memberDetails || '',
          more: e.closest('details.more-names:not([open])')?.id || '',
          review: [...document.querySelectorAll('.review-details')]
            .indexOf(e.closest('.review-details:not([open])'))})"""
    )
    if closed["card"]:
        page.locator(f"#member-{closed['card']}-card-edit").check()
    if closed["more"]:
        page.locator(f"#{closed['more']} > summary").click()
    if closed["review"] >= 0:
        page.locator(".review-details > summary").nth(closed["review"]).click()


def household(page, value, member="3", *, confirm=True):
    """Answer a Member's household question (#2668) by its radio button.

    ``value`` is the request it makes: "current", "moved_household" or
    "deceased_status". A change of answer is confirmed in place (#3051):
    with ``confirm``, its button is then pressed, as a Family would, when
    one shows (choosing the answer the form already holds only drops a
    waiting one, with no button); without, the answer is left waiting.
    The radio's change handler shows the button at once, so it is read
    right after the click.
    """
    radio = show(page, page.locator(f"#member-{member}-confirmed-{value}"))
    radio.click()
    button = page.locator(f"#member-{member}-confirmed-confirm")
    if confirm and button.is_visible():
        button.click()
    return radio


def visit_every_page(page, *, required=True):
    """Open each form page once, as a Family must before Review.

    Segments already available are opened directly; the rest are reached with
    Next from the page before, since the step bar never jumps ahead (#330).
    Every Member's card without an answer is answered All correct, the last
    page's included, so Review does not stop on one (#3319). Returns whether
    every page was reached: with ``required=False``, a page whose own check
    blocks Next stops the walk there instead of failing.
    """
    links = page.locator("[data-step-link]")
    # The step bar is built once the form loads; count only after it exists.
    expect(links.first).to_be_attached()
    for index in range(links.count()):
        if not locked(links.nth(index)):
            links.nth(index).dispatch_event("click")
        elif not advance(page, required=required):
            return False
        answer_cards(page)
    return True


def review_answer(page, term):
    """The first value in Review's boxes for ``term``: something the Family
    told the parish (#3088)."""
    return page.locator(".review-box").locator(
        f"xpath=.//dt[normalize-space()='{term}']/following-sibling::dd[1]"
    )


def review(page):
    """Go to Review as a Family would, and select the last page's Next.

    A Family reaches Review only through every page (#330), so Next checks any
    page not yet passed. When one of those has a problem, the Family stops on
    that page with its errors shown, exactly as Next shows them, instead of
    reaching Review; tests of Review-time checks then assert on those errors.
    Returns whether the last page's Next was selected, so such a test can say
    which it expects.
    """
    if not visit_every_page(page, required=False):
        return False
    page.get_by_role("button", name="Next", exact=True).click()
    return True


def unseen(locator):
    """True when sighted users cannot see ``locator``: hidden, or 1px and
    clipped for screen readers only (#295)."""
    return locator.evaluate("e => e.hidden || e.getBoundingClientRect().width <= 1")


# The one message a Submit refused with reload_required shows over the current
# form (#3371, #3464): nothing saved, why, and what to do. A form opened again
# in another tab is no refusal.
RELOADED = (
    "Your response was not saved, because the form was updated while you had it "
    "open. Please fill in the form again and submit."
)
# The message a Submit refused with review_required shows over the current
# form: the current form needs an answer the page did not ask for (#3464).
CHANGED = (
    "Your response was not saved, because the parish's records changed while you "
    "had the form open. Please fill in the form again and submit."
)
# The ended screen's line for what this page had (#3086, #3371).
UNSENT = "Answers you had not submitted were not saved."


def member_field(form, name):
    """Select by stable field name, independent of presentation ordering."""
    return next(
        field for field in form["members"][0]["fields"] if field["name"] == name
    )


def form_payload(*, testing=False):
    """The component fixture uses the same closed schema as the HTTP owner tests."""
    values = member(email="alex@example.org")
    return {
        "baseline": str(uuid4()),
        "testing": testing,
        "parish_name": "Sample Parish",
        "modules": ["census"],
        "ministries": None,
        "today": "2026-09-13",
        "family": {"mailingName": "Sample Family", "envelopeNumber": "123"},
        "household": {
            "fields": [
                {
                    "name": field.name,
                    "label": field.label,
                    "kind": field.kind.value,
                    "value": None if field.name == "email_opt_out" else blank_address(),
                    "available": False,
                    "changed": False,
                    "conflict": False,
                }
                for field in FORM_FIELDS
            ],
            "address_limits": dict(ADDRESS_LIMITS),
            "countries": country_choices(),
            "us_regions": sorted(us_regions()),
            "us_region_choices": us_region_choices(),
        },
        "members": [
            {
                "id": "3",
                "relationship": "Head",
                "request": None,
                "fields": [
                    {
                        "name": field.name,
                        "label": field.label,
                        "required": field.required,
                        "max_length": field.max_length,
                        "kind": field.kind.value,
                        "choices": list(field.choices),
                        "value": values[field.name],
                        "available": True,
                        "changed": False,
                        "conflict": False,
                    }
                    for field in MEMBER_FIELDS
                ],
            }
        ],
        "proposed_members": [],
        "max_proposed_members": 100,
        "new_member_fields": [
            {
                "name": field.name,
                "label": field.label,
                "required": field.required,
                "max_length": field.max_length,
                "kind": field.kind.value,
                "choices": list(field.choices),
                "value": "",
                "available": False,
                "changed": False,
                "conflict": False,
            }
            for field in MEMBER_FIELDS
        ],
        "additional_enabled": True,
        "additional_max_length": 5000,
        "additional_information": "",
        "card_answers": {"members": {}, "ministries": {}},
        "last_submitted_at": None,
        "last_submitted_display": None,
        "content": {"thank_you": "<p>Thank you for helping our parish.</p>"},
    }


def prepare(
    page,
    origin,
    *,
    testing=False,
    assisted=False,
    submit=None,
    form=None,
    load=None,
    presence=None,
    paused=False,
):
    """Capture boundary traffic; presence is explicitly answer-free and separate.

    The page loads the form as soon as it opens (#466), so every route must be
    in place before ``goto``: pass a fixed ``form`` or a ``load`` handler here
    rather than routing ``/family/form`` afterwards. ``assisted`` opens the
    page of a session Open form started (#3096), or, with a key of
    ``FORM_FAMILIES``, one that names that Family; ``presence`` is more of
    each beat's answer. With ``paused`` only the test lets time pass.
    """
    page.clock.install(time=NOW)
    if paused:
        page.clock.pause_at(NOW + timedelta(seconds=1))
    attempts = []

    def begin(route):
        """Record the automatic form load, then answer it."""
        attempts.append(route.request)
        if load:
            load(route)
        else:
            route.fulfill(json={"form": form or form_payload(testing=testing)})

    page.route("**/family/form", begin)
    beat = {"recorded": True} | (presence or {})
    page.route("**/family/presence", lambda route: route.fulfill(json=beat))
    if submit:
        page.route("**/family/submit", submit)
    page.goto(
        origin
        + "/family"
        + ("-assisted" if assisted else "")
        + (f"-{assisted}" if isinstance(assisted, str) else "")
        + ("-testing" if testing else "")
    )
    return attempts


@pytest.mark.parametrize("width", [320, 1280])
def test_no_change_flow_accessibility_mobile_and_no_draft_traffic(
    page, component_origin, axe_source, width
):
    """Next/back do not transmit answers; only definitive Submit sends the aggregate."""
    page.set_viewport_size({"width": width, "height": 900})
    submissions, failures = [], []
    page.on("pageerror", lambda error: failures.append(str(error)))

    def submit(route):
        """The confirmation boundary is the only place answers leave this tab."""
        submissions.append(route.request.post_data_json)
        route.fulfill(json={"accepted": True})

    attempts = prepare(page, component_origin, submit=submit)
    expect(page.get_by_label("First name (required)")).to_have_value("Alex")
    assert attempts[0].post_data_json == {}
    assert attempts[0].headers["x-csrftoken"] == "a" * 64
    assert page.locator(":focus").inner_text() == "Welcome"
    page.evaluate(axe_source)
    assert (
        page.evaluate("""async () => (await axe.run(document, {
        runOnly: {type: 'tag', values: ['wcag2a', 'wcag2aa', 'wcag21aa', 'wcag22aa']}
    })).violations.map(v => v.id)""")
        == []
    )
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    review(page)
    # Review shows the birth date in the parish format, not raw ISO, among the
    # person's details (#3088).
    expect(show(page, page.get_by_text("January 1, 1960"))).to_be_visible()
    assert "1960-01-01" not in page.locator("main").inner_text()
    page.get_by_role("button", name="Back to edit").click()
    assert len(attempts) == 1 and not submissions
    assert page.evaluate("localStorage.length + sessionStorage.length") == 0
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
    assert len(submissions) == 1
    assert submissions[0]["answers"]["members"]["3"]["first_name"] == "Alex"
    assert "alex@example.org" not in page.locator("body").inner_text()
    assert page.locator("#family-cancel").is_hidden()
    assert page.evaluate("localStorage.length + sessionStorage.length") == 0
    assert not failures


def test_testing_submits_without_acknowledgment_checkboxes(page, component_origin):
    """The Testing banner is the only mode notice: no entry page, no checkboxes."""
    submissions = []

    def submit(route):
        submissions.append(route.request.post_data_json)
        route.fulfill(json={"accepted": True})

    attempts = prepare(page, component_origin, testing=True, submit=submit)
    expect(page.get_by_text("Testing mode:", exact=False).first).to_be_visible()
    # The form opens straight away, without an entry page or a button to press.
    expect(page.locator("[data-step-link]").first).to_be_attached()
    expect(page.locator("#family-entry")).to_be_hidden()
    assert page.get_by_text("Test answers will not count").count() == 0
    assert page.locator("#testing-entry-ack, #testing-submit-ack").count() == 0
    assert attempts[0].post_data_json == {}
    review(page)
    assert page.locator("#family-confirmation input[type=checkbox]").count() == 0
    page.get_by_role("button", name="Submit test response").click()
    expect(page.get_by_role("heading", name="Thank you!", exact=True)).to_be_visible()
    assert "testing_acknowledged" not in submissions[0]["answers"]


def test_production_opens_the_form_without_a_click(page, component_origin):
    """#466: a Family arriving from an invitation sees the form, not a button."""
    attempts = prepare(page, component_origin)
    expect(page.locator("[data-step-link]").first).to_be_attached()
    expect(page.get_by_label("First name (required)")).to_have_value("Alex")
    # The entry panel is only the failure fallback; it never showed here.
    expect(page.locator("#family-entry")).to_be_hidden()
    assert page.get_by_role("button", name="Try again").count() == 0
    assert page.get_by_text("Testing mode:", exact=False).count() == 0
    assert [attempt.post_data_json for attempt in attempts] == [{}]


def thank_you_page(page, origin, testing):
    """Submit a response and return the thank-you page's content and banner."""
    prepare(
        page,
        origin,
        testing=testing,
        submit=lambda route: route.fulfill(json={"accepted": True}),
    )
    review(page)
    page.get_by_role(
        "button", name="Submit test response" if testing else "Submit to Sample Parish"
    ).click()
    expect(page.get_by_role("heading", name="Thank you!", exact=True)).to_be_visible()
    banner = page.get_by_text("Testing mode:", exact=False)
    if testing:
        expect(banner).to_be_visible()
    else:
        expect(banner).to_have_count(0)
    return page.locator("#family-flow").inner_html()


def test_testing_thank_you_page_matches_production(page, component_origin):
    """#289: only the Testing banner differs between the two thank-you pages."""
    testing = thank_you_page(page, component_origin, True)
    page.goto("about:blank")
    production = thank_you_page(page, component_origin, False)
    assert testing == production
    for gone in ("Test response complete", "has not been recorded", "Preview only"):
        assert gone not in testing


def test_refused_stale_submit_shows_the_current_form_and_says_why(
    page, component_origin
):
    """#3371: a refused Submit shows the current form; unsent edits are lost.

    The server refuses (409 review_required, with the current form) only when
    the current form needs an answer this one did not ask for. The page then
    holds the current form's values, not the Family's edit, and says why.
    Submitting again sends the current form's baseline.
    """
    submissions = []
    fresh = form_payload()
    fresh["baseline"] = "fresh-baseline"
    member_field(fresh, "first_name")["value"] = "New source first"
    member_field(fresh, "last_name")["value"] = "New source last"

    def submit(route):
        """Refuse the first Submit with the current form; accept the next."""
        submissions.append(deepcopy(route.request.post_data_json))
        if len(submissions) == 1:
            route.fulfill(status=409, json={"error": "review_required", "form": fresh})
        else:
            route.fulfill(json={"accepted": True})

    prepare(page, component_origin, submit=submit)
    show(page, page.get_by_label("First name (required)")).fill("My edit")
    review(page)
    page.get_by_role("button", name="Submit to Sample Parish").click()
    message = page.locator("#family-flow-message")
    expect(message).to_have_text(CHANGED)
    expect(message).to_be_visible()
    expect(show(page, page.get_by_label("First name (required)"))).to_have_value(
        "New source first"
    )
    expect(page.get_by_label("Last name (required)")).to_have_value("New source last")
    review(page)
    page.get_by_role("button", name="Submit to Sample Parish").click()
    expect(page.get_by_role("heading", name="Thank you!", exact=True)).to_be_visible()
    assert submissions[-1]["baseline"] == "fresh-baseline"
    assert (
        submissions[-1]["answers"]["members"]["3"]["first_name"] == "New source first"
    )


@pytest.mark.parametrize("width", [320, 390, 1366])
def test_thank_you_says_what_could_not_be_kept(
    page, component_origin, axe_source, width
):
    """#3371 put the answers onto a newer form, and each thing that could not
    be kept has its line in a warning notice. The page still has no recap
    (#3627), and draws nothing of a reply that carries a recap."""
    notes = [
        "Food pantry is no longer offered, so it isn't in your response.",
        "Second Sample is no longer listed in this household, so your changes "
        "for this person aren't in your response.",
    ]
    stored = {
        "pledge": {"annual_pledge": "130.00", "frequency": "monthly"},
        "joins": [{"member": "Alex Sample", "names": ["Altar servers"]}],
        "notes": notes,
    }
    page.set_viewport_size({"width": width, "height": 900})
    prepare(
        page,
        component_origin,
        submit=lambda route: route.fulfill(
            json={"accepted": True, "notes": notes, "recap": stored}
        ),
    )
    review(page)
    page.get_by_role("button", name="Submit to Sample Parish").click()
    expect(page.get_by_role("heading", name="Thank you!", exact=True)).to_be_visible()
    flow = page.locator("#family-flow")
    expect(flow.locator(".notice-success")).to_have_text(
        "Your response was submitted. You are now signed out."
    )
    # One closing line for them all, with the parish's number (#4292).
    call = (
        "If you want to change or ask about any of this, call the parish office at "
        "+1 (202) 555-0100."
    )
    expect(flow.locator(".notice-warning p")).to_have_text([*notes, call])
    expect(flow.locator(".family-recap")).to_have_count(0)
    shown = flow.inner_text()
    for words in ("Altar servers", "asked to join", "$130"):
        assert words not in shown
    # The notice never touches what follows it, the parish's text included.
    below = flow.locator(".notice-warning").evaluate(
        "e => parseFloat(getComputedStyle(e).marginBottom)"
    )
    assert below >= 8
    assert page.evaluate(
        "document.documentElement.scrollWidth <= document.documentElement.clientWidth"
    )
    page.evaluate(axe_source)
    violations = page.evaluate("async () => (await axe.run()).violations")
    assert [row["id"] for row in violations] == []


def test_expiry_erases_sensitive_form_and_never_submits(page, component_origin):
    """In-memory state and rendered fields are both discarded on session expiry."""
    submissions = []
    prepare(
        page, component_origin, submit=lambda route: submissions.append(route.request)
    )
    show(page, page.get_by_label("First name (required)")).fill("Private tab edit")
    page.clock.fast_forward(4 * 60 * 60 * 1000)
    # Neither Cancel remains: the bar's went with the editor, and the page's
    # own form is hidden itself (not just empty of a visible button).
    expect(page.get_by_role("button", name="Cancel and sign out")).to_have_count(0)
    expect(page.locator("#family-cancel")).to_have_attribute("hidden", "")
    assert page.locator("#member-3-first_name").count() == 0
    assert "Private tab edit" not in page.content()
    assert not submissions
    assert page.evaluate("localStorage.length + sessionStorage.length") == 0


def test_invalid_email_blur_and_answer_markup_stays_text(page, component_origin):
    """Browser validation blocks progression and answer values never become HTML."""
    prepare(page, component_origin)
    email = show(page, page.get_by_label("Email address (optional)"))
    email.fill("invalid")
    show(page, page.get_by_label("First name (required)")).fill(
        "<img src=x onerror=alert(1)>"
    )
    expect(email).to_have_attribute("aria-invalid", "true")
    assert not review(page)
    assert page.get_by_role("button", name="Submit to Sample Parish").count() == 0
    email.fill("valid@example.org")
    review(page)
    expect(
        show(
            page,
            page.get_by_role(
                "button", name="Submit to Sample Parish", include_hidden=True
            ),
        )
    ).to_be_visible()
    assert page.locator("#family-flow img").count() == 0
    assert "<img src=x onerror=alert(1)>" in page.locator("#family-flow").inner_text()


@pytest.mark.parametrize("in_flight", [False, True])
def test_accepted_submission_wins_over_local_expiry(page, component_origin, in_flight):
    """R1-03: the authoritative accepted result must survive a local timer race."""
    pending = []

    def submit(route):
        if in_flight:
            pending.append(route)
        else:
            route.fulfill(json={"accepted": True})

    prepare(page, component_origin, submit=submit)
    review(page)
    if in_flight:
        # Half a minute before the idle limit, which no keepalive moves: the
        # session ends here within the minute that a Submit may take (#3736).
        page.route("**/family/keepalive", lambda route: route.abort())
        page.clock.fast_forward(3_570_000)
    page.get_by_role("button", name="Submit to Sample Parish").click()
    if in_flight:
        expect(
            page.get_by_role("button", name="Submit to Sample Parish")
        ).to_be_disabled()
        for control in page.locator("[data-review-edit]").all():
            expect(control).to_be_disabled()
        page.clock.fast_forward(40_000)
        expect(page.locator("#session-expired")).to_be_visible()
        assert pending
        pending[0].fulfill(json={"accepted": True})
    expect(
        show(
            page,
            page.get_by_role(
                "heading", name="Thank you!", exact=True, include_hidden=True
            ),
        )
    ).to_be_visible()
    page.clock.fast_forward(5 * 60 * 60 * 1000)
    expect(
        show(
            page,
            page.get_by_role(
                "heading", name="Thank you!", exact=True, include_hidden=True
            ),
        )
    ).to_be_visible()
    assert page.locator("#session-warning").is_hidden()
    assert page.locator("#session-expired").is_hidden()
    assert "not been saved" not in page.locator("main").inner_text()


def test_disabled_additional_data_cannot_be_replayed_from_old_response(
    page, component_origin
):
    """R1-04/05: tolerate old hidden text without sending a disabled answer."""
    form = form_payload()
    form["additional_enabled"] = False
    form["additional_information"] = "Old text that is no longer enabled"
    submissions = []
    prepare(page, component_origin, form=form)

    def submit(route):
        submissions.append(route.request.post_data_json)
        route.fulfill(json={"accepted": True})

    page.route("**/family/submit", submit)
    # The form loads on its own (#466); wait for it before checking absence.
    expect(page.locator("[data-step-link]").first).to_be_attached()
    assert page.locator("#additional-information").count() == 0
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
    assert submissions[0]["answers"]["additional_information"] == ""


@pytest.mark.parametrize("error", ["validation", "review_required"])
def test_expiry_after_definite_rejection_warns_changes_were_not_saved(
    page, component_origin, error
):
    """Only an indeterminate/in-flight request uses the ambiguous status warning."""
    payload = {
        "error": error,
        "form": form_payload(),
        "fields": {"members.3.first_name": "Enter a valid name."},
    }
    prepare(
        page,
        component_origin,
        submit=lambda route: route.fulfill(status=409, json=payload),
    )
    review(page)
    page.get_by_role("button", name="Submit to Sample Parish").click()
    # The refusal has arrived: a Submit still on its way when the clock moves
    # would pass its own limit of a minute and be uncertain (#3736).
    expect(page.locator("#family-flow-message")).to_contain_text(
        "Please correct" if error == "validation" else CHANGED
    )
    page.clock.fast_forward(3_700_000)
    expect(page.locator("#session-expired")).to_contain_text(UNSENT)
    expect(page.get_by_text("check your last submission time")).to_be_hidden()


@pytest.mark.parametrize("retry", ["forbidden", "validation"])
def test_uncertain_submit_survives_a_definitely_rejected_retry(
    page, component_origin, retry
):
    """A rejected retry cannot prove that the earlier lost response did not commit."""
    calls = []

    def respond(route):
        """Model a lost first reply followed by one definitely rejected request."""
        calls.append(True)
        if len(calls) == 1:
            route.abort()
        elif retry == "forbidden":
            route.fulfill(status=403, body="Forbidden")
        else:
            route.fulfill(
                status=400,
                json={
                    "error": "validation",
                    "fields": {"members.3.first_name": "Review the name."},
                },
            )

    prepare(page, component_origin, submit=respond)
    review(page)
    page.get_by_role("button", name="Submit to Sample Parish").click()
    expect(page.locator("#family-flow-message")).to_contain_text("could not confirm")
    page.get_by_role("button", name="Submit to Sample Parish").click()
    if retry == "validation":
        # Refused, not abandoned at a Submit's own limit (#3736).
        expect(page.locator("#family-flow-message")).to_contain_text("Please correct")
        page.clock.fast_forward(3_700_000)
    expect(page.locator("#session-expired")).to_contain_text(
        "check your last submission time"
    )
    expect(page.get_by_text(UNSENT)).to_be_hidden()


@pytest.mark.parametrize("testing", [True, False])
def test_form_load_failure_offers_a_retry(page, component_origin, testing):
    """Both modes open the form themselves; a failed load shows Try again (#466)."""
    attempts = []

    def load(route):
        """Fail the first automatic load, then return the form."""
        attempts.append(route.request)
        if len(attempts) == 1:
            route.fulfill(status=503, body="unavailable", content_type="text/plain")
        else:
            route.fulfill(json={"form": form_payload(testing=testing)})

    prepare(page, component_origin, testing=testing, load=load)
    retry = page.get_by_role("button", name="Try again")
    expect(retry).to_be_visible()
    expect(page.locator("#family-flow-message")).to_contain_text("couldn't be loaded")
    # The screen still has exactly one h1, saying what happened (#2648, #3086)...
    title = page.get_by_role("heading", level=1)
    expect(title).to_have_count(1)
    expect(title).to_have_text("The form didn't load")
    retry.click()
    expect(page.locator("[data-step-link]").first).to_be_attached()
    expect(page.locator("#family-entry")).to_be_hidden()
    # ...and the loaded form's first page brings its own instead.
    expect(title).to_have_count(1)
    expect(title).to_have_text("Welcome")
    assert len(attempts) == 2


@pytest.mark.parametrize("testing", [True, False])
def test_session_timeout_shows_one_notice_under_the_testing_banner(
    page, component_origin, testing
):
    """One red notice with one working sign-in link; Testing banner on top."""
    prepare(page, component_origin, testing=testing)
    expect(page.locator("[data-step-link]").first).to_be_attached()
    page.clock.fast_forward(3_700_000)
    notice = page.locator("#session-expired")
    expect(notice).to_be_visible()
    expect(notice).to_contain_text("after an hour without activity")
    links = page.get_by_role("link", name="Sign in again")
    expect(links).to_have_count(1)
    expect(links).to_have_attribute("href", "/")
    expect(page.locator("#family-flow-message")).to_be_hidden()
    assert page.locator("#session-warning").is_hidden()
    # The emptied screen keeps exactly one h1, saying so (#2648, #3086).
    title = page.get_by_role("heading", level=1)
    expect(title).to_have_count(1)
    expect(title).to_have_text("Your session has ended")
    banner = page.get_by_text("Testing mode:", exact=False)
    if testing:
        # The Testing banner comes before (above) the session notice.
        assert banner.evaluate(
            "(b, n) => Boolean(b.compareDocumentPosition(n) &"
            " Node.DOCUMENT_POSITION_FOLLOWING)",
            notice.element_handle(),
        )
        assert banner.bounding_box()["y"] < notice.bounding_box()["y"]
        # ...and above the page title, as in the Admin portal.
        assert banner.bounding_box()["y"] < title.bounding_box()["y"]
    else:
        expect(banner).to_have_count(0)


def test_a_server_ended_session_notice_stays_shown(page, component_origin):
    """A 403 ends the session before the timer; later timer ticks keep it."""
    prepare(
        page,
        component_origin,
        submit=lambda route: route.fulfill(status=403, body="Forbidden"),
    )
    review(page)
    page.get_by_role("button", name="Submit to Sample Parish").click()
    notice = page.locator("#session-expired")
    expect(notice).to_be_visible()
    page.clock.fast_forward(20_000)
    expect(notice).to_be_visible()
    expect(page.get_by_role("link", name="Sign in again")).to_have_count(1)


@pytest.mark.parametrize("endpoint", ["presence", "keepalive"])
def test_a_refused_beat_ends_the_tab_at_once(page, component_origin, endpoint):
    """A 403 from presence or keepalive shows the ended notice without a Submit.

    The server refuses both once it has ended the session, for example when
    the Staff user who opened it through Open form loses Open form (#3036).
    The tab shows the standard notice and empties the form at once, keeps it
    shown, and sends no more keepalives; presence keeps beating, since a
    refused beat is what records the end server-side.
    """
    prepare(page, component_origin)
    field = show(page, page.get_by_label("First name (required)"))
    field.fill("My edit")
    refused = []

    def refuse(route):
        """Answer as the server does for an ended Family session."""
        refused.append(route.request)
        route.fulfill(status=403, body="Forbidden")

    # Registered after prepare(), so this route wins over its presence route.
    page.route(f"**/family/{endpoint}", refuse)
    notice = page.locator("#session-expired")
    expect(notice).to_be_hidden()
    # The next presence beat is due in 30 seconds; the edit above makes the
    # next keepalive due five minutes after the page opened.
    page.clock.fast_forward(6 * 60 * 1000 if endpoint == "keepalive" else 31_000)
    recorded(page, refused, 1)
    expect(notice).to_be_visible()
    expect(notice).to_contain_text(UNSENT)
    expect(page.get_by_label("First name (required)")).to_have_count(0)
    expect(page.locator("#session-warning")).to_be_hidden()
    expect(page.get_by_role("link", name="Sign in again")).to_have_count(1)
    page.clock.fast_forward(6 * 60 * 1000)
    expect(notice).to_be_visible()
    if endpoint == "presence":
        recorded(page, refused, 2)
    else:
        page.wait_for_timeout(500)
        assert len(refused) == 1


def without_phone(route):
    """The page as the server draws it for a parish with no phone: the words
    that its messages take for whom to tell name no number."""
    answer = route.fetch()
    body, changed = re.subn(
        r'(<template id="family-whom">)call the parish office at .*?(</template>)',
        r"\1contact the parish office\2",
        answer.text(),
    )
    assert changed == 1
    route.fulfill(response=answer, body=body)


def test_a_parish_without_a_phone_is_still_named_as_whom_to_contact(
    page, component_origin
):
    """#3317: no number, so no "call ... at" with nothing after it."""
    page.route("**/family", without_phone)
    prepare(page, component_origin, submit=lambda route: route.abort())
    review(page)
    page.get_by_role("button", name="Submit to Sample Parish").click()
    expect(page.locator("#family-flow-message")).to_contain_text(
        "If it keeps happening, contact the parish office."
    )


def test_temporary_outage_on_submit_keeps_answers_and_is_not_uncertain(
    page, component_origin
):
    """#315 M3: a JSON 503 refusal is definite, not a possibly lost submission."""
    prepare(
        page,
        component_origin,
        submit=lambda route: route.fulfill(
            status=503, json={"error": "temporarily_unavailable"}
        ),
    )
    show(page, page.get_by_label("First name (required)")).fill("My edit")
    review(page)
    page.get_by_role("button", name="Submit to Sample Parish").click()
    message = page.locator("#family-flow-message")
    expect(message).to_contain_text("could not be submitted")
    expect(message).to_contain_text("Your answers are still on this page")
    expect(message).to_contain_text("call the parish office at +1 (202) 555-0100")
    expect(message).to_be_in_viewport(ratio=1)
    assert "could not confirm" not in message.inner_text()
    assert "My edit" in page.locator("main").inner_text()
    # A later expiry must not suggest that the refused Submit may have landed.
    page.clock.fast_forward(3_700_000)
    expect(page.locator("#session-expired")).to_contain_text(UNSENT)
    expect(page.get_by_text("check your last submission time")).to_be_hidden()


def test_two_tabs_the_first_accepted_submit_signs_the_other_out(page, component_origin):
    """#3371 (Administrator, 2026-12-19): the browser's side of two tabs.

    A small fake server stands in for the rule the PostgreSQL tests pin: each
    form load issues a new baseline and leaves the earlier ones open, a Submit
    of any of them is accepted, and the first accepted Submit ends the shared
    session, after which every request gets 403. So this checks only what the
    tabs send and show: the older tab sends its own baseline and edit and is
    thanked, and the other tab, still open, then shows the ended screen that
    says a response may have been submitted elsewhere and this page was not.
    """
    issued, submissions, ended = [], [], []

    def load(route):
        """Issue a fresh baseline; the earlier ones stay open."""
        if ended:
            route.fulfill(status=403, body="Forbidden")
            return
        form = form_payload()
        issued.append(form["baseline"])
        route.fulfill(json={"form": form})

    def submit(route):
        """Accept a baseline this session was issued, then end the session."""
        body = route.request.post_data_json
        submissions.append(body)
        if ended:
            route.fulfill(status=403, body="Forbidden")
        elif body["baseline"] in issued:
            ended.append(True)
            route.fulfill(json={"accepted": True})
        else:
            route.fulfill(status=409, json={"error": "reload_required"})

    def presence(route):
        """Answer-free presence, refused once the session has ended."""
        if ended:
            route.fulfill(status=403, body="Forbidden")
        else:
            route.fulfill(json={"recorded": True})

    context = page.context
    context.route("**/family/form", load)
    context.route("**/family/submit", submit)
    context.route("**/family/presence", presence)
    page.clock.install(time=NOW)
    page.goto(component_origin + "/family")
    show(page, page.get_by_label("First name (required)")).fill("My edit")
    # The Family opens the form again in a second tab of the same session.
    second = context.new_page()
    second.clock.install(time=NOW)
    second.goto(component_origin + "/family")
    show(second, second.get_by_label("First name (required)")).fill("Second edit")
    assert len(issued) == 2
    # The older tab submits first, and is accepted.
    page.bring_to_front()
    review(page)
    page.get_by_role("button", name="Submit to Sample Parish").click()
    expect(page.get_by_role("heading", name="Thank you!", exact=True)).to_be_visible()
    assert [body["baseline"] for body in submissions] == issued[:1]
    assert submissions[0]["answers"]["members"]["3"]["first_name"] == "My edit"
    # The newer tab, still open, finds the browser signed out at its Submit.
    second.bring_to_front()
    review(second)
    second.get_by_role("button", name="Submit to Sample Parish").click()
    notice = second.locator("#session-expired")
    expect(notice).to_be_visible()
    expect(notice).to_contain_text(
        "A response may have been submitted, or you may have signed out or signed "
        "in again, in another tab or window. Sign in again to see what was saved "
        "and change it."
    )
    expect(notice).to_contain_text(UNSENT)
    expect(second.get_by_text("check your last submission time")).to_be_hidden()
    expect(second.get_by_role("link", name="Sign in again")).to_have_count(1)
    assert [body["baseline"] for body in submissions] == issued
    assert len(issued) == 2 and len(ended) == 1


def test_replaced_baseline_shows_the_changed_records(page, component_origin):
    """#3371: after reload_required the page shows the current records.

    A website update changed the form, and the records changed too: the
    Family's unsent edit is lost and every field shows the current value.
    """
    loads = []

    def load(route):
        """First the original form, then one with changed source names."""
        form = form_payload()
        if loads:
            member_field(form, "first_name")["value"] = "New source first"
            member_field(form, "last_name")["value"] = "New source last"
        loads.append(form["baseline"])
        route.fulfill(json={"form": form})

    prepare(
        page,
        component_origin,
        submit=lambda route: route.fulfill(
            status=409, json={"error": "reload_required"}
        ),
        load=load,
    )
    show(page, page.get_by_label("First name (required)")).fill("My edit")
    review(page)
    page.get_by_role("button", name="Submit to Sample Parish").click()
    message = page.locator("#family-flow-message")
    expect(message).to_have_text(RELOADED)
    # The message takes focus, in place, so it is heard and seen (#3464).
    expect(message).to_be_focused()
    assert len(loads) == 2
    expect(show(page, page.get_by_label("First name (required)"))).to_have_value(
        "New source first"
    )
    expect(page.get_by_label("Last name (required)")).to_have_value("New source last")
