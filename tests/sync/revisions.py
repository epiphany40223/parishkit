"""Planting stored config for tests, past ConfigRevision's write guard.

Sync saves a revision only through ``storage.new_revision``, which refuses
a damaged shape and always writes the module's current config version;
the model refuses every other write (models.py). Tests that need config as
it might be found instead (an old version, damaged, changed in place) plant
it with these helpers, the only users of the model's named test-only
escape hatch, ``direct_writes_for_tests``.
"""

from parishkit.sync.modules.models import ConfigRevision, direct_writes_for_tests


def plant_revision(**fields) -> ConfigRevision:
    """Store a revision as given, unchecked (TESTS ONLY)."""
    with direct_writes_for_tests():
        return ConfigRevision.objects.create(**fields)


def rewrite_revision(revision: ConfigRevision) -> ConfigRevision:
    """Save changes made in place to a stored revision (TESTS ONLY)."""
    with direct_writes_for_tests():
        revision.save()
    return revision


def rewrite_revisions(module: str, **changes) -> int:
    """Change every stored revision of ``module`` in place (TESTS ONLY)."""
    with direct_writes_for_tests():
        return ConfigRevision.objects.filter(module=module).update(**changes)
