"""The collected-static-files check: the manifest must exist and be current.

Production serves hashed static names from ``ManifestStaticFilesStorage``
(``settings/production.py``). With the manifest missing or stale, pages
fail with 500 while ``/health`` still answers ok, so the updater would lift
the maintenance barrier on a broken release. ``parishkit-sync serve``
therefore refuses to start, and ``check --deploy`` reports an error, unless
the manifest is current. It is a deployment check with its own tag, so
ordinary commands (``collectstatic`` itself, ``migrate``) never depend on
the manifest existing; only serving does.

"Current" means: every file the static files finders list is in the
manifest, and, for every file Django does not post-process, the manifest's
hashed name is the one this release's source content hashes to. CSS is
post-processed (``@import`` and ``url()`` references are rewritten to
hashed names), so its stored hash differs from the source's and only the
key check covers it; a release whose CSS changed also changes the hashed
names of the files it references, or ships alongside changed JS, so the
non-CSS hashes catch a manifest from another release in practice, but a
CSS-only change with every other file unchanged would not be noticed.
"""

from django.apps import apps
from django.conf import settings
from django.contrib.staticfiles import finders
from django.contrib.staticfiles.storage import ManifestFilesMixin
from django.core.checks import Error, register
from django.core.files.storage import storages
from django.utils.module_loading import import_string

HINT = "Run parishkit-sync collectstatic before serve."
POST_PROCESSED = (".css",)


def _sources():
    """Yield ``(path, storage)`` for every file collectstatic would collect.

    The same ignore patterns as collectstatic (``.*``, ``*~``, ``CVS``), so
    an editor's backup or a ``.DS_Store`` beside the assets is not demanded
    of the manifest.
    """
    ignore = apps.get_app_config("staticfiles").ignore_patterns
    for finder in finders.get_finders():
        yield from finder.list(ignore)


def manifest_problems() -> list[str]:
    """Return what is wrong with the static files manifest, if anything.

    Empty when the storage keeps no manifest (tests, the development
    server), or when every source file is listed under the hashed name its
    content gives (CSS excepted, see the module docstring).
    """
    # A fresh storage, built from the settings, so that a collectstatic run
    # since start-up is seen, and so that an error building it is reported
    # rather than swallowed (the shared ``staticfiles_storage`` is a lazy
    # object that would rebuild, and fail, on every later page). The
    # constructor reads the manifest: a file that is not valid JSON, not a
    # JSON object or not a manifest version Django knows raises there.
    config = settings.STORAGES["staticfiles"]
    if not issubclass(import_string(config["BACKEND"]), ManifestFilesMixin):
        return []
    damaged = [
        f"The static files manifest in {settings.STATIC_ROOT} cannot be read; "
        "it is damaged."
    ]
    try:
        storage = storages.create_storage(config)
    except (ValueError, TypeError, AttributeError):
        return damaged
    hashed = storage.hashed_files
    if not isinstance(hashed, dict) or not all(
        isinstance(key, str) and isinstance(value, str) for key, value in hashed.items()
    ):
        return damaged
    if not hashed:
        return [f"The static files manifest is missing from {storage.location}."]
    problems = []
    for path, source in _sources():
        if path not in hashed:
            problems.append(f"The static files manifest does not list {path}.")
            continue
        if path.endswith(POST_PROCESSED):
            continue
        with source.open(path) as content:
            expected = storage.hashed_name(path, content=content)
        if hashed[path] != expected:
            problems.append(
                f"The static files manifest's {path} is {hashed[path]}, but this "
                f"release's file hashes to {expected}; the manifest is stale."
            )
    return problems


@register("sync", deploy=True)
def check_static_manifest(app_configs, **kwargs):
    """System check ``sync_core.E001``: the manifest is present and current."""
    return [
        Error(problem, hint=HINT, id="sync_core.E001")
        for problem in manifest_problems()
    ]
