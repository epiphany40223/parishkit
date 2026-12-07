"""The Podman fact: Podman's helpers leave the client's process group.

Collected only on Linux with PARISHKIT_RUN_SYNC_PODMAN_TESTS=1, which only
its CI job sets (tests/sync/host/tiers.py); every module here refuses to
load anywhere else.
"""

from ..tiers import require

require("PARISHKIT_RUN_SYNC_PODMAN_TESTS")
