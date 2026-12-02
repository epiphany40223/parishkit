"""Startup config upgrades (modules spec, Config upgrades).

``parishkit-sync serve`` calls ``upgrade_all()`` before gunicorn starts.
A module whose stored config is in an older ``config_version`` is brought
up to date in memory, validated, and saved as ONE revision by the system;
if anything fails nothing is saved, so a module never runs on partially
upgraded config.

A failure is handled by where it happens:

* **during an update** (the maintenance barrier is up), for a module that
  is on, it is recorded so ``/health`` fails and the updater rolls back
  (deployment spec, Updater): an update never silently disables a sync;
* **during an update, for a module that is already off**, it is recorded
  and the module stays off, but the update goes on (nothing is disabled);
* **outside an update** (a manual restart), the module is turned off.

Either way it is audited, logged and sent to the administrators through
``notify.send`` (which logs until #2468), naming the module and a plain
reason, never the document's contents. Turning a module with a recorded
failure back on retries its upgrade first (``storage.set_module_enabled``).

A database error is never the module's failure: it propagates, so
``serve`` stops with the database message and no module is turned off.
"""

import logging

from django.db import DatabaseError, transaction

from parishkit.sync import audit, maintenance, notify

from . import registry, schema, storage
from .models import SYSTEM, ConfigRevision, ModuleState

log = logging.getLogger(__name__)


# The reason given when an upgrade fails in a way it does not explain (a
# validator that crashed, the database refusing the write).
INCOMPLETE = "the upgrade could not be completed"


def upgrade_all() -> list[str]:
    """Upgrade every installed module's config; return the failed modules.

    Any failure of one module's upgrade is recorded by ``fail()`` with a
    plain reason, and the next module is upgraded. A database error
    escapes (``attempt``), for ``serve`` to report.
    """
    failed = []
    # A module no longer installed is never visited below, so a failure it
    # left during an update would fail health forever: forget it.
    ModuleState.objects.exclude(module__in=installed_names()).filter(
        upgrade_failed_in_update=True
    ).update(upgrade_failed_in_update=False)
    for manifest in registry.all():
        reason = attempt(manifest)
        if reason is None:
            clear(manifest.name)
        else:
            fail(manifest, reason)
            failed.append(manifest.name)
    return failed


def attempt(manifest) -> str | None:
    """Upgrade one module; return why it failed in plain words, or None.

    A ``DatabaseError`` (a locked, full or read-only database, or a column
    ``migrate`` has not added) is not the module's failure and propagates;
    any other exception (module code: an upgrade function or a validator
    that crashed) is.
    """
    try:
        upgrade(manifest)
    except DatabaseError:
        raise
    except storage.UpgradeFailed as error:
        return str(error)
    except Exception as error:
        # Its text could quote the config: only the type is logged.
        log.error(
            "Module %s: config upgrade failed (%s)",
            manifest.name,
            type(error).__name__,
        )
        return INCOMPLETE
    return None


def upgrade(manifest) -> ConfigRevision | None:
    """Upgrade one module's newest revision, if it is behind; raise
    ``UpgradeFailed`` (saving nothing) when that is not possible.

    The read, the version check, the upgrade and the new revision are one
    write transaction (taken at its start, like storage's writes), so two
    callers (startup, and an administrator turning the module on, or two
    of those) never both upgrade the same revision: the second finds it
    current and does nothing.
    """
    tree = registry.tree(manifest.name)
    with transaction.atomic():
        latest = ConfigRevision.objects.filter(module=manifest.name).first()
        if latest is None or latest.config_version == manifest.config_version:
            return None  # nothing stored yet (it starts current), or current
        try:
            document = storage.upgrade_document(
                manifest,
                tree,
                latest.document,
                latest.config_version,
                latest.collections,
            )
        except storage.Invalid as error:
            # Named by the schema's titles only, never the document: a
            # record's label (what the page names it by) is config content,
            # such as a group address, and this reason goes to the alert,
            # the audit trail and the log (modules spec, Config upgrades).
            fields = ", ".join(schema.titled(path, tree) for path in error.errors)
            raise storage.UpgradeFailed(
                f"the upgraded settings don't pass the current checks ({fields})"
            ) from None
        revision = storage.new_revision(
            manifest,
            document,
            lambda problem: storage.UpgradeFailed(
                f"the upgrade left the settings damaged ({problem})"
            ),
            number=latest.number + 1,
            actor=SYSTEM,
            kind="upgrade",
            summary=f"Upgraded from configuration version {latest.config_version}",
            touched=storage.touched(
                latest.document, document, tree, latest.collections
            ),
            collections=sorted(schema.collections(tree)),
        )
        audit.record(
            "module.config.upgrade",
            actor=SYSTEM,
            target=manifest.name,
            details={"revision": revision.number, "from": latest.config_version},
            module=manifest.name,
        )
    return revision


def fail(manifest, reason: str) -> None:
    """Record a failed upgrade: during an update, fail health if the module
    is on (else it just stays off); outside one, turn the module off.
    Audit, log and notify either way."""
    during_update = maintenance.active()
    state, _ = ModuleState.objects.get_or_create(module=manifest.name)
    was_enabled = state.enabled
    blocks_update = during_update and was_enabled
    turned_off = was_enabled and not blocks_update
    state.upgrade_error = reason
    state.upgrade_failed_in_update = blocks_update
    state.enabled = blocks_update
    state.save()
    audit.record(
        "module.config.upgrade",
        actor=SYSTEM,
        target=manifest.name,
        outcome="failed",
        details={
            "reason": reason,
            "during_update": during_update,
            "blocks_update": blocks_update,
            # The system stopped a running module: the trail shows it.
            "turned_off": turned_off,
        },
        module=manifest.name,
    )
    if blocks_update:
        consequence = (
            "The update's health check fails, so the updater rolls back to "
            "the previous version."
        )
    else:
        consequence = (
            ("The module is turned off" if turned_off else "The module was already off")
            + (", so the update goes on" if during_update else "")
            + "; it stays off. Turning it on retries the upgrade first, which "
            "may need a version of Sync whose upgrade works."
        )
    subject = f"{manifest.title}: configuration upgrade failed"
    log.error("%s: %s", subject, reason)
    notify.send(
        logging.ERROR, subject, f"{reason[:1].upper()}{reason[1:]}. {consequence}"
    )


def clear(name: str) -> None:
    """Forget an earlier failure once the module's config is current."""
    ModuleState.objects.filter(module=name).exclude(upgrade_error="").update(
        upgrade_error="", upgrade_failed_in_update=False
    )


def failed_during_update() -> bool:
    """Whether an installed module's config upgrade failed during the
    current update (health). A module removed from ``SYNC_MODULES`` never
    counts."""
    return ModuleState.objects.filter(
        module__in=installed_names(), upgrade_failed_in_update=True
    ).exists()


def installed_names() -> list[str]:
    """The names of the installed modules."""
    return [manifest.name for manifest in registry.all()]
