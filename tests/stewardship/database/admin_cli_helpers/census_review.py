"""Helpers shared from ``test_admin_census_review_cli_postgresql.py`` (#2780).

Moved unchanged so other test files no longer import from an Admin
command line test file that the command line retirement deletes.
"""

from uuid import uuid4


def review(run, proposal, decision, *extra, version=None, key=None, secret=None):
    """``census review`` for ``proposal`` at its current (or given) version."""
    proposal.refresh_from_db()
    argv = [
        *("census", "review", str(proposal.pk), "--decision", decision),
        *("--expected-version", str(proposal.version if version is None else version)),
        *("--request-key", str(key or uuid4())),
        *extra,
    ]
    return run(*argv, **({} if secret is None else {"secret": secret}))
