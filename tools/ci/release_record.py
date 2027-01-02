#!/usr/bin/env python3
"""A release record, Stewardship's or Sync's: write it, and check it as a
downloader does.

The host-tooling spec (docs/specs/host-tooling/spec.md) says what a release
carries ("Release assets", HT-R-007), what its record holds ("The release
record") and how a host checks it ("Verification", steps 3 and 4). #3216's
first slice gives Stewardship's release workflow those assets; this script
holds the record's rules, so that the workflow and its tests share them.

Each product's values are one entry of PRODUCTS. The record is Stewardship's,
and everything below is said of it, unless the first argument names another:

    release_record.py --product sync COMMAND ...

The product is never guessed from a tag, so a tag of another one is refused.
Sync (task 15.1 of docs/specs/sync/deployment/tasks.md) differs in this: its
image pins Caddy alone; it has no schema fingerprint until task 11.2, so
--fingerprint is no argument of its and SHA256SUMS names three files; its floor
is 0.0.0; it has no file of manual prerequisites yet, so a new major version is
refused; and --previous none says that no release came before, which is
refused once its floor is raised.

    release_record.py write --tag TAG --image IMAGE --services FILE
        --updater-sha256 SHA256 --previous TAG --fingerprint FILE
        --installer FILE --script FILE --out DIR

release.yml's sign-release job, once the image is pushed and smoke-tested:
writes DIR/release.json, DIR/schema-fingerprint.json, the installer (#3689) as
DIR/parishkit-stewardship-install-X.Y.Z.pyz, the one-command script (#3215) as
the same name with .sh, and DIR/SHA256SUMS, each created new (a re-run never
overwrites a record), then checks them as below.
IMAGE is the pushed image by digest; --services is the JSON the pushed image
prints when asked which PostgreSQL, Valkey and Caddy images it pins (as the
upgrade's host half asks it, #3126); --updater-sha256 is the sha256 of the
updater's zipapp taken out of the pushed image, which release_host_files.py
held to a rebuild from the checkout (#3582); --previous is the newest release
before this one (release_evidence.py previous-release); --fingerprint is the
schema fingerprint that release_fingerprint.py made, --installer the
installer's zipapp that the job built, and --script the script stamped for that
very file (parishkit.stewardship.host.bootstrap), each copied as it is. The record's
upgrade field is upgrade()'s, below.

    release_record.py floor --tag TAG --previous TAG

upgrade()'s checks, so that a release the record would refuse stops before
its tag exists: release.sh asks it of the release pull request's own tree
before it merges, and release.yml's check-tag job again, before anything is
built. Prints the floor's release tag, for check-tag to check that it is a
release (not a draft).

The upgrade field (host-tooling spec, HT-R-015 and P-16; #3517):
min_from_version is the floor, UPGRADE_FLOOR in tools/release_tags.py, never
newer than the previous release, so that no record strands a host on a
withdrawn release. manual_prerequisites comes from PREREQUISITES (below):
every major version above the floor's, up to the release's own, needs its
table there (an empty list says "none"), and a release that starts a new
major version carries its own. A host on the floor's release may install
the release directly, so no major version it would pass over unasked may
have prerequisites: neither one between the floor's and the release's, nor,
for a later release of a major version, its own. The floor must be raised
first. Every other release has none.

    release_record.py check --dir DIR --tag TAG [--image IMAGE]
        [--services FILE] [--updater-sha256 SHA256]

What a downloader checks once cosign has verified the build-provenance
bundles of the five files for the release's exact identity: SHA256SUMS names
release.json, schema-fingerprint.json, the installer and the one-command script,
with their sha256; the fingerprint is this product's and the tag's version's,
and lists a schema; the installer is a zipapp stamped with that version, and the
script with that version and that installer's sha256; and release.json
holds exactly the record's fields, for this product and the tag's version, each
image by digest (the application image from the release's own package), the
version it upgrades from older than this one, and the updater the image
carries (its path there, sha256, release and hand-off numbers). With
--image, --services and --updater-sha256, also that its images are the ones
the workflow pushed and the image pins, and its updater the one taken out of
the pushed image. It prints the application image, which the caller then
verifies with cosign (step 4).

Fields whose values do not exist yet are left out until the slice that makes
them: schema_change and accepted_schema_differences. Each manual
prerequisite is held to the form the spec decided (prerequisites_problem());
its validation, and a during one's step and time limit, are the updater's to
read and check, and the first updater installs no release that has one
(P-16).

check is the release workflow's check of the record it just wrote, exact
for this slice; it is not the host's reader. Records are immutable, so the
updater must accept these ones as they are: no schema_change (read as "may
change"), no accepted_schema_differences, up to the first release with a
schema fingerprint (#3496) a SHA256SUMS that names release.json alone, up to
the first with the installer (#3689) or the script (#3215) one that does not
name it, and, up to
the first release whose image carries the updater (#3582), no updater (read
as "no newer updater": the running one carries on).

Each exits 0, or 1 with an ``::error::`` line. Standard library only: the
jobs that run it install no Python packages, and it starts no program.
"""

