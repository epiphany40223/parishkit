"""Typed ordinary Member input, with explicit unknown and private static errors."""

from datetime import date

import pytest

from parishkit.stewardship.responses.comparison import (
    ValueKind,
    canonical_value,
    phone_record,
)
from parishkit.stewardship.responses.member_census import (
    FIRST_DATE,
    FULL_YEAR,
    GENDERS,
    MARITAL_STATUSES,
    MEMBER_FIELDS,
    InvalidMemberSource,
    InvalidMemberValue,
    browser_value,
    gender_word,
    plain_phone,
    source_value,
    validate_member_value,
)
from parishkit.stewardship.responses.merge import KnownValue

FIELDS = {field.name: field for field in MEMBER_FIELDS}
TODAY = date(2026, 9, 13)
UNAVAILABLE = KnownValue(False)


def validate(name, value, source=UNAVAILABLE):
    """Keep tests deterministic and independent of host timezone and wall time."""
    return validate_member_value(FIELDS[name], value, source, today=TODAY)


@pytest.mark.parametrize(
    "name",
    [
        "prefix",
        "first_name",
        "middle_name",
        "last_name",
        "suffix",
        "nickname",
        "maiden_name",
        "language",
    ],
)
def test_unicode_text_preserves_meaning_and_trims(name):
    assert validate(name, "  Jose\u0301 O’Reilly-Smith  ") == "José O’Reilly-Smith"


@pytest.mark.parametrize("name", list(FIELDS))
@pytest.mark.parametrize(
    "value",
    [
        None,
        True,
        42,
        {},
        [],
        "secret\0",
        "secret\ud800",
        "a\nb",
        "a\rb",
        "a\tb",
        "x" * 255,
    ],
)
def test_private_malformed_input_only_yields_static_error(name, value):
    with pytest.raises(InvalidMemberValue) as caught:
        validate(name, value)
    assert "secret" not in str(caught.value)


@pytest.mark.parametrize(
    "value",
    [
        "",
        " ",
        "2026-09-14",
        "2025-02-29",
        "2024-2-29",
        "0000-01-01",
        "2026-09-13T00:00:00Z",
        "Unknown",
    ],
)
def test_birth_date_rejects_missing_impossible_future_and_ambiguous(value):
    with pytest.raises(InvalidMemberValue):
        validate("birth_date", value)


@pytest.mark.parametrize("value", ["1900-01-01", "2024-02-29", "2026-09-13"])
def test_birth_date_is_civil_and_explicit_unknown_is_distinct(value):
    assert validate("birth_date", value) == value
    assert validate("birth_date", "unknown") is None


@pytest.mark.parametrize("value", ["0085-01-02", "1899-12-31"])
def test_a_birth_date_before_1900_stands_only_as_parishsoft_has_it(value):
    """A year typed with two digits is refused in the page's own words (#4010),
    for a new Member, a changed date and an earlier answer alike."""
    assert validate("birth_date", value, KnownValue(True, value)) == value
    for source in (
        KnownValue(False),
        KnownValue(True),
        KnownValue(True, "1985-01-02"),
        KnownValue(True, "0001-01-01"),
    ):
        with pytest.raises(InvalidMemberValue) as caught:
            validate("birth_date", value, source)
        assert str(caught.value) == FULL_YEAR


def test_the_page_and_the_server_hold_the_same_first_date_and_words():
    """family-v1.js refuses what member_census.py does, and says the same."""
    from pathlib import Path

    import parishkit.stewardship.accounts as accounts

    folder = Path(accounts.__file__).parent / "static/stewardship"
    script = (folder / "family-v1.js").read_text(encoding="utf-8")
    assert f'FIRST_DATE = "{FIRST_DATE}", FULL_YEAR = "{FULL_YEAR}";' in script


@pytest.mark.parametrize(
    "typed",
    [
        "\u202a+1\u00a0(202)\u00a0555\u20110123\u202c",
        "\u200e(202) 555\u20130123\u200f",
        "\ufeff202\u202f555\u22120123",
    ],
)
def test_a_pasted_phone_number_is_read_as_it_looks(typed):
    """What nobody sees in it is dropped; it is one number with the typed one."""
    record = validate("mobile_phone", typed)
    assert record["normalized"] == "+12025550123"
    assert record["display"] == plain_phone(typed)
    assert record["display"].isascii()


