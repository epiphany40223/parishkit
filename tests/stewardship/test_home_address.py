"""ParishSoft's primary address as the Family form's home address (#3257).

``ADDRESSES`` are the readings both Python and SQL must give; the PostgreSQL
tests (``test_home_address_prefill_postgresql``) ask the database for the same.
"""

from types import SimpleNamespace

import pytest

from parishkit.stewardship.pipeline import Decision, Placement, Shown, Stage
from parishkit.stewardship.responses.census import (
    FAMILY_FIELDS,
    _us_region_keys,
    address_complete,
    blank_address,
    form_address,
    inferred_country,
    source_address,
    us_region_choices,
    us_regions,
    validate_address,
)
from parishkit.stewardship.responses.comparison import ValueKind, canonical_value
from parishkit.stewardship.responses.home_address import (
    counted_address,
    counted_value,
    holds_answer,
    only_country_differs,
)
from parishkit.stewardship.responses.inputs import (
    FieldInput,
    family_field_value,
)
from parishkit.stewardship.responses.merge import (
    KnownValue,
    MergeState,
    PriorChange,
    merge_value,
)
from parishkit.stewardship.responses.reviewed import (
    census_draw,
    remembered_country,
)

FULL = {
    "primaryAddress1": "1 Main St",
    "primaryAddress2": "Apt 2",
    "primaryAddress3": None,
    "primaryCity": "Louisville",
    "primaryState": "KY",
    "primaryPostalCode": "40202",
    "primaryZipPlus": None,
}


def read(**parts):
    """The reading of ``FULL``, with some parts different."""
    return {
        "line1": "1 Main St",
        "line2": "Apt 2",
        "city": "Louisville",
        "region": "KY",
        "postal_code": "40202",
        "country": "",
    } | parts


# Each record, its reading, and whether the form takes it as drawn.
ADDRESSES = {
    "plain": (FULL, read(), True),
    "spaces and lines": (
        FULL
        | {"primaryAddress1": "\t1  Main St\r\n", "primaryCity": " Louisville\x0b"},
        read(),
        True,
    ),
    "capitals": (
        FULL | {"primaryCity": "LOUISVILLE", "primaryState": "ky"},
        read(city="LOUISVILLE"),
        True,
    ),
    "a state's name": (FULL | {"primaryState": "Kentucky"}, read(), True),
    "a state with a period": (FULL | {"primaryState": " Ky. "}, read(), True),
    "a territory": (
        FULL | {"primaryState": "U.S. Virgin Islands", "primaryPostalCode": "00801"},
        read(region="VI", postal_code="00801"),
        True,
    ),
    "a separate plus four": (
        FULL | {"primaryZipPlus": "1234"},
        read(postal_code="40202-1234"),
        True,
    ),
    "ZIP+4 together": (
        FULL | {"primaryPostalCode": "402021234", "primaryZipPlus": "9999"},
        read(postal_code="40202-1234"),
        True,
    ),
    "a dangling hyphen": (FULL | {"primaryPostalCode": "40202-"}, read(), True),
    "no plus four": (FULL | {"primaryZipPlus": "0000"}, read(), True),
    "a bad plus four": (FULL | {"primaryZipPlus": "12"}, read(), True),
    "three lines": (
        FULL | {"primaryAddress3": "Rear"},
        read(line2="Apt 2 Rear"),
        True,
    ),
    "composed text": (
        FULL | {"primaryAddress1": "1 Café St"},
        read(line1="1 Café St"),
        True,
    ),
    "no ZIP": (FULL | {"primaryPostalCode": ""}, read(postal_code=""), False),
    "an odd ZIP": (
        FULL | {"primaryPostalCode": "4020 2"},
        read(postal_code="4020 2"),
        False,
    ),
    "no state": (FULL | {"primaryState": None}, read(region=""), False),
    "no city": (FULL | {"primaryCity": None}, read(city=""), False),
    "foreign": (
        FULL | {"primaryState": "Ontario", "primaryPostalCode": "M5V 2T6"},
        read(region="Ontario", postal_code="M5V 2T6"),
        False,
    ),
    # A US code with another country's postal code is not read as the US.
    "a code abroad": (
        FULL | {"primaryState": "WA", "primaryPostalCode": "6000"},
        read(region="WA", postal_code="6000"),
        False,
    ),
    "a dotless i": (
        FULL | {"primaryState": "ın"},
        read(region="ın"),
        False,
    ),
    "too long a street": (
        FULL | {"primaryAddress1": "x" * 201},
        read(line1=""),
        False,
    ),
    # The form takes the rest, so nothing is asked and nothing changes.
    "too long a second line": (
        FULL | {"primaryAddress2": "x" * 150, "primaryAddress3": "y" * 50},
        read(line2=""),
        True,
    ),
    "blank": (dict.fromkeys(FULL), None, False),
    "only spaces": (FULL | dict.fromkeys(FULL, " \t"), None, False),
    "no fields": ({}, None, False),
}


