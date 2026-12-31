"""Which release to install, and what its record says (#3526).

The shared host-tooling spec's Resolution and The release record
(docs/specs/host-tooling/spec.md): HT-R-015 (the eligible release),
HT-R-016 (no downgrades), P-5 (a withdrawn release is a prerelease) and
P-16 (a release with manual prerequisites waits for a person). Every
product's releases are in one repository, each tagged with its product's
prefix (``stewardship-vX.Y.Z``), so the newest release on GitHub may be
another product's: never GitHub's "latest".

``listed`` reads one page of GitHub's public list of releases (no token:
nothing here needs one), strictly, as untrusted data. ``newer`` keeps a
product's own published releases newer than the running one, newest
first: drafts and prereleases (withdrawn, P-5) are dropped, and so is
every release not newer than the running one (HT-R-016). ``record``
reads a release's ``release.json``, which a caller passes only once
cosign has verified its bundle for that release's exact identity
(``cosign.verify_blob_call``): nothing of it is read before. Its
``Record.fits`` says whether it can be installed over the running
release: its ``upgrade.min_from_version`` (the floor, #3517) at or below
the running version, and no manual prerequisites (P-16, which the
updater does not yet collect: refused, naming each one's guide section
when it can).

An older updater reads a newer release's record, so ``record`` holds
strictly only the fields that keep their names and meanings in every
later release (The release record, HT-R-048): ``product``, ``version``,
``upgrade.min_from_version``, whether ``upgrade.manual_prerequisites``
is empty, the product's own image by its digest and, when a record has
it, ``updater``. Anything wrong with one of those, another product or
another version, is refused. Every other known field (the paired
images, each prerequisite's form, ``schema_change``) is read when it can
be and otherwise noted in ``Record.unread``, for the reader that needs
it (the new updater, after its hand-over) to refuse; ``schema_change``
unread or absent is None, "may change the schema", and
``accepted_schema_differences`` accepts nothing. Unknown fields are
noted and ignored.

Pure logic over the bytes it is given: the downloads are a product's
tool's (``download``), so all of it is tested on any machine.
"""

import hashlib
import re
from dataclasses import dataclass
from datetime import UTC, datetime

from . import jsondata
from .output import shown

# The repository every product releases from, and where its releases are
# listed (GitHub's REST API, a page at a time) and their assets
# downloaded from; whole literals, which the structural tests read as
# URLs, not host paths.
LIST_URL = (
    "https://api.github.com/repos/epiphany40223/parishkit/releases"
    "?per_page=100&page={page}"
)
PAGE_SIZE = 100
ASSET_URL = "https://github.com/epiphany40223/parishkit/releases/download/{tag}/{name}"
PAGE = "https://github.com/epiphany40223/parishkit/releases/tag/{tag}"
# A release's record and its build-provenance bundle (release.yml), and
# the most bytes each may be: a record is about a kilobyte, a bundle a
# few; a page of the list holds each release's notes, so a few megabytes.
RECORD = "release.json"
BUNDLE = "release.json.sigstore.json"
RECORD_LIMIT = 64 * 1024
BUNDLE_LIMIT = 256 * 1024
# A release's schema fingerprint and its bundle (HT-R-045): 1.4 MB for
# Stewardship 1.56.0, and below the working directory's 16 MiB a file.
FINGERPRINT = "schema-fingerprint.json"
FINGERPRINT_BUNDLE = "schema-fingerprint.json.sigstore.json"
FINGERPRINT_LIMIT = 8 * 1024 * 1024
# A page of 100 releases: each lists about ten assets of about 2 KB
# each (with their uploader) and its notes, a few KB, so about 1 to 3 MB
# a page; 8 MiB leaves about three times that, below the working
# directory's 16 MiB a file (download).
PAGE_LIMIT = 8 * 1024 * 1024
# A version, X.Y.Z, as the release tools write it (no leading zero),
# each part at most nine ASCII digits, more than any release will reach.
VERSION = re.compile(r"(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})")
# An image named by its digest, as a record names its paired images.
BY_DIGEST = re.compile(
    r"[a-z0-9]+(?:[._/-][a-z0-9]+)*(?::[A-Za-z0-9_][A-Za-z0-9_.-]{0,127})?"
    r"@sha256:[0-9a-f]{64}"
)
# ``updater``'s zipapp (#3582): its path in the image (plain ASCII, so it
# can be named without escaping; the product that copies it out holds it
# to its place in the image, HT-R-049), its sha256, its release (the
# record's own, as a tag) and the hand-off numbers it accepts (HT-R-050),
# each a whole number from 1. The fields it must have; a later one it has
# is noted and ignored, as one of ``upgrade`` is. Only their form is held
# here: comparing the hand-off numbers with the running updater's comes
# with the hand-off (#3584).
UPDATER_PATH = re.compile(r"[A-Za-z0-9._/-]{1,255}")
SHA256 = re.compile(r"[0-9a-f]{64}")
UPDATER = ("path", "sha256", "release", "handoffs")
# When GitHub says a release was published (UTC, to the second), in
# ASCII digits (``strptime`` alone would take any digit).
PUBLISHED = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z")
PUBLISHED_FORMAT = "%Y-%m-%dT%H:%M:%SZ"
# ``upgrade``'s fields: the two every record has, then those known.
UPGRADE = ("min_from_version", "manual_prerequisites")
UPGRADE_KNOWN = (*UPGRADE, "schema_change", "accepted_schema_differences")
# What each entry of ``accepted_schema_differences`` has (HT-R-042).
ACCEPTED = ("release", "kind", "name", "expected", "live", "issue")


