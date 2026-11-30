"""Seam for secrets and key escrow; #2213 replaces this whole package.

Every caller stores and reads secrets (today, only the identity
provider's OAuth client secret) through ``put()`` and ``get()``, and the
setup wizard's escrow step reads ``escrow_keys()``. Until #2213's
encrypted credential store exists, values sit in ``PlaintextSecretStub``,
a deliberately named plaintext table that never ships: #2213 must replace
it and drop the table, and the first Sync release (#2209) cannot happen
before #2213.

Rules that hold now and after #2213: values are never logged, never
rendered back into a page (only whether one is set), and never included in
audit details. Only this module may import the stub model; a test fails if
any other module does.
"""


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


def escrow_keys() -> list[tuple[str, str]]:
    """Return ``(key_id, displayable key)`` for each master key to escrow.

    Returns ``[]`` until #2213 supplies the keyring loader; the setup
    wizard then says escrow is not available yet. #2213 must make the
    escrow step mandatory when this returns keys.
    """
    return []
