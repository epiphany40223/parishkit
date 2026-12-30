"""What ParishSoft's primary address says about a home address change (#3257).

One comparison for a home address change before and after its Entered by hand
mark: the refresh's reconciliation of an open one (``reconciliation``), the
checks of an entered one (``refresh_checks``), the Census changes rows
(``reports.census_changes``) and the Family form (``reviewed``). Comparing an
open change more strictly than an entered one would call an address Staff
typed correctly a Conflict until they marked it.

ParishSoft gives no country and keeps a ZIP+4's last four digits apart, so
neither tells its address from the answer. Its primary address is the home
one, but it may hold a mailing address that was typed as the home one, which
the Family's own mailing answer, given before the form stopped asking for one
(#3274), can show.

Staff often write a right address another way, such as "12 Oak St #4" for "12
Oak Street, Apt 4", so ParishSoft's address is compared by ``place_key`` (#4361).
What is stored, shown or submitted is not: a Family's own change from "St" to
"Street" is a change, and only that spelling answers it (``answer_key``).
"""

import re
from functools import partial

from .comparison import ValueKind, canonical_value
from .merge import KnownValue
from .models import ProposedChange

ZIP_PLUS_FOUR = re.compile(r"([0-9]{5})-[0-9]{4}")

# The words that ``place_key`` reads as one, each line's first being the reading.
# They are the street words of the Family search (0286), so that Staff meet one
# list, less Suite (no home), plus the apartment's. Migration 0301 has the same.
# No word stands in two lines, and none is left out of an address: "Oak" is not
# "Oak St", and "Oak St" is not "Oak Ave". Where a short form has two meanings,
# both spellings of one address still agree: "Dr" may be a Doctor's title, "N" an
# initial, a street's name or an apartment. Two places can read alike only where a
# city has both "N St" and "North St", with one house number and ZIP code. That is
# accepted; a Family that moves from one to the other is still held to the exact
# spelling (``answer_key``).
SAME_WORDS = (
    # One line, because "St" is both: "Saint James Street" is "St. James St".
    "st street saint",
    # Street types, short as the postal service writes them. "Court Street" is
    # "Ct St": each word is read alone, wherever it stands.
    "ave avenue av",
    "rd road",
    "dr drive",
    "ln lane",
    "ct court",
    "cir circle",
    "pl place",
    "blvd boulevard",
    "ter terrace",
    "trl trail",
    "pkwy parkway pky",
    "hwy highway",
    "sq square",
    "rte route rt",
    "pt point",
    "rdg ridge",
    "hts heights",
    "xing crossing",
    # With Saint, the words that cities and streets begin with.
    "mt mount",
    "ft fort",
    # Directions, before or after a street's name.
    "n north",
    "s south",
    "e east",
    "w west",
    "ne northeast",
    "nw northwest",
    "se southeast",
    "sw southwest",
    # One home of several at a house number. A Lot, Floor or Suite is another thing.
    "unit apartment apt #",
)
READINGS = {word: line.split()[0] for line in SAME_WORDS for word in line.split()}


def address_key(value, *, whole_zip=False):
    """An address's confirmation key: the census comparison without the
    country (no read returns ParishSoft's) and, unless ``whole_zip``, with a
    ZIP+4 read as its five digits. Migration 0138's
    ``stewardship_refresh_address_key_v1`` is the SQL twin of the default."""
    if value is None:
        return None
    postal = value.get("postal_code") or ""
    found = None if whole_zip else ZIP_PLUS_FOUR.fullmatch(postal)
    return canonical_value(
        ValueKind.ADDRESS,
        value | {"country": "", "postal_code": found[1] if found else postal},
    )


def _words(text):
    """One part of an address as single-spaced words, each in its one reading.

    A period goes, except between two digits, and a comma is a space, so no two
    numbers ever become one. ``str.split`` splits where SQL's list of spaces does.
    """
    text = re.sub(r"\.(?![0-9])", "", text)
    text = re.sub(r"(^|[^0-9])\.", r"\1 ", text)
    words = text.replace(",", " ").replace("#", " # ").split()
    return " ".join(READINGS.get(word, word) for word in words)


def place_key(value, *, whole_zip=False):
    """An address's key by place, not spelling (#4361): ``address_key`` with its
    two street lines as one text, and each word of them and of the city as
    ``SAME_WORDS`` reads it.

    A second line that is only a number, or a number and a letter, is an
    apartment's: "4" is "Apt 4". On the first line it is not, since "Highway 4" is
    a street. Built from ``address_key``, so what that calls the same is the same
    here, also with ``whole_zip``. Migration 0301's
    ``stewardship_refresh_address_place_v1`` is the SQL twin.
    """
    key = address_key(value, whole_zip=whole_zip)
    if key is None:
        return None
    parts = dict(key)
    first, second = _words(parts.pop("line1")), _words(parts.pop("line2"))
    if re.fullmatch(r"[0-9]+[a-z]?", second):
        second = f"unit {second}"
    street = re.sub(r"(^| )unit( unit)+(?= |$)", r"\1unit", f"{first} {second}")
    return (street.strip(" "), _words(parts.pop("city")), *parts.values())


