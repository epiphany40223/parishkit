"""Telling Members of one household with the same name apart on the form (#4180).

A father and son may both be "Sam Example". The form then titles their pages, and
their panels on Review, "Sam Example Sr." and "Sam Example Jr.", or, where the
suffix doesn't tell them apart, "Sam Example (born 1950)". Every other Member is
shown by first and last name alone. This is only how a Member is called on the
page: it is no answer, is stored nowhere and is never compared with anything.
"""

import re
import unicodedata
from collections import defaultdict

from .census import clean_text

# What may be added to a name, by the form fields that hold it, in this order.
SUFFIX, BIRTH = "suffix", "birth_date"
_YEAR = re.compile(r"([1-9][0-9]{3})-[0-9]{2}-[0-9]{2}")


def suffix_words(value):
    """A suffix as shown; nothing for one that the form could not accept."""
    return " ".join((clean_text(value, 100) or "").split())


def birth_year(value):
    """The year of an ISO birth date; nothing for anything else."""
    found = _YEAR.fullmatch(value) if type(value) is str else None
    return found[1] if found else ""


def _key(*words):
    """Words as a reader compares them, without case, dots and extra spaces."""
    text = unicodedata.normalize("NFC", " ".join(words)).casefold()
    return " ".join(re.sub(r"[.,]", " ", text).split())


def look_alikes(names):
    """The groups of ids with one name; ``names`` is ``{id: (first, last)}``."""
    groups = defaultdict(list)
    for identifier, (first, last) in names.items():
        groups[_key(first, last)].append(identifier)
    return [group for key, group in groups.items() if key and len(group) > 1]


def told_apart(people):
    """What to add to the name of each Member who shares one: ``{id: fields}``.

    ``people`` is ``{id: (first, last, suffix, birth year)}``. The suffix alone
    if every one of the group then differs, else the birth year too, else
    nothing, since the same addition to each would help nobody.
    """
    fields = {}
    for group in look_alikes({key: person[:2] for key, person in people.items()}):
        suffixes = {_key(people[key][2]) for key in group}
        both = {(_key(people[key][2]), people[key][3]) for key in group}
        if len(suffixes) == len(group):
            fields |= dict.fromkeys(group, (SUFFIX,))
        elif len(both) > 1:
            fields |= dict.fromkeys(group, (SUFFIX, BIRTH))
    return fields


def shown_name(person, fields=()):
    """A Member's name with what tells them apart, as ``memberName`` writes it in
    family-v1.js."""
    first, last, suffix, year = person
    name = f"{first} {last}".strip()
    if SUFFIX in fields and suffix:
        name += f" {suffix}"
    if BIRTH in fields and year:
        name += f" (born {year})"
    return name
