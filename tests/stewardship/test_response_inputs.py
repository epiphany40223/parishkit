"""Enumerated dependencies of the first executable census form contract."""

from copy import deepcopy
from dataclasses import replace

import pytest

from parishkit.stewardship.responses.inputs import (
    FAMILY_FIELDS,
    MEMBER_FIELDS,
    FormInputsUnavailable,
    census_inputs,
    definition_digest,
)


@pytest.fixture
def inputs():
    """A scoped synthetic Family with one active and one inactive household Member."""
    return {
        "family": {
            "familyDUID": 1,
            "portal_eligible": True,
            "firstName": "A",
            "lastName": "Family",
            "mailingName": "A Family",
            "envelopeNumber": 0,
        },
        "members": [
            {
                "memberDUID": 10,
                "family_key": "1",
                "active": True,
                "deceased": False,
                "firstName": "A",
                "middleName": "",
                "lastName": "Family",
            },
            {
                "memberDUID": 11,
                "family_key": "1",
                "active": False,
                "deceased": False,
                "firstName": "Inactive",
                "lastName": "Family",
            },
        ],
        "contacts": {
            "10": {
                "owner_kind": "member",
                "owner_key": "10",
                "available": ["email", "home"],
                "emails": [{"value": "a@example.org", "valid": True}],
                "phones": {"home": "5025550100"},
            }
        },
        "configuration": {
            "modules": ["census"],
            "name": "Census",
            "start_date": "2026-10-01",
            "end_date": "2026-10-31",
            "timezone": "America/New_York",
            "additional_information": True,
            "content_versions": {"welcome": "v1", "review": "r1"},
        },
    }


def digest(inputs):
    """Use the same complete builder as issuance and final-validation adapters."""
    return census_inputs(**inputs).projection_digest


def test_household_fields_preserve_explicit_unavailable_source(inputs):
    """Primary/postal fields of the Family record cannot establish a home or
    mailing address."""
    before = digest(inputs)
    inputs["family"].update(
        primaryAddress1="Private source contact",
        primaryCity="A locality",
        homeAddressLine1="unverified",
    )
    assert digest(inputs) == before
    fields = {
        field.field: field
        for field in census_inputs(**inputs).fields
        if field.entity == "family"
    }
    for name in [*(field.name for field in FAMILY_FIELDS), "registration_date"]:
        assert not fields[name].source.available and fields[name].source.value is None


def test_the_registration_date_is_shown_and_a_dependency(inputs):
    """A record without one reads as it did before the date was read (#3306):
    a form open across the upgrade needs no new version, and one open while
    the date appears or changes is reviewed again."""
    seen = [digest(inputs)]
    for day in ("2001-05-06", "2001-05-07"):
        inputs["family"]["registrationDate"] = day
        (shown,) = [
            field.source
            for field in census_inputs(**inputs).fields
            if field.field == "registration_date"
        ]
        assert shown.available and shown.value == day
        seen.append(digest(inputs))
    assert len(set(seen)) == 3


def test_the_opt_out_flag_is_a_dependency(inputs):
    """ParishSoft's flag is the opt-out the form draws (#3273), so a form open
    while it appears or changes is reviewed again; a null one is no flag."""
    seen = [digest(inputs)]
    inputs["family"]["sendNoMail"] = None
    assert digest(inputs) == seen[0]
    for flag in (False, True):
        inputs["family"]["sendNoMail"] = flag
        seen.append(digest(inputs))
        (field,) = [
            field
            for field in census_inputs(**inputs).fields
            if field.field == "email_opt_out"
        ]
        assert (field.source.available, field.source.value) == (True, flag)
    assert len(set(seen)) == 3


@pytest.mark.parametrize("change", ["country", "limit", "region"])
def test_household_validation_definitions_are_relevant_dependencies(
    inputs, monkeypatch, change
):
    """An open form must re-review changes to offered countries or address rules."""
    from parishkit.stewardship.responses import inputs as owner

    before = digest(inputs)
    if change == "country":
        choices = owner.country_choices()
        monkeypatch.setattr(owner, "country_choices", lambda: choices[:-1])
    elif change == "limit":
        monkeypatch.setattr(
            owner, "ADDRESS_LIMITS", dict(owner.ADDRESS_LIMITS) | {"line1": 201}
        )
    else:
        regions = owner.us_regions()
        monkeypatch.setattr(owner, "us_regions", lambda: regions - {"KY"})
    assert digest(inputs) != before


