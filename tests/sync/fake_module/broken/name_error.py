"""A module whose import raises NameError (a typo at module level)."""

MANIFEST = undefined_manifest_name  # noqa: F821 - the crash under test
