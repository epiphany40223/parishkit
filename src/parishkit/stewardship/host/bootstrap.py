"""Stewardship's one-command script, stamped for one release (host-tooling
spec, HT-R-008, #3215).

``SCRIPT`` gives the shared ``bootstrap`` Stewardship's values, which are the
installer's and the updater's own: the releases of Ubuntu they support, the
release workflow, and the pinned cosign. The release workflow runs it on the
installer it has just built, and publishes the script beside it. Usage:
``python -m parishkit.stewardship.host.bootstrap --release X.Y.Z --installer
FILE --out FILE``.
"""

from parishkit.hosttools import bootstrap

from . import needs, paths, release, tools

SCRIPT = bootstrap.Script(
    product=paths.LAYOUT.product,
    tool=tools.TOOLS["parishkit-stewardship-install"].name,
    releases=needs.NEEDS.releases,
    signer=release.SIGNED_BY,
    pinned=release.PINNED,
    pins=release.COSIGN_PINS,
)


def main(argv=None):
    """Write the script (``bootstrap.main``)."""
    return bootstrap.main(
        argv, SCRIPT, "python -m parishkit.stewardship.host.bootstrap"
    )


if __name__ == "__main__":
    raise SystemExit(main())
