"""The fake cosign: what a product's fake host answers a cosign call with.

The host-tooling spec's Testing (The host boundary). It models the three
checks a tool makes of a release's image, the release workflow's own
(``cosign.verify_calls``), and its check of a release asset against its
build-provenance bundle (``cosign.verify_blob_call``, #3526), and nothing
else: any other argument list fails the test. ``signed`` holds what each
image is signed and attested with, as ``(kind, identity, issuer)``:
``SIGNATURE``, or an attestation's type. An asset's bundle is a fake one
(``bundle``): the asset's sha256 and the identity and issuer it attests,
which the check reads back from the files at the paths it is given
(``read``, the fake host's) and compares, as cosign compares a real
bundle's subject and certificate. Each call, in this order:

- the bytes it runs (``SyncHost.executed``: the held descriptor's file)
  must be ``binary``, the fakes' cosign, or it ends with 126, as a
  swapped program would fail;
- the next of ``scripted``, a test's ``Outcome``, takes the call if any
  is left;
- its ``HOME`` must be in its environment, a directory of root's, 0700,
  or it ends with 1. That is the harness holding the installer to its
  own rule (7.2-Q6), not cosign's behaviour: the real cosign makes a
  missing ``HOME`` path itself (``MkdirAll``), and the words are the
  harness's;
- it writes sigstore's trust root under ``HOME`` (``CACHE``), as cosign
  does, through ``place_dir`` and ``place``, as another program would:
  root's directories 0755 and file 0644, the modes cosign's own code
  most likely gives them under root's umask, so nothing may lean on
  cosign's directories being 0700;
- a call that is not quiet is stopped for its output, as an SBOM's
  would stop it (R-PROC-22);
- a check that ``signed`` holds, or an asset whose bundle attests its
  sha256 for that identity and issuer, ends with 0, else with 1, each
  with cosign's words on standard error, the only output a quiet call
  keeps.

A reboot keeps nothing of it. Part of the fake host's harness, held to
the structural rules.
"""

import hashlib
import json
from dataclasses import dataclass, field
from pathlib import PurePosixPath

from .fakeprogram import Outcome, ended

# The fakes' cosign: the bytes a run plants, downloads and pins.
BINARY = b"\x7fELF the fakes' cosign v3.1.6"
# The kind a signature is held as, and the attestations' types, the
# release workflow's (independent of ``release``'s, which a test holds to
# the workflow).
SIGNATURE = "signature"
TYPES = ("https://slsa.dev/provenance/v1", "https://spdx.dev/Document/v2.3")
# What cosign keeps under HOME: sigstore's trust root, from its TUF CDN.
CACHE = (".sigstore", "root", "tuf-repo-cdn.sigstore.dev", "root.json")


# The kind an asset's check is held as.
BLOB = "blob"


def bundle(asset, identity, issuer="https://token.actions.githubusercontent.com"):
    """A fake build-provenance bundle of the bytes ``asset``, attested
    for ``identity`` and ``issuer`` (GitHub Actions' by default)."""
    fields = {
        "sha256": hashlib.sha256(asset).hexdigest(),
        "identity": identity,
        "issuer": issuer,
    }
    return json.dumps(fields).encode()


def blob_of(argv):
    """The bundle's path, identity, issuer and asset's path of an asset's
    check, as ``cosign.verify_blob_call`` makes it; ``AssertionError`` for
    any other argument list of that command."""
    rest = tuple(argv[1:])
    if not (
        len(rest) == 10
        and rest[:2] == ("verify-blob-attestation", "--bundle")
        and rest[3:5] == ("--type", TYPES[0])
        and rest[5] == "--certificate-identity"
        and rest[7] == "--certificate-oidc-issuer"
    ):
        raise AssertionError(f"the fake cosign does not model: cosign {rest}")
    return rest[2], rest[6], rest[8], rest[9]


