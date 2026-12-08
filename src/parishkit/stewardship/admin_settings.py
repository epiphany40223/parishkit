"""The configuration pages' shared read step for the remaining commands.

``_read`` is the admission, snapshot and recheck the remaining per-page
commands share. It admits passively with the page's ``CONFIGURE``
capability (so Administrators only, and a read-only session reads), reads
in one read transaction, rechecks the session before reporting, and records
nothing, as the pages' GETs record nothing. Parish settings, Ministries,
Parish logos and Share options are read with ``pk-admin get`` (#2780).
"""

from .admin_reads import NotAvailable, _admit, _held, _recheck


def _read(caller, service, read):
    """Admit, run ``read()`` in one read snapshot, then recheck.

    A ``NotAvailable`` from the read is reported only after the session
    recheck, so an ended session is exit 5 rather than a refusal.
    """
    from .accounts.policy import Capability
    from .campaigns.work_locks import read_transaction

    def step():
        """One attempt, repeated by ``_held`` while a change activates."""
        actor = _admit(caller, service.store, Capability.CONFIGURE)
        try:
            with read_transaction():
                model = read()
        except NotAvailable:
            _recheck(caller, service.store, actor, Capability.CONFIGURE)
            raise
        _recheck(caller, service.store, actor, Capability.CONFIGURE)
        return model

    return _held(step)
