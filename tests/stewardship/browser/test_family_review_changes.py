"""The Family form's Review has one pattern for every section (#3088).

What the Family told us, a census change, a Ministry, a pledge or a note, is
always shown in one box at the start of its section, drawn from the answers
Submit sends. What they left alone is behind Show unchanged details, which
opens in place.
"""

import pytest

from ..census_factory import address, member
from .test_components import axe_violations
from .test_family_ministry import ministry_form
from .test_family_pages import paged_form
from .test_family_remaining_pages import at_end, pledge
from .test_family_response import (
    answer,
    expect,
    household,
    member_field,
    prepare,
    review,
    show,
)
from .waits import painted

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)

# The summary as read: each heading with its lines, [term, value, old value].
# Each section in order: its name, then the rows in its box as [term, value,
# note], or the words in the box's place when the Family told us nothing.
SECTIONS = """() => [...document.querySelectorAll(".review-panel")].map((panel) => {
  const box = panel.querySelector(":scope > .review-box");
  const none = panel.querySelector(":scope > .review-none");
  const rows = [];
  let term = "";
  for (const part of box ? box.querySelector("dl").children : []) {
    if (part.tagName === "DT") term = part.textContent;
    else {
      const note = part.querySelector(".review-note");
      rows.push([term, part.firstChild.textContent, note ? note.textContent : ""]);
    }
  }
  return [panel.querySelector("h2").textContent, box ? rows : none.textContent];
})"""

# The sections with unchanged details, and whether they are open.
OPENED = """() => [...document.querySelectorAll(".review-details")].map((details) => [
  details.closest(".review-panel").querySelector("h2").textContent, details.open])"""

# The terms the details hold that the same section's box has too: none.
TWICE = """() => [...document.querySelectorAll(".review-panel")].flatMap((panel) => {
  const terms = (part) => [...panel.querySelectorAll(part + " dt")]
    .map((e) => e.textContent);
  const boxed = new Set(terms(".review-box"));
  return terms(".review-details").filter((term) => boxed.has(term));
})"""

NONE = "No changes"
PLEDGE = ["Financial stewardship", [["Your 2055 pledge", "$0", ""]]]
NO_NOTE = ["Additional information", "No note"]


def every_size(test):
    """The phone and laptop widths, in both schemes."""
    test = pytest.mark.parametrize("scheme", ["light", "dark"])(test)
    return pytest.mark.parametrize("width", [320, 390, 1366])(test)


def family_of_three():
    """Three people with usual parish records, every part of the form on."""
    form = paged_form()
    home, opt_out = form["household"]["fields"][:2]
    home.update(value=address(), available=True)
    opt_out.update(value=False, available=True)
    first = form["members"][0]
    for identifier, name in (("4", "Jordan"), ("5", "Riley")):
        values = member(first_name=name, email=f"{name.lower()}@example.org")
        form["members"].append(
            first
            | {
                "id": identifier,
                "fields": [
                    field | {"value": values[field["name"]]}
                    for field in first["fields"]
                ],
            }
        )
    form["ministries"]["members"].update(
        {
            "4": {"current": [4, 9], "join": [], "leave": []},
            "5": {"current": [], "join": [], "leave": []},
        }
    )
    form["service"] = {
        "talent_options": [],
        "members": {key: {"cannot_serve": False} for key in ("3", "4", "5")},
        "proposed_members": {},
    }
    return form


def person_field(form, person, name):
    """One field of the person at this place in the household."""
    fields = form["members"][person]["fields"]
    return next(field for field in fields if field["name"] == name)


def open_form(page, origin, form, *, width=390, scheme="light"):
    """Open ``form``; returns (what is submitted, page errors), both live."""
    page.emulate_media(color_scheme=scheme)
    page.set_viewport_size({"width": width, "height": 844})
    sent, errors = [], []
    page.on("pageerror", lambda error: errors.append(str(error)))

    def submit(route):
        sent.append(route.request.post_data_json["answers"])
        route.fulfill(json={"accepted": True})

    prepare(page, origin, form=form, submit=submit)
    return sent, errors


def send(page):
    """Press Submit and wait for the thank-you page."""
    page.get_by_role("button", name="Submit to Sample Parish").click()
    expect(page.get_by_role("heading", name="Thank you!", exact=True)).to_be_visible()


def clean(page, axe_source):
    """Nothing runs past the side, and axe finds nothing."""
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    at_end(page)
    assert axe_violations(page, axe_source) == []


