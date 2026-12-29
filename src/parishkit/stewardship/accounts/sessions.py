"""Separate PostgreSQL cookie namespaces and live policy-based Admin sessions."""

import hashlib
import json
from datetime import timedelta
from importlib import import_module

from django.conf import global_settings, settings
from django.contrib.sessions.exceptions import SessionInterrupted
from django.core.exceptions import ImproperlyConfigured
from django.db import connection, transaction
from django.db.models import F, Q, Value
from django.db.models.functions import Greatest
from django.middleware.csrf import (
    CSRF_ALLOWED_CHARS,
    CSRF_SECRET_LENGTH,
    REASON_CSRF_TOKEN_MISSING,
    REASON_NO_CSRF_COOKIE,
    CsrfViewMiddleware,
    InvalidTokenFormat,
    RejectRequest,
    _check_token_format,
    _does_token_match,
)
from django.utils import timezone
from django.utils.cache import patch_vary_headers
from django.utils.http import http_date

from parishkit.automation.requests import is_automation_request
from parishkit.stewardship.audit.models import AuditEvent
from parishkit.stewardship.web.namespaces import ADMIN_PREFIX, cookie_namespace
from parishkit.stewardship.web.refusals import AccessDenied, TypedRefusal, mark_recorded
from parishkit.stewardship.web.security import FORM_CAUSE, RefusedForm

from .admin_caller import AUTOMATION, WEB, as_caller
from .admin_session_store import STORED_FORM, stored_key
from .admin_session_store import SessionStore as AdminSessionStore
from .models import AdminRevocation, PortalSession, PortalUser
from .policy import current_principal
from .runtime_models import SystemConfiguration
from .session_policy import (
    ADMIN_ABSOLUTE as ADMIN_ABSOLUTE,
)
from .session_policy import (
    ADMIN_IDLE as ADMIN_IDLE,
)
from .session_policy import (
    FAMILY_ABSOLUTE as FAMILY_ABSOLUTE,
)
from .session_policy import (
    FAMILY_IDLE as FAMILY_IDLE,
)

# How long the cleanup leaves a session that the campaign's close has just
# ended (#3732). A campaign ends at midnight, when an hourly cleanup is due too,
# and an open form learns why it was refused only from its row, at its next
# beat, within about 30 seconds. The session is revoked, so it admits nothing.
CLOSED_KEPT = timedelta(minutes=15)


# The request attribute holding the authority an automatic read was admitted
# with on a session issued under another one (``authenticated_admin``, #3991).
READ_AUTHORITY = "stewardship_read_authority"
# The request attribute with which a view leaves the browser's session cookie as
# it is: the Family form's background sign-out (#4242), and nothing else.
COOKIE_LEFT = "stewardship_cookie_left"


def _save(session):
    """Save a changed session; one deleted meanwhile has ended."""
    try:
        session.save()
    except import_module(settings.SESSION_ENGINE).UpdateError:
        raise SessionInterrupted("Session ended; please log in again.") from None


class NamespacedSessionMiddleware:
    """Only cookie transport is shared; no endpoint imports the other namespace."""

    def __init__(self, get_response):
        self.get_response = get_response
        self.store = import_module(settings.SESSION_ENGINE).SessionStore

    def __call__(self, request):
        """Django save/expiry semantics without per-request global setting changes."""
        name, _, path = cookie_namespace(request)
        # Admin keys are stored only as digests (#995); Family keys are not.
        key = request.COOKIES.get(name)
        if is_automation_request(request):
            # A request the automation dispatcher built (#2779) arrives with
            # its command session's store attached by the session adapter;
            # it reads no cookie. Only that class, which no web server
            # creates, takes this branch.
            if path != ADMIN_PREFIX or getattr(request, "session", None) is None:
                raise SessionInterrupted("Session ended; please log in again.")
            store = None
        elif path == ADMIN_PREFIX:
            store = AdminSessionStore
        else:
            store = self.store
            # A Family cookie holding an Admin digest (read from the
            # database) must not open that Admin row's Django session.
            # No Family key has this form, so no Family session is lost.
            if key is not None and STORED_FORM.fullmatch(key):
                key = None
        if store is not None:
            request.session = store(key)
        response = self.get_response(request)
        session = request.session
        if session.accessed:
            patch_vary_headers(response, ("Cookie",))
        if getattr(request, COOKIE_LEFT, False) is True:
            # The session ended in the database; its cookie admits nothing.
            pass
        elif session.is_empty():
            # A read the page makes leaves an ended session's cookie alone: a
            # slow answer would take away the one a new sign-in brought (#4061).
            if name in request.COOKIES and not automatic_read(request):
                response.delete_cookie(path=path, key=name, samesite="Lax")
        elif getattr(request, READ_AUTHORITY, None) is not None:
            # An automatic read on a session that the next request a person
            # makes replaces (#3991). Keep what the view stored, but send no
            # cookie: a slow answer would put this key back over the new one.
            if session.modified and response.status_code < 500:
                _save(session)
        elif (
            session.modified or getattr(session, "stewardship_persisted", False)
        ) and response.status_code < 500:
            # The Family cookie carries no end time, so it goes when the
            # browser closes and a shared computer keeps no household signed
            # in (#3737). The server's own limits (authenticated_family) end
            # the session either way. The Admin cookie names its end.
            lifetime = {}
            if path == ADMIN_PREFIX:
                age = session.get_expiry_age()
                lifetime = {
                    "max_age": age,
                    "expires": http_date(timezone.now().timestamp() + age),
                }
            if session.modified:
                _save(session)
            response.set_cookie(
                name,
                session.session_key,
                path=path,
                secure=settings.SESSION_COOKIE_SECURE,
                httponly=True,
                samesite="Lax",
                **lifetime,
            )
        return response


