"""``history list``: past-campaign archives on the Admin command line (#1018).

``history list`` (any session) reads the imported years and their
tombstones through the Past campaigns page's service, ``archive.imports``:
their columns, file names, checksums, versions and states. It records
nothing, as the page's GET records nothing. No page shows the file names
and checksums, removed imports included, so the command stays until the
Administrator decides (#2780). ``history preview``, ``confirm`` and
``remove`` were retired by #2780: ``pk-admin post`` of Past campaigns'
Review, its dialog's Apply and a year's Remove do each.

Output holds counts, totals, dates, states and checksums only: never a
Family row, a note's text or a pledge band, quartile, pledging-Family count
or average.
"""

from dataclasses import dataclass

from .admin_reads import ReadModel, _held, _recheck

# The largest workbook a Review takes (archive.package).


def archive_summary(archive):
    """One archive as the command prints it: aggregates and identity only."""
    return {
        "id": archive.pk,
        "year": archive.campaign_year,
        "campaign": archive.campaign_name,
        "final": archive.is_final,
        "state": archive.state,
        "version": archive.version,
        "checksum": archive.checksum,
        "day_1": archive.start_date,
        "last_day": archive.last_submission_date,
        "days": archive.days,
        "families_responded": archive.families_responded,
        "annual_pledged": str(archive.annual_pledged),
        "active_families": archive.active_families,
        "family_rows_kept": archive.family_rows_kept,
        "family_rows": getattr(archive, "family_row_count", None),
        "family_id_systems": list(archive.family_id_systems),
        "notes": len(archive.notes),
        "previewed_at": archive.created_at,
        "imported_at": archive.imported_at,
        "removed_at": archive.removed_at,
    }


@dataclass(frozen=True)
class HistoryList(ReadModel):
    """``history list``: imported years and tombstones, newest year first.

    Each entry is ``archive_summary``'s: year, campaign name, final or
    partial, state (``active`` or ``removed``), version (for ``history
    remove --expected-version``), SHA-256, day 1, last day, days, Families
    responded, annual pledges, active Families, whether Family rows were kept
    and how many, the id systems, how many notes, and when it was previewed,
    imported and removed.
    """

    archives: list


def _capabilities():
    """The page's capabilities: Administrators only (giving is in the files)."""
    from .accounts.policy import Capability

    return (Capability.CONFIGURE, Capability.FINANCIAL_DETAIL)


def _admit_page(caller, store, *, activity):
    """Admit as the page does, with both capabilities; refuse otherwise.

    A change (``activity``) records activity, so it needs a full-scope
    session; a session that ended is ``session_ended`` (exit 5).
    """
    from .accounts.automation_sessions import SessionUnusable
    from .accounts.policy import allows
    from .accounts.sessions import authenticated_admin

    principal = authenticated_admin(caller, store=store, activity=activity)
    if principal is None:
        raise SessionUnusable("session_ended")
    if not all(allows(principal, capability) for capability in _capabilities()):
        raise PermissionError("Past campaigns are the Administrator's.")
    return principal


def list_archives(caller, service):
    """``history list``: the imported years, Administrators only, any session."""
    from .archive.imports import archives
    from .campaigns.work_locks import read_transaction

    def step():
        """Admit, read the archives, recheck."""
        actor = _admit_page(caller, service.store, activity=False)
        with read_transaction():
            rows = archives()
        _recheck(caller, service.store, actor)
        return HistoryList(archives=[archive_summary(row) for row in rows])

    return _held(step)
