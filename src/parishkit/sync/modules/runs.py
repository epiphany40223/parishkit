"""Where a module's pages meet the job runner (#2214).

A run reads its saved settings through ``storage.current()``, which refuses
damaged config with a plain reason (``storage.Damaged``). What a Preview is
asked for is in the jobs spec (Preview runs).

The runner imports this package, so its modules are imported where they are
used.
"""

from django.utils import timezone

from . import storage


def credential_lacking(name: str) -> str:
    """Which credential the module's own jobs lack, or nothing. Only whether one
    is chosen: none is opened for this."""
    from parishkit.sync.jobs import previews
    from parishkit.sync.secrets import slots

    return previews.missing_credential(name, slots.filled)


def preview_lacking(name: str) -> str:
    """Which credential a Preview of this module lacks, or nothing."""
    from parishkit.sync.jobs import previews

    return previews.lacking(name)


def preview(name: str, record: str, actor: str) -> dict:
    """What the page's Preview panel is drawn from (``jobs.panel``)."""
    from parishkit.sync.jobs import panel

    return panel.context(name, record, actor, timezone.now())


def preview_answer(request, name: str, record: str, page: int):
    """The Preview panel alone, one page of its list."""
    from parishkit.sync.jobs import panel

    return panel.answer(request, name, record, page=page)


def start_preview(edit: storage.Edit, actor: str):
    """Queue a Preview of a form's edits, and return its run."""
    from parishkit.sync import scheduler
    from parishkit.sync.jobs import previews, views

    if not scheduler.here():
        raise storage.Refused("not_here", views.NOT_HERE)
    run = previews.ask(storage.draft(edit), actor, timezone.now())
    scheduler.wake()
    return run


def tries_what_is_saved(run) -> bool:
    """Whether this Preview tries no edits, but what is saved now."""
    asked = run.preview_result
    return storage.saved_mark(asked.module, asked.record) == asked.mark


def schedule(name: str) -> list[dict]:
    """The module's jobs, as its Schedule tab shows them."""
    from parishkit.sync.jobs import settings_views

    return settings_views.of_module(name, timezone.now())