def join(page, person, ministry):
    """Open ``person``'s Ministry choices and tick (or untick) a join."""
    choices = page.locator(f"#member-{person}-ministry-details .ministry-join")
    box = choices.locator(f"#ministry-{person}-join-{ministry}")
    show(page, choices)
    if not box.count():
        choices.locator("summary").click()
    box.click()


@every_size
def test_no_changes_and_the_details_open_in_place(
    page, component_origin, axe_source, width, scheme
):
    """An untouched form says so in every section alike, and Show unchanged
    details moves nothing above it."""
    sent, errors = open_form(
        page, component_origin, family_of_three(), width=width, scheme=scheme
    )
    pledge(page, "0")
    assert review(page)
    people = ["Alex Sample", "Jordan Sample", "Riley Sample"]
    closed = ["Family information", *people]
    assert page.evaluate(SECTIONS) == [
        *([name, NONE] for name in closed),
        PLEDGE,
        NO_NOTE,
    ]
    assert page.evaluate(OPENED) == [[name, False] for name in closed]
    for name in closed:
        expect(page.get_by_role("button", name=f"Edit {name}")).to_be_visible()
    clean(page, axe_source)

    # By keyboard, on the middle person: focus stays and nothing above moves.
    panel = page.locator(".review-panel", has_text="Jordan Sample")
    row = panel.locator("summary")
    assert row.evaluate("e => e.getBoundingClientRect().height") >= 44
    email = panel.get_by_text("jordan@example.org")
    expect(email).to_be_hidden()
    assert " ".join(row.inner_text().split()) == (
        "Show unchanged details for Jordan Sample"
    )
    # No word breaks, on the narrowest phone either.
    words = row.locator(":scope > span").evaluate(
        """e => { const range = document.createRange();
          range.selectNodeContents(e.querySelector(".review-show"));
          return range.getClientRects().length; }"""
    )
    assert words == 1
    row.focus()
    painted(page)
    place = "e => [e.getBoundingClientRect().top, scrollY]"
    before = row.evaluate(place)
    page.keyboard.press("Enter")
    expect(email).to_be_visible()
    expect(row).to_be_focused()
    painted(page)
    after = row.evaluate(place)
    assert all(abs(new - old) < 0.75 for new, old in zip(after, before, strict=True))
    assert " ".join(row.inner_text().split()) == (
        "Hide unchanged details for Jordan Sample"
    )
    clean(page, axe_source)
    page.keyboard.press("Space")
    expect(email).to_be_hidden()

    # The household's details are closed and opened like a person's.
    page.locator(".review-details > summary").first.click()
    expect(page.get_by_text("Parish emails", exact=True)).to_be_visible()
    expect(page.get_by_text("Send them", exact=True)).to_be_visible()
    expect(page.get_by_text("Opt out")).to_have_count(0)

    # Submit is never inside the details, and is at hand.
    expect(page.get_by_role("button", name="Submit to Sample Parish")).to_be_visible()
    assert (
        page.locator(
            ".review-details :is(input, select, button, .notice, .error)"
        ).evaluate_all("nodes => nodes.length")
        == 0
    )
    send(page)
    assert sent[0]["family"]["email_opt_out"] is False
    assert errors == []