class Refused(Exception):
    """The list, a record or the running version could not be used: the
    message says why."""


@dataclass(frozen=True)
class Listed:
    """One release on GitHub's list: its tag, whether it is a draft or a
    prerelease (withdrawn, P-5), and ``published_at``, when it was
    published (an aware UTC ``datetime``, from which HT-R-015's deferral
    is measured; None for a draft, which GitHub gives none)."""

    tag: str
    draft: bool
    prerelease: bool
    published_at: object


@dataclass(frozen=True)
class Product:
    """One product's releases: ``name``, its records' ``product`` field
    ("stewardship"); ``signer``, the ``cosign.Signer`` its releases are
    signed by (the release workflow, the tags' prefix, a whole tag's
    pattern and the pattern of its own image by digest), so the prefix
    and the image's pattern are given once; ``image_field``, the record's
    field naming its own image; and ``paired``, the fields naming the
    images it pins, each by digest."""

    name: str
    signer: object
    image_field: str
    paired: tuple

    @property
    def tag(self):
        """Its tags' prefix ("stewardship-v")."""
        return self.signer.tag

    @property
    def image(self):
        """The pattern of its own image by digest."""
        return self.signer.image

    @property
    def fields(self):
        """The record's known fields, in its order."""
        return (
            "product",
            "version",
            self.image_field,
            *self.paired,
            "upgrade",
            "updater",
        )