import argparse
import hashlib
import importlib.util
import io
import json
import re
import sys
import tomllib
import zipfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
_SPEC = importlib.util.spec_from_file_location(
    "release_tags", ROOT / "tools" / "release_tags.py"
)
release_tags = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(release_tags)
_SPEC = importlib.util.spec_from_file_location(
    "schema_fingerprint", ROOT / "src" / "parishkit" / "schema_fingerprint.py"
)
schema_fingerprint = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(schema_fingerprint)

PRODUCT = "stewardship"
NAME = "release.json"
FINGERPRINT = "schema-fingerprint.json"
SUMS = "SHA256SUMS"
# The installer's zipapp (#3689), an asset named for its release.
INSTALLER = "parishkit-stewardship-install"
# Larger than any record; read no further than this. A fingerprint is about a
# megabyte, and its reader stops at the same size (schema_read.py); the
# installer is about a megabyte too.
LIMIT = 64 * 1024
FINGERPRINT_LIMIT = INSTALLER_LIMIT = 16 * 1024 * 1024
# The one-command script's last line, whole: without it nothing runs.
SCRIPT_END = '\n{ bootstrap "$@"; }\n'
# The one package the application image may come from, by digest alone: the
# repository release.yml pushes to (a test holds it to the production
# renderer's PRODUCTION_IMAGE_PATTERN). A downloader stamps it, as Sync's
# installer stamps its own (src/parishkit/sync/host/release.py).
REPOSITORY = "ghcr.io/epiphany40223/parishkit/stewardship"
APPLICATION = re.compile(re.escape(REPOSITORY) + "@sha256:[0-9a-f]{64}")
# A service image: a Docker Hub name, its tag if any, and its digest, as
# runtime_topology.py pins POSTGRES_IMAGE, VALKEY_IMAGE and CADDY_IMAGE.
BY_DIGEST = re.compile(
    r"[a-z0-9]+(?:[._/-][a-z0-9]+)*(?::[A-Za-z0-9_][A-Za-z0-9_.-]{0,127})?"
    r"@sha256:[0-9a-f]{64}"
)
# The keys the image's answer has, and the record's field for each.
SERVICES = {
    "postgres": "postgres_image",
    "valkey": "valkey_image",
    "caddy": "caddy_image",
}
UPGRADE = ("min_from_version", "manual_prerequisites")
# Each major version's manual prerequisites, committed (P-16, #3517).
PREREQUISITES = ROOT / "tools" / "stewardship-release-prerequisites.toml"
# Where a refusal tells a person to change the floor.
FLOOR_HOME = "UPGRADE_FLOOR in tools/release_tags.py"
# A manual prerequisite's kinds and phases (host-tooling spec, "The release
# record"): a value to supply or an external action to confirm; needed
# before the site goes down, or possible only while it is down.
KINDS = ("input", "action")
PHASES = ("before", "during")
# The updater's zipapp the image carries (#3582; host-tooling spec, "The
# release record"): where the Dockerfile puts it, and the hand-off numbers
# (HT-R-050) the updater of this checkout accepts. A test holds each to the
# updater's own (paths.IMAGE_UPDATER, selfupdate.HANDOFFS).
UPDATER = ("path", "sha256", "release", "handoffs")
UPDATER_PATH = (
    "/usr/local/share/parishkit-stewardship/host/parishkit-stewardship-update"
)
UPDATER_HANDOFFS = (1,)
SHA256 = re.compile(r"[0-9a-f]{64}")
SUMS_LINE = re.compile(r"([0-9a-f]{64})  (\S+)")
VERSION = re.compile(r"(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)")


