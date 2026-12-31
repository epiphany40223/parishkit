"""Last year's starting file on a new site (#527): the choice and the page.

Pure tests without a database. The pages are drawn from the writer's own example, as
the browser's fixtures draw them; the table, the views and their audit entries are in
``database/test_campaign_setup_upload_postgresql.py``.
"""

import re
from datetime import date
from html import unescape

import pytest
from django.template.loader import render_to_string

from parishkit.stewardship.accounts import campaign_setup_reader as reader
from parishkit.stewardship.accounts import campaign_setup_upload as files
from parishkit.stewardship.accounts import page_boxes
from parishkit.stewardship.accounts.campaign_setup_compare import ParishSoft
from parishkit.stewardship.accounts.campaign_setup_create import Start
from parishkit.stewardship.accounts.campaign_setup_reader import REFUSALS, read
from parishkit.stewardship.audit.log_descriptions import DESCRIPTIONS
from parishkit.stewardship.audit.schemas import (
    Action,
    ContextKind,
    Outcome,
    sanitize,
)

from .browser import campaign_setup_upload_components
from .browser.campaign_create_components import _form
from .browser.campaign_setup_upload_components import (
    CHANGED,
    HOSTILE,
    MANY,
    NAME,
    SAME,
    clean,
    example,
    kept,
    many,
    mixed,
    packed,
    panel,
    started_from,
)

READ_ALL = (
    "Read every text once: the site can't find everything that belongs to last year."
)


def looked(value, source=SAME, parish=None):
    """The ``Look`` of a file with this content."""
    return files.look(read(packed(value)), parish or {}, source)


def settled(look):
    """The words of each setting that the page shows, by its label."""
    return {row.label: row.words for _title, rows in look.settings for row in rows}


def page(**values):
    """The file's own page, drawn without the Admin shell."""
    context = {"kept": kept(), "ready": True, "upload": panel(kept=kept())}
    return render_to_string("stewardship/campaign-setup-check.html", context | values)


def words(html):
    """The page's words without its tags, on one line."""
    return " ".join(unescape(re.sub(r"<[^>]+>", " ", html)).split())


def test_a_kept_file_takes_the_place_of_the_choice():
    """The choice stands before the form; with a file it is said what the form has."""
    template = "stewardship/campaign-create.html"
    context = {"form": _form(), "page_url": "/x"}
    drawn = render_to_string(template, context | {"upload": panel()})
    assert drawn.index("campaign-setup-form") < drawn.index('id="settings-form"')
    started = render_to_string(template, started_from(clean(), SAME))
    assert "campaign-setup-form" not in started
    said = words(started)
    assert f"{NAME} is kept, and the form below is filled in from it." in said
    assert "The dates are last year's, a year later." in said
    assert "ParishSoft has changed since." not in said
    assert 'name="setup_version" value="3"' in started
    changed = words(render_to_string(template, started_from(mixed(), CHANGED)))
    assert "ParishSoft has changed since." in changed
    # A refused file starts nothing, and while one is read there is no form.
    refused = {"begun": Start(kept(), None), "form": _form()}
    drawn = render_to_string(template, refused)
    assert "so the form below starts fresh" in words(drawn)
    assert 'id="settings-form"' in drawn and "setup_version" not in drawn
    reading = render_to_string(template, {"reading": True})
    assert "Open this page again in a moment." in words(reading)
    assert 'id="settings-form"' not in reading


@pytest.mark.parametrize(
    ("today", "said"),
    [
        (date(2055, 9, 30), "a year later. Check them"),
        (date(2055, 10, 1), "the start date is empty because that day has passed."),
        (date(2055, 10, 30), "the start date is empty because that day has passed."),
        (date(2055, 10, 31), "Last year's dates are too long ago"),
    ],
)
def test_the_panel_says_which_dates_are_empty(monkeypatch, today, said):
    """All filled in, only the start left out, or none (#4171)."""
    monkeypatch.setattr(campaign_setup_upload_components, "TODAY", today)
    drawn = render_to_string(
        "stewardship/campaign-create.html", started_from(clean(), SAME)
    )
    assert said in words(drawn)
    # The year in the name isn't counted on then (#4465).
    old = "The campaign name is still last year's."
    assert (old in words(drawn)) == ("too long ago" in said)


def test_the_panel_says_nothing_wrong_of_the_name():
    """Dates that this release refuses leave the dates empty, but the year in the
    name moves on with its label (#4465)."""
    context = started_from(clean(), SAME)
    del context["form"].initial["end_date"]
    assert context["form"].initial["year_label"] == "2056"
    drawn = words(render_to_string("stewardship/campaign-create.html", context))
    assert "fill in the dates and whatever else is empty" in drawn
    assert "name is still last year's" not in drawn


