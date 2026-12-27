"""Saving the update settings for an Administrator (*Proposed, #3214*).

The settings are a file that the server's updater reads (``update_policy``), and
the audit event is a row. No transaction covers both, so ``save`` replaces the
file last, just before the commit, and a commit that fails puts the old file
back. The gaps that stay are accepted, in the host-tooling spec (P-9, "What the
portal writes").
"""

import logging

from django.db import transaction

from parishkit.stewardship import update_policy
from parishkit.stewardship.audit.schemas import Action, ActorKind, Outcome
from parishkit.stewardship.audit.services import record_action
from parishkit.stewardship.observability import emit_failure
from parishkit.stewardship.storage import StaleRecordError
from parishkit.stewardship.web.refusals import AccessDenied

from .admin_editing import principal
from .sessions import sign_in_instant


def save(caller, service, *, reviewed, settings):
    """Save ``settings`` in the updater's file for a signed-in Administrator.

    ``reviewed`` is the ``mark`` of the file (``update_policy.read``) that the
    Administrator looked at. Returns whether anything was written: False when
    the file holds these settings already, as after a repeated Apply, which
    records nothing more. (Not when it names the time zone by an old name, which
    the updater may not know: saving the same settings then puts it right.)

    Refuses with ``PermissionError`` a caller who is no signed-in Administrator
    now; with ``update_policy.InvalidSettings`` settings the updater would not
    take; with ``StaleRecordError`` when the file is not the reviewed one; and
    with ``update_policy.CannotSave`` when the server cannot write it, whose
    ``reason`` says why (``SaveBusy`` while another save is under way). Nothing
    is changed then.
    """
    wanted = update_policy.checked(settings)
    actor = principal(caller, service)
    edit = None
    try:
        # The lock first, so that the transaction never waits for it; and the
        # commit inside the edit, which puts the old file back if it fails.
        with update_policy.editing() as edit, transaction.atomic(durable=True):
            return _save(caller, service, actor, edit, reviewed, wanted)
    except update_policy.FileChanged as error:
        raise StaleRecordError(str(error)) from error
    except BaseException as error:
        if edit is not None and edit.put_back is not None:
            # A replaced file that did not come back is the worse of the two.
            level = logging.ERROR if edit.put_back else logging.CRITICAL
            emit_failure(error, level=level)
        elif isinstance(error.__cause__, OSError):
            # What the server refused, such as a full disk, for the operator.
            emit_failure(error.__cause__)
        raise


def _save(caller, service, actor, edit, reviewed, wanted):
    """The save's part inside the lock and the transaction."""
    # Asked again: the wait for the lock may have taken seconds. An automation
    # session must be live and of full scope, and stays so until the commit.
    if principal(caller, service, read_only=True).identity != actor.identity:
        raise AccessDenied("Access is unavailable.")
    sign_in_instant(caller, record=False)
    found = edit.found
    if found.settings == wanted:
        return False
    if found.mark != reviewed:
        raise StaleRecordError("The update settings changed since the review.")
    context = {
        "outcome": Outcome.CHANGED,
        "update_settings": update_policy.line(wanted),
    }
    if found.settings is not None:
        context["previous_update_settings"] = update_policy.line(found.settings)
    record_action(
        Action.UPDATE_SETTINGS_CHANGED,
        actor_kind=ActorKind.PORTAL_USER,
        actor_id=actor.identity,
        context=context,
    )
    edit.replace(wanted)
    return True
