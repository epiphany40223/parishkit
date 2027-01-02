"""Sync's one-command script, stamped for one release (host-tooling spec, HT-R-008).

``SCRIPT`` gives the shared ``bootstrap`` Sync's values, which are its installer's and
its updater's own. ``deploy/sync/release_assets.py`` runs it on the installer that it
has just built. It runs in CI alone, never on a host, and no zipapp carries it
(``build.NEVER``). Usage: ``python -m parishkit.sync.host.bootstrap --release X.Y.Z
--installer FILE --out FILE``.
"""

from parishkit.hosttools import bootstrap

from . import needs, paths, release, tools

SCRIPT = bootstrap.Script(
    product=paths.LAYOUT.product,
    tool=tools.TOOLS["parishkit-sync-install"].name,
    releases=needs.NEEDS.releases,
    signer=release.SIGNED_BY,
    pinned=release.PINNED,
    pins=release.COSIGN_PINS,
)


def main(argv=None):
    """Write the script (``bootstrap.main``)."""
    return bootstrap.main(argv, SCRIPT, "python -m parishkit.sync.host.bootstrap")


if __name__ == "__main__":
    raise SystemExit(main())
