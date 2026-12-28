"""The first campaign from last year's starting file (#527), without a database.

What the form opens with, what of the look there is to choose, and the change that a
review signs by its digest. The whole creation is in
``database/test_campaign_create_from_file_postgresql.py``.
"""

import json
from datetime import date

import pytest

from parishkit.stewardship.accounts import campaign_setup_create as create
from parishkit.stewardship.accounts import families_choice
from parishkit.stewardship.accounts.campaign_setup_compare import compare
from parishkit.stewardship.accounts.campaign_setup_reader import logo, read, refit
from parishkit.stewardship.accounts.content_defaults import RETIRED_EMAILS
from parishkit.stewardship.accounts.content_forms import default_values
from parishkit.stewardship.campaigns.configuration import REMINDER_WORKGROUP
from parishkit.stewardship.web.content import prepare_content
from parishkit.stewardship.web.refusals import UserFacingStale

from .browser.campaign_setup_upload_components import CHANGED, SAME, example, packed

TODAY = date(2055, 6, 1)
TARGET = "5270c000-0000-4000-8000-000000000001"
PARISH = "5270c000-0000-4000-8000-000000000002"
LOGOS = {name: name for name in ("favicon", "icon", "menu", "large")}


def setup(change=None):
    """The checked setup of the example, after ``change(document)``."""
    return checked(change).setup


def checked(change=None):
    """What the reader makes of the example, after ``change(document)``."""
    document = example()
    if change is not None:
        change(document)
    return read(packed(document))


def of_campaign(**values):
    """A change that sets these settings of the campaign."""
    return lambda document: document["campaign"].update(values)


def test_the_dates_move_by_whole_weeks():
    """A Sunday stays a Sunday, and the periods move by a calendar year."""
    values = create.initial(setup(), SAME, TODAY)
    last = example()["campaign"]
    for key in ("start_date", "end_date"):
        assert values[key].weekday() == date.fromisoformat(last[key]).weekday()
    assert values["start_date"] == date(2055, 9, 30)
    assert values["financial_start"] == date(2056, 1, 1)
    assert values["financial_end"] == date(2056, 12, 31)


def winter(document):
    """Last year's campaign ran in the first weeks of the year it pledged for."""
    campaign = document["campaign"]
    campaign |= {"start_date": "2055-01-05", "end_date": "2055-02-07"}
    campaign |= {"year_label": "2055", "name": "Stewardship 2055"}
    campaign["financial"] |= {"start": "2055-01-01", "end": "2055-12-31"}
    campaign["financial"] |= {
        "comparison_start": "2054-01-01",
        "comparison_end": "2054-12-31",
    }


@pytest.mark.parametrize(
    ("today", "start"),
    [
        pytest.param(date(2056, 1, 4), date(2056, 1, 4), id="on-the-start"),
        pytest.param(date(2056, 1, 5), None, id="a-day-after-the-start"),
        pytest.param(date(2056, 2, 6), None, id="on-the-end"),
    ],
)
def test_only_the_start_is_empty_until_the_end_has_passed(today, start):
    """A file used a few days late still moves everything else on (#4171)."""
    values = create.initial(setup(winter), SAME, today)
    assert values.get("start_date") == start
    assert values["end_date"] == date(2056, 2, 6)
    assert (values["year_label"], values["name"]) == ("2056", "Stewardship 2056")
    assert values["financial_start"] == date(2056, 1, 1)
    assert values["financial_end"] == date(2056, 12, 31)
    assert values["comparison_start"] == date(2055, 1, 1)
    assert values["comparison_end"] == date(2055, 12, 31)


def test_the_day_after_the_proposed_end_a_winter_file_is_old():
    """Then nothing is guessed, and the name stays last year's."""
    values = create.initial(setup(winter), SAME, date(2056, 2, 7))
    dated = {"start_date", "end_date", "year_label", "financial_start"}
    assert not (dated | {"comparison_start"}) & values.keys()
    assert values["name"] == "Stewardship 2055"


