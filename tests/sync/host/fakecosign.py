"""The fake cosign: what ``SyncHost.run`` answers a cosign call with.

The host-tooling spec's Testing (The host boundary). It models the three
checks the installer makes of a release's image, the release workflow's
own (``release.verify_calls``), and nothing else: any other argument list
fails the test. ``signed`` holds what each image is signed and attested
with, as ``(kind, identity, issuer)``: ``SIGNATURE``, or an attestation's
type. Each call, in this order:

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
- a check that ``signed`` holds ends with 0, else with 1, each with
  cosign's words on standard error, the only output a quiet call keeps.

A reboot keeps nothing of it. Part of the fake host's harness, held to
the structural rules.
"""

from dataclasses import dataclass, field
from pathlib import PurePosixPath

from hosttools.fakeprogram import Outcome, ended

# The fakes' cosign: the bytes a run plants, downloads and pins.
BINARY = b"\x7fELF the fakes' cosign v3.1.6"
# The kind a signature is held as, and the attestations' types, the
# release workflow's (independent of ``release``'s, which a test holds to
# the workflow).
SIGNATURE = "signature"
TYPES = ("https://slsa.dev/provenance/v1", "https://spdx.dev/Document/v2.3")
# What cosign keeps under HOME: sigstore's trust root, from its TUF CDN.
CACHE = (".sigstore", "root", "tuf-repo-cdn.sigstore.dev", "root.json")


def check_of(argv):
    """The kind, identity, issuer and image of one of the three checks'
    argument lists; ``AssertionError`` for any other."""
    rest, kind = tuple(argv[1:]), None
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
    and the fake host's ``look`` (its ``stat``), ``place``, ``place_dir``
    and ``executed``."""

    look: object
    place: object
    place_dir: object
    executed: object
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
