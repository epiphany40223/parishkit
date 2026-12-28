"""Admin-only, read-only Mail queue page and its polled status (#1562, #413).

The page counts every email still waiting to go out, of every kind
(``mail_queue``), and follows the Family send in progress
(``send_progress``) in its Family send panel, or says that none is and
summarises the most recent one; it replaced the Family email progress page.
While the system is available, live-status-v1.js re-reads the status
fragment every few seconds, so a send that starts while the page is open
appears by itself. Neither read takes the global work-order lock: the counts
are read in ``read_transaction``, so watching the launch send never slows it
down. The page records one audited view; the fragment, polled for as long as
the page is open, records none and never renews the Admin's idle time.

Stop this send's steps (#531) and Send to the rest's (#2546) post to the
page itself (``_act``), which answers with the page so ui-v1.js swaps its
``#send-stop`` region in place.
"""

from django.core import signing
from django.db import DatabaseError, IntegrityError, transaction
from django.http import HttpResponse
from django.shortcuts import render
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils.translation import gettext as _
from django.views.decorators.http import require_http_methods, require_safe

from parishkit.stewardship.accounts.authentication import runtime
from parishkit.stewardship.accounts.role_refusal import SHARED_REFUSALS
from parishkit.stewardship.accounts.role_refusal import response as role_response
from parishkit.stewardship.accounts.runtime_models import SystemConfiguration
from parishkit.stewardship.audit.schemas import Action, ActorKind, Outcome
from parishkit.stewardship.audit.services import record_action
from parishkit.stewardship.campaigns.work_locks import read_transaction
from parishkit.stewardship.storage import StaleRecordError
from parishkit.stewardship.web.contracts import ErrorCode, filters
from parishkit.stewardship.web.refusals import refusal_text, refused_step
from parishkit.stewardship.web.stat_tiles import tile

from .delivery_metadata import other_mode
from .delivery_reads import read_sending_holds
from .delivery_views import UNAVAILABLE, _database_error, _error, _principal
from .ownership import database_now
from .send_progress import PREPARATION_FAILED
from .send_reads import audited_count, read_mail_queue

# How often an open page re-reads the status while emails remain, in ms.
POLL_MILLISECONDS = 5000
# How long an open page keeps checking without anything changing, in ms: the
# limit restarts whenever a check brings new counts, so a page opened up to
# an hour before a send keeps following it to the end.
GIVE_UP_MILLISECONDS = 3 * 60 * 60 * 1000


def _announcement(sent, preparation=None):
    """The short sentence screen readers hear when the coarse status changes.

    ``preparation`` is go-live's unfinished mail preparation (#3724), said
    whenever the panel says it.
    """
    if preparation == PREPARATION_FAILED:
        return _("Preparing mail failed.")
    if preparation and (sent is None or not sent.active):
        return _("Preparing mail after going live.")
    if sent is None:
        return ""
    if not sent.active:
        return _("No Family email send is in progress.")
    if sent.paused:
        return _("Family email send paused.")
    if sent.counts.held:
        return _("Family email send held.")
    if preparation:
        return _("Preparing mail after going live.")
    if sent.percent is None:
        return _("Family email send in progress; the total is not known yet.")
    return _("Family email send in progress, %(percent)s%% done.") % {
        "percent": sent.percent // 25 * 25
    }


def _paused_line(queue, paused):
    """Paused's explanation: whether the current mode's email is paused now.

    ``paused`` is the current campaign's pause, which holds Testing email in
    Testing (#531) and live email in Production. It is drawn on every read,
    so the tile never changes height when the pause starts or ends.
    """
    if queue.mode != "production":
        return (
            _("Testing email is paused") if paused else _("Testing email is not paused")
        )
    return _("Live delivery is paused") if paused else _("Live delivery is not paused")


def _tiles(queue, paused):
    """The Mail queue's four headline figures (ui-conventions "Stat tiles")."""
    return (
        tile("queued", _("Queued"), queue.column("queued")),
        tile("sending", _("Sending now"), queue.column("sending")),
        tile("retry-wait", _("Waiting to retry"), queue.column("retry_wait")),
        tile(
            "paused",
            _("Paused"),
            queue.column("paused"),
            details=(_paused_line(queue, paused),),
        ),
    )