@pytest.mark.parametrize("name", sorted(ADDRESSES))
def test_the_primary_address_reads_as_the_forms_parts(name):
    """Only the text is tidied, and no country is ever given."""
    record, expected, usable = ADDRESSES[name]
    found = source_address(record)
    assert found == expected
    drawn = form_address(found)
    if expected is None:
        assert drawn == blank_address() and address_complete(drawn)
        return
    assert address_complete(drawn) is usable
    assert drawn["country"] == inferred_country(found)
    assert drawn | {"country": ""} == found
    # Left as drawn, the form sends back ParishSoft's own value.
    if usable:
        assert validate_address(drawn) == drawn
        assert drawn["country"] == "US"
        assert canonical_value(ValueKind.ADDRESS, drawn) == canonical_value(
            ValueKind.ADDRESS, found
        )


def test_a_country_is_only_ever_the_united_states_or_the_familys():
    """A chosen country is kept, and one the address cannot tell stays blank
    and compares apart from any country."""
    abroad = read(region="Ontario", postal_code="M5V 2T6")
    assert form_address(abroad)["country"] == ""
    assert form_address(abroad | {"country": "CA"})["country"] == "CA"
    key = canonical_value(ValueKind.ADDRESS, abroad)
    for country in ("CA", "US"):
        assert canonical_value(ValueKind.ADDRESS, abroad | {"country": country}) != key


def test_a_plus_four_the_family_adds_is_a_change():
    """Only ParishSoft's own text is tidied: the Family's edit stands."""
    assert canonical_value(ValueKind.ADDRESS, read()) != canonical_value(
        ValueKind.ADDRESS, read(postal_code="40202-1234")
    )


def test_every_offered_state_reads_by_its_name_and_code():
    """The names are the State drop-down's, so typed and stored text agree."""
    keys = _us_region_keys()
    assert set(keys.values()) == us_regions()
    assert all(key.isascii() and key == key.upper() for key in keys)
    for code, label in us_region_choices():
        name = label.removesuffix(f" ({code})")
        for text in (code, code.lower(), name, name.upper()):
            record = FULL | {"primaryState": text}
            assert source_address(record)["region"] == code


def test_only_the_home_address_is_read():
    """No record is unavailable, a blank one a known blank, and the mailing
    address and the opt-out are never read from the primary address."""
    fields = {field.name: field for field in FAMILY_FIELDS}
    home = fields.pop("home_address")
    assert family_field_value(home, {}) == KnownValue(False)
    assert family_field_value(home, {}, {}) == KnownValue(True, None)
    assert family_field_value(home, {}, FULL) == KnownValue(True, read())
    for field in fields.values():
        assert family_field_value(field, {}, FULL) == KnownValue(False)


@pytest.mark.parametrize(
    ("flag", "expected"),
    [
        ({"sendNoMail": True}, KnownValue(True, True)),
        ({"sendNoMail": False}, KnownValue(True, False)),
        ({"sendNoMail": None}, KnownValue(False)),
        ({"sendNoMail": 1}, KnownValue(False)),
        ({"sendNoMail": "true"}, KnownValue(False)),
        ({}, KnownValue(False)),
    ],
)
def test_the_opt_out_is_the_familys_send_no_mail(flag, expected):
    """Only a real yes or no is an answer: a record without the flag is not
    available, never a No (#3273). The flag is no other field's value."""
    for field in FAMILY_FIELDS:
        found = family_field_value(field, flag)
        assert found == (expected if field.name == "email_opt_out" else BLANK)


BLANK = KnownValue(False)