@dataclass(frozen=True)
class Product:
    """What of a release record is one product's own.

    ``prefixes`` are those of its release tags, the one new tags get first. Its
    image is ``image_field``, from ``repository``; ``services`` are the others, as
    SERVICES, each of the form ``pinned``. ``floor``, ``unpublished`` and
    ``prerequisites`` (a file, or None) are asked when they are needed;
    ``floor_home`` says where a person changes the floor. ``fingerprint`` is
    whether its releases have one, and ``first`` whether one may have no release
    before it."""

    name: str
    title: str
    prefixes: tuple[str, ...]
    repository: str
    image_field: str
    services: dict[str, str]
    pinned: re.Pattern
    updater_path: str
    installer: str
    floor: Callable[[], str]
    floor_home: str
    unpublished: Callable[[], tuple[str, ...]]
    prerequisites: Callable[[], Path | None]
    fingerprint: bool = True
    first: bool = False

    @property
    def fields(self):
        """The record's fields, in its order."""
        return (
            "product",
            "version",
            self.image_field,
            *self.services.values(),
            "upgrade",
            "updater",
        )

    def owns(self, image):
        """Whether ``image`` is this product's own, by its digest."""
        found = re.escape(self.repository) + "@sha256:[0-9a-f]{64}"
        return isinstance(image, str) and re.fullmatch(found, image) is not None

    def tag(self, version):
        """The tag of its release ``version``."""
        return self.prefixes[0] + version


STEWARDSHIP = Product(
    name=PRODUCT,
    title="Stewardship",
    prefixes=release_tags.PREFIXES,
    repository=REPOSITORY,
    image_field="stewardship_image",
    services=SERVICES,
    pinned=BY_DIGEST,
    updater_path=UPDATER_PATH,
    installer=INSTALLER,
    floor=lambda: release_tags.UPGRADE_FLOOR,
    floor_home=FLOOR_HOME,
    unpublished=lambda: release_tags.UNPUBLISHED_TAGS,
    prerequisites=lambda: PREREQUISITES,
)
# Sync's are held to its own tools' (src/parishkit/sync/host/release.py and
# paths.py) by tests/sync/host/test_release_record.py.
SYNC = Product(
    name="sync",
    title="Sync",
    prefixes=(release_tags.SYNC_TAG_PREFIX,),
    repository="ghcr.io/epiphany40223/parishkit-sync",
    image_field="sync_image",
    services={"caddy": "caddy_image"},
    pinned=re.compile(
        r"docker\.io/library/caddy(?::[A-Za-z0-9_][A-Za-z0-9_.-]{0,127})?"
        r"@sha256:[0-9a-f]{64}"
    ),
    updater_path="/usr/local/share/parishkit-sync/parishkit-sync-update",
    installer="parishkit-sync-install",
    floor=lambda: FIRST_FLOOR,
    floor_home="SYNC in tools/ci/release_record.py",
    unpublished=tuple,
    prerequisites=lambda: None,
    fingerprint=False,
    first=True,
)
PRODUCTS = {product.name: product for product in (STEWARDSHIP, SYNC)}
# The record's fields, in its order: Stewardship's, for its own tests.
FIELDS = STEWARDSHIP.fields
# What ``--previous`` is for a product's first release, and its floor then.
NO_RELEASE, FIRST_FLOOR = "none", "0.0.0"


