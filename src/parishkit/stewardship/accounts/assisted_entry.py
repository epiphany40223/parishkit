"""Open form: Staff enter a response for a Family on the phone (#529).

Staff and Administrators who may see Family codes open the Family form for a
Family from its timeline or the Family directory. Open form used to be a link
with the Family's code in its fragment; the form then could not tell a
response Staff typed in from the Family's own. Now it is a two-step hand-off:

1. ``open_form`` (Admin namespace) is a CSRF-protected POST. It re-checks the
   signed-in Admin's session and capabilities, the
   current campaign, the Family and whether the campaign admits Open form now
   (``refusal``, which the pages that offer the button ask too, #3142), then
   stores a hand-off in Valkey under
   the SHA-256 of a fresh 256-bit secret, valid for ``HANDOFF_SECONDS``, and
   audits ``family_form_opened`` (a signed-in Admin's refusal is audited too,
   as denied). Its response, opened in a new tab, posts the secret to the
   Family namespace at once (``open-form-v1.js``). The secret travels only in
   that POST body: never in a URL, log or audit.
2. ``assisted`` (Family namespace) takes the hand-off with one atomic
   get-and-delete, so it is single-use and cannot be replayed to start a
   Family session later. It checks that the Admin's session is still live and
   that the Admin may still see Family codes, then signs the browser in as
   the Family through the ordinary code sign-in (``issue_family``), whose
   SQL re-proves the Family's code. The Family session records who opened it,
   and a submission in that session is marked ``entered_by_id``. Each
   request of that session checks that its opener may still use Open form
   (``opener_may_open``, #3036), and ends it once they may not. In Testing
   it is a Testing session of the current rehearsal, whose form shows the
   Testing banner (#205).

Neither step creates, replaces or cancels a Family code or link: emailed
Production codes and links keep working exactly as before.
"""

import hashlib
import hmac
import json
import logging
import re
import secrets
from contextlib import nullcontext
from dataclasses import dataclass
from datetime import date, datetime
from functools import cache
from uuid import UUID

from django.conf import settings
from django.core.exceptions import ObjectDoesNotExist
from django.db import connection, transaction
from django.http import HttpResponseRedirect
from django.shortcuts import render
from django.urls import Resolver404, resolve, reverse
from django.utils.translation import gettext_lazy as _
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST
from redis.exceptions import RedisError

from parishkit.config import ConfigError
from parishkit.stewardship.audit.models import AuditEvent
from parishkit.stewardship.audit.schemas import Action, ActorKind, Outcome
from parishkit.stewardship.audit.services import record_action
from parishkit.stewardship.campaigns.credential_keys import key_set_lock
from parishkit.stewardship.campaigns.credential_models import (
    CampaignCredentialState,
    FamilyCampaign,
)
from parishkit.stewardship.campaigns.family_identity import code_context
from parishkit.stewardship.campaigns.lifecycle import (
    StaffEntryRefusal,
    staff_entry_refusal,
)
from parishkit.stewardship.campaigns.runtime import _now, campaign_facts
from parishkit.stewardship.observability import Event, emit_failure
from parishkit.stewardship.source.snapshot_names import (
    current_snapshot,
    snapshot_family_facts,
)
from parishkit.stewardship.web.namespaces import admin_return_path
from parishkit.stewardship.web.presentation import parish_date
from parishkit.stewardship.web.refusals import with_status_code

from .cryptography import CryptographicError
from .limiting import LimiterUnavailable
from .policy import Capability, allows, current_principal
from .runtime_models import SystemConfiguration
from .session_policy import ADMIN_IDLE

# A hand-off is used within a second or two of the click; a minute allows a
# slow browser without leaving a usable secret around.
HANDOFF_SECONDS = 60
NAMESPACE = "stewardship:auth:v1"
# secrets.token_urlsafe(32): 43 URL-safe base64 characters.
SECRET = re.compile(r"[A-Za-z0-9_-]{43}")
# The Family session's record of the Admin who opened it (see ``mark``).
SESSION_KEY = "assisted"
# A second secret, in a cookie only the hand-off's own path receives, binds
# the hand-off to the browser that asked for it.
BINDING_COOKIE = "pk_assist_binding"
BINDING_PATH = "/family/assisted"
# Atomic get-and-delete within the web Valkey ACL, which has no GETDEL.
CONSUME = """
local value = redis.call('GET', KEYS[1])
if value then redis.call('DEL', KEYS[1]) end
return value
"""