def _running(queue, send, upcoming, preparation=None):
    """Whether the Mail queue's sending is still under way (#2830).

    Email of the operating mode queued, being sent or waiting to retry, a
    Family send in progress and not paused, or a Production send about to
    start. Paused email waits for the Administrator, so it alone is not
    running, nor is a send held by a mail preparation that failed (#3724).
    The page draws ``data-live-running`` from it, which ``pk-admin
    get mail_queue --watch`` follows; the page's own polling (``follow``)
    goes on regardless, so a browser still shows the next emails.
    """
    waiting = sum(queue.column(name) for name in ("queued", "sending", "retry_wait"))
    sending = (
        send is not None
        and send.active
        and not send.paused
        and preparation != PREPARATION_FAILED
    )
    return bool(waiting or sending or upcoming)


def _load():
    """Read the queue and the current send (``send_reads.read_mail_queue``).

    Returns the template context, or None when the system is unavailable
    (no configuration yet, or a restore still under review). ``follow``
    keeps an open page checking whenever the system is available, whether
    or not anything is queued or a send is in progress, so a page left open
    shows the next emails by itself. ``upcoming`` (a Production send about
    to start) only changes what the idle Family send panel says. ``rest``
    is Send to the rest's offer line (#2546), read in the same snapshot.
    """
    data = read_mail_queue()
    if data is None:
        return None
    queue = data["queue"]
    return data | {
        "tiles": _tiles(queue, data["paused"]),
        "other_mode": other_mode(queue.mode),
        "follow": True,
        "running": _running(queue, data["send"], data["upcoming"], data["preparation"]),
        "announcement": _announcement(data["send"], data["preparation"]),
        "poll_interval": POLL_MILLISECONDS,
        "give_up": GIVE_UP_MILLISECONDS,
    }


def _read(request, template, *, page):
    """Admit a current Administrator, read the send, render, then recheck.

    Rendering happens outside the read snapshot. Before releasing the HTML
    the session and the restore review are checked again, so an Admin
    signed out or demoted, or a restore begun, while the page rendered
    withholds it. Only the page is audited.
    """
    try:
        filters(request.GET, allowed=set())
        service = runtime()
        actor = _principal(request, service.store)
        context = _load()
        if context is None:
            return _error(ErrorCode.UNAVAILABLE, 503)
        if page:
            context["status_url"] = reverse("admin:mail_queue_status")
            # Sent mail's sending limit note, drawn once per page load
            # outside the polled region, so it never appears or vanishes
            # under the pointer; the fragment never reads it.
            with read_transaction():
                context["holds"] = read_sending_holds(database_now())
            response = render(request, template, context)
        else:
            # The fragment needs no Admin chrome, so it skips the context
            # processors (and their queries) a full page render runs. The
            # request is still passed, so ``{% actor_link %}`` (a stopped
            # send's Administrator) is linked as on the page.
            response = HttpResponse(
                render_to_string(template, context | {"request": request})
            )
        with transaction.atomic():
            current = _principal(request, service.store, final=True)
            if current.identity != actor.identity:
                raise PermissionError("Mail queue reader changed.")
            # As delivery_views._page: a restore review that began while the
            # page rendered withholds it.
            if SystemConfiguration.objects.filter(
                restore_review_required=True
            ).exists():
                return _error(ErrorCode.UNAVAILABLE, 503)
            if page:
                record_action(
                    Action.DELIVERY_VIEWED,
                    actor_kind=ActorKind.PORTAL_USER,
                    actor_id=current.identity,
                    context={
                        "outcome": Outcome.SUCCEEDED,
                        "count": audited_count(context["queue"]),
                    },
                )
        response["Cache-Control"] = "no-store"
        return response
    except SHARED_REFUSALS as error:
        # A role that lacks the page, or an ended session: the shared
        # refusal (#1924, #2062), not this page's own error.
        return role_response(error)
    except PermissionError:
        return _error(ErrorCode.DENIED, 403)
    except DatabaseError as error:
        return _database_error(error)
    except UNAVAILABLE:
        return _error(ErrorCode.UNAVAILABLE, 503)
    except ValueError:
        return _error(ErrorCode.INVALID, 400)


