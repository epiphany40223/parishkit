"""Campaign forms share canonical date/module validation without a database."""

import json
from uuid import uuid4

import pytest
from django.http import QueryDict

from parishkit.stewardship.accounts.admin_editing import direct_key, form_action
from parishkit.stewardship.accounts.campaign_forms import (
    DATE_PAIRS,
    FINANCIAL_REQUIRED,
    LEADER_ROLES_HELP,
    MINISTRIES_MISSING,
    CampaignForm,
    initial_fields,
)
from parishkit.stewardship.accounts.campaign_preview import (
    describe_changes,
    display_value,
)
from parishkit.stewardship.campaigns.active_roles import (
    RosterRole,
    merge_roles,
    posted_values,
)
from parishkit.stewardship.campaigns.configuration import campaign_values
from parishkit.stewardship.campaigns.leader_roles import role_choices

from .campaign_factory import campaign, financial


def posted(**changes):
    """A complete census-only draft with no hidden module-dependent data."""
    return initial_fields(campaign()["values"], digest="a" * 64) | changes


def form_for(values, *, previous=None):
    """The authoritative source controls choices; request values cannot add them."""
    return CampaignForm(
        values,
        previous=previous,
        ministries=[("1", "First ministry"), ("2", "Second ministry")],
        funds=[("1", "Current fund"), ("2", "Comparison fund")],
    )


def test_census_values_round_trip_and_default_form_are_safe():
    """Census does not require fund/Ministry inputs or invent optional slot data."""
    values = campaign()["values"]
    form = form_for(posted())
    assert form.is_valid(), form.errors
    assert form.values() == values
    assert campaign_values(form.values())
    empty = CampaignForm()
    assert not empty.is_bound and not empty.is_valid()


@pytest.mark.parametrize(
    "changes",
    [
        {"name": ""},
        {"name": "x" * 255},
        {"name": "bad\x00name"},
        {"timezone": "Invalid/Zone"},
        {"start_date": "not-date"},
        {"end_date": "2054-10-01"},
        {"end_date": "2054-09-30"},
        {"census": False},
        {"ministry_duids": ["1"]},
        {"fund_duids": ["1"]},
        {"comparison_fund_duids": ["2"]},
        {"financial_start": "2055-01-01"},
        {"financial_end": "2055-12-31"},
        {"comparison_start": "2026-01-01"},
        {"comparison_end": "2026-12-31"},
        {"financial_enabled": True},
        {"ministry": True, "ministry_duids": ["999"]},
        {"ministry": True, "ministry_duids": ["1", "1"]},
        {"base_digest": "bad"},
    ],
)
def test_invalid_or_disabled_module_data_is_not_accepted(changes):
    """Hidden data does not become canonical simply because a browser posted it."""
    assert not form_for(posted(**changes)).is_valid()


def test_catalog_selections_are_sorted_and_unknown_ids_are_rejected():
    """The same source selection always serializes into the same YAML values."""
    form = form_for(posted(ministry=True, ministry_duids=["2", "1"]))
    assert form.is_valid(), form.errors
    assert form.values()["ministry_duids"] == [1, 2]
    assert form.values()["modules"] == ["census", "ministry"]


@pytest.mark.parametrize(
    "changes",
    [
        {},
        {"financial_start": "2054-11-01", "financial_end": "2055-10-31"},
        {"financial_start": "2054-10-01", "financial_end": "2055-09-30"},
        {"financial_start": "2056-02-29", "financial_end": "2057-02-27"},
    ],
)
def test_exact_financial_periods_and_explicit_fund_mappings(changes):
    """Leap years and a commitment period that overlaps the campaign use the
    existing canonical resolver."""
    values = campaign(modules=["financial"], financial=financial())["values"]
    form = form_for(initial_fields(values, digest="a" * 64) | changes)
    assert form.is_valid(), form.errors
    result = form.values()
    assert result["financial"]["fund_duids"] == [1]
    assert result["financial"]["comparison_fund_duids"] == [2]
    assert campaign_values(result)


