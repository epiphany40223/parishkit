"""Checks of a BUILT Sync image (#2209), mirroring Stewardship's
test_built_image_ships_stewardship_source_without_sync.

Collected only with ``PARISHKIT_RUN_SYNC_IMAGE_TESTS=1`` (see
tests/sync/conftest.py); then ``SYNC_IMAGE`` must name the image by digest
or ID, and nothing here may skip. The runtime is ``SYNC_IMAGE_RUNTIME``,
else podman, else docker, as for deploy/sync/smoke.sh. Each container runs
with no network.
"""

import hashlib
import importlib.util
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from parishkit.sync.version import VERSION

ROOT = Path(__file__).resolve().parents[3]
STEWARDSHIP = "src/parishkit/stewardship/"

# Runs inside the image as its own user: what the installed package holds,
# what imports, who it runs as, which tools exist, and the runtime paths.
PROBE = """
import importlib.util, json, os, pathlib, shutil, stat, sysconfig
site = pathlib.Path(sysconfig.get_paths()["purelib"])
package = site / "parishkit"
files = sorted(
    "src/" + p.relative_to(site).as_posix()
    for p in package.rglob("*")
    if p.is_file() and "__pycache__" not in p.parts
)
keys = os.stat("/parishkit/credentials/sync-keys")
config = os.stat("/parishkit/config")
bin_dir = pathlib.Path("/usr/local/bin")
print(json.dumps({
    "files": files,
    "sync": importlib.util.find_spec("parishkit.sync") is not None,
    "stewardship": importlib.util.find_spec("parishkit.stewardship") is not None,
    "uid": os.getuid(),
    "gid": os.getgid(),
    "tools": [t for t in ("gcc", "cc", "make", "pip", "pip3") if shutil.which(t)],
    "modules": [
        m for m in ("pip", "setuptools", "wheel", "hatchling")
        if importlib.util.find_spec(m) is not None
    ],
    "scripts": sorted(
        p.name for p in bin_dir.iterdir()
        if p.name.startswith(("pk-", "parishkit")) or p.name.startswith("pip")
    ),
    "keyring": [keys.st_uid, stat.S_IMODE(keys.st_mode)],
    "config": [config.st_uid, stat.S_IMODE(config.st_mode)],
}))
"""


def runtime():
    """The container runtime the image tests use."""
    chosen = os.environ.get("SYNC_IMAGE_RUNTIME")
    if chosen:
        return chosen
    return "podman" if shutil.which("podman") else "docker"


@pytest.fixture(scope="module")
def image():
    """The image under test, which must be named by digest or ID."""
    ref = os.environ.get("SYNC_IMAGE", "")
    assert "@sha256:" in ref or ref.startswith("sha256:"), (
        f"SYNC_IMAGE must name the built image by digest or ID, not {ref!r}"
    )
    return ref


def run(*args, timeout=120):
    """Run the container runtime, failing with its own error output."""
    result = subprocess.run(
        [runtime(), *args],
        capture_output=True,
        text=True,
        check=False,
        timeout=timeout,
    )
    assert result.returncode == 0, result.stderr
    return result.stdout


@pytest.fixture(scope="module")
def probe(image):
    """What the image reports about itself (PROBE), run with no network."""
    out = run(
        "run", "--rm", "--network", "none", "--entrypoint", "python", image,
        "-c", PROBE,
    )  # fmt: skip
    return json.loads(out)


def image_ships():
    """tools/ci/affected.py's reading of Sync's ignore file, as a predicate
    on a path: the one CI's sync_image output uses (#2209)."""
    spec = importlib.util.spec_from_file_location(
        "built_image_affected", ROOT / "tools" / "ci" / "affected.py"
    )
    affected = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(affected)
    rules = affected.image_rules(ROOT)
    assert rules is not None, "the ignore file uses syntax image_rules rejects"
    return lambda path: affected.image_ships(path, rules)


def expected_source():
    """The checkout's package files (tracked or new, not ignored) that the
    ignore file admits, by the same reading CI's sync_image output uses: so
    what the image holds is what that output treats as shipped."""
    ships = image_ships()
    out = subprocess.run(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard", "src"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    return {
        path
        for path in out.splitlines()
        if path.startswith("src/parishkit/") and ships(path) and (ROOT / path).is_file()
    }


def test_built_image_ships_sync_source_without_stewardship(probe):
    """Sync's image holds Sync's and the shared package source and nothing
    of Stewardship's: no file, and ``parishkit.stewardship`` does not import
    (the Administrator's rule, #2208). That proves Docker used Sync's own
    ignore file (the root one, Stewardship's, denies Sync's source), and
    that the image holds exactly the package files CI's sync_image output
    counts as shipped."""
    shipped = set(probe["files"])
    assert probe["sync"]
    assert not probe["stewardship"]
    assert not [path for path in shipped if path.startswith(STEWARDSHIP)]
    assert shipped == expected_source()


