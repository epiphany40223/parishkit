"""Last year's starting file on a new site (#527): the choice, the page, the switch.

Pure tests without a database. The pages are drawn from the writer's own example, as
the browser's fixtures draw them; the table, the views and their audit entries are in
``database/test_campaign_setup_upload_postgresql.py``.
"""

import re
from html import unescape
from types import SimpleNamespace

import pytest
from django.http import HttpRequest
from django.template.loader import render_to_string

from parishkit.automation.requests import AutomationRequest
from parishkit.stewardship.accounts import campaign_setup_reader as reader
from parishkit.stewardship.accounts import campaign_setup_upload as files
from parishkit.stewardship.accounts import page_boxes
from parishkit.stewardship.accounts.campaign_setup_compare import ParishSoft
from parishkit.stewardship.accounts.campaign_setup_reader import REFUSALS, read
from parishkit.stewardship.audit.log_descriptions import DESCRIPTIONS
from parishkit.stewardship.audit.schemas import (
    Action,
    ContextKind,
    Outcome,
    sanitize,
)

from .browser.campaign_setup_upload_components import (
    CHANGED,
    HOSTILE,
    MANY,
    SAME,
    clean,
    example,
    kept,
    many,
    mixed,
    packed,
    panel,
)


def looked(value, source=SAME, parish=None):
    """The ``Look`` of a file with this content."""
    return files.look(read(packed(value)), parish or {}, source)


def settled(look):
    """The words of each setting that the page shows, by its label."""
    return {row.label: row.words for _title, rows in look.settings for row in rows}


def page(**values):
    """The file's own page, drawn without the Admin shell."""
    context = {"kept": kept(), "ready": True, "choose_url": "/x"}
    return render_to_string("stewardship/campaign-setup-check.html", context | values)


def words(html):
    """The page's words without its tags, on one line."""
    return " ".join(unescape(re.sub(r"<[^>]+>", " ", html)).split())


def test_the_switch_keeps_browsers_out_until_the_file_can_be_used():
    """THE switch (#527): PR C takes ``OFFERED``, ``offered`` and this test away."""
    assert files.OFFERED is False
    assert files.offered(HttpRequest()) is False
    assert files.offered(AutomationRequest.__new__(AutomationRequest)) is True


def test_create_the_campaign_draws_the_choice_only_when_it_is_offered():
    """The template asks the view alone."""
    context = {"form": SimpleNamespace(), "page_url": "/x"}
    template = "stewardship/campaign-create.html"
    from .browser.campaign_create_components import _form

    context["form"] = _form()
    assert "campaign-setup-form" not in render_to_string(template, context)
    drawn = render_to_string(template, context | {"upload": panel()})
    assert drawn.index("campaign-setup-form") < drawn.index('id="settings-form"')


def test_start_fresh_is_chosen_and_a_refusal_keeps_the_other_choice():
    """Nobody starts from a file by accident; a refused one is said at its field."""
    template = "stewardship/campaign-setup-choice.html"

    def checked(html):
        """The chosen choice."""
        return re.findall(r'value="(\w+)"[^>]* checked', html)

    fresh = render_to_string(template, {"upload": panel()})
    assert checked(fresh) == ["fresh"]
    another = render_to_string(template, {"upload": panel(kept=kept())})
    assert checked(another) == ["file"]
    refused = render_to_string(
        template, {"upload": panel(error=REFUSALS["damaged"], kept=kept())}
    )
    assert checked(refused) == ["file"]
    assert str(REFUSALS["damaged"]) in words(refused)
    # The file from before stays, and its page can be opened.
    assert f"{kept().name} is checked and kept. See what is in it" in words(refused)


def test_a_file_with_nothing_to_check():
    """It says so, and shows what comes along."""
    look = looked(clean())
    assert (look.check, look.left, look.gone) == ((), (), ())
    assert look.compared
    said = words(page(look=look))
    assert "This file can be used. There is nothing to check." in said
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
    assert check["Our building"] == ("It holds: a telephone number, a year.",)
    left = [named.label for named in look.left]
    assert "Colors: sepia" in left and "Report email: Council report" in left
    gone = {named.label: named.names for named in look.gone}
    assert gone["Included Ministries"] == ("Choir (now called Bell ringers)", HOSTILE)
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
            "stewardship/campaign-setup-choice.html", {"upload": panel(kept=kept(name))}
        ),
    ):
        assert "<img" not in drawn and name in unescape(drawn)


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
    "artwork": "Logos and campaign images",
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
    assert all(here == there for _part, here, there in default[:2])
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
