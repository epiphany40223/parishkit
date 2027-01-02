"""The database's schema against what its release says (HT-R-042 to HT-R-044): the
updater's hook that reads the live one, and each difference in words.

A fingerprint is one JSON document: a digest of each object of the schema, by kind and
name. The release's (``releases.FINGERPRINT``) and the live database's are made by the
same command of that release's image, ``parishkit-sync schema-fingerprint``. The format
and the comparison are the application's own (``parishkit.schema_fingerprint``);
``published.Releases.compared`` gives both here. The live one comes out of a container,
so it is read as strictly as the downloaded one.

**Only a difference that was found refuses an update.** Whatever else fails is said in
the log, and the update goes on: a server must not be kept from a fix by its check.

Stewardship's updater has the same functions in its own ``host.schema`` and
``host.published``. They are to be shared (the deployment plan, 11.2a).
"""

from parishkit.hosttools.hooks import HookFailed
from parishkit.hosttools.output import error_words, shown
from parishkit.hosttools.supervise import Interrupted, Unfinished, status
from parishkit.schema_fingerprint import CHANGED, EXTRA, MISSING, compare, parse

from . import calls, failed, release

ENGINE = "sqlite"
WHAT = "reading the schema of Sync's database"
# Each kind of object that the reader gives, and each way to differ, in plain words.
KINDS = {
    "migrations": "applied migration",
    "relations": "table or view",
    "columns": "column",
    "constraints": "constraint",
    "indexes": "index",
    "triggers": "trigger",
}
STATES = {
    MISSING: "Missing from the database",
    EXTRA: "In the database only",
    CHANGED: "Different in the database",
}
# The most characters of an object's name in a message: a constraint's has its columns.
NAME_LIMIT = 400


def schema_read(context, release_of):
    """The live schema's fingerprint (``document``), read by the image of
    ``release_of``, whether Sync runs or not; or, in words, why it was not."""
    try:
        ended = calls.OneOffs(context.run_id).result(
            context.run, "schema", WHAT, image=release_of.image
        )
        if status(ended) == calls.UNKNOWN:
            return f"{release_of.tag} has no command that reads the database's schema"
        if status(ended) != 0:
            raise HookFailed(f"{WHAT} failed: {failed.words(ended, 'it')}")
        try:
            return document(ended.output or b"", release_of.version)
        except ValueError as error:
            raise HookFailed(
                f"{WHAT} gave no answer that can be used: {error}"
            ) from None
    except (Interrupted, Unfinished):
        raise
    except HookFailed as error:
        return str(error)
    except Exception as error:
        return f"{WHAT} failed: {error_words(error)}"


def document(data, version):
    """The fingerprint ``data`` that release ``version`` made, whole; ``ValueError``
    says what is wrong with it."""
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
    """A sentence for each object that differs between the release's fingerprint and the
    live one, with both digests, in the order to read them. One that ``entries``
    (``releases.Record.accepted``, for the release compared with) names exactly, with
    both digests, goes to the list ``accepted`` instead, with its issue (HT-R-042)."""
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
