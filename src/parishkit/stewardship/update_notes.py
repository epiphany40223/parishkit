"""What Home and System health say of the update settings that the server's
updater goes by (*Proposed, #3214*; the admin-portal spec, "Home page").

It rests on what the updater's last run reported (``update_status``), so it says
when that was. But whether off-site backup copies are set up (*Proposed, #4014*)
is the portal's own fact (``system_health.offsite_set_up``), true now. An updater
that reports no settings gives nothing: these pages never say that updates are on.
"""

from datetime import datetime
from typing import NamedTuple

from . import update_policy
from .update_status import Trouble


class Choice(NamedTuple):
    """Why the server installs no update by itself: ``kind`` is "off" (it does
    not even look for one), "reporting" (it looks, and installs none) or "held"
    (the campaign hold); or, though its settings install them, "offsite": it
    refuses every one until off-site backup copies are set up (P-8 of the
    host-tooling spec). ``at`` is when the updater last went by its settings; it
    is not shown for "offsite", which is the portal's own fact, true now."""

    kind: str
    at: datetime


def choice(updates, offsite_set_up):
    """The ``Choice`` in force by ``update_status.Updates``, or None.
    ``offsite_set_up`` is whether off-site backup copies are.

    One alone, the one that stops the most: with checks off nothing is there to
    install or hold, and with installing off, ending the hold installs nothing.
    The copies come last: setting them up changes nothing while somebody chose
    that no update goes in.
    Checks turned off are known by ``allowed``, as an older updater tells them
    too; settings that say otherwise than ``allowed`` say nothing here."""
    if updates.state != "known":
        return None
    if updates.allowed is None:
        return Choice("off", updates.checked)
    in_use = updates.in_use
    if in_use is None or not in_use.settings.check:
        return None
    if not in_use.settings.install:
        return Choice("reporting", in_use.read_at)
    if in_use.settings.campaign_hold:
        return Choice("held", in_use.read_at)
    return None if offsite_set_up else Choice("offsite", in_use.read_at)


def unused(updates, saved):
    """The ``Trouble`` of settings the updater cannot use, or None: "settings_copy"
    when it goes by its last good copy, "settings_barred" when it has none and so
    installs nothing (P-9 of the host-tooling spec). ``saved`` is the file as it is
    now (``update_policy.read``).

    The updater reports its default both for a damaged file and for one that
    nobody ever wrote, which is how every server starts; so with the default a file
    must be there. (One that is gone while its copy is damaged is thus not told.) A
    good file saved since the updater's last run is no fault: it is not read yet.
    (Accepted: one dated ahead, by a clock since put back, hides the fault until
    the clock is past that time.)"""
    in_use = updates.in_use
    if in_use is None or in_use.source == "file":
        return None
    if saved.settings is not None and saved.saved_at > in_use.read_at:
        return None
    if in_use.source != "default":
        return Trouble("settings_copy", in_use.read_at)
    if saved.state == update_policy.MISSING:
        return None
    return Trouble("settings_barred", in_use.read_at)


def home_facts(updates, saved, offsite_set_up):
    """Home's values about updates: ``updates``, whose ``trouble`` is the one line
    Home says, and the ``update_choice``.

    Settings that cannot be used come after most other troubles, but not after a
    failed update, whose mark can stay for weeks and must not hide them. When they
    bar every update, nor do they after one put off or unanswered: those marks stay
    too while nothing is tried, and say that the server tries again. They stay out
    of ``troubles``, by which the alerts go."""
    trouble, fault = updates.trouble, unused(updates, saved)
    yields = {"failed"}
    if fault and fault.kind == "settings_barred":
        yields |= {"put_off", "unanswered"}
    if fault and (trouble is None or trouble.kind in yields):
        trouble = fault
    return {
        "updates": updates._replace(trouble=trouble),
        "update_choice": choice(updates, offsite_set_up),
    }
