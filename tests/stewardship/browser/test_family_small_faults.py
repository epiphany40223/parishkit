"""A year typed with two digits, a pasted phone number, a person taken off again.

The real Family form and scripts, with its answers caught (#4010; the
parishioner-portal spec, "Family census" and "Proposed Members").
"""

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
