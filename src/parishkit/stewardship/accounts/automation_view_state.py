"""One automation session's view state across its invocations (#2779).

A few Admin views keep state in the Django session between requests (Go
live's passed public web address check, a flow's remembered choice). A
browser keeps one Django session across its requests; each ``pk-admin``
invocation opens a new command session, so without this a step that needs
the previous step's state would be refused as changed. The admin-automation
spec's "Django session reuse" says how the state carries, and where it is
kept:

- one ``django_session`` row, written through the Admin session store, so
  the table holds only the digest of its key (#995). The key is derived
  from the automation session's secret (``view_state_key``), which only
  the command process holds, so only that session can name the row; no
  Admin or Family session row names it, so no admission accepts it as a
  sign-in. No schema change is needed.
- Only view state carries: the admission keys and Django's own ``_`` keys
  are dropped both when the row is read and when it is written
  (``carried``), so admission never reads a value from it.
- ``keep`` writes it at the end of a generic ``get`` or ``post``, with an
  expiry twelve hours later (never after the session's deadline), only
  while the automation session is live; otherwise, and at ``logout``
  (``forget``), the row is deleted. A row an ending leaves behind expires
  and the maintenance task's anonymous-session cleanup deletes it.
"""

import hashlib
import hmac

from django.contrib.sessions.models import Session
from django.db import connection, transaction

from .admin_session_store import SessionStore
from .automation_sessions import MARKER, SCOPE_KEY, database_now
from .automation_tokens import secret_digest
from .session_policy import ADMIN_ABSOLUTE

# How long kept state lasts after the invocation that last wrote it: a
# browser's Admin session lasts at most this long too.
LIFETIME = ADMIN_ABSOLUTE
# The HMAC's fixed text; a new version names a new row.
LABEL = b"parishkit-admin-view-state/1"
# The keys each invocation's admission writes (sessions.create_admin_session
# and automation_sessions.open_command_session); never carried.
ADMISSION_KEYS = frozenset(
    {"principal", "recovery_epoch", "authority_fingerprint", MARKER, SCOPE_KEY}
)


def view_state_key(secret):
    """The Django session key of the view state ``secret``'s session keeps.

    32 hexadecimal digits of HMAC-SHA256 keyed with the secret, so nobody
    without the secret can name it; the store keeps only its digest.
    Raises ``ValueError`` for a malformed secret.
    """
    secret_digest(secret)
    return hmac.new(secret.encode("ascii"), LABEL, hashlib.sha256).hexdigest()[:32]


def carried(data):
    """The view state in Django session ``data``: no admission or Django key."""
    return {
        name: value
        for name, value in data.items()
        if name not in ADMISSION_KEYS and not name.startswith("_")
    }


def load(secret):
    """The view state the session's earlier invocations kept, or ``{}``.

    An expired, missing or unreadable row (its signature no longer
    verifies after a signing key change, for example) carries nothing.
    """
    return carried(SessionStore(view_state_key(secret)).load())


def forget(secret):
    """Delete the session's kept view state, if there is any."""
    SessionStore(view_state_key(secret)).delete()


def keep(secret, session, automation_session):
    """Write ``session``'s view state for the next invocation of its session.

    ``session`` is the command session's store. Its saved data is read
    again, not the store's memory: the web saves a request's session only
    when the request did not fail (status below 500), so only what a
    browser's session would hold now carries. One upsert, so the last
    write wins. The automation session's row is locked ``FOR SHARE`` first
    and checked live by the SQL guards' own definition, so a write never
    re-creates the state after an ending (a ``logout`` deletes it in the
    ending's own transaction). An ended session's state, or an empty state,
    is deleted instead.
    """
    data = carried(SessionStore(session.session_key).load())
    store = SessionStore(view_state_key(secret))
    with transaction.atomic():
        with connection.cursor() as cursor:
            # Lock first, then read liveness in a statement of its own: the
            # live function reads with its statement's snapshot, so in the
            # locking statement it would miss an ending (logout) that
            # committed while the lock waited, and the row would come back.
            cursor.execute(
                "SELECT 1 FROM public.stewardship_automation_session "
                "WHERE id=%s FOR SHARE",
                [automation_session.pk],
            )
            cursor.execute(
                "SELECT public.stewardship_automation_live_v1(a.id),a.expires_at "
                "FROM public.stewardship_automation_session a WHERE a.id=%s",
                [automation_session.pk],
            )
            found = cursor.fetchone()
        if not data or found is None or found[0] is not True:
            store.delete()
            return
        Session.objects.bulk_create(
            [
                Session(
                    session_key=store.stored_key,
                    session_data=store.encode(data),
                    expire_date=min(database_now() + LIFETIME, found[1]),
                )
            ],
            update_conflicts=True,
            unique_fields=["session_key"],
            update_fields=["session_data", "expire_date"],
        )
