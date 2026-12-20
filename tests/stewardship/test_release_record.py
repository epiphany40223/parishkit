"""Stewardship's release record (#3216; host-tooling spec, HT-R-007, "The
release record" and "Verification" step 3): tools/ci/release_record.py
writes release.json and SHA256SUMS, and refuses what a host must refuse.

release.yml's use of it, and the cosign checks around it, are in
test_release_image.py.
"""

import hashlib
import importlib.util
import json
from pathlib import Path

import pytest

from parishkit import schema_fingerprint
from parishkit.stewardship import runtime_topology
from parishkit.stewardship.deployment import DeploymentProfile

ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location(
    "ci_release_record", ROOT / "tools" / "ci" / "release_record.py"
)
tool = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(tool)

TAG = "stewardship-v1.51.0"
IMAGE = "ghcr.io/epiphany40223/parishkit/stewardship@sha256:" + "a" * 64
# The sha256 of the updater's zipapp taken out of the pushed image (#3582),
# and the record's updater field the writer makes of it.
UPDATER_SHA256 = "f" * 64
UPDATER = {
    "path": "/usr/local/share/parishkit-stewardship/host/parishkit-stewardship-update",
    "sha256": UPDATER_SHA256,
    "release": TAG,
    "handoffs": [1],
}
# What the pushed image prints when asked which service images it pins.
PINNED = {
    "postgres": runtime_topology.POSTGRES_IMAGE,
    "valkey": runtime_topology.VALKEY_IMAGE,
    "caddy": runtime_topology.CADDY_IMAGE,
}


def services(tmp_path, answer=None):
    """The image's answer, as a file."""
    path = tmp_path / "service-images.json"
    path.write_text(json.dumps(PINNED if answer is None else answer))
    return str(path)


def fingerprint(tmp_path, *, objects=None, **header):
    """A schema fingerprint of this release (or not), as a file."""
    if objects is None:
        objects = {"migrations": {"a.0001": "d" * 64}, "relations": {"t": "e" * 64}}
    header = {
        "product": "stewardship",
        "release": "1.51.0",
        "engine": "postgresql",
        "engine_version": "18.7",
    } | header
    path = tmp_path / "made.json"
    document = schema_fingerprint.build(objects=objects, **header)
    path.write_text(schema_fingerprint.render(document))
    return str(path)


def write(
    tmp_path,
    *extra,
    previous="stewardship-v1.50.0",
    answer=None,
    made=None,
    updater=UPDATER_SHA256,
):
    """Run write into tmp_path/out; return its exit status."""
    out = tmp_path / "out"
    out.mkdir(exist_ok=True)
    return tool.main(
        [
            "write",
            "--tag",
            TAG,
            "--image",
            IMAGE,
            "--services",
            services(tmp_path, answer),
            "--updater-sha256",
            updater,
            "--previous",
            previous,
            "--fingerprint",
            made or fingerprint(tmp_path),
            "--out",
            str(out),
            *extra,
        ]
    )


def check(tmp_path, *extra, tag=TAG):
    """Run check on tmp_path/out; return its exit status."""
    return tool.main(["check", "--dir", str(tmp_path / "out"), "--tag", tag, *extra])


def reseal(out, record):
    """Replace release.json with record (or its bytes) and SHA256SUMS to match
    it, as a record forged with a matching checksum would be."""
    data = record if isinstance(record, bytes) else json.dumps(record).encode()
    (out / "release.json").write_bytes(data)
    reseal_sums(out)


def reseal_sums(out):
    """SHA256SUMS of the two files that are there now."""
    (out / "SHA256SUMS").write_text(
        "".join(
            f"{hashlib.sha256((out / name).read_bytes()).hexdigest()}  {name}\n"
            for name in ("release.json", "schema-fingerprint.json")
        )
    )


