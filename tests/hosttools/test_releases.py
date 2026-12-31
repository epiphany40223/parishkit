"""Which release to install, and what its record says (tier L, #3526).

GitHub's list of releases read strictly; a product's own published
releases newer than the running one, newest first (HT-R-015, HT-R-016,
P-5); a verified ``release.json`` read, the fields every updater reads
(HT-R-048) held to their form and the rest read when they can be, its
unknown fields noted; and whether it installs over the running release
(the floor, P-16). Each with a product that is not a real one, so
nothing passes only on one product's names. Nothing here starts a
program.
"""

import hashlib
import json
import re
from datetime import UTC, datetime

import pytest

from parishkit.hosttools import cosign, releases
from parishkit.hosttools.releases import Listed

IMAGE = "ghcr.io/epiphany40223/parishkit/example@sha256:" + "a" * 64
POSTGRES = "postgres:17.2@sha256:" + "b" * 64
VALKEY = "valkey/valkey:8@sha256:" + "d" * 64
WHEN = "2026-12-15T12:34:56Z"
AT = datetime(2026, 12, 15, 12, 34, 56, tzinfo=UTC)
PRODUCT = releases.Product(
    name="example",
    signer=cosign.Signer(
        workflow="https://github.com/epiphany40223/parishkit/.github/workflows/release.yml",
        tag="example-v",
        release=re.compile(r"example-v" + releases.VERSION.pattern),
        image=re.compile(
            r"ghcr\.io/epiphany40223/parishkit/example@sha256:[0-9a-f]{64}"
        ),
    ),
    image_field="example_image",
    paired=("postgres_image", "valkey_image"),
)


def page(*entries):
    """A page of GitHub's list, each entry (tag, draft, prerelease) with
    the publication time GitHub gives (none for a draft) and some of its
    other fields."""
    return json.dumps(
        [
            {
                "tag_name": tag,
                "draft": draft,
                "prerelease": prerelease,
                "published_at": None if draft else WHEN,
                "name": tag,
                "body": "notes",
                "assets": [{"name": "release.json"}],
            }
            for tag, draft, prerelease in entries
        ]
    ).encode()


def published(tag):
    """A published release on the list."""
    return Listed(tag, False, False, AT)


def fields(upgrade=None, **changes):
    """A good record of example 1.4.0, with ``changes`` (None removes a
    field); ``upgrade``, a dict, changes ``upgrade``'s fields (None
    removes one), and anything else replaces it."""
    if isinstance(upgrade, dict) or upgrade is None:
        upgrade = {
            "min_from_version": "1.2.0",
            "manual_prerequisites": [],
            **(upgrade or {}),
        }
        upgrade = {key: value for key, value in upgrade.items() if value is not None}
    found = {
        "product": "example",
        "version": "1.4.0",
        "example_image": IMAGE,
        "postgres_image": POSTGRES,
        "valkey_image": VALKEY,
        "upgrade": upgrade,
        **changes,
    }
    return {key: value for key, value in found.items() if value is not None}


def read(record, version="1.4.0"):
    """``releases.record`` of ``record`` (a dict, written as JSON)."""
    return releases.record(json.dumps(record).encode(), PRODUCT, version)


def refusal(record, version="1.4.0"):
    """What ``releases.record`` refuses ``record`` with."""
    with pytest.raises(releases.Refused) as raised:
        read(record, version)
    return str(raised.value)


def test_a_page_of_the_list_is_read_in_its_order():
    data = page(("example-v1.4.0", False, False), ("sync-v2.0.0", True, False))
    assert releases.listed(data) == [
        Listed("example-v1.4.0", False, False, AT),
        Listed("sync-v2.0.0", True, False, None),
    ]
    assert releases.listed(b"[]\n") == []


def entry(**changes):
    """One entry of a page, as JSON bytes in a list, with ``changes``."""
    found = {"tag_name": "x", "draft": False, "prerelease": False}
    return json.dumps([{**found, "published_at": WHEN, **changes}]).encode()


@pytest.mark.parametrize(
    ("data", "why"),
    [
        (b'{"message": "API rate limit exceeded"}', "it is not a list"),
        (b"[1]", "an entry is not an object"),
        (b'[{"draft": false, "prerelease": false}]', "an entry has no tag_name"),
        (entry(tag_name=1), "an entry has no tag_name"),
        (entry(draft=0), "x has no draft"),
        (b'[{"tag_name": "x", "draft": false}]', "x has no draft or prerelease"),
        (b'[{"tag_name": "x", "tag_name": "y"}]', "a field appears more than once"),
        (b"[", "it is not whole JSON"),
        (entry(published_at=None), "x has no publication time"),
        (entry(published_at="2026-12-15"), "x has no publication time"),
        (entry(published_at="2026-13-15T12:34:56Z"), "x has no publication time"),
        (entry(published_at="\u0662026-12-15T12:34:56Z"), "x has no publication"),
        (entry(published_at=1), "x has no publication time"),
        (entry(draft=True, published_at="soon"), "x has no publication time"),
        (
            entry(tag_name="\x1b[2J", published_at=None),
            "\\x1b[2J has no publication time",
        ),
    ],
)
def test_a_list_that_is_not_githubs_is_refused(data, why):
    with pytest.raises(releases.Refused) as raised:
        releases.listed(data)
    assert str(raised.value).startswith(
        f"GitHub's list of releases cannot be used: {why}"
    )