class Refused(Exception):
    """The record cannot be written or used: the message says why."""


def version_of(tag, product=STEWARDSHIP, *, earlier=False):
    """The dotted version of a release tag of product: one that new releases
    get, or, for an earlier release, any that it has had."""
    for prefix in product.prefixes if earlier else product.prefixes[:1]:
        version = tag.removeprefix(prefix)
        if version != tag and VERSION.fullmatch(version):
            return version
    raise Refused(f"{tag!r} is not a {product.title} release tag")


def previous_version(args):
    """The dotted version of the release before this one. For a product's
    first, that is its floor, which no release has. A floor is raised only to
    a release that is published, so from then on there is one before.
    """
    product = args.product
    if product.first and args.previous == NO_RELEASE:
        if product.floor() != FIRST_FLOOR:
            raise Refused(
                f"--previous {NO_RELEASE}: the floor is {product.floor()} "
                f"({product.floor_home}), so a release came before this one"
            )
        return FIRST_FLOOR
    return version_of(args.previous, product, earlier=True)


def parts(version):
    """A dotted version's (major, minor, patch), to compare."""
    return tuple(int(part) for part in version.split("."))


def strict_json(data, what):
    """JSON from bytes, refusing what a lenient reader would let by: bytes
    that are not UTF-8, a key given twice, NaN or Infinity."""

    def pairs(items):
        keys = [key for key, _ in items]
        if len(set(keys)) != len(keys):
            raise ValueError("a key is given twice")
        return dict(items)

    def constant(name):
        raise ValueError(f"{name} is not a number")

    try:
        return json.loads(
            data.decode("utf-8"), object_pairs_hook=pairs, parse_constant=constant
        )
    except ValueError as error:
        raise Refused(f"{what} is not strict JSON: {error}") from None


def service_images(path, product=STEWARDSHIP):
    """The service images the image pins, by the record's field names, from
    the JSON it printed; each must be by digest."""
    answer = strict_json(Path(path).read_bytes(), str(path))
    services = product.services
    if not isinstance(answer, dict) or sorted(answer) != sorted(services):
        raise Refused(f"{path} does not name exactly {', '.join(services)}")
    for service, image in answer.items():
        if not (isinstance(image, str) and product.pinned.fullmatch(image)):
            raise Refused(f"the image pins {service} as {image!r}, not by digest")
    return {services[service]: image for service, image in answer.items()}


def problem(record, version, product=STEWARDSHIP):
    """What is wrong with a release record for version, or None."""
    if not isinstance(record, dict):
        return "it is not a JSON object"
    if sorted(record) != sorted(product.fields):
        found = ", ".join(sorted(record)) or "none"
        return f"its fields are {found}, not {', '.join(product.fields)}"
    if record["product"] != product.name:
        return f"it is for the product {record['product']!r}, not {product.name}"
    if record["version"] != version:
        return f"it is for version {record['version']!r}, not {version}"
    if not product.owns(record[product.image_field]):
        return f"{product.image_field} is not {product.repository} by its digest"
    for field in product.services.values():
        image = record[field]
        if not (isinstance(image, str) and product.pinned.fullmatch(image)):
            return f"{field} is not an image by its digest"
    upgrade = record["upgrade"]
    if not isinstance(upgrade, dict) or sorted(upgrade) != sorted(UPGRADE):
        return f"upgrade does not hold exactly {', '.join(UPGRADE)}"
    oldest = upgrade["min_from_version"]
    if not (isinstance(oldest, str) and VERSION.fullmatch(oldest)):
        return "upgrade.min_from_version is not a version"
    if parts(oldest) >= parts(version):
        return f"upgrade.min_from_version, {oldest}, is not older than {version}"
    reason = prerequisites_problem(upgrade["manual_prerequisites"])
    if reason:
        return f"upgrade.manual_prerequisites {reason}"
    return updater_problem(record["updater"], version, product)