@pytest.mark.parametrize(
    ("now", "old", "answer", "expected"),
    [
        # With a known old value ParishSoft's is the old one or the answer.
        (True, False, True, MergeState.UPSTREAM_CAUGHT_UP),
        (False, False, True, MergeState.FAMILY_CHANGED),
        (False, True, False, MergeState.UPSTREAM_CAUGHT_UP),
        (True, True, False, MergeState.FAMILY_CHANGED),
        # Answered before the form read the flag: never a Conflict (#3273).
        (True, None, True, MergeState.UPSTREAM_CAUGHT_UP),
        (False, None, True, MergeState.UNAVAILABLE),
        (True, None, False, MergeState.UNAVAILABLE),
        (None, None, True, MergeState.UNAVAILABLE),
        (None, False, True, MergeState.UNAVAILABLE),
    ],
)
def test_an_opt_out_is_never_a_conflict(now, old, answer, expected):
    """``None`` is a value ParishSoft did not give."""
    current, baseline = (
        KnownValue(False) if value is None else KnownValue(True, value)
        for value in (now, old)
    )
    counted = counted_value("email_opt_out", current, baseline, answer, None)
    found = merge_value(ValueKind.BOOLEAN, counted, PriorChange(baseline, answer))
    assert found.state is expected and not found.conflict


MOVED = read(line1="9 Elm St", country="US")
PO_BOX = read(line1="PO Box 9", line2="", country="US")
ABROAD = read(region="Ontario", postal_code="M5V 2T6")
MOVED_ABROAD = ABROAD | {"line1": "9 Elm St", "country": "CA"}


@pytest.mark.parametrize(
    ("now", "carried", "expected"),
    [
        # As Staff typed it: with ParishSoft's own ZIP+4, or without the
        # country it has no field for.
        (read(line1="9 ELM ST"), MOVED, "held"),
        (read(line1="9 Elm St", postal_code="40202-1234"), MOVED, "held"),
        (ABROAD | {"line1": "9 Elm St"}, MOVED_ABROAD, "held"),
        # The old address, with or without a ZIP+4 it gained.
        (read(), MOVED, "unchanged"),
        (read(postal_code="40202-1234"), MOVED, "unchanged"),
        # Only the ZIP+4 was asked for, so only that one is the answer.
        (read(), read(postal_code="40202-1234"), "unchanged"),
        (read(postal_code="40202-1234"), read(postal_code="40202-1234"), "held"),
        (read(postal_code="40202-9999"), read(postal_code="40202-1234"), "unchanged"),
        # The Family's mailing answer says nothing about its home address.
        (PO_BOX | {"country": ""}, MOVED, "no evidence"),
        (PO_BOX | {"country": ""}, PO_BOX, "held"),
        # A real difference, however small, or a removed address.
        (read(line1="9 Elm Street"), MOVED, "third"),
        (read(line1="9 Elm St", postal_code="40203-1234"), MOVED, "third"),
        (read(line1="4 Oak Ave"), read(postal_code="40202-1234"), "third"),
        (None, MOVED, "third"),
        (None, None, "held"),
    ],
)
def test_an_open_change_counts_parishsofts_address_as_its_refresh_check_does(
    now, carried, expected
):
    """An address Staff typed correctly is the answer before the mark too
    (#3257); ``third`` is the only reading that is a Conflict."""
    baseline, current = KnownValue(True, read()), KnownValue(True, now)
    found = counted_address(current, baseline, carried, PO_BOX)
    assert (
        found
        == {
            "held": KnownValue(True, carried),
            "unchanged": baseline,
            "no evidence": KnownValue(False),
            "third": current,
        }[expected]
    )
    assert holds_answer(now, baseline, carried) is (expected == "held")


def test_an_old_value_nobody_knows_is_never_a_conflict():
    """An answer from before the form read ParishSoft's address has no old
    value: only its own address counts as anything (#3257)."""
    unknown = KnownValue(False)
    held = KnownValue(True, read(line1="9 Elm St", postal_code="40202-1234"))
    assert counted_address(held, unknown, MOVED, None) == KnownValue(True, MOVED)
    for current in (KnownValue(True, read()), KnownValue(True, None), unknown):
        assert counted_address(current, unknown, MOVED, None) == unknown


def test_an_answer_back_at_the_old_value_counts_as_the_old_value():
    """A change of the country alone, or an Edit back to the old address:
    the census guard keeps no approval given over a Conflict once
    ParishSoft's value is the old one, so reconciliation may not either."""
    baseline = KnownValue(True, ABROAD)
    abroad = ABROAD | {"country": "CA"}
    assert counted_address(baseline, baseline, abroad, None) == baseline
    # Staff have nothing to type, and the row says so.
    assert holds_answer(ABROAD, baseline, abroad)


