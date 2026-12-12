"""A refused group of choices is said after its choices, at the group
(#3065, #3066), without a database.

Create the campaign and Campaign settings draw the campaign modules, the
Ministry leader roles and the Families section's Basic presets, Family
groups and Member statuses as fieldsets with an id: each says its refusal
in a reserved line after its choices ("<id>_error", holding an invisible
copy of its longest refusal), is described by that line while refused and
has every choice marked, and the error summary links to its first choice.
Each group's live words are the server's own, an incomplete Families
choice is said only by its group (the count line shows no count), and a
refusal longer than a group's reserved line keeps its own room. The browser
checks are in ``browser/test_refused_choice_groups.py``.
"""

import re

from django.template.loader import render_to_string
from django.utils.html import escape

from parishkit.stewardship.accounts import families_choice as choice
from parishkit.stewardship.accounts.admin_editing import summary_errors
from parishkit.stewardship.accounts.campaign_create_views import families_rule
from parishkit.stewardship.accounts.campaign_forms import (
    MODULE_FIELDS,
    MODULES_MISSING,
    MODULES_REFUSED,
    ROLES_MISSING,
    CampaignSettingsForm,
)

ROLES = ["Chairperson", "Staff"]
SOURCE = choice.Source(
    None,
    None,
    (choice.Group(7, "Active", 1), choice.Group(8, "Staff", 1)),
    ((True, 7, "Active", frozenset({"Active"}), frozenset({"Active"})),),
)
SENT = {
    "name": "Annual stewardship",
    "timezone": "America/New_York",
    "start_date": "2054-10-01",
    "end_date": "2054-10-31",
    "census": "on",
    "base_digest": "a" * 64,
}


def bound(changes, *, source=None):
    """Create the campaign's form bound to ``SENT`` with ``changes`` (a None
    value leaves the field out), with the Families section over ``source``
    if given, judged as the view does."""
    data = {
        name: value for name, value in (SENT | changes).items() if value is not None
    }
    form = CampaignSettingsForm(
        data,
        previous={},
        leader_choices=[(role, role) for role in ROLES],
        leader_roles=ROLES,
    )
    if source is not None:
        choice.add_fields(form, source)
    if form.is_valid() and source is not None:
        families_rule(form)
    return form


def drawn(form):
    """The form's fields as the page draws them."""
    families = choice.section_context(form) if choice.PRESET in form.fields else None
    return render_to_string(
        "stewardship/campaign-fields.html", {"form": form, "families": families}
    )


def group_of(html, group_id):
    """The group's fieldset: its opening tag and everything in it."""
    start = html.rindex("<fieldset", 0, html.index(f'id="{group_id}"'))
    return html[start : html.index("</fieldset>", start)]


def assert_refused_at(html, group_id, words, size, *, held=False):
    """The group is described by its line, every choice in it is marked,
    and the line, after the last choice, says ``words`` over an invisible
    copy of ``size`` (and, ``held`` for a group components/choice-group.html
    draws, of ``words`` too, so a longer refusal keeps its room)."""
    group = group_of(html, group_id)
    opening = group[: group.index(">") + 1]
    (described,) = re.findall(r'aria-describedby="([^"]*)"', opening)
    assert f"{group_id}_error" in described.split()
    choices = re.findall(r"<input[^>]*>", group)
    assert len(choices) >= 2
    assert all('aria-invalid="true"' in box for box in choices), choices
    line = group.index('<div class="field-error-line" role="status">')
    assert line > group.rindex("<input")
    assert group[line:].startswith(
        '<div class="field-error-line" role="status">'
        f'<span class="field-error-size" aria-hidden="true">{size}</span>'
        + (
            f'<span class="field-error-size" data-refusal-size aria-hidden="true">'
            f"{words}</span>"
            if held
            else ""
        )
        + f'<ul class="errorlist" id="{group_id}_error"><li>{words}</li></ul></div>'
    )


def test_no_module_is_refused_at_the_module_group():
    """The modules' "at least one" stays the form's own error (code
    choose_one) in the group's own words, drawn at the group and never at
    the top of the form; every box is marked and the summary links to the
    first."""
    form = bound(dict.fromkeys(MODULE_FIELDS))
    assert not form.is_valid()
    (error,) = form.non_field_errors().as_data()
    assert error.code == MODULES_REFUSED and error.message == MODULES_MISSING
    assert list(form.module_errors) == [str(MODULES_MISSING)]
    assert not form.top_errors
    assert summary_errors(form) == [
        {"field_id": "id_census", "message": str(MODULES_MISSING)}
    ]
    html = drawn(form)
    assert_refused_at(html, "campaign-modules", MODULES_MISSING, MODULES_MISSING)
    assert "errorlist nonfield" not in html
    boxes = re.findall(
        r'<input type="checkbox" name="(\w+)"[^>]*>', group_of(html, "campaign-modules")
    )
    assert boxes == list(MODULE_FIELDS)


