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

import contextlib
import logging
from dataclasses import dataclass

from django.db import connection, transaction
from django.urls import reverse
from django.utils.translation import gettext_lazy as _

from parishkit.stewardship.campaigns.go_live_sequencing import OPEN_STATES
from parishkit.stewardship.campaigns.production_models import (
    ProductionCleanupCancellation,
    ProductionTransitionRequest,
)
from parishkit.stewardship.observability import Event, emit_failure

from .go_live_prepare import standing

_GETTING_READY = _("Getting ready to go live.")
_WAITS = _("Going live waits for you.")
_PREPARE = ("go_live_prepare", _("Open Prepare"))
# Each state's title, line and the step to open: (URL name, link text), or
# None while the site works by itself. "stopping" and "sample" are this module's
# own; the others are Prepare's. "sample" takes its words from Confirm
# Production's problem (go_live_views.PROBLEMS), which Prepare shows whole:
# test_go_live_banner.py holds them together.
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
    "sample": (
        _("The sample test no longer shows what goes out."),
        _("Stop go-live, send a new sample test, then start go-live again."),
        _PREPARE,
    ),
}
_NO_TRYING = _("The Family form can't be tried meanwhile.")


@dataclass(frozen=True)
class GoLiveStep:
    """The notice as drawn: ``waits`` says that a person must act.

    ``url`` and ``label`` are the step to open, for an Administrator and
    only while it waits for one; ``state`` is a key of ``WORDS``.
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


def _with_sample(row, now, applied_id):
    """``standing`` with whether a new sample test is needed, or None.

    The notice is on every Admin page, so a comparison that fails is logged
    and must not take the page down, Stop go-live with it. In a view's
    transaction it gets a savepoint, so that transaction stays usable.
    """
    isolate = (
        transaction.atomic if connection.in_atomic_block else contextlib.nullcontext
    )
    try:
        with isolate():
            return standing(row, now, applied_id)
    except Exception as error:
        emit_failure(
            error,
            event=Event.REPORT_SHAPING_FAILED,
            level=logging.WARNING,
            name_class=True,
        )
        return None


def current(campaign, now, applied_id, *, admin):
    """The notice while ``campaign``'s go-live gate is closed, read now.

    The caller has read that the gate is closed, so its latest request is
    the go-live in progress. One whose stop was asked for is being stopped
    until the gate opens. ``applied_id`` is the configuration version in
    use: an Administrator reads as soon as a new sample test is needed
    (#4039), whatever else goes on. For anyone else it isn't compared.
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
        if stopped:
            state = "stopping"
        else:
            found = _with_sample(row, now, applied_id) if admin else None
            found = found or standing(row, now)
            state = "sample" if found.outdated else found.state
    return step(state, admin=admin)