# The request attribute that marks a view's request for the header-only token
# check (``csrf_header_only``).
HEADER_TOKEN_ONLY = "stewardship_csrf_header_only"
# Its refusal of a well-formed token made for another secret.
REASON_HEADER_TOKEN_OLD = "CSRF token incorrect."


def csrf_header_only(view):
    """Check this POST view's CSRF token from the X-CSRFToken header only.

    Django's check reads ``request.POST`` for the form's token before it
    looks at the header, and for a multipart request that reads and spools
    the whole body. A large-upload route (Past campaigns' Review, #1018;
    last year's starting file, #527; hosted files' upload, #4282)
    must refuse an unauthorized request before anything reads its body, so
    its page script sends the token in the header and this mark makes the
    middleware look nowhere else: a request without the header is refused
    with the body unread. The origin and referer checks are unchanged.
    """
    setattr(view, HEADER_TOKEN_ONLY, True)
    return view


class NamespacedCsrfMiddleware(CsrfViewMiddleware):
    """Django CSRF checks with one secret cookie per session namespace.

    Django reads a single global CSRF_COOKIE_NAME, so a Family login's
    rotate_token() used to invalidate tokens rendered in open Admin pages in
    the same browser, and vice versa. Only the two cookie hooks change; token
    masking, comparison, origin/referer checks and rotation are Django's.
    Rotation on login or privilege change still replaces the secret, now only
    within its own namespace. CSRF_USE_SESSIONS is not used because it would
    persist a database session for every anonymous sign-in page view.

    The namespace supplies the cookie name and path; CSRF_COOKIE_DOMAIN,
    AGE, SECURE, HTTPONLY and SAMESITE apply as usual. Settings this class
    would silently ignore refuse to load instead. A view marked
    ``csrf_header_only`` takes its token from the header alone.
    """

    def __init__(self, get_response):
        """Refuse CSRF settings that the namespaced cookies cannot honor."""
        if (
            settings.CSRF_USE_SESSIONS
            or settings.CSRF_COOKIE_NAME != global_settings.CSRF_COOKIE_NAME
            or settings.CSRF_COOKIE_PATH != global_settings.CSRF_COOKIE_PATH
        ):
            raise ImproperlyConfigured(
                "Namespaced CSRF cookies set their own name and path and "
                "do not support CSRF_USE_SESSIONS."
            )
        super().__init__(get_response)

    def process_view(self, request, callback, callback_args, callback_kwargs):
        """Mark a ``csrf_header_only`` view's request, then check as Django does."""
        if getattr(callback, HEADER_TOKEN_ONLY, False) is True:
            setattr(request, HEADER_TOKEN_ONLY, True)
        return super().process_view(request, callback, callback_args, callback_kwargs)

    def _check_token(self, request):
        """Check the token, marking a refused form whose cause is known.

        The check itself is ``_compare_token``'s, and its refusal always goes
        on. The mark (``FORM_CAUSE``) only picks the words of the page that
        answers a person (``web.error_pages``, #3456), and needs both:

        - the form is known to come from this site. Django runs this step
          only after a sent Origin, or over HTTPS without one the Referer,
          has passed. A plain HTTP post with neither was never checked, so
          it is not marked;
        - the browser sent no CSRF cookie, or the token was missing (or not
          received, its upload cut short) or a well-formed one for another
          secret (``_known_causes``). Anything else, such as a malformed
          token, is not marked.

        An unmarked refusal gets the neutral words, so a reason that Django
        adds or rewords is neutral too.
        """
        try:
            return self._compare_token(request)
        except RejectRequest as refused:
            own_site = "HTTP_ORIGIN" in request.META or request.is_secure()
            cause = self._known_causes().get(refused.reason)
            if own_site and cause is not None:
                setattr(request, FORM_CAUSE, cause)
            raise

    def _known_causes(self):
        """The closed refusal reasons that have a page of their own words."""
        old_tokens = (
            REASON_CSRF_TOKEN_MISSING,
            REASON_HEADER_TOKEN_OLD,
            self._bad_token_message("incorrect", "POST"),
            self._bad_token_message("incorrect", settings.CSRF_HEADER_NAME),
        )
        return dict.fromkeys(old_tokens, RefusedForm.OUT_OF_DATE) | {
            REASON_NO_CSRF_COOKIE: RefusedForm.NO_COOKIE
        }

    def _compare_token(self, request):
        """Django's token check, or for a marked view its header-only form.

        The header-only form is Django's own check with the ``request.POST``
        lookup left out, so it never reads the body: the namespace secret
        must exist and the X-CSRFToken header must match it.
        """
        if getattr(request, HEADER_TOKEN_ONLY, False) is not True:
            return super()._check_token(request)
        try:
            secret = self._get_secret(request)
        except InvalidTokenFormat as exc:
            raise RejectRequest(f"CSRF cookie {exc.reason}.") from None
        if secret is None:
            raise RejectRequest(REASON_NO_CSRF_COOKIE)
        token = request.META.get(settings.CSRF_HEADER_NAME, "")
        if not token:
            raise RejectRequest(REASON_CSRF_TOKEN_MISSING)
        try:
            _check_token_format(token)
        except InvalidTokenFormat as exc:
            raise RejectRequest(f"CSRF token {exc.reason}.") from None
        if not _does_token_match(token, secret):
            raise RejectRequest(REASON_HEADER_TOKEN_OLD)
        return None

    def _get_secret(self, request):
        """Read the namespace secret; a malformed value is replaced, not trusted."""
        secret = request.COOKIES.get(cookie_namespace(request)[1])
        if secret is None:
            return None
        # These cookies never held Django's pre-4.0 masked form, so only an
        # unmasked secret is well formed.
        if len(secret) != CSRF_SECRET_LENGTH or set(secret) - set(CSRF_ALLOWED_CHARS):
            raise InvalidTokenFormat("malformed")
        return secret

    def _set_csrf_cookie(self, request, response):
        """Write the secret with the global CSRF cookie attributes, per namespace."""
        _, name, path = cookie_namespace(request)
        secret = request.META["CSRF_COOKIE"]
        if automatic_read(request) and request.COOKIES.get(name) == secret:
            # Django sends the cookie again to renew its age, which a read
            # the page makes need not do: a slow answer would put this secret
            # back over the one a person's request brought meanwhile (#3991).
            return
        response.set_cookie(
            name,
            secret,
            max_age=settings.CSRF_COOKIE_AGE,
            domain=settings.CSRF_COOKIE_DOMAIN,
            path=path,
            secure=settings.CSRF_COOKIE_SECURE,
            httponly=settings.CSRF_COOKIE_HTTPONLY,
            samesite=settings.CSRF_COOKIE_SAMESITE,
        )
        patch_vary_headers(response, ("Cookie",))


