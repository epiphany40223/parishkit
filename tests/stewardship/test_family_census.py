"""Country-aware household values, unknown source truth and complete answers."""

from copy import deepcopy
from pathlib import Path

import pytest
from django.contrib.staticfiles import finders

from parishkit.stewardship.responses.census import (
    ADDRESS_LIMITS,
    FORM_FIELDS,
    InvalidHousehold,
    blank_address,
    country_choices,
    country_name,
    us_region_choices,
    us_regions,
    validate_address,
    validate_household,
)
from parishkit.stewardship.responses.merge import KnownValue

from .census_factory import address, household, sources


def test_unicode_expansion_cannot_exceed_normalized_address_limit():
    """NFC may expand a code point, so enforce the persisted value's bound too."""
    with pytest.raises(InvalidHousehold):
        validate_address(address(line1="\u0344" * 200))


def test_country_and_region_choices_are_stable_immutable_public_data():
    """Country names are ordered reproducibly and foreign states are not US regions."""
    choices = country_choices()
    assert type(choices) is tuple
    assert len(choices) >= 249
    assert choices == tuple(
        sorted(choices, key=lambda item: (item[1].casefold(), item[0]))
    )
    assert dict(choices)["US"] == "United States"
    assert dict(choices)["FR"] == "France"
    assert len(set(code for code, _ in choices)) == len(choices)
    assert type(us_regions()) is frozenset
    assert {"KY", "DC", "PR", "AA", "AE", "AP"} <= us_regions()
    assert "ON" not in us_regions()


def test_a_country_is_shown_by_its_name():
    """#3587: the Country controls' own name, in any capitals; a code they do
    not list stays as it is, and no country stays blank."""
    assert [country_name(code) for code in ("US", "CA", "ca", "XX", "")] == [
        "United States",
        "Canada",
        "Canada",
        "XX",
        "",
    ]


def test_us_state_choices_offer_exactly_the_accepted_codes():
    """The Family form's State drop-down offers every code the server accepts.

    Each choice reads as a name with its code (#1777); states and territories
    are in name order and the military regions follow them.
    """
    choices = us_region_choices()
    assert type(choices) is tuple
    codes = [code for code, _ in choices]
    assert len(codes) == len(set(codes))
    assert set(codes) == us_regions()
    labels = dict(choices)
    assert labels["KY"] == "Kentucky (KY)"
    assert labels["DC"] == "District of Columbia (DC)"
    assert labels["PR"] == "Puerto Rico (PR)"
    assert labels["VI"] == "U.S. Virgin Islands (VI)"
    assert codes[-3:] == ["AA", "AE", "AP"]
    assert labels["AE"] == "Armed Forces Europe (AE)"
    names = [label for code, label in choices[:-3]]
    assert names == sorted(names, key=str.casefold)
    for code in codes:
        validate_address(address(region=code))


def test_address_text_normalization_preserves_meaningful_display():
    """NFC and outer trim do not uppercase street names or remove punctuation."""
    raw = address(line1="  Cafe\u0301 d'Example  ", country="us", region="ky")
    original = deepcopy(raw)
    normalized = validate_address(raw)
    assert normalized == address(line1="Caf\u00e9 d'Example")
    assert raw == original


@pytest.mark.parametrize("postal", ["40223", "40223-1234"])
@pytest.mark.parametrize("region", ["KY", "DC", "PR", "AA", "AE", "AP"])
def test_us_addresses_accept_postal_and_military_regions(postal, region):
    """Postal syntax is checked without claiming an address exists or is deliverable."""
    raw = address(postal_code=postal, region=region)
    assert validate_address(raw) == raw


@pytest.mark.parametrize(
    "country,region,postal",
    [
        ("FR", "", "75004"),
        ("GB", "Greater London", "SW1A 1AA"),
        ("HK", "", ""),
        ("CA", "Ontario", "K1A 0B1"),
        ("DE", "Berlin", "10115"),
    ],
)
def test_international_addresses_do_not_require_us_state_or_zip(
    country, region, postal
):
    """International postal codes/regions are bounded text, and may be absent."""
    raw = address(country=country, region=region, postal_code=postal)
    assert validate_address(raw) == raw


@pytest.mark.parametrize(
    "changes,field",
    [
        ({"line1": ""}, "line1"),
        ({"city": ""}, "city"),
        ({"country": ""}, "country"),
        ({"country": "ZZ"}, "country"),
        ({"country": "USA"}, "country"),
        ({"region": ""}, "region"),
        ({"region": "ON"}, "region"),
        ({"postal_code": ""}, "postal_code"),
        ({"postal_code": "4022"}, "postal_code"),
        ({"postal_code": "40223 1234"}, "postal_code"),
        ({"postal_code": "40223-123"}, "postal_code"),
    ],
)
def test_partial_and_invalid_addresses_return_only_known_field_errors(changes, field):
    """No malformed country/region or private address is echoed in an exception."""
    with pytest.raises(InvalidHousehold) as denied:
        validate_address(address(**changes))
    assert field in denied.value.fields
    assert "Sample" not in str(denied.value)


def test_nine_digits_without_the_hyphen_are_told_where_it_goes():
    """The refusal shows both forms, in the Family form's own words (#4481)."""
    with pytest.raises(InvalidHousehold) as denied:
        validate_address(address(postal_code="402021234"))
    message = "Enter a ZIP code like 40202 or 40202-1234."
    assert denied.value.fields == {"postal_code": message}
    script = Path(finders.find("stewardship/family-v1.js")).read_text(encoding="utf-8")
    assert f'partMessages.postal_code.zip = "{message}";' in script


