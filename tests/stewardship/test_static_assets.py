"""Public asset collection never adopts a nonempty target or initializes real SQL."""

import gzip
import json
import os
import subprocess
import sys
from pathlib import Path, PurePosixPath

import pytest

import parishkit.ui
from parishkit.stewardship.cli import main
from parishkit.stewardship.static_assets import (
    COMPRESS_MIN_BYTES,
    COMPRESSIBLE_SUFFIXES,
    gzip_sidecar,
    shipped_bytes,
    strips,
    write_gzip_sidecars,
    write_shipped_bytes,
)

# Types already compressed, so collect-static rightly writes no copy for
# them. Any other type of at least COMPRESS_MIN_BYTES outside
# COMPRESSIBLE_SUFFIXES fails the collection test: add it to one list or
# the other (#3095).
ALREADY_COMPRESSED = frozenset(
    {".gz", ".br", ".zip", ".png", ".jpg", ".jpeg", ".gif", ".webp", ".woff", ".woff2"}
)


def collect_in_fresh_process(path):
    """Do not inherit pytest's configured Django settings or an external provider."""
    environment = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("DJANGO_", "PARISHKIT_"))
    }
    return subprocess.run(
        [
            sys.executable,
            str(Path(sys.executable).with_name("pk-stewardship")),
            "collect-static",
            "--destination",
            str(path),
        ],
        env=environment,
        text=True,
        capture_output=True,
        timeout=30,
    )


def test_static_collection_without_database_or_provider_credentials(tmp_path):
    """The compiled tree contains packaged UI code with private on-disk modes."""
    result = collect_in_fresh_process(tmp_path)
    assert result.returncode == 0, result.stdout + result.stderr
    assert json.loads(result.stdout) == {"static_assets_collected": True}
    for name in (
        "ui-v1.css",
        "ui-v1.js",
        "admin-gate-v1.js",
        "stewardship-accent.css",
        "stewardship-admin.css",
        "stewardship-brand.css",
        "stewardship-family.css",
        "stewardship-family-form.css",
        "family-session-v1.js",
        "family-assisted-v1.js",
    ):
        path = tmp_path / "stewardship" / name
        assert path.is_file()
        assert path.stat().st_mode & 0o777 == 0o600
    # The shared family layer (#2615) and its shell (#2627), each file as
    # it ships (#3109); Stewardship keeps no drawer script of its own.
    assert not (tmp_path / "stewardship" / "admin-shell.js").exists()
    family = Path(parishkit.ui.__file__).parent / "static/parishkit"
    shared = {
        path.name: shipped_bytes(f"parishkit/{path.name}", path.read_bytes())
        for path in family.iterdir()
    }
    assert {
        "parishkit.css",
        "fallback-light.css",
        "comfortable.css",
        "shell.css",
        "shell.js",
        "icons.svg",
        "theme.js",
    } <= set(shared)
    collected = tmp_path / "parishkit"
    originals = [p for p in collected.iterdir() if p.suffix != ".gz"]
    assert {p.name: p.read_bytes() for p in originals} == shared
    assert all(p.stat().st_mode & 0o777 == 0o600 for p in collected.iterdir())
    sentinel = tmp_path / "preserve.txt"
    sentinel.write_bytes(b"existing-user-content")
    assert collect_in_fresh_process(tmp_path).returncode == 2
    assert sentinel.read_bytes() == b"existing-user-content"


def tree(root):
    """Every file under ``root`` by relative path: its bytes and its mode."""
    return {
        path.relative_to(root).as_posix(): (
            path.read_bytes(),
            path.stat().st_mode & 0o777,
        )
        for path in root.rglob("*")
        if path.is_file()
    }


def test_collection_writes_gzip_sidecars_for_text_files(tmp_path):
    """Each ``.gz`` decompresses to its file; collecting again is identical.

    Caddy's ``precompressed gzip`` serves these copies (#3095), so a copy
    that differed from its file would send a phone the wrong script. The
    Family form's script and stylesheets, and the Admin's, all get one; a
    file without one is too small, not text, or barely shrinks. Two
    collections give byte-identical trees (deterministic gzip, mtime 0).
    """
    first, second = tmp_path / "first", tmp_path / "second"
    for target in (first, second):
        target.mkdir(mode=0o700)
        result = collect_in_fresh_process(target)
        assert result.returncode == 0, result.stdout + result.stderr
    files = tree(first)
    assert files == tree(second)
    sidecars = {name for name in files if name.endswith(".gz")}
    for name in (
        "stewardship/family-v1.js",
        "stewardship/stewardship-family-form.css",
        "stewardship/ui-v1.js",
        "stewardship/ui-v1.css",
        "parishkit/parishkit.css",
        "parishkit/icons.svg",
    ):
        assert name + ".gz" in sidecars
    for sidecar in sidecars:
        original, mode = files[sidecar.removesuffix(".gz")]
        packed, sidecar_mode = files[sidecar]
        assert gzip.decompress(packed) == original
        assert sidecar_mode == mode == 0o600
        assert gzip_sidecar(sidecar.removesuffix(".gz"), original) == packed
    # Every file left without a copy is one the rule skips, never a miss.
    for name, (data, _) in files.items():
        if not name.endswith(".gz") and name + ".gz" not in sidecars:
            assert gzip_sidecar(name, data) is None, name
    # Tripwire: a new type of static file (.mjs, .map, .ttf, ...) must be
    # classed, never sent uncompressed because the list did not name it.
    for name, (data, _) in files.items():
        suffix = PurePosixPath(name).suffix.lower()
        if len(data) >= COMPRESS_MIN_BYTES and suffix not in COMPRESSIBLE_SUFFIXES:
            assert suffix in ALREADY_COMPRESSED, name


