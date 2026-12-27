"""Shared authenticated, exact-preview admission for non-secret Admin editors.

Only server-built patches are signed. A signature binds intent, not permission:
confirmation rechecks current session, role, configuration and optional source
scope inside the request owner's transaction. The web process never installs
YAML or claims that an accepted request has already applied.
"""

import json
import logging
from datetime import datetime
from urllib.parse import urlencode
from uuid import UUID, uuid4, uuid5

from django.core import signing
from django.core.exceptions import NON_FIELD_ERRORS
from django.core.paginator import InvalidPage
from django.db import connection
from django.http import HttpResponseRedirect
from django.urls import reverse
from django.utils.translation import gettext_lazy as _

from parishkit.config import ConfigError
from parishkit.stewardship.campaigns.live_end_date import bind_reviewed_end_edit
from parishkit.stewardship.campaigns.single_campaign import refuse_campaign_creation
from parishkit.stewardship.campaigns.work_locks import work_transaction
from parishkit.stewardship.observability import (
    current_correlation,
    debug_logging_enabled,
)
from parishkit.stewardship.storage import StaleRecordError
from parishkit.stewardship.web.contracts import (
    ErrorCode,
    FieldError,
    filters,
    validation_response,
)
from parishkit.stewardship.web.refusals import (
    OPEN_FORM,
    UserFacingGone,
    UserFacingUnavailable,
    annotate,
    expired_preview,
    gone_response,
    load_preview,
    send_time_passed,
    stale_page,
    stale_typed,
    unavailable_response,
    unexpected_fields,
)

from . import admin_navigation
from .configuration_installation import coherent_configuration
from .configuration_models import AppliedConfigurationVersion
from .configuration_request_reads import receipt as configuration_receipt
from .configuration_requests import record_request
from .policy import Capability, allows
from .request_models import ConfigurationChangeRequest
from .role_refusal import role_denied, signed_out
from .runtime_models import SystemConfiguration
from .sessions import authenticated_admin, record_policy_change, sign_in_instant


def read_only_read(caller):
    """Whether ``caller`` is a read-only automation session's GET of a page.

    The admin-automation spec's Scopes give such a session ``get`` of every
    page that shows no personal data; it never renews activity, which the
    seam refuses for it. Only a GET or HEAD qualifies, so a state-changing
    view still asks to renew and the seam still refuses a read-only POST,
    besides the dispatcher's own refusal.
    """
    from .admin_caller import as_caller

    if getattr(caller, "method", None) not in {"GET", "HEAD"}:
        return False
    return as_caller(caller).read_only


def principal(
    caller, service, *, passive=False, read_only=False, capability=Capability.CONFIGURE
):
    """Read current authorization; passive progress pages never renew idle time.

    A read-only recheck after rendering renews nothing either. Pages that need
    a different Administrator capability name it, so one admission function
    serves every Admin page. ``caller`` is an ``AdminCaller``, or (until the
    final ADM-11 PR) a Django request that ``authenticated_admin`` converts.
    """
    value = authenticated_admin(
        caller,
        store=service.store,
        activity=not passive and not read_only and not read_only_read(caller),
        read_only=read_only,
    )
    if value is None:
        # No current session (idle timeout, sign-out, revocation): say so,
        # rather than implying the signed-in account lacks a capability.
        raise signed_out()
    if not allows(value, capability):
        # A current session without the role: say the role is the reason,
        # not the session (#1924).
        raise role_denied(capability)
    return value


def editable_configuration(service):
    """No ordinary edit is possible before setup or during restore/mismatch."""
    value = coherent_configuration(service.store)
    if value.restore_review_required or not service.configured():
        raise ConfigError("Configuration is unavailable.")
    return value


def _without_users(document):
    """All of a configuration document but its users and the version's own identity."""
    identity = {"version_id", "predecessor_digest"}
    sections = document["sections"]
    return {key: value for key, value in document.items() if key not in identity} | {
        "sections": {name: sections[name] for name in sections if name != "login_rules"}
    }


