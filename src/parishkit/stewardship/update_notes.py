"""What Home and System health say of the update settings that the server's
updater goes by (*Proposed, #3214*; the admin-portal spec, "Home page").

It rests on what the updater's last run reported (``update_status``), so it says
when that was. But whether off-site backup copies are set up (*Proposed, #4014*)
is the portal's own fact (``system_health.offsite_set_up``), true now. An updater
that reports no settings gives nothing: these pages never say that updates are on.
"""

from datetime import datetime
from typing import NamedTuple

from django.utils.translation import gettext_lazy as _

from . import update_policy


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


class Fault(NamedTuple):
    """Saved settings that the updater can't use (*Proposed, #4058*), in the words
    of every page that says so: ``title`` and ``effect``, what the server does
    instead; ``do``, what an Administrator can do, "" for nothing; and ``ask_it``,
    what is left for the IT person. ``kind`` is "settings_copy" when the updater
    goes by its last good copy, a warning, or "settings_barred" when it has none
    and so installs nothing, an error (``level``). ``at`` is when it last looked."""

    kind: str
    at: datetime
    title: str
    effect: str
    do: str
    ask_it: str

    @property
    def level(self):
        """The level of the notice, as a word of status-lead.html."""
        return "error" if self.kind == "settings_barred" else "warning"


NOT_USABLE = _("The server can’t use the saved update settings")
GONE = _("The saved update settings are gone")
NOT_FOUND = _("The saved update settings can’t be read or found")
EFFECTS = {
    "settings_copy": _("The server goes by the last ones that worked."),
    "settings_barred": _("The server installs no updates, not even security fixes."),
}
SAVE_THERE = _("Save good settings on Updates.")
SAVE_HERE = _("Save good settings below.")
# What is left for the IT person: after a save; when the site itself finds nothing
# wrong with the file; when a newer release's form is not replaced here; and when
# the site can't write in the folder. Short, as the state line of Updates keeps
# room for the longest (UI-R-011).
COMES_BACK = _("If this comes back, the update log on the server says why.")
SEE_LOG = _("The update log on the server says why.")
NEWER = _("A newer version saved them. Update this site, or write them again.")
FOLDER = _("Follow “The update policy” in the deployment guide.")


def settings_fault(updates, saved, ready, *, here=False):
    """The ``Fault`` of settings the updater can't use, or None: the one place that
    decides it, for every page (P-9 of the host-tooling spec). ``saved`` is the
    file as it is now (``update_policy.read``) and ``ready`` whether a save can
    replace it (``update_policy.writable``). ``here`` is for the page with the
    form.

    The updater reports its default both for settings it can't use and for ones
    that nobody ever saved, which is how every server starts; ``InUse.barred``
    tells the two apart. A file that is no good now, beside the default, will bar
    it at its next look. A good file saved since the updater's last look is no
    fault: it is not read yet. Nor is one beside a default that is not barred,
    whatever its time: a file moved there by hand keeps its older one, and the
    updater would have been barred if it had refused it. (Accepted: one dated
    ahead, by a clock since put back, hides the fault until the clock is past that
    time.)

    A save replaces whatever is wrong with the file itself, or a missing one. It
    can't put right the folder, replace a newer release's form, or help where this
    site reads a good file that the updater still refuses."""
    in_use = updates.in_use
    if in_use is None or in_use.source == "file":
        return None
    if saved.settings is not None and saved.saved_at > in_use.read_at:
        return None
    unbarred = in_use.source == "default" and not in_use.barred
    if unbarred and saved.state in {update_policy.KNOWN, update_policy.MISSING}:
        return None
    kind = "settings_barred" if in_use.source == "default" else "settings_copy"
    do = ""
    if saved.state == update_policy.KNOWN:
        ask_it = SEE_LOG
    elif saved.state == update_policy.NEWER:
        ask_it = NEWER
    elif ready and not saved.untrusted:
        do, ask_it = (SAVE_HERE if here else SAVE_THERE), COMES_BACK
    else:
        ask_it = FOLDER
    title = NOT_USABLE
    if saved.state == update_policy.MISSING:
        # Without its folder this site can't tell whether the file is there.
        title = GONE if ready else NOT_FOUND
    return Fault(kind, in_use.read_at, title, EFFECTS[kind], do, ask_it)


# The troubles beside which a person may not be able to install either.
DOUBTFUL = frozenset({"stale", "stopped", "unanswered"})


class NewVersion(NamedTuple):
    """The version that waits: ``kind`` is "ready" (a person can install it
    now; nothing does by itself), "found" (nothing installs it by itself, and
    a person may not be able to) or "young" (it is installed by itself, but not
    yet). ``at`` is when it was found, or for "young" until when it is not
    installed."""

    kind: str
    version: str
    at: datetime


def new_version(updates, chosen, offsite_set_up):
    """The ``NewVersion`` to name, or None: the one place that decides it, for
    every page (P-21 of the host-tooling spec). ``updates`` is an
    ``update_status.Updates`` with the ``trouble`` that Home says
    (``home_facts``), ``chosen`` what ``choice`` gave, and ``offsite_set_up``
    as there: without the copies the updater refuses a person's run too,
    whatever else somebody chose.

    It is a fact beside ``chosen``, never something to act on. So none is named:

    - while an update waits for a person, who must settle that first;
    - with checks off: the server would not learn that it was withdrawn;
    - where the server installs updates by itself: it takes the version at its
      next turn, or a trouble says why not. Only until when a young one waits
      is said, and not beside a trouble that says nothing is installed; a
      failed update's says that of its own version alone;
    - a young one while nothing is installed by itself: its age then changes
      nothing, and it is not verified yet. It is named once it is old enough.

    It is only "found", not "ready", beside a trouble that makes that doubtful
    (``DOUBTFUL``): it may have been withdrawn since the last check that worked,
    or be the very one refused, or the same busy check would stop a person.

    One that failed here, that a person went back from or that runs is never
    in ``updates.available``."""
    found = updates.available
    trouble = updates.trouble.kind if updates.trouble else None
    if found is None or trouble == "held":
        return None
    if chosen is None:
        if found.not_before is None or trouble not in (None, "failed"):
            return None
        return NewVersion("young", found.version, found.not_before)
    if chosen.kind == "off" or found.not_before is not None:
        return None
    ready = offsite_set_up and trouble not in DOUBTFUL
    return NewVersion("ready" if ready else "found", found.version, found.found)


def home_facts(updates, saved, offsite_set_up, ready):
    """Home's values about updates: ``updates``, whose ``trouble`` is the one line
    Home says, the ``update_choice``, the ``new_version`` and the
    ``settings_fault`` (whose ``saved`` and ``ready`` are given). System health
    takes the last three from here too, so that the pages agree.

    Settings that cannot be used come after most other troubles, but not after a
    failed update, whose mark can stay for weeks and must not hide them. When they
    bar every update, nor do they after one put off or unanswered: those marks stay
    too while nothing is tried, and say that the server tries again. They stay out
    of ``troubles``, by which the alerts go."""
    trouble, fault = updates.trouble, settings_fault(updates, saved, ready)
    yields = {"failed"}
    if fault and fault.kind == "settings_barred":
        yields |= {"put_off", "unanswered"}
    if fault and (trouble is None or trouble.kind in yields):
        trouble = fault
    updates = updates._replace(trouble=trouble)
    chosen = choice(updates, offsite_set_up)
    return {
        "updates": updates,
        "update_choice": chosen,
        "new_version": new_version(updates, chosen, offsite_set_up),
        "settings_fault": fault,
    }