def test_only_the_products_published_releases_newer_than_the_running_one_count():
    entries = [
        published("example-v1.10.0"),
        Listed("example-v1.11.0", True, False, None),  # a draft
        Listed("example-v1.9.0", False, True, AT),  # withdrawn (P-5)
        published("sync-v9.0.0"),  # another product's
        published("v1.12.0"),  # no product's prefix
        published("example-v1.12"),  # not a whole version
        published("example-v01.12.0"),  # a leading zero
        published("example-v1.12.0-rc1"),
        published("example-v\u0661.12.0"),  # a digit that is not ASCII
        published("example-v1.8.0"),
        published("example-v1.3.0"),  # the running one
        published("example-v1.2.0"),  # older (HT-R-016)
    ]
    assert releases.newer(entries, PRODUCT, "1.3.0") == [
        ("example-v1.10.0", "1.10.0"),
        ("example-v1.8.0", "1.8.0"),
    ]
    assert releases.newer(entries, PRODUCT, "1.10.0") == []


def test_versions_compare_as_numbers_not_text():
    entries = [published("example-v1.9.0"), published("example-v1.10.0")]
    assert [v for _, v in releases.newer(entries, PRODUCT, "1.2.0")] == [
        "1.10.0",
        "1.9.0",
    ]


@pytest.mark.parametrize("running", ["1.3", "1.3.0-dev", "\u0661.3.0", "01.3.0", None])
def test_a_running_version_that_is_not_one_is_refused_never_compared(running):
    found = read(fields())
    for check in (
        lambda: releases.newer([published("example-v1.4.0")], PRODUCT, running),
        lambda: releases.last_page([published("x")] * 100, PRODUCT, running),
        lambda: found.fits(running),
    ):
        with pytest.raises(releases.Refused) as raised:
            check()
        assert str(raised.value).endswith(", is not a version")
        assert str(raised.value).startswith("the running version, ")


def test_the_list_is_read_until_a_short_page_or_the_running_release():
    full = [published(f"sync-v1.{n}.0") for n in range(releases.PAGE_SIZE)]
    assert not releases.last_page(full, PRODUCT, "1.3.0")
    assert releases.last_page(full[:-1], PRODUCT, "1.3.0")
    reached = [*full[:-1], published("example-v1.3.0")]
    assert releases.last_page(reached, PRODUCT, "1.3.0")
    newer_only = [*full[:-1], published("example-v1.4.0")]
    assert not releases.last_page(newer_only, PRODUCT, "1.3.0")
    # An old release published again sits near the top: the page's last
    # release of the product decides, so it does not stop the read.
    again = [published("example-v1.1.0"), *full[:-2], published("example-v1.4.0")]
    assert not releases.last_page(again, PRODUCT, "1.3.0")


def test_the_lists_and_an_assets_addresses():
    assert releases.list_url(2) == (
        "https://api.github.com/repos/epiphany40223/parishkit/releases"
        "?per_page=100&page=2"
    )
    assert releases.asset_url("example-v1.4.0", "release.json") == (
        "https://github.com/epiphany40223/parishkit/releases/download/"
        "example-v1.4.0/release.json"
    )
    assert releases.page_url("example-v1.4.0") == (
        "https://github.com/epiphany40223/parishkit/releases/tag/example-v1.4.0"
    )


def test_the_products_prefix_and_image_are_its_signers():
    assert PRODUCT.tag == PRODUCT.signer.tag == "example-v"
    assert PRODUCT.image is PRODUCT.signer.image


def test_a_good_record_is_read():
    found = read(fields())
    data = json.dumps(fields()).encode()
    assert found == releases.Record(
        version="1.4.0",
        image=IMAGE,
        min_from="1.2.0",
        updater=None,
        paired={"postgres_image": POSTGRES, "valkey_image": VALKEY},
        prerequisites=(),
        schema_change=None,
        unread=(),
        unknown=(),
        # The record's own sha256, which a hand-off record names (#3584).
        sha256=hashlib.sha256(data).hexdigest(),
    )
    assert found.fits("1.2.0") is None and found.fits("1.3.5") is None