def same_but_users(digest, configuration):
    """Whether only users changed since the applied version ``digest`` (#3998).

    ``configuration`` is the runtime row, whose active version is compared
    with the one that a form was opened with. The rule names the one section
    that may differ, the users, so any other difference counts as a change,
    also in a section or a key added later; so does a version that is not known.
    Only for an editor whose change, checks and review read no user: it then
    goes on with the current version, so the change of the users stays.
    """
    active = configuration.active_configuration
    if digest == active.digest:
        return True
    earlier = (
        AppliedConfigurationVersion.objects.filter(digest=digest)
        .values_list("canonical_document", flat=True)
        .first()
    )
    return earlier is not None and _without_users(earlier) == _without_users(
        active.canonical_document
    )


def refuse_other_changes(digest, configuration):
    """Refuse a form of typed values opened at another version than the current one.

    For an editor whose form and review read no user (#4002): it goes on when only
    the users changed (``same_but_users``), and its confirmation takes
    ``over_users=stale_typed``.
    """
    if not same_but_users(digest, configuration):
        raise stale_typed()


def _over_users(refusal):
    """The rule of an editor that reads no user, as ``record_intent`` takes it."""

    def meanwhile(intent, configuration):
        """None when only users changed since the review, else the refusal."""
        return None if same_but_users(intent["base"], configuration) else refusal()

    return meanwhile


class _UsersMoved(Exception):
    """The version moved, by a change that does not matter to this intent,
    between reading it and holding the work lock."""


def _base_over_users(intent, actor, meanwhile):
    """The version to record an intent on, when no change since its review matters.

    ``meanwhile`` is ``record_intent``'s rule of what matters.

    A change already recorded keeps the version it was recorded on, so that a
    repeat is still found to be the same change. The active version is read
    first: once it has moved because this very change was applied, the
    recorded change is there to be found.
    """
    runtime = SystemConfiguration.objects.select_related("active_configuration").get()
    recorded = (
        ConfigurationChangeRequest.objects.filter(
            actor_id=actor.identity, request_key=UUID(intent["key"])
        )
        .values_list("base__digest", flat=True)
        .first()
    )
    if recorded is not None:
        return recorded
    if meanwhile(intent, runtime) is None:
        return runtime.active_configuration.digest
    return intent["base"]


def form_action(
    parameters,
    *,
    preview_fields,
    multiple_fields=frozenset(),
    confirm_fields=frozenset(),
    direct=False,
):
    """Reject hidden, repeated and cross-action fields before constructing intent.

    ``confirm_fields`` names the few explicit confirmation inputs, such as an
    acknowledgement checkbox, that accompany the signed preview. An editor
    that also saves directly inside the campaign wizard (``direct``, #1404
    PR 4) accepts a third action, ``save``: the preview's fields plus the
    page-drawn ``request_key`` (``direct_key``).
    """
    fields = {
        "preview": {"action", "csrfmiddlewaretoken", *preview_fields},
        "confirm": {"action", "csrfmiddlewaretoken", "preview", *confirm_fields},
    }
    if direct:
        fields["save"] = fields["preview"] | {"request_key"}
    action = parameters.get("action")
    if action not in fields:
        # No sources: an unknown action value, not an unexpected field.
        raise unexpected_fields()
    multiple = multiple_fields if action in {"preview", "save"} else ()
    if set(parameters) - fields[action] or any(
        len(values) != 1 and name not in multiple for name, values in parameters.lists()
    ):
        raise unexpected_fields(parameters, allowed=fields[action], multiple=multiple)
    return action


def direct_key(parameters):
    """The request key of a direct save (``form_action``'s ``save``).

    The page draws a fresh ``request_key`` each time it is drawn; the
    change's own key is derived from it and every posted value (UUID5, the
    names sorted, each name's values in posted order; the CSRF token, which
    may be rotated, left out). So a repeated submit of the same values from
    the same page (a double click, a retry after a lost answer) returns the
    first submit's receipt instead of recording the change twice, while a
    different change from the same page is a request of its own and is
    never answered with the first one's status (#1486 review). Raises
    ``ValueError`` (a 400 refusal) when the page's key is not a UUID.
    """
    page_key = UUID(parameters.get("request_key", ""))
    posted = sorted(
        (name, values)
        for name, values in parameters.lists()
        if name not in {"csrfmiddlewaretoken", "request_key"}
    )
    return uuid5(page_key, json.dumps(posted, separators=(",", ":")))


