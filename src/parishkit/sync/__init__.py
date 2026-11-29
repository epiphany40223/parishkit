"""ParishKit Sync: the web portal that runs ParishKit's periodic integrations.

Sync is a separate product from Stewardship (docs/specs/sync/spec.md): it
never imports ``parishkit.stewardship``, Stewardship never imports it, and
code both use lives in ``parishkit`` outside both packages
(tests/test_import_boundary.py enforces this).
"""
