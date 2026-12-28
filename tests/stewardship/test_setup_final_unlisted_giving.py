"""The setup final load records giving left out for an unlisted owner (#2928)."""

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from parishkit.stewardship.source import setup_final_loading as final


class Stop(Exception):
    """Ends the load right after the call under test."""


def test_the_setup_final_load_logs_giving_left_out_for_an_unlisted_owner(
    monkeypatch,
):
    """Removing the ``log_unlisted_giving`` call from the final load (#2921)
    would otherwise pass every test: the PostgreSQL test covers only the
    refresh path. A fake load stands in for ParishSoft and the database."""
    evidence = {"unlisted_giving": "evidence"}
    logged = []
    for name in ("lock_task_claim", "verify_source"):
        monkeypatch.setattr(final, name, MagicMock())
    monkeypatch.setattr(final, "connection", SimpleNamespace(in_atomic_block=False))
    monkeypatch.setattr(final, "connections", MagicMock())
    monkeypatch.setattr(final, "SourceCredential", MagicMock())
    monkeypatch.setattr(final, "begin_snapshot", MagicMock())
    for name in (
        "BoundedSourceSession",
        "CoherentParishSoftClient",
        "ParishSoftConfig",
        "runtime_profile",
        "runtime_base_url",
        "source_timeout_recorder",
    ):
        monkeypatch.setattr(final, name, MagicMock())
    monkeypatch.setattr(
        final,
        "load_full_source",
        lambda *args, **kwargs: SimpleNamespace(
            evidence=evidence, counts={}, corpus={"family": {}}
        ),
    )
    monkeypatch.setattr(final, "add_registration_dates", lambda *a, **k: None)
    monkeypatch.setattr(final, "log_organizations", lambda *a, **k: None)
    monkeypatch.setattr(
        final, "log_unlisted_giving", lambda *a, **k: logged.append((a, k))
    )
    # The same for doubled memberships (#4157).
    monkeypatch.setattr(
        final, "log_doubled_memberships", lambda *a, **k: logged.append((a, k))
    )
    # And for odd gifts and pledges that were kept (#4166).
    monkeypatch.setattr(
        final, "log_adjusted_giving", lambda *a, **k: logged.append((a, k))
    )
    claim = MagicMock()
    # Ownership checks in verify() must see the claim and status agree.
    monkeypatch.setattr(
        final,
        "_status",
        lambda _: SimpleNamespace(
            run_id=claim.task_id, fence=claim.task_fence, worker_id=claim.worker_id
        ),
    )
    credential = final.SourceCredential.read.return_value
    scope = MagicMock(fingerprint=credential.fingerprint)
    monkeypatch.setattr(final, "require_final_task", lambda *a, **k: scope)
    execution = MagicMock()
    execution.control.source_claim = claim

    def progress(done, total, *, phase):
        """Stop at staging, the first step after the logging calls."""
        if phase == final.TaskPhase.STAGING:
            raise Stop

    execution.progress = progress

    with pytest.raises(Stop):
        final.load_final_setup_source(
            execution, claim, store=None, credential_path=Path("unused")
        )

    assert logged == [((evidence,), {"task_id": execution.claim.run_id})] * 3