def _digest(secret):
    """The SHA-256 of a secret, in hex: what Valkey keeps instead of it."""
    return hashlib.sha256(secret.encode("ascii")).hexdigest()


def _key(secret):
    """The Valkey key of a hand-off: a digest, so Valkey never holds the secret."""
    return f"{NAMESPACE}:assisted-entry:{_digest(secret)}"


def start(client, record):
    """Store ``record`` under a fresh secret for ``HANDOFF_SECONDS``; return it."""
    value = json.dumps(record, sort_keys=True, separators=(",", ":"))
    for _attempt in range(4):
        secret = secrets.token_urlsafe(32)
        if client.set(_key(secret), value, ex=HANDOFF_SECONDS, nx=True):
            return secret
    raise ConfigError("No Open form hand-off could be stored.")


def consume(client, secret):
    """The hand-off for ``secret``, deleted as it is read; None if none.

    Malformed secrets and stored values are refused without detail.
    """
    if type(secret) is not str or SECRET.fullmatch(secret) is None:
        return None
    raw = client.eval(CONSUME, 1, _key(secret))
    if raw is None:
        return None
    try:
        record = json.loads(raw)
        value = {
            name: UUID(record[name])
            for name in ("admin", "session", "family", "campaign")
        }
        value["binding"] = str(record["binding"])
        value["mode"] = str(record["mode"])
        return value
    except (ValueError, KeyError, TypeError, UnicodeError):
        return None


def bound(record, binding):
    """Whether ``binding`` (the cookie's value) is the hand-off's own."""
    if type(binding) is not str or SECRET.fullmatch(binding) is None:
        return False
    return hmac.compare_digest(record["binding"], _digest(binding))


def may_open(principal):
    """Open form needs the Timeline's report access and Family codes."""
    return allows(principal, Capability.CAMPAIGN_REPORT) and allows(
        principal, Capability.FAMILY_CODES
    )


# A Testing campaign that its dates and state admit, but whose rehearsal the
# scheduler has not made yet (#3154): the hand-off's sign-in needs it.
NO_REHEARSAL = "no_rehearsal"

# Why Open form is unavailable, in the words every page that offers it uses
# (reports spec, "Open form"). The first two are a Family's own reasons; the
# rest are the campaign's.
REASONS = {
    "no_code": _("Not available: this Family has no code for this campaign."),
    "not_eligible": _(
        "Not available: in the latest ParishSoft data this Family is no longer in "
        "this campaign, so it can't use the Family form."
    ),
    StaffEntryRefusal.NOT_CURRENT: _(
        "Not available: this is not the current campaign."
    ),
    StaffEntryRefusal.RESTORE_REVIEW: _(
        "Not available while a restore review is under way."
    ),
    StaffEntryRefusal.ARCHIVED: _("Not available: this campaign is archived."),
    StaffEntryRefusal.NOT_STARTED: _(
        "Not available until the campaign starts on %(start)s."
    ),
    StaffEntryRefusal.DATES_PASSED: _(
        "Not available: this Testing campaign's dates have passed."
    ),
    # The chosen-Family test page's words for the same wait (#3154).
    NO_REHEARSAL: _(
        "Not available: this campaign's Testing rehearsal has not started yet. "
        "The scheduler makes it within a few minutes when the campaign's dates "
        "haven't passed and the parish data from ParishSoft is up to date."
    ),
    StaffEntryRefusal.OTHER: _("Not available for this campaign now."),
}


@dataclass(frozen=True)
class Refusal:
    """Why Open form is unavailable: a key of ``REASONS`` and, before the
    campaign starts, its start date (the campaign's own calendar date)."""

    reason: str
    start: date | None = None

    @property
    def sentence(self):
        """The reason in words, with the start date in the parish's format."""
        words = REASONS[self.reason]
        return (
            words if self.start is None else words % {"start": parish_date(self.start)}
        )


