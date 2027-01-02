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
    for name in words(
        "fakegetent fakepodman fakequadlet fakeserver fakesystemctl synchost"
    )
}

# What each of Sync's modules may use, as exact names, by its short name.
TABLE = {
    "__init__": set(),
    # Sync's tools, for the shared build: a command run by developers and
    # CI, never in a zipapp, as build is.
    "tools": set(words("SystemExit")),
    # The values of its one-command script, for the shared bootstrap: the same.
    "bootstrap": set(words("SystemExit")),
    "paths": set(words("path:/ path:/proc pathlib.PurePosixPath")),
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
    # The host command's entry point: it builds the real machine, and
    # reads the environment for its holder mode, through entry; it reads
    # its own arguments.
    "command": set(
        words(
            "import:posixpath import:sys posixpath.realpath sys.argv "
            "import:parishkit.hosttools.entry"
        )
    ),
    # What Sync's tools know of its releases: pure logic.
    "release": set(),
    # What an update needs of its host: data.
    "needs": set(),
    # The hooks' calls: pure logic over the run it is given.
    "calls": set(),
    # What a failed command wrote, for a person and the log: pure logic.
    "failed": set(),
    # The installer's checks of the host itself: pure logic over durable
    # and the run's lookups it is given; ipaddress reads an address's form.
    "preflight": set(
        words(
            "import:ipaddress ipaddress.ip_address ipaddress.ip_network "
            "import:stat stat.S_IMODE stat.S_ISCHR stat.S_ISREG"
        )
    ),
    # Two of the installer's hooks, and its question: pure logic over what the
    # hook's context gives them.
    "install_host": set(),
    "install_questions": set(),
    # What the installer changes on the server itself: pure logic over durable and
    # the run it is given; it reads a mode.
    "install_server": set(words("import:stat stat.S_IMODE")),
    # The installer's fetch and setup: only what the modules above it do.
    "install_setup": set(),
    # The first start and the installation's end: the same.
    "install_start": set(),
    # Whether Sync is well: pure logic over the answer it is given.
    "health": set(),
    # Sync's keyring and the portal's name: the same, and never a key's content.
    "install_config": set(
        words(
            "contextlib.contextmanager contextlib.suppress import:contextlib "
            "import:stat stat.S_IMODE stat.S_ISDIR stat.S_ISREG"
        )
    ),
    # The images and host files: pure logic over durable and the run it is
    # given; hashlib and ipaddress read what it is given too.
    "hostfiles": set(
        words(
            "contextlib.contextmanager contextlib.suppress import:contextlib "
            "import:ipaddress ipaddress.ip_network "
            "pathlib.PurePosixPath import:stat stat.S_IMODE stat.S_ISDIR stat.S_ISREG"
        )
    ),
    # The running job waited for: pure logic over the run it is given.
    "drain": set(),
    # The updater's hooks up to Sync's stop: only what the modules above it do.
    "barrier": set(words("pathlib.PurePosixPath")),
    # Its copy of the database: pure logic over durable and the run.
    "snapshot": set(
        words("contextlib.contextmanager contextlib.suppress import:contextlib")
    ),
    # The change, and what comes after it: only what the modules above it do.
    "change": set(),
    "back": set(),
    # How an update ended, for Sync to record: pure logic over durable and the run.
    "notice": set(),
    # The database's schema read and compared: pure logic over the run, and over the
    # application's own format and comparison.
    "schema": set(
        words(
            "parishkit.schema_fingerprint.CHANGED "
            "parishkit.schema_fingerprint.EXTRA "
            "parishkit.schema_fingerprint.MISSING "
            "parishkit.schema_fingerprint.compare "
            "parishkit.schema_fingerprint.parse"
        )
    ),
    # Sync held, stopped and started: pure logic over durable and the run.
    "units": set(words("import:stat stat.S_IFDIR")),
    # The updater's hooks, and its releases: only what the modules above them and the
    # shared resolution do. It names the directories above one that Podman names.
    "before": set(words("pathlib.PurePosixPath")),
    "published": set(),
    # The updater's entry point: it reads its own arguments, and the shared one builds
    # the real machine.
    "update": set(
        words(
            "import:parishkit.hosttools.updater import:posixpath import:sys "
            "posixpath.realpath sys.argv"
        )
    ),
    # The installer's entry point: the same, with the shared install.
    "installer": set(words("import:parishkit.hosttools.install import:sys sys.argv")),
    # Sync's state files, through durable: it only looks at a file's type.
    "state": set(words("import:stat stat.S_ISDIR stat.S_ISREG")),
}