@pytest.mark.parametrize(
    "changes",
    [
        {"financial_end": "2055-12-30"},
        {"comparison_end": "2026-12-30"},
        {"fund_duids": []},
        {"comparison_fund_duids": []},
        {"fund_duids": ["999"]},
        {"comparison_fund_duids": ["2", "2"]},
        {"financial_start": ""},
        {"financial_end": ""},
        {"comparison_start": ""},
    ],
)
def test_financial_periods_require_complete_valid_fields(changes):
    """All mappings/dates must be explicitly supplied when financial is enabled."""
    values = campaign(modules=["financial"], financial=financial())["values"]
    form = form_for(initial_fields(values, digest="a" * 64) | changes)
    assert not form.is_valid()


def test_previous_share_and_content_versions_are_preserved_without_aliasing():
    """Structural editing does not accept replacement optional identities from POST."""
    options = [{"id": str(uuid4()), "label": "Other", "free_text": True}]
    slots = {name: str(uuid4()) for name in ("welcome", "financial", "additional")}
    values = campaign(
        modules=["financial"],
        financial=financial(),
        share_options=options,
        content_versions=slots,
    )["values"]
    form = form_for(initial_fields(values, digest="a" * 64), previous=values)
    assert form.is_valid(), form.errors
    assert form.values() == values
    values["share_options"][0]["label"] = "Caller mutation"
    assert form.values()["share_options"][0]["label"] == "Other"
    form.values()["share_options"][0]["label"] = "Result mutation"
    assert form.values()["share_options"][0]["label"] == "Other"
    reduced = form_for(
        posted(additional_information=False, year_label=""), previous=values
    )
    assert reduced.is_valid(), reduced.errors
    assert reduced.values()["share_options"] == []
    assert reduced.values()["content_versions"] == {"welcome": slots["welcome"]}
    assert reduced.values()["year_label"] is None


def test_closed_action_parser_allows_only_named_multiselects():
    """Multi-select support does not weaken scalar or confirmation replay checks."""
    data = QueryDict("action=preview&ministry_duids=1&ministry_duids=2")
    assert (
        form_action(
            data, preview_fields={"ministry_duids"}, multiple_fields={"ministry_duids"}
        )
        == "preview"
    )
    with pytest.raises(ValueError):
        form_action(data, preview_fields={"ministry_duids"})
    for raw in (
        "action=preview&name=a&name=b",
        "action=confirm&preview=a&preview=b",
        "action=preview&unexpected=value",
        "action=confirm&ministry_duids=1",
    ):
        with pytest.raises(ValueError):
            form_action(
                QueryDict(raw),
                preview_fields={"name", "ministry_duids"},
                multiple_fields={"ministry_duids"},
            )


def test_a_direct_save_is_admitted_only_where_the_editor_offers_it():
    """``save`` (#1404 PR 4) takes the preview's fields and a request key.

    An editor that does not save directly refuses it; one that does takes
    its multi-selects as a Review does, and the page's key must be a UUID.
    The change's key comes from the page's key and the posted values: the
    same save (even with a rotated CSRF token) has the same key, and a
    different change from the same page a key of its own (#1486 review).
    """
    key = uuid4()
    raw = f"action=save&request_key={key}&ministry_duids=1&ministry_duids=2"
    fields = {
        "preview_fields": {"ministry_duids"},
        "multiple_fields": {"ministry_duids"},
    }
    assert form_action(QueryDict(raw), **fields, direct=True) == "save"
    derived = direct_key(QueryDict(raw))
    assert derived != key
    assert direct_key(QueryDict(f"csrfmiddlewaretoken=t&{raw}")) == derived
    assert direct_key(QueryDict(raw.replace("=2", "=3"))) != derived
    assert direct_key(QueryDict(raw.replace(str(key), str(uuid4())))) != derived
    with pytest.raises(ValueError):
        form_action(QueryDict(raw), **fields)
    for bad in ("request_key=x", "request_key=", ""):
        with pytest.raises(ValueError):
            direct_key(QueryDict(f"action=save&{bad}"))
    # The key belongs to a save only; a Review or Apply never carries one.
    with pytest.raises(ValueError):
        form_action(
            QueryDict(f"action=preview&request_key={key}"), **fields, direct=True
        )