def test_this_sites_own_look_is_chosen():
    """Each part that differs, with a preview of both sides."""
    html = render_to_string(
        "stewardship/campaign-create.html", started_from(clean(), SAME)
    )
    assert re.findall(r'name="look_\w+" value="(\w+)"[^>]* checked', html) == (
        ["here"] * 3
    )
    said = words(html)
    for label in (
        "This site: Forest green",
        "Last year: Deep blue",
        "This site: 1 January 2027",
        "Last year's logos",
    ):
        assert label in said, label
    assert 'data-palette="green"' in html and 'data-palette="blue"' in html
    assert "data:" not in html


def test_start_fresh_is_chosen_and_a_refusal_keeps_the_other_choice():
    """Nobody starts from a file by accident; a refused one is said at its field."""
    template = "stewardship/campaign-setup-choice.html"

    def checked(html):
        """The chosen choice."""
        return re.findall(r'value="(\w+)"[^>]* checked', html)

    fresh = render_to_string(template, {"upload": panel()})
    assert checked(fresh) == ["fresh"]
    # Once a file is kept there is only another one to choose, on the file's page.
    another = render_to_string(template, {"upload": panel(kept=kept())})
    assert checked(another) == [] and "data-complete-when" not in another
    assert "data-enabled-when" not in another
    assert "Choose another file" in words(another)
    refused = render_to_string(template, {"upload": panel(error=REFUSALS["damaged"])})
    assert checked(refused) == ["file"]
    assert str(REFUSALS["damaged"]) in words(refused)
    # The file from before stays, also when another one is refused.
    late = {"upload": panel(error=REFUSALS["damaged"], kept=kept())}
    assert "The file above stays until the new one is checked." in words(
        render_to_string(template, late)
    )


def test_the_file_s_page_leads_on():
    """Its one primary button, or why it has to wait (UI-R-013, UI-R-020)."""
    look = looked(clean())
    html = page(look=look)
    assert re.search(r'<a [^>]*href="/admin/campaign/first/"[^>]*>Use this file', html)
    waiting = page(look=look, ready=False)
    assert re.search(r'aria-disabled="true"[^>]*>Use this file', waiting)
    assert "You can use it once ParishSoft's data is loaded" in words(waiting)
    # Nothing to use in a file that is refused or still being read.
    for drawn in (page(refused=True), page()):
        assert "Use this file" not in words(drawn)


def test_a_file_with_nothing_to_check():
    """It says so, and shows what comes along."""
    look = looked(clean())
    assert (look.check, look.left, look.gone) == ((), (), ())
    assert look.compared
    said = words(page(look=look))
    assert "This file can be used. The site found nothing to check." in said
    # The list is found by pattern, so also then (#4465).
    assert READ_ALL in said
    assert "notice-success" in page(look=look)
    assert (
        "Last year's Ministries, funds, Family groups and roles are still the same in "
        "ParishSoft."
    ) in said
    assert "Please check" not in said and "Not taken over" not in said
    taken = {named.label: named for named in look.taken}
    assert taken["Texts of pages"].names == ("Family welcome", "Our building")
    assert "Texts of pages (2)" in said
    settings = settled(look)
    assert settings["Campaign dates"] == "October 1, 2054 to October 31, 2054"
    assert settings["Included Ministries"] == "2 of 2 unchanged in ParishSoft"
    assert settings["Pledge funds"] == "1 of 1 unchanged in ParishSoft"


def test_what_asks_for_a_look_is_said_by_name():
    """To check, left out, and changed in ParishSoft."""
    look = looked(mixed(), CHANGED)
    check = {named.label: named.names for named in look.check}
    assert check["Our building"] == (
        "It holds: a telephone number (“202-555-0199”), a year (“1950”).",
    )
    left = [named.label for named in look.left]
    assert "Colors: sepia" in left and "Report email: Council report" in left
    gone = {named.label: named.names for named in look.gone}
    assert gone["Included Ministries"] == (
        "Choir (now called Bell ringers)",
        f"{HOSTILE} (no longer in ParishSoft)",
    )
    others = {named.label: named.names for named in look.others}
    assert others["Pledge funds"] == ("Building fund",)
    said = words(page(look=look))
    assert f"{len(look.check)} things to check." in said
    assert f"{len(look.left)} things are not taken over." in said
    assert "ParishSoft has changed since." in said


def test_words_of_the_file_are_escaped_and_its_texts_never_drawn():
    """Names that are markup stay words. No text's body is on the page."""
    value = mixed()
    html = page(look=looked(value, CHANGED))
    assert "<img" not in html
    assert HOSTILE in unescape(html)
    for entry in value["texts"]:
        if entry.get("text"):
            assert entry["text"] not in unescape(html)
    name = f"{HOSTILE}.json"
    for drawn in (
        page(kept=kept(name), look=looked(clean())),
        render_to_string(
            "stewardship/campaign-create.html",
            started_from(clean(), SAME, name=name),
        ),
    ):
        assert "<img src=x" not in drawn and name in unescape(drawn)


