"""Settings' Administrators section: who can sign in.

Its changes are row actions and Add, each with an address of its own
(``core/settings_page.py``), so the page itself has no Save.
"""

from parishkit.sync import inplace
from parishkit.sync.accounts import changes
from parishkit.sync.accounts.models import AllowlistEntry
from parishkit.sync.accounts.words import address_words

from .base import Section, me


def version() -> str:
    """The version of the list: which addresses are on it (a first
    sign-in's binding is not a change to it)."""
    return inplace.fingerprint(changes.saved_allowlist())


def context(request, form: dict) -> dict:
    """The table's rows, and the address typed in Add but not added yet."""
    entries = list(AllowlistEntry.objects.order_by("address"))
    mine = me(request)
    return {
        "admins": [
            {"entry": entry, "me": mine is not None and entry.pk == mine.pk}
            for entry in entries
        ],
        "last": len(entries) == 1,
        "words": address_words(),
        "address": (form["posted"] or {}).get("address", form["draft"]),
    }


SECTION = Section(
    slug="administrators",
    title="Administrators",
    page="sync/settings_page_administrators.html",
    keys=("administrators",),
    region="admins-region",
    template="sync/settings_admins.html",
    version=version,
    field_ids={"address": "s-admin-address"},
    shown=("address",),
    context=context,
)
