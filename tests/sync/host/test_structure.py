"""Structural tests of Sync's host package and fakes, with the shared
modules its tools carry.

See ``hosttools/structure.py`` for how names are read and what the
tables and rules say, and ``structure.py`` here for Sync's table. The
harness's own examples, and the shared package's tests alone, are in
``tests/hosttools/test_structure.py``.
"""

import ast
import io
import zipfile

import pytest
from hosttools.structure import (
    SOURCE,
    durable_write_targets,
    misowned,
    names_curl,
    newer_syntax,
    undeclared,
    unused,
)

from parishkit.hosttools import build
from parishkit.sync.host import paths, release, tools

from . import structure

SOURCES = structure.SOURCES
SHARED = "parishkit.hosttools"


def own(name):
    """The full dotted name of Sync's module ``name``."""
    return f"{structure.PACKAGE_NAME}.{name}"


def test_every_module_is_declared():
    assert set(SOURCES) == set(structure.ALLOWED)


@pytest.mark.parametrize("module", sorted(SOURCES))
def test_each_module_uses_only_what_it_declares(module):
    assert undeclared(SOURCES[module], structure.ALLOWED[module], module) == set()


@pytest.mark.parametrize("module", sorted(SOURCES))
def test_each_declaration_is_used(module):
    assert unused(SOURCES[module], structure.ALLOWED[module], module) == set()


def test_each_kind_of_name_is_declared_only_by_its_owners():
    assert misowned(structure.ALLOWED, structure.RULES) == []


@pytest.mark.parametrize(
    ("module", "name", "what"),
    [
        ("preflight", "path:/proc", "reading /proc"),
        ("state", ".write_text", "writing files"),
        ("state", "os.environ", "reading the environment"),
        ("state", "os._exit", "exiting"),
        ("state", "import:parishkit.hosttools.host", "building the real machine"),
        ("backup", "import:parishkit.hosttools.entry", "importing the entry point"),
        # The shared entry does both for the entry points.
        ("command", "import:parishkit.hosttools.syscalls", "building the real machine"),
        ("preflight", "ssl.create_default_context", "reaching the network"),
        ("tools", "os.environ", "reading the environment"),
        ("command", "sys.exit", "exiting"),
    ],
)
def test_a_misowned_declaration_of_syncs_fails_on_its_rule(module, name, what):
    found = misowned({own(module): {name}}, structure.RULES)
    assert what in [found[2] for found in found]


@pytest.mark.parametrize(
    ("module", "name"),
    [
        ("state", "posixpath.join"),
        ("command", "import:parishkit.hosttools.entry"),
        ("paths", "path:/"),
        ("paths", "path:/proc"),
        ("tools", "SystemExit"),
    ],
)
def test_syncs_owners_may_declare_what_their_rules_grant(module, name):
    assert misowned({own(module): {name}}, structure.RULES) == []


def test_only_download_the_fake_host_and_paths_name_curl():
    # Every download is download's call, with its pinned argument list
    # (R-OTH-8); the fake host maps curl's path to its fake, and paths
    # takes it from layout, which defines it, to keep Sync's table whole;
    # needs only has it looked for, never run, and update names it as one of
    # the two programs that --check may run.
    # A literal /usr/bin/curl anywhere else is a host path outside both.
    assert {m for m, source in SOURCES.items() if names_curl(source)} == {
        f"{SHARED}.download",
        "hosttools.fakehost",
        own("needs"),
        own("paths"),
        own("update"),
    }


def test_every_file_written_atomically_is_in_a_directory_trust_checked_first():
    # The sweep removes by path, which is safe only there (S-1): a later
    # task's new name in the table fails here until its directory is one of
    # the installer's own.
    checked = {*paths.OWN_DIRS, *paths.SERVER_DIRS}
    assert {path.parent for path in paths.WRITTEN_ATOMICALLY} <= checked
    # The walk to any of its own directories goes through every server's two.
    for each in paths.SERVER_DIRS:
        assert any(each in own.parents for own in paths.OWN_DIRS)
    assert set(paths.FILES.written) < paths.WRITTEN_ATOMICALLY


@pytest.mark.parametrize(
    "tool",
    [
        build.Tool(
            "example",
            tools.named("paths"),
            "parishkit.sync.host.paths",
            ("ssl",),
            platform=tools.PLATFORM,
        ),
        *tools.TOOLS.values(),
    ],
    ids=lambda tool: tool.name,
)
def test_every_zipapps_main_uses_only_old_syntax(tool):
    # runtime's source followed by the stamped call: all of it must parse
    # on an old python3, to give runtime's refusal.
    data = build.zipapp(tool, "1.2.3", SOURCE, 0)
    main = zipfile.ZipFile(io.BytesIO(data)).read("__main__.py").decode("utf-8")
    assert newer_syntax(main) == set()