@pytest.mark.parametrize("field", MEMBER_FIELDS, ids=lambda field: field.name)
def test_every_editable_ui_field_is_a_dependency(inputs, field):
    before = digest(inputs)
    if field.name == "email":
        inputs["contacts"]["10"]["emails"][0]["value"] = "changed@example.org"
    elif field.kind.value == "phone":
        inputs["contacts"]["10"]["available"].append(field.source_name)
        inputs["contacts"]["10"]["phones"][field.source_name] = "+12025550123"
    else:
        inputs["members"][0][field.source_name] = (
            "2000-01-01" if field.kind.value == "date" else "changed"
        )
    assert digest(inputs) != before
    projected = census_inputs(**inputs)
    assert {value.field for value in projected.fields if value.entity == "member"} == {
        field.name for field in MEMBER_FIELDS
    } | {"moved_household", "deceased_status", "death_date"}


@pytest.mark.parametrize(
    "field", ["firstName", "lastName", "mailingName", "envelopeNumber"]
)
def test_every_displayed_family_value_is_a_dependency(inputs, field):
    before = digest(inputs)
    inputs["family"][field] = 2 if field == "envelopeNumber" else "changed"
    assert digest(inputs) != before


def test_live_submit_recipient_is_a_dependency_without_financial_module(inputs):
    """The final parish-named action is reviewed even on census-only forms."""
    inputs["parish_name"] = "Original Parish"
    before = digest(inputs)
    inputs["parish_name"] = "Renamed Parish"
    assert digest(inputs) != before


@pytest.mark.parametrize(
    "operation", ["add", "remove", "deactivate", "activate", "deceased"]
)
def test_membership_changes_are_not_limited_to_original_ids(inputs, operation):
    before = digest(inputs)
    if operation == "add":
        member = {**inputs["members"][0], "memberDUID": 12}
        inputs["members"].append(member)
    elif operation == "remove":
        inputs["members"].pop(0)
    elif operation == "deactivate":
        inputs["members"][0]["active"] = False
    elif operation == "activate":
        inputs["members"][1]["active"] = True
    else:
        inputs["members"][0]["deceased"] = True
    assert digest(inputs) != before


def test_canonical_equivalence_and_order_do_not_invalidate(inputs):
    before = digest(inputs)
    inputs["members"].reverse()
    inputs["members"][1]["firstName"] = " A "
    inputs["contacts"]["10"]["emails"][0]["value"] = "A@EXAMPLE.ORG"
    assert digest(inputs) == before


def test_unrelated_values_are_not_dependencies(inputs):
    before = digest(inputs)
    inputs["members"][1]["firstName"] = "Other inactive name"
    inputs["members"][0]["unrelated_provider_metadata"] = "changed"
    inputs["contacts"]["999"] = {"unrelated": "private"}
    inputs["family"]["modified_at"] = "later"
    inputs["configuration"]["email_schedule"] = "later"
    inputs["configuration"]["content_versions"]["admin"] = "new"
    assert digest(inputs) == before


@pytest.mark.parametrize(
    "field,value",
    [
        ("name", "New census"),
        ("timezone", "America/Chicago"),
        ("additional_information", False),
    ],
)
def test_relevant_definition_changes_require_review(inputs, field, value):
    before = digest(inputs)
    inputs["configuration"][field] = value
    assert digest(inputs) != before


def test_content_versions_require_review(inputs):
    before = digest(inputs)
    inputs["configuration"]["content_versions"]["review"] = "r2"
    assert digest(inputs) != before


@pytest.mark.parametrize("enabled", [False, True])
def test_member_content_revision_is_relevant_only_with_census(inputs, enabled):
    """Selected Member instructions are concurrent inputs only when displayed."""
    if not enabled:
        inputs["configuration"].update(modules=["ministry"], ministry_duids=[])
    before = definition_digest(inputs["configuration"])
    inputs["configuration"]["content_versions"]["member_census"] = "new-member-intro"
    assert (definition_digest(inputs["configuration"]) != before) is enabled