@dataclass(frozen=True)
class Record:
    """What a verified record says: its ``version``, its own ``image``,
    ``min_from``, the oldest version it installs over, ``updater`` (the
    zipapp's ``path`` in the image, its ``sha256``, its ``release`` and
    its ``handoffs``, or None: a record from before the first release
    whose image carries it, which names no newer updater, so the running
    one carries on, while a record of a release newer than the running
    updater's without it is a defect the hand-off refuses, #3584); then
    what is read when it can be: the ``paired`` images by field,
    ``prerequisites``, each an (ID, guide section) or None for an entry
    in a form this tool cannot read, ``schema_change`` (None when the
    record does not say: "may change"); ``accepted``, the differences of
    the database it accepts before its change (``ACCEPTED``'s fields each;
    none if any is in another form); ``unread``, the known fields
    missing or in a form this tool cannot read, which a reader that needs
    one refuses; and ``unknown``, the fields it has that this tool does
    not know (those of ``upgrade`` and ``updater`` by dotted name), noted
    and ignored, each name ``shown`` as it may be anything."""

    version: str
    image: str
    min_from: str
    updater: object
    paired: dict
    prerequisites: tuple
    schema_change: object
    unread: tuple
    unknown: tuple
    # The sha256 of the verified record itself, which the hand-off record
    # names its target by (HT-R-051); None where none was read.
    sha256: object = None
    accepted: tuple = ()

    def below_floor(self, running):
        """Why this release cannot be installed over the version
        ``running``, older than its floor, or None: an older release may
        accept it (HT-R-015)."""
        if running_parts(running) < parts(self.min_from):
            return f"it installs only over {self.min_from} or later, and {running} runs"
        return None

    def waiting(self):
        """Why this release waits for a person, or None: it needs manual
        prerequisites the updater cannot supply yet (P-16), each named
        with its guide section, or, when one is in a form this tool
        cannot read, pointed to its release notes."""
        if not self.prerequisites:
            return None
        said = "it needs manual prerequisites, which a person supplies by following"
        if None in self.prerequisites:
            return f"{said} its guide, named in its release notes"
        named = "; ".join(
            f"{shown(name)} ({shown(guide)})" for name, guide in self.prerequisites
        )
        return f"{said} its guide: {named}"

    def fits(self, running):
        """Why this release cannot be installed over ``running`` (a
        version), or None: ``below_floor``'s reason, then ``waiting``'s."""
        return self.below_floor(running) or self.waiting()


def parts(version):
    """A version's (major, minor, patch), to compare."""
    return tuple(int(part) for part in version.split("."))


def tag_parts(tag):
    """The ``parts`` of the version a release tag ends in (``VERSION``),
    or None for anything else: the engine compares two releases of one
    product by their tags, as ``state.json`` and the ``changing`` record
    keep them (#3577)."""
    if not isinstance(tag, str):
        return None
    found = re.search(f"(?<![0-9.]){VERSION.pattern}$", tag)
    return None if found is None else parts(found[0])


def running_parts(running):
    """The running version's ``parts``; one that is not a whole version
    (``VERSION``, ASCII digits) is ``Refused``, never compared."""
    if not (isinstance(running, str) and VERSION.fullmatch(running)):
        raise Refused(f"the running version, {shown(running)}, is not a version")
    return parts(running)


def list_url(page):
    """Where page ``page`` (from 1) of the list of releases is."""
    return LIST_URL.format(page=page)


def asset_url(tag, name):
    """Where release ``tag``'s asset ``name`` is downloaded from."""
    return ASSET_URL.format(tag=tag, name=name)


def page_url(tag):
    """Where release ``tag``'s page is, for a person to look at."""
    return PAGE.format(tag=tag)


def published(value):
    """GitHub's ``published_at`` as an aware UTC ``datetime``, or None
    if it is not one."""
    if not (isinstance(value, str) and PUBLISHED.fullmatch(value)):
        return None
    try:
        return datetime.strptime(value, PUBLISHED_FORMAT).replace(tzinfo=UTC)
    except ValueError:
        return None


def listed(data):
    """One page of GitHub's list of releases, as ``Listed`` in its order,
    read strictly (``jsondata.parsed``): a list of objects, each with a
    ``tag_name`` (text), ``draft`` and ``prerelease`` (true or false) and
    ``published_at`` (a time, or null for a draft); their other fields
    are not read. Anything else is ``Refused``."""

    def problem(found):
        """What is wrong with the page, or None."""
        if not isinstance(found, list):
            return "it is not a list"
        for entry in found:
            if not isinstance(entry, dict):
                return "an entry is not an object"
            if not isinstance(entry.get("tag_name"), str):
                return "an entry has no tag_name"
            tag = shown(entry["tag_name"])
            flags = (entry.get("draft"), entry.get("prerelease"))
            if not all(isinstance(flag, bool) for flag in flags):
                return f"{tag} has no draft or prerelease flag"
            when = entry.get("published_at")
            if published(when) is None and not (entry["draft"] and when is None):
                return f"{tag} has no publication time"
        return None

    try:
        found = jsondata.parsed(data, problem)
    except ValueError as error:
        raise Refused(f"GitHub's list of releases cannot be used: {error}") from None
    return [
        Listed(e["tag_name"], e["draft"], e["prerelease"], published(e["published_at"]))
        for e in found
    ]