# Reviewed calls, by module, as ``ast.unparse`` prints each call: of a
# two-argument ``.write`` that is not durable's, or is durable's but
# writes no file of Sync's; and the shared cosign module's one atomic
# write (#3526), of its layout's cosign, which names nothing of Sync's
# ``paths`` (no shared module may), so the test after the next holds
# Sync's layout's cosign to Sync's table instead (``mode=493`` is
# ``0o755`` as ``ast.unparse`` prints it). The shared updater's own files
# (#3528) are not in Sync's table: they are ``layout.StateFiles``, which
# its own sweep will use.
WRITE_EXEMPT = {
    f"{SHARED}.cosign": {"store.write_by(path, fill, check, mode=493)"},
    f"{SHARED}.statefiles": {"store.write(path, data, mode=mode, gid=gid)"},
    # ``write``'s own first half: its callers are what this test reads.
    f"{SHARED}.durable": {"self.write_beside(path, data, mode, uid, gid)"},
    # The shared updater's own zipapp and its previous copy (#3551), which
    # its own sweep will name.
    f"{SHARED}.selfupdate": {
        "store.write_beside(installed, data, mode=MODE)",
        "store.write(previous, _whole(store, running), mode=MODE)",
        "store.write(installed, _whole(store, previous), mode=MODE)",
        # And its systemd units (#3584).
        "store.write(path, data, mode=UNIT_MODE)",
    },
    # The update policy's last good copy (#3574), in ``StateFiles`` too.
    f"{SHARED}.policy": {
        "store.write(files.policy, records.dumped(loaded.fields, checked))"
    },
    # The shared installer's saved answers (#3653), in ``StateFiles`` too.
    f"{SHARED}.questions": {"store.write(files.answers, data)"},
    # A product's own source of packages (#3665), whose path its installer
    # gives: no updater's file.
    f"{SHARED}.distro": {"self.store.write(path, content, mode=420)"},
    # A release's host files, whose names ``test_hostfiles`` holds to the table;
    # and the new bootstrap file in the working directory, on ``/run``.
    "parishkit.sync.host.hostfiles": {
        "store.write(file.path, file.data, mode=file.mode)",
        "store.write(fixed, changed.encode(), mode=TEXT_MODE)",
    },
}


def atomic_writes_missing_from_the_table(source, exempt=()):
    """The targets of the possible durable writes in a source that are not
    a name in paths' table of files written atomically (None for one not
    named at all)."""
    return [
        target
        for target in durable_write_targets(source, exempt)
        if target is None
        or getattr(paths, target, None) not in paths.WRITTEN_ATOMICALLY
    ]


@pytest.mark.parametrize("module", sorted(SOURCES))
def test_every_atomic_write_writes_a_name_in_the_sweeps_table(module):
    # R-DUR-26: the installer sweeps leftovers by the table's names only.
    exempt = WRITE_EXEMPT.get(module, ())
    assert atomic_writes_missing_from_the_table(SOURCES[module], exempt) == []


def test_the_shared_cosign_writes_sync_s_cosign_which_is_in_the_table():
    # The exempt write's target, for Sync's tools: its layout's cosign.
    assert release.PINNED.path == paths.LAYOUT.cosign == paths.COSIGN
    assert paths.COSIGN in paths.WRITTEN_ATOMICALLY
    # And the exemption covers that one call alone: a second call of the
    # same text elsewhere in the module would write something else.
    (exempt,) = WRITE_EXEMPT[f"{SHARED}.cosign"]
    calls = [
        node
        for node in ast.walk(ast.parse(SOURCES[f"{SHARED}.cosign"]))
        if isinstance(node, ast.Call) and ast.unparse(node) == exempt
    ]
    assert len(calls) == 1


def test_only_an_exact_reviewed_call_is_exempt():
    source = "zf.write(path, arcname)\nzf.write(path, other)\n"
    exempt = {"zf.write(path, arcname)"}
    assert atomic_writes_missing_from_the_table(source, exempt) == [None]


@pytest.mark.parametrize(
    ("source", "missing"),
    [
        ("disk.write(paths.STATE, b'x')\n", []),
        ("disk.write(path=paths.CHANGING, data=b'x')\n", []),
        ("disk.write(paths.LOG_DIR, b'x')\n", ["LOG_DIR"]),
        ("disk.write(where, b'x')\n", [None]),
        ("disk.write(paths.STATE_DIR / 'x', b'x')\n", [None]),
        ("disk.write(data=b'x', path=where)\n", [None]),
        ("disk.write(*arguments)\n", [None]),
        ("disk.write(**arguments)\n", [None]),
        ("write = disk.write\nwrite(paths.STATE, b'x')\n", [None]),
        # Durable.write_by, whatever its arguments, called or not.
        ("store.write_by(paths.STATE, fill, check)\n", []),
        ("store.write_by(fill=f, check=c, path=paths.HOLD)\n", []),
        ("store.write_by(where, fill, check)\n", [None]),
        # And write's first half, which may leave the same leftover.
        ("store.write_beside(paths.STATE, data)\n", []),
        ("store.write_beside(where, data, mode=0o755)\n", [None]),
        ("store.write_by(paths.LOG_DIR)\n", ["LOG_DIR"]),
        ("store.write_by()\n", [None]),
        ("os.write_by(fd)\n", [None]),
        ("write = store.write_by\n", [None]),
        ("jobs.append(store.write_by)\n", [None]),
        # A file's write, and the adapter's.
        (
            "import os, sys\nsys.stdout.write('x')\nbuffer.write(b)\nos.write(fd, b)\n",
            [],
        ),
    ],
)
def test_a_write_outside_the_table_fails_closed(source, missing):
    assert atomic_writes_missing_from_the_table(source) == missing
