"""CSRF-protected Family flow endpoints; no intermediate-answer endpoint exists."""

import json
from importlib import import_module
from uuid import UUID

from django.conf import settings
from django.http import JsonResponse, RawPostDataException
from django.views.decorators.http import require_POST

from parishkit.config import ConfigError
from parishkit.stewardship.accounts.authority import AuthorityChanging
from parishkit.stewardship.accounts.cryptography import CryptographicError
from parishkit.stewardship.accounts.family_authentication import (
    campaign_closed,
    runtime,
)
from parishkit.stewardship.accounts.limiting import LimiterUnavailable
from parishkit.stewardship.campaigns.work_locks import WorkOrderBusy
from parishkit.stewardship.family_waits import FamilyWaits
from parishkit.stewardship.request_scope import ACTIVATION_HOLD

from .answers import InvalidAnswers
from .baselines import (
    FamilyAdmissionDenied,
    issue_baseline,
)
from .diagnostics import record_unusable_source
from .inputs import FormInputsUnavailable, MemberSourceUnavailable
from .presentation import form_presentation
from .submission import submit_family
from .submit_failures import MINISTRY_ROUTE, record_submit_failure
from .validation import BaselineUnavailable

MAX_SUBMIT_BYTES = 256 * 1024
UNAVAILABLE = (
    ConfigError,
    CryptographicError,
    LimiterUnavailable,
    FormInputsUnavailable,
)


def _json(value, *, status=200):
    """Mark caller-owned static errors so the shared boundary retains the JSON."""
    response = JsonResponse(value, status=status)
    response.stewardship_safe_error = True
    response["Cache-Control"] = "no-store"
    return response


def _body(request, *, maximum):
    """Reject alternate/unbounded representations without reflecting private input."""
    try:
        if request.content_type != "application/json":
            raise ValueError
        length = int(request.META.get("CONTENT_LENGTH", "0"))
        if not 0 < length <= maximum or len(request.body) > maximum:
            raise ValueError
        result = json.loads(request.body)
        if type(result) is not dict:
            raise ValueError
        return result
    except (ValueError, UnicodeError, RawPostDataException, RecursionError):
        raise InvalidAnswers({"form": "Reload the form and try again."}) from None


def _failure(request, error):
    """Use closed status shapes, not exception text or submitted field values.

    An ended session's answer says so when the campaign has closed (#3732),
    read after the refused transaction has unwound.
    """
    if isinstance(error, MemberSourceUnavailable):
        # The failed form transaction has unwound; otherwise this diagnostic
        # would disappear along with the intentionally unissued baseline.
        record_unusable_source(error)
    if isinstance(error, InvalidAnswers):
        return _json({"error": "validation", "fields": error.fields}, status=422)
    if isinstance(error, BaselineUnavailable):
        return _json({"error": "reload_required"}, status=409)
    if isinstance(error, FamilyAdmissionDenied):
        closed = campaign_closed(request, runtime())
        return _json(closed or {"error": "session_ended"}, status=403)
    return _json({"error": "temporarily_unavailable"}, status=503)


def _busy(waits, error):
    """The "please try again" answer of a request whose wait ran out (#3753).

    The same definite refusal as any other 503: nothing was saved. The wait
    has its own WARNING, so the answer is marked as an expected one, which
    keeps it out of the server's error log.
    """
    if isinstance(error, WorkOrderBusy):
        waits.record_ended(error)
    response = _json({"error": "temporarily_unavailable"}, status=503)
    setattr(response, ACTIVATION_HOLD, True)
    return response


@require_POST
def start(request):
    """Start the form with an empty request; the response is an answer-free baseline.

    No request data is passed to persistence. The Testing-mode banner, not a
    checkbox, tells a tester which mode they are in (#243). Values returned to
    the tab are transient materialization of trusted retained data. Its waits
    are bounded (``family_waits``).
    """
    waits = FamilyWaits("family_form_lock")

    def opened():
        """One whole try; a failed one leaves nothing behind."""
        with waits.transaction():
            form = issue_baseline(request, runtime())
            return _json({"form": form_presentation(form)})

    try:
        if _body(request, maximum=128) != {}:
            raise InvalidAnswers({"form": "Reload the form and try again."})
        return waits.through_change(opened)
    except (WorkOrderBusy, AuthorityChanging) as error:
        return _busy(waits, error)
    except (
        *UNAVAILABLE,
        InvalidAnswers,
        FamilyAdmissionDenied,
    ) as error:
        return _failure(request, error)


@require_POST
def submit(request):
    """Only this endpoint accepts answers; final service owns their atomic commit.

    A submit that ends in an internal error is recorded for Administrators
    (#3317) once its transaction has rolled back. The Family's answer is the
    same whether or not that works. A refused out-of-date form, a validation
    error and an ended session are refusals, not failures, and record nothing.
    Neither is a wait that ran out (``family_waits``), before anything was saved.
    """
    waits = FamilyWaits("family_submit_lock")
    try:
        return _submit(request, waits)
    except (WorkOrderBusy, AuthorityChanging) as error:
        return _busy(waits, error)
    except UNAVAILABLE as error:
        record_submit_failure(request, error)
        return _failure(request, error)
    except Exception as error:
        record_submit_failure(request, error)
        raise


def _submit(request, waits):
    """Answer one submit; an internal error leaves as its own exception."""
    try:
        body = _body(request, maximum=MAX_SUBMIT_BYTES)
        # A form opened before the card answers were kept sends none (#3319).
        if (
            set(body) - {"card_answers"} != {"baseline", "answers"}
            or type(body["baseline"]) is not str
            or type(body.get("card_answers", {})) is not dict
        ):
            raise InvalidAnswers({"form": "Review the authorized form again."})
        try:
            identifier = UUID(body["baseline"])
        except ValueError:
            raise BaselineUnavailable from None

        def saved():
            """One whole try: all of it commits, or none of it."""
            with waits.transaction():
                result = submit_family(
                    request,
                    runtime(),
                    baseline_id=identifier,
                    payload=body["answers"],
                    card_answers=body.get("card_answers"),
                )
                # Nothing was saved: the current form needs an answer the
                # out-of-date one did not ask for (#3371). The page shows
                # this, the current form, instead.
                return result, (
                    None
                    if result.refreshed is None
                    else form_presentation(result.refreshed)
                )

        result, current = waits.through_change(saved)
        if current is not None:
            # The name stays as before, so a tab loaded before this release
            # still takes the form.
            return _json({"error": "review_required", "form": current}, status=409)
        unsaved = result.ministry_refusal
        if unsaved is not None:
            # The response is committed without its Ministry changes (#3307).
            told = record_submit_failure(request, unsaved, route=MINISTRY_ROUTE)
        # Separate cookie namespace middleware clears this empty Family store;
        # the independently authenticated Admin cookie remains untouched.
        request.session = import_module(settings.SESSION_ENGINE).SessionStore()
        # The Thank You page names the confirmation email's From only when
        # one was queued (#3092). It has no recap of the response, even of
        # one put onto a newer form (#3627), but ``notes`` names, a line each,
        # what such a Submit could not keep (#3371), and only when there is
        # one, so an ordinary reply stays as it was. ``unsaved`` is what the
        # page must say was not saved, and ``told`` whether Administrators
        # have an entry that says so.
        reply = {"accepted": True, "confirmation": result.confirmation}
        if result.notes:
            reply["notes"] = list(result.notes)
        if unsaved is not None:
            reply |= {"unsaved": "ministry", "told": told}
        return _json(reply)
    except (InvalidAnswers, FamilyAdmissionDenied, BaselineUnavailable) as error:
        return _failure(request, error)