def rehearsal_refusal(campaign_id):
    """Why the campaign's Testing rehearsal refuses Open form now, or None.

    The rehearsal a Testing sign-in is bound to, read as the hand-off's
    second step reads it (``family_authentication._scope``): the credential
    state's pointer to an active rehearsal, with the go-live gate open. The
    scheduler makes the rehearsal; until then every Testing code, link and
    Open form is refused (#3154). Start go-live closes the gate and clears
    the pointer, and the scheduler makes no rehearsal until Stop or Cancel
    go-live opens it again, so that window gets the go-live words (OTHER),
    not the wait's (#3170).
    """
    gate, state = CampaignCredentialState.objects.filter(
        campaign_id=campaign_id
    ).values_list("go_live_gate", "rehearsal_epoch__state").first() or (False, None)
    if gate:
        return Refusal(StaffEntryRefusal.OTHER)
    return None if state == "active" else Refusal(NO_REHEARSAL)


def one_rehearsal_reading():
    """``rehearsal_refusal`` that reads each campaign once, for one request.

    A page that asks both ``campaign_refusal`` and Send to the Testing
    recipient's ``link_email_reasons`` (#3235) passes one of these to both,
    so the two agree and the rehearsal is read once (#3170).
    """
    return cache(rehearsal_refusal)


def campaign_refusal(campaign, system, *, rehearsal=None):
    """Why ``campaign`` refuses Open form now, or None while it admits it.

    From the same facts, clock and admission as the hand-off's second step
    (``family_authentication._scope``), so a page never offers a button that
    step refuses for the campaign's dates or state (#3142), or, in Testing
    mode, for its rehearsal (#3154). ``system`` is the
    ``SystemConfiguration`` row. The rehearsal is read only in Testing and
    only once the dates and state admit Open form; a page that needs this
    answer twice (the directory's Testing notice too) passes it on rather
    than asking again (#3170), or shares its ``rehearsal`` reading
    (``one_rehearsal_reading``).
    """
    reason = staff_entry_refusal(campaign_facts(campaign, system), _now())
    if reason is None:
        if system.mode != "testing":
            return None
        return (rehearsal or rehearsal_refusal)(campaign.pk)
    if reason is StaffEntryRefusal.NOT_STARTED:
        return Refusal(reason, campaign.active_configuration.start_date)
    return Refusal(reason)


def refusal(*, has_code, current=True, eligible=True, campaign=None):
    """Why Open form is unavailable for one Family, or None when it is offered.

    The one decision of the Timeline, a user's Timeline and the POST below.
    ``has_code`` and ``eligible`` (``portal_eligible``) are the Family's,
    ``current`` says its campaign is the current one, and ``campaign`` is that
    campaign's own ``campaign_refusal``. The Family's reasons come first: the
    campaign's start does not cure them.
    """
    if not has_code:
        return Refusal("no_code")
    if not current:
        return Refusal(StaffEntryRefusal.NOT_CURRENT)
    if not eligible:
        return Refusal("not_eligible")
    return campaign


def _return_url(request, family_id):
    """Where Back from the Family form leads: the page Open form was clicked on.

    The form posts that page's address as ``next``. Only two pages are
    accepted: the Family directory, with the filters and sort a link to it
    may carry, and this Family's own timeline. A query the directory's own
    GET would refuse (``link_opens``: another field, such as the private
    name search, or an unknown, blank or repeated value) is dropped, so it
    never reaches the tab's history. Anything else (another host or
    scheme, a value over 1,024 characters, an unknown or other Admin page,
    another Family's timeline) falls back to the timeline
    (``admin_return_path``, SEC-R-002), so ``next`` can never redirect
    anywhere else.
    """
    # Imported here: directory_views imports this module.
    from parishkit.stewardship.reports.directory_views import link_opens

    timeline = reverse("admin:timeline", args=[family_id])
    value = admin_return_path(request.POST.get("next"))
    path, _mark, query = value.partition("?")
    try:
        match = resolve(path)
    except Resolver404:
        return timeline
    if match.view_name != "admin:family_directory":
        return timeline
    return value if link_opens(query) else path


