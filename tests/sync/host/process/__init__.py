"""Tier P: syscalls and supervise against real processes and signals.

Collected only on Linux with PARISHKIT_RUN_SYNC_PROCESS_TESTS=1, which only
their CI job and the container recipe set (tests/sync/host/tiers.py); every
module here refuses to load anywhere else.
"""

from ..tiers import require

require("PARISHKIT_RUN_SYNC_PROCESS_TESTS")