def answer_key(baseline, carried):
    """The key by which ParishSoft's address is or is not the ``carried`` one.

    ``place_key``, unless the change is only another spelling of its ``baseline``:
    ParishSoft's old address would then be the answer before anybody typed it, so
    such a change compares by ``address_key``. Not a change of only the country or
    the ZIP+4, which has no spelling to look for. Migration 0301's
    ``stewardship_refresh_address_holds_v1`` chooses the same.
    """
    respelled = (
        baseline.available
        and place_key(baseline.value) == place_key(carried)
        and address_key(baseline.value) != address_key(carried)
    )
    return address_key if respelled else place_key


def holds_answer(current, baseline, carried):
    """Whether ParishSoft's address ``current`` is the ``carried`` one.

    By ``answer_key``, except when the carried address differs from the
    ``baseline`` only in its ZIP+4 or country: the ZIP+4 is then what the
    Family asked for, so ParishSoft holds it only with the same one.
    """
    key = answer_key(baseline, carried)
    if baseline.available and key(baseline.value) == key(carried):
        key = partial(place_key, whole_zip=True)
    return key(current) == key(carried)


def only_country_differs(current, carried):
    """Whether ParishSoft's address ``current`` is the ``carried`` one but for
    the country, which ParishSoft cannot hold (#3270).

    By ``address_key`` with the whole ZIP+4, which ParishSoft does hold. Not when
    nothing differs: a US address needs no country remembered. The form remembers
    one over another spelling too (``reviewed._but_for_country``, #4361).
    """
    return address_key(current, whole_zip=True) == address_key(
        carried, whole_zip=True
    ) and canonical_value(ValueKind.ADDRESS, current) != canonical_value(
        ValueKind.ADDRESS, carried
    )


def mailing_primary(current, baseline, carried, mailing):
    """Whether ParishSoft's primary address is evidently the mailing one.

    It is when it holds the Family's ``mailing`` answer and not its home one:
    it then says nothing about the home address (#1749).
    """
    key = answer_key(baseline, carried)
    return (
        mailing is not None
        and key(current) == key(mailing)
        and key(current) != key(carried)
    )


def counted_address(current, baseline, carried, mailing):
    """The value ParishSoft's address counts as in a home address's merge.

    ``baseline`` when it is still that one (a ZIP+4 ParishSoft gained, or
    another spelling, is not a change), ``carried`` when it holds the answer,
    and itself at any other address, which is a Conflict. Unavailable when it is
    no evidence of a Conflict: it is the mailing address, or the baseline is not
    known, so nobody knows whether it changed. The baseline is tried first, because
    the census guard lets a change keep an approval given over a Conflict
    only while ParishSoft's value differs from the baseline.
    """
    if not current.available:
        return current
    if baseline.available and address_key(current.value, whole_zip=True) == address_key(
        baseline.value, whole_zip=True
    ):
        return baseline
    if holds_answer(current.value, baseline, carried):
        return KnownValue(True, carried)
    if not baseline.available or mailing_primary(
        current.value, baseline, carried, mailing
    ):
        return KnownValue(False)
    key = answer_key(baseline, carried)
    return baseline if key(current.value) == key(baseline.value) else current


def counted_value(field, current, baseline, carried, mailing):
    """The value ParishSoft's counts as in a household change's merge.

    The one rule for the Family fields a form reads from ParishSoft, so that
    the refresh and the Family form call the same changes Conflicts. A home
    address is ``counted_address``. The email opt-out (#3273) is a yes or a
    no: with a known old value, ParishSoft's is either that one or the
    answer, never a third. An answer from before the form read the flag has
    no old value, so ParishSoft's other value is no evidence of a Conflict.
    """
    if field == "home_address":
        return counted_address(current, baseline, carried, mailing)
    if baseline.available or current.value == carried:
        return current
    return KnownValue(False)


def mailing_answers(submissions):
    """Each response's mailing address answer, by response id, where it has one.

    Read from its own census change, since the source worker may not read a
    response's answers. One query.
    """
    return dict(
        ProposedChange.objects.filter(
            submission_id__in=submissions,
            entity_kind="family",
            field="mailing_address",
        ).values_list("submission_id", "submitted_value")
    )
