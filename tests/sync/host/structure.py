"""Sync's table for the structural tests' harness (``hosttools.structure``).

The shared harness holds the rules and the shared modules' table; this
module gives it Sync's host package and fake host: which sensitive names
each of their modules may use (``OWN``), keyed by full dotted name, and
which of Sync's modules own which kinds of name (``OWNERS``). ``SOURCES``,
``ALLOWED`` and ``RULES`` are what Sync's structural tests check: Sync's
modules, its fakes and the shared modules its tools carry, against the
shared table and this one.
"""

from pathlib import Path

from hosttools import structure
from hosttools.structure import named

from . import words

PACKAGE = structure.SOURCE / "parishkit" / "sync" / "host"
PACKAGE_NAME = "parishkit.sync.host"
# Sync's fakes, in this package, beside the shared ones.
HARNESS = Path(__file__).parent
HARNESS_NAME = __package__
HARNESS_MODULES = {
    f"{HARNESS_NAME}.{name}": HARNESS
    for name in words("fakeapt fakegetent fakepodman fakesystemctl synchost")
}

# What each of Sync's modules may use, as exact names, by its short name.
TABLE = {
    "__init__": set(),
    # Sync's tools, for the shared build: a command run by developers and
    # CI, never in a zipapp, as build is.
    "tools": set(words("SystemExit")),
    "paths": set(words("path:/ pathlib.PurePosixPath")),
    # One-off containers: pure logic over the run it is given; it reads a
    # program's name from its path.
    "oneoff": set(words("import:posixpath posixpath.basename")),
    # Backups and restores: pure logic over durable and the run it is
    # given; it reads a path's form and a stat result's type.
    "backup": set(
        words(
            "import:posixpath posixpath.basename posixpath.normpath "
            "import:stat stat.S_ISDIR stat.S_ISREG "
            "contextlib.suppress import:contextlib"
        )
    ),
    # The host command's entry point: the only module (with the
    # installer's, 7.1) that builds the real machine; it reads its own
    # arguments, and the environment for its holder mode only.
    "command": set(
        words(
            "import:os import:parishkit.hosttools.host "
            "import:parishkit.hosttools.syscalls import:posixpath import:sys "
            "os.environ posixpath.realpath sys.argv"
        )
    ),
    # The installer's entry point: with the host command's, the only
    # module that builds the real machine; it reads its own arguments and
    # path (made absolute against the working directory, for its trust
    # check), and the environment for its holder mode only. shlex quotes
    # the refused file's path in the refusal's commands, and a recorded
    # backup's in the ways out; --rollback's path is read for its form.
    "installer": set(
        words(
            "import:os import:parishkit.hosttools.host "
            "import:parishkit.hosttools.syscalls import:posixpath import:sys "
            "os.environ posixpath.abspath sys.argv import:shlex shlex.quote "
            "posixpath.normpath import:stat stat.S_ISDIR stat.S_IMODE"
        )
    ),
    # The packages Sync needs: pure logic over the run's calls it is given.
    "packages": set(),
    # release.json: pure logic over the run and durable store it is given.
    "release": set(words("contextlib.suppress import:contextlib")),
    # The installer's checks of the host itself: pure logic over durable
    # and the run's lookups it is given; ipaddress reads an address's form.
    "preflight": set(
        words("import:ipaddress ipaddress.ip_address import:stat stat.S_ISREG")
    ),
    # Sync's state files, through durable: it only looks at a file's type.
    "state": set(words("import:stat stat.S_ISDIR stat.S_ISREG")),
}

# What each of Sync's fakes may use, by its short name.
HARNESS_TABLE = {
    # Sync's fake host: the shared one, with Sync's fake programs.
    "synchost": set(
        words(
            "hosttools.fakehost.FakeHost hosttools.fakehost.HARNESS_ONLY "
            "relative1:fakepodman.Container relative1:fakeapt.FakeApt "
            "relative1:fakepodman.FakePodman relative1:fakegetent.FakeGetent "
            "relative1:fakesystemctl.FakeSystemctl hosttools.fakecosign.FakeCosign"
        )
    ),
    # Sync's fake programs, which end their calls as the shared ones do.
    "fakepodman": set(
        words("hosttools.fakeprogram.Outcome hosttools.fakeprogram.ended")
    ),
    "fakegetent": set(
        words("hosttools.fakeprogram.Outcome hosttools.fakeprogram.ended")
    ),
    "fakesystemctl": set(
        words("hosttools.fakeprogram.Outcome hosttools.fakeprogram.ended")
    ),
    "fakeapt": set(words("hosttools.fakeprogram.Outcome hosttools.fakeprogram.ended")),
}

# Both, by full dotted name. A module missing here fails, and so does a
# declared name the module no longer uses.
OWN = {**named(PACKAGE_NAME, TABLE), **named(HARNESS_NAME, HARNESS_TABLE)}


# Which of Sync's modules own which kinds of name, beside the shared
# owners (``structure.RULES``).
OWNERS = {
    # Sync's tools, the command that runs build.
    "exiting": {f"{PACKAGE_NAME}.tools"},
    # Each entry point reads it for its holder mode only (R-PROC-21).
    "reading the environment": {
        f"{PACKAGE_NAME}.{n}" for n in ("command", "installer")
    },
    # Sync's table of every host path its tools use.
    "holding a host path": {f"{PACKAGE_NAME}.paths"},
    # The real machine is built only by each tool's entry point.
    "building the real machine": {
        f"{PACKAGE_NAME}.{n}" for n in ("command", "installer")
    },
}

SOURCES = structure.modules(
    {PACKAGE_NAME: PACKAGE, **structure.PACKAGES},
    {**structure.HARNESS_MODULES, **HARNESS_MODULES},
)
ALLOWED = {**structure.ALLOWED, **OWN}
RULES = structure.rules(OWNERS)
