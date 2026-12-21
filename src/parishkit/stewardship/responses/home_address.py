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
"""

import re

from .comparison import ValueKind, canonical_value
from .merge import KnownValue
from .models import ProposedChange

ZIP_PLUS_FOUR = re.compile(r"([0-9]{5})-[0-9]{4}")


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


def holds_answer(current, baseline, carried):
    """Whether ParishSoft's address ``current`` is the ``carried`` one.

    By ``address_key``, except when the carried address differs from the
    ``baseline`` only in its ZIP+4 or country: the ZIP+4 is then what the
    Family asked for, so ParishSoft holds it only with the same one.
    """
    whole = baseline.available and address_key(baseline.value) == address_key(carried)
    return address_key(current, whole_zip=whole) == address_key(
        carried, whole_zip=whole
    )


def only_country_differs(current, carried):
    """Whether ParishSoft's address ``current`` is the ``carried`` one but for
    the country, which ParishSoft cannot hold (#3270).

    By ``address_key`` with the whole ZIP+4, which ParishSoft does hold. Not
    when nothing differs: a US address needs no country remembered.
    """
    return address_key(current, whole_zip=True) == address_key(
        carried, whole_zip=True
    ) and canonical_value(ValueKind.ADDRESS, current) != canonical_value(
        ValueKind.ADDRESS, carried
    )


def mailing_primary(current, carried, mailing):
    """Whether ParishSoft's primary address is evidently the mailing one.

    It is when it holds the Family's ``mailing`` answer and not its home one:
    it then says nothing about the home address (#1749).
    """
    return (
        mailing is not None
        and address_key(current) == address_key(mailing)
        and address_key(current) != address_key(carried)
    )


def counted_address(current, baseline, carried, mailing):
    """The value ParishSoft's address counts as in a home address's merge.

    ``baseline`` when it is still that one (a ZIP+4 ParishSoft gained is not
    a change), ``carried`` when it holds the answer, and itself at any other
    address, which is a Conflict. Unavailable when it is no evidence of a
    Conflict: it is the mailing address, or the baseline is not known, so
    nobody knows whether it changed. The baseline is tried first, because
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
    if not baseline.available or mailing_primary(current.value, carried, mailing):
        return KnownValue(False)
    if address_key(current.value) == address_key(baseline.value):
        return baseline
    return current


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