def test_confirmation_values_use_names_not_storage_repr():
    """Ministries and funds read by name, never DUID (#1123), and optional UUIDs
    never become labels."""
    assert (
        display_value("modules", ["census", "financial"])
        == "Census, Financial stewardship"
    )
    assert (
        display_value("ministry_duids", [1234], ministries=[("1234", "Choir")])
        == "Choir"
    )
    assert display_value("ministry_duids", [1234]) == "Unavailable"
    assert display_value("ministry_duids", []) == "None"
    assert display_value("content_versions", {"welcome": str(uuid4())}) == "Welcome"
    assert display_value("content_versions", {}) == "None"
    assert (
        display_value("share_options", [{"id": str(uuid4()), "label": "Bank check"}])
        == "Bank check"
    )
    assert display_value("share_options", []) == "None"
    assert display_value("additional_information", True) == "Yes"
    assert display_value("additional_information", False) == "No"
    assert display_value("financial", None) == "Not set"
    text = display_value(
        "financial", financial(), funds=[("1", "Offertory"), ("2", "Prior year")]
    )
    assert "Commitment period: 2055-01-01 through 2055-12-31" in text
    assert text.endswith("Comparison funds: Prior year") and "DUID" not in text
    # The retired overlap confirmation is not described (#2293).
    assert "overlap" not in text
    assert describe_changes({"name": "Before"}, {"name": "After"}) == [
        {"label": "Campaign name", "before": "Before", "after": "After"}
    ]


def test_form_groups_do_not_duplicate_hidden_or_module_controls():
    """The progressive template has one accessible control for each saved value."""
    form = CampaignForm()
    groups = form.general_fields + form.module_fields + form.financial_fields
    fields = [field.name for field in groups]
    assert len(fields) == len(set(fields))
    assert set(fields) == set(form.fields) - {
        "ministry_duids",
        "base_digest",
        "additional_information",
    }
    assert [field.name for field in form.module_fields] == [
        "census",
        "ministry",
        "financial_enabled",
    ]


def test_financial_fields_are_required_in_the_page_only_while_financial_is_on():
    """Every field clean() requires for Financial stewardship tells the page's
    complete gate the same (#563)."""
    form = CampaignForm()
    marked = {
        name
        for name, field in form.fields.items()
        if field.widget.attrs.get("data-required-when") == "financial_enabled=on"
    }
    assert marked == set(FINANCIAL_REQUIRED)
    # Not required in the markup: hidden, the module's fields are not sent.
    assert not any(form.fields[name].required for name in FINANCIAL_REQUIRED)
    # A prefixed form names its own module box.
    prefixed = CampaignForm(prefix="draft")
    assert (
        prefixed.fields["fund_duids"].widget.attrs["data-required-when"]
        == "draft-financial_enabled=on"
    )


def test_the_page_requires_what_clean_requires_for_financial_stewardship():
    """Leaving out any field the page marks is refused by the server too."""
    values = campaign(modules=["financial"], financial=financial())["values"]
    complete = initial_fields(values, digest="a" * 64)
    assert form_for(complete).is_valid()
    for name in FINANCIAL_REQUIRED:
        form = form_for(complete | {name: [] if name.endswith("duids") else ""})
        assert not form.is_valid()
        assert name in form.errors


