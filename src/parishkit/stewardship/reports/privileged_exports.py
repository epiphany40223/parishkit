"""The privileged step of the exports whose files hold Family codes or giving.

The financial export, the Campaign Family directory's code list and mail
merge, a Family's Timeline file and the campaign archive are privileged
actions (#547; admin-automation spec, "Fresh-gated actions"). A person's
sign-in of any age admits them (#1547). Through an automation session the
form's ``post`` needs ``--yes`` and a live full-scope session, and records
the fresh-gate event and notice, naming the campaign, as the retired
``export financial``, ``export directory``, ``export postal``, ``export
family-timeline`` and ``export archive`` commands did (#2780).
"""

from contextlib import contextmanager

from parishkit.stewardship.accounts.admin_caller import AUTOMATION, as_caller
from parishkit.stewardship.accounts.sessions import sign_in_instant
from parishkit.stewardship.campaigns.work_locks import export_transaction


@contextmanager
def privileged_export(request, campaign_id):
    """Hold the campaign's export lock with the privileged step taken in it.

    The export's service runs inside the block. The campaign's export lock
    comes first, before any row lock, as ``export_transaction`` requires;
    ``sign_in_instant`` then locks the automation session's row and records
    its event and notice in the same transaction, so a refused export (a
    request key used for another export, an unavailable download) rolls
    them back, and an ending session waits for the export to commit. A
    person's post records nothing more. Every post takes the step, a
    repeated request key included, as the retired commands did.
    """
    caller = as_caller(request)
    if caller.channel == AUTOMATION:
        caller.campaign_id = campaign_id
    with export_transaction(campaign_id):
        sign_in_instant(request)
        yield