@every_size
def test_each_change_is_in_its_own_section(
    page, component_origin, axe_source, width, scheme
):
    """Every kind of change made in this visit, the old value beside it."""
    form = family_of_three()
    for person in (0, 1):
        person_field(form, person, "middle_name")["value"] = "Lee"
    sent, errors = open_form(page, component_origin, form, width=width, scheme=scheme)
    show(page, page.locator("#cannot-attend")).check()
    show(page, page.locator("#family-home_address-line1")).fill("9 New Road")
    page.locator("#family-email_opt_out").check()
    show(page, page.locator("#member-3-email")).fill("alex.new@example.org")
    page.locator("#member-3-mobile_phone").fill("502 555 0101")
    # Cleared, and only spaces: both are sent as empty.
    show(page, page.locator("#member-3-middle_name")).fill("")
    join(page, "3", 9)
    show(page, page.locator("#member-4-middle_name")).fill("  ")
    show(page, page.locator("#member-4-email")).fill("jordan.new@example.org")
    show(page, page.locator("#service-4-cannot-serve")).check()
    household(page, "deceased_status", member="5")
    page.locator("#member-5-death_date").fill("2026-01-02")
    page.get_by_role("button", name="Add a household member").click()
    added = page.locator("[data-page]:not([hidden])")
    for name, value in (("first_name", "Sam"), ("last_name", "Sample")):
        added.locator(f"[id$=-{name}]").fill(value)
    added.locator("[id$=-birth_date]").fill("2020-02-03")
    added.locator("select[id$=-gender]").select_option("Unspecified")
    added.locator("[id$=-language-choice]").select_option("English")
    pledge(page)
    show(page, page.get_by_label("Additional information (optional)")).fill("Hello")
    assert review(page)
    old = "123 Sample Street, Louisville, KY, 40223, United States"
    assert page.evaluate(SECTIONS) == [
        [
            "Attending Mass",
            [["Limitations", "Cannot attend Mass or prayer services", ""]],
        ],
        [
            "Family information",
            [
                [
                    "Home address",
                    old.replace("123 Sample Street", "9 New Road"),
                    "Was: " + old,
                ],
                [
                    "Parish emails",
                    "Don't send them. Emails about this campaign still come.",
                    "Was: Send them",
                ],
            ],
        ],
        [
            "Alex Sample",
            [
                ["Middle name", "Removed", "Was: Lee"],
                ["Email address", "alex.new@example.org", "Was: alex@example.org"],
                ["Mobile phone", "+1 (502) 555-0101", ""],
                ["Joining ministry", "Food pantry", ""],
            ],
        ],
        [
            "Jordan Sample",
            [
                ["Middle name", "Removed", "Was: Lee"],
                ["Email address", "jordan.new@example.org", "Was: jordan@example.org"],
                ["Limitations", "Cannot participate in any ministries", ""],
                ["Stopping ministry", "Choir", ""],
                ["Stopping ministry", "Food pantry", ""],
            ],
        ],
        [
            "Riley Sample",
            [
                ["Household", "Has passed away", ""],
                ["Date of death", "January 2, 2026", ""],
            ],
        ],
        [
            "Sam Sample",
            [
                ["Household", "New household member", ""],
                ["First name", "Sam", ""],
                ["Last name", "Sample", ""],
                ["Birth date", "February 3, 2020", ""],
                ["Gender", "Unspecified", ""],
                ["Primary spoken language", "English", ""],
            ],
        ],
        [
            "Financial stewardship",
            [
                ["Your 2055 pledge", "$1,200 ($100 per month)", ""],
                ["Starts", "January 1, 2055", ""],
                ["How you will give", "We will send a check", ""],
            ],
        ],
        ["Additional information", [["Your note", "Hello", ""]]],
    ]
    # A term is said once for the rows that share it, and no fact twice.
    expect(page.locator(".review-box dt", has_text="Stopping")).to_have_count(1)
    # One who died and a new person have no unchanged details.
    assert page.evaluate(OPENED) == [
        [name, False] for name in ("Family information", "Alex Sample", "Jordan Sample")
    ]
    assert page.evaluate(TWICE) == []
    expect(page.get_by_text("will add this person after checking")).to_be_visible()
    expect(page.get_by_text("will review this request")).to_be_visible()
    clean(page, axe_source)
    send(page)
    answers = sent[0]
    assert answers["family"]["home_address"]["line1"] == "9 New Road"
    assert answers["family"]["email_opt_out"] is True
    assert answers["cannot_attend"] is True
    assert answers["members"]["3"]["email"] == "alex.new@example.org"
    assert answers["members"]["5"] == {
        "deceased_status": True,
        "confirmed": True,
        "death_date": "2026-01-02",
    }
    assert answers["ministries"]["members"] == {
        "3": {"join": [9], "leave": []},
        "4": {"join": [], "leave": [4, 9]},
    }
    assert errors == []


def earlier_form():
    """A returning Family's form: each person has something an earlier
    response asked for, or that the parish reviewed or added."""
    form = family_of_three()
    form["household"]["fields"][1].update(value=True, changed=True)
    # The parish corrected the email address; it added the mobile phone.
    member_field(form, "email").update(value="fixed@example.org", changed=True)
    member_field(form, "mobile_phone").update(
        value="+15025550102", changed=True, added=True
    )
    form["ministries"]["members"]["4"].update(leave=[4])
    form["ministries"]["members"]["5"].update(join=[9])
    form["service"]["members"]["5"]["cannot_serve"] = False
    form["additional_information"] = "Earlier note"
    form["cannot_attend"] = True
    return form