def test_each_end_date_takes_its_start_as_its_minimum_in_the_page():
    """The page holds an end before its start (data-not-before, #563)."""
    form = CampaignForm(prefix="draft")
    for start, end in DATE_PAIRS:
        attrs = form.fields[end].widget.attrs
        assert attrs["data-not-before"] == f"id_draft-{start}"
        assert attrs["data-missing-hint"]
    # An empty period end keeps the financial fieldset's hint.
    assert "data-empty-hint" not in form.fields["end_date"].widget.attrs
    assert form.fields["financial_end"].widget.attrs["data-empty-hint"]
    # A live campaign's end date has its own live check instead.
    live = CampaignForm(whole=False)
    assert "data-not-before" not in live.fields["end_date"].widget.attrs


@pytest.mark.parametrize(
    ("changes", "field", "start"),
    [
        ({"end_date": "2054-10-01"}, "end_date", "The campaign end date must be"),
        ({"end_date": "2054-09-01"}, "end_date", "The campaign end date must be"),
        ({"financial_end": "2055-12-30"}, "financial_end", "A period spans"),
        ({"comparison_end": "2026-12-30"}, "comparison_end", "A period spans"),
    ],
)
def test_date_refusals_are_shown_at_the_end_field(changes, field, start):
    """An end before its start, or a period not one year long, is a field error.

    Never the generic message at the top of the page (#563).
    """
    values = campaign(modules=["financial"], financial=financial())["values"]
    complete = initial_fields(values, digest="a" * 64)
    assert complete["start_date"] == "2054-10-01"
    form = form_for(complete | changes)
    assert not form.is_valid()
    assert str(form.errors[field][0]).startswith(start)
    assert "__all__" not in form.errors


ROLE_CHOICES = [
    ("Chairperson", "Chairperson"),
    ("Member", "Member"),
    ("Staff", "Staff"),
]


def settings_form(values, *, previous=None, roles=("Chairperson", "Staff")):
    """Campaign settings' draft form, with the leader roles now in effect."""
    from parishkit.stewardship.accounts.campaign_forms import CampaignSettingsForm

    return CampaignSettingsForm(
        values,
        previous=previous,
        ministries=[("1", "First ministry"), ("2", "Second ministry")],
        funds=[("1", "Current fund"), ("2", "Comparison fund")],
        leader_choices=ROLE_CHOICES,
        leader_roles=roles,
    )


def test_leader_roles_are_written_only_when_they_change():
    """Keeping the roles in effect writes nothing; a change writes the list (#922)."""
    unchanged = settings_form(
        posted(ministry=True, ministry_leader_roles=["Staff", "Chairperson"])
    )
    assert unchanged.is_valid(), unchanged.errors
    assert "ministry_leader_roles" not in unchanged.values()
    changed = settings_form(
        posted(ministry=True, ministry_leader_roles=["Staff", "Member"])
    )
    assert changed.is_valid(), changed.errors
    assert changed.values()["ministry_leader_roles"] == ["Member", "Staff"]
    assert campaign_values(changed.values())


def test_leader_roles_need_one_role_and_only_offered_names():
    """Ministry stewardship needs a leader role; a posted name must be offered."""
    for roles in ([], ["Pastor"]):
        form = settings_form(posted(ministry=True, ministry_leader_roles=roles))
        assert not form.is_valid()
        assert "ministry_leader_roles" in form.errors
    # Without Ministry stewardship the roles are not asked about, and a saved
    # list is kept as it is.
    previous = campaign(ministry_leader_roles=["Member"])["values"]
    form = settings_form(posted(), previous=previous, roles=["Member"])
    assert form.is_valid(), form.errors
    assert form.values()["ministry_leader_roles"] == ["Member"]


def ministries_form(saved, *, whole=True, **changes):
    """Campaign settings over a saved campaign with Ministry stewardship on
    and the Ministries ``saved``, posted with ``changes``."""
    from parishkit.stewardship.accounts.campaign_forms import CampaignSettingsForm

    previous = campaign(modules=["census", "ministry"], ministry_duids=saved)["values"]
    initial = initial_fields(previous, digest="a" * 64)
    roles = {"ministry_leader_roles": ["Chairperson", "Staff"]}
    return CampaignSettingsForm(
        initial | roles | changes,
        initial=initial | roles,
        previous=previous,
        ministries=[("1", "First ministry"), ("2", "Second ministry")],
        leader_choices=ROLE_CHOICES,
        leader_roles=("Chairperson", "Staff"),
        whole=whole,
    )