def test_a_campaign_that_would_be_over_gets_no_dates():
    """The person chooses both then: an old file is no reason to guess."""
    values = create.initial(setup(), SAME, date(2055, 10, 31))
    assert not {"start_date", "end_date"} & values.keys()
    # A year later would be a guess for these too.
    assert not {"year_label", "financial_start", "comparison_end"} & values.keys()
    assert values["name"] == example()["campaign"]["name"]
    # The day itself still counts.
    assert "start_date" in create.initial(setup(), SAME, date(2055, 9, 30))


def test_a_period_follows_the_last_one_without_a_gap():
    """Also after one that began on February 29, which ends on February 27."""
    assert create._next_period("2056-02-29") == (date(2057, 2, 28), date(2058, 2, 27))


@pytest.mark.parametrize(
    "start,end", [("9999-01-05", "9999-02-01"), ("9998-12-01", "9999-01-05")]
)
def test_dates_at_the_end_of_the_calendar_open_an_empty_field(start, end):
    """The page would fail for everybody until somebody forgets the file."""

    def late(document):
        """The campaign and its periods stand in the last years there are."""
        campaign = document["campaign"]
        campaign |= {"start_date": start, "end_date": end}
        campaign["financial"] |= {"start": "9998-01-01", "end": "9998-12-31"}

    values = create.initial(setup(late), SAME, TODAY)
    assert "end_date" not in values and "financial_start" not in values


def test_new_ministries_and_funds_are_counted():
    """The form leaves them out, so its panel says that there are some."""
    assert create.also(compare(setup(), SAME)) == ""
    assert create.also(compare(setup(), CHANGED)) == "2 Ministries and 1 fund"


@pytest.mark.parametrize(
    "picture,words",
    [
        ('<img src="{{ file.map }}" alt="{{ family_code }}">', "can't hold"),
        ('<img src="{{ file.guide }}" alt="A">{{ family_code }}', "is a document"),
    ],
)
def test_a_text_that_no_save_would_take_is_the_default(picture, words):
    """The code in a picture's description, or a document as a picture."""

    def wrong(document):
        """The first invitation holds it."""
        entry = next(
            row
            for row in document["texts"]
            if row["slot"] == "initial" and row.get("html")
        )
        entry["html"] = "<p>{{ family_url }}</p><p>" + picture + "</p>"
        entry["text"] = "{{ family_code }} {{ family_url }}"

    source = checked(wrong)
    entry = next(row for row in source.setup["texts"] if row["slot"] == "initial")
    assert entry["default"] and "html" not in entry
    said = [
        line.words for line in source.left if any(words in one for one in line.words)
    ]
    assert said and said[0][-1] == "This release's own text takes its place."


def test_share_options_without_financial_stewardship_are_named():
    """The file's page promised them, so the review says that they stay behind."""
    source = setup()
    everything = refit(source, source["campaign"]["modules"], True)[2]
    less = refit(source, ["census"], True)[2]
    assert "Share options" not in {line.label for line in everything}
    assert "Share options" in {line.label for line in less}


@pytest.mark.parametrize(
    "label,name,expected",
    [
        ("2055", "Stewardship 2055", ("2056", "Stewardship 2056")),
        ("2055", "Our stewardship", ("2056", "Our stewardship")),
        ("2055-56", "Stewardship 2055-56", (None, "Stewardship 2055-56")),
        (None, "Stewardship", (None, "Stewardship")),
    ],
)
def test_only_a_plain_year_is_counted_on(label, name, expected):
    """In the label and, where the name holds it, in the name."""
    values = create.initial(
        setup(of_campaign(year_label=label, name=name)), SAME, TODAY
    )
    assert (values.get("year_label"), values["name"]) == expected


def test_only_what_parishsoft_still_has_is_ticked():
    """Its number and its name are the same; without data nothing is."""
    assert create.initial(setup(), SAME, TODAY)["ministry_duids"] == [7, 12]
    changed = create.initial(setup(), CHANGED, TODAY)
    assert changed["ministry_duids"] == [12]
    nothing = create.initial(setup(), None, TODAY)
    assert nothing["ministry_duids"] == nothing["fund_duids"] == []


def test_the_families_are_chosen_as_last_year():
    """Advanced with its groups, or a preset of Basic."""
    values = create.initial(setup(), SAME, TODAY)
    assert values[families_choice.MODE] == "advanced"
    assert values[families_choice.REGISTERED] == "required"
    assert values[families_choice.GROUPS] == ["3"]
    assert values[families_choice.STATUSES] == ["Active"]