def _refuse_open(principal, family_id):
    """Audit a signed-in Admin's refused Open form as a denied opening.

    Called inside ``open_form``'s transaction. It names the Admin and the
    Family asked for, deployment-owned (the refusal may come before any
    campaign is known), and never a reason.
    """
    record_action(
        Action.FAMILY_FORM_OPENED,
        actor_kind=ActorKind.PORTAL_USER,
        actor_id=principal.identity,
        subject_id=family_id,
        context={"outcome": Outcome.DENIED},
    )


def _refusal(request, *, status=403, why=None):
    """Render the plain Admin refusal for ``request``.

    ``why`` is the ``Refusal`` to name, given only for a user who may open
    forms; without it the page gives no reason.
    """
    response = render(
        request, "stewardship/open-form-refused.html", {"refusal": why}, status=status
    )
    response.stewardship_safe_error = True
    # The refusal log's code for this page's own refusal (#1444).
    return with_status_code(response)


@require_POST
def open_form(request, campaign_id, family_id):
    """Start a hand-off for one Family and post it to the Family form.

    Refused, with one plain page, unless the signed-in Admin may see Family
    codes now, the campaign is the current one and admits Open form now, and
    the Family is in it with a code and may use the portal (``refusal``). The
    page names the reason only to a user who may open forms (#3142). The
    hand-off names the mode, so one made in Testing never opens a Production
    session.
    """
    from .authentication import runtime
    from .sessions import authenticated_admin

    # Where Back leads from the Family form (see open-form-v1.js): the page
    # Open form was clicked on, if it is an allowed one. Worked out before
    # anything is stored or audited.
    return_url = _return_url(request, family_id)
    try:
        service = runtime()
        with transaction.atomic():
            principal = authenticated_admin(request, store=service.store, activity=True)
            if principal is None:
                return _refusal(request)
            if not may_open(principal):
                _refuse_open(principal, family_id)
                return _refusal(request)
            system = SystemConfiguration.objects.select_related(
                "active_configuration__parish",
                "current_campaign__active_configuration",
            ).get()
            family = (
                FamilyCampaign.objects.filter(pk=family_id, campaign_id=campaign_id)
                .only("code_ciphertext", "portal_eligible")
                .first()
            )
            # A campaign that is no longer current, or a Family not in it, is
            # refused with no reason: this request cannot tell why.
            if system.current_campaign_id != campaign_id or family is None:
                _refuse_open(principal, family_id)
                return _refusal(request)
            why = refusal(
                has_code=family.code_ciphertext is not None,
                eligible=family.portal_eligible,
                campaign=campaign_refusal(system.current_campaign, system),
            )
            if why is not None:
                _refuse_open(principal, family_id)
                return _refusal(request, why=why)
            binding = secrets.token_urlsafe(32)
            secret = start(
                service.limiter.client,
                {
                    "admin": str(principal.identity),
                    "session": str(request.portal_session.pk),
                    "family": str(family_id),
                    "campaign": str(campaign_id),
                    "mode": system.mode,
                    "binding": _digest(binding),
                },
            )
            # The hand-off is recorded with who opened which Family; the
            # secret and the code are never recorded.
            record_action(
                Action.FAMILY_FORM_OPENED,
                actor_kind=ActorKind.PORTAL_USER,
                actor_id=principal.identity,
                subject_id=family_id,
                parish_id=system.active_configuration.parish.pk,
                campaign_id=campaign_id,
                context={"outcome": Outcome.SUCCEEDED},
            )
        response = render(
            request,
            "stewardship/open-form-handoff.html",
            {
                "secret": secret,
                "action": reverse("family:assisted"),
                "return_url": return_url,
            },
        )
        response["Cache-Control"] = "no-store"
        # Only this browser can redeem the hand-off: the cookie goes to the
        # hand-off's path alone, never to script, and expires with it.
        response.set_cookie(
            BINDING_COOKIE,
            binding,
            max_age=HANDOFF_SECONDS,
            path=BINDING_PATH,
            secure=settings.SESSION_COOKIE_SECURE,
            httponly=True,
            samesite="Strict",
        )
        return response
    except (ConfigError, LimiterUnavailable, RedisError):
        return _refusal(request, status=503)