@pytest.mark.parametrize("whole", [True, False], ids=["draft", "live"])
def test_an_emptied_ministry_list_is_refused_at_the_field(whole):
    """With Ministry stewardship on, a draft or live campaign keeps at least
    one Ministry (#3787), in the words the page's Save waits with."""
    form = ministries_form([1, 2], whole=whole, ministry_duids=[])
    assert not form.is_valid()
    assert dict(form.errors) == {"ministry_duids": [str(MINISTRIES_MISSING)]}
    (error,) = form.errors.as_data()["ministry_duids"]
    assert error.code == "choose_one"
    attrs = form.fields["ministry_duids"].widget.attrs
    assert attrs["data-missing-hint"] == MINISTRIES_MISSING
    # A live campaign's Ministry box is locked, so its list asks by itself.
    assert attrs.get("data-required-when") == ("ministry=on" if whole else None)
    assert attrs.get("required", False) is not whole
    assert ministries_form([1, 2], whole=whole, ministry_duids=["2"]).is_valid()


def test_a_ministry_list_saved_empty_before():
    """A draft saved without a Ministry must choose one with its next change,
    or turn Ministry stewardship off; a live campaign's other settings are
    never held by it (#3787)."""
    draft = ministries_form([], name="Renamed")
    assert not draft.is_valid() and "ministry_duids" in draft.errors
    assert ministries_form([], ministry=False).is_valid()
    live = ministries_form([], whole=False, ministry_leader_roles=["Staff"])
    assert live.is_valid(), live.errors
    attrs = live.fields["ministry_duids"].widget.attrs
    assert not {"required", "data-required-when"} & set(attrs)


def test_a_new_campaign_may_choose_its_ministries_later():
    """Create the campaign, the wizard's first step, still takes an empty
    list; Go live refuses it (#3787)."""
    form = settings_form(posted(ministry=True, ministry_leader_roles=["Staff"]))
    assert form.is_valid(), form.errors
    attrs = form.fields["ministry_duids"].widget.attrs
    assert not {"required", "data-required-when"} & set(attrs)


def test_leader_roles_help_points_to_the_users_page():
    """Sign-in rules became users (#952); a leader signs in as a user."""
    assert "import leaders on the Users page" in str(LEADER_ROLES_HELP)
    assert "sign-in rule" not in str(LEADER_ROLES_HELP)


def test_leader_roles_review_lists_the_names():
    """The review shows the names, not a Python list."""
    assert (
        display_value("ministry_leader_roles", ["Chairperson", "Staff"])
        == "Chairperson, Staff"
    )
    assert describe_changes(
        {"ministry_leader_roles": ["Chairperson", "Staff"]},
        {"ministry_leader_roles": ["Chairperson"]},
    ) == [
        {
            "label": "Ministry leader roles",
            "before": "Chairperson, Staff",
            "after": "Chairperson",
        }
    ]


# The roles in the data, and one the campaign saved that the data no longer has.
ROSTER_ROLES = [
    RosterRole("Chairperson", 12, 9),
    RosterRole("Inactive", 10, 10),
    RosterRole("Interested", 1369, 1204),
    RosterRole("Staff", 1, 1),
    RosterRole(None, 8, 8),
]
OFFERED = ["Chairperson", "Inactive", "Interested", "Staff", " "]