def database_now():
    """Use the authoritative database clock for session admission and expiry."""
    with connection.cursor() as cursor:
        cursor.execute("SELECT statement_timestamp()")
        return cursor.fetchone()[0]


def revocation_epoch():
    """Offline recovery invalidates earlier OAuth states and session metadata."""
    latest = AdminRevocation.objects.order_by("-created_at", "-id").first()
    return str(latest.pk) if latest else "initial"


def last_restore_at(configuration=None):
    """When the latest restore's review was opened, or None if there was none.

    Whatever was signed in or signing in by then came out of the restored
    backup, and is over (#3727): the ``restore_begin`` transition that closes
    the site is itself what ends a Family session and a pending Google
    sign-in, so both end in the transaction that opens the review. Family
    session rows are left as restored, because the admin-recovery login may
    not write them (``stewardship_boundary_scrub_v1``); each is recorded as
    ended when it is next presented. The transition's own time comes from the
    database clock, as a session's does, so a clock set back after the restore
    refuses new sign-ins until that time passes (the backup runbook has the
    operator check it first). The transition guard refuses a backup time later
    than that clock, so a slow clock can miss only a sign-in made while the
    backup itself ran. ``configuration`` is the runtime row a caller already
    read; a site never restored needs no further query.
    """
    from parishkit.stewardship.campaigns.models import RuntimeTransition

    runtime = configuration or SystemConfiguration.objects.first()
    if runtime is None or runtime.restore_id is None:
        return None
    return (
        RuntimeTransition.objects.filter(
            action="restore_begin", restore_id=runtime.restore_id
        )
        .values_list("created_at", flat=True)
        .first()
    )