@pytest.mark.parametrize("field", tuple(ADDRESS_LIMITS))
@pytest.mark.parametrize(
    "value", [None, True, 3, [], {}, "a\nb", "a\tb", "a\u2028b", "a\0b"]
)
def test_address_components_reject_wrong_types_and_multiline_input(field, value):
    """All components are explicit bounded single-line strings, even optional ones."""
    with pytest.raises(InvalidHousehold) as denied:
        validate_address(address(**{field: value}))
    assert field in denied.value.fields


@pytest.mark.parametrize("field", tuple(ADDRESS_LIMITS))
def test_address_components_enforce_raw_bounds(field):
    """Whitespace cannot bypass bounded request fields before normalization."""
    with pytest.raises(InvalidHousehold) as denied:
        validate_address(address(**{field: " " * (ADDRESS_LIMITS[field] + 1)}))
    assert field in denied.value.fields


@pytest.mark.parametrize("payload", [None, [], {}, {"line1": "123 Sample Street"}])
def test_address_requires_complete_explicit_shape(payload):
    """Missing components never silently become a submitted blank address."""
    with pytest.raises(InvalidHousehold):
        validate_address(payload)


def test_no_change_unavailable_household_manufactures_no_boolean_or_address():
    """An untouched unknown is not False, nor a fabricated all-empty source object."""
    payload = household()
    original = deepcopy(payload)
    assert validate_household(payload, sources()) == {
        "home_address": None,
        "email_opt_out": None,
    }
    assert payload == original
    assert blank_address() is not blank_address()


@pytest.mark.parametrize("value", [True, False])
def test_explicit_opt_out_choice_is_retained(value):
    """Explicit boolean choices stay distinct from untouched unavailable source."""
    assert (
        validate_household(household(email_opt_out=value), sources())["email_opt_out"]
        is value
    )


def test_known_null_opt_out_and_explicit_address_clear_are_not_false_defaults():
    """Null preserves a known-null preference and can explicitly clear an address."""
    result = validate_household(
        household(),
        sources(
            email_opt_out=KnownValue(True, None),
            home_address=KnownValue(True, address()),
        ),
    )
    assert result["email_opt_out"] is None
    assert result["home_address"] is None


def test_household_collects_every_error_without_echoing_input():
    """One response identifies every malformed part rather than only the first."""
    with pytest.raises(InvalidHousehold) as denied:
        validate_household(
            household(
                home_address=address(postal_code="private invalid zip", city=""),
                email_opt_out="private",
            ),
            sources(),
        )
    assert set(denied.value.fields) == {
        "home_address.postal_code",
        "home_address.city",
        "email_opt_out",
    }
    assert "private" not in str(denied.value.fields)


@pytest.mark.parametrize("source", [KnownValue(True, False), KnownValue(True, True)])
def test_known_opt_out_cannot_be_replaced_by_unknown(source):
    """A client cannot omit a known boolean by claiming its availability is missing."""
    with pytest.raises(InvalidHousehold) as denied:
        validate_household(household(), sources(email_opt_out=source))
    assert "email_opt_out" in denied.value.fields


@pytest.mark.parametrize("value", [0, 1, "false", "true", {}, []])
def test_opt_out_does_not_coerce_other_types(value):
    """String/number truthiness never authorizes a parish email preference."""
    with pytest.raises(InvalidHousehold) as denied:
        validate_household(household(email_opt_out=value), sources())
    assert "email_opt_out" in denied.value.fields


@pytest.mark.parametrize(
    "mailing",
    [
        {"mailing_address": address(), "mailing_same_as_home": False},
        {"mailing_address": {"line1": "1 Half St"}, "mailing_same_as_home": "yes"},
        {"mailing_address": None},
        {"mailing_same_as_home": True},
    ],
)
def test_a_mailing_address_is_refused_as_any_unknown_answer(mailing):
    """#3274, #3285: the form asks for none and its data has none, so nothing
    the page sends has one, and no answer is silently dropped."""
    asked = household(home_address=address())
    assert validate_household(asked, sources())
    with pytest.raises(InvalidHousehold) as denied:
        validate_household(asked | mailing, sources())
    assert denied.value.fields == {"family": "Review every household census field."}
    assert {field.name for field in FORM_FIELDS} == {"home_address", "email_opt_out"}


def test_household_shapes_and_source_owner_are_closed():
    """Extra/omitted answers and browser-provided availability are not accepted."""
    with pytest.raises(InvalidHousehold):
        validate_household(household(extra="private"), sources())
    with pytest.raises(InvalidHousehold):
        validate_household({}, sources())
    with pytest.raises(TypeError):
        validate_household(household(), {})
    with pytest.raises(TypeError):
        validate_household(household(), sources(email_opt_out=False))


def test_a_us_region_refusal_says_what_the_state_drop_down_says():
    """The server's US region refusal reads as the Family form's and the
    Admin editor's State drop-down check does (#1785)."""
    with pytest.raises(InvalidHousehold) as denied:
        validate_address(address(region="Ontario"))
    assert denied.value.fields["region"] == "Choose a state from the list."
