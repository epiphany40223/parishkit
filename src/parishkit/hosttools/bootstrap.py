"""Stamp the one-command script of a release (host-tooling spec, HT-R-008).

``curl … | sudo bash`` runs ``bootstrap.sh``, which stands beside this module
and holds no value of a release's: ``stamped`` puts them in. So the script
installs one release only, and knows the sha256 of that release's installer
and of the pinned cosign before it runs either.

What is a product's own reaches this module as a ``Script``. Its entry point
(Stewardship's is ``parishkit.stewardship.host.bootstrap``) runs ``main``.
Like ``build``, this runs on a developer's machine or in CI, never on a host,
and no zipapp carries it (``build.NEVER``).
"""

import argparse
import hashlib
import re
from dataclasses import dataclass
from pathlib import Path

from . import cosign, platforms, releases

TEMPLATE = Path(__file__).with_name("bootstrap.sh")
# A value's place in the template, and what a value may hold: each stands
# between single quotes, or in a comment.
PLACE = re.compile(r"@([A-Z0-9_]+)@")
PLAIN = re.compile(r"[A-Za-z0-9 ,:@()_./-]+")


@dataclass(frozen=True)
class Script:
    """One product's script: ``product`` as messages name it, ``tool``, the
    installer's name, the ``releases`` it supports (of
    ``platforms.SUPPORTED``), the ``signer`` of its own releases, and its
    ``pinned`` cosign with its ``pins`` (each machine's name for sigstore, and
    sha256)."""

    product: str
    tool: str
    releases: tuple
    signer: cosign.Signer
    pinned: cosign.Pinned
    pins: dict


def values(script, release, installer):
    """What ``release``'s script is stamped with, by each value's place;
    ``installer`` is the bytes of its installer. ``ValueError`` for what the
    template cannot say."""
    tag = f"{script.signer.tag}{release}"
    if not script.signer.release.fullmatch(tag):
        raise ValueError(f"release {release!r} is not X.Y.Z")
    if len(script.pins) != 1:
        raise ValueError("the script fetches cosign for one machine alone")
    if any(each.minors for each in script.releases):
        # Its VERSION_ID has minor releases (HT-R-001), and the script
        # compares whole ones.
        raise ValueError("the script cannot match a release with minor releases")
    ((machine, (arch, pin)),) = script.pins.items()
    name = f"{script.tool}-{release}.pyz"
    return {
        "PRODUCT": script.product,
        "TOOL": script.tool,
        "RELEASE": release,
        "SUPPORTED": " ".join(
            f"{each.os_id}:{each.version}:{machine}" for each in script.releases
        ),
        "SUPPORTED_WORDS": platforms.supported_set(script.releases),
        "INSTALLER": name,
        "INSTALLER_URL": releases.asset_url(tag, name),
        "INSTALLER_SHA256": hashlib.sha256(installer).hexdigest(),
        "COSIGN_VERSION": script.pinned.version,
        "COSIGN_URL": script.pinned.url(arch),
        "COSIGN_SHA256": pin,
        "SIGNED_BY": script.signer.identity(release),
        "ISSUER": cosign.OIDC_ISSUER,
        "PROVENANCE": cosign.PROVENANCE,
        "REPORT": script.pinned.report,
    }


def stamped(template, stamps):
    """``template`` with each place's value in it, as bytes. ``ValueError``
    if a place has no value, a value no place, or a value is not plain."""
    places = set(PLACE.findall(template))
    if places != set(stamps):
        raise ValueError(f"places and values differ: {sorted(places ^ set(stamps))}")
    for place, value in stamps.items():
        if not PLAIN.fullmatch(value):
            raise ValueError(f"{place}: {value!r} is not plain")
    return PLACE.sub(lambda place: stamps[place[1]], template).encode("ascii")


def main(argv, script, prog):
    """Write ``script`` for one release and its installer to ``--out``;
    ``prog`` is how the product's entry point is run, for usage."""
    parser = argparse.ArgumentParser(prog=prog)
    parser.add_argument("--release", required=True)
    parser.add_argument("--installer", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        stamps = values(script, args.release, args.installer.read_bytes())
        data = stamped(TEMPLATE.read_text(encoding="ascii"), stamps)
    except (OSError, ValueError) as error:
        parser.error(str(error))
    args.out.write_bytes(data)
    return 0
