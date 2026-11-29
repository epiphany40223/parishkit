"""ParishKit Sync: the web portal that runs the parish's data sync modules.

Sync is a separate product from Stewardship (docs/specs/sync/spec.md): it
never imports ``parishkit.stewardship``, Stewardship never imports it, and
code both use lives in ``parishkit`` outside both packages
(tests/test_import_boundary.py enforces this).
"""