@require_http_methods(["GET", "HEAD", "POST"])
def mail_queue(request):
    """The Mail queue page: one audited view, then passive polls.

    Stop this send's steps post to this same address (``_act``).
    """
    if request.method == "POST":
        return _act(request)
    return _read(request, "stewardship/mail-queue.html", page=True)


# The form fields each Stop this send step (#531) and Send to the rest step
# (#2546) accepts: the preview, the confirmation, which carries the
# preview's signed binding, and Cancel (Send to the rest's Keep it stopped).
_STOP_FIELDS = {
    "stop_preview": {"action"},
    "stop_confirm": {"action", "token"},
    "stop_cancel": {"action"},
    "rest_preview": {"action"},
    "rest_confirm": {"action", "token"},
    "rest_cancel": {"action"},
}
# What a refused step is answered with (HTTP status; the words are the
# region's).
_STOP_REFUSALS = {"signed_out": 403, "busy": 409, "invalid": 400, "denied": 403}


def _stop_step(action, request, service):
    """Run one Stop this send step; return what its region shows.

    The preview and the confirmation are ``family_send_stop_commands``',
    and check the Administrator themselves; Send to the rest's are
    ``family_send_rest_commands``'. Cancel (and Send to the rest's Keep it
    stopped) only closes the preview, so it only rechecks the
    Administrator.
    """
    from parishkit.stewardship.accounts import family_send_rest_commands as rests
    from parishkit.stewardship.accounts import family_send_stop_commands as stops
    from parishkit.stewardship.accounts.admin_editing import principal
    from parishkit.stewardship.accounts.installation_lock import ConfigurationBusy

    if action == "rest_preview":
        return {"rest_preview": rests.preview(request, service)}
    if action == "rest_confirm":
        try:
            sent = rests.confirm(request, service, token=request.POST.get("token", ""))
        except IntegrityError as error:
            # A database check refused the request: something moved
            # between the checks and the write.
            if getattr(error.__cause__, "sqlstate", None) in {"23514", "23505"}:
                raise StaleRecordError(rests.SEND_CHANGED) from error
            raise
        return {"rest_sent": sent}
    if action == "stop_preview":
        preview = stops.preview(request, service)
        return {"preview": preview, "caution": stops.caution(preview.kind)}
    if action == "stop_confirm":
        try:
            stop, created = stops.confirm(
                request, service, token=request.POST.get("token", "")
            )
        except IntegrityError as error:
            # The guard's own recheck: the send moved between this check
            # and the write, or another stop won the race.
            if getattr(error.__cause__, "sqlstate", None) in {"23514", "23505"}:
                raise StaleRecordError(stops.SEND_CHANGED) from error
            raise
        except ConfigurationBusy as error:
            # The installer applies a change, or another Administrator pauses
            # mail, at this very moment (#4091).
            raise StaleRecordError(stops.SITE_BUSY) from error
        return {"stopped": stop, "created": created}
    principal(request, service)
    return None


# The stop guard's (0208) refusal of a sign-in that ended. Its other 42501
# refusals (no ordered web owner, an actor no longer an Administrator) are
# the closed refusal, so only this exact message is the signed-out one.
SESSION_ENDED = "A Family send stop requires a live Admin session"


def _guard_refusal(error):
    """What the stop guard's 42501 ``error`` is: ``"signed_out"`` for an
    ended sign-in, ``"denied"`` for any other, else None (not the guard's
    permission refusal at all)."""
    cause = error.__cause__
    if getattr(cause, "sqlstate", None) != "42501":
        return None
    message = getattr(getattr(cause, "diag", None), "message_primary", None)
    return "signed_out" if message == SESSION_ENDED else "denied"


