"""Pure household census values, independent of storage and browser drafts.

Country selection uses the pinned ISO dataset. Address validation is syntactic,
not a promise of postal deliverability. Missing upstream values remain unknown;
neither an empty address nor an untouched opt-out control invents source truth.
"""

import re
import unicodedata
from dataclasses import dataclass
from functools import cache
from types import MappingProxyType

import pycountry

from .comparison import ADDRESS_COMPONENTS, ValueKind
from .merge import KnownValue

ADDRESS_LIMITS = MappingProxyType(
    {
        "line1": 200,
        "line2": 200,
        "city": 100,
        "region": 100,
        "postal_code": 32,
        "country": 2,
    }
)


@dataclass(frozen=True)
class HouseholdField:
    """One closed editable household field, shared by every response consumer."""

    name: str
    label: str
    kind: ValueKind


FAMILY_FIELDS = (
    HouseholdField("home_address", "Home address", ValueKind.ADDRESS),
    HouseholdField("mailing_address", "Mailing address", ValueKind.ADDRESS),
    HouseholdField(
        "email_opt_out", "Opt out of regular parish emails", ValueKind.BOOLEAN
    ),
)
HOUSEHOLD_FIELDS = frozenset(field.name for field in FAMILY_FIELDS)
# The household fields the Family form asks for. It no longer asks for the
# mailing address (#3274): no ParishSoft read returns one, so the form could
# only show it empty. The field stays in ``FAMILY_FIELDS``, because answers
# given before are still kept, shown and worked, and every stored response
# still has it: ``reviewed.carried_mailing`` supplies it.
FORM_FIELDS = tuple(field for field in FAMILY_FIELDS if field.name != "mailing_address")
# What a tab loaded before #3274 still sends for it, which is ignored.
RETIRED_ANSWERS = frozenset({"mailing_address", "mailing_same_as_home"})


class InvalidHousehold(ValueError):
    """Static, server-known field errors without private input in the exception."""

    def __init__(self, fields):
        """Retain only validation messages for the owning form's error mapping."""
        self.fields = dict(fields)
        super().__init__("Please review the indicated household census fields.")


def clean_text(value, limit):
    """Normalize bounded text while rejecting controls and Unicode surrogates."""
    if (
        type(value) is not str
        or len(value) > limit
        or any(
            (ord(character) < 32 and character not in "\n\r\t")
            or 0xD800 <= ord(character) <= 0xDFFF
            or ord(character) == 127
            for character in value
        )
    ):
        return None
    normalized = unicodedata.normalize("NFC", value).strip()
    return normalized if len(normalized) <= limit else None


@cache
def country_choices():
    """Return immutable country code/label pairs in deterministic English order."""
    return tuple(
        sorted(
            ((country.alpha_2, country.name) for country in pycountry.countries),
            key=lambda item: (item[1].casefold(), item[0]),
        )
    )


def country_name(code):
    """The country's name as the Country controls show it, for display only.

    An address on one line names its country with it, since the code "CA"
    reads as California (#3587). A code the list lacks stays as it is.
    """
    return dict(country_choices()).get(code.upper(), code)


@cache
def us_regions():
    """Include states, district, territories and USPS military routing regions."""
    return frozenset(
        subdivision.code.removeprefix("US-")
        for subdivision in pycountry.subdivisions.get(country_code="US")
    ) | {"AA", "AE", "AP"}


# Plainer names than pycountry's "Virgin Islands, U.S." and "United States
# Minor Outlying Islands" for the Family form's State drop-down.
US_REGION_NAMES = {
    "VI": "U.S. Virgin Islands",
    "UM": "U.S. Minor Outlying Islands",
}

# USPS military routing regions; pycountry does not list them.
MILITARY_REGIONS = (
    ("AA", "Armed Forces Americas"),
    ("AE", "Armed Forces Europe"),
    ("AP", "Armed Forces Pacific"),
)


@cache
def us_region_choices():
    """Return the Family form's US State drop-down as (code, label) pairs.

    The codes are exactly ``us_regions()``. Labels read "Kentucky (KY)"; the
    pycountry subdivisions sort by name and the military regions follow them.
    Presentation only: the form definition digest keeps hashing the codes.
    """
    source = {
        subdivision.code.removeprefix("US-"): subdivision.name
        for subdivision in pycountry.subdivisions.get(country_code="US")
    }
    named = sorted(
        ((code, US_REGION_NAMES.get(code, name)) for code, name in source.items()),
        key=lambda item: (item[1].casefold(), item[0]),
    )
    return tuple(
        (code, f"{name} ({code})") for code, name in (*named, *MILITARY_REGIONS)
    )