def test_an_earlier_or_reviewed_answer_sent_again_is_a_change(page, component_origin):
    """Untouched, what still differs from parish records is in the box,
    without an old value: the form never learns the parish's."""
    sent, errors = open_form(page, component_origin, earlier_form())
    pledge(page, "0")
    assert review(page)
    assert page.evaluate(SECTIONS) == [
        [
            "Attending Mass",
            [["Limitations", "Cannot attend Mass or prayer services", ""]],
        ],
        [
            "Family information",
            [
                [
                    "Parish emails",
                    "Don't send them. Emails about this campaign still come.",
                    "",
                ]
            ],
        ],
        [
            "Alex Sample",
            [
                ["Email address", "fixed@example.org", ""],
                ["Mobile phone", "+1 (502) 555-0102", "Added by the parish"],
            ],
        ],
        ["Jordan Sample", [["Stopping ministry", "Choir", ""]]],
        ["Riley Sample", [["Joining ministry", "Food pantry", ""]]],
        PLEDGE,
        ["Additional information", [["Your note", "Earlier note", ""]]],
    ]
    send(page)
    assert sent[0]["members"]["3"]["email"] == "fixed@example.org"
    assert sent[0]["ministries"]["members"]["5"] == {"join": [9], "leave": []}
    assert errors == []


def test_an_answer_taken_back_is_a_change(page, component_origin):
    """What an earlier response asked for and this one withdraws is said,
    so nobody reads "No changes" over a request that ends."""
    form = earlier_form()
    form["members"][0]["request"] = {"moved_household": True, "confirmed": True}
    form["proposed_members"] = [
        {
            "id": "00000000-0000-4000-8000-000000000001",
            "relationship": "Proposed household member",
            "fields": [
                field | {"changed": True, "value": value}
                for field in form["members"][1]["fields"]
                for value in [member(first_name="Sam")[field["name"]]]
            ],
        }
    ]
    form["ministries"]["proposed_members"] = {
        "00000000-0000-4000-8000-000000000001": {"join": []}
    }
    form["service"]["proposed_members"] = {
        "00000000-0000-4000-8000-000000000001": {"cannot_serve": False}
    }
    form["service"]["members"]["4"]["cannot_serve"] = True
    form["ministries"]["members"]["4"].update(leave=[4, 9])
    sent, errors = open_form(page, component_origin, form)
    show(page, page.locator("#cannot-attend")).uncheck()
    household(page, "current")
    show(page, page.locator("#service-4-cannot-serve")).uncheck()
    join(page, "5", 9)
    remove = page.get_by_role(
        "button", name="Remove proposed member", include_hidden=True
    )
    show(page, remove).click()
    answer(page)
    show(page, page.locator("#financial-cannot-give")).check()
    show(page, page.get_by_label("Additional information (optional)")).fill("")
    assert review(page)
    boxes = dict(page.evaluate(SECTIONS))
    assert boxes["Attending Mass"] == [
        ["Taken back", "Cannot attend Mass or prayer services", ""]
    ]
    assert boxes["Family information"][1:] == [
        ["Taken back", "New household member: Sam Sample", ""]
    ]
    assert ["Taken back", "Has moved out of this household", ""] in boxes["Alex Sample"]
    assert boxes["Jordan Sample"] == [
        ["Taken back", "Cannot participate in any ministries", ""],
        ["Taken back", "Stopping Choir", ""],
        ["Taken back", "Stopping Food pantry", ""],
    ]
    assert boxes["Riley Sample"] == [["Taken back", "Joining Food pantry", ""]]
    assert boxes["Financial stewardship"] == [
        ["Your 2055 pledge", "Cannot contribute financially at this time", ""]
    ]
    assert boxes["Additional information"] == [["Taken back", "Your earlier note", ""]]
    send(page)
    assert sent[0]["proposed_members"] == {}
    assert sent[0]["ministries"]["members"]["5"] == {"join": [], "leave": []}
    assert errors == []


