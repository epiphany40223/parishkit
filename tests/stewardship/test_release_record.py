"""Stewardship's release record (#3216; host-tooling spec, HT-R-007, "The
release record" and "Verification" step 3): tools/ci/release_record.py
writes release.json and SHA256SUMS, and refuses what a host must refuse.
The installer goes beside them (#3689), here as the build tool makes it, and
the one-command script (#3215), as its own command stamps it.
Its upgrade field holds the floor and a major version's manual
prerequisites (HT-R-015, P-16; #3517).

release.yml's use of it, and the cosign checks around it, are in
test_release_image.py.
"""

import functools
import hashlib
import importlib.util
import json
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

from parishkit import schema_fingerprint
from parishkit.stewardship import runtime_topology
from parishkit.stewardship import version as stewardship_version
from parishkit.stewardship.deployment import DeploymentProfile

ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location(
    "ci_release_record", ROOT / "tools" / "ci" / "release_record.py"
)
tool = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(tool)

TAG = "stewardship-v1.51.0"
# The installer's name in that release (#3689).
PYZ = "parishkit-stewardship-install-1.51.0.pyz"
SH = "parishkit-stewardship-install-1.51.0.sh"
# The committed floor, before the fixture below replaces it.
COMMITTED_FLOOR = tool.release_tags.UPGRADE_FLOOR
IMAGE = "ghcr.io/epiphany40223/parishkit/stewardship@sha256:" + "a" * 64
# A manual prerequisite of the form the spec decided (HT-R-037, HT-R-038).
GUIDE = "docs/guides/stewardship-deployment-runbook.md#upgrade"
ENTRY = {
    "id": "an-input",
    "guide": GUIDE,
    "kind": "input",
    "secret": False,
    "phase": "before",
}
# The same, in the prerequisites file's form.
ENTRY_TOML = (
    f'id = "an-input"\nguide = "{GUIDE}"\nkind = "input"\nsecret = false\n'
    'phase = "before"\n'
)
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


@pytest.fixture(autouse=True)
def floor(monkeypatch):
    """A floor below TAG's predecessor, so these tests hold whatever the
    committed floor is; a test that needs another sets its own."""
    monkeypatch.setattr(tool.release_tags, "UPGRADE_FLOOR", "1.50.0")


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


@functools.cache
def zipapp(name, version):
    """A host tool's bytes, built by the command that release.yml runs: only
    the host tools' own tests may import them."""
    with tempfile.TemporaryDirectory() as folder:
        out = Path(folder) / "built.pyz"
        subprocess.run(
            [sys.executable, "-B", "-m", "parishkit.stewardship.host.tools", name]
            + ["--release", version, "--out", str(out)],
            env={"PYTHONPATH": str(ROOT / "src"), "SOURCE_DATE_EPOCH": "315532800"},
            check=True,
            timeout=60,
        )
        return out.read_bytes()


def installer(tmp_path, version="1.51.0", name="parishkit-stewardship-install"):
    """A host tool as the build tool makes it, as a file."""
    path = tmp_path / "built.pyz"
    path.write_bytes(zipapp(name, version))
    return str(path)


@functools.cache
def stamped(content, version):
    """The one-command script's bytes for an installer's (#3215), made by the
    command that release.yml runs."""
    with tempfile.TemporaryDirectory() as folder:
        built, out = Path(folder) / "built.pyz", Path(folder) / "made.sh"
        built.write_bytes(content)
        subprocess.run(
            [sys.executable, "-B", "-m", "parishkit.stewardship.host.bootstrap"]
            + ["--release", version, "--installer", str(built), "--out", str(out)],
            env={"PYTHONPATH": str(ROOT / "src")},
            check=True,
            timeout=60,
        )
        return out.read_bytes()


def script(tmp_path, version="1.51.0", content=None):
    """The one-command script of a version and its installer, as a file."""
    content = content or zipapp("parishkit-stewardship-install", version)
    path = tmp_path / "made.sh"
    path.write_bytes(stamped(content, version))
    return str(path)


