"""The page-wide going-live notice (#4019): where going live stands, in words.

From Start go-live until Production is confirmed, or a stop has finished,
every Admin page says so. Most of that time the site works by itself, but it
always ends by waiting for an Administrator, and Production never goes out
without them. So the notice says which of the two it is now, and links the
step that waits only while one does. The rule is Prepare's own
(``go_live_prepare.standing``); this module only words it, reads without a
lock and grants nothing.

Staff and Ministry leaders cannot act on it: they read what it means for
them, that the Family form can't be tried meanwhile, and get no link.
"""

from dataclasses import dataclass

from django.urls import reverse
from django.utils.translation import gettext_lazy as _

from parishkit.stewardship.campaigns.go_live_sequencing import OPEN_STATES
from parishkit.stewardship.campaigns.production_models import (
    ProductionCleanupCancellation,
    ProductionTransitionRequest,
)

from .go_live_prepare import standing

_GETTING_READY = _("Getting ready to go live.")
_WAITS = _("Going live waits for you.")
_PREPARE = ("go_live_prepare", _("Open Prepare"))
# Each state's title, line and the step to open: (URL name, link text), or
# None while the site works by itself. "stopping" is this module's own; the
# others are Prepare's.
WORDS = {
    "running": (
        _GETTING_READY,
        _("The site does this by itself, then waits for you to confirm Production."),
        None,
    ),
    "stopping": (
        _("Going live is being stopped."),
        _("The site does this by itself."),
        None,
    ),
    "ready": (
        _WAITS,
        _("Nothing reaches Families until you confirm Production."),
        ("go_live_confirm", _("Confirm Production")),
    ),
    "again": (_WAITS, _("It needs a new ParishSoft refresh."), _PREPARE),
    "failed": (_WAITS, _("Deleting the Testing data failed."), _PREPARE),
    "closed": (
        _("Going live can't finish."),
        _("The campaign has ended: stop go-live, then review its dates."),
        _PREPARE,
    ),
}
_NO_TRYING = _("The Family form can't be tried meanwhile.")


@dataclass(frozen=True)
class GoLiveStep:
    """The notice as drawn: ``waits`` says that a person must act.

    ``url`` and ``label`` are the step to open, for an Administrator and
    only while it waits for one; ``state`` is Prepare's, or "stopping".
    """

    state: str
    title: str
    line: str
    waits: bool
    url: str | None = None
    label: str | None = None


def step(state, *, admin):
    """The notice for ``state``, for an Administrator or anyone else."""
    title, line, link = WORDS[state]
    if not admin:
        if link:
            title = _("Going live waits for an Administrator.")
        return GoLiveStep(state, title, _NO_TRYING, bool(link))
    if link is None:
        return GoLiveStep(state, title, line, False)
    return GoLiveStep(state, title, line, True, reverse(f"admin:{link[0]}"), link[1])


def current(campaign, now, *, admin):
    """The notice while ``campaign``'s go-live gate is closed, read now.

    The caller has read that the gate is closed, so its latest request is
    the go-live in progress. One whose stop was asked for is being stopped
    until the gate opens.
    """
    row = (
        ProductionTransitionRequest.objects.select_related(
            "campaign__active_configuration"
        )
        .filter(campaign_id=campaign.pk)
        .order_by("-created_at", "-id")
        .first()
    )
    state = "running"
    if row is not None and row.state in OPEN_STATES:
        stopped = ProductionCleanupCancellation.objects.filter(request=row).exists()
        state = "stopping" if stopped else standing(row, now).state
    return step(state, admin=admin)