def test_the_leader_boxes_say_how_many_people_have_each_role():
    """People, not memberships (#3877), one or many, and none for a saved role
    nobody has, which keeps its spelling. No role given can't lead."""
    choices = role_choices(["Former Chair", "STAFF"], ROSTER_ROLES)
    assert choices == [
        ("Chairperson", "Chairperson (9 people)"),
        ("Former Chair", "Former Chair (0 people)"),
        ("Inactive", "Inactive (10 people)"),
        ("Interested", "Interested (1,204 people)"),
        ("STAFF", "STAFF (1 person)"),
    ]


def test_only_ended_memberships_are_nobody():
    """A role with no current membership is offered only when saved, with 0."""
    roles = merge_roles([("Usher", 0, None), ("Staff", 2, ["3", "4"])])
    assert role_choices([], roles) == [("Staff", "Staff (2 people)")]
    assert role_choices(["Usher"], roles)[1] == ("Usher", "Usher (0 people)")


def test_without_parishsoft_data_the_leader_boxes_have_no_numbers():
    """Nothing to count, so no number, and no line about numbers."""
    assert role_choices(["Chairperson", "Staff"], []) == [
        ("Chairperson", "Chairperson"),
        ("Staff", "Staff"),
    ]
    assert str(settings_form(None).leader_roles_note) == (
        "A role that ordinary members have makes all of them leaders."
    )


def test_a_numbered_leader_box_posts_and_saves_the_name_alone():
    """The number is only a label: the box's value and the saved list keep the
    names, and a label sent as a role is refused."""
    choices = role_choices(["Chairperson", "Staff"], ROSTER_ROLES)
    form = roles_form(
        OFFERED,
        data={"ministry_leader_roles": ["Interested", "Staff"]},
        leader_choices=choices,
    )
    boxes = list(form["ministry_leader_roles"])
    assert [box.data["value"] for box in boxes] == [name for name, _ in choices]
    assert [box.choice_label for box in boxes] == [label for _, label in choices]
    assert form.leader_roles_note == (
        "The numbers are the people with each role in the latest ParishSoft data, "
        "in any Ministry. "
        "A role that ordinary members have makes all of them leaders."
    )
    assert form.is_valid(), form.errors
    assert form.values()["ministry_leader_roles"] == ["Interested", "Staff"]
    form = roles_form(
        OFFERED,
        data={"ministry_leader_roles": ["Staff (1 person)"]},
        leader_choices=choices,
    )
    assert not form.is_valid() and "ministry_leader_roles" in form.errors


def roles_form(ticked, *, offered=OFFERED, previous=None, data=None, **options):
    """Campaign settings as the page posts it: the ticked boxes, and those drawn."""
    from parishkit.stewardship.accounts.campaign_forms import CampaignSettingsForm

    values = posted(
        ministry=True,
        ministry_duids=["1"],
        ministry_leader_roles=["Chairperson", "Staff"],
    )
    values["ministry_active_roles"] = ticked
    if offered is not None:
        values["ministry_roles_offered"] = json.dumps(offered)
    options.setdefault("leader_choices", [*ROLE_CHOICES, ("Inactive", "Inactive")])
    return CampaignSettingsForm(
        values | (data or {}),
        previous=previous,
        ministries=[("1", "First ministry"), ("2", "Second ministry")],
        funds=[("1", "Current fund"), ("2", "Comparison fund")],
        leader_roles=("Chairperson", "Staff"),
        roster_roles=ROSTER_ROLES,
        **options,
    )


def without(*names):
    """Every drawn box ticked but these."""
    return [name for name in OFFERED if name not in names]