def test_without_parishsoft_data_the_comparison_comes_later():
    """The page doesn't fail, and says what to do."""
    look = looked(example(), None)
    assert not look.compared and look.gone == look.others == ()
    assert settled(look)["Included Ministries"] == "2 last year"
    said = words(page(look=look))
    assert "Not compared yet. This site has no ParishSoft data." in said
    assert "ParishSoft has changed since." not in said


def test_a_file_that_is_not_compared_never_gets_the_all_clear():
    """Nothing to check in the file itself, but Ministries may be gone."""
    html = page(look=looked(clean(), None))
    assert "This file can be used. It isn't compared with ParishSoft yet." in words(
        html
    )
    assert "nothing to check" not in html and "notice-success" not in html


def test_the_lists_say_that_they_can_miss_things():
    """On both pages, and once: with the list, or in its place (#4465)."""
    found = words(page(look=looked(mixed(), CHANGED)))
    assert found.count(READ_ALL) == 1
    assert found.index("Please check") < found.index(READ_ALL)
    assert found.index(READ_ALL) < found.index("Not taken over", found.index("Please"))
    template, context = "stewardship/campaign-setup-later.html", {"kept": kept()}
    check = files.groups(read(packed(mixed())).check)
    for lists in ({"check": check}, {}):
        later = words(render_to_string(template, context | {"read": True} | lists))
        assert later.count(READ_ALL) == 1
        assert ("The site found nothing to check." in later) == (not lists)


def test_what_was_found_is_shown_as_words():
    """What the parish typed is escaped, and no text's body is drawn with it."""
    value = mixed()
    for entry in value["texts"]:
        if entry["key"] == "page.own_2":
            entry["text"] += " Until February 8. Ask <b>&\"x'@example.org"
    html = page(look=looked(value, CHANGED))
    assert "a date (“February 8”)" in words(html)
    assert "<b>" not in html


def test_starting_fresh_says_that_the_file_is_lost_for_good():
    """At the choice, and where a kept file is forgotten (#4465)."""
    choice = render_to_string(
        "stewardship/campaign-setup-choice.html", {"upload": panel()}
    )
    lost = "Once the campaign is created, last year's file can't be used any more."
    assert lost in words(choice)
    again = "You can choose the file again until the campaign is created."
    assert again in words(page(look=looked(clean())))


def test_only_the_form_that_the_file_filled_in_refuses_old_fields():
    """A browser's Back would put the fresh form's over them (#4465). A fresh form
    keeps what was typed."""
    template = "stewardship/campaign-create.html"

    def tag(context):
        """The campaign form's own tag."""
        html = render_to_string(template, context)
        return re.search(r'<form id="settings-form"[^>]*>', html)[0]

    assert 'autocomplete="off"' in tag(started_from(clean(), SAME))
    fresh = {"form": _form(), "page_url": "/x", "upload": panel()}
    assert "autocomplete" not in tag(fresh)


# Where the page names each setting of the file: its label among the settings, or
# among what comes along.
NAMED = {
    "name": "Campaign name",
    "year_label": "Stewardship year label",
    "timezone": "Campaign time zone",
    "start_date": "Campaign dates",
    "end_date": "Campaign dates",
    "modules": "Campaign modules",
    "additional_information": "Additional information",
    "families": "Families in this campaign",
    "ministries": "Included Ministries",
    "ministry_leader_roles": "Ministry leader roles",
    "ministry_inactive_roles": "Roles that don't count as active",
    "reminder_workgroup": "No-reminders WorkGroup",
    "financial": "Commitment period",
    "financial.start": "Commitment period",
    "financial.end": "Commitment period",
    "financial.comparison_start": "Comparison financial period",
    "financial.comparison_end": "Comparison financial period",
    "financial.funds": "Pledge funds",
    "financial.comparison_funds": "Comparison financial period funds",
    "share_options": "Share options",
    "family_pages": "Order of the pages",
    "family_boxes": "Boxes that are off",
    "family_boxes.attend_page": "Page of “Cannot attend Mass”",
    "family_questions": "Your own questions",
    "artwork": "Campaign images",
    "artwork.hide_banner": "Emails without the banner",
}