def end_restored_admin_sessions(*, correlation_id):
    """End every Admin session a restored database holds (#3727).

    ``begin_review`` calls this in the transaction that opens the review, as
    the admin-recovery login with web stopped, so every row predates the
    restore. Like offline Administrator recovery it ends all unrevoked rows,
    and with that login's columns only; like every other ending it records
    one ``admin_revoked`` event per session, whose actor is the person signed
    out. The inserts are plain because that login cannot read audit events.
    """
    if not connection.in_atomic_block:
        raise RuntimeError("Ending restored sessions requires the review transaction.")
    with connection.cursor() as cursor:
        cursor.execute(
            "UPDATE public.stewardship_portal_session "
            "SET revoked_at=GREATEST(statement_timestamp(),last_activity_at), "
            "version=version+1, actor_id=NULL, correlation_id=%s "
            "WHERE revoked_at IS NULL RETURNING id, principal_id",
            [correlation_id],
        )
        ended = cursor.fetchall()
        if ended:
            cursor.execute(
                "INSERT INTO public.stewardship_audit_event "
                "(id, actor_id, correlation_id, event_type, subject_id) "
                "SELECT gen_random_uuid(), principal, %s, 'admin_revoked', session "
                "FROM unnest(%s::uuid[], %s::uuid[]) AS ended(session, principal)",
                [
                    correlation_id,
                    [session for session, _ in ended],
                    [principal for _, principal in ended],
                ],
            )


def _authority_fingerprint(principal):
    """Detect privilege transitions without treating stored scopes as authority."""
    value = json.dumps(
        [sorted(principal.roles), sorted(principal.ministries)],
        separators=(",", ":"),
    ).encode()
    return hashlib.sha256(value).hexdigest()


def _rotate_authority(caller, row, principal, now):
    """Replace a locked session keeping its Google sign-in instant and lifetime.

    Django's cycle_key deletes its protected parent, so create a new parent and
    metadata explicitly. Revoked metadata stays available for ordered cleanup.
    Concurrent requests holding the old cookie see only the revoked row. Only
    a web caller rotates; the caller also rotates the request's CSRF token.
    """
    _revoke(row, now, "admin_privileges_changed")
    session = AdminSessionStore()
    session["principal"] = str(row.principal_id)
    session["recovery_epoch"] = caller.session.get("recovery_epoch")
    session["authority_fingerprint"] = _authority_fingerprint(principal)
    session.set_expiry(row.expires_at)
    session.save()
    # The response may next acquire a read-only guard. Transport still needs a
    # Set-Cookie, but must not repeat this already committed parent-row write.
    session.modified = False
    session.stewardship_persisted = True
    replacement = PortalSession.objects.create(
        session_id=session.stored_key,
        principal_id=row.principal_id,
        authenticated_at=row.authenticated_at,
        last_activity_at=row.last_activity_at,
        expires_at=row.expires_at,
        actor_id=row.principal_id,
    )
    caller.replace_session(session)
    return replacement


def _revoke(row, now, reason):
    """One locked revocation creates exactly one safe permanent audit envelope."""
    if row.revoked_at is None:
        PortalSession.objects.filter(pk=row.pk).update(
            revoked_at=max(now, row.last_activity_at, row.authenticated_at),
            version=F("version") + 1,
        )
        AuditEvent.objects.create(
            event_type=reason,
            actor_id=row.principal_id,
            subject_id=row.pk,
        )


def end_admin(request, *, reason="admin_logout"):
    """Invalidate authority immediately; ordered cleanup later removes the parent."""
    if reason not in {
        "admin_logout",
        "admin_reauthenticated",
        "admin_revoked",
        "admin_timeout",
    }:
        raise ValueError("Unknown session-ending reason.")
    with transaction.atomic():
        row = (
            PortalSession.objects.select_for_update()
            .filter(session_id=stored_key(request.session))
            .first()
        )
        if row:
            _revoke(row, database_now(), reason)
    request.session = AdminSessionStore()


def create_admin_session(
    principal, *, now, authenticated_at, expires_at, session=None, data=None
):
    """Store one new Admin session and its PortalSession row: the shared core.

    ``issue_admin`` passes the request's session store after a verified
    sign-in; an Admin automation command passes none (a new store is made)
    and adds its automation marker through ``data``. Neither ends another
    session here, and neither records an audit event here. Returns the
    session store and the row. The store must be the Admin store, which
    keeps only the key's digest (#995); any other store is refused.
    """
    if session is None:
        session = AdminSessionStore()
    if not isinstance(session, AdminSessionStore):
        raise TypeError("An Admin session needs the Admin session store.")
    session["principal"] = str(principal.identity)
    session["recovery_epoch"] = revocation_epoch()
    session["authority_fingerprint"] = _authority_fingerprint(principal)
    for key, value in (data or {}).items():
        session[key] = value
    session.set_expiry(expires_at)
    session.save()
    row = PortalSession.objects.create(
        session_id=session.stored_key,
        principal_id=principal.identity,
        authenticated_at=authenticated_at,
        last_activity_at=now,
        expires_at=expires_at,
        actor_id=principal.identity,
    )
    return session, row


