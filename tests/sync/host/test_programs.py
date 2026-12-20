"""No tier L or S test can run Podman, Docker or systemctl (tier S).

Tiers L and S run where the maintainer allows (a developer's Mac
included), so none of their files may reach a real program. Three rules
hold that, with failing examples:

- the structural rule here: no file of the tier L and S lists (their
  helpers included) names a way to start a program or send a signal
  (``structure.PROCESS``: ``subprocess``, ``os.posix_spawn``, ``os.exec*``,
  ``os.system``, ``pty``, ...), so a program can be reached only through
  the package, and so only through a host's ``run``. The guard's own files
  are the named exceptions, each by exact name: its failing examples,
  which start and signal on purpose under the guard, and the names its
  tests and the structural tests' examples quote;
- ``FakeHost.run`` (Sync's ``SyncHost``'s too) answers only with a
  fake program, and a program with no fake fails the test
  (``test_fakehost.py``), so the fake Podman is
  the only Podman a tier L test reaches;
- the guard, armed for every tier L and S test, refuses any start or
  signal that still gets through (``test_guard.py``).

The lists are this directory's and the shared host tests'
(``tests/hosttools``), whose files are held to the same rule here. Tier
P and the Podman fact, in their own directories, are not on these lists:
only their CI jobs or a container collect them.
"""

from fnmatch import fnmatchcase

import pytest
from hosttools import structure
from hosttools import tiers as shared_tiers

from . import tiers

# The guard's files, and the names each may use: they quote or make the
# calls the guard refuses, on purpose.
# Each is named by its path under tests/.
GUARDS = {
    # Imported before anything is armed (a ctypes.dlopen event).
    "hosttools/guard.py": {"import:ctypes"},
    # The guard's failing examples: every call it refuses, made under it.
    "hosttools/guard_examples.py": None,
    # Examples run under the guard, and a quoted name.
    "hosttools/test_guard.py": {"os.kill"},
    # A standard callable re-exported by a fake module of ours.
    "hosttools/test_structure.py": {"os.kill"},
}

TESTS = tiers.HERE.parents[1]
# Every file of the tier L and S lists, this directory's and the shared
# host tests', by its path under tests/.
ELIGIBLE = sorted(
    (lists.HERE / name).relative_to(TESTS).as_posix()
    for lists in (shared_tiers, tiers)
    for name in lists.LOGIC | lists.STRUCTURAL | lists.HELPERS
)


def module_of(name):
    """A file's module name, from its path under tests/ (``hosttools.x``)."""
    return name.removesuffix(".py").replace("/", ".")


def starts(source, module):
    """The names in ``source`` that start a program or send a signal."""
    return {
        name
        for name in structure.used_names(source, module)
        if any(fnmatchcase(name, pattern) for pattern in structure.PROCESS)
    }


@pytest.mark.parametrize("name", ELIGIBLE)
def test_no_tier_l_or_s_file_names_a_way_to_start_a_program(name):
    source = (TESTS / name).read_text(encoding="utf-8")
    found = starts(source, module_of(name))
    allowed = GUARDS.get(name, set())
    if allowed is None:
        return
    assert found <= allowed, f"{name} names {sorted(found - allowed)}"


def test_each_guard_exception_is_still_needed():
    # An exception no longer used is taken away, so none outlives its file.
    for name, allowed in GUARDS.items():
        assert name in ELIGIBLE
        if allowed is None:
            continue
        source = (TESTS / name).read_text(encoding="utf-8")
        found = starts(source, module_of(name))
        assert allowed <= found, name


@pytest.mark.parametrize(
    "source",
    [
        "import subprocess\nsubprocess.run(['podman', 'ps'])\n",
        "import os\nos.posix_spawn('/usr/bin/docker', ['docker'], {})\n",
        "import os\nos.system('systemctl stop parishkit-sync')\n",
        "from os import execv\nexecv('/usr/bin/podman', ['podman'])\n",
        "import pty\npty.spawn(['/usr/bin/podman'])\n",
        "import asyncio\nasyncio.create_subprocess_exec('podman')\n",
    ],
)
def test_a_file_that_would_start_a_program_fails_the_rule(source):
    assert starts(source, f"{tiers.__package__}.test_example")