def test_built_image_is_unprivileged_and_has_no_build_tools(probe):
    """It runs as uid/gid 10001 with no compiler, make, pip or build
    backend (as a command or a module) and no console script but
    parishkit-sync. Its keyring directory belongs to that user at mode
    0700, as the keyring requires; its configuration directory stays
    root's, so the portal cannot rewrite its own bootstrap file."""
    assert (probe["uid"], probe["gid"]) == (10001, 10001)
    assert probe["tools"] == []
    assert probe["modules"] == []
    assert probe["scripts"] == ["parishkit-sync"]
    assert probe["keyring"] == [10001, 0o700]
    assert probe["config"] == [0, 0o755]


def test_built_image_reports_syncs_version(image):
    """``parishkit-sync --version`` answers with no network, nothing
    writable and no capabilities, with Sync's own version."""
    out = run(
        "run", "--rm", "--network", "none", "--read-only", "--cap-drop", "ALL",
        image, "--version",
    )  # fmt: skip
    assert out == f"parishkit-sync {VERSION}\n"


def test_built_image_names_its_caddy_pair_and_version(image):
    """The labels name the pinned Caddy digest (signed with the image) and
    Sync's version."""
    labels = json.loads(
        run("image", "inspect", "--format", "{{ json .Config.Labels }}", image)
    )
    pinned = (ROOT / "deploy" / "sync" / "caddy-image").read_text().strip()
    assert labels["io.parishkit.sync.caddy-image"] == pinned
    assert labels["org.opencontainers.image.version"] == VERSION
    assert (
        labels["org.opencontainers.image.source"]
        == "https://github.com/epiphany40223/parishkit"
    )


HOST_SHARE = "/usr/local/share/parishkit-sync"
# Lists each file there, in any directory: its path from there, its owner's
# uid, its mode, how many names it has, and the sha256 of its bytes (the host
# command and the updater are zipapps, not text); and each directory, by its
# path and a slash, with "" for the sha256 and its names not counted.
HOST_PROBE = f"""
import hashlib, json, os
out = {{}}
for top, _, names in os.walk({HOST_SHARE!r}):
    info = os.lstat(top)
    where = os.path.relpath(top, {HOST_SHARE!r}) + "/"
    out[where] = [info.st_uid, info.st_mode & 0o777, 1, ""]
    for name in names:
        path = os.path.join(top, name)
        info = os.lstat(path)
        with open(path, "rb") as file:
            digest = hashlib.sha256(file.read()).hexdigest()
        found = [info.st_uid, info.st_mode & 0o777, info.st_nlink, digest]
        out[os.path.relpath(path, {HOST_SHARE!r})] = found
print(json.dumps(out))
"""
# Sync's host tools module, which builds them as the image's build stage
# does, named in parts: this directory's tests may not import the host
# package, and a dotted name here reads as an import to the CI scope's
# analysis.
HOST_BUILD = ".".join(("parishkit", "sync", "host", "tools"))


def sha256(data):
    """The sha256 of ``data``, in hexadecimal."""
    return hashlib.sha256(data).hexdigest()


def zipapp(tool, where):
    """The host tool ``tool``'s zipapp as the image's build stage builds it,
    from this checkout, at the version it is tested as."""
    out = where / tool
    subprocess.run(
        [sys.executable, "-m", HOST_BUILD, tool, "--release", VERSION]
        + ["--out", str(out)],
        cwd=ROOT,
        env={
            **os.environ,
            "PYTHONPATH": str(ROOT / "src"),
            "SOURCE_DATE_EPOCH": "315532800",
        },
        check=True,
    )
    return out.read_bytes()


def test_built_image_ships_the_host_files_as_roots(image, tmp_path):
    """The quadlets and the Caddyfile the installer and updater copy out of
    the verified image (#2225) are exactly the checkout's tracked ones (a
    stray local file in host/ fails here), and the host command, and the
    updater beside them (#2226), are the zipapps this checkout builds, byte
    for byte: all owned by root, mode 0644, each with a single name."""
    shipped = json.loads(
        run(
            "run",
            "--rm",
            "--network",
            "none",
            "--entrypoint",
            "python",
            image,
            "-c",
            HOST_PROBE,
        )  # fmt: skip
    )
    tracked = subprocess.run(
        ["git", "ls-files", "deploy/sync/host"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.split()
    expected = {
        f"host/{Path(path).name}": sha256((ROOT / path).read_bytes())
        for path in tracked
    }
    expected["host/Caddyfile"] = sha256(
        (ROOT / "deploy" / "sync" / "Caddyfile").read_bytes()
    )
    expected["host/parishkit-sync"] = sha256(zipapp("parishkit-sync", tmp_path))
    updater = "parishkit-sync-update"
    expected[updater] = sha256(zipapp(updater, tmp_path))
    for directory in ("./", "host/"):
        assert shipped.pop(directory)[:2] == [0, 0o755]
    assert {name: found[-1] for name, found in shipped.items()} == expected
    for *found, _ in shipped.values():
        assert found == [0, 0o644, 1]