@pytest.mark.parametrize(
    "change", ["missing_field", "missing_contact", "unavailable_contact"]
)
def test_unavailability_is_not_a_fabricated_blank(inputs, change):
    inputs["members"][0]["middleName"] = None
    inputs["contacts"]["10"]["emails"] = []
    before = digest(inputs)
    if change == "missing_field":
        del inputs["members"][0]["middleName"]
    elif change == "missing_contact":
        del inputs["contacts"]["10"]
    else:
        inputs["contacts"]["10"]["available"].remove("email")
    assert digest(inputs) != before


@pytest.mark.parametrize(
    "violation",
    [
        "foreign_member",
        "foreign_contact",
        "duplicate",
        "ineligible",
        "unsupported_module",
    ],
)
def test_untrusted_or_unsupported_scope_is_rejected(inputs, violation):
    if violation == "foreign_member":
        inputs["members"][0]["family_key"] = "2"
    elif violation == "foreign_contact":
        inputs["contacts"]["10"]["owner_key"] = "11"
    elif violation == "duplicate":
        inputs["members"].append(deepcopy(inputs["members"][0]))
    elif violation == "ineligible":
        inputs["family"]["portal_eligible"] = False
    else:
        inputs["configuration"]["modules"].append("financial")
    with pytest.raises(
        FormInputsUnavailable, match="^The Family form inputs are unavailable.$"
    ):
        census_inputs(**inputs)


def test_builder_never_alters_provider_inputs(inputs):
    original = deepcopy(inputs)
    census_inputs(**inputs)
    assert inputs == original


def test_relationship_context_is_a_displayed_dependency(inputs):
    before = digest(inputs)
    inputs["members"][0]["memberType"] = "Head"
    assert digest(inputs) != before


def test_phone_punctuation_equivalence_does_not_invalidate(inputs):
    before = digest(inputs)
    inputs["contacts"]["10"]["phones"]["home"] = "+1 (502) 555-0100"
    assert digest(inputs) == before
    inputs["contacts"]["10"]["phones"]["home"] += " x7"
    assert digest(inputs) != before


@pytest.mark.parametrize(
    "name,value",
    [("firstName", "x" * 101), ("sex", "x" * 101), ("birthdate", "2025-02-29")],
)
def test_unusable_member_source_never_issues_a_baseline(inputs, name, value):
    inputs["members"][0][name] = value
    with pytest.raises(FormInputsUnavailable):
        census_inputs(**inputs)


@pytest.mark.parametrize("length", [101, 257, 8192])
def test_oversized_source_phone_has_controlled_unavailability(inputs, length):
    inputs["contacts"]["10"]["phones"]["home"] = "x" * length
    with pytest.raises(FormInputsUnavailable):
        census_inputs(**inputs)


def test_ministry_only_omits_hidden_census_validation_and_dependencies(inputs):
    """Only displayed identity/roster, not hidden census data, affects this form."""
    from parishkit.stewardship.responses.ministry import MinistryInputs, MinistryOption

    inputs["configuration"].update(modules=["ministry"], ministry_duids=[4])
    inputs["ministries"] = MinistryInputs((MinistryOption(4, "Choir"),), ((10, (4,)),))
    before = census_inputs(**inputs)
    assert before.modules == ("ministry",)
    assert {field.field for field in before.fields if field.entity == "family"} == {
        "firstName",
        "lastName",
        "mailingName",
    }
    assert {
        field.field for field in before.fields if field.entity == "member_context"
    } == {"relationship", "first_name", "last_name"}
    assert not any(field.entity == "member" for field in before.fields)
    inputs["members"][0].update(birthdate="not a date", sex={"malformed": True})
    inputs["contacts"]["10"] = {"private": "unrelated contacts"}
    inputs["family"]["envelopeNumber"] = "new envelope"
    assert census_inputs(**inputs).projection_digest == before.projection_digest


