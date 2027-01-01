"""The settings of a step's process in the worker's process tests: the real
ones, with a made-up module installed (``test_jobs_worker_process.py``).

Not in ``fake_module``: importing that package needs Django's settings.
"""

from parishkit.sync.settings.production import *  # noqa: F403

SYNC_MODULES = ["sync.fake_module.working.PROBE"]