def updater_problem(updater, version, product=STEWARDSHIP):
    """What is wrong with a record's ``updater`` for version, or None: the
    zipapp at the product's path, of this release, accepting UPDATER_HANDOFFS, by
    a sha256."""
    if not isinstance(updater, dict) or sorted(updater) != sorted(UPDATER):
        return f"updater does not hold exactly {', '.join(UPDATER)}"
    if not (isinstance(updater["sha256"], str) and SHA256.fullmatch(updater["sha256"])):
        return "updater.sha256 is not a sha256"
    wanted = {
        "path": product.updater_path,
        "release": product.tag(version),
        "handoffs": list(UPDATER_HANDOFFS),
    }
    for field, value in wanted.items():
        # As JSON, so that true is not taken for 1.
        if json.dumps(updater[field]) != json.dumps(value):
            return f"updater.{field} is not {json.dumps(value)}"
    return None


def prerequisites_problem(items):
    """What is wrong with a list of manual prerequisites, or None.

    The form the spec decided ("The release record"; HT-R-037, HT-R-038):
    each an object with an id, unique in the list; the guide section to
    follow, in a file under docs/ that exists; its kind, KINDS; secret,
    true or false; and its phase, PHASES. A typo in any of them would be
    signed into a record that can never be corrected. Its validation, and
    a during one's step and time limit, are the updater's to read and check
    (their names are its slice's).
    """
    if not isinstance(items, list):
        return "is not a list"
    ids = []
    for item in items:
        if not isinstance(item, dict) or not all(
            isinstance(item.get(key), str) and item[key].strip()
            for key in ("id", "guide")
        ):
            return "has an entry without an id and a guide"
        reason = entry_problem(item)
        if reason:
            return f"has an entry, {item['id']}, {reason}"
        ids.append(item["id"])
    if len(set(ids)) != len(ids):
        return "names an id twice"
    try:
        # A TOML date or time, say, has no JSON form.
        json.dumps(items, allow_nan=False)
    except (TypeError, ValueError):
        return "holds a value that JSON cannot carry"
    return None


def entry_problem(item):
    """What is wrong with one manual prerequisite that has an id and a
    guide (prerequisites_problem()), or None."""
    if item.get("kind") not in KINDS:
        return f"whose kind is not one of {', '.join(KINDS)}"
    if not isinstance(item.get("secret"), bool):
        return "whose secret is not true or false"
    if item.get("phase") not in PHASES:
        return f"whose phase is not one of {', '.join(PHASES)}"
    # A file of this repository's documentation, such as
    # docs/guides/x.md#section (release.sh copies docs/ to check it).
    path = item["guide"].partition("#")[0]
    if not (
        Path(path).parts[:1] == ("docs",)
        and ".." not in Path(path).parts
        and (ROOT / path).is_file()
    ):
        return f"whose guide names no file under docs/ ({path or 'none'})"
    return None


def prerequisites(path=None):
    """Each major version's manual prerequisites, from PREREQUISITES: a
    dict from the major version (an int) to its list."""
    path = Path(path or PREREQUISITES)
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as error:
        raise Refused(f"{path} cannot be read: {error}") from None
    majors = data.get("major", {})
    if set(data) - {"major"} or not isinstance(majors, dict):
        raise Refused(f"{path} must hold only [major.N] tables")
    found = {}
    for key, table in majors.items():
        if not re.fullmatch(r"[1-9]\d*", key):
            raise Refused(f"{path}: [major.{key}] does not name a major version")
        if not isinstance(table, dict) or list(table) != ["manual_prerequisites"]:
            raise Refused(f"{path}: [major.{key}] must hold manual_prerequisites alone")
        reason = prerequisites_problem(table["manual_prerequisites"])
        if reason:
            raise Refused(f"{path}: major {key}'s manual_prerequisites {reason}")
        found[int(key)] = table["manual_prerequisites"]
    return found


