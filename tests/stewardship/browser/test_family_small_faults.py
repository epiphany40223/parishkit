"""A year typed with two digits, a phone number as it is sent, a person taken off again.

The real Family form and scripts, with its answers caught (#4010, #4448; the
parishioner-portal spec, "Family census" and "Proposed Members").
"""

import re

import pytest

from .test_family_response import (
    answer,
    expect,
    form_payload,
    household,
    member_field,
    review,
    show,
)
from .test_member_census import start
from .test_member_requests import capture, fill_new
from .waits import eventually

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)

FULL_YEAR = "Type all four digits of the year (1900 or later)."


def birth(page, member="3"):
    """A Member's birth date, shown."""
    return show(page, page.locator(f"#member-{member}-birth_date"))


def said(page, member="3", name="birth_date"):
    """The error line of a Member's date."""
    return page.locator(f"#member-{member}-{name}-inline-error")


def send(page):
    """Submit from Review, and wait for the thanks."""
    page.get_by_role("button", name="Submit to Sample Parish").click()
    expect(page.get_by_role("heading", name="Thank you!")).to_be_visible()


@pytest.mark.parametrize("new", [False, True], ids=["Member", "new Member"])
def test_a_birth_year_of_two_digits_is_refused(page, component_origin, new):
    """At the field, in one line; the whole year then goes through."""
    sent = []
    start(page, component_origin, submit=capture(sent))
    member = fill_new(page) if new else "3"
    if new:
        show(page, page.locator(f"#member-{member}-birth_date-unknown")).uncheck()
    birth(page, member).fill("0085-01-02")
    birth(page, member).blur()
    expect(said(page, member)).to_have_text(FULL_YEAR)
    assert not review(page)
    expect(birth(page, member)).to_be_focused()
    birth(page, member).fill("1900-01-01")
    birth(page, member).blur()
    expect(said(page, member)).to_be_hidden()
    assert review(page)
    send(page)
    people = sent[0]["proposed_members" if new else "members"]
    assert people[member]["birth_date"] == "1900-01-01"


def test_parishsofts_own_old_date_stands_until_it_is_changed(page, component_origin):
    """Even one that no Family could type; typed back, it stands again."""
    form = form_payload()
    member_field(form, "birth_date")["value"] = "0085-01-02"
    sent = []
    start(page, component_origin, form=form, submit=capture(sent))
    birth(page).fill("0086-01-02")
    birth(page).blur()
    expect(said(page)).to_have_text(FULL_YEAR)
    birth(page).fill("0085-01-02")
    birth(page).blur()
    expect(said(page)).to_be_hidden()
    assert review(page)
    send(page)
    assert sent[0]["members"]["3"]["birth_date"] == "0085-01-02"


def test_an_earlier_answer_with_such_a_date_is_asked_for_again(page, component_origin):
    """The form opens, stops at the date, and goes on once it is right."""
    form = form_payload()
    member_field(form, "birth_date").update(value="0085-01-02", changed=True)
    sent = []
    start(page, component_origin, form=form, submit=capture(sent))
    assert not review(page)
    expect(birth(page)).to_be_focused()
    expect(said(page)).to_have_text(FULL_YEAR)
    birth(page).fill("1985-01-02")
    assert review(page)
    send(page)
    assert sent[0]["members"]["3"]["birth_date"] == "1985-01-02"


def test_an_earlier_proposed_person_with_such_a_date_is_asked_too(
    page, component_origin
):
    """A person added in an earlier answer has no parish record to stand on."""
    form = form_payload()
    member = "00000000-0000-4000-8000-000000000001"
    member_field(form, "birth_date")["value"] = "0085-01-02"
    form["proposed_members"] = [
        {
            "id": member,
            "relationship": "Proposed household member",
            "fields": [
                field | {"changed": True} for field in form["members"][0]["fields"]
            ],
        }
    ]
    member_field(form, "birth_date")["value"] = "1980-01-02"
    sent = []
    start(page, component_origin, form=form, submit=capture(sent))
    assert not review(page)
    expect(birth(page, member)).to_be_focused()
    expect(said(page, member)).to_have_text(FULL_YEAR)
    birth(page, member).fill("1985-01-02")
    assert review(page)
    send(page)
    assert sent[0]["proposed_members"][member]["birth_date"] == "1985-01-02"