@cache
def _us_region_keys():
    """Each US region's code and displayed name, as ``source_address`` reads one.

    Keys are upper case without periods ("KY", "KENTUCKY", "US VIRGIN
    ISLANDS"), so "Ky." and "D.C." read too, as the Family form carries typed
    region text over to its State drop-down. Frozen migration 0242 has the
    same table; a test compares the two.
    """
    names = {
        label.rsplit(" (", 1)[0].upper().replace(".", ""): code
        for code, label in us_region_choices()
    }
    return names | {code: code for code in us_regions()}


# A run of white space or control characters, which the form's one-line parts
# cannot hold: the whole set ``str.strip`` removes, the others below U+0021,
# and DEL. SQL's copy is in frozen migration 0242.
_SPACES = re.compile(
    "[\x01-\x20\x7f\x85\xa0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000]+"
)
_SOURCE_ZIP = re.compile(r"([0-9]{5})[- ]?([0-9]{4})?")
_PLUS_FOUR = re.compile(r"[0-9]{4}")
_US_ZIP = re.compile(r"[0-9]{5}(?:-[0-9]{4})?")


def source_address(fields):
    """ParishSoft's primary address as the Family form's parts, or None if blank.

    ``fields`` are the snapshot's primary address fields. This is the one
    reading of that address (#3257): the form's home address, the old value
    Staff see and the refresh checks all use it, and the SQL
    ``stewardship_response_source_address_v1`` (frozen migration 0242) must
    give the same text. It only tidies what ParishSoft holds, so that a
    Family leaving the address as drawn sends back this very text: white
    space becomes single spaces, the second and third lines are joined, a US
    state's name becomes its code, and a US ZIP code takes ParishSoft's
    separate last four digits. Text that fits no rule stays as it is; a part
    too long for the form is left blank rather than cut. ParishSoft gives no
    country, so ``country`` is always blank (see ``inferred_country``).
    """

    def part(*names):
        """The named fields' text, joined and tidied; blank when absent or null."""
        text = " ".join(fields.get(name) or "" for name in names)
        return _SPACES.sub(" ", unicodedata.normalize("NFC", text)).strip(" ")

    region, postal = part("primaryState"), part("primaryPostalCode")
    code = (
        _us_region_keys().get(region.upper().replace(".", ""))
        if region.isascii()
        else None
    )
    if code is not None:
        region = code
        if found := _SOURCE_ZIP.fullmatch(postal):
            plus = part("primaryZipPlus")
            four = found[2] if found[2] not in {None, "0000"} else plus
            kept = _PLUS_FOUR.fullmatch(four) and four != "0000"
            postal = f"{found[1]}-{four}" if kept else found[1]
    value = {
        "line1": part("primaryAddress1"),
        "line2": part("primaryAddress2", "primaryAddress3"),
        "city": part("primaryCity"),
        "region": region,
        "postal_code": postal,
        "country": "",
    }
    value = {
        component: text if len(text) <= ADDRESS_LIMITS[component] else ""
        for component, text in value.items()
    }
    return value if any(value.values()) else None


def inferred_country(address):
    """``"US"`` for an address with no country that can only be a US one, else "".

    It is one whose region is a US region's code and whose postal code is a
    ZIP code or ZIP+4. Nothing stores the answer as ParishSoft's: the Family
    form shows it (``form_address``) and the comparison reads such an address
    as a US one (``comparison.canonical_value`` and its SQL twin), so a
    Family that leaves it makes no change.
    """
    region = address["region"].strip().casefold()
    us = region in {code.casefold() for code in us_regions()}
    return "US" if us and _US_ZIP.fullmatch(address["postal_code"].strip()) else ""


def form_address(value):
    """An address as the Family form draws it: its country filled in when the
    address can only be a US one, else left for the Family to choose."""
    if value is None:
        return blank_address()
    return value | {"country": value["country"] or inferred_country(value)}


def address_complete(value):
    """Whether the Family form takes the drawn address ``value`` as it is."""
    try:
        validate_address(value)
    except InvalidHousehold:
        return False
    return True


def source_opt_out(family):
    """ParishSoft's email opt-out: the Family record's ``sendNoMail`` flag.

    It says whether the Family opted out of regular parish emails, such as
    the weekly bulletin (Administrator, 2026-12-15, #3273). Campaign emails
    never look at it. A record without the flag has no known answer, which
    is not a No. The SQL ``stewardship_response_household_source_v1``
    (frozen migration 0243) reads the same.
    """
    flag = family.get("sendNoMail")
    return KnownValue(True, flag) if type(flag) is bool else KnownValue(False)