def test_the_roles_that_count_are_boxes_with_their_memberships():
    """One box a role, all ticked, the missing role last and no role's name."""
    form = roles_form(OFFERED)
    assert [(box.value, box.label) for box in form.role_boxes] == [
        ("Chairperson", "Chairperson (12 memberships)"),
        ("Inactive", "Inactive (10 memberships)"),
        ("Interested", "Interested (1,369 memberships)"),
        ("Staff", "Staff (1 membership)"),
        (" ", "No role given (8 memberships)"),
    ]
    assert form.initial["ministry_active_roles"] == OFFERED
    assert json.loads(form.initial["ministry_roles_offered"]) == OFFERED
    previous = campaign(ministry_inactive_roles=[None, "Former"])["values"]
    form = roles_form(OFFERED, previous=previous)
    assert [(box.value, box.counts) for box in form.role_boxes] == [
        ("Chairperson", True),
        ("Former", False),
        ("Inactive", True),
        ("Interested", True),
        ("Staff", True),
        (" ", False),
    ]
    assert "Former (0 memberships)" in [box.label for box in form.role_boxes]


def test_only_the_unticked_roles_are_saved():
    """All ticked writes nothing; ticking a saved one again clears it."""
    form = roles_form(OFFERED)
    assert form.is_valid(), form.errors
    assert "ministry_inactive_roles" not in form.values()
    form = roles_form(without("Inactive", " "))
    assert form.is_valid(), form.errors
    assert form.values()["ministry_inactive_roles"] == ["Inactive", None]
    assert campaign_values(form.values())
    previous = campaign(ministry_inactive_roles=["inactive"])["values"]
    form = roles_form(OFFERED, previous=previous)
    assert form.is_valid(), form.errors
    assert form.values()["ministry_inactive_roles"] == []
    # Unchanged: the saved spelling stays, so there is nothing to review.
    form = roles_form(without("Inactive"), previous=previous)
    assert form.is_valid(), form.errors
    assert form.values()["ministry_inactive_roles"] == ["inactive"]


@pytest.mark.parametrize("offered", [without("Inactive"), None, [], "Inactive"])
def test_a_role_the_page_did_not_draw_stays_as_it_is(offered):
    """A role new since the page was drawn counts, and an old page changes none."""
    drawn = offered if type(offered) is list else []
    form = roles_form(drawn, offered=offered)
    assert form.is_valid(), form.errors
    assert "ministry_inactive_roles" not in form.values()
    previous = campaign(ministry_inactive_roles=["Inactive"])["values"]
    form = roles_form(drawn, offered=offered, previous=previous)
    assert form.is_valid(), form.errors
    assert form.values()["ministry_inactive_roles"] == ["Inactive"]


def test_one_role_must_count():
    """Nothing ticked is refused at the boxes, unless a leader role's box was
    drawn, which counts; nothing is asked without Ministry."""
    form = roles_form([], offered=["Inactive", "Interested"])
    assert not form.is_valid()
    assert "ministry_active_roles" in form.errors
    form = roles_form([], data={"ministry_leader_roles": ["Chairperson"]})
    assert form.is_valid(), form.errors
    form = roles_form([], data={"ministry": ""})
    assert "ministry_active_roles" not in form.errors


def test_a_leader_role_always_counts():
    """A leader role's box is drawn ticked and disabled (Administrator,
    2026-12-17), and counts whatever was sent for it: never refused."""
    form = roles_form(OFFERED)
    boxes = {
        box.data["value"]: box.data["attrs"] for box in form["ministry_active_roles"]
    }
    for name in ("Chairperson", "Staff"):
        assert boxes[name]["disabled"] and boxes[name]["checked"]
        assert boxes[name]["data-led"] == "on"
    assert "disabled" not in boxes["Inactive"]
    assert boxes["Inactive"]["data-active-role"] == "inactive"
    # A disabled box isn't sent: Staff still counts.
    form = roles_form(without("Staff", "Inactive"))
    assert form.is_valid(), form.errors
    assert form.values()["ministry_inactive_roles"] == ["Inactive"]
    # Made a leader while unticked, it counts too, at once.
    added = {"ministry_leader_roles": ["Chairperson", "Inactive"]}
    form = roles_form(without("Inactive"), data=added)
    assert form.is_valid(), form.errors
    assert "ministry_inactive_roles" not in form.values()
    # No longer a leader, its box is the reader's again.
    form = roles_form(without("Staff"), data={"ministry_leader_roles": ["Chairperson"]})
    assert form.is_valid(), form.errors
    assert form.values()["ministry_inactive_roles"] == ["Staff"]
    assert (
        "disabled"
        not in {
            box.data["value"]: box.data["attrs"]
            for box in form["ministry_active_roles"]
        }["Staff"]
    )