def test_the_record_names_the_release_its_images_and_its_predecessor(tmp_path, capsys):
    """Only fields whose values exist today; each image by digest; the
    updater the image carries (#3582); the checksum file in sha256sum's own
    form, so `sha256sum --check` reads it."""
    assert write(tmp_path) == 0
    assert capsys.readouterr().out == f"{IMAGE}\n"
    out = tmp_path / "out"
    data = (out / "release.json").read_bytes()
    assert json.loads(data) == {
        "product": "stewardship",
        "version": "1.51.0",
        "stewardship_image": IMAGE,
        "postgres_image": runtime_topology.POSTGRES_IMAGE,
        "valkey_image": runtime_topology.VALKEY_IMAGE,
        "caddy_image": runtime_topology.CADDY_IMAGE,
        "upgrade": {"min_from_version": "1.50.0", "manual_prerequisites": []},
        "updater": UPDATER,
    }
    # The fingerprint is the very file it was given.
    made = (out / "schema-fingerprint.json").read_bytes()
    assert made == (tmp_path / "made.json").read_bytes()
    assert (out / "SHA256SUMS").read_text() == (
        f"{hashlib.sha256(data).hexdigest()}  release.json\n"
        f"{hashlib.sha256(made).hexdigest()}  schema-fingerprint.json\n"
    )
    assert len(list(out.iterdir())) == 3
    # What a host and the workflow's verification then check.
    pushed = ("--image", IMAGE, "--services", services(tmp_path))
    assert check(tmp_path, *pushed, "--updater-sha256", UPDATER_SHA256) == 0
    assert check(tmp_path) == 0
    assert capsys.readouterr().out == f"{IMAGE}\n{IMAGE}\n"


def test_a_release_up_to_1_23_counts_as_the_predecessor(tmp_path):
    """Those were tagged vX.Y.Z (tools/release_tags.py)."""
    assert write(tmp_path, previous="v1.23.0") == 0
    record = json.loads((tmp_path / "out" / "release.json").read_text())
    assert record["upgrade"]["min_from_version"] == "1.23.0"


def test_a_record_already_written_is_never_replaced(tmp_path, capsys):
    """HT-R-007: nothing is replaced, a re-run's record included."""
    assert write(tmp_path) == 0
    first = (tmp_path / "out" / "release.json").read_bytes()
    capsys.readouterr()
    assert write(tmp_path, previous="stewardship-v1.49.0") == 1
    assert "::error::" in capsys.readouterr().out
    assert (tmp_path / "out" / "release.json").read_bytes() == first


@pytest.mark.parametrize(
    ("previous", "answer", "image", "updater"),
    [
        # Not older than the release, or no release tag.
        ("stewardship-v1.51.0", None, IMAGE, UPDATER_SHA256),
        ("stewardship-v2.0.0", None, IMAGE, UPDATER_SHA256),
        ("sync-v1.0.0", None, IMAGE, UPDATER_SHA256),
        ("stewardship-v1.50.0\n", None, IMAGE, UPDATER_SHA256),
        # A service image by tag alone, or one missing.
        (
            "stewardship-v1.50.0",
            {**PINNED, "caddy": "caddy:2.11.9-alpine"},
            IMAGE,
            UPDATER_SHA256,
        ),
        (
            "stewardship-v1.50.0",
            {"postgres": PINNED["postgres"]},
            IMAGE,
            UPDATER_SHA256,
        ),
        # The application image by tag, or from another package.
        (
            "stewardship-v1.50.0",
            None,
            "ghcr.io/epiphany40223/parishkit/stewardship:1.51.0",
            UPDATER_SHA256,
        ),
        (
            "stewardship-v1.50.0",
            None,
            IMAGE.replace("/stewardship@", "/other@"),
            UPDATER_SHA256,
        ),
        # No sha256 of the updater (#3582): an output the image job never set.
        ("stewardship-v1.50.0", None, IMAGE, ""),
        ("stewardship-v1.50.0", None, IMAGE, "F" * 64),
    ],
)
def test_a_record_that_would_be_wrong_is_not_written(
    tmp_path, capsys, previous, answer, image, updater
):
    """The workflow fails before anything is attested or published."""
    out = tmp_path / "out"
    out.mkdir()
    status = tool.main(
        [
            "write",
            "--tag",
            TAG,
            "--image",
            image,
            "--services",
            services(tmp_path, answer),
            "--updater-sha256",
            updater,
            "--previous",
            previous,
            "--fingerprint",
            fingerprint(tmp_path),
            "--out",
            str(out),
        ]
    )
    assert status == 1
    assert capsys.readouterr().out.startswith("::error::")
    assert not list(out.iterdir())