def test_a_phone_number_of_parishsoft_with_unseen_marks_stands_as_it_is():
    """Left alone, it is no change."""
    kept = source_value(FIELDS["home_phone"], "\u202d202-555-0123\u202c")
    drawn = browser_value(FIELDS["home_phone"], KnownValue(True, kept))
    assert validate("home_phone", drawn, KnownValue(True, kept)) == kept


def test_unknown_presentation_preserves_availability_and_prior_attestation():
    field = FIELDS["birth_date"]
    assert browser_value(field, KnownValue(False)) == ""
    assert browser_value(field, KnownValue(True)) == ""
    assert browser_value(field, KnownValue(False), previous_unknown=True) == "unknown"
    assert (
        browser_value(field, KnownValue(True, "2000-01-01"), previous_unknown=True)
        == "2000-01-01"
    )


@pytest.mark.parametrize("value", GENDERS)
def test_gender_choices_are_explicit_and_canonical(value):
    assert validate("gender", value) == value
    assert source_value(FIELDS["gender"], " " + value.upper() + " ") == value


@pytest.mark.parametrize(
    ("code", "word"),
    [
        ("M", "Male"),
        ("F", "Female"),
        ("U", "Unspecified"),
        ("m", "Male"),
        (" f ", "Female"),
        ("u", "Unspecified"),
    ],
)
def test_parishsoft_gender_codes_read_as_census_words(code, word):
    """ParishSoft v2 reads return M/F/U; the form shows the word (#1621)."""
    field = FIELDS["gender"]
    assert gender_word(code) == word
    # The baseline stays ParishSoft's code, as the SQL guard reads it.
    assert source_value(field, code) == code
    assert browser_value(field, KnownValue(True, code)) == word
    # Keeping the shown word is no change: the answer is the source's code.
    assert validate("gender", word, KnownValue(True, code)) == code.strip()
    # The raw code an older page holds is still the unchanged source.
    assert validate("gender", code, KnownValue(True, code)) == code.strip()


def test_parishsoft_gender_code_change_is_a_real_answer():
    """Choosing a different word than the decoded code is the Family's change."""
    assert validate("gender", "Female", KnownValue(True, "M")) == "Female"
    assert validate("gender", "Unspecified", KnownValue(True, "M")) == "Unspecified"
    # A word without a code-holding source is a plain choice.
    assert validate("gender", "Male") == "Male"
    assert validate("gender", "Male", KnownValue(True, "Male")) == "Male"


@pytest.mark.parametrize("value", ["", "X", "MF", "Male", "Legacy", None, 1])
def test_unexpected_gender_values_are_left_unchanged(value):
    """Only the three codes decode; a blank stays blank (never Unspecified)."""
    assert gender_word(value) == value
    assert browser_value(FIELDS["gender"], KnownValue(True, value)) == (value or "")


def test_unexpected_gender_code_is_only_retained_never_decoded():
    """An unknown code stays the current record and forges no choice."""
    assert validate("gender", "X", KnownValue(True, "X")) == "X"
    with pytest.raises(InvalidMemberValue):
        validate("gender", "X")
    with pytest.raises(InvalidMemberValue):
        validate("gender", "", KnownValue(True, "M"))


def test_gender_codes_apply_to_gender_only():
    """Another choice field's one-letter source text is not decoded."""
    field = FIELDS["marital_status"]
    assert browser_value(field, KnownValue(True, "M")) == "M"
    with pytest.raises(InvalidMemberValue):
        validate("marital_status", "Male", KnownValue(True, "M"))


@pytest.mark.parametrize("value", MARITAL_STATUSES)
def test_marital_unknown_and_named_choices(value):
    assert validate("marital_status", value, KnownValue(True, "")) == value


@pytest.mark.parametrize("name", ["gender", "marital_status"])
def test_legacy_enum_can_only_be_retained_not_forged(name):
    assert validate(name, "Legacy", KnownValue(True, "Legacy")) == "Legacy"
    assert validate(name, " Legacy ", KnownValue(True, " Legacy ")) == "Legacy"
    with pytest.raises(InvalidMemberValue):
        validate(name, "Legacy")
    with pytest.raises(InvalidMemberValue):
        validate(name, "Different", KnownValue(True, "Legacy"))