@pytest.mark.parametrize(
    ("now", "carried", "expected"),
    [
        (ABROAD, ABROAD | {"country": "CA"}, True),
        (ABROAD | {"city": "LOUISVILLE"}, ABROAD | {"country": "CA"}, True),
        # It looks like a US address, and the Family says it is not one.
        (read(), read(country="CA"), True),
        # The same address, or one that differs in more.
        (read(), read(country="US"), False),
        (ABROAD, MOVED_ABROAD, False),
        (read(postal_code="40202-1234"), read(country="CA"), False),
        (None, ABROAD | {"country": "CA"}, False),
        (ABROAD, None, False),
        (None, None, False),
    ],
)
def test_only_a_country_is_remembered(now, carried, expected):
    """ParishSoft holds the rest of the address, ZIP+4 included (#3270)."""
    assert only_country_differs(now, carried) is expected


def country_change(**values):
    """A home address change that only gives the country of ``ABROAD``."""
    return SimpleNamespace(
        pk=1,
        submission_id=1,
        entity_kind="family",
        entity_key="1",
        field="home_address",
        submitted_value=ABROAD | {"country": "CA"},
        admin_value=ABROAD | {"country": "GB"},
        baseline_available=True,
        baseline_value=ABROAD,
        decision="approved",
        execution="resolved_external",
        **values,
    )


CONFIRMED = Placement(Stage.CONFIRMED, Decision.ACCEPTED)
EDITED = Placement(Stage.CONFIRMED, Decision.ACCEPTED_EDITED)
IGNORED = Placement(Stage.IGNORED, Decision.IGNORED)


@pytest.mark.parametrize(
    ("placement", "now", "answer", "expected"),
    [
        (CONFIRMED, ABROAD, "CA", Shown.FAMILY),
        (EDITED, ABROAD, "CA", Shown.REVIEWER),
        (IGNORED, ABROAD, "CA", Shown.FAMILY),
        # Other stages have a shown value of their own.
        (Placement(Stage.TO_REVIEW), ABROAD, "CA", None),
        # ParishSoft has another address, or the Family answered otherwise.
        (CONFIRMED, MOVED_ABROAD | {"country": ""}, "CA", None),
        (IGNORED, ABROAD, "FR", None),
    ],
)
def test_a_decided_change_still_shows_its_country(placement, now, answer, expected):
    """Confirmed and Ignored, while ParishSoft's address is the change's."""
    last = SimpleNamespace(
        pk=2,
        answers={"family": {"home_address": ABROAD | {"country": answer}}},
        shown_items=[],
    )
    found = remembered_country(country_change(), placement, KnownValue(True, now), last)
    assert found is expected


@pytest.mark.parametrize(
    ("placement", "submitted", "response", "answer", "expected"),
    [
        (CONFIRMED, "CA", 2, "CA", Shown.FAMILY),
        # Staff ignored the country, so the address is a US one again.
        (IGNORED, "CA", 1, "CA", None),
        # Staff's edit of the response that has the change, and once left.
        (EDITED, "US", 1, "US", Shown.REVIEWER),
        (EDITED, "US", 2, "GB", Shown.REVIEWER),
        # The Family then set it back to United States, at any later visit.
        (EDITED, "US", 2, "US", None),
    ],
)
def test_an_address_that_reads_as_a_us_one_can_stay_so(
    placement, submitted, response, answer, expected
):
    """It asks for nothing, so United States stands against Staff's Ignore and
    against a country the Family undid."""
    row = country_change()
    row.submitted_value = read(country=submitted)
    row.admin_value = read(country="GB")
    last = SimpleNamespace(
        pk=response,
        answers={"family": {"home_address": read(country=answer)}},
        shown_items=[{"item": "1", "shown": Shown.REVIEWER}] if response == 2 else [],
    )
    found = remembered_country(row, placement, KnownValue(True, read()), last)
    assert found is expected


@pytest.mark.parametrize(
    ("shown", "execution", "country", "changed"),
    [
        (Shown.FAMILY, "resolved_external", "CA", False),
        (Shown.REVIEWER, "resolved_external", "GB", False),
        # Staff have yet to decide, or to enter what they decided.
        (Shown.FAMILY, "pending", "CA", True),
        (Shown.REVIEWER, "pending", "GB", True),
    ],
)
def test_a_remembered_country_is_not_marked_updated(shown, execution, country, changed):
    """Nothing waits for Staff once they have entered the change."""
    (home,) = (field for field in FAMILY_FIELDS if field.name == "home_address")
    field = FieldInput("family", 1, home.name, home.kind, KnownValue(True, ABROAD))
    row = country_change()
    row.execution = execution
    drawn = census_draw(field, {"shown": shown}, row, row)
    assert drawn.value == KnownValue(True, ABROAD | {"country": country})
    assert (drawn.changed, drawn.conflict) == (changed, False)
