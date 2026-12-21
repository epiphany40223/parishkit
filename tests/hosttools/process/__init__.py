"""Tier P of the shared host modules: their calls against real programs.

Collected only on Linux with PARISHKIT_RUN_HOST_PROCESS_TESTS=1, which
only the sync-process CI job sets (tests/hosttools/tiers.py); every
module here refuses to load anywhere else.
"""

from ..tiers import require

require("PARISHKIT_RUN_HOST_PROCESS_TESTS", "tests/hosttools/tiers.py")