def write(
    tmp_path,
    *extra,
    previous="stewardship-v1.50.0",
    answer=None,
    made=None,
    built=None,
    sh=None,
    tag=TAG,
    updater=UPDATER_SHA256,
):
    """Run write into tmp_path/out; return its exit status."""
    out = tmp_path / "out"
    out.mkdir(exist_ok=True)
    return tool.main(
        [
            "write",
            "--tag",
            tag,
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
            "--installer",
            built or installer(tmp_path, tag.rpartition("v")[2]),
            "--script",
            sh or script(tmp_path, tag.rpartition("v")[2]),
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
    """SHA256SUMS of the four files that are there now."""
    (out / "SHA256SUMS").write_text(
        "".join(
            f"{hashlib.sha256((out / name).read_bytes()).hexdigest()}  {name}\n"
            for name in ("release.json", "schema-fingerprint.json", PYZ, SH)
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
    # The fingerprint, the installer and the script are the very files it was
    # given.
    made = (out / "schema-fingerprint.json").read_bytes()
    assert made == (tmp_path / "made.json").read_bytes()
    built = (out / PYZ).read_bytes()
    assert built == (tmp_path / "built.pyz").read_bytes()
    stamped = (out / SH).read_bytes()
    assert stamped == (tmp_path / "made.sh").read_bytes()
    assert (out / "SHA256SUMS").read_text() == (
        f"{hashlib.sha256(data).hexdigest()}  release.json\n"
        f"{hashlib.sha256(made).hexdigest()}  schema-fingerprint.json\n"
        f"{hashlib.sha256(built).hexdigest()}  {PYZ}\n"
        f"{hashlib.sha256(stamped).hexdigest()}  {SH}\n"
    )
    assert len(list(out.iterdir())) == 5
    # What a host and the workflow's verification then check.
    pushed = ("--image", IMAGE, "--services", services(tmp_path))
    assert check(tmp_path, *pushed, "--updater-sha256", UPDATER_SHA256) == 0
    assert check(tmp_path) == 0
    assert capsys.readouterr().out == f"{IMAGE}\n{IMAGE}\n"


def test_a_release_up_to_1_23_counts_as_the_predecessor(tmp_path, monkeypatch):
    """Those were tagged vX.Y.Z (tools/release_tags.py)."""
    monkeypatch.setattr(tool.release_tags, "UPGRADE_FLOOR", "1.23.0")
    assert write(tmp_path, previous="v1.23.0") == 0
    record = json.loads((tmp_path / "out" / "release.json").read_text())
    assert record["upgrade"]["min_from_version"] == "1.23.0"


def test_a_record_already_written_is_never_replaced(tmp_path, capsys):
    """HT-R-007: nothing is replaced, a re-run's record included."""
    assert write(tmp_path) == 0
    first = (tmp_path / "out" / "release.json").read_bytes()
    capsys.readouterr()
    assert write(tmp_path) == 1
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
            "--installer",
            installer(tmp_path),
            "--script",
            script(tmp_path),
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
        {"upgrade": {"min_from_version": "1.50.0", "manual_prerequisites": {}}},
        {
            "upgrade": {
                "min_from_version": "1.50.0",
                "manual_prerequisites": [{"id": "a", "guide": " "}],
            }
        },
        {
            "upgrade": {
                "min_from_version": "1.50.0",
                "manual_prerequisites": [ENTRY] * 2,
            }
        },
        {
            "upgrade": {
                "min_from_version": "1.50.0",
                "manual_prerequisites": [{**ENTRY, "kind": "imput"}],
            }
        },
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
    """An older release's files, attested for that release, are not this
    one's: the installer's name says so first (#3689), and the record's
    version must be the tag's too (the test above)."""
    assert write(tmp_path) == 0
    capsys.readouterr()
    assert check(tmp_path, tag="stewardship-v1.52.0") == 1
    assert "parishkit-stewardship-install-1.52.0.pyz and" in capsys.readouterr().out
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
            "0" * 64 + "  release.json\n{other}  schema-fingerprint.json\n{pyz}{sh}",
            "release.json's sha256 is not the one SHA256SUMS names",
        ),
        (
            "{digest}  release.json\n{digest}  schema-fingerprint.json\n{pyz}{sh}",
            "schema-fingerprint.json's sha256 is not the one SHA256SUMS names",
        ),
        # No installer, another release's, or other bytes (#3689).
        ("{digest}  release.json\n{other}  schema-fingerprint.json\n", "does not name"),
        (
            "{digest}  release.json\n{other}  schema-fingerprint.json\n"
            "{digest}  parishkit-stewardship-install-1.50.0.pyz\n",
            "does not name",
        ),
        (
            "{digest}  release.json\n{other}  schema-fingerprint.json\n"
            f"{{digest}}  {PYZ}\n{{sh}}",
            f"{PYZ}'s sha256 is not the one SHA256SUMS names",
        ),
        # No one-command script, or other bytes (#3215).
        (
            "{digest}  release.json\n{other}  schema-fingerprint.json\n{pyz}",
            "does not name",
        ),
        (
            "{digest}  release.json\n{other}  schema-fingerprint.json\n{pyz}"
            f"{{digest}}  {SH}\n",
            f"{SH}'s sha256 is not the one SHA256SUMS names",
        ),
    ],
)
def test_a_downloader_holds_the_files_to_their_checksums(tmp_path, capsys, sums, why):
    """SHA256SUMS names the four files alone, each by the sha256 of its
    bytes."""
    assert write(tmp_path) == 0
    out = tmp_path / "out"
    digest, other = (
        hashlib.sha256((out / name).read_bytes()).hexdigest()
        for name in ("release.json", "schema-fingerprint.json")
    )
    pyz, sh = (
        f"{hashlib.sha256((out / name).read_bytes()).hexdigest()}  {name}\n"
        for name in (PYZ, SH)
    )
    made = sums.format(digest=digest, other=other, pyz=pyz, sh=sh)
    (out / "SHA256SUMS").write_text(made)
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


def test_the_installer_must_be_this_releases(tmp_path, capsys):
    """It installs only the release it is stamped with, so another's, another
    tool or no zipapp is refused before anything is written, and by a
    downloader as well (#3689)."""
    broken = tmp_path / "broken"
    broken.write_bytes(b"#!/usr/bin/python3 -IS\n")
    updater = "parishkit-stewardship-update"
    for make, why in (
        (lambda: installer(tmp_path, "1.50.0"), "is not parishkit-stewardship-install"),
        (lambda: installer(tmp_path, name=updater), "of 1.51.0"),
        (lambda: str(broken), "the installer is not a zipapp"),
    ):
        assert write(tmp_path, built=make()) == 1
        assert why in capsys.readouterr().out
        assert not list((tmp_path / "out").iterdir())
    assert write(tmp_path) == 0
    out = tmp_path / "out"
    (out / PYZ).write_bytes(Path(installer(tmp_path, "1.50.0")).read_bytes())
    reseal_sums(out)
    capsys.readouterr()
    assert check(tmp_path) == 1
    assert "is not parishkit-stewardship-install of 1.51.0" in capsys.readouterr().out


def test_the_script_must_be_this_releases_and_this_installers(tmp_path, capsys):
    """It runs only the installer whose sha256 it is stamped with, so one of
    another release or installer, or cut short, would refuse on every server.
    It is refused before anything is written, and by a downloader (#3215)."""
    good = Path(script(tmp_path)).read_bytes()
    for name, content, why in (
        ("other", stamped(b"another installer", "1.51.0"), "installer_sha256 is not"),
        ("older", stamped(b"another installer", "1.50.0"), "release is not 1.51.0"),
        ("cut", good[:-3], "is not whole"),
        ("bare", good.replace(b"tool='parishkit", b"tool='@TOOL@"), "is not whole"),
        ("twice", good.replace(b"\n{ ", b"\nrelease='1.0.0'\n{ "), "release is not"),
    ):
        path = tmp_path / name
        path.write_bytes(content)
        assert write(tmp_path, sh=str(path)) == 1, name
        assert why in capsys.readouterr().out, name
        assert not list((tmp_path / "out").iterdir())
    assert write(tmp_path) == 0
    out = tmp_path / "out"
    (out / SH).write_bytes(stamped(b"another installer", "1.51.0"))
    reseal_sums(out)
    capsys.readouterr()
    assert check(tmp_path) == 1
    assert "installer_sha256 is not" in capsys.readouterr().out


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


# The floor and a major version's manual prerequisites (HT-R-015, P-16;
# #3517).


def prerequisites_file(tmp_path, monkeypatch, text):
    """Use text as the committed prerequisites file."""
    path = tmp_path / "prerequisites.toml"
    path.write_text(text)
    monkeypatch.setattr(tool, "PREREQUISITES", path)


def floor_of(tag, previous, capsys):
    """Run the floor subcommand; return its status and standard output."""
    capsys.readouterr()
    status = tool.main(["floor", "--tag", tag, "--previous", previous])
    return status, capsys.readouterr().out


def test_the_record_names_the_floor_not_the_previous_release(tmp_path, monkeypatch):
    """So that withdrawing a release never leaves a host without a way
    forward, and a host held back may skip the releases in between."""
    monkeypatch.setattr(tool.release_tags, "UPGRADE_FLOOR", "1.48.0")
    assert write(tmp_path) == 0
    record = json.loads((tmp_path / "out" / "release.json").read_text())
    assert record["upgrade"] == {
        "min_from_version": "1.48.0",
        "manual_prerequisites": [],
    }
    assert check(tmp_path) == 0


@pytest.mark.parametrize(
    ("tag", "previous", "refusal"),
    [
        # Above the floor, which may be the previous release itself.
        ("stewardship-v1.51.0", "stewardship-v1.50.0", None),
        ("stewardship-v1.52.3", "stewardship-v1.52.2", None),
        # At the floor or below it: the floor is newer than the previous
        # release, which the record would then never let a host leave.
        ("stewardship-v1.50.0", "stewardship-v1.49.0", "is newer than 1.49.0"),
        ("stewardship-v1.49.1", "stewardship-v1.49.0", "is newer than 1.49.0"),
        # The previous release is never the release itself or a later one.
        ("stewardship-v1.51.0", "stewardship-v1.51.0", "is not older than"),
    ],
)
def test_the_floor_is_never_newer_than_the_previous_release(
    tmp_path, capsys, tag, previous, refusal
):
    """check-tag asks this before anything is built; write asks it again."""
    status, out = floor_of(tag, previous, capsys)
    if refusal is None:
        assert (status, out) == (0, "stewardship-v1.50.0\n")
        return
    assert status == 1
    assert out.startswith("::error::")
    assert refusal in out
    if "newer" in refusal:
        assert "UPGRADE_FLOOR in tools/release_tags.py" in out


@pytest.mark.parametrize("floor", ["1.50", "stewardship-v1.50.0", None])
def test_a_floor_that_is_not_a_version_is_refused(capsys, monkeypatch, floor):
    """A dotted version, as min_from_version is."""
    monkeypatch.setattr(tool.release_tags, "UPGRADE_FLOOR", floor)
    status, out = floor_of(TAG, "stewardship-v1.50.0", capsys)
    assert status == 1
    assert "is not a version" in out


def test_a_floor_that_was_never_published_is_refused(capsys, monkeypatch):
    """No host runs a release whose run failed for good (#3339)."""
    monkeypatch.setattr(tool.release_tags, "UNPUBLISHED_TAGS", ("stewardship-v1.50.0",))
    status, out = floor_of(TAG, "stewardship-v1.50.0", capsys)
    assert status == 1
    assert "was never published" in out


def test_a_new_major_version_needs_its_entry(tmp_path, capsys, monkeypatch):
    """Without one the release stops, naming the file and the table; an
    empty list says, on purpose, that it has none."""
    prerequisites_file(tmp_path, monkeypatch, "[major]\n")
    status, out = floor_of("stewardship-v2.0.0", "stewardship-v1.60.0", capsys)
    assert status == 1
    assert "has no [major.2] table" in out
    assert "prerequisites.toml" in out
    assert "manual_prerequisites = [] to say it has none" in out
    prerequisites_file(tmp_path, monkeypatch, "[major.2]\nmanual_prerequisites = []\n")
    assert floor_of("stewardship-v2.0.0", "stewardship-v1.60.0", capsys)[0] == 0
    assert tool.upgrade("2.0.0", "1.60.0") == {
        "min_from_version": "1.50.0",
        "manual_prerequisites": [],
    }


def test_a_new_major_versions_entry_goes_into_the_record(tmp_path, monkeypatch):
    """And a downloader accepts it; the updater then waits for them (P-16).
    A release that follows a failed X.0.0 starts the major version too
    (docs/specs/intro/spec.md, "Carry over its manual prerequisites")."""
    prerequisites_file(
        tmp_path, monkeypatch, "[[major.2.manual_prerequisites]]\n" + ENTRY_TOML
    )
    for version in ("2.0.0", "2.0.1"):
        assert tool.upgrade(version, "1.60.0")["manual_prerequisites"] == [ENTRY]
    made = fingerprint(tmp_path, release="2.0.0")
    tag = "stewardship-v2.0.0"
    assert write(tmp_path, previous="stewardship-v1.60.0", made=made, tag=tag) == 0
    record = json.loads((tmp_path / "out" / "release.json").read_text())
    assert record["upgrade"] == {
        "min_from_version": "1.50.0",
        "manual_prerequisites": [ENTRY],
    }
    assert check(tmp_path, tag=tag) == 0


def test_a_later_release_never_lets_a_host_skip_them(tmp_path, capsys, monkeypatch):
    """Once a major version with prerequisites is out, its next release
    waits for the floor to reach that major version (P-16: later releases
    wait behind it); one with none needs no such step."""
    prerequisites_file(
        tmp_path, monkeypatch, "[[major.2.manual_prerequisites]]\n" + ENTRY_TOML
    )
    status, out = floor_of("stewardship-v2.1.0", "stewardship-v2.0.0", capsys)
    assert status == 1
    assert "without the manual prerequisites of major version 2:" in out
    assert "raise the floor" in out
    assert "to the first published 2.x release" in out
    monkeypatch.setattr(tool.release_tags, "UPGRADE_FLOOR", "2.0.0")
    assert tool.upgrade("2.1.0", "2.0.0") == {
        "min_from_version": "2.0.0",
        "manual_prerequisites": [],
    }
    monkeypatch.setattr(tool.release_tags, "UPGRADE_FLOOR", "1.50.0")
    prerequisites_file(tmp_path, monkeypatch, "[major.2]\nmanual_prerequisites = []\n")
    assert tool.upgrade("2.1.0", "2.0.0") == {
        "min_from_version": "1.50.0",
        "manual_prerequisites": [],
    }


@pytest.mark.parametrize(
    ("version", "previous"),
    [("3.0.0", "2.0.0"), ("3.1.0", "3.0.0"), ("4.0.0", "3.2.0")],
)
def test_a_later_major_version_never_lets_a_host_skip_an_earlier_ones(
    tmp_path, capsys, monkeypatch, version, previous
):
    """2.0.0 had prerequisites and nobody raised the floor before 3.0.0: a
    host on the floor's 1.x release would install 3.0.0 (or a later one)
    directly and never be asked for them (P-16). Once the floor reaches
    major version 2, 3.0.0 carries only its own."""
    prerequisites_file(
        tmp_path,
        monkeypatch,
        "[[major.2.manual_prerequisites]]\n"
        + ENTRY_TOML
        + "[major.3]\nmanual_prerequisites = []\n"
        + "[major.4]\nmanual_prerequisites = []\n",
    )
    status, out = floor_of(
        f"stewardship-v{version}", f"stewardship-v{previous}", capsys
    )
    assert status == 1
    assert "of major version 1, without the manual prerequisites of major" in out
    assert "major version 2:" in out
    assert "to the first published 2.x release" in out
    monkeypatch.setattr(tool.release_tags, "UPGRADE_FLOOR", "2.0.0")
    assert tool.upgrade(version, previous) == {
        "min_from_version": "2.0.0",
        "manual_prerequisites": [],
    }


def test_the_floor_is_raised_to_the_newest_major_version_passed_over(
    tmp_path, capsys, monkeypatch
):
    """When both 2 and 3 had prerequisites, 3.1.0 names both, and the floor
    must reach the first published 3.x release, which covers both."""
    prerequisites_file(
        tmp_path,
        monkeypatch,
        "[[major.2.manual_prerequisites]]\n"
        + ENTRY_TOML
        + "[[major.3.manual_prerequisites]]\n"
        + ENTRY_TOML,
    )
    status, out = floor_of("stewardship-v3.1.0", "stewardship-v3.0.0", capsys)
    assert status == 1
    assert "of major version 2 and 3: raise" in out
    assert "to the first published 3.x release" in out


def test_every_major_version_above_the_floors_needs_its_table(
    tmp_path, capsys, monkeypatch
):
    """Each was released with one, so a missing one was removed by mistake,
    and with it what a host on the floor's release would have to supply."""
    prerequisites_file(tmp_path, monkeypatch, "[major.3]\nmanual_prerequisites = []\n")
    status, out = floor_of("stewardship-v3.1.0", "stewardship-v3.0.0", capsys)
    assert status == 1
    assert "has no [major.2] table" in out


def test_a_minor_or_patch_release_carries_no_prerequisites(tmp_path, monkeypatch):
    """Even when its major version has an entry: they were asked when the
    floor was below that major version, by the release that started it."""
    prerequisites_file(
        tmp_path, monkeypatch, "[[major.1.manual_prerequisites]]\n" + ENTRY_TOML
    )
    for version in ("1.51.0", "1.50.1"):
        assert tool.upgrade(version, "1.50.0")["manual_prerequisites"] == []


@pytest.mark.parametrize(
    ("text", "why"),
    [
        ("[major\n", "cannot be read"),
        ("[other]\n", "only [major.N] tables"),
        ("major = 2\n", "only [major.N] tables"),
        ("[major.02]\nmanual_prerequisites = []\n", "does not name a major"),
        ("[major.two]\nmanual_prerequisites = []\n", "does not name a major"),
        ("[major.2]\n", "manual_prerequisites alone"),
        ("[major.2]\nmanual_prerequisites = []\nnote = 1\n", "alone"),
        ('[major.2]\nmanual_prerequisites = "none"\n', "is not a list"),
        ('[[major.2.manual_prerequisites]]\nid = "a"\n', "without an id and a"),
        ("[[major.2.manual_prerequisites]]\n" + ENTRY_TOML, None),
        (("[[major.2.manual_prerequisites]]\n" + ENTRY_TOML) * 2, "names an id twice"),
        (
            "[[major.2.manual_prerequisites]]\n" + ENTRY_TOML + "due = 2027-01-01\n",
            "JSON cannot carry",
        ),
        # The decided form's values (HT-R-037, HT-R-038): a typo would be
        # signed into a record that can never be corrected.
        (
            "[[major.2.manual_prerequisites]]\n"
            + ENTRY_TOML.replace('"input"', '"imput"'),
            "an-input, whose kind is not one of input, action",
        ),
        (
            "[[major.2.manual_prerequisites]]\n"
            + ENTRY_TOML.replace('phase = "before"', 'phse = "during"'),
            "whose phase is not one of before, during",
        ),
        (
            "[[major.2.manual_prerequisites]]\n"
            + ENTRY_TOML.replace('"before"', '"durng"'),
            "whose phase is not one of",
        ),
        (
            "[[major.2.manual_prerequisites]]\n"
            + ENTRY_TOML.replace("secret = false", 'secret = "no"'),
            "whose secret is not true or false",
        ),
        (
            "[[major.2.manual_prerequisites]]\n"
            + ENTRY_TOML.replace("secret = false\n", ""),
            "whose secret is not true or false",
        ),
        # The guide's file must exist, under docs/.
        (
            "[[major.2.manual_prerequisites]]\n"
            + ENTRY_TOML.replace("deployment-runbook", "no-such-guide"),
            "guide names no file under docs/ (docs/guides/stewardship-no-such",
        ),
        (
            "[[major.2.manual_prerequisites]]\n"
            + ENTRY_TOML.replace(GUIDE, "https://example.org/guide"),
            "guide names no file under docs/",
        ),
        (
            "[[major.2.manual_prerequisites]]\n"
            + ENTRY_TOML.replace(GUIDE, "docs/../README.md"),
            "guide names no file under docs/",
        ),
    ],
)
def test_a_prerequisites_file_not_of_its_form_stops_the_release(
    tmp_path, capsys, monkeypatch, text, why
):
    """Whatever the release, since a mistake there would otherwise show
    only at the next major version."""
    prerequisites_file(tmp_path, monkeypatch, text)
    status, out = floor_of(TAG, "stewardship-v1.50.0", capsys)
    if why is None:
        assert (status, out) == (0, "stewardship-v1.50.0\n")
        return
    assert status == 1
    assert out.startswith("::error::")
    assert why in out


def test_the_committed_floor_and_prerequisites_hold_the_rules():
    """The floor started at 1.52.0, the first signed release (Administrator,
    2026-12-19), and is never below it; it is never newer than the newest
    release, whose version the version file holds, nor a release that was
    never published. The committed file is of its form."""
    found = tuple(int(part) for part in COMMITTED_FLOOR.split("."))
    assert tool.VERSION.fullmatch(COMMITTED_FLOOR)
    assert found >= (1, 52, 0)
    assert found <= tool.parts(stewardship_version.VERSION)
    assert tool.release_tags.tag_for(COMMITTED_FLOOR) not in (
        tool.release_tags.UNPUBLISHED_TAGS
    )
    tool.prerequisites()


def test_the_release_after_the_floor_passes_with_the_committed_files(
    capsys, monkeypatch
):
    """The floor's next minor version, of the floor's own major version,
    always installs over the floor with no prerequisites."""
    monkeypatch.setattr(tool.release_tags, "UPGRADE_FLOOR", COMMITTED_FLOOR)
    major, minor, _ = tool.parts(COMMITTED_FLOOR)
    tag = f"stewardship-v{major}.{minor + 1}.0"
    status, out = floor_of(tag, f"stewardship-v{COMMITTED_FLOOR}", capsys)
    assert (status, out) == (0, f"stewardship-v{COMMITTED_FLOOR}\n")
    assert tool.upgrade(f"{major}.{minor + 1}.0", COMMITTED_FLOOR) == {
        "min_from_version": COMMITTED_FLOOR,
        "manual_prerequisites": [],
    }


def test_the_release_after_the_version_file_passes_or_waits_for_the_floor(
    monkeypatch,
):
    """The next minor version over the version file's: the usual nightly
    release. It passes, or, once a major version with prerequisites is in
    the version file and until the floor is raised to it, is refused
    asking exactly for that. A version file of a major version with no
    table in the prerequisites file fails here, on that release's own pull
    request (ci.yml's "Tests that read the release files"), before anything
    is tagged."""
    monkeypatch.setattr(tool.release_tags, "UPGRADE_FLOOR", COMMITTED_FLOOR)
    newest = stewardship_version.VERSION
    major, minor, _ = tool.parts(newest)
    try:
        found = tool.upgrade(f"{major}.{minor + 1}.0", newest)
    except tool.Refused as error:
        assert "without the manual prerequisites of major version" in str(error)
        assert f"to the first published {major}.x release" in str(error)
        return
    assert found == {
        "min_from_version": COMMITTED_FLOOR,
        "manual_prerequisites": [],
    }


# The tool also writes Sync's record, by another entry of PRODUCTS (task 15.1 of
# docs/specs/sync/deployment/tasks.md). Stewardship's stays as it was.

# The release.json of each published release whose record has today's form, as it
# was published. Never change one. When the record's form changes on purpose,
# they stay as they are, for a test that the readers still take them, and this
# test goes on with the records of the new form.
PUBLISHED = sorted((Path(__file__).parent / "release_records").glob("*.json"))


@pytest.mark.parametrize("path", PUBLISHED, ids=lambda path: path.stem)
def test_a_published_record_is_written_again_byte_for_byte(tmp_path, monkeypatch, path):
    """From that release's own values, in the order of its image's answer."""
    data, version = path.read_bytes(), path.stem
    said = json.loads(data)
    monkeypatch.setattr(
        tool.release_tags, "UPGRADE_FLOOR", said["upgrade"]["min_from_version"]
    )
    answer = {service: said[field] for service, field in tool.SERVICES.items()}
    out = tmp_path / "out"
    out.mkdir()
    arguments = [
        *("write", "--tag", f"stewardship-v{version}"),
        *("--image", said["stewardship_image"]),
        *("--services", services(tmp_path, answer)),
        *("--updater-sha256", said["updater"]["sha256"]),
        *("--previous", "stewardship-v1.52.0"),
        *("--fingerprint", fingerprint(tmp_path, release=version)),
        *("--installer", installer(tmp_path, version)),
        *("--script", script(tmp_path, version)),
        *("--out", str(out)),
    ]
    assert tool.main(arguments) == 0
    assert (out / "release.json").read_bytes() == data


def test_the_published_records_are_all_there():
    """Twelve when this was written, from 1.53.1 on; a later one may be added."""
    assert len(PUBLISHED) >= 12
    assert {"1.53.1", "1.64.0"} <= {path.stem for path in PUBLISHED}


def test_what_other_tools_use_of_this_one_is_stewardships():
    """release_fingerprint.py loads this tool by its path and uses these names; so
    does the test that holds the updater's values to them."""
    ours = tool.PRODUCTS["stewardship"]
    assert ours is tool.STEWARDSHIP and ours.name == tool.PRODUCT == "stewardship"
    assert tool.NAME == "release.json"
    assert ours.repository == tool.REPOSITORY
    assert ours.repository == "ghcr.io/epiphany40223/parishkit/stewardship"
    for image in (
        IMAGE,
        IMAGE + "0",
        IMAGE.upper(),
        IMAGE.replace("@sha256", ":1.51.0@sha256"),
        IMAGE.replace("/stewardship@", "-sync@"),
    ):
        assert ours.owns(image) is (tool.APPLICATION.fullmatch(image) is not None)
        assert ours.owns(image) is (image == IMAGE)
    assert ours.services is tool.SERVICES and ours.fields == tool.FIELDS
    assert ours.pinned is tool.BY_DIGEST
    assert ours.updater_path == tool.UPDATER_PATH
    assert ours.installer == tool.INSTALLER and ours.fingerprint and not ours.first
    assert ours.prerequisites() == tool.PREREQUISITES
    assert ours.floor() == tool.release_tags.UPGRADE_FLOOR
    assert tool.strict_json(b"{}", "x") == {} and callable(tool.read)
    assert issubclass(tool.Refused, Exception)


@pytest.mark.parametrize(
    "tag",
    [
        "stewardship-v1.51.0",
        "stewardship-v0.0.0",
        "stewardship-v1.51.0\n",
        "stewardship-v01.51.0",
        "stewardship-v1.51",
        "stewardship-v1.51.0-rc1",
        "stewardship-vv1.51.0",
        "stewardship-stewardship-v1.51.0",
        "v1.23.0",
        "v1.23.0 ",
        "vv1.23.0",
        "1.51.0",
        "V1.23.0",
        "sync-v1.51.0",
        "statements-v1.51.0",
        "",
    ],
)
def test_a_stewardship_tag_is_what_release_tags_says(tag):
    """A new release has the one prefix; one before it may have the old one."""
    match = tool.release_tags.TAG_RE.fullmatch(tag)
    prefix = match and match.group("prefix")
    new = prefix == tool.release_tags.TAG_PREFIX
    for earlier, right in ((False, new), (True, match is not None)):
        if right:
            version = tool.version_of(tag, earlier=earlier)
            assert version == tag.removeprefix(prefix)
            continue
        with pytest.raises(tool.Refused, match="not a Stewardship release tag"):
            tool.version_of(tag, earlier=earlier)


def test_stewardship_may_be_named_and_is_the_same(tmp_path, capsys):
    named = ["--product", "stewardship", "floor", "--tag", TAG]
    named += ["--previous", "stewardship-v1.50.0"]
    assert tool.main(named) == tool.main(named[2:]) == 0
    first, second = capsys.readouterr().out.splitlines()
    assert first == second == "stewardship-v1.50.0"


def test_every_stewardship_release_has_one_before_it(capsys):
    """Only a product that is new may say that it has none."""
    status, out = floor_of(TAG, "none", capsys)
    assert status == 1
    assert "'none' is not a Stewardship release tag" in out


@pytest.mark.parametrize("name", ["statements", "", "Sync"])
def test_an_unknown_product_is_a_usage_error(capsys, name):
    with pytest.raises(SystemExit) as no:
        tool.main(["--product", name, "floor"])
    assert no.value.code == 2
    assert "is none of stewardship, sync" in capsys.readouterr().err


def test_the_floor_needs_only_what_release_sh_copies(tmp_path):
    """release.sh runs it on copies of the files that it names, before it merges."""
    text = (ROOT / "tools/stewardship-ops/release.sh").read_text()
    _, _, rest = text.partition('archive "$pull_head" ')
    names = rest.partition("|")[0].replace("\\", " ").split()
    assert "tools/ci/release_record.py" in names and "docs" in names
    for name in names:
        copy = tmp_path / name
        copy.parent.mkdir(parents=True, exist_ok=True)
        if name == "docs":  # Large, and only looked into.
            copy.symlink_to(ROOT / name)
        else:
            copy.write_bytes((ROOT / name).read_bytes())
    major, minor, _ = tool.parts(COMMITTED_FLOOR)
    ran = subprocess.run(
        [sys.executable, "-I", "-B", str(tmp_path / "tools/ci/release_record.py")]
        + ["floor", "--tag", f"stewardship-v{major}.{minor + 1}.0"]
        + ["--previous", f"stewardship-v{COMMITTED_FLOOR}"],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert (ran.returncode, ran.stdout) == (0, f"stewardship-v{COMMITTED_FLOOR}\n")