def test_a_death_date_is_checked_once_it_is_typed(page, component_origin):
    """A computer reports a change for every digit of the year: none of them
    is an error yet. Left at year 25, the date is refused."""
    sent = []
    start(page, component_origin, submit=capture(sent))
    household(page, "deceased_status")
    date = show(page, page.locator("#member-3-death_date"))
    for value in ("0002-03-04", "0025-03-04"):
        date.fill(value)
        date.dispatch_event("change")
        expect(said(page, name="death_date")).to_be_hidden()
    date.blur()
    expect(said(page, name="death_date")).to_have_text(FULL_YEAR)
    assert not review(page)
    expect(date).to_be_focused()
    date.fill("2025-03-04")
    assert review(page)
    send(page)
    assert sent[0]["members"]["3"]["death_date"] == "2025-03-04"


@pytest.mark.parametrize(
    "pasted,shown",
    [
        (
            "\u202d+1\u00a0(202)\u00a0555\u20110199\u202c",
            "+1 (202) 555-0199",
        ),
        ("\u202a+44\u00a020 8366 1177\u202c", "+44 20 8366 1177"),
    ],
    ids=["here", "abroad"],
)
def test_a_pasted_phone_number_is_read_as_it_looks(
    page, component_origin, pasted, shown
):
    """An iPhone's Contacts puts direction marks round a number."""
    sent = []
    start(page, component_origin, submit=capture(sent))
    phone = show(page, page.locator("#member-3-mobile_phone"))
    phone.fill(pasted)
    phone.blur()
    expect(phone).to_have_value(shown)
    expect(said(page, name="mobile_phone")).to_be_hidden()
    assert review(page)
    send(page)
    assert sent[0]["members"]["3"]["mobile_phone"].isascii()


def redraw(page):
    """To Review and back, which draws every page's fields again."""
    assert review(page)
    page.go_back()
    expect(page.locator("[data-page]").first).to_be_attached()


@pytest.mark.parametrize("again", [False, True], ids=["at once", "redrawn"])
@pytest.mark.parametrize("new", [False, True], ids=["Member", "new Member"])
@pytest.mark.parametrize("name", ["mobile_phone", "home_phone", "work_phone"])
def test_a_changed_phone_is_sent_as_the_form_shows_it(
    page, component_origin, name, new, again
):
    """#4448: in the field, on Review and in the answer, one text, whether or not
    the page was drawn again in between."""
    sent = []
    start(page, component_origin, submit=capture(sent))
    member = fill_new(page) if new else "3"
    phone = show(page, page.locator(f"#member-{member}-{name}"))
    phone.press_sequentially("5025550122")
    phone.blur()
    expect(phone).to_have_value("+1 (502) 555-0122")
    if again:
        redraw(page)
        expect(phone).to_have_value("+1 (502) 555-0122")
    assert review(page)
    expect(page.locator(".review-box").get_by_text("+1 (502) 555-0122")).to_have_count(
        1
    )
    send(page)
    people = sent[0]["proposed_members" if new else "members"]
    assert people[member][name] == "+1 (502) 555-0122"