def test_collection_ships_first_party_code_without_comment_lines(tmp_path):
    """Each collected file is ``shipped_bytes`` of its source (#3109).

    First-party scripts and sheets lose their whole-line comments and keep
    every line, so line numbers match the source; the Family form's
    script does strip (not ship whole because the rule was unsure); and
    third-party files (allauth's, the vendored chart bundles) are
    collected byte for byte.
    """
    from django.contrib.staticfiles import finders

    result = collect_in_fresh_process(tmp_path)
    assert result.returncode == 0, result.stdout + result.stderr
    files = {
        name: data
        for name, (data, _) in tree(tmp_path).items()
        if not name.endswith(".gz")
    }
    first_party = [name for name in files if strips(name)]
    assert "stewardship/family-v1.js" in first_party
    assert "parishkit/parishkit.css" in first_party
    for name, data in files.items():
        source = Path(finders.find(name)).read_bytes()
        assert data == shipped_bytes(name, source), name
        assert data.count(b"\n") == source.count(b"\n"), name
        if not strips(name):
            assert data == source, name
    for name in (
        "stewardship/family-v1.js",
        "stewardship/stewardship-family-form.css",
        "stewardship/ui-v1.js",
    ):
        assert len(files[name]) < 0.8 * len(Path(finders.find(name)).read_bytes())
    third_party = [name for name in files if not strips(name)]
    assert "stewardship/vendor/vega-6.2.0.min.js" in third_party
    assert "account/js/account.js" in third_party


def test_shipped_bytes_rewrite_in_place_keeping_mode_and_times(tmp_path):
    """Only first-party code changes; its mode and times stay (#3109)."""
    source = b"// why\nconst value = 1;\n"
    for name in ("stewardship/a.js", "stewardship/vendor/b.js", "account/c.js"):
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(source)
        path.chmod(0o640)
        os.utime(path, (1_000_000, 2_000_000))
    (tmp_path / "stewardship/link.js").symlink_to(tmp_path / "account/c.js")
    write_shipped_bytes(tmp_path)
    stripped = tmp_path / "stewardship/a.js"
    assert stripped.read_bytes() == b"\nconst value = 1;\n"
    assert stripped.stat().st_mode & 0o777 == 0o640
    assert stripped.stat().st_mtime == 2_000_000
    assert (tmp_path / "stewardship/vendor/b.js").read_bytes() == source
    assert (tmp_path / "account/c.js").read_bytes() == source


def test_gzip_sidecar_compresses_only_worthwhile_text():
    """Text over the floor that shrinks; never images, tiny or dense files."""
    text = b"body { color: black; }\n" * 100
    packed = gzip_sidecar("site.CSS", text)
    assert gzip.decompress(packed) == text
    # Deterministic: no time and no file name in the header.
    assert packed == gzip_sidecar("other.js", text)
    assert packed[4:8] == b"\0\0\0\0"
    assert not packed[3] & 0x08
    assert gzip_sidecar("logo.png", text) is None
    assert gzip_sidecar("site.js.gz", text) is None
    assert gzip_sidecar("tiny.js", text[: COMPRESS_MIN_BYTES - 1]) is None
    assert gzip_sidecar("dense.js", os.urandom(4096)) is None


def test_sidecars_skip_symlinks_and_never_overwrite(tmp_path):
    """A clash with an existing ``.gz`` fails; symlinked files get no copy."""
    text = b"const value = 1;\n" * 200
    (tmp_path / "a.js").write_bytes(text)
    os.utime(tmp_path / "a.js", (1_000_000, 2_000_000))
    (tmp_path / "link.js").symlink_to(tmp_path / "a.js")
    write_gzip_sidecars(tmp_path)
    assert sorted(p.name for p in tmp_path.iterdir()) == ["a.js", "a.js.gz", "link.js"]
    assert gzip.decompress((tmp_path / "a.js.gz").read_bytes()) == text
    assert (tmp_path / "a.js.gz").stat().st_mtime == 2_000_000
    (tmp_path / "a.js.gz").write_bytes(b"stale")
    (tmp_path / "link.js").unlink()
    with pytest.raises(FileExistsError):
        write_gzip_sidecars(tmp_path)
    assert (tmp_path / "a.js.gz").read_bytes() == b"stale"


def test_sidecar_mode_ignores_the_umask(tmp_path):
    """A copy gets exactly its file's mode, whatever the process umask."""
    text = b"const value = 1;\n" * 200
    (tmp_path / "a.js").write_bytes(text)
    (tmp_path / "a.js").chmod(0o644)
    previous = os.umask(0o077)
    try:
        write_gzip_sidecars(tmp_path)
    finally:
        os.umask(previous)
    assert (tmp_path / "a.js.gz").stat().st_mode & 0o777 == 0o644


@pytest.mark.parametrize("kind", ["missing", "symlink", "public", "file"])
def test_static_collection_refuses_unsafe_destinations(tmp_path, kind):
    """No automatic chmod, symlink traversal or file replacement is authorized."""
    path = tmp_path / "target"
    if kind == "symlink":
        path.symlink_to(tmp_path, target_is_directory=True)
    elif kind == "public":
        path.mkdir(mode=0o755)
    elif kind == "file":
        path.write_bytes(b"preserve")
    result = collect_in_fresh_process(path)
    assert result.returncode == 2
    assert "Traceback" not in result.stderr
    if kind == "file":
        assert path.read_bytes() == b"preserve"


def test_static_command_missing_destination_is_sanitized(capsys):
    """No implicit current-directory write is allowed."""
    assert main(["collect-static"]) == 2
    assert "empty owner-only destination" in capsys.readouterr().err
