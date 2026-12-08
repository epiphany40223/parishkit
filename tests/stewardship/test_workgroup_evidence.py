"""The No-reminders WorkGroup's refresh evidence, pure parts (#1305).

The page's Now panel counts a refresh's evidence only when it was read for
the WorkGroup named now (``source.workgroups.evidence_for``). The
``workgroup`` commands that shared it were retired by #2780; ``pk-admin
get``/``post`` run the page itself
(database/test_admin_generic_content_postgresql.py).
"""

from parishkit.stewardship.source.workgroups import evidence_for


def test_evidence_for_is_current_evidences_rule():
    """Evidence counts as the Now panel's only when read for that name."""
    evidence = {"name": "Staff", "found": True, "family_duids": [7]}
    assert evidence_for("Staff", evidence) is evidence
    assert evidence_for("Other", evidence) is None
    assert evidence_for("Staff", None) is None