@pytest.mark.parametrize("name", ["gender", "first_name", "last_name"])
def test_missing_required_value_never_silently_becomes_unknown(name):
    with pytest.raises(InvalidMemberValue):
        validate(name, "")


@pytest.mark.parametrize("name", ["gender", "first_name", "last_name"])
def test_a_required_value_nobody_asked_for_stays_as_parishsoft_has_it(name):
    """``held``: no page showed the Member (#3472). Only where ParishSoft has none."""

    def held(value, source):
        return validate_member_value(
            FIELDS[name], value, source, today=TODAY, held=True
        )

    assert held("", UNAVAILABLE) is None
    assert held("", KnownValue(True, None)) is None
    assert held(" ", KnownValue(True, " ")) == ""
    assert held("Male", KnownValue(True, "Male")) == "Male"
    with pytest.raises(InvalidMemberValue):
        held("", KnownValue(True, "Male"))


def test_a_blank_language_is_no_answer_or_clears_a_recorded_one():
    """Optional since #3258: ParishSoft has none for most Members."""
    assert not FIELDS["language"].required
    assert validate("language", "") is None
    assert validate("language", " ", KnownValue(True, None)) is None
    assert validate("language", "", KnownValue(True, "French")) == ""


@pytest.mark.parametrize("name", ["home_phone", "mobile_phone", "work_phone"])
@pytest.mark.parametrize(
    "display,normalized",
    [
        ("(202) 555-0123", "+12025550123"),
        ("1-202-555-0123", "+12025550123"),
        ("+44 20 8366 1177", "+442083661177"),
        ("+43 1 234", "+431234"),
        ("+33 1 42 68 53 00 ext. 123", "+33142685300;ext=123"),
        ("+1 (202) 555-0123 x2", "+12025550123;ext=2"),
    ],
)
def test_phone_display_and_normalized_number_are_both_retained(
    name, display, normalized
):
    result = validate(name, display)
    assert result == {"normalized": normalized, "display": display}
    assert source_value(FIELDS[name], display) == result
    assert browser_value(FIELDS[name], KnownValue(True, result)) == display
    assert canonical_value(ValueKind.PHONE, result) == canonical_value(
        ValueKind.PHONE, normalized
    )


@pytest.mark.parametrize(
    "value",
    [
        "not a phone",
        "555",
        "+0 123456789",
        "020 8366 1177",
        "+1 202 555 0123 x1234567890123",
        "+1 800 FLOWERS",
    ],
)
def test_invalid_new_phone_is_rejected(value):
    with pytest.raises(InvalidMemberValue):
        validate("home_phone", value)


def test_invalid_legacy_phone_remains_opaque_but_cannot_be_injected():
    record = phone_record("ask at office")
    assert record == {"normalized": None, "display": "ask at office"}
    assert validate("home_phone", "ask at office", KnownValue(True, record)) == record
    assert canonical_value(ValueKind.PHONE, record) == ("opaque", "ask at office")
    with pytest.raises(InvalidMemberValue):
        validate("home_phone", "ask at office")


def test_phone_formatting_is_not_a_change_but_extension_is():
    first = phone_record("2025550123")
    second = phone_record("+1 (202) 555-0123")
    assert canonical_value(ValueKind.PHONE, first) == canonical_value(
        ValueKind.PHONE, second
    )
    assert canonical_value(ValueKind.PHONE, first) != canonical_value(
        ValueKind.PHONE, phone_record("2025550123 x1")
    )


@pytest.mark.parametrize(
    "name", [field.name for field in MEMBER_FIELDS if not field.required]
)
def test_optional_blank_does_not_manufacture_unavailable_or_null_proposal(name):
    assert validate(name, "") is None
    assert validate(name, "", KnownValue(True)) is None
    assert validate(name, "", KnownValue(True, "")) == ""


def test_email_multiple_address_normalization_and_optional_clear():
    assert (
        validate("email", "One@EXAMPLE.ORG; two@example.org; one@example.org")
        == "one@example.org, two@example.org"
    )
    assert validate("email", "", KnownValue(True, "one@example.org")) == ""
    with pytest.raises(InvalidMemberValue):
        validate("email", "one@example.org;invalid")