def test_half_a_name_of_a_file_is_refused():
    """The version starts again at 1, so it never stands alone."""
    both = {create.VERSION: "3", create.SHA256: "a" * 64}
    assert create.named_in({}) is None
    assert create.named_in(both) == {"version": 3, "sha256": "a" * 64}
    for key in both:
        with pytest.raises(ValueError):
            create.named_in({key: both[key]})
    with pytest.raises(ValueError):
        create.named_in(both | {create.VERSION: "x"})


def test_another_file_is_said_as_an_out_of_date_page():
    """The words of Start fresh's own refusal."""
    assert isinstance(create.replaced(), UserFacingStale)


def test_only_what_differs_is_asked():
    """The colors, the date format, and the logos once the file has them."""
    theirs = setup()
    parish = {"palette": "green", "date_format": "eu_long", "branding": LOGOS}
    assert [part.name for part in create.look_parts(theirs, parish)] == list(
        create.LOOKS
    )
    same = parish | {
        "palette": theirs["parish"]["palette"],
        "date_format": theirs["parish"]["date_format"],
    }
    assert [part.name for part in create.look_parts(theirs, same)] == ["logos"]
    bare = theirs | {"parish": theirs["parish"] | {"logos": None}}
    assert create.look_parts(bare, same) == ()


def test_a_look_that_this_release_lacks_is_not_offered():
    """The default would be called last year's otherwise."""
    source = checked(
        lambda document: document["parish"].update(
            palette="sepia", date_format="stardate"
        )
    )
    parish = {"palette": "green", "date_format": "eu_long", "branding": LOGOS}
    parts = create.look_parts(source.setup, parish, source.left)
    assert [part.name for part in parts] == ["logos"]


def test_a_kept_logo_is_an_image_of_its_own():
    """The page's preview, or nothing for bytes that aren't a starting file."""
    assert logo(packed(example()), "large").startswith(b"\x89PNG")
    assert logo(packed(example()), "enormous") is None


@pytest.fixture
def no_files(monkeypatch):
    """A site without any hosted file."""
    monkeypatch.setattr(
        create,
        "_hosted",
        lambda pictures: (
            {},
            tuple((one, one.key[5:]) for one in pictures if one.key[:5] == "file."),
            False,
        ),
    )


def drafted(source, look=(), **changes):
    """The change of a campaign that keeps last year's settings but for these."""
    campaign = source.setup["campaign"]
    values = {
        "modules": campaign["modules"],
        "additional_information": campaign["additional_information"],
    } | changes
    return create.draft(source, values, look, target=TARGET, parish_id=PARISH)


def other_words(document):
    """One text that says something else."""
    entry = next(row for row in document["texts"] if row.get("html"))
    entry |= {"html": "<p>Other words.</p>", "text": "Other words."}


def test_the_same_choices_make_the_same_change(no_files):
    """Apply makes it again from the bytes and compares only its digest."""
    first, again = drafted(checked()), drafted(checked())
    assert first.patch == again.patch and first.digest == again.digest
    others = [
        drafted(checked(), ["palette"]),
        drafted(checked(), additional_information=False),
        drafted(checked(other_words)),
    ]
    assert len({first.digest, *(one.digest for one in others)}) == len(others) + 1


def test_the_look_changes_only_as_chosen(no_files):
    """This site's own stays without a word in the change."""
    source = checked()
    assert not [row for row in drafted(source).patch if row["section"] == "parish"]
    (row,) = [
        row for row in drafted(source, ["palette"]).patch if row["section"] == "parish"
    ]
    assert row["id"] == PARISH and row["operation"] == "update"
    assert row["values"] == {"palette": source.setup["parish"]["palette"]}
    whole = drafted(source, create.LOOKS)
    assert {key for key in whole.images if key.startswith("logo.")} == {
        f"logo.{name}" for name in LOGOS
    }
    assert not [key for key in drafted(source).images if key.startswith("logo.")]


