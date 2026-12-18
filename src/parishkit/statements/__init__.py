"""ParishKit Statements: the desktop app for end-of-year contribution statements.

Statements is a separate product from Stewardship and Sync
(docs/specs/statements/spec.md): it imports neither, neither imports it, and
it uses no shared ``parishkit`` module (tests/test_import_boundary.py
enforces the first two). It works offline, on a PDF its user chooses.
"""