# The updater a record names (#3582): its path in the image, sha256, the
# record's own release and the hand-off numbers it accepts.
UPDATER = {
    "path": "/usr/share/example/update.pyz",
    "sha256": "c" * 64,
    "release": "example-v1.4.0",
    "handoffs": [1, 2],
}


def test_unknown_fields_are_noted_shown_and_ignored_and_known_ones_read():
    found = read(
        fields(
            # One a later release adds to it is noted and ignored too.
            updater=UPDATER | {"units": ["x.timer"], "\x1b[2Jz": 1},
            later={"anything": 1},
            **{"\x1b[2Jodd": 1},
            upgrade={"schema_change": False, "accepted_schema_differences": [], "z": 1},
        )
    )
    assert found.unknown == (
        *("\\x1b[2Jodd", "later", "upgrade.z"),
        *("updater.\\x1b[2Jz", "updater.units"),
    )
    assert found.updater == UPDATER
    assert (found.schema_change, found.unread) == (False, ())


# A difference of the database that a release accepts (HT-R-042, #3591).
DIFFERENCE = {
    "release": "example-v1.3.0",
    "kind": "indexes",
    "name": "by_hand",
    "expected": None,
    "live": "d" * 64,
    "issue": 7,
}


@pytest.mark.parametrize(
    ("value", "accepted"),
    [
        ([DIFFERENCE], (DIFFERENCE,)),
        ([DIFFERENCE | {"later": 1}], (DIFFERENCE | {"later": 1},)),
        ([], ()),
        (None, ()),
        # Any entry in another form, and none is accepted.
        ("all", None),
        ([DIFFERENCE, "x"], None),
        ([DIFFERENCE, {"release": "example-v1.3.0"}], None),
        ([DIFFERENCE | {"live": None}], None),
        ([DIFFERENCE | {"live": "short"}], None),
        ([DIFFERENCE | {"expected": 1}], None),
        ([DIFFERENCE | {"name": 1}], None),
        ([DIFFERENCE | {"issue": True}], None),
    ],
)
def test_accepted_differences_are_read_whole_or_not_at_all(value, accepted):
    found = read(fields(upgrade={"accepted_schema_differences": value}))
    unread = ("upgrade.accepted_schema_differences",) if accepted is None else ()
    assert (found.accepted, found.unread) == (accepted or (), unread)
    # Either way the release can be installed.
    assert found.unknown == () and found.fits("1.3.0") is None


@pytest.mark.parametrize("updater", [None, "absent"])
def test_a_record_from_before_the_updater_names_none(updater):
    # Records are never rewritten: those from before the first release
    # whose image carries the updater have no updater, which means no
    # newer one (the running updater carries on).
    found = read(fields() if updater == "absent" else fields() | {"updater": None})
    assert found.updater is None and found.unknown == ()


@pytest.mark.parametrize(
    ("record", "unread"),
    [
        # A later release that drops or reshapes a field no updater about
        # to hand over reads (HT-R-048) is still read up to the hand-over.
        (fields(valkey_image=None), ("valkey_image",)),
        (fields(valkey_image={"by": "digest"}), ("valkey_image",)),
        (fields(postgres_image="postgres:17.2"), ("postgres_image",)),
        (fields(upgrade={"schema_change": "maybe"}), ("upgrade.schema_change",)),
        (fields(upgrade={"schema_change": None}), ()),
    ],
)
def test_a_field_only_the_new_updater_reads_may_change_in_a_later_release(
    record, unread
):
    found = read(record)
    assert (found.unread, found.schema_change) == (unread, None)
    assert found.fits("1.3.0") is None
    assert found.paired == {
        field: value
        for field, value in (("postgres_image", POSTGRES), ("valkey_image", VALKEY))
        if field not in unread
    }


def test_a_prerequisite_in_a_later_form_still_waits_for_a_person():
    needed = [
        {"id": "users", "guide": "upgrade-guide#users"},
        {"id": "pg", "guide": {"page": "upgrade-guide", "section": "pg"}},
        "plain",
    ]
    found = read(fields(upgrade={"manual_prerequisites": needed}))
    assert found.prerequisites == (("users", "upgrade-guide#users"), None, None)
    assert found.unread == (
        "upgrade.manual_prerequisites[1]",
        "upgrade.manual_prerequisites[2]",
    )
    assert found.below_floor("1.3.0") is None
    assert (
        found.fits("1.3.0")
        == found.waiting()
        == (
            "it needs manual prerequisites, which a person supplies by following "
            "its guide, named in its release notes"
        )
    )