def check_of(argv):
    """The kind, identity, issuer and image of one of the three checks'
    argument lists, or of an asset's check (``BLOB``, its asset's path
    for the image); ``AssertionError`` for any other."""
    rest, kind = tuple(argv[1:]), None
    if rest[:1] == ("verify-blob-attestation",):
        _, identity, issuer, asset = blob_of(argv)
        return BLOB, identity, issuer, asset
    if rest[:1] == ("verify",):
        kind, rest = SIGNATURE, rest[1:]
    elif (
        rest[:2] == ("verify-attestation", "--type")
        and len(rest) > 2
        and rest[2] in TYPES
    ):
        kind, rest = rest[2], rest[3:]
    if kind is None or not (
        len(rest) == 5
        and rest[0] == "--certificate-identity"
        and rest[2] == "--certificate-oidc-issuer"
    ):
        raise AssertionError(f"the fake cosign does not model: cosign {rest}")
    return kind, rest[1], rest[3], rest[4]


@dataclass
class FakeCosign:
    """What each image is signed with, the scripted ends, the calls made,
    and the fake host's ``look`` (its ``stat``), ``place``, ``place_dir``,
    ``executed`` and ``read`` (only an asset's check reads a file)."""

    look: object
    place: object
    place_dir: object
    executed: object
    read: object = None
    binary: bytes = BINARY
    signed: dict = field(default_factory=dict)
    scripted: list = field(default_factory=list)
    calls: list = field(default_factory=list)

    def __call__(self, argv, call):
        """Answer one check, as the module says."""
        self.calls.append(tuple(argv))
        kind, identity, issuer, image = check_of(argv)
        if self.executed(call) != self.binary:
            said = f"{argv[0]}: cannot execute: not the fakes' cosign\n"
            return ended(Outcome(126, said.encode()), call)
        if self.scripted:
            return ended(self.scripted.pop(0), call)
        home = dict(call.env).get("HOME")
        if home is None or self.look(home) != ("dir", 0o700, 0, 0):
            # The harness's words, not cosign's (see above).
            said = f"fake cosign: $HOME ({home}) is not root's alone, 0700\n"
            return ended(Outcome(1, said.encode()), call)
        self.write_cache(PurePosixPath(home))
        if not call.quiet:
            return ended(Outcome(overflowed=True), call)
        if kind == BLOB:
            return ended(self.blob(argv), call)
        if (kind, identity, issuer) in self.signed.get(image, set()):
            said = (
                f"\nVerification for {image} --\nThe following checks were "
                "performed on each of these signatures:\n"
                "  - The cosign claims were validated\n"
            )
            return ended(Outcome(0, said.encode()), call)
        found = "signatures" if kind == SIGNATURE else "attestations"
        why = f"no matching {found}: none of the expected identities matched"
        said = f"Error: {why}\nmain.go:74: error during command execution: {why}\n"
        return ended(Outcome(1, said.encode()), call)

    def blob(self, argv):
        """An asset's check: 0 when its bundle (``bundle``) attests the
        asset's sha256 for the identity and issuer asked for, else 1 in
        cosign's words; a file that is not there is cosign's error too."""
        bundled, identity, issuer, asset = blob_of(argv)
        found, data = self.read(PurePosixPath(bundled)), self.read(PurePosixPath(asset))
        try:
            attested = json.loads(found) if found is not None else None
        except ValueError:
            attested = None
        if not isinstance(attested, dict) or data is None:
            said = f"Error: could not read the bundle {bundled} or the asset {asset}\n"
            return Outcome(1, said.encode())
        if attested.get("sha256") != hashlib.sha256(data).hexdigest():
            why = "none of the attestations matched the subject's digest"
        elif (attested.get("identity"), attested.get("issuer")) != (identity, issuer):
            why = "no matching attestations: none of the expected identities matched"
        else:
            return Outcome(0, b"Verified OK\n")
        said = f"Error: {why}\nmain.go:74: error during command execution: {why}\n"
        return Outcome(1, said.encode())

    def write_cache(self, home):
        """Write sigstore's trust root under ``home``, as cosign does: its
        directories made if missing, root's 0755, the file root's 0644,
        written over in place if there."""
        path = home
        for name in CACHE[:-1]:
            path = path / name
            if self.look(path) is None:
                self.place_dir(path, mode=0o755)
        self.place(path / CACHE[-1], b'{"signed": {}}\n', mode=0o644, truncate=True)