def _same_origin(request):
    """Whether this POST came from one of this origin's own pages.

    The hand-off arrives without a Family-namespace CSRF token (the page that
    posts it is an Admin page), so the check is same-origin, not merely
    same-site: the browser's Origin header must equal this request's exact
    scheme and host, as Django's own CSRF origin check requires, and
    ``Sec-Fetch-Site``, when sent, must say ``same-origin``. The single-use
    secret is the rest of the proof.
    """
    origin = request.headers.get("Origin")
    if request.headers.get("Sec-Fetch-Site", "same-origin") != "same-origin":
        return False
    return origin == f"{request.scheme}://{request.get_host()}"


def _live_admin(record):
    """Whether the hand-off's Admin session is still live and may open forms.

    The session must be the same unrevoked row, within its idle and absolute
    deadlines, for the same Admin, whose current roles still allow Open form.
    """
    from .authentication import runtime
    from .models import PortalSession
    from .sessions import database_now

    row = PortalSession.objects.filter(
        pk=record["session"], principal_id=record["admin"], revoked_at__isnull=True
    ).first()
    if row is None:
        return False
    now = database_now()
    if now >= min(row.expires_at, row.last_activity_at + ADMIN_IDLE):
        return False
    try:
        principal = current_principal(runtime().store, record["admin"])
    except (ObjectDoesNotExist, ConfigError, PermissionError):
        # A removed or disabled portal user, or policy that cannot load.
        return False
    return may_open(principal)


def opener_may_open(user_id):
    """Whether the user who opened an Open form Family session may still use it.

    Called on each request of a Family session Open form started
    (``family_authentication.authenticated_family``, #3036), so the session
    ends once its opener is demoted below Staff, loses the Family pledges
    designation (#3018), or is removed or disabled, whichever path made the
    change (Edit user, a users change, the projection or the upgrade). It is
    the assisted sign-in's own check
    (``stewardship_family_assisted_login_v1``; a database test pins the two
    together): two small SQL functions, each a single-row indexed lookup of
    the active users list, not ``current_principal``'s whole policy reload,
    so it stays cheap on every Family request. The opener's Admin session is
    not checked here: signing out of the Admin portal leaves the Family
    session as it is.
    """
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT public.stewardship_export_authorized_v1(%s)"
            " AND public.stewardship_pledges_authorized_v1(%s)",
            [user_id, user_id],
        )
        return cursor.fetchone()[0] is True


@dataclass(frozen=True)
class FormFamily:
    """Whose form an Open form session has open, for the notice at its top.

    ``name`` is the Campaign Family directory's (None when the ParishSoft data
    can't give one: no current data, a Family missing from it, or one without
    a name), ``envelope`` the envelope number (None without one; 0 means none
    too, and many Families can have it) and ``duid`` the Family DUID.
    ``submitted_at`` is the Family's latest response before this page was
    drawn, or None, and ``by_staff`` whether Staff entered that one.
    """

    duid: int
    name: str | None = None
    envelope: int | None = None
    submitted_at: datetime | None = None
    by_staff: bool = False


def form_family(session):
    """The ``FormFamily`` of ``session``, a Family session Open form started.

    None for a Family's own session: its page names no Family this way, and
    nothing is read for it (#4352). The notice is display only, so a read
    that fails is logged, and None opens the form with the notice's fixed
    words alone. In a caller's transaction it gets a savepoint, so that
    transaction stays usable.
    """
    if session.assisted_by_id is None:
        return None
    isolate = transaction.atomic if connection.in_atomic_block else nullcontext
    try:
        with isolate():
            return _read_form_family(session)
    except Exception as error:
        emit_failure(
            error,
            event=Event.REPORT_SHAPING_FAILED,
            level=logging.WARNING,
            name_class=True,
        )
        return None


def _read_form_family(session):
    """``form_family``'s four small reads.

    The DUID, the current snapshot, that Family and its heads in it, and the
    latest response of the session's own mode (in Testing, of its rehearsal),
    which is the one the form starts from (``baselines.effective_submission``).
    """
    from parishkit.stewardship.responses.models import Submission

    duid = FamilyCampaign.objects.values_list("family_duid", flat=True).get(
        pk=session.family_id
    )
    known = snapshot_family_facts(current_snapshot(), [duid]).get(duid)
    submitted_at, entered_by_id = (
        Submission.objects.filter(
            family_id=session.family_id,
            mode="test" if session.mode == "testing" else "live",
            rehearsal_epoch_id=session.rehearsal_epoch_id,
        )
        .order_by("-family_version")
        .values_list("submitted_at", "entered_by_id")
        .first()
    ) or (None, None)
    return FormFamily(
        duid,
        name=(known.name or None) if known else None,
        envelope=(known.envelope or None) if known else None,
        submitted_at=submitted_at,
        by_staff=entered_by_id is not None,
    )


