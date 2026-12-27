"""One file format for a database's schema, and the comparison of two (HT-R-044).

A schema fingerprint is one JSON document: a format number, where the schema
was read, and for each kind of object each object's name with the SHA-256 of
its definition. A digest per object, not one for the whole schema, is what
lets the comparison name what differs. It holds names and digests only:
never data, credentials or definitions.

This module knows no product and no database. A product's reader renders the
definitions and hashes them (Stewardship's is
``parishkit.stewardship.schema_inventory``); ``build``, ``render``, ``parse``
and ``compare`` are the same for all of them.
"""

import json
import re
from dataclasses import dataclass

FORMAT = "parishkit-schema-fingerprint"
# Raise this whenever this container or a reader's rendering changes, so two
# files made differently are never compared as if they were alike. A test
# holds what each number stands for (tests/stewardship/test_schema_read.py).
FORMAT_VERSION = 1
# The versions this code reads. Keep the one before when raising
# FORMAT_VERSION: an updater also compares the release before with that
# release's own file (#3591). ``compare`` never compares two versions.
KNOWN_VERSIONS = (FORMAT_VERSION,)
DIGEST = re.compile(r"[0-9a-f]{64}")
HEADER = {"format", "format_version", "product", "release", "engine", "engine_version"}
# The order a person reads a report in: what explains the most comes first.
# A kind this list does not know follows, by name.
KIND_ORDER = (
    "migrations",
    "relations",
    "columns",
    "constraints",
    "indexes",
    "functions",
    "triggers",
    "rules",
    "policies",
)
MISSING, EXTRA, CHANGED = "missing", "extra", "changed"


class FingerprintInvalid(ValueError):
    """Not a fingerprint this code can compare; the message quotes none of it."""


@dataclass(frozen=True)
class Difference:
    """One thing that differs; a digest (or value) is None where it is absent."""

    state: str
    kind: str
    name: str
    expected: str | None
    live: str | None

    def line(self):
        """The report's line. Names are escaped, so each stays on one line."""
        kind, name = (
            text.encode("unicode_escape").decode("ascii")
            for text in (self.kind, self.name)
        )
        return (
            f"{self.state} {kind} {name} "
            f"expected={self.expected or '-'} live={self.live or '-'}"
        )


def build(*, product, release, engine, engine_version, objects):
    """The fingerprint document of ``objects``, a ``{kind: {name: digest}}``."""
    return {
        "format": FORMAT,
        "format_version": FORMAT_VERSION,
        "product": product,
        "release": release,
        "engine": engine,
        "engine_version": engine_version,
        "objects": objects,
    }


def render(document):
    """The document's canonical text: sorted keys, no spare whitespace."""
    return json.dumps(document, sort_keys=True, separators=(",", ":")) + "\n"


def _unique(pairs):
    """Refuse a repeated key, which JSON would otherwise settle silently."""
    result = dict(pairs)
    if len(result) != len(pairs):
        raise FingerprintInvalid("The fingerprint repeats a key.")
    return result


def parse(text):
    """Read a fingerprint file, refusing anything ``render`` could not have made.

    A ``format_version`` not known here is refused too: its objects may mean
    something else, so no comparison by this code could be trusted.
    """
    try:
        document = json.loads(text, object_pairs_hook=_unique)
    except FingerprintInvalid:
        raise
    except (ValueError, RecursionError):  # ValueError: also a number too long.
        raise FingerprintInvalid("The fingerprint is not JSON.") from None
    if not isinstance(document, dict) or document.get("format") != FORMAT:
        raise FingerprintInvalid("The file is not a schema fingerprint.")
    version = document.get("format_version")
    if type(version) is not int:
        raise FingerprintInvalid("The fingerprint has no format version.")
    if version not in KNOWN_VERSIONS:
        raise FingerprintInvalid("The fingerprint has another format version.")
    objects = document.get("objects")
    if set(document) != HEADER | {"objects"} or not all(
        isinstance(document[key], str) for key in HEADER - {"format_version"}
    ):
        raise FingerprintInvalid("The fingerprint's header is malformed.")
    if not isinstance(objects, dict) or not all(
        isinstance(named, dict)
        and all(
            isinstance(digest, str) and DIGEST.fullmatch(digest)
            for digest in named.values()
        )
        for named in objects.values()
    ):
        raise FingerprintInvalid("The fingerprint's objects are malformed.")
    return document


def _kind_key(kind):
    """Sort ``KIND_ORDER``'s kinds first, then any other by name."""
    known = kind in KIND_ORDER
    return (not known, KIND_ORDER.index(kind) if known else 0, kind)


def compare(expected, live):
    """Every ``Difference`` between two documents, in the order to read them.

    Both come from ``parse`` or ``build``, so both have a known format. Two
    format versions, products or engines cannot be compared and are refused.
    The release and the engine's own version are for a person's eyes.
    """
    for key in ("format_version", "product", "engine"):
        if expected[key] != live[key]:
            said = key.replace("_", " ")
            raise FingerprintInvalid(f"The fingerprint is of another {said}.")
    differences = []
    left, right = expected["objects"], live["objects"]
    for kind in sorted(left.keys() | right.keys(), key=_kind_key):
        wanted, found = left.get(kind, {}), right.get(kind, {})
        for name in sorted(wanted.keys() | found.keys()):
            before, after = wanted.get(name), found.get(name)
            if before != after:
                state = (
                    EXTRA if before is None else MISSING if after is None else CHANGED
                )
                differences.append(Difference(state, kind, name, before, after))
    return differences