def test_the_change_fits_the_site_s_limit_and_the_preview_s(no_files):
    """The patch may have 100 operations. What is signed never holds the texts."""
    made = drafted(checked(), create.LOOKS)
    assert len(made.patch) <= 100
    assert made.written + made.usual == sum(
        row["section"] == "content" for row in made.patch
    )
    # Every picture's key gives way to an ID.
    said = json.dumps(made.with_images(TARGET))
    assert not any(f'"{key}"' in said for key in made.images)


def test_a_schedule_finds_its_email(no_files):
    """The records' IDs come from the campaign's and the file's keys."""
    records = {
        row["id"]: row["values"]
        for row in drafted(checked()).patch
        if row["section"] == "content"
    }
    for schedule in example()["schedules"]:
        assert create.text_id(TARGET, schedule["text"]) in records


def test_an_untouched_email_gets_this_release_s_words_and_an_edited_one_its_own(
    no_files,
):
    """The file says of an untouched email only that it is one, whatever release
    wrote it, so the new site starts with its own default; words that a person
    wrote come along as they are (#4071)."""

    def one_untouched(document):
        """The confirmation is untouched; the invitation has last year's words."""
        for entry in document["texts"]:
            if entry["key"] == "email.confirmation":
                for name in ("subject", "html", "text"):
                    entry.pop(name, None)
                entry["default"] = True
            elif entry["key"] == "email.initial.1":
                old = RETIRED_EMAILS["initial"][-1]
                html = old.html.replace("In gratitude", "With thanks")
                prepared = prepare_content(html)
                entry |= {
                    "default": False,
                    "subject": old.subject,
                    "html": prepared.html,
                    "text": prepared.text,
                }

    emails = {
        row["values"]["slot"]: row["values"]
        for row in drafted(checked(one_untouched)).patch
        if row["section"] == "content" and row["values"]["kind"] == "email"
    }
    assert emails["confirmation"] == default_values(
        "email", "confirmation", campaign_id=TARGET
    )
    for part in ("html", "text"):
        assert "To change an answer, open the link" in emails["confirmation"][part]
        assert "If the link above doesn’t work" in emails["initial"][part]
        assert "With thanks" in emails["initial"][part]
        assert "forward this email" not in emails["initial"][part]


def test_emails_keep_the_order_they_were_written_in():
    """Those of one change are ordered by their IDs, also past the ninth."""
    keys = [f"email.reminder.{number}" for number in range(1, 40)]
    found = [create.text_id(TARGET, key) for key in keys]
    assert found == sorted(found) and len({*found}) == len(keys)


def test_the_workgroup_waits_for_its_tick():
    """Last year's Families may still be in it, so it isn't in the first values."""
    assert REMINDER_WORKGROUP not in create.initial(setup(), SAME, TODAY)


def test_a_closing_page_that_held_only_a_dropped_question_goes(no_files):
    """The module of its question is off, so nothing would be left on it."""

    def asks(document):
        """The Closing page holds one question and a name of the parish's page."""
        campaign = document["campaign"]
        campaign["family_questions"]["questions"][0]["page"] = "closing"
        entry = next(row for row in document["texts"] if row["key"] == "page.closing")
        entry |= {
            "removed": False,
            "default": False,
            "subject": None,
            "html": "<p>{{ question_3 }}</p>",
            "text": "{{ question_3 }}",
        }

    source = checked(asks)
    for modules in (source.setup["campaign"]["modules"], ["census"]):
        made = drafted(source, modules=modules)
        slots = {
            row["values"]["slot"]: row["values"]
            for row in made.patch
            if row["section"] == "content"
        }
        # A page without words is never written: it is there whole or not at all.
        assert all(values["html"].strip() for values in slots.values())


def test_a_page_whose_module_is_off_stays_away(no_files):
    """With its questions, and each is named for the review."""
    everything = drafted(checked())
    less = drafted(checked(), modules=["census"], additional_information=False)
    assert "share_options" in _campaign(everything)
    assert "share_options" not in _campaign(less)
    slots = [row["values"]["slot"] for row in less.patch if row["section"] == "content"]
    assert not {"financial", "ministry", "additional"} & {*slots}


def _campaign(made):
    """The new campaign's values in a change."""
    (row,) = [row for row in made.patch if row["section"] == "campaigns"]
    return row["values"]