@pytest.mark.parametrize(
    "change",
    [
        {"product": "sync"},
        {"version": "1.50.0"},
        {"stewardship_image": IMAGE.replace("a" * 64, "A" * 64)},
        {
            "stewardship_image": "ghcr.io/epiphany40223/parishkit-sync@sha256:"
            + "a" * 64
        },
        {"valkey_image": "valkey/valkey:9.2.2"},
        {"upgrade": {"min_from_version": "1.51.0", "manual_prerequisites": []}},
        {"upgrade": {"min_from_version": "1.50", "manual_prerequisites": []}},
        {"upgrade": {"min_from_version": "1.50.0"}},
        {"upgrade": {"min_from_version": "1.50.0", "manual_prerequisites": [{}]}},
        {"extra": True},
        # The updater (#3582): missing, another place, another release, other
        # hand-off numbers, no sha256, or a field more.
        {"updater": None},
        {"updater": {"path": tool.UPDATER_PATH, "sha256": UPDATER_SHA256}},
        {"updater": "updater:path=/x"},
        *(
            {"updater": updater}
            for updater in (
                *(UPDATER | {"path": path} for path in ("/x", tool.UPDATER_PATH + "/")),
                UPDATER | {"release": "stewardship-v1.50.0"},
                UPDATER | {"release": "1.51.0"},
                *(UPDATER | {"handoffs": n} for n in ([], [True], [1, 2], 1, ["1"])),
                UPDATER | {"sha256": "F" * 64},
                UPDATER | {"sha256": None},
                UPDATER | {"units": []},
            )
        ),
    ],
)
def test_a_downloader_refuses_a_record_that_is_not_this_release(
    tmp_path, capsys, change
):
    """Even with a checksum that matches, which only the attestation (cosign,
    before this check) proves is the workflow's."""
    assert write(tmp_path) == 0
    out = tmp_path / "out"
    record = json.loads((out / "release.json").read_text())
    reseal(out, {**record, **change})
    capsys.readouterr()
    assert check(tmp_path) == 1
    assert "::error::release.json of stewardship-v1.51.0 cannot be used" in (
        capsys.readouterr().out
    )


def test_a_downloader_refuses_a_record_for_another_tag(tmp_path, capsys):
    """The record's version must be the tag's: an older release's record,
    attested for that release, is no record of this one."""
    assert write(tmp_path) == 0
    capsys.readouterr()
    assert check(tmp_path, tag="stewardship-v1.52.0") == 1
    assert "not 1.52.0" in capsys.readouterr().out
    assert check(tmp_path, tag="sync-v1.51.0") == 1


@pytest.mark.parametrize(
    ("sums", "why"),
    [
        ("{digest}  release.json\n{digest}  other.json\n", "does not name"),
        ("{digest}  release.json\n", "does not name"),
        ("{other}  schema-fingerprint.json\n{digest}  release.json\n", "does not name"),
        ("{digest} release.json\n{other}  schema-fingerprint.json\n", "does not name"),
        ("", "does not name"),
        (
            "0" * 64 + "  release.json\n{other}  schema-fingerprint.json\n",
            "release.json's sha256 is not the one SHA256SUMS names",
        ),
        (
            "{digest}  release.json\n{digest}  schema-fingerprint.json\n",
            "schema-fingerprint.json's sha256 is not the one SHA256SUMS names",
        ),
    ],
)
def test_a_downloader_holds_the_files_to_their_checksums(tmp_path, capsys, sums, why):
    """SHA256SUMS names the two files alone, each by the sha256 of its bytes."""
    assert write(tmp_path) == 0
    out = tmp_path / "out"
    digest, other = (
        hashlib.sha256((out / name).read_bytes()).hexdigest()
        for name in ("release.json", "schema-fingerprint.json")
    )
    (out / "SHA256SUMS").write_text(sums.format(digest=digest, other=other))
    capsys.readouterr()
    assert check(tmp_path) == 1
    assert why in capsys.readouterr().out