def sign_preview(
    *, actor, configuration, patch, salt, snapshot=None, key=None, extra=None, due=()
):
    """A preview has one request key, one base and a fifteen-minute validity window.

    An editor whose patch must name its own request, as manual policy
    provenance does, chooses the key first and passes it; the rest take a
    fresh one. An editor whose request needs companion rows signs their
    content as `extra`, so confirmation records exactly what was reviewed.
    ``due`` lists the send instants (ISO 8601) the change sets that were
    still ahead at review; confirmation refuses once any has passed
    (``refuse_passed_sends``, #1464). A preview without any carries no key.
    """
    intent = {
        "actor": str(actor.identity),
        "key": str(key or uuid4()),
        "base": configuration.active_configuration.digest,
        "snapshot": str(snapshot) if snapshot is not None else None,
        "patch": patch,
        "extra": extra,
    }
    if due:
        intent["due"] = list(due)
    return signing.dumps(intent, salt=salt)


def database_now():
    """The database's ``clock_timestamp()``, the clock dispatch sends by.

    Not the transaction's start time: a confirmation may wait for the work
    lock, and the check must see the clock after that wait (#1464).
    """
    with connection.cursor() as cursor:
        cursor.execute("SELECT clock_timestamp()")
        return cursor.fetchone()[0]


def refuse_passed_sends(due, link):
    """Refuse a confirmation whose reviewed send time has since passed (#1464).

    ``due`` is the signed intent's send instants (ISO 8601), each still
    ahead when the change was reviewed. One at or before the database's
    clock would send at once once applied, minutes after the time the
    Administrator chose, so the confirmation is refused and nothing
    changes. This only ever refuses: it never moves a time or sends.
    """
    if due and min(map(datetime.fromisoformat, due)) <= database_now():
        raise send_time_passed(link)


def confirm(
    request,
    service,
    actor,
    *,
    salt,
    current_scope,
    request_schema=None,
    capability=Capability.CONFIGURE,
    attach=None,
    privileged=False,
    region=None,
    first_campaign=False,
    policy_change=None,
    over_users=None,
    meanwhile=None,
):
    """Admit one exact intent from the page; redirect to its request status.

    The page's form carries the signed preview; ``confirm_intent`` does the
    rest. The status page leads back to this editor (#196). ``privileged``
    marks an integration change, which an automation session must make with
    a live full-scope session, reported once (``sign_in_instant``);
    ``policy_change`` marks a high-impact one (``confirm_intent``). An
    editor that names its ``region`` (Create the campaign's, which its
    review dialog follows) is answered with itself instead, naming the
    request at that region. ``over_users`` and ``meanwhile`` are
    ``record_intent``'s. An editor that passes either keeps what was typed on
    its page, so a preview that is out of date sends the reader back to the
    form in words (``OPEN_FORM``), not by a link that loads the page again.
    """
    typed = over_users is not None or meanwhile is not None
    receipt = confirm_intent(
        request,
        service,
        actor,
        token=request.POST.get("preview", ""),
        salt=salt,
        link=OPEN_FORM if typed else request.path,
        current_scope=current_scope,
        request_schema=request_schema,
        capability=capability,
        attach=attach,
        privileged=privileged,
        first_campaign=first_campaign,
        policy_change=policy_change,
        over_users=over_users,
        meanwhile=meanwhile,
    )
    return confirmed(request, receipt, region)


def confirmed(request, receipt, region=None):
    """The answer to a recorded change: its status, on the page itself with
    ``region`` (``confirm``)."""
    admin_navigation.remember_origin(request, receipt.request_id)
    if region:
        query = urlencode({"request": receipt.request_id})
        return HttpResponseRedirect(f"{request.path}?{query}#{region}")
    return HttpResponseRedirect(
        reverse("admin:configuration_request", args=[receipt.request_id])
    )