def _act(request):
    """A Stop this send (#531) or Send to the rest (#2546) step, posted to
    the Mail queue page itself.

    The answer is the whole page at its own address, so ui-v1.js swaps the
    ``#send-stop`` region (and, after a confirmation, the polled panel) in
    place; the step's result goes to the template as ``stop``. A step the
    server refuses for a reason the reader can act on (a session that
    ended, a preview that expired or a send that changed or was already
    stopped, another Administrator's preview, a malformed form) is answered
    the same way, the region saying why, with a status ui-v1.js treats as
    refused. A session the stop's SQL guard finds ended (SQLSTATE 42501
    with the guard's ``SESSION_ENDED`` message, after the checks in Python
    passed) is the signed-out refusal too. Anything else (not an
    Administrator, including the guard finding the actor no longer one, any
    other permission refusal, the system unavailable) is the usual closed
    refusal. No step records a page
    view; confirming records ``family_send_stopped`` (Stop this send) or
    ``family_send_rest_requested`` (Send to the rest).
    """
    from parishkit.config import ConfigError
    from parishkit.stewardship.accounts import family_send_stop_commands as stops
    from parishkit.stewardship.accounts.admin_editing import error_response
    from parishkit.stewardship.accounts.integration_views import ERRORS
    from parishkit.stewardship.accounts.sessions import SignInEnded
    from parishkit.stewardship.accounts.setup_views import _closed
    from parishkit.stewardship.activation_hold import (
        WEB_HOLD_SECONDS,
        wait_out_activation,
    )
    from parishkit.stewardship.web.refusals import unexpected_fields

    action = request.POST.get("action", "")
    # Which control's region answers: Send to the rest's or Stop this send's.
    flow = "rest" if action.startswith("rest_") else "stop"
    result, status, refused_error = None, 200, None
    try:
        service = runtime()
        try:
            if action not in _STOP_FIELDS:
                # No sources: an unknown action value, not an unexpected field.
                raise unexpected_fields()
            _closed(request, _STOP_FIELDS[action])
            result = _stop_step(action, request, service)
        except SignInEnded:
            result = {"refused": "signed_out"}
        except SHARED_REFUSALS:
            # Not an Administrator any more, or signed out: the shared
            # refusal, not this region's.
            raise
        except StaleRecordError as error:
            result = {"refused": "busy", "refusal_text": str(error)}
        except stops.ForeignPreview:
            # Another Administrator's preview; any other PermissionError is
            # the closed refusal below.
            result = {"refused": "denied"}
        except ConfigError:
            raise
        except (ValueError, signing.BadSignature) as error:
            result = {"refused": "invalid", "refusal_text": refusal_text(error)}
            refused_error = error
        except DatabaseError as error:
            # The guard refused after the Python checks passed. Its
            # live-session check: the session ended in between, the
            # signed-out refusal. Any other of its permission refusals (no
            # ordered web owner, the actor no longer an Administrator) is the
            # closed 403 refusal. Nothing was stopped.
            refusal = _guard_refusal(error)
            if refusal is None:
                raise
            if refusal == "denied":
                raise PermissionError("The send stop guard refused.") from error
            result = {"refused": "signed_out"}
        if result:
            result["flow"] = flow
        if result and "refused" in result:
            status = _STOP_REFUSALS[result["refused"]]
            # The region draws its refusal at the level this status gives
            # (components/refusal-notice.html, #3186).
            result["status"] = status
            # The page itself is still only for an Administrator. The change that
            # refused a stop may be activating still: its answer waits for it.
            wait_out_activation(
                lambda: _principal(request, service.store),
                limit=WEB_HOLD_SECONDS,
                durable=False,
            )
        context = _load()
        if context is None:
            return _error(ErrorCode.UNAVAILABLE, 503)
        context["status_url"] = reverse("admin:mail_queue_status")
        with read_transaction():
            context["holds"] = read_sending_holds(database_now())
        response = render(
            request,
            "stewardship/mail-queue.html",
            context | {"stop": result},
            status=status,
        )
        if status != 200:
            # The answer carries its own explanation; keep it as rendered.
            response.stewardship_safe_error = True
        if result and "refused" in result:
            refused_step(response, result["refused"], refused_error)
        response["Cache-Control"] = "no-store"
        return response
    except SHARED_REFUSALS as error:
        return role_response(error)
    except ERRORS as error:
        return error_response(error)


@require_safe
def mail_queue_status(request):
    """Passive status fragment the open page polls; never audited."""
    return _read(request, "stewardship/mail-queue-status.html", page=False)
