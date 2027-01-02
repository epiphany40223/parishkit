"""Stewardship's release values, held to what writes and signs its releases
(tier L).

The updater stamps its own copy of each value (it runs with nothing of
the repository on the host): the release workflow's signer, its OIDC
issuer and cosign's version are release.yml's; the image's repository,
the record's fields and its asset names are tools/ci/release_record.py's
and release.yml's; the tag's prefix is tools/release_tags.py's. A change
to any of them must change the updater too, or its releases would fail
verification. A record release_record.py writes is read by the updater
as the record it is.
"""

import importlib.util
import json
from pathlib import Path

import pytest
import yaml

from parishkit.hosttools import cosign, releases, selfupdate
from parishkit.stewardship.host import paths, release

ROOT = Path(__file__).resolve().parents[3]
WORKFLOW = yaml.safe_load((ROOT / ".github/workflows/release.yml").read_text())
DIGEST = "sha256:" + "c" * 64


def load(name, path):
    """A tools module, loaded by its path (standard library only)."""
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


RECORD = load("host_release_record", "tools/ci/release_record.py")
TAGS = load("host_release_tags", "tools/release_tags.py")


def signing_env():
    """The env of release.yml's job that signs and verifies a release."""
    return WORKFLOW["jobs"]["sign-release"]["env"]


def test_the_signer_issuer_and_cosign_are_the_release_workflows():
    env = signing_env()
    assert env["SIGNER"] == release.SIGNER
    assert env["OIDC_ISSUER"] == cosign.OIDC_ISSUER
    assert env["COSIGN_VERSION"] == release.COSIGN_VERSION


def test_the_image_and_fields_are_the_records_writers():
    assert release.REPOSITORY == RECORD.REPOSITORY
    assert release.TAG == TAGS.TAG_PREFIX
    product = release.PRODUCT
    assert product.name == RECORD.PRODUCT
    written = (product.image_field, *product.paired, "upgrade", "updater")
    assert ("product", "version", *written) == RECORD.FIELDS
    assert releases.UPGRADE == RECORD.UPGRADE
    assert releases.RECORD == RECORD.NAME
    assert releases.RECORD_LIMIT == RECORD.LIMIT
    # The updater the image carries (#3582): where the Dockerfile puts it,
    # and the hand-offs the updater of this checkout accepts (HT-R-050).
    assert releases.UPDATER == RECORD.UPDATER
    assert str(paths.IMAGE_UPDATER) == RECORD.UPDATER_PATH
    assert RECORD.UPDATER_HANDOFFS == selfupdate.HANDOFFS


def test_the_bundle_is_the_one_the_workflow_keeps_beside_the_record():
    steps = WORKFLOW["jobs"]["sign-release"]["steps"]
    kept = next(
        s for s in steps if s.get("name") == "Keep each bundle beside what it attests"
    )
    assert f"/release-record/{releases.BUNDLE}" in kept["run"]


def test_a_record_as_the_writer_makes_it_is_read_as_it_is(tmp_path):
    # The record release_record.py's write builds, from the image's answer
    # of the services it pins, which its own check passes.
    image = f"{RECORD.REPOSITORY}@{DIGEST}"
    services = {
        "postgres": f"postgres:18.1@{DIGEST}",
        "valkey": f"valkey/valkey:8.1@{DIGEST}",
        "caddy": f"caddy:2.10.2@{DIGEST}",
    }
    (tmp_path / "services.json").write_text(json.dumps(services))
    fields = {
        "product": RECORD.PRODUCT,
        "version": "1.52.0",
        "stewardship_image": image,
        **RECORD.service_images(tmp_path / "services.json"),
        "upgrade": {"min_from_version": "1.51.0", "manual_prerequisites": []},
        "updater": {
            "path": RECORD.UPDATER_PATH,
            "sha256": "d" * 64,
            "release": "stewardship-v1.52.0",
            "handoffs": list(RECORD.UPDATER_HANDOFFS),
        },
    }
    assert RECORD.problem(fields, "1.52.0") is None
    data = (json.dumps(fields, indent=2) + "\n").encode()
    read = releases.record(data, release.PRODUCT, "1.52.0")
    assert read.image == image and read.min_from == "1.51.0"
    assert read.paired == {
        "postgres_image": services["postgres"],
        "valkey_image": services["valkey"],
        "caddy_image": services["caddy"],
    }
    assert read.prerequisites == () and read.unknown == ()
    # The target the self-update proves (HT-R-049), as it is.
    assert read.updater == fields["updater"]


@pytest.mark.parametrize(
    "tag",
    [
        "stewardship-v1.2",
        "v1.2.3",
        "sync-v1.2.3",
        "stewardship-v01.2.3",
        "stewardship-v1.2.3 ",
    ],
)
def test_only_a_whole_stewardship_tag_is_a_release(tag):
    assert not release.RELEASE.fullmatch(tag)


def test_a_machine_with_no_pin_is_refused():
    assert release.pin("x86_64") == release.COSIGN_PINS["x86_64"]
    with pytest.raises(cosign.Refused, match="'aarch64'"):
        release.pin("aarch64")


PUBLISHED = sorted((ROOT / "tests/stewardship/release_records").glob("*.json"))


@pytest.mark.parametrize("path", PUBLISHED, ids=lambda path: path.stem)
def test_an_installed_updater_reads_every_published_record_whole(path):
    """test_release_record.py holds the writer to these bytes (#2225)."""
    data = path.read_bytes()
    said = json.loads(data)
    assert tuple(said) == release.PRODUCT.fields
    read = releases.record(data, release.PRODUCT, path.stem)
    assert read.image == said["stewardship_image"]
    assert read.min_from == said["upgrade"]["min_from_version"]
    assert read.paired == {name: said[name] for name in release.PRODUCT.paired}
    assert read.updater == said["updater"]
    assert read.unread == read.unknown == read.prerequisites == ()
