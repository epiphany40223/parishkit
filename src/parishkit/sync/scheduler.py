"""Seam for the scheduler thread (#2214).

gunicorn's ``post_worker_init`` hook calls ``start()`` exactly once in the
single web worker. #2214 replaces this module's body with the real
scheduler, which must check ``parishkit.sync.maintenance.active()`` before
starting any run; callers do not change.
"""


def start() -> None:
    """Start the scheduler thread. A no-op until #2214."""


def steps() -> tuple[int, int]:
    """How many steps run, without the stuck ones, and how many are stuck:
    ``/health``'s ``steps_running`` and ``steps_stuck``.

    The updater stops Sync by these, so they are counted from the day a step
    can run: a test fails once ``start`` does something and this is still
    the constant."""
    return 0, 0