def issue_admin(request, user_id, *, store, authenticated_at):
    """Issue only after verified identity and fresh current-policy authorization."""
    principal = current_principal(store, user_id)
    if not principal.roles:
        raise PermissionError("Administration access is unavailable.")
    end_admin(request, reason="admin_reauthenticated")
    with transaction.atomic():
        now = database_now()
        if timezone.is_naive(authenticated_at) or authenticated_at > now:
            raise PermissionError("Verified Google authentication is required.")
        # Ordinary Google SSO may predate this application session. Its signed
        # time is what privileged actions record, not the session's limit.
        _, row = create_admin_session(
            principal,
            now=now,
            authenticated_at=authenticated_at,
            expires_at=now + ADMIN_ABSOLUTE,
            session=request.session,
        )
        AuditEvent.objects.create(
            event_type="admin_login", actor_id=user_id, subject_id=row.pk
        )
    return principal


# The header a page's automatic re-read of its own address sends (ui-v1.js,
# UX conventions "Pages that update themselves", #1586): the reader did not
# act, so a view whose ordinary load renews the sign-in reads passively
# instead. A client can only lower its own request's effect with it: a read
# it marks is allowed what the same read without the mark is, or less.
PASSIVE_READ_HEADER = "X-ParishKit-Read"


def passive_read(request):
    """Whether ``request`` is a page's automatic re-read of itself (#1586)."""
    return request.headers.get(PASSIVE_READ_HEADER) == "passive"


def automatic_read(request):
    """Whether ``request`` is an automatic re-read that must stay passive.

    Only a GET or HEAD qualifies (#1985): a POST is always the reader's own
    action, so a header on it is ignored and it renews the sign-in as usual.
    Passive changes nothing but that renewal, the ``automatic`` mark on an
    audited view, and when a session whose roles or Ministries changed is
    replaced (``authenticated_admin``, #3991): the session, role and
    capability checks run as for any other request. A command's
    ``AdminCaller`` has no method and is never one.
    """
    return getattr(request, "method", None) in {"GET", "HEAD"} and passive_read(request)


def authenticated_admin(
    caller, *, store, activity=False, read_only=False, stale_authority=False
):
    """Re-evaluate policy every time; passive status/presence calls never renew idle.

    ``stale_authority`` (read-only checks only) admits a session whose roles or
    Ministries changed since it was issued, without rotating it: a changed role
    is not a signed-out session (#755). Only two callers use it: the session
    status endpoint, which reveals only deadlines, whose session it is and
    that person's CSRF token, and the Google
    callback, which only sends such a browser to Home (#4021). The next
    ordinary page rotates the session as usual.

    An automatic read (``automatic_read``) whose view renews nothing is held
    to the new roles and Ministries like any request, but leaves the rotation
    to the next request a person makes (#3991): the page may end the read
    before its answer, and the new cookie, arrives. The request keeps the
    authority it was admitted with (``READ_AUTHORITY``), so a read-only
    recheck still refuses it when that changes again. A view's first
    admission must therefore not be ``read_only``: that alone refuses every
    session issued under other roles, marked or not. The mark can't keep an
    old session going: a request that renews activity always rotates.

    ``caller`` is an ``AdminCaller`` (until the final ADM-11 PR, a Django
    request is still converted). A read-only automation session can never
    record activity, and an automation caller is never rotated: a changed
    authority refuses it instead.

    The two channels never mix. A web request whose session carries the
    automation marker (a command session's key, which never leaves its
    command process) is refused and its sessions are revoked
    (``automation_sessions.refuse_web_session``); a read-only check records
    that once its transaction ends. An automation
    caller is admitted only on its own command session, while its automation
    session is live and its principal still an Administrator.
    """
    from .automation_sessions import MARKER

    if activity and read_only:
        raise ValueError("Read-only authorization cannot renew session activity.")
    if stale_authority and not read_only:
        raise ValueError("Only a read-only check may admit stale authority.")
    caller = as_caller(caller)
    if activity and caller.read_only:
        raise PermissionError("Access is unavailable.")
    if caller.channel == WEB and caller.session.get(MARKER) is not None:
        from .automation_sessions import refuse_web_session

        # The automation_session_refused record stands for this request's
        # refusal: the refusal log adds none (#1403).
        mark_recorded(caller._request)
        if read_only:
            # A read-only check may run inside a read-only snapshot, which
            # cannot write: the refusal is recorded as soon as that
            # transaction ends (at once outside one).
            store = caller.session
            transaction.on_commit(lambda: refuse_web_session(store))
        else:
            refuse_web_session(caller.session)
        return None
    # A read-only recheck has no writes to recover independently. Reuse an
    # enclosing disclosure/audit transaction without two redundant savepoint
    # statements; a database error still makes that whole response fail closed.
    with transaction.atomic(savepoint=not read_only):
        query = PortalSession.objects.all()
        if not read_only:
            query = query.select_for_update()
        row = query.filter(session_id=stored_key(caller.session)).first()
        if row is None or row.revoked_at is not None:
            return None
        now = database_now()
        reason = None
        if (
            now >= min(row.expires_at, row.last_activity_at + ADMIN_IDLE)
            # The server's clock was set back to before the sign-in (#4106): no
            # limit can be judged, and SQL refuses every privileged action on
            # such a session. A new sign-in has the right times.
            or now < row.authenticated_at
        ):
            reason = "admin_timeout"
        elif caller.session.get("recovery_epoch") != revocation_epoch():
            reason = "admin_revoked"
        try:
            principal = (
                current_principal(store, row.principal_id) if not reason else None
            )
        except PortalUser.DoesNotExist:
            principal = None
        if principal is None or not principal.roles:
            reason = reason or "admin_revoked"
        if reason:
            if not read_only:
                _revoke(row, now, reason)
            return None
        if caller.channel != WEB and not _automation_admitted(caller, principal):
            # The command line maps this to an ended session (exit 5); the
            # command ends its command session at exit.
            return None
        authority = _authority_fingerprint(principal)
        issued = caller.session.get("authority_fingerprint")
        if caller.channel == WEB and not activity:
            issued = getattr(caller._request, READ_AUTHORITY, None) or issued
        if issued != authority:
            # A read guard cannot write or rotate a cookie after headers start.
            # Its ordinary admission must first establish a current session.
            # Only the web rotates; automation re-admits on its next command.
            if stale_authority and caller.channel == WEB:
                caller.admitted(row, principal)
                return principal
            if read_only or caller.channel != WEB:
                return None
            if automatic_read(caller._request) and not activity:
                setattr(caller._request, READ_AUTHORITY, authority)
            else:
                row = _rotate_authority(caller, row, principal, now)
                setattr(caller._request, READ_AUTHORITY, None)
        if activity:
            PortalSession.objects.filter(pk=row.pk).update(
                last_activity_at=now,
                version=F("version") + 1,
            )
            row.last_activity_at = now
        caller.admitted(row, principal)
        return principal


