"""Seam for secrets and key escrow; #2213 replaces this whole package.

Every caller stores and reads secrets (today, only the identity
provider's OAuth client secret) through ``put()`` and ``get()``, and the
setup wizard's escrow step reads ``escrow_keys()`` (facts about each
master key, never the key). Until #2213's encrypted credential store
exists, values sit in ``PlaintextSecretStub``, a deliberately named
plaintext table that never ships: #2213 must replace it and drop the
table, and the first Sync release (#2209) cannot happen before #2213.

Rules that hold now and after #2213: values are never logged, never
rendered back into a page (only whether one is set), and never included in
audit details. Only this module may import the stub model; a test fails if
any other module does.
"""

import hashlib
import shlex
from dataclasses import dataclass


def put(name: str, value: str) -> None:
    """Store (or replace) the secret called ``name``."""
    from .models import PlaintextSecretStub

    PlaintextSecretStub.objects.update_or_create(name=name, defaults={"value": value})


def get(name: str) -> str | None:
    """Return the secret called ``name``, or ``None`` if it is not set."""
    from .models import PlaintextSecretStub

    row = PlaintextSecretStub.objects.filter(name=name).first()
    return row.value if row else None


def is_set(name: str) -> bool:
    """Say whether a secret called ``name`` is stored, without reading it."""
    from .models import PlaintextSecretStub

    return PlaintextSecretStub.objects.filter(name=name).exists()


@dataclass(frozen=True)
class EscrowKey:
    """Where one master key lives and how to recognise it, never the key.

    The setup wizard's "Save the master key" step shows these facts and the
    host command that prints the key (Sync UI spec, "First-run setup
    wizard"): the key itself never passes through a browser.
    """

    key_id: str
    # The key file's path on the host, where the command below runs.
    path: str
    # A short digest that tells keys apart (``fingerprint_of``).
    fingerprint: str

    @property
    def command(self) -> str:
        """The host command that prints the key for the password manager."""
        return f"sudo cat {shlex.quote(self.path)}"


def fingerprint_of(key: bytes) -> str:
    """Return a short fingerprint of ``key``: 64 bits of its SHA-256, grouped.

    Enough to tell keys apart and to match a password-manager copy; it
    reveals nothing usable about the key.
    """
    digest = hashlib.sha256(key).hexdigest()[:16]
    return " ".join(digest[i : i + 4] for i in range(0, 16, 4))


def escrow_keys() -> list[EscrowKey]:
    """Return one ``EscrowKey`` for each master key to escrow.

    Returns ``[]`` until #2213 supplies the keyring loader; the setup
    wizard then says the master key arrives later and lets setup go on.
    #2213 must make the escrow step mandatory when this returns keys.
    """
    return []