def requested_status(caller, service, actor, parameters):
    """The status of the change a page that follows it names, or None.

    ``parameters`` is the page's query: nothing, or ``request`` naming one
    of this Administrator's own changes (the confirmation's answer). Another
    Administrator's or an unknown request raises ``LookupError``; a value
    that is not a request id raises ``ValueError``. Runs inside the caller's
    transaction, as Change status does.
    """
    selected = filters(parameters, allowed={"request"})
    if "request" not in selected:
        return None
    return configuration_receipt(caller, service, UUID(selected["request"]), actor)


def summary_errors(form):
    """A refused form's (or formset's) errors for an error summary.

    The summary is drawn, for a review dialog's editor, on the page a
    Review refused for its values answers with (status 400), which the page
    script places above the heading. The form itself is never replaced (its
    scripts and the reader's typing stay), so the summary names each field
    and links to it: a group of radios or boxes, which has no one control,
    by its first choice. A hidden
    field's error (a stale version) has nothing to link to. A form's own
    error links nowhere, unless the form says it at a group of its controls
    (``summary_targets``, an error code to the field whose control the link
    leads to: Campaign settings' modules, #3065). A form whose page shows a
    field somewhere else (the content editor's HTML, shown as its writing
    area, #3268) names it and its place itself (``summary_field``). A
    formset's errors are its own, then each row's.
    """
    if hasattr(form, "forms"):
        # A formset: its own errors, then each row's.
        errors = [
            {"field_id": None, "message": message} for message in form.non_form_errors()
        ]
        for row in form.forms:
            errors.extend(summary_errors(row))
        return errors
    targets = getattr(form, "summary_targets", {})
    shown = getattr(form, "summary_field", lambda name: None)
    errors = []
    for name, messages in form.errors.items():
        field = None if name == NON_FIELD_ERRORS else form[name]
        # An error list's items are its errors' words, in the order of its
        # data (each a ValidationError, whose code is kept).
        for error, message in zip(messages.data, messages, strict=True):
            if field is None:
                target = targets.get(getattr(error, "code", None))
                errors.append(
                    {
                        "field_id": _link_target(form[target]) if target else None,
                        "message": message,
                    }
                )
            elif field.is_hidden:
                errors.append({"field_id": None, "message": message})
            else:
                label, target = shown(name) or (field.label, _link_target(field))
                errors.append(
                    {
                        "field_id": target,
                        "message": _("%(label)s: %(message)s")
                        % {"label": label, "message": message},
                    }
                )
    return errors


def _link_target(field):
    """The id an error summary's link for ``field`` leads to: its control,
    or for a group of radios or boxes (whose own id is for no one control)
    its first choice, so the link takes focus into the group (#3065)."""
    if field.id_for_label:
        return field.id_for_label
    choices = field.subwidgets
    return choices[0].id_for_label if choices else None


def receipt_status(receipt):
    """Template context for the live status of a change a page names.

    ``receipt`` is the change's status (Create the campaign's, once
    confirmed), or None; its live region polls Change status's passive read.
    """
    status_url = None
    if receipt is not None:
        status_url = reverse("admin:configuration_request", args=[receipt.request_id])
    return {"receipt": receipt, "status_url": status_url}


