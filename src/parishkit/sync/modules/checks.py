"""The system check that refuses a bad module manifest at startup."""

from django.core.checks import Error, register

from . import registry
from .manifest import ManifestError


@register()
def manifests(app_configs=None, **kwargs):
    """Report the first manifest ``SYNC_MODULES`` cannot load (E001)."""
    try:
        registry.load()
    except ManifestError as error:
        return [
            Error(
                str(error),
                hint="Fix the module or remove it from SYNC_MODULES.",
                id="sync_modules.E001",
            )
        ]
    return []