# What each of Sync's fakes may use, by its short name.
HARNESS_TABLE = {
    # Sync's fake host: the shared one, with Sync's fake programs.
    "synchost": set(
        words(
            "hosttools.fakehost.FakeHost hosttools.fakehost.HARNESS_ONLY "
            "relative1:fakepodman.Container relative1:fakepodman.FakePodman "
            "relative1:fakegetent.FakeGetent "
            "relative1:fakequadlet.FakeQuadlet relative1:fakeserver.FakeServer "
            "relative1:fakesystemctl.FakeSystemctl hosttools.fakecosign.FakeCosign "
            "hosttools.fakeprogram.Outcome hosttools.fakeprogram.ended "
            "pathlib.PurePosixPath"
        )
    ),
    # Sync's fake programs, which end their calls as the shared ones do.
    "fakepodman": set(
        words(
            "hosttools.fakeprogram.Outcome hosttools.fakeprogram.ended "
            "pathlib.PurePosixPath"
        )
    ),
    "fakegetent": set(
        words("hosttools.fakeprogram.Outcome hosttools.fakeprogram.ended")
    ),
    "fakequadlet": set(
        words(
            "hosttools.fakeprogram.Outcome hosttools.fakeprogram.ended "
            "pathlib.PurePosixPath"
        )
    ),
    "fakesystemctl": set(
        words("hosttools.fakeprogram.Outcome hosttools.fakeprogram.ended")
    ),
    "fakeserver": set(
        words(
            "hosttools.fakeprogram.Outcome hosttools.fakeprogram.ended "
            "pathlib.PurePosixPath"
        )
    ),
}

# Both, by full dotted name. A module missing here fails, and so does a
# declared name the module no longer uses.
OWN = {**named(PACKAGE_NAME, TABLE), **named(HARNESS_NAME, HARNESS_TABLE)}


# Which of Sync's modules own which kinds of name, beside the shared
# owners (``structure.RULES``).
OWNERS = {
    # Sync's tools, the command that runs build, and its bootstrap's.
    "exiting": {f"{PACKAGE_NAME}.tools", f"{PACKAGE_NAME}.bootstrap"},
    # Sync's table of every host path its tools use.
    "holding a host path": {f"{PACKAGE_NAME}.paths"},
    # Two of them are the kernel's tables of its swap and its memory, which the
    # installer's checks read through the run's store.
    "reading /proc": {f"{PACKAGE_NAME}.paths"},
    # Each tool's entry point builds the real machine, and reads the
    # environment for its holder mode (R-PROC-21), through the shared
    # entry.
    "importing the entry point": {f"{PACKAGE_NAME}.command"},
    # Sync's update tool, whose entry point is the shared one.
    "importing the update tool's entry point": {f"{PACKAGE_NAME}.update"},
    # And its installer, in the same way.
    "importing the installer's entry point": {f"{PACKAGE_NAME}.installer"},
}

SOURCES = structure.modules(
    {PACKAGE_NAME: PACKAGE, **structure.PACKAGES},
    {**structure.HARNESS_MODULES, **HARNESS_MODULES},
)
ALLOWED = {**structure.ALLOWED, **OWN}
RULES = structure.rules(OWNERS)
