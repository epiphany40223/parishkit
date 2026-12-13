"""The answers a page was drawn with, checked on its in-place reads (#3151).

A page that shows Family answers reads the answers that count now
(``response_dashboard.counted_now``): a Testing rehearsal's while the site is
in Testing mode with one, the live ones otherwise. A page drawn once and
then updated in place (the Family hub: tab panels fetched when first chosen,
the Timeline table's periodic re-read, a row action's redraw, a review
region's check) must not draw one scope's records into a page drawn with
the other: go-live, say, ends the rehearsal while the hub is open, and its
Testing notice stays above the tabs.

So the page names its scope once, in its head (``token``, drawn by the
Admin bases as ``<meta name="parishkit-answers">`` from the context's
``answers_scope``), and ``ui-v1.js`` sends that name with every in-place
read (``HEADER``). The view compares it with the scope it reads now
(``check``) and, when they differ, answers with ``refusal`` before
reading anything: 410, which the page script already treats as final, with
``HEADER`` on the answer to tell it from any other refusal. A fetched tab
panel, a row action's redraw or a table's filter, sort or page choice then
loads the page again, drawn in the current scope; a periodic re-read or a
review check stops and asks for a reload. An export sends the name too, and
is refused with a 409, so a page drawn in Testing never downloads a
Production file, nor the other way round. A full page load sends no name, so
it is always drawn.
"""

import hashlib

from .security import private_response

# The request header an in-place read carries (ui-v1.js ANSWERS_HEADER).
HEADER = "X-ParishKit-Answers"


def token(scope):
    """A short, opaque name of ``scope`` (a ``ResponseScope``) for the page.

    The mode and rehearsal epoch decide it, so a new rehearsal is a new
    scope too; the epoch's id is digested, so the page carries no record id.
    """
    named = f"{scope.mode}:{scope.rehearsal_epoch_id or ''}"
    return hashlib.sha256(named.encode()).hexdigest()[:16]


class AnswersChanged(Exception):
    """An in-place read's page was drawn with other answers than count now."""


def refuse_decision(scope):
    """Refuse a decision posted while Testing answers count (a 403, #3151).

    For a worklist whose items are not records of their own answers
    (Limitations names them by DUIDs, and a Testing Additional information
    request is no stored item), so its service can't tell a Testing item
    from a live one. The page offers no decision then, so only a forged or
    stale post meets this, and nothing is read or recorded.
    """
    if scope.mode == "testing":
        raise PermissionError("Testing answers can't be reviewed yet.")


def check(request, scope):
    """Raise ``AnswersChanged`` if an in-place read names another scope.

    Only a read that sends the header is compared: a full page load (or a
    page drawn before the header existed) is drawn in the current scope.
    The view answers the exception with ``refusal``.
    """
    drawn = request.headers.get(HEADER)
    if drawn is not None and drawn != token(scope):
        raise AnswersChanged("The page was drawn with other answers.")


def refusal(*, export=False):
    """The answer to a read whose page was drawn with other answers: 410.

    ``HEADER`` marks it, so the page script loads the page again instead of
    showing this line of text as the page. An ``export`` is a 409, as a
    directory export of an ended rehearsal is: no file is made, and the
    export row says these words (``ui-v1.js`` exportRefusal).
    """
    response = private_response(
        "The answers shown on this page changed (Testing or Production), so "
        "nothing was exported. Reload the page.\n"
        if export
        else "The answers shown on this page changed (Testing or Production). "
        "Reload the page.\n",
        status=409 if export else 410,
    )
    response[HEADER] = "changed"
    return response