def test_an_unknown_birth_date_changes_only_a_recorded_one(page, component_origin):
    """Where the parish has no date, "Birth date is unknown" asks for nothing,
    so neither the page nor Review calls it a change. Over a recorded date,
    or a blank the server says differs (an earlier answer), it is one."""
    form = family_of_three()
    person_field(form, 0, "birth_date").update(value="", changed=True)
    person_field(form, 2, "birth_date").update(value="", available=False)
    sent, errors = open_form(page, component_origin, form)
    for person, marked in (("3", 1), ("4", 1), ("5", 0)):
        show(page, page.locator(f"#member-{person}-birth_date-unknown")).check()
        section = page.locator(f"#member-section-{person}")
        status = section.locator(f"#member-{person}-birth_date-status")
        expect(status.locator(".family-updated")).to_have_count(marked)
        # The summary card, drawn again by All correct, agrees.
        section.locator(f"#member-{person}-card-ok").check()
        fact = section.locator(".member-card dt", has_text="Birth date")
        expect(fact).to_have_count(1)
        expect(fact.locator("+ dd .family-updated")).to_have_count(marked)
    pledge(page, "0")
    assert review(page)
    unknown = "Unknown — the parish office will remove any date it has after checking"
    assert page.evaluate(SECTIONS)[1:4] == [
        ["Alex Sample", [["Birth date", unknown, ""]]],
        ["Jordan Sample", [["Birth date", unknown, "Was: January 1, 1960"]]],
        ["Riley Sample", NONE],
    ]
    send(page)
    members = sent[0]["members"]
    assert [members[key]["birth_date"] for key in ("3", "4", "5")] == ["unknown"] * 3
    assert errors == []


def test_every_section_lines_up(page, component_origin, axe_source):
    """On a phone a term is above its value in every section; on a laptop
    they are side by side in one column of terms, boxed or not. Text twice
    the size still fits the phone."""
    form = family_of_three()
    _, errors = open_form(page, component_origin, form, width=1366)
    show(page, page.locator("#member-4-email")).fill("jordan.new@example.org")
    pledge(page)
    assert review(page)
    page.evaluate(
        "document.querySelectorAll('.review-details').forEach(e => { e.open = true; })"
    )
    place = """() => [...document.querySelectorAll(".review-panel dt")].map((term) => {
      const value = term.nextElementSibling.getBoundingClientRect();
      const box = term.getBoundingClientRect();
      return [value.top >= box.bottom - 1, Math.round(value.left - box.left)];
    })"""
    wide = page.evaluate(place)
    assert len(wide) > 15
    assert {under for under, _ in wide} == {False}
    assert len({across for _, across in wide}) == 1, wide
    page.set_viewport_size({"width": 390, "height": 844})
    painted(page)
    assert {(under, across) for under, across in page.evaluate(place)} == {(True, 0)}
    page.set_viewport_size({"width": 320, "height": 844})
    page.evaluate("document.documentElement.style.fontSize = '200%'")
    painted(page)
    assert page.locator(".review-panel").evaluate_all(
        "panels => panels.every(e => e.scrollWidth <= e.clientWidth)"
    )
    at_end(page)
    assert axe_violations(page, axe_source) == []
    assert errors == []


def test_unchanged_ministries_are_among_the_details(page, component_origin):
    """One who stops their only Ministry is not told they have none."""
    form = family_of_three()
    form["ministries"]["members"]["4"].update(current=[4], leave=[4])
    _, errors = open_form(page, component_origin, form)
    pledge(page, "0")
    assert review(page)
    details = page.locator(".review-details")
    for index, shown in ((1, "Continuing ministry"), (3, "Not in any ministry yet")):
        details.nth(index).locator("summary").click()
        expect(details.nth(index).get_by_text(shown, exact=True)).to_be_visible()
    expect(details.nth(2).locator("h3")).to_have_text(["Name", "About", "Contact"])
    assert errors == []


def test_a_form_without_the_census(page, component_origin):
    """A Ministry-only campaign lists the stops and joins alone."""
    form = ministry_form(census=False)
    form["ministries"]["members"]["3"]["leave"] = [4]
    _, errors = open_form(page, component_origin, form)
    assert review(page)
    assert page.evaluate(SECTIONS)[0] == [
        "Alex Example",
        [["Stopping ministry", "Choir", ""]],
    ]
    assert errors == []


def test_a_printed_review_shows_the_details(page, component_origin):
    """Paper has nothing to open; on screen the rows then go back."""
    _, errors = open_form(page, component_origin, family_of_three())
    pledge(page, "0")
    assert review(page)
    page.locator(".review-details > summary").first.click()
    opened = [True, False, False, False]
    assert [row[1] for row in page.evaluate(OPENED)] == opened
    page.evaluate("dispatchEvent(new Event('beforeprint'))")
    assert [row[1] for row in page.evaluate(OPENED)] == [True] * 4
    page.evaluate("dispatchEvent(new Event('afterprint'))")
    assert [row[1] for row in page.evaluate(OPENED)] == opened
    assert errors == []
