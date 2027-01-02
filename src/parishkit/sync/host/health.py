"""Whether Sync is well, by what it says itself: the one check of the installer's
``health`` and the updater's (the host-tooling spec, The first start, and the end).
"""

from parishkit.hosttools.output import shown
from parishkit.hosttools.supervise import said, status

from . import hostfiles

WHAT = "asking Sync whether it is well"


def problem(context, target, runs, ask, behind):
    """Why Sync is not well as the release ``target``, or None. What does not keep it
    from working is only said.

    ``runs`` is the image of the Sync that runs, if any. ``ask(what)`` asks it for
    ``/health`` and returns the ended call, whose last line is the answer: how often to
    ask one that is silent is the caller's. ``behind()`` is called if maintenance mode
    is on, in which Sync is well too: an update's own is to be on, and a repair's is
    not."""
    if runs is None:
        return "Sync does not run"
    if runs != target.image:
        return f"Sync runs the image {shown(runs)}, which is not that of {target.tag}"
    ended = ask(WHAT)
    if status(ended) != 0:
        return f"{WHAT} failed: {said(ended, 'it')}"
    last = (ended.output or b"").strip().rpartition(b"\n")[2]
    found = hostfiles.parsed(last, WHAT)
    if not isinstance(found, dict):
        found = {}
    if found.get("maintenance") is True:
        behind()
    if found.get("storage") == "warning":
        context.note(
            "Sync has little room left for its logs. After you sign in, its pages say "
            "more."
        )
    if found.get("database") is not True:  # Its settings cannot be read then either.
        return "Sync cannot use its database"
    if found.get("config_upgrades") != "ok":
        return "an upgrade of Sync's settings failed"
    if found.get("status") != "ok":  # A reason that only a later release knows.
        return "Sync says that it is not well"
    return None