def _automation_admitted(caller, principal):
    """Whether an automation caller may act on its command session now.

    Its session must carry the marker naming its own automation session,
    which must be live (``stewardship_automation_live_v1``, the guards' own
    definition), and its principal must still be an Administrator.
    """
    from .automation_sessions import MARKER, is_live

    return (
        caller.session.get(MARKER) == str(caller.automation_session_id)
        and "administrator" in principal.roles
        and is_live(caller.automation_session_id)
    )


class SignInEnded(TypedRefusal, PermissionError):
    """A guard found the Admin's session no longer live at its write (#1547).

    Admission passed moments before, so the session ended in between (an
    hour idle, signed out in another tab, or access removed). Regions that
    answer in place show it as ``signed_out``; nothing was done.
    """

    reason = "denied"


def sign_in_instant(caller, *, irreversible=False, record=True):
    """The sign-in instant a privileged Admin action records (#1547).

    ``caller`` is an ``AdminCaller`` (a Django request is still converted).
    A sign-in of any age admits the action: Google ignores ``max_age`` and
    never sends ``auth_time``, so a recent sign-in proved only a live Google
    browser session, and the Admin portal no longer asks for one. The action
    records the admitted session's Google sign-in instant, which its SQL
    guard compares with the live session row. A web caller always has one
    once admitted. An automation caller must hold a live, full-scope
    automation session (``_automation_instant``); its use is reported
    unless ``record`` is false, and ``irreversible`` marks the actions whose
    notice is ``irreversible`` (the Production confirmation and pre-start
    withdrawal); the web ignores both.
    """
    caller = as_caller(caller)
    if caller.channel == AUTOMATION:
        if record and caller.confirmed is False:
            # The generic interface's --yes rule, enforced where the action
            # is taken (AUTO-R-010): a privileged form the page document did
            # not mark is still refused, inside the action's transaction,
            # before anything changes. A passive check never refuses.
            from parishkit.automation.errors import ConfirmationRequired

            raise ConfirmationRequired("This privileged action needs --yes.")
        instant = _automation_instant(caller)
        if record:
            _record_automation_notice(caller, irreversible=irreversible)
        return instant
    row = caller.portal_session
    if caller.channel != WEB or row is None:
        raise AccessDenied("Access is unavailable.")
    return row.authenticated_at


def _automation_instant(caller):
    """A privileged automation command needs a live, full-scope session.

    The automation session row is locked ``FOR SHARE`` in the caller's
    transaction, so an ending (revocation, logout, role loss) waits for the
    action to commit, and an ending that committed first is seen here. The
    session must be live (``stewardship_automation_live_v1``: unrevoked,
    unexpired, its principal still an Administrator, no later recovery), of
    full scope and the admitted principal's, and the command session must
    carry its sign-in instant. That instant is returned: the action records
    it as the page records its session's sign-in, and the SQL guards bind it
    to the command session's row. A read-only session never passes. It must
    run in the action's transaction: outside one, the lock would end at once
    and prove nothing about the action's commit.
    """
    row = caller.portal_session
    if caller.read_only or row is None or caller.principal is None:
        raise AccessDenied("This needs a full-scope session.")
    if not connection.in_atomic_block:
        from parishkit.stewardship.storage import StorageInvariantError

        raise StorageInvariantError(
            "A privileged automation command needs its transaction."
        )
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT a.scope,a.principal_id,a.authenticated_at,"
            "public.stewardship_automation_live_v1(a.id) "
            "FROM public.stewardship_automation_session a WHERE a.id=%s FOR SHARE",
            [caller.automation_session_id],
        )
        found = cursor.fetchone()
    if (
        found is None
        or found[0] != "full"
        or found[1] != caller.principal.identity
        or found[2] != row.authenticated_at
        or found[3] is not True
    ):
        raise AccessDenied("This needs a live full-scope session.")
    return found[2]


