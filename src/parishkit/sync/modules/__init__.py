"""The Sync module framework (#2216): manifests, config, revisions and state.

See ``docs/specs/sync/modules/spec.md``. Modules declare a ``Manifest``
(``manifest``), are listed in ``SYNC_MODULES`` (``registry``), define their
config as Pydantic models (``schema``), and have their config stored, saved,
reverted and upgraded by the core (``storage``, ``upgrades``).
"""
