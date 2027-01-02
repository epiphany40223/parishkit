"""Sync's release record (task 15.1): tools/ci/release_record.py writes and checks it,
and Sync's own updater and installer read it (tier L).

Stewardship's, and what the two share, is in tests/stewardship/test_release_record.py.
The installer here is what the build tool makes; the one-command script is stamped with
the values that Sync's tools have.
"""

import dataclasses
import functools
import hashlib
import importlib.util
import json
from pathlib import Path

import pytest

from parishkit.hosttools import bootstrap, build, releases, selfupdate
from parishkit.sync.host import needs, paths, release, state, tools

ROOT = Path(__file__).resolve().parents[3]
SPEC = importlib.util.spec_from_file_location(
    "sync_release_record", ROOT / "tools/ci/release_record.py"
)
tool = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(tool)

TAG, VERSION = "sync-v0.1.0", "0.1.0"
IMAGE = "ghcr.io/epiphany40223/parishkit-sync@sha256:" + "a" * 64
STEWARDSHIPS = "ghcr.io/epiphany40223/parishkit/stewardship@sha256:" + "a" * 64
CADDY = (ROOT / "deploy/sync/caddy-image").read_text().strip()
SHA256 = "f" * 64
PYZ, SH = (f"parishkit-sync-install-{VERSION}.{kind}" for kind in ("pyz", "sh"))
SCRIPT = bootstrap.Script(
    product=paths.LAYOUT.product,
    tool="parishkit-sync-install",
    releases=needs.NEEDS.releases,
    signer=release.SIGNED_BY,
    pinned=release.PINNED,
    pins=release.COSIGN_PINS,
)


@functools.cache
def zipapp(name="parishkit-sync-install", version=VERSION):
    """A host tool's bytes, as the release builds it."""
    return build.zipapp(tools.TOOLS[name], version, ROOT / "src", build.ZIP_EPOCH)


def script(version=VERSION):
    stamps = bootstrap.values(SCRIPT, version, zipapp(version=version))
    return bootstrap.stamped(bootstrap.TEMPLATE.read_text(encoding="ascii"), stamps)


def write(tmp_path, product=("--product", "sync"), installer=None, **changes):
    """Run ``write`` into ``tmp_path/out``; return its exit status."""
    version = changes.get("tag", TAG).rpartition("v")[2]
    (tmp_path / "services.json").write_text(
        json.dumps(changes.pop("services", {"caddy": CADDY}))
    )
    (tmp_path / "built.pyz").write_bytes(installer or zipapp(version=version))
    (tmp_path / "made.sh").write_bytes(script(version))
    (tmp_path / "out").mkdir(exist_ok=True)
    given = {
        "tag": TAG,
        "image": IMAGE,
        "services": str(tmp_path / "services.json"),
        "updater-sha256": SHA256,
        "previous": "none",
        "installer": str(tmp_path / "built.pyz"),
        "script": str(tmp_path / "made.sh"),
        "out": str(tmp_path / "out"),
    } | changes
    options = [each for name, value in given.items() for each in (f"--{name}", value)]
    return tool.main([*product, "write", *options])


def check(tmp_path, *more, tag=TAG):
    options = ("--dir", str(tmp_path / "out"), "--tag", tag, *more)
    return tool.main(["--product", "sync", "check", *options])


def test_the_first_release_has_a_record_and_no_release_before_it(tmp_path, capsys):
    assert write(tmp_path) == 0
    assert capsys.readouterr().out == f"{IMAGE}\n"
    out = tmp_path / "out"
    data = (out / "release.json").read_bytes()
    record = json.loads(data)
    assert record == {
        "product": "sync",
        "version": VERSION,
        "sync_image": IMAGE,
        "caddy_image": CADDY,
        "upgrade": {"min_from_version": "0.0.0", "manual_prerequisites": []},
        "updater": {
            "path": "/usr/local/share/parishkit-sync/parishkit-sync-update",
            "sha256": SHA256,
            "release": TAG,
            "handoffs": [1],
        },
    }
    assert tuple(record) == release.PRODUCT.fields == tool.SYNC.fields
    assert data == (json.dumps(record, indent=2) + "\n").encode()
    # No schema fingerprint until task 11.2.
    assert (out / "SHA256SUMS").read_text() == "".join(
        f"{hashlib.sha256((out / name).read_bytes()).hexdigest()}  {name}\n"
        for name in ("release.json", PYZ, SH)
    )
    assert len(list(out.iterdir())) == 4
    pushed = ("--image", IMAGE, "--services", str(tmp_path / "services.json"))
    assert check(tmp_path, *pushed, "--updater-sha256", SHA256) == 0


def test_syncs_own_updater_reads_it_whole(tmp_path):
    assert write(tmp_path) == 0
    data = (tmp_path / "out/release.json").read_bytes()
    read = releases.record(data, release.PRODUCT, VERSION)
    assert read.image == IMAGE and release.is_image(read.image)
    assert read.paired == {"caddy_image": CADDY} and release.is_caddy(CADDY)
    assert read.min_from == "0.0.0" and read.updater["sha256"] == SHA256
    assert read.unread == read.unknown == read.prerequisites == ()