@pytest.mark.parametrize("again", [False, True], ids=["at once", "redrawn"])
@pytest.mark.parametrize(
    ("typed", "sent_as"),
    [
        ("502-555-0122 x123", "502-555-0122 x123"),
        ("+44 (20) 8366 1177", "+44 (20) 8366 1177"),
        # Left alone, or typed in another spelling: ParishSoft's own.
        (None, "202.555.0123"),
        ("+1 202 555 0123", "202.555.0123"),
        ("", ""),
    ],
    ids=["extension", "abroad", "untouched", "the same", "removed"],
)
def test_any_other_phone_is_sent_as_it_was(
    page, component_origin, typed, sent_as, again
):
    """A US number alone is formatted (#4448); and only a change is one."""
    form = form_payload()
    member_field(form, "mobile_phone").update(value="202.555.0123", available=True)
    sent = []
    start(page, component_origin, form=form, submit=capture(sent))
    phone = show(page, page.locator("#member-3-mobile_phone"))
    if typed is not None:
        phone.fill(typed)
    phone.focus()
    phone.blur()
    mark = "" if sent_as == "202.555.0123" else re.compile("Updated")
    expect(page.locator("#member-3-mobile_phone-status")).to_have_text(mark)
    if again:
        redraw(page)
    assert review(page)
    send(page)
    assert sent[0]["members"]["3"]["mobile_phone"] == sent_as


@pytest.mark.parametrize("typed", ["555-0122", "502 555 0122 or work"])
def test_a_phone_that_cannot_be_read_is_still_refused(page, component_origin, typed):
    """It stays in the field as typed, with the reason (#4448)."""
    start(page, component_origin)
    phone = show(page, page.locator("#member-3-mobile_phone"))
    phone.fill(typed)
    phone.blur()
    expect(phone).to_have_value(typed)
    expect(said(page, name="mobile_phone")).to_contain_text("Enter a complete")
    assert not review(page)
    expect(phone).to_be_focused()


@pytest.mark.parametrize("added", [1, 2])
def test_removing_people_stays_beside_their_pages(page, component_origin, added):
    """The page before each shows, from its heading; the browser's Back then
    leads to no removed page, nor to Welcome."""
    start(page, component_origin)
    names = [fill_new(page) for _ in range(added)]
    shown = page.locator("[data-page]:not([hidden])")
    while names:
        gone = page.locator(f"#member-section-{names.pop()}")
        show(
            page,
            gone.get_by_role(
                "button", name="Remove proposed member", include_hidden=True
            ),
        ).click()
        answer(page)
        before = f"member-{names[-1]}" if names else "member-3"
        expect(shown).to_have_attribute("data-page", before)
        expect(shown.get_by_role("heading", level=1)).to_be_focused()
        assert page.evaluate("history.state.familyPage") == before
    expect(shown.get_by_role("button", name="Add a household member")).to_be_visible()
    page.evaluate(
        "() => { window.wentBack = 0;"
        " addEventListener('popstate', () => { window.wentBack += 1; }); }"
    )
    for presses in range(1, added + 1):
        page.go_back()
        eventually(page, f"() => window.wentBack === {presses}")
        expect(shown).to_have_attribute("data-page", "member-3")


@pytest.mark.parametrize("asked", ["remove", "sign out"])
def test_back_closes_the_question_open_over_a_page(page, component_origin, asked):
    """The question belongs to the page it was asked on (#4468): Back shows the
    page before without it, from its heading, and answers no."""
    start(page, component_origin)
    added = fill_new(page)
    shown = page.locator("[data-page]:not([hidden])")
    remove = page.locator(f"#member-section-{added}").get_by_role(
        "button", name="Remove proposed member", include_hidden=True
    )
    show(page, remove)
    leave = page.get_by_role("button", name="Cancel and sign out")
    opener = remove if asked == "remove" else leave
    opener.click()
    question = page.locator("#family-dialog")
    expect(question).to_be_visible()
    # The close event comes later than the closing; the form hears it first.
    question.evaluate(
        "(dialog) => dialog.addEventListener('close', () => { window.heard = true; })"
    )
    page.go_back()
    expect(shown).not_to_have_attribute("data-page", f"member-{added}")
    expect(question).to_be_hidden()
    eventually(page, "() => window.heard === true")
    expect(shown.get_by_role("heading", level=1)).to_be_focused()
    # The person is still there, and the question can be asked again.
    show(page, remove)
    opener.click()
    answer(page, yes=False)
    expect(shown).to_have_attribute("data-page", f"member-{added}")