def test_the_roles_that_count_in_the_review():
    """The review says which roles count, in words."""
    for names, words in (
        (None, "All roles"),
        ([], "All roles"),
        (["Inactive", None], "All except Inactive, No role given"),
    ):
        assert display_value("ministry_inactive_roles", names) == words
    (change,) = describe_changes({}, {"ministry_inactive_roles": ["Inactive"]})
    assert {key: str(value) for key, value in change.items()} == {
        "label": "Roles that count as active",
        "before": "All roles",
        "after": "All except Inactive",
    }


@pytest.mark.parametrize("sent", [None, "", "{", "{}", "[" * 200_000])
def test_a_malformed_list_of_drawn_roles_is_none(sent):
    """The page's hidden list, posted by hand, is ignored rather than a fault."""
    assert posted_values(sent) == []


def locked_live(data, *, open_fields=frozenset({"end_date"})):
    """A live campaign's posted form, its Ministries locked since it was drawn."""
    from django.http import QueryDict

    from parishkit.stewardship.accounts.campaign_forms import CampaignSettingsForm
    from parishkit.stewardship.accounts.campaign_views import lock_settings

    posted = QueryDict(mutable=True)
    for name, value in data.items():
        posted.setlist(name, value if isinstance(value, list) else [value])
    return lock_settings(
        CampaignSettingsForm(
            posted,
            initial={"ministry_duids": [1, 2]},
            previous={"ministry_duids": [1, 2]},
            ministries=[("1", "First ministry"), ("2", "Second ministry")],
            whole=False,
        ),
        open_fields=open_fields,
        reason="Locked now.",
    )


def refuse(form, open_fields=frozenset({"end_date"})):
    """What the view does first with a posted form."""
    from parishkit.stewardship.accounts.campaign_views import _refuse_locked_changes

    _refuse_locked_changes(form, open_fields, "Locked now.", {})


def test_removing_every_ministry_of_a_locked_list_says_why():
    """A list with nothing chosen is not sent; ministries_offered says it was
    open, so the change is refused with the reason (#3806)."""
    from parishkit.stewardship.storage import StaleRecordError

    with pytest.raises(StaleRecordError) as refused:
        refuse(locked_live({"ministries_offered": "on"}))
    assert "Locked now." in str(refused.value.refusal.fix)


@pytest.mark.parametrize(
    "data",
    [
        {},
        {"ministries_offered": ""},
        {"ministries_offered": "on", "ministry_duids": ["1", "2"]},
    ],
)
def test_a_locked_list_that_did_not_change_is_not_refused(data):
    """A post without the field is read as before, and so is the list as it
    was saved."""
    refuse(locked_live(data))


def test_an_open_list_is_never_refused_as_locked():
    """While the list is open its own rule answers, not the lock."""
    names = frozenset({"end_date", "ministry_duids"})
    refuse(locked_live({"ministries_offered": "on"}, open_fields=names), names)


@pytest.mark.parametrize("is_open", [True, False])
def test_the_page_says_its_ministry_list_was_open_only_while_it_is(is_open):
    """A locked list is not sent, which must not read as an emptied one."""
    import re

    from django.template.loader import render_to_string

    names = {"end_date"} | ({"ministry_duids"} if is_open else set())
    form = locked_live({}, open_fields=frozenset(names))
    html = render_to_string("stewardship/campaign-fields.html", {"form": form})
    (group,) = re.findall(
        r'<fieldset id="ministry-selections".*?</fieldset>', html, re.S
    )
    assert ('name="ministries_offered"' in group) is is_open
    assert html.count('name="ministries_offered"') == is_open
