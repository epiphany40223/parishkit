"""How the ``sync-browser-engine`` jobs split the browser tests (#2531).

``PARISHKIT_SYNC_BROWSER_SHARD=I/N`` makes a run keep part I of N (counted
from 1); unset, a run keeps every test. A test's part is the SHA-256 of its
node id, modulo N: the id alone decides, so a test keeps its part when others
are added or removed, every run of a tree agrees, and the N parts are disjoint
and complete. The id names the engine, so the engines split differently.

This module has no side effects, so ``tests/sync/test_browser_shards.py`` can
import it in a run without the browser tests.
"""

import hashlib
import os
import re

import pytest

VARIABLE = "PARISHKIT_SYNC_BROWSER_SHARD"


def parse(value):
    """``I/N`` as two integers, 1 <= I <= N; anything else is refused."""
    match = re.fullmatch(r"([1-9][0-9]*)/([1-9][0-9]*)", value)
    if match is None or int(match[1]) > int(match[2]):
        raise pytest.UsageError(
            f"{VARIABLE} must be I/N with 1 <= I <= N, such as 2/3, not {value!r}"
        )
    return int(match[1]), int(match[2])


def shard_of(nodeid, count):
    """Which of ``count`` parts (from 1) the test ``nodeid`` is in."""
    digest = hashlib.sha256(nodeid.encode()).hexdigest()
    return int(digest, 16) % count + 1


def select(config, items):
    """Keep this run's part of ``items`` in place; deselect the rest.

    Deselected, never skipped: the jobs use ``--require-no-skips``, which
    fails a skip. A part with no test fails, as an empty selection does,
    because it would prove nothing.
    """
    value = os.environ.get(VARIABLE)
    if value is None:
        return
    index, count = parse(value)
    kept, rest = [], []
    for item in items:
        (kept if shard_of(item.nodeid, count) == index else rest).append(item)
    if not kept:
        raise pytest.UsageError(f"{VARIABLE}={value} selects no test")
    if rest:
        config.hook.pytest_deselected(items=rest)
        items[:] = kept
