"""Seam for the scheduler thread (#2214).

gunicorn's ``post_worker_init`` hook calls ``start()`` exactly once in the
single web worker. #2214 replaces this module's body with the real
scheduler, which must check ``parishkit.sync.maintenance.active()`` before
starting any run; callers do not change.
"""


def start() -> None:
    """Start the scheduler thread. A no-op until #2214."""