def _family_code(service, record):
    """The hand-off Family's code, or None when the hand-off cannot be used.

    None for no hand-off, an Admin session or role that has ended, or a
    Family that is gone or has no code. The code is decrypted under the
    key-set lock, as the Timeline does, and never leaves this call
    except into the ordinary code sign-in.
    """
    if record is None or not _live_admin(record):
        return None
    # The key-set lock is transaction-scoped: read and decrypt under it.
    with transaction.atomic():
        family = FamilyCampaign.objects.filter(
            pk=record["family"], campaign_id=record["campaign"]
        ).first()
        if family is None or not family.code_ciphertext:
            return None
        with key_set_lock(service.general, service.mac):
            return service.general.decrypt(
                family.code_ciphertext, context=code_context(family.pk)
            ).decode("ascii")


def _assist_refused(request):
    """The Family-side refusal: one page for every reason, never cached."""
    response = render(request, "stewardship/family-assist-refused.html", status=403)
    response.stewardship_safe_error = True
    response["Cache-Control"] = "no-store"
    return response


@csrf_exempt
@require_POST
def assisted(request):
    """Redeem a hand-off: sign in as the Family, marked as opened by Staff.

    Every refusal (a used, expired or unknown hand-off, another site, a
    session or role that has ended, a Family no longer admitted) shows the
    same page. The hand-off is spent by the first attempt either way.
    """
    from .family_authentication import (
        _ip_counter,
        denied,
        issue_family,
        lookup,
    )
    from .family_authentication import runtime as family_runtime

    try:
        service = family_runtime()
        if not _same_origin(request):
            return _assist_refused(request)
        ip = _ip_counter(service, request.client_address)
        delay = service.limiter.counters([ip])
        # Only Staff post a hand-off, so its "too many attempts" and
        # "unavailable" pages lead back to the Admin portal (#3114).
        if delay:
            return denied(status=429, retry=delay, assisted=True)
        record = consume(service.limiter.client, request.POST.get("handoff"))
        if record is not None and not bound(
            record, request.COOKIES.get(BINDING_COOKIE)
        ):
            record = None
        code = _family_code(service, record)
        # Open form's admission, which also holds after the campaign closes
        # (#2294): only this hand-off asks for it, never a Family's own code.
        identity = lookup(service, code=code, assisted=True) if code else None
        # Only the hand-off's Family, in the mode Open form was clicked in.
        if (
            identity is not None
            and identity[0] == record["family"]
            and identity[2] == record["mode"]
            and issue_family(
                request,
                service,
                identity,
                code=code,
                assisted_by=record["admin"],
                assisted_session=record["session"],
            )
        ):
            response = HttpResponseRedirect("/family/")
        else:
            service.limiter.counters([ip], failure=True)
            response = _assist_refused(request)
        response.delete_cookie(BINDING_COOKIE, path=BINDING_PATH, samesite="Strict")
        return response
    except (LimiterUnavailable, ConfigError, RedisError, CryptographicError):
        return denied(status=503, retry=5, assisted=True)


def mark(request, row_id, admin_id):
    """Record on the new Family session who opened it, and audit that.

    Called by ``issue_family`` inside its sign-in transaction. The record
    names the session row it belongs to, so it marks only that session.
    """
    request.session[SESSION_KEY] = {"by": str(admin_id), "session": str(row_id)}
    AuditEvent.objects.create(
        event_type="family_assisted_login", subject_id=row_id, actor_id=admin_id
    )


def entered_by(request, session):
    """The Admin who opened this Family session through Open form, or None."""
    value = request.session.get(SESSION_KEY)
    if not isinstance(value, dict) or value.get("session") != str(session.pk):
        return None
    try:
        return UUID(value["by"])
    except (KeyError, TypeError, ValueError):
        return None