def test_other_own_errors_stay_at_the_top():
    """A form-level error that is not the modules' (financial settings
    without Financial stewardship) stays at the top; the module group's
    line stays reserved and hidden, the group undescribed."""
    form = bound({"financial_start": "2055-01-01"})
    assert not form.is_valid()
    assert not form.module_errors and len(form.top_errors) == 1
    html = drawn(form)
    assert '<ul class="errorlist nonfield">' in html
    group = group_of(html, "campaign-modules")
    assert "aria-describedby" not in group[: group.index(">")]
    assert (
        '<ul class="errorlist" id="campaign-modules_error" hidden><li></li></ul>'
        in (group)
    )
    assert 'aria-invalid="true"' not in group
    assert summary_errors(form)[0]["field_id"] is None


def test_refused_leader_roles_say_it_after_their_boxes():
    """Ministry stewardship with no role: the roles' fieldset (the field's
    id) is described by its line after the boxes, the summary linking to
    the first box."""
    form = bound({"ministry": "on"})
    assert not form.is_valid()
    html = drawn(form)
    assert_refused_at(
        html, "id_ministry_leader_roles", ROLES_MISSING, ROLES_MISSING, held=True
    )
    group = group_of(html, "id_ministry_leader_roles")
    assert f'data-require-one data-missing-hint="{ROLES_MISSING}"' in group
    # The legend and its "i" come first, then the boxes.
    assert group.index("<legend") < group.index("tip-toggle") < group.index("<input")
    assert summary_errors(form) == [
        {
            "field_id": "id_ministry_leader_roles_0",
            "message": "Ministry leader roles: Choose at least one role.",
        }
    ]


def test_an_unrefused_group_keeps_its_line_reserved():
    """A group drawn without a refusal still has its line, hidden, holding
    the room of its longest refusal; nothing in it is marked."""
    form = bound(
        {
            "ministry": "on",
            "ministry_leader_roles": ["Staff"],
            choice.MODE: "basic",
            choice.PRESET: "active_parishioners",
        },
        source=SOURCE,
    )
    assert form.is_valid(), form.errors
    html = drawn(form)
    for group_id, size in (
        ("campaign-modules", MODULES_MISSING),
        ("id_ministry_leader_roles", ROLES_MISSING),
        ("id_families_preset", choice.NO_MATCH),
        ("id_families_groups", choice.NO_MATCH),
        ("id_families_statuses", choice.NO_STATUS_CHOSEN),
    ):
        group = group_of(html, group_id)
        assert (
            f'<span class="field-error-size" aria-hidden="true">{size}</span>'
            f'<ul class="errorlist" id="{group_id}_error" hidden><li></li></ul>'
        ) in group, group_id
        assert 'aria-invalid="true"' not in group, group_id
        assert f"{group_id}_error" not in group[: group.index(">")], group_id


def test_the_families_choices_are_refused_at_their_groups():
    """Basic with no preset, Advanced with no Family group, or with no
    Member status: each is said in its group's line after its choices,
    the summary linking to the first choice. A preset's or the groups'
    line keeps the room of "no Family matches", their longest refusal."""
    cases = (
        (
            {choice.MODE: "basic"},
            choice.PRESET,
            choice.NO_PRESET_CHOSEN,
            choice.NO_MATCH,
        ),
        (
            {choice.MODE: "advanced", choice.STATUSES: ["Active"]},
            choice.GROUPS,
            choice.NO_GROUP_CHOSEN,
            choice.NO_MATCH,
        ),
        (
            {choice.MODE: "advanced", choice.GROUPS: ["7"]},
            choice.STATUSES,
            choice.NO_STATUS_CHOSEN,
            choice.NO_STATUS_CHOSEN,
        ),
    )
    for changes, name, words, size in cases:
        form = bound(changes, source=SOURCE)
        assert list(form.errors) == [name], form.errors
        html = drawn(form)
        assert_refused_at(html, f"id_{name}", words, size, held=name != choice.PRESET)
        (item,) = summary_errors(form)
        assert item["field_id"] == f"id_{name}_0"


def test_a_basic_preset_matching_nothing_is_refused_at_its_group():
    """A preset no Family in the data matches is refused at the Basic
    panel in the no-match words its line is sized for."""
    staff_only = choice.Source(None, None, (choice.Group(8, "Staff", 1),), ())
    form = bound(
        {choice.MODE: "basic", choice.PRESET: "active_parishioners"},
        source=staff_only,
    )
    assert list(form.errors) == [choice.PRESET]
    assert_refused_at(
        drawn(form), "id_families_preset", choice.NO_MATCH, choice.NO_MATCH
    )


def test_the_registered_choice_links_to_its_drawn_radio():
    """The binary choice draws its own radios (choice-pair.html); a refusal
    of it (only a post built by hand can bring one) links to the first of
    them."""
    form = bound(
        {choice.MODE: "advanced", choice.REGISTERED: "sometimes"}, source=SOURCE
    )
    assert not form.is_valid()
    (item,) = summary_errors(form)
    assert item["field_id"] == "families-registered_0"
    assert 'id="families-registered_0"' in drawn(form)


