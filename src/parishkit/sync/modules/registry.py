"""The installed modules (modules spec, Manifest).

``SYNC_MODULES`` lists the dotted paths of the modules' ``Manifest``
objects. They are imported and checked once, on first use, and again after
a test changes the setting. A bad manifest stops the portal: the system
check ``sync_modules.E001`` reports it at startup.
"""

from dataclasses import dataclass

from django.conf import settings
from django.core.signals import setting_changed
from django.dispatch import receiver
from django.utils.module_loading import import_string

from . import schema
from .manifest import Manifest, ManifestError, check, check_datasets


class UnknownModule(LookupError):
    """No installed module has this name."""


@dataclass(frozen=True)
class Installed:
    """A checked manifest and its config schema."""

    manifest: Manifest
    tree: schema.Node


_loaded: dict[str, Installed] | None = None


def load() -> dict[str, Installed]:
    """Import and check every module in ``SYNC_MODULES``, once.

    Raises ``ManifestError`` for a module that cannot be imported, fails
    its check, or reuses another module's name, and for datasets that don't
    fit together (``check_datasets``). Any exception from the
    module's own code (importing it, or building its defaults during the
    check) becomes one too, naming the dotted path and the exception's
    type only: its text could hold anything, and a traceback would bypass
    the ``sync_modules.E001`` check and ``serve``'s plain refusal.
    """
    global _loaded
    if _loaded is None:
        found: dict[str, Installed] = {}
        for path in settings.SYNC_MODULES:
            try:
                manifest = import_string(path)
            except Exception as error:
                raise ManifestError(
                    f"Module {path!r} cannot be imported ({type(error).__name__})"
                ) from None
            try:
                tree = check(manifest)
            except ManifestError:
                raise
            except Exception as error:
                raise ManifestError(
                    f"Module {path!r} could not be checked ({type(error).__name__})"
                ) from None
            if manifest.name in found:
                raise ManifestError(f"Module {manifest.name!r} is listed twice")
            found[manifest.name] = Installed(manifest, tree)
        check_datasets(entry.manifest for entry in found.values())
        _loaded = found
    return _loaded


def reset() -> None:
    """Forget the loaded modules, so the next use reads the setting again."""
    global _loaded
    _loaded = None


@receiver(setting_changed)
def _setting_changed(setting, **kwargs) -> None:
    """Reload when a test changes ``SYNC_MODULES``."""
    if setting == "SYNC_MODULES":
        reset()


def all() -> list[Manifest]:  # noqa: A001 - the registry's natural verb
    """Every installed module's manifest, in ``SYNC_MODULES`` order."""
    return [entry.manifest for entry in load().values()]


def get(name: str) -> Manifest:
    """The manifest of module ``name``; raise ``UnknownModule`` otherwise."""
    return installed(name).manifest


def tree(name: str) -> schema.Node:
    """Module ``name``'s config schema, read once at load."""
    return installed(name).tree


def installed(name: str) -> Installed:
    """Module ``name``'s entry; raise ``UnknownModule`` otherwise."""
    try:
        return load()[name]
    except KeyError:
        raise UnknownModule(name) from None