def version_of(tag, product):
    """The version of ``product``'s release ``tag``, or None for a tag
    that is not one: another product's, not a whole version, or not a
    tag its signer signs (``Signer.release``)."""
    if not tag.startswith(product.tag):
        return None
    version = tag.removeprefix(product.tag)
    if VERSION.fullmatch(version) and product.signer.release.fullmatch(tag):
        return version
    return None


def newer(entries, product, running):
    """``product``'s published releases in ``entries`` newer than the
    version ``running``, as (tag, version), newest first, each version
    once: drafts and prereleases (withdrawn, P-5) dropped, and every
    release at or below the running one (HT-R-016)."""
    floor = running_parts(running)
    found = {}
    for entry in entries:
        version = version_of(entry.tag, product)
        if version is None or entry.draft or entry.prerelease:
            continue
        if parts(version) > floor:
            found[version] = entry.tag
    ordered = sorted(found, key=parts, reverse=True)
    return [(found[version], version) for version in ordered]


def last_page(entries, product, running):
    """Whether no later page of the list is needed: this one is short
    (the last there is), or its last release of ``product`` is at or
    below the running one.

    GitHub lists releases newest created first, and a product's versions
    rise as they are created (there are no release branches), so a later
    page holds only older releases. A release published again later sits
    higher than its version: deciding on the page's last release of the
    product, not on any, keeps one such release near the top from
    stopping the read early. The caller bounds how many pages it reads.
    """
    if len(entries) < PAGE_SIZE:
        return True
    floor = running_parts(running)
    versions = [v for e in entries if (v := version_of(e.tag, product)) is not None]
    return bool(versions) and parts(versions[-1]) <= floor


def record(data, product, version):
    """The verified ``release.json`` of ``product``'s release ``version``
    as a ``Record``: the fields every updater reads held strictly
    (``problem``, ``Refused`` naming what is wrong), the rest read
    leniently (``lenient``)."""
    try:
        fields = jsondata.parsed(data, lambda found: problem(found, product, version))
    except ValueError as error:
        raise Refused(
            f"{RECORD} of {product.tag}{version} cannot be used: {error}"
        ) from None
    upgrade = fields["upgrade"]
    paired, prerequisites, schema_change, accepted, unread = lenient(fields, product)
    # Fields this tool does not know, noted and ignored (HT-R-048).
    unknown = sorted(set(fields) - set(product.fields))
    unknown += sorted(f"upgrade.{name}" for name in set(upgrade) - set(UPGRADE_KNOWN))
    updater = fields.get("updater")
    if updater is not None:
        unknown += sorted(f"updater.{name}" for name in set(updater) - set(UPDATER))
        updater = {name: updater[name] for name in UPDATER}
    return Record(
        version=version,
        image=fields[product.image_field],
        min_from=upgrade["min_from_version"],
        updater=updater,
        paired=paired,
        prerequisites=prerequisites,
        schema_change=schema_change,
        unread=tuple(unread),
        unknown=tuple(shown(name) for name in unknown),
        sha256=hashlib.sha256(data).hexdigest(),
        accepted=accepted,
    )