def confirm_intent(
    caller,
    service,
    actor,
    *,
    token,
    salt,
    link,
    current_scope,
    request_schema=None,
    capability=Capability.CONFIGURE,
    attach=None,
    privileged=False,
    first_campaign=False,
    direct=False,
    policy_change=None,
    over_users=None,
    meanwhile=None,
):
    """Admit one exact intent; identical retries return the original receipt.

    ``caller`` is the page's request or an ``AdminCaller`` (an automation
    session's ``post``); ``link`` is the page an expired preview sends the
    Administrator back to, ``OPEN_FORM``, or None for none. The
    recheck under the work transaction tests the same capability the page
    admitted with, so the two cannot diverge if the capability matrix
    changes. `attach(request, extra)` records an editor's companion rows from
    the signed preview inside the request's own durable transaction, and is
    never called on a retry. With ``privileged``, an automation caller must
    still hold a live full-scope session under the work lock
    (``sign_in_instant``); a repeat (the request already exists) still
    passes that check, but records no second automation event or notice.
    A web sign-in of any age confirms (#1547).
    ``first_campaign`` is Create the campaign's confirmation (#142): its
    intent must add exactly one campaign, and its ``current_scope`` refuses
    unless the deployment still has none. A preview that carries reviewed
    send times (``sign_preview``'s ``due``) is refused under the work lock
    once any has passed (``refuse_passed_sends``, #1464). ``direct`` is a
    campaign wizard step's direct save (#1404 PR 4,
    ``campaign_wizard.save_step``): its preview was signed by the same
    request, never shown, so a version that moved since the page was drawn
    is the stale page's refusal rather than "review again".
    ``policy_change`` marks a high-impact change (user access, keys,
    notification settings): True, or a test of the recorded request. When
    it holds, an automation caller records the ``policy_change`` notice and
    incident in the request's own transaction (``record_policy_change``),
    as the per-page commands did; a web caller records nothing, and a
    retry, which records no request, records nothing either. Returns the
    request's ``RequestStatus``.
    """
    return record_intent(
        caller,
        service,
        actor,
        load_intent(token, actor, salt=salt, link=link),
        link=link,
        current_scope=current_scope,
        request_schema=request_schema,
        capability=capability,
        attach=attach,
        privileged=privileged,
        first_campaign=first_campaign,
        direct=direct,
        policy_change=policy_change,
        over_users=over_users,
        meanwhile=meanwhile,
    )


def load_intent(token, actor, *, salt, link):
    """The signed preview's intent, for the Administrator who reviewed it."""
    if len(token) > 256_000:
        raise ValueError("Invalid configuration preview.")
    intent = load_preview(token, salt=salt, link=link)
    if intent["actor"] != str(actor.identity):
        raise PermissionError("Preview belongs to another Administrator.")
    return intent


def record_intent(
    caller,
    service,
    actor,
    intent,
    *,
    link,
    current_scope,
    request_schema=None,
    capability=Capability.CONFIGURE,
    attach=None,
    privileged=False,
    first_campaign=False,
    direct=False,
    policy_change=None,
    prepare=None,
    over_users=None,
    meanwhile=None,
):
    """``confirm_intent`` for an intent that is already loaded.

    Apart from it for the one change whose patch is too large to sign: Create the
    campaign from last year's starting file (``campaign_setup_create``) signs what it
    is made from, and gives the patch it made again. ``prepare`` is called last in
    the admission of a new request, inside its transaction: what it stores is there
    before the patch is recorded, and gone if the request is refused.

    ``over_users`` is for an editor whose change and review read no user (#3998):
    it makes the refusal of a preview whose configuration changed. A change of the
    users alone (``same_but_users``) since the preview is then no reason to refuse:
    the reviewed patch is recorded on the current version, checked again there as a
    whole, and the users stay as they are now. That version is read before the work
    lock, so when users alone move it meanwhile the change is recorded once more
    from the start, on the version found then. Every other check is the same, and
    the installer still applies the change only over the version it is recorded on.

    ``meanwhile`` replaces that rule for an editor of the users themselves (#4002):
    called with the intent and the runtime row, it returns None when no change since
    the review matters to this one, or the refusal to raise.
    """
    # No editor may add a campaign, even with a preview signed before New
    # campaign and Copy campaign were retired (rule 10, #145). Create the
    # campaign adds the first one; each salt keeps its previews apart.
    refuse_campaign_creation(intent["patch"], first=first_campaign)
    key = UUID(intent["key"])
    if meanwhile is None and over_users is not None:
        meanwhile = _over_users(over_users)
    # ``admit`` reads both; the end of this function sets them for each try.
    base, last = intent["base"], meanwhile is None

    def admit():
        """The owning work lock persists until intake's durable transaction commits."""
        with work_transaction():
            current = authenticated_admin(caller, store=service.store, read_only=True)
            if not allows(current, capability) or current.identity != actor.identity:
                return False
            existing = ConfigurationChangeRequest.objects.filter(
                actor_id=actor.identity, request_key=key
            ).exists()
            if privileged:
                # A repeat still needs the check, but an automation session's
                # repeat records no second event or notice, as the export
                # commands' repeats record none.
                sign_in_instant(caller, record=not existing)
            if existing:
                # An identical retry returns the original receipt (record_request
                # finds it by key) even when the page's own admission no longer
                # holds, such as Create the campaign once its campaign exists.
                return True
            configuration, snapshot = current_scope(service)
            moved = configuration.active_configuration.digest != base
            if (
                moved
                or (str(snapshot) if snapshot is not None else None)
                != intent["snapshot"]
            ):
                # Settings changed since the review; start a fresh one.
                if moved and meanwhile is not None:
                    refusal = meanwhile(intent, configuration)
                    if refusal is not None:
                        raise refusal
                    if not last:
                        raise _UsersMoved()
                if over_users is not None and (moved or direct):
                    raise over_users()
                raise stale_page() if direct else expired_preview(link)
            # Under the work lock, so the clock is read after any wait for it.
            refuse_passed_sends(intent.get("due"), link)
            if prepare is not None:
                prepare()
            return True

    def attach_all(created):
        """Bind a live end-date edit, record the companion rows and any notice.

        A change to a live campaign's end date (#912) crosses the structural
        lock only with its exceptional intent, bound here in the request's
        own transaction so the installer never sees the request without it.
        An automation session's high-impact change records its notice here
        too, after the editor's own rows (``policy_change``).
        """
        bind_reviewed_end_edit(created)
        if attach is not None:
            attach(created, intent.get("extra"))
        if policy_change is True or (
            callable(policy_change) and policy_change(created)
        ):
            record_policy_change(caller, actor.identity)

    def record():
        """Record the intent on ``base``, in a transaction of its own."""
        return record_request(
            base_digest=base,
            patch=intent["patch"],
            actor_id=actor.identity,
            request_key=key,
            correlation_id=current_correlation(),
            admit=admit,
            request_schema=request_schema,
            attach=attach_all,
        )

    if meanwhile is None:
        return record()
    base = _base_over_users(intent, actor, meanwhile)
    try:
        return record()
    except _UsersMoved:
        # Nothing was recorded: the refusal ended that transaction.
        base, last = _base_over_users(intent, actor, meanwhile), True
        return record()