def upgrade(version, previous, product=STEWARDSHIP):
    """The record's upgrade field for version, whose previous release is
    previous (both dotted): the floor, and any manual prerequisites.

    The module docstring gives the rules; a release that breaks one is
    refused, naming the file to change.
    """
    floor, home = product.floor(), product.floor_home
    if not (isinstance(floor, str) and VERSION.fullmatch(floor)):
        raise Refused(f"the floor, {floor!r} ({home}), is not a version")
    if product.tag(floor) in product.unpublished():
        raise Refused(
            f"the floor, {floor} ({home}), was never published: no host runs it"
        )
    if parts(previous) >= parts(version):
        raise Refused(f"{previous} is not older than {version}")
    if parts(floor) > parts(previous):
        raise Refused(
            f"the floor, {floor} ({home}), is newer than {previous}, the "
            f"release before {version}: it must be a release no newer than that"
        )
    lowest, major = parts(floor)[0], parts(version)[0]
    where = product.prerequisites()
    table = {} if where is None else prerequisites(where)
    # Every major version above the floor's was released with its table
    # (each one's first release needed it), so a missing one is a mistake.
    missing = [m for m in range(lowest + 1, major + 1) if m not in table]
    if missing and where is None:
        raise Refused(
            f"{version} is of major version {major}, above the floor's ({floor}), "
            f"and {product.title} has no file of manual prerequisites yet: make one, "
            f"as {PREREQUISITES.name} is, and name it in PRODUCTS"
        )
    if missing:
        if where.is_relative_to(ROOT):
            where = where.relative_to(ROOT)
        tables = ", ".join(f"[major.{m}]" for m in missing)
        raise Refused(
            f"{version} is of major version {major}, above the floor's "
            f"({floor}), and {where} has no {tables} table: add one naming "
            "each major version's manual prerequisites, or with "
            "manual_prerequisites = [] to say it has none"
        )
    starts = major > parts(previous)[0]
    # The major versions whose prerequisites a host on the floor's release
    # would pass over by installing this one: every one above the floor's
    # and below this one's, and this one's own unless this release starts
    # it (its record then carries them, and the updater waits for them).
    passed = [m for m in range(lowest + 1, major if starts else major + 1) if table[m]]
    if passed:
        names = " and ".join(str(m) for m in passed)
        raise Refused(
            f"{version} would install over {floor}, of major version {lowest}, "
            f"without the manual prerequisites of major version {names}: raise "
            f"the floor ({home}) to the first published {passed[-1]}.x release"
        )
    # A new major version's table exists (missing, above, refused it).
    return {
        "min_from_version": floor,
        "manual_prerequisites": table[major] if starts else [],
    }


def check_fingerprint(data, version):
    """Refuse bytes that aren't the schema fingerprint of this release."""
    try:
        found = schema_fingerprint.parse(data.decode("utf-8"))
    except ValueError as error:
        raise Refused(f"{FINGERPRINT} cannot be used: {error}") from None
    if (found["product"], found["release"]) != (PRODUCT, version):
        raise Refused(f"{FINGERPRINT} is not {PRODUCT} {version}'s")
    # Two readings that found nothing would compare equal.
    if not (found["objects"].get("migrations") and found["objects"].get("relations")):
        raise Refused(f"{FINGERPRINT} lists no migrations or no tables")


def installer_name(version, product=STEWARDSHIP):
    """The installer's name as an asset of the release of this version."""
    return f"{product.installer}-{version}.pyz"


