"""Settings' ParishSoft section: which organization is the parish's (#2219).

The key is on the Credentials page, as every key is; the section shows its
state and links there. ``check`` asks ParishSoft which organizations the key
opens, and the administrator confirms one: nobody types a name, and nothing
is saved by asking. What ParishSoft said goes to the page and back signed
(``seal``), so that only what was shown can be confirmed, and only while the
same key is chosen.
"""

import logging
import threading
import time

from django.core import signing
from django.utils.module_loading import import_string

from parishkit.sync import inplace, maintenance
from parishkit.sync.core import changes, credentials_page
from parishkit.sync.core.models import CoreSettings
from parishkit.sync.modules import lookups, missing, references
from parishkit.sync.secrets import slots

from .base import Outcome, Section

LOGGER = logging.getLogger(__name__)
SLOT = (slots.CORE, "parishsoft")
# It loads a client library, so only a check imports it, as a lookup does.
READER = "parishkit.sync.modules.parishsoft.organizations"
KINDS = [name for name, kind in references.KINDS.items() if kind.where == "ParishSoft"]
SALT = "parishkit.sync.parishsoft-organizations"
GOOD_FOR = 600  # seconds from a check to its confirmation
NO_KEY = "The ParishSoft key can't be used now. Choose it again under Key."
ASKED = "ParishSoft is being asked already. Try again in a moment."
TOO_OLD = "That check is too old now. Check the connection again."
OTHER_KEY = "The key was changed after that check. Check the connection again."
_asking = threading.Lock()  # one check at a time holds a thread of the portal


class NotChecked(Exception):
    """A check that came to nothing, with the reason in Sync's words."""


def version() -> str:
    """The version of the organization as saved."""
    return inplace.fingerprint(saved())


def saved() -> tuple[int | None, str]:
    """The confirmed organization: its number, if there is one, and name."""
    settings = CoreSettings.load()
    return settings.parishsoft_organization_id, settings.parishsoft_organization


def seal(found: dict[int, str], key: str) -> str:
    """What ParishSoft said of the key with the mark ``key``, signed."""
    return signing.dumps([key, list(found.items())], salt=SALT)


def opened(sealed: str) -> tuple[dict[int, str], str]:
    """The organizations that ``seal`` put in, or why they don't count."""
    try:
        key, found = signing.loads(sealed, salt=SALT, max_age=GOOD_FOR)
    except signing.BadSignature:  # one too old is one of these
        return {}, TOO_OLD
    if key != slots.version(*SLOT):
        return {}, OTHER_KEY
    return dict(found), ""


def check(user, who: str) -> tuple[str, str]:
    """Ask ParishSoft for ``user`` which organizations the key opens. Returns
    the status line's words and the sealed answer, which is empty if there is
    nothing to confirm. Saves no organization, only that the key was checked,
    and for ``who`` a new name of the one that is confirmed. Raises
    ``NotChecked``."""
    if not _asking.acquire(blocking=False):
        raise NotChecked(ASKED)
    try:
        before = slots.version(*SLOT)
        with lookups.quiet():
            key = slots.value_for_lookup(user, *SLOT)
            found = import_string(READER)(key, time.monotonic() + lookups.SECONDS)
    except slots.SlotUnavailable:
        raise NotChecked(NO_KEY) from None
    except lookups.TimedOut:
        words = f"ParishSoft didn't answer within {lookups.SECONDS} seconds."
        LOGGER.info("Checked the ParishSoft connection: %s", words)
        raise NotChecked(f"{words} Nothing was changed.") from None
    except lookups.Failed as error:
        LOGGER.info("Checked the ParishSoft connection: %s", error.words)
        raise NotChecked(error.words) from None
    except Exception as error:  # its words could hold the key
        LOGGER.info(
            "Checked the ParishSoft connection: failed with %s", type(error).__name__
        )
        raise NotChecked(lookups.BROKEN) from None
    finally:
        _asking.release()
    LOGGER.info(
        "Checked the ParishSoft connection: the key opens %s organization(s).",
        len(found),
    )
    if slots.version(*SLOT) != before:
        raise NotChecked(OTHER_KEY)
    if maintenance.active():  # one that began while ParishSoft was asked
        raise NotChecked(lookups.UPDATING)
    renamed = changes.note_parishsoft_check(found, before, actor=who)
    number, _ = saved()
    if number in found:
        words = f"Connected. The key opens {found[number]}."
        if renamed:
            words += " That is its new name at ParishSoft, and Sync has it now."
        # Of several, another may be the right one after all.
        return words, seal(found, before) if len(found) > 1 else ""
    return "ParishSoft answered. Nothing is saved yet.", seal(found, before)


def context(request, form: dict) -> dict:
    """The key's state, the organization, and what a check found."""
    status = slots.status(*SLOT)
    owned = slots.Owned(
        slots.CORE, slots.CORE_LABEL, True, "", slots.CORE_SLOTS[SLOT[1]]
    )
    number, name = saved()
    posted = form["posted"] or {}
    sealed = form["found"] or posted.get("found", "")
    found, _ = opened(sealed) if sealed else ({}, "")
    chosen = posted.get("organization", str(number or ""))
    other = bool(number and found and number not in found)
    usable = status.state in (slots.VALID, slots.EXPIRING_SOON)
    checked = CoreSettings.load().parishsoft_checked_key == slots.version(*SLOT)
    return {
        "key": {
            "credential": status.credential,
            # "Valid" says only that Sync can read the key. Beside a check that
            # ParishSoft refused, it would say the opposite.
            "badge": status.state != slots.VALID
            and credentials_page.status_badge(status),
            # That no check passed is this section's own matter.
            "notes": [
                note
                for note in credentials_page.status_notes(owned, status)
                if note != "Not checked"
            ],
            "url": slots.binding_url(*SLOT),
            "usable": usable,
            # Without an organization the page asks for a check anyway.
            "unchecked": bool(number) and usable and not checked,
        },
        "organization": {"number": number, "name": name},
        "sealed": sealed if found else "",
        "found": [
            {"number": each, "name": title, "checked": str(each) == chosen}
            for each, title in sorted(
                found.items(), key=lambda item: item[1].casefold()
            )
        ],
        "other": other,
        # Of the confirmed one, which whatever can be chosen here would replace.
        "in_use": len(missing.in_use(KINDS)) if number and found else 0,
        "organization_error": form["errors"].get("organization", ""),
    }


def save(posted, who: str) -> Outcome:
    """Confirm one of the organizations that the last check found."""
    found, wrong = opened(posted.get("found", ""))
    if wrong:
        return {"check": wrong}, ""
    chosen = {str(number): number for number in found}.get(
        posted.get("organization", "")
    )
    if chosen is None:
        return {"organization": "Choose your parish."}, ""
    changes.set_organization(chosen, found[chosen], actor=who)
    return {}, f"Saved. Sync reads the records of {found[chosen]}."


SECTION = Section(
    slug="parishsoft",
    title="ParishSoft",
    page="sync/settings_page_parishsoft.html",
    keys=(
        "parishsoft_connection",
        "parishsoft_organization_id",
        "parishsoft_organization",
        "parishsoft_checked_key",
    ),
    region="parishsoft-region",
    template="sync/settings_parishsoft.html",
    version=version,
    # ``found`` has no error of its own: it comes back with the choice.
    field_ids={"organization": "s-organization", "found": "s-organization"},
    shown=("organization", "found"),
    context=context,
    save=save,
)
