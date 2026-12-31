"""The database's schema against what its release says (HT-R-042 to
HT-R-044, #3591): reading a fingerprint and naming each difference.

A fingerprint is one JSON document: a digest of each object of the schema,
by kind and name. The release's (``releases.FINGERPRINT``) and the live
database's are made by the same command of that release's image
(``pk-stewardship schema-fingerprint``); ``change.Change.schema_read`` reads
the live one, and ``published.Releases.compared`` gives both here.

The format and the comparison are the application's own
(``parishkit.schema_fingerprint``). Here is what only the updater needs: the
first release with a fingerprint, the check that a document is the right
release's, and the words. The live document comes out of a container, so it
is read as strictly as the downloaded one, and every name is ``shown``,
bounded and on one line.
"""

from parishkit.hosttools import releases
from parishkit.hosttools.output import shown
from parishkit.schema_fingerprint import CHANGED, EXTRA, MISSING, compare, parse

from . import release

# The first release that published a fingerprint: an older one is not
# compared (HT-R-042's floor).
FIRST = "1.53.0"
# The most bytes of one.
LIMIT = releases.FINGERPRINT_LIMIT
ENGINE = "postgresql"
# Each kind of object, and each way to differ, in plain words.
KINDS = {
    "migrations": "applied migration",
    "relations": "table, view or sequence",
    "columns": "column",
    "constraints": "constraint",
    "indexes": "index",
    "functions": "function",
    "triggers": "trigger",
    "rules": "rewrite rule",
    "policies": "row policy",
}
STATES = {
    MISSING: "Missing from the database",
    EXTRA: "In the database only",
    CHANGED: "Different in the database",
}
# The most characters of an object's name in a message: a function's has its
# arguments (261 in 1.56.0).
NAME_LIMIT = 400


def too_old(release_of):
    """Why ``release_of`` has no fingerprint to compare with, or None."""
    if releases.parts(release_of.version) >= releases.parts(FIRST):
        return None
    return (
        f"{release_of.tag} is older than {release.TAG}{FIRST}, the first release "
        "with a schema fingerprint"
    )


def document(data, version):
    """The fingerprint ``data`` that release ``version`` made, whole;
    ``ValueError`` says what is wrong with it."""
    found = parse(data.decode("utf-8"))
    wanted = {"product": release.PRODUCT.name, "engine": ENGINE, "release": version}
    for name, value in wanted.items():
        if found[name] != value:
            raise ValueError(f"its {name} is {shown(found[name])}, not {value}")
    if not count(found):
        # Two of these would match, with nothing compared.
        raise ValueError("it names no object")
    return found


def count(found):
    """How many objects a fingerprint has."""
    return sum(len(named) for named in found["objects"].values())


def differences(expected, live, entries=(), accepted=None):
    """A sentence for each object that differs between the release's
    fingerprint and the live one, with both digests, in the order to read
    them (``schema_fingerprint.compare``, which refuses two formats). One
    that ``entries`` (``releases.Record.accepted``, for the release compared
    with) names exactly, with both digests, goes to the list ``accepted``
    instead, with its issue (HT-R-042)."""
    issues = {
        (each["kind"], each["name"], each["expected"], each["live"]): each["issue"]
        for each in entries
    }
    found = []
    for each in compare(expected, live):
        issue = issues.get((each.kind, each.name, each.expected, each.live))
        if issue is None:
            found.append(sentence(each))
        else:
            accepted.append(f"Accepted, issue #{issue}. {sentence(each)}")
    return found


def sentence(each):
    """One ``schema_fingerprint.Difference`` in words."""
    what = f"{KINDS.get(each.kind) or shown(each.kind)} {shown(each.name, NAME_LIMIT)}"
    digests = {"expected": each.expected, "found": each.live}
    said = ", ".join(f"{word} {digest}" for word, digest in digests.items() if digest)
    return f"{STATES[each.state]}: {what} ({said})."