def test_the_values_are_those_of_syncs_own_tools():
    """Each has its own copy, as the host's tools have nothing of the repository."""
    sync = tool.SYNC
    assert tool.PRODUCTS["sync"] is sync and sync.name == release.PRODUCT.name
    assert sync.prefixes == (state.TAG,)
    assert sync.repository == release.SYNC_REPOSITORY
    assert sync.pinned.pattern == release.CADDY_IMAGE.pattern
    assert sync.installer in tools.TOOLS
    path, name = sync.updater_path.rsplit("/", 1)
    assert path == str(paths.IMAGE_SHARE) and name in tools.TOOLS
    copied = f"COPY --from=build /host/{name} {sync.updater_path}\n"
    assert copied in (ROOT / "deploy/sync/Dockerfile").read_text()
    assert tool.UPDATER_HANDOFFS == selfupdate.HANDOFFS


def test_a_later_release_still_installs_over_the_first(tmp_path):
    later = {"tag": "sync-v0.2.0", "previous": TAG}
    assert write(tmp_path, **later) == 0
    record = json.loads((tmp_path / "out/release.json").read_text())
    assert record["upgrade"]["min_from_version"] == "0.0.0"
    assert check(tmp_path, tag="sync-v0.2.0") == 0


@pytest.mark.parametrize("tag", ["sync-v0.3.0", "sync-v0.4.0", "sync-v1.1.0"])
def test_none_came_before_only_while_the_floor_is_none(
    tmp_path, capsys, monkeypatch, tag
):
    """Else `none` would turn off the check that the floor isn't newer than the
    release before."""
    raised = dataclasses.replace(tool.SYNC, floor=lambda: "0.3.0")
    monkeypatch.setitem(tool.PRODUCTS, "sync", raised)
    options = ["--product", "sync", "floor", "--tag", tag, "--previous"]
    for run in (
        lambda: write(tmp_path, tag=tag),
        lambda: tool.main([*options, "none"]),
    ):
        assert run() == 1
        said = capsys.readouterr().out
        assert "--previous none: the floor is 0.3.0" in said
    assert not list((tmp_path / "out").iterdir())
    later = {"tag": "sync-v0.4.0"}
    assert write(tmp_path, **later, previous="sync-v0.2.0") == 1
    assert "is newer than 0.2.0" in capsys.readouterr().out
    assert write(tmp_path, **later, previous="sync-v0.3.0") == 0


@pytest.mark.parametrize(
    ("changes", "why"),
    [
        ({"previous": TAG}, "0.1.0 is not older than 0.1.0"),
        ({"previous": "stewardship-v0.0.9"}, "is not a Sync release tag"),
        ({"previous": "v0.0.9"}, "is not a Sync release tag"),
        ({"previous": ""}, "is not a Sync release tag"),
        ({"image": STEWARDSHIPS}, "is not ghcr.io/epiphany40223/parishkit-sync by"),
        ({"image": IMAGE.partition("@")[0] + ":0.1.0"}, "by its digest"),
        ({"updater-sha256": ""}, "updater.sha256 is not a sha256"),
        ({"services": {}}, "does not name exactly caddy"),
        ({"services": {"caddy": CADDY, "valkey": CADDY}}, "not name exactly caddy"),
        ({"services": {"caddy": CADDY.partition("@")[0]}}, "not by digest"),
        (
            {"services": {"caddy": CADDY.replace("docker.io/library/", "")}},
            "not by digest",
        ),
    ],
)
def test_a_record_that_would_be_wrong_is_not_written(tmp_path, capsys, changes, why):
    assert write(tmp_path, **changes) == 1
    said = capsys.readouterr().out
    assert said.startswith("::error::") and why in said
    assert not list((tmp_path / "out").iterdir())


def test_another_tool_is_not_the_installer(tmp_path, capsys):
    assert write(tmp_path, installer=zipapp("parishkit-sync-update")) == 1
    assert "is not parishkit-sync-install of 0.1.0" in capsys.readouterr().out


def test_a_new_major_version_waits_for_a_file_of_prerequisites(tmp_path, capsys):
    """Sync has none yet, and its record would say that there are none."""
    assert write(tmp_path, tag="sync-v1.0.0", previous=TAG) == 1
    assert "Sync has no file of manual prerequisites yet" in capsys.readouterr().out


def test_neither_product_takes_the_others_release(tmp_path, capsys):
    assert write(tmp_path, product=(), fingerprint="/nowhere") == 1
    assert "'sync-v0.1.0' is not a Stewardship release tag" in capsys.readouterr().out
    assert write(tmp_path, tag="stewardship-v0.1.0") == 1
    assert "is not a Sync release tag" in capsys.readouterr().out
    assert write(tmp_path) == 0
    capsys.readouterr()
    record = json.loads((tmp_path / "out/release.json").read_text())
    assert tool.problem(record, VERSION, tool.SYNC) is None
    assert "its fields are" in tool.problem(record, VERSION)
    other = record | {"product": "stewardship"}
    assert "not sync" in tool.problem(other, VERSION, tool.SYNC)


def test_a_schema_fingerprint_is_no_argument_of_its_yet(tmp_path, capsys):
    with pytest.raises(SystemExit) as no:
        write(tmp_path, fingerprint="made.json")
    assert no.value.code == 2
    assert "unrecognized arguments: --fingerprint" in capsys.readouterr().err