def _record_automation_notice(caller, *, irreversible):
    """Tell Administrators that an automation session ran a privileged command.

    Once per state-changing command (the command line sets ``command_type``;
    a read or preview has none and records nothing), in the action's own
    transaction so it commits or rolls back with the action. "Once" is per
    invocation and per kind, read from the database: a notice of the same
    kind, session and correlation already recorded suppresses another (an
    attempt that rolled back left none, so a retried attempt records again;
    an irreversible command after a privileged one still records its own
    notice and incident): an
    ``automation_fresh_gate`` audit event (the Administrator as actor, the
    automation session as subject; the name predates #1547) marks a
    privileged action an automation session ran, and a dashboard notice
    names the session, command and campaign. An irreversible action's
    notice is ``irreversible`` and also observes the
    ``automation_irreversible`` incident, which emails and posts to Slack
    after commit.
    """
    from parishkit.stewardship.audit.schemas import Action, ActorKind, Outcome
    from parishkit.stewardship.audit.services import record_action
    from parishkit.stewardship.jobs.operational_content import IncidentKind

    from .automation_models import AutomationNotice
    from .automation_sessions import notify, observe

    if caller.command_type is None:
        return
    if (
        caller.correlation_id is not None
        and AutomationNotice.objects.filter(
            automation_session_id=caller.automation_session_id,
            correlation_id=caller.correlation_id,
            kind="irreversible" if irreversible else "fresh_gated",
        ).exists()
    ):
        return
    record_action(
        Action.AUTOMATION_FRESH_GATE,
        actor_kind=ActorKind.PORTAL_USER,
        actor_id=caller.principal.identity,
        subject_id=caller.automation_session_id,
        context={"outcome": Outcome.SUCCEEDED},
    )
    notify(
        "irreversible" if irreversible else "fresh_gated",
        caller.automation_session,
        command_type=caller.command_type,
        campaign_id=caller.campaign_id,
        actor_id=caller.principal.identity,
    )
    if irreversible:
        observe(IncidentKind.AUTOMATION_IRREVERSIBLE)


def record_policy_change(caller, actor_id):
    """Tell Administrators an automation session made a high-impact change.

    The page's own path calls this inside the change's durable transaction
    (the configuration request it records) for a change to user access,
    integration keys or notification settings: a user change that grants,
    demotes or deletes an Administrator, a Slack settings change or
    removal, a key replacement, Finish switching to the new key and the
    backup key change (admin-automation spec, "Notifications" and "Audit
    attribution"; #2779). A web caller records nothing. An automation
    caller records one ``policy_change`` notice naming the session and the
    acting Administrator (never a value of the change) and observes the
    ``automation_policy_change`` incident, so it commits or rolls back
    with the change. The page decides it, from what the change does, so
    no option of the command line can leave it out. Once per invocation:
    a notice of this kind already recorded for the session and correlation
    suppresses a second.
    """
    from parishkit.stewardship.jobs.operational_content import IncidentKind

    from .automation_models import AutomationNotice
    from .automation_sessions import notify, observe

    caller = as_caller(caller)
    if caller.channel != AUTOMATION:
        return
    if (
        caller.correlation_id is not None
        and AutomationNotice.objects.filter(
            automation_session_id=caller.automation_session_id,
            correlation_id=caller.correlation_id,
            kind="policy_change",
        ).exists()
    ):
        return
    notify(
        "policy_change",
        caller.automation_session,
        command_type=caller.command_type,
        actor_id=actor_id,
    )
    observe(IncidentKind.AUTOMATION_POLICY_CHANGE)