def problem(fields, product, version):
    """What is wrong with the fields of a record of ``product``'s
    ``version`` that every updater reads (HT-R-048), or None: its
    ``product`` and ``version``, its own image by digest, ``upgrade``'s
    floor, a version older than ``version``, its list of prerequisites
    (only whether it is empty is read here), and ``updater`` when it is
    there. Every other field is left alone."""
    if not isinstance(fields, dict):
        return "it is not a JSON object"
    required = ("product", "version", product.image_field, "upgrade")
    missing = [field for field in required if field not in fields]
    if missing:
        return f"it has no {', '.join(missing)}"
    if fields["product"] != product.name:
        return f"it is for the product {shown(fields['product'])}, not {product.name}"
    if fields["version"] != version:
        return f"it is for version {shown(fields['version'])}, not {version}"
    image = fields[product.image_field]
    if not (isinstance(image, str) and product.image.fullmatch(image)):
        return f"{product.image_field} is not {product.name}'s image by its digest"
    updater = fields.get("updater")
    if updater is not None and (found := updater_problem(updater, product, version)):
        return found
    upgrade = fields["upgrade"]
    if not isinstance(upgrade, dict):
        return "upgrade is not an object"
    missing = [field for field in UPGRADE if field not in upgrade]
    if missing:
        return f"upgrade has no {', '.join(missing)}"
    oldest = upgrade["min_from_version"]
    if not (isinstance(oldest, str) and VERSION.fullmatch(oldest)):
        return "upgrade.min_from_version is not a version"
    if parts(oldest) >= parts(version):
        return f"upgrade.min_from_version, {oldest}, is not older than {version}"
    if not isinstance(upgrade["manual_prerequisites"], list):
        return "upgrade.manual_prerequisites is not a list"
    return None


def updater_problem(updater, product, version):
    """What is wrong with a record's ``updater`` (``UPDATER``'s fields), or
    None: a plain path, a sha256, the record's own release, and a list of
    whole numbers from 1 (true is no number)."""
    if not (isinstance(updater, dict) and all(name in updater for name in UPDATER)):
        return f"updater does not have {', '.join(UPDATER)}"
    path, sha256 = updater["path"], updater["sha256"]
    if not (isinstance(path, str) and UPDATER_PATH.fullmatch(path)):
        return "updater.path is not a plain path"
    if not (isinstance(sha256, str) and SHA256.fullmatch(sha256)):
        return "updater.sha256 is not a sha256"
    if updater["release"] != product.tag + version:
        return f"updater.release is not {product.tag}{version}"
    numbers = updater["handoffs"]
    if not (
        isinstance(numbers, list)
        and numbers
        and all(type(number) is int and number >= 1 for number in numbers)
    ):
        return "updater.handoffs is not a list of hand-off numbers"
    return None


def lenient(fields, product):
    """The known fields of a record that ``problem`` passed which an
    updater about to hand over does not depend on (HT-R-048), read when
    they can be: the paired images by digest, each prerequisite's ID and
    guide section (None for an entry in another form),
    ``schema_change`` (None unless true or false) and the schema
    differences it accepts (none unless each is in its form); and the names
    of those missing or in another form, ``unread``."""
    unread = []
    paired = {}
    for field in product.paired:
        value = fields.get(field)
        if isinstance(value, str) and BY_DIGEST.fullmatch(value):
            paired[field] = value
        else:
            unread.append(field)
    upgrade = fields["upgrade"]
    prerequisites = []
    for at, entry in enumerate(upgrade["manual_prerequisites"]):
        named = isinstance(entry, dict) and (entry.get("id"), entry.get("guide"))
        if named and all(isinstance(part, str) for part in named):
            prerequisites.append(named)
        else:
            prerequisites.append(None)
            unread.append(f"upgrade.manual_prerequisites[{at}]")
    schema_change = upgrade.get("schema_change")
    if not isinstance(schema_change, bool):
        if schema_change is not None:
            unread.append("upgrade.schema_change")
        schema_change = None
    accepted = upgrade.get("accepted_schema_differences") or []
    if not (isinstance(accepted, list) and all(map(accepts, accepted))):
        unread.append("upgrade.accepted_schema_differences")
        accepted = []
    return paired, tuple(prerequisites), schema_change, tuple(accepted), unread


def accepts(entry):
    """Whether ``entry`` is one accepted difference in its form: the tag of
    the release compared with, the object's kind and name, both digests
    (null for the side it is absent from) and the issue's number."""
    if not (isinstance(entry, dict) and all(name in entry for name in ACCEPTED)):
        return False
    texts = [entry[name] for name in ("release", "kind", "name")]
    digests = [entry[name] for name in ("expected", "live") if entry[name] is not None]
    return (
        all(isinstance(text, str) for text in texts)
        and bool(digests)
        and all(isinstance(each, str) and SHA256.fullmatch(each) for each in digests)
        and type(entry["issue"]) is int
    )