def blank_address():
    """Provide a fresh empty browser representation, never a fabricated source."""
    return dict.fromkeys(ADDRESS_COMPONENTS, "")


def address_editor(value=None):
    """What the Admin census address editor draws for ``value`` (#1785).

    The census worklist's Edit and Add dialogs ask for an address as the
    Family form does (#1777): Country first, then a US State drop-down of
    ``us_region_choices()`` or, for any other country, free-text region.
    ``parts`` is the address as stored (blank for an Add). ``country`` is
    the one shown: the address's own, or United States for a blank address.
    ``us_region`` is the drop-down's choice, ``text_region`` the free text,
    each set only for the country the address has, so switching Country
    shows the other one empty. A US region the list does not offer (parish
    records take any text) is ``unlisted_region``: the drop-down shows it,
    selected, so the server refuses it at State rather than it being lost.
    """
    # Stored parts are validated text; str() keeps a stray non-text part
    # from breaking the dialog.
    parts = {part: str((value or {}).get(part) or "") for part in ADDRESS_COMPONENTS}
    country = parts["country"].strip().upper() or ("" if any(parts.values()) else "US")
    region = parts["region"].strip()
    us = country == "US"
    listed = us and region.upper() in us_regions()
    return {
        "parts": parts,
        "country": country,
        "us_region": region.upper() if listed else "",
        "unlisted_region": region if us and not listed else "",
        "text_region": "" if us else parts["region"],
        "limits": dict(ADDRESS_LIMITS),
        "countries": country_choices(),
        "regions": us_region_choices(),
    }


def validate_address(payload):
    """Accept a complete blank or country-aware structured address.

    Nonblank addresses require a street/delivery line, city/locality and explicit
    country. Region and postal code are optional internationally; only US
    addresses require a recognized region and five-digit or ZIP+4 syntax.
    Other postal formats remain bounded text, including countries with no code.
    """
    if type(payload) is not dict or set(payload) != set(ADDRESS_COMPONENTS):
        raise InvalidHousehold({"address": "Review every address field."})
    errors, result = {}, {}
    for component, limit in ADDRESS_LIMITS.items():
        value = clean_text(payload[component], limit)
        if value is None or any(
            character in value for character in "\n\r\t\u0085\u2028\u2029"
        ):
            errors[component] = "Enter a single line within the displayed length limit."
        else:
            result[component] = value
    if errors:
        raise InvalidHousehold(errors)
    if not any(result.values()):
        return None
    for component in ("line1", "city", "country"):
        if not result[component]:
            errors[component] = "Complete this field for the address."
    result["country"] = result["country"].upper()
    if result["country"] not in dict(country_choices()):
        errors["country"] = "Select a country from the displayed list."
    if result["country"] == "US":
        result["region"] = result["region"].upper()
        if result["region"] not in us_regions():
            # The Family form's State drop-down says the same (#1785).
            errors["region"] = "Choose a state from the list."
        if re.fullmatch(r"[0-9]{5}(?:-[0-9]{4})?", result["postal_code"]) is None:
            errors["postal_code"] = "Enter a five-digit ZIP code or ZIP+4."
    if errors:
        raise InvalidHousehold(errors)
    return result


def validate_household(payload, sources):
    """Validate the household answer the form asks for (``FORM_FIELDS``).

    None on an opt-out control means an untouched unavailable source value, not
    False. An explicit boolean expresses the Family's choice. A tab loaded
    before #3274 also sends a mailing address (``RETIRED_ANSWERS``), which is
    left out of the result: the response's own is ``reviewed.carried_mailing``.
    """
    if (
        type(sources) is not dict
        or set(sources) != HOUSEHOLD_FIELDS
        or any(not isinstance(value, KnownValue) for value in sources.values())
    ):
        raise TypeError("Trusted household source availability is required.")
    if type(payload) is not dict or set(payload) - RETIRED_ANSWERS != {
        field.name for field in FORM_FIELDS
    }:
        raise InvalidHousehold({"family": "Review every household census field."})
    errors, result = {}, {}
    try:
        result["home_address"] = validate_address(payload["home_address"])
    except InvalidHousehold as error:
        errors.update(
            {f"home_address.{key}": value for key, value in error.fields.items()}
        )
    opt_out, source = payload["email_opt_out"], sources["email_opt_out"]
    if type(opt_out) is not bool and not (
        opt_out is None and (not source.available or source.value is None)
    ):
        errors["email_opt_out"] = "Review the parish email preference."
    result["email_opt_out"] = opt_out
    if errors:
        raise InvalidHousehold(errors)
    return result