def cleanup_admin_sessions(*, batch_size=500):
    """Delete protected metadata before parents, retaining opaque audit attribution.

    The automation maintenance task runs this as the general worker, which
    may read only the session columns named below and never a session key,
    so the query is limited to them and the Django sessions are deleted by
    ``stewardship_admin_session_purge_v1``, which finds the keys itself and
    deletes only those of ended rows. The rows go next, in the same
    transaction, so the deferred foreign key holds at commit.
    """
    if type(batch_size) is not int or not 1 <= batch_size <= 1000:
        raise ValueError("Session cleanup requires a bounded batch size.")
    with transaction.atomic():
        now = database_now()
        rows = list(
            PortalSession.objects.select_for_update(skip_locked=True)
            .only(
                "id",
                "principal_id",
                "authenticated_at",
                "last_activity_at",
                "expires_at",
                "revoked_at",
                "version",
            )
            .filter(
                Q(revoked_at__isnull=False)
                | Q(expires_at__lte=now)
                | Q(last_activity_at__lte=now - ADMIN_IDLE)
            )
            .order_by("expires_at", "pk")[:batch_size]
        )
        pending = [row for row in rows if row.revoked_at is None]
        PortalSession.objects.filter(pk__in=[row.pk for row in pending]).update(
            revoked_at=Greatest(
                Value(now), F("last_activity_at"), F("authenticated_at")
            ),
            version=F("version") + 1,
        )
        AuditEvent.objects.bulk_create(
            [
                AuditEvent(
                    event_type="admin_timeout",
                    actor_id=row.principal_id,
                    subject_id=row.pk,
                )
                for row in pending
            ]
        )
        identifiers = [row.pk for row in rows]
        if identifiers:
            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT public.stewardship_admin_session_purge_v1(%s::uuid[])",
                    [identifiers],
                )
        PortalSession.objects.filter(pk__in=identifiers).delete()
        return len(rows)


def revoke_family_sessions(rows, *, now):
    """End locked Family rows and their audit envelopes in the owner's transaction."""
    from parishkit.stewardship.campaigns.credential_models import FamilySession

    if not connection.in_atomic_block:
        raise RuntimeError("Family revocation requires its owning transaction.")
    pending = [row for row in rows if row.revoked_at is None]
    FamilySession.objects.filter(pk__in=[row.pk for row in pending]).update(
        revoked_at=Greatest(Value(now), F("last_activity_at"), F("authenticated_at")),
        version=F("version") + 1,
    )
    AuditEvent.objects.bulk_create(
        [
            AuditEvent(
                event_type="family_session_ended",
                subject_id=row.pk,
                actor_id=row.family_id,
            )
            for row in pending
        ]
    )


def cleanup_family_sessions(*, batch_size=500):
    """Delete ended Family sessions, their open forms' pins and Django sessions.

    The automation maintenance task runs this hourly as the general worker
    (#2362), which may read only the session columns named below and never
    a session key, so ``stewardship_family_session_purge_v1`` does the
    deleting: it cancels each ended session's open forms, releases their
    source pins and deletes the rows and their Django sessions, returning a
    count. A session that simply lapsed (idle or past its deadline) is
    deleted without a revocation or a ``family_session_ended`` event: that
    event would be dated at cleanup, not when the session ended. A revoked
    session already has its event. A session that the campaign's close ended
    stays for ``CLOSED_KEPT`` first (#3732). Returns how many rows went.
    """
    from parishkit.stewardship.campaigns.credential_models import FamilySession
    from parishkit.stewardship.campaigns.work_locks import work_transaction

    if type(batch_size) is not int or not 1 <= batch_size <= 1000:
        raise ValueError("Session cleanup requires a bounded batch size.")
    with work_transaction():
        now = database_now()
        identifiers = list(
            FamilySession.objects.select_for_update(of=("self",), skip_locked=True)
            .filter(
                Q(revoked_at__isnull=False)
                | Q(expires_at__lte=now)
                | Q(last_activity_at__lte=now - FAMILY_IDLE)
            )
            # The cleanup manifest owns Testing session/baseline/pin units
            # until cancellation releases the gate or its worker deletes them.
            .exclude(
                mode="testing", family__campaign__credential_state__go_live_gate=True
            )
            .exclude(revoked_at__gt=now - CLOSED_KEPT, family__campaign__state="closed")
            .order_by("expires_at", "pk")
            .values_list("pk", flat=True)[:batch_size]
        )
        if not identifiers:
            return 0
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT public.stewardship_family_session_purge_v1(%s::uuid[])",
                [identifiers],
            )
            return cursor.fetchone()[0]


def cleanup_anonymous_sessions(*, batch_size=500):
    """Delete expired anonymous Django sessions and expired OAuth receipts.

    An anonymous session is one no Admin or Family session row names (an
    OAuth sign-in never finished, or a visit that never signed in);
    ``stewardship_anonymous_session_purge_v1`` deletes them for the general
    worker, which never reads a session key. The one-use OAuth state
    receipts are deleted here once expired. Returns both counts.
    """
    from .auth_models import OAuthStateConsumption

    if type(batch_size) is not int or not 1 <= batch_size <= 1000:
        raise ValueError("Session cleanup requires a bounded batch size.")
    with transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT public.stewardship_anonymous_session_purge_v1(%s)",
                [batch_size],
            )
            sessions = cursor.fetchone()[0]
        receipts = list(
            OAuthStateConsumption.objects.filter(expires_at__lte=database_now())
            .order_by("expires_at", "pk")
            .values_list("pk", flat=True)[:batch_size]
        )
        OAuthStateConsumption.objects.filter(pk__in=receipts).delete()
        return sessions, len(receipts)