HIDDEN = "\u200b"


def test_email_drops_what_nobody_sees_from_each_address():
    """Several addresses stay several, and one repeated so is one (#4365)."""
    raw = "\ufeffone@example.org\u200b, two@exam\u200dple.org; one@example.org"
    assert validate("email", raw) == "one@example.org, two@example.org"
    assert validate("email", HIDDEN) is None
    # Composed again, as the database's guard asks.
    split = f"ann@cafe{HIDDEN}\u0301.org"
    assert validate("email", split) == "ann@caf\u00e9.org"
    assert validate("email", HIDDEN, KnownValue(True, "one@example.org")) == ""
    with pytest.raises(InvalidMemberValue):
        validate("email", f"bob{HIDDEN}@gmail")


def test_parishsofts_own_hidden_character_is_no_change_until_retyped():
    """Sent back as it came it stands; any other answer is stored clean."""
    for own in (f"a@example.org{HIDDEN}", f"{HIDDEN}a@example.org", HIDDEN):
        source = KnownValue(True, own)
        assert validate("email", own, source) == own
        assert validate("email", "a@example.org", source) == "a@example.org"
    own = f"bob@gmail{HIDDEN}"
    with pytest.raises(InvalidMemberValue):
        validate("email", own, KnownValue(True, own))


@pytest.mark.parametrize("name", ["first_name", "last_name"])
def test_a_name_of_nothing_visible_is_blank(name):
    """A name that shows something keeps its joiners, which some scripts need."""
    with pytest.raises(InvalidMemberValue, match="Complete this field"):
        validate(name, f"{HIDDEN} \u2060")
    assert validate(name, "\u0645\u06cc\u200c\u0646\u0627") == (
        "\u0645\u06cc\u200c\u0646\u0627"
    )
    held = validate_member_value(
        FIELDS[name], HIDDEN, KnownValue(True, HIDDEN), today=TODAY, held=True
    )
    assert held == HIDDEN


@pytest.mark.parametrize("separator", ["\u0085", "\u2028", "\u2029"])
@pytest.mark.parametrize(
    "name", ["first_name", "nickname", "language", "email", "home_phone"]
)
def test_member_line_separators_are_rejected_before_sql(name, separator):
    with pytest.raises(InvalidMemberValue):
        validate(name, "before" + separator + "after")


@pytest.mark.parametrize(
    "raw",
    [
        "a@example.org",
        "b@example.org; A@example.org",
        "c@example.org; b@example.org; a@example.org",
    ],
)
def test_email_source_baseline_matches_a_saved_unchanged_form(raw):
    """Order and case give one baseline, so an untouched form is no change.

    The census baseline (sorted fragments joined by ``", "``), the value the
    Family form saves when left as shown, and a fresh ParishSoft read after a
    publication must all agree, or a refresh would report a false change.
    """
    from parishkit.stewardship.responses.inputs import member_field_value
    from parishkit.stewardship.responses.publication import decode_member_value
    from parishkit.stewardship.source.corpus import normalize_core

    from .source_samples import TODAY as SOURCE_TODAY
    from .source_samples import source

    data = source()
    data.members[3]["emailAddress"] = raw
    corpus = normalize_core(data, as_of=SOURCE_TODAY)
    baseline = member_field_value(
        corpus["member"]["3"], corpus["contact"]["member:3"], FIELDS["email"]
    )
    assert baseline.available
    assert validate("email", baseline.value, baseline) == baseline.value
    assert decode_member_value("email", raw) == baseline.value


def test_email_length_is_bounded_after_join_expansion():
    addresses = [f"person{index:02d}@example-domain.org" for index in range(9)]
    raw = ",".join(addresses)
    assert len(raw) <= 254 < len(", ".join(addresses))
    with pytest.raises(InvalidMemberValue, match="fewer email addresses"):
        validate("email", raw)


@pytest.mark.parametrize("name", list(FIELDS))
def test_source_bounds_match_editable_answer_contract(name):
    with pytest.raises(InvalidMemberSource):
        source_value(FIELDS[name], "x" * (FIELDS[name].max_length + 1))


def test_invalid_source_civil_date_becomes_a_safe_source_error():
    with pytest.raises(InvalidMemberSource):
        source_value(FIELDS["birth_date"], "2025-02-29")