def error_response(error):
    """Expose only closed, static error messages, never exception or submitted text.

    Scripts receive JSON. A browser page request is shown the same messages as
    an HTML page by the browser-error middleware. A user-facing refusal
    (``web.refusals``) keeps its base type's status but adds its reviewed
    explanation and fix link. Every response carries the error's reason for
    the refusal log (``web.refusals.annotate``).

    A ``KeyError`` or ``IndexError`` is re-raised instead (#2044). Views
    catch ``LookupError`` as their "not found", and those two are its
    subclasses, but every intentional not-found raises a plain
    ``LookupError`` or a dedicated subclass (``UserFacingMissing``,
    ``DayOutOfRange``); only a defect raises these two. Re-raised, it
    reaches Django's closed 500 boundary with its traceback logged rather
    than answering an unknown page (#2029's ``KeyError`` looked like one).
    """
    if isinstance(error, (KeyError, IndexError)):
        raise error
    return annotate(_error_response(error), error)


def _error_response(error):
    """The closed response for ``error``, as ``error_response`` describes."""
    if debug_logging_enabled():
        # The response names only a closed category; say what actually failed.
        logging.getLogger("parishkit.stewardship.debug").debug(
            "admin request refused", exc_info=error
        )
    if isinstance(error, UserFacingGone):
        return gone_response(error)
    if isinstance(error, UserFacingUnavailable):
        return unavailable_response(error)
    if isinstance(error, PermissionError):
        code, status = ErrorCode.DENIED, 403
    elif isinstance(error, StaleRecordError):
        code, status = ErrorCode.STALE, 409
    elif isinstance(error, ConfigError):
        code, status = ErrorCode.UNAVAILABLE, 503
    elif isinstance(error, (ValueError, InvalidPage, signing.BadSignature)):
        code, status = ErrorCode.INVALID, 400
    elif isinstance(error, LookupError):
        code, status = ErrorCode.UNAVAILABLE, 404
    else:
        code, status = ErrorCode.UNAVAILABLE, 503
    return validation_response(
        [FieldError(code)], status=status, refusal=getattr(error, "refusal", None)
    )