@pytest.mark.parametrize(
    "text",
    [
        '{"product": "stewardship", "product": "stewardship"}',
        '{"version": NaN}',
        b"\xff\xfe",
        "[]",
    ],
)
def test_a_downloader_reads_the_record_strictly(tmp_path, capsys, text):
    """A key given twice, NaN, bytes that are not UTF-8, or no object."""
    assert write(tmp_path) == 0
    out = tmp_path / "out"
    reseal(out, text if isinstance(text, bytes) else text.encode())
    capsys.readouterr()
    assert check(tmp_path) == 1
    assert capsys.readouterr().out.startswith("::error::")


@pytest.mark.parametrize(
    ("header", "why"),
    [
        ({"release": "1.50.0"}, "is not stewardship 1.51.0's"),
        ({"product": "sync"}, "is not stewardship 1.51.0's"),
        # Two databases that could not be read at all would compare equal.
        ({"objects": {}}, "lists no migrations or no tables"),
        ({"objects": {"migrations": {"a.0001": "d" * 64}}}, "or no tables"),
        ({"objects": {"relations": {"t": "short"}}}, "cannot be used"),
    ],
)
def test_the_fingerprint_must_be_this_releases(tmp_path, capsys, header, why):
    """Refused before anything is written, and by a downloader as well."""
    wrong = fingerprint(tmp_path, **header)
    assert write(tmp_path, made=wrong) == 1
    assert why in capsys.readouterr().out
    out = tmp_path / "out"
    assert not list(out.iterdir())
    assert write(tmp_path) == 0
    wrong = fingerprint(tmp_path, **header)
    (out / "schema-fingerprint.json").write_bytes(Path(wrong).read_bytes())
    reseal_sums(out)
    capsys.readouterr()
    assert check(tmp_path) == 1
    assert why in capsys.readouterr().out


def test_a_record_too_large_is_not_read(tmp_path, capsys):
    """A host reads no further than LIMIT bytes."""
    assert write(tmp_path) == 0
    (tmp_path / "out" / "release.json").write_bytes(b" " * (tool.LIMIT + 1))
    capsys.readouterr()
    assert check(tmp_path) == 1
    assert "larger than" in capsys.readouterr().out


def test_the_workflow_holds_the_record_to_the_image_it_pushed(tmp_path, capsys):
    """release.yml's verification passes the pushed digest and the image's
    own answer: a record naming anything else is refused."""
    assert write(tmp_path) == 0
    other = IMAGE.replace("a" * 64, "b" * 64)
    capsys.readouterr()
    assert check(tmp_path, "--image", other) == 1
    assert f"not the pushed {other}" in capsys.readouterr().out
    moved = {**PINNED, "valkey": PINNED["valkey"].replace("9.2.2", "9.2.3")}
    assert check(tmp_path, "--services", services(tmp_path, moved)) == 1
    assert "but the image pins" in capsys.readouterr().out
    # And to the updater taken out of that image (#3582).
    assert check(tmp_path, "--updater-sha256", "e" * 64) == 1
    said = capsys.readouterr().out
    assert f"updater.sha256 is {UPDATER_SHA256}, but the pushed image's updater" in said


def test_the_record_rules_admit_what_the_runtime_admits():
    """The application image's package is the one the production renderer
    admits, and each service image the runtime pins has the form the record
    requires."""
    assert runtime_topology._image(IMAGE, DeploymentProfile.PRODUCTION) == IMAGE
    assert tool.APPLICATION.fullmatch(IMAGE)
    for image in PINNED.values():
        assert tool.BY_DIGEST.fullmatch(image), image
    assert sorted(tool.SERVICES) == sorted(PINNED)