@pytest.mark.parametrize(
    ("record", "why"),
    [
        ([], "it is not a JSON object"),
        (fields(product=None), "it has no product"),
        (fields(example_image=None, upgrade=[]), "it has no example_image"),
        (fields(upgrade=None) | {"upgrade": None}, "upgrade is not an object"),
        (fields(product="sync"), "it is for the product sync, not example"),
        (fields(version="1.4.1"), "it is for version 1.4.1, not 1.4.0"),
        (
            fields(example_image="ghcr.io/epiphany40223/parishkit/example:1.4.0"),
            "example_image is not example's image by its digest",
        ),
        (
            fields(example_image="ghcr.io/someone/example@sha256:" + "a" * 64),
            "example_image is not example's image by its digest",
        ),
        (
            fields(updater="/x"),
            "updater does not have path, sha256, release, handoffs",
        ),
        (
            fields(updater={"path": "/x.pyz", "sha256": "c" * 64}),
            "updater does not have path, sha256, release, handoffs",
        ),
        (fields(updater=UPDATER | {"path": ""}), "updater.path is not a plain path"),
        (
            fields(updater=UPDATER | {"path": "/x\x1b.pyz"}),
            "updater.path is not a plain path",
        ),
        (fields(updater=UPDATER | {"path": 7}), "updater.path is not a plain path"),
        (
            fields(updater=UPDATER | {"sha256": "C" * 64}),
            "updater.sha256 is not a sha256",
        ),
        # Another release's updater, though the image carries its own.
        (
            fields(updater=UPDATER | {"release": "example-v1.3.0"}),
            "updater.release is not example-v1.4.0",
        ),
        (
            fields(updater=UPDATER | {"release": "1.4.0"}),
            "updater.release is not example-v1.4.0",
        ),
        *(
            (
                fields(updater=UPDATER | {"handoffs": numbers}),
                "updater.handoffs is not a list of hand-off numbers",
            )
            for numbers in ([], [0], [True], ["1"], [1.0], 1, None)
        ),
        (fields(upgrade=[]), "upgrade is not an object"),
        (
            {**fields(), "upgrade": {}},
            "upgrade has no min_from_version, manual_prerequisites",
        ),
        (
            fields(upgrade={"min_from_version": "1.4.0"}),
            "upgrade.min_from_version, 1.4.0, is not older than 1.4.0",
        ),
        (
            fields(upgrade={"min_from_version": "1.2"}),
            "upgrade.min_from_version is not a version",
        ),
        (
            fields(upgrade={"manual_prerequisites": {"id": "x"}}),
            "upgrade.manual_prerequisites is not a list",
        ),
    ],
)
def test_a_wrong_field_every_updater_reads_is_refused_naming_it(record, why):
    assert refusal(record) == f"release.json of example-v1.4.0 cannot be used: {why}"


def test_a_record_that_is_not_json_is_refused():
    with pytest.raises(releases.Refused, match="it is not whole JSON"):
        releases.record(b"{", PRODUCT, "1.4.0")


def test_a_release_above_the_running_ones_floor_does_not_fit():
    found = read(fields(upgrade={"min_from_version": "1.3.0"}))
    said = "it installs only over 1.3.0 or later, and 1.2.9 runs"
    assert found.fits("1.2.9") == found.below_floor("1.2.9") == said
    assert found.fits("1.3.0") is None and found.waiting() is None


def test_a_release_with_manual_prerequisites_waits_for_a_person():
    # Each guide names a section of a guide under the repository's docs;
    # made-up names here, which Sync's check of the docs its tests read
    # (tests/sync/test_ci_scope.py) would otherwise take for real ones.
    needed = [
        {"id": "users", "guide": "upgrade-guide#users", "kind": "action"},
        {"id": "pg", "guide": "upgrade-guide#pg", "kind": "input"},
    ]
    found = read(fields(upgrade={"manual_prerequisites": needed}))
    assert found.unread == ()
    assert found.below_floor("1.3.0") is None
    assert (
        found.fits("1.3.0")
        == found.waiting()
        == (
            "it needs manual prerequisites, which a person supplies by following "
            "its guide: users (upgrade-guide#users); pg (upgrade-guide#pg)"
        )
    )


@pytest.mark.parametrize(
    ("tag", "parts"),
    [
        ("stewardship-v1.60.0", (1, 60, 0)),
        ("example-v10.0.12", (10, 0, 12)),
        ("example-v0.0.0", (0, 0, 0)),
        ("example-v01.2.3", None),
        ("example-v1.2.3.4", None),
        ("example-v1.2", None),
        ("example-latest", None),
        ("another image (x)", None),
        ("", None),
        (None, None),
    ],
)
def test_a_tag_compares_by_the_version_it_ends_in(tag, parts):
    # #3577: the engine compares the releases state.json and the changing
    # record name by tag alone.
    assert releases.tag_parts(tag) == parts