def check_installer(data, version, product=STEWARDSHIP):
    """Refuse bytes that aren't this release's installer: a zipapp that the
    build tool (src/parishkit/hosttools/build.py) stamped with its name and
    version, as it installs only the release it is stamped with."""
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            main = archive.read("__main__.py").decode("ascii")
    except (zipfile.BadZipFile, KeyError, ValueError) as error:
        raise Refused(f"the installer is not a zipapp: {error}") from None
    name = product.installer
    if f"    run({name!r}, " not in main or f", {version!r},\n" not in main:
        raise Refused(f"the installer is not {name} of {version}")


def script_name(version, product=STEWARDSHIP):
    """The one-command script's name as an asset of the release (#3215)."""
    return f"{product.installer}-{version}.sh"


def check_script(data, version, installer, product=STEWARDSHIP):
    """Refuse bytes that aren't the one-command script of this release and of
    ``installer``, its installer's bytes (host-tooling spec, HT-R-008): once
    published, a script with another sha256 could only ever refuse."""
    text = data.decode("ascii", "replace")
    wanted = {
        "release": version,
        "installer": installer_name(version, product),
        "installer_sha256": hashlib.sha256(installer).hexdigest(),
    }
    for name, value in wanted.items():
        found = re.findall(rf"^ *{name}=(.*)$", text, re.MULTILINE)
        if found != [f"'{value}'"]:
            raise Refused(f"the one-command script's {name} is not {value}")
    if re.search(r"@[A-Z0-9_]+@", text) or not text.endswith(SCRIPT_END):
        raise Refused("the one-command script is not whole")


def write(args):
    """Write the record, the fingerprint, the installer, the one-command
    script and SHA256SUMS, each new."""
    product = args.product
    version = version_of(args.tag, product)
    previous = previous_version(args)
    if not product.owns(args.image):
        raise Refused(f"{args.image!r} is not {product.repository} by its digest")
    record = {
        "product": product.name,
        "version": version,
        product.image_field: args.image,
        **service_images(args.services, product),
        "upgrade": upgrade(version, previous, product),
        "updater": {
            "path": product.updater_path,
            "sha256": args.updater_sha256,
            "release": args.tag,
            "handoffs": list(UPDATER_HANDOFFS),
        },
    }
    reason = problem(record, version, product)
    if reason:
        raise Refused(f"the record for {args.tag} would be wrong: {reason}")
    files = {NAME: (json.dumps(record, indent=2) + "\n").encode()}
    if product.fingerprint:
        files[FINGERPRINT] = read(args.fingerprint, FINGERPRINT_LIMIT)
        check_fingerprint(files[FINGERPRINT], version)
    installer = read(args.installer, INSTALLER_LIMIT)
    check_installer(installer, version, product)
    script = read(args.script)
    check_script(script, version, installer, product)
    files[installer_name(version, product)] = installer
    files[script_name(version, product)] = script
    files[SUMS] = "".join(
        f"{hashlib.sha256(content).hexdigest()}  {name}\n"
        for name, content in files.items()
    ).encode()
    for name, content in files.items():
        # "x": a record already there is never replaced (HT-R-007).
        with open(Path(args.out) / name, "xb") as stream:
            stream.write(content)
    # The record just written must pass what a downloader checks.
    written = argparse.Namespace(
        product=product,
        dir=args.out,
        tag=args.tag,
        image=args.image,
        services=args.services,
        updater_sha256=args.updater_sha256,
    )
    return check(written)


def read(path, limit=LIMIT):
    """A release asset's bytes, refusing one larger than limit."""
    with open(path, "rb") as stream:
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise Refused(f"{path} is larger than {limit} bytes")
    return data