def test_ministry_projection_covers_catalog_and_roster_changes(inputs):
    """Offered options and current participation both require renewed review."""
    from parishkit.stewardship.responses.ministry import MinistryInputs, MinistryOption

    inputs["configuration"].update(
        modules=["census", "ministry"], ministry_duids=[4, 9]
    )
    options = (MinistryOption(4, "Choir"), MinistryOption(9, "Food pantry"))
    inputs["ministries"] = MinistryInputs(options, ((10, (4,)),))
    before = digest(inputs)
    inputs["ministries"] = MinistryInputs(options, ((10, (4, 9)),))
    assert digest(inputs) != before
    inputs["ministries"] = MinistryInputs(options[:1], ((10, (4,)),))
    assert digest(inputs) != before


def test_enabled_ministry_requires_complete_scoped_inputs(inputs):
    """Missing or foreign roster identities cannot issue a partial baseline."""
    from parishkit.stewardship.responses.ministry import MinistryInputs

    inputs["configuration"].update(modules=["ministry"], ministry_duids=[])
    for value in (None, MinistryInputs((), ((999, ()),))):
        inputs["ministries"] = value
        with pytest.raises(FormInputsUnavailable):
            census_inputs(**inputs)


def test_form_projection_is_pinned(inputs):
    """A value read or compared differently must come with a raised version.

    An open form whose projection digest alone changes cannot be submitted
    (#3265), and nothing else notices a forgotten version. The real readers run
    over fixed records of every module. The definition digest is replaced by a
    constant: a form with another definition reloads by itself, and the digest
    holds library versions and country names, which this must not depend on.
    """
    from parishkit.stewardship.responses.comparison import COMPARISON_VERSION
    from parishkit.stewardship.responses.financial_inputs import (
        financial_definition,
        financial_inputs,
        giving_observation,
    )
    from parishkit.stewardship.responses.inputs import PROJECTION_VERSION
    from parishkit.stewardship.responses.ministry import ministry_inputs

    from .financial_factory import CAMPAIGN, configuration, cursor, record

    # The year label differs from the pledge's period, and one Ministry is
    # inactive upstream: both once changed the projection alone (#1923, #1267).
    share = {"id": str(CAMPAIGN), "label": "Online", "free_text": True}
    values = configuration() | {
        "modules": ["census", "financial", "ministry"],
        "ministry_duids": [4, 9],
        "year_label": "2054",
        "share_options": [share],
    }
    scope = financial_definition(values, campaign_id=CAMPAIGN)
    inputs["members"][0].update(
        memberType="Head",
        nickName=" Al ",
        birthdate="1980-02-03",
        sex="F",
        maritalStatus="married",
        language=None,
    )
    contact = inputs["contacts"]["10"]
    contact["available"].append("mobile")
    contact["phones"]["mobile"] = "+44 20 7946 0000 x7"
    contact["emails"].append({"value": "B@Example.org", "valid": True})
    built = census_inputs(
        **inputs | {"configuration": values},
        ministries=ministry_inputs(
            [
                {"id": 4, "name": "Choir", "catalog_present": True, "active": True},
                {"id": 9, "name": " ", "catalog_present": True, "active": False},
            ],
            [{"member_key": "10", "ministry_key": "4", "current": True}],
            member_duids=[10],
            selected_duids=[4, 9],
            inactive_roles=frozenset(),
        ),
        financial=financial_inputs(
            scope,
            giving_observation(cursor(scope), scope),
            family_duid=1,
            pledges=[record("120.00")],
            contributions=[record("10.50"), record("1.25")],
        ),
        parish_name="Sample Parish",
        address={
            "primaryAddress1": "1  Oak Street",
            "primaryCity": "Sample Town",
            "primaryState": "Kentucky",
            "primaryPostalCode": "40000",
            "primaryZipPlus": "1234",
        },
    )
    pinned = replace(built, definition_digest="0" * 64).projection_digest
    assert (PROJECTION_VERSION, COMPARISON_VERSION, pinned) == (
        "family-inputs-v13",
        "family-comparison-v2",
        "e6261b3c5634b45d46461d52612e9ff4a76aff034281a5386d9c6040bc476d9c",
    ), (
        "A Family form's values now read or compare differently. Raise"
        " COMPARISON_VERSION for a comparison rule, else PROJECTION_VERSION, or"
        " every form open across the release fails at Submit. Then record both"
        " versions and the new digest here."
    )