def test_every_setting_is_named():
    """A setting that comes along and that the page doesn't name fails here."""
    campaign = example()["campaign"]
    assert reader._SETTINGS.keys() == {key.split(".")[0] for key in NAMED}
    assert campaign.keys() == reader._SETTINGS.keys()
    assert {f"financial.{key}" for key in campaign["financial"]} <= NAMED.keys()
    look = looked(example())
    shown = settled(look).keys() | {named.label for named in look.taken}
    assert set(NAMED.values()) <= shown
    settings = settled(look)
    assert settings["Families in this campaign"] == (
        "Advanced: Families registered to this parish, in any of the Family groups "
        "Parishioners, with at least one Member whose status is Active."
    )
    assert settings["Order of the pages"].startswith("Our building, Family information")
    assert settings["Page of “Cannot attend Mass”"] == "Our building"
    assert settings["Emails without the banner"] == "Reminders"
    assert settings["Campaign modules"] == (
        "Census, Financial stewardship, Ministry stewardship"
    )


def test_only_the_families_are_marked_as_fixed():
    """They alone can't change once the campaign is created."""
    look = looked(example())
    rows = [row for _title, group in look.settings for row in group]
    assert [row.label for row in rows if row.fixed] == ["Families in this campaign"]
    html = page(look=look)
    assert html.count("This can't change once the campaign is created.") == 1


def test_the_boxes_have_the_names_of_the_portal():
    """``page_boxes.NAMES``, as Pages and emails shows them."""
    value = example()
    value["campaign"]["family_boxes"]["off"] = [*page_boxes.NAMES]
    taken = {named.label: named.names for named in looked(value).taken}
    assert sorted(taken["Boxes that are off"]) == sorted(
        map(str, page_boxes.NAMES.values())
    )


def test_a_module_that_is_off_has_no_count():
    """A campaign without pledges says nothing of funds."""
    value = clean()
    value["campaign"] |= {
        "modules": ["census"],
        "ministries": [],
        "financial": None,
        "share_options": [],
    }
    look = looked(value, ParishSoft())
    assert (
        not {
            "Included Ministries",
            "Pledge funds",
            "Commitment period",
            "Comparison financial period",
        }
        & settled(look).keys()
    )


def test_the_look_is_named_on_both_sides():
    """A site that chose nothing has the defaults, and no color code is shown."""
    parish = {"palette": "green", "date_format": "eu_long"}
    look = looked(example(), parish=parish).look
    assert [row[1:] for row in look] == [
        ("Forest green", "Deep blue"),
        ("1 January 2027", "2027-01-01 (ISO 8601)"),
        ("This site's logos", "Last year's logos"),
    ]
    value = example()
    value["parish"] |= {"palette": None, "date_format": None}
    default = looked(value).look
    assert [there for _part, _here, there in default[:2]] == ["The same"] * 2
    # What this release lacks isn't said to have been the usual one.
    value["parish"] |= {"palette": "sepia", "date_format": "stardate"}
    lacking = looked(value).look
    assert [there for _part, _here, there in lacking[:2]] == ["Not in this release"] * 2


def test_a_kept_file_that_todays_rules_refuse():
    """The page says why and offers to start fresh, nothing else of the file."""
    said = words(page(refused=True))
    assert (
        "This file can't be used any more. This release of Stewardship doesn't accept "
        "it. Start fresh, or choose another file."
    ) in said
    assert "What comes along" not in said


def test_a_kept_file_that_is_being_read_is_not_an_error():
    """The page has its name, and a way to open it again."""
    said = words(page())
    assert kept().name in said
    assert "This file is kept. It is being checked right now." in said
    assert "Open this page again in a moment. Open again" in said
    assert "What comes along" not in said


def test_start_fresh_names_the_version_and_the_digest():
    """Both, as the version starts again at 1 with each new file."""
    html = page(look=looked(clean()))
    assert 'name="version" value="3"' in html
    assert f'name="sha256" value="{kept().sha256}"' in html


def test_nothing_of_a_long_list_is_cut():
    """The first ones are in sight and the others behind "And N more", in the names
    of one thing and in the things themselves."""
    value, source = many()
    look = looked(value, source)
    html = page(look=look)
    said = words(html)
    for number in range(MANY):
        assert f"Ministry {number:03}" in said, number
        assert f"Letter {number:03}" in said, number
    assert f"And {MANY - files.SHOWN} more" in said
    assert f"{len(look.left)} things are not taken over." in said
    assert len(look.left) >= MANY


@pytest.mark.parametrize("code", sorted(REFUSALS))
def test_a_refusals_audit_holds_its_code_alone(code):
    """Each code of the reader passes the audit's own check."""
    context = {"outcome": Outcome.DENIED, "review_reason": code, "file_size": 5}
    assert sanitize(ContextKind.ACTION, context) == context | {"outcome": "denied"}


def test_every_action_is_described():
    """The System logs page has words for all three."""
    for action in ("CHECKED", "REFUSED", "DISCARDED"):
        assert Action[f"CAMPAIGN_SETUP_FILE_{action}"].value in DESCRIPTIONS