def test_each_group_says_the_servers_own_words():
    """Each group's data-missing-hint, which the page's live check says and
    the gate holds the button with, is the server's own refusal (one
    constant each), so the two never drift apart (#3066 review)."""
    form = bound(
        {
            "ministry": "on",
            "ministry_leader_roles": ["Staff"],
            choice.MODE: "basic",
            choice.PRESET: "active_parishioners",
        },
        source=SOURCE,
    )
    assert form.is_valid(), form.errors
    html = drawn(form)
    for group_id, words in (
        ("campaign-modules", MODULES_MISSING),
        ("id_ministry_leader_roles", ROLES_MISSING),
        ("id_families_preset", choice.NO_PRESET_CHOSEN),
        ("id_families_groups", choice.NO_GROUP_CHOSEN),
        ("id_families_statuses", choice.NO_STATUS_CHOSEN),
    ):
        opening = group_of(html, group_id)
        opening = opening[: opening.index(">")]
        assert f'data-missing-hint="{words}"' in opening, group_id
    assert f'data-no-match="{choice.NO_MATCH}"' in html
    # And the server refuses in those words.
    refused = bound({"ministry": "on"})
    assert not refused.is_valid()
    assert refused.errors["ministry_leader_roles"] == [ROLES_MISSING]


def test_a_removed_role_keeps_the_room_of_its_longer_refusal():
    """A ticked role the roster no longer offers is refused in Django's
    longer words; the roles' line holds an invisible copy of them, so it
    keeps their room once the first tick clears them (#3066 review)."""
    form = bound({"ministry": "on", "ministry_leader_roles": ["Gone role"]})
    assert not form.is_valid()
    (words,) = form.errors["ministry_leader_roles"]
    assert "Gone role" in words and len(words) > len(ROLES_MISSING)
    assert_refused_at(
        drawn(form), "id_ministry_leader_roles", words, ROLES_MISSING, held=True
    )


def test_the_member_statuses_tip_describes_their_group():
    """The tip under the Member statuses' boxes has an id and describes the
    group, after Django's own descriptions (#3066 review)."""
    form = bound({choice.MODE: "advanced", choice.GROUPS: ["7"]}, source=SOURCE)
    html = drawn(form)
    group = group_of(html, "id_families_statuses")
    (described,) = re.findall(r'aria-describedby="([^"]*)"', group[: group.index(">")])
    assert described.split() == [
        "id_families_statuses_error",
        "id_families_statuses_help",
    ]
    tip = escape(form.fields[choice.STATUSES].tip)
    assert f'<p class="help" id="id_families_statuses_help">{tip}</p>' in group
    unrefused = bound(
        {choice.MODE: "advanced", choice.GROUPS: ["7"], choice.STATUSES: ["Active"]},
        source=SOURCE,
    )
    group = group_of(drawn(unrefused), "id_families_statuses")
    assert 'aria-describedby="id_families_statuses_help"' in group[: group.index(">")]


def test_choice_group_fields_are_flat_and_labelled():
    """components/choice-group.html draws its boxes as one flat list and a
    legend from the field's label, and leaves off a widget class: every
    field it draws has a label, no option groups and no widget class."""
    form = bound({}, source=SOURCE)
    for name in ("ministry_leader_roles", choice.GROUPS, choice.STATUSES):
        field = form.fields[name]
        assert field.label, name
        assert all(
            not isinstance(label, (list, tuple)) for _value, label in field.choices
        ), name
        assert "class" not in field.widget.attrs, name


def test_an_incomplete_choice_is_said_only_by_its_group():
    """An incomplete Families choice is said in its group's line; the count
    line shows no count and keeps the words only as its reason, which holds
    Create the campaign (#3066 review). A complete choice is counted."""
    incomplete = choice.posted_line(
        SOURCE, {choice.MODE: "advanced", choice.STATUSES: ["Active"]}
    )
    assert incomplete == {
        "count": "",
        "emailable": "",
        "matches": 0,
        "reason": str(choice.NO_GROUP_CHOSEN),
    }
    assert choice.posted_line(None, {choice.MODE: "basic"})["reason"] == str(
        choice.NO_PRESET_CHOSEN
    )
    complete = choice.posted_line(
        SOURCE, {choice.MODE: "basic", choice.PRESET: "active_parishioners"}
    )
    assert complete["matches"] == 1 and "reason" not in complete
    form = bound({choice.MODE: "advanced", choice.STATUSES: ["Active"]}, source=SOURCE)
    html = drawn(form)
    assert (
        '<p class="help families-preview" role="status" data-families-preview'
        f' data-matches="0" data-reason="{choice.NO_GROUP_CHOSEN}">'
        "<span data-families-count></span>"
    ) in html