def check(args):
    """Check a release's SHA256SUMS and the files it names as a downloader
    does; return the application image."""
    product = args.product
    version = version_of(args.tag, product)
    folder = Path(args.dir)
    lines = read(folder / SUMS).decode("ascii", "replace").splitlines()
    named = [SUMS_LINE.fullmatch(line) for line in lines]
    installer, script = (
        installer_name(version, product),
        script_name(version, product),
    )
    limits = {NAME: LIMIT, installer: INSTALLER_LIMIT, script: LIMIT}
    wanted = [NAME, installer, script]
    if product.fingerprint:
        limits[FINGERPRINT] = FINGERPRINT_LIMIT
        wanted.insert(1, FINGERPRINT)
    if [line and line.group(2) for line in named] != wanted:
        raise Refused(
            f"{SUMS} does not name exactly {', '.join(wanted[:-1])} and "
            f"{script}, each as 'SHA256  NAME'"
        )
    data = {name: read(folder / name, limits[name]) for name in wanted}
    for line, content in zip(named, data.values(), strict=True):
        if hashlib.sha256(content).hexdigest() != line.group(1):
            raise Refused(f"{line.group(2)}'s sha256 is not the one {SUMS} names")
    record = strict_json(data[NAME], NAME)
    reason = problem(record, version, product)
    if reason:
        raise Refused(f"{NAME} of {args.tag} cannot be used: {reason}")
    if product.fingerprint:
        check_fingerprint(data[FINGERPRINT], version)
    check_installer(data[installer], version, product)
    check_script(data[script], version, data[installer], product)
    image = record[product.image_field]
    if args.image is not None and image != args.image:
        raise Refused(f"{NAME} names {image}, not the pushed {args.image}")
    if args.services is not None:
        for field, pinned in service_images(args.services, product).items():
            if record[field] != pinned:
                raise Refused(
                    f"{NAME}'s {field} is {record[field]}, but the image pins {pinned}"
                )
    found = record["updater"]["sha256"]
    if args.updater_sha256 is not None and found != args.updater_sha256:
        raise Refused(
            f"{NAME}'s updater.sha256 is {found}, but the pushed image's updater "
            f"is {args.updater_sha256!r}"
        )
    return image


def floor(args):
    """Check the upgrade field the record will hold; return the floor's
    release tag."""
    product = args.product
    version = version_of(args.tag, product)
    found = upgrade(version, previous_version(args), product)
    print(
        f"{args.tag} installs over {found['min_from_version']} or later; "
        f"manual prerequisites: {json.dumps(found['manual_prerequisites'])}",
        file=sys.stderr,
    )
    return product.tag(found["min_from_version"])


def main(argv=None):
    """Run one subcommand; the module docstring describes each."""
    argv = sys.argv[1:] if argv is None else list(argv)
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    product = STEWARDSHIP
    if argv[:1] == ["--product"]:
        # Read apart from the rest, so that no command's arguments change.
        name = "".join(argv[1:2])
        if name not in PRODUCTS:
            parser.error(f"--product: {name!r} is none of {', '.join(PRODUCTS)}")
        product, argv = PRODUCTS[name], argv[2:]
    sub = parser.add_subparsers(dest="command", required=True)
    lowest = sub.add_parser("floor")
    lowest.add_argument("--tag", required=True)
    lowest.add_argument("--previous", required=True)
    make = sub.add_parser("write")
    make.add_argument("--tag", required=True)
    make.add_argument("--image", required=True)
    make.add_argument("--services", required=True)
    make.add_argument("--updater-sha256", required=True)
    make.add_argument("--previous", required=True)
    if product.fingerprint:
        make.add_argument("--fingerprint", required=True)
    make.add_argument("--installer", required=True)
    make.add_argument("--script", required=True)
    make.add_argument("--out", required=True)
    look = sub.add_parser("check")
    look.add_argument("--dir", required=True)
    look.add_argument("--tag", required=True)
    look.add_argument("--image")
    look.add_argument("--services")
    look.add_argument("--updater-sha256")
    args = parser.parse_args(argv)
    args.product = product
    run = {"floor": floor, "write": write, "check": check}[args.command]
    try:
        answer = run(args)
    except (Refused, OSError) as error:
        print(f"::error::{error}")
        return 1
    print(answer)
    return 0


if __name__ == "__main__":
    sys.exit(main())
