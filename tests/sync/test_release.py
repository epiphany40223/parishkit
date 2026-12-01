"""Sync's release (#2209): Sync's tag prefix in tools/release_tags.py."""

import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def load(name, path):
    """A standalone script, loaded by its path."""
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


tags = load("sync_release_tags", ROOT / "tools" / "release_tags.py")


# ---------------------------------------------------------------------------
# Sync's tag prefix (tools/release_tags.py).


def test_stewardships_release_tools_ignore_sync_tags():
    """A sync-v tag is never a Stewardship release: not matched, not ranked,
    and not in the globs Stewardship's tools list tags with."""
    assert tags.SYNC_TAG_PREFIX == "sync-v"
    assert tags.SYNC_TAG_PREFIX not in tags.PREFIXES
    assert tags.tag_version("sync-v1.2.3") is None
    assert tags.newest_first(["sync-v9.0.0", "stewardship-v1.2.3"]) == [
        "stewardship-v1.2.3"
    ]
    assert not any(glob.startswith("sync") for glob in tags.GLOBS)
