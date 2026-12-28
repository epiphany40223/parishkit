"""Stewardship's table for the structural tests' harness
(``hosttools.structure``).

The shared harness holds the rules and the shared modules' table; this
module gives it Stewardship's host package and fake host: which
sensitive names each of their modules may use (``OWN``), keyed by full
dotted name, and which of Stewardship's modules own which kinds of name
(``OWNERS``). ``SOURCES``, ``ALLOWED`` and ``RULES`` are what
Stewardship's structural tests check: its modules, its fake and the
shared modules its tool carries, against the shared table and this one.
"""

from pathlib import Path

from hosttools import structure
from hosttools.structure import named

from . import words

PACKAGE = structure.SOURCE / "parishkit" / "stewardship" / "host"
PACKAGE_NAME = "parishkit.stewardship.host"
# Stewardship's fake host, in this package, beside the shared fakes.
HARNESS = Path(__file__).parent
HARNESS_NAME = __package__
HARNESS_MODULES = {
    f"{HARNESS_NAME}.{name}": HARNESS for name in words("fakedocker stewardshiphost")
}

# What each of Stewardship's modules may use, as exact names, by its
# short name.
TABLE = {
    "__init__": set(),
    # Stewardship's tools, for the shared build: a command run by
    # developers and CI, never in a zipapp, as build is.
    "tools": set(words("SystemExit")),
    # Its one-command script's values, for the shared bootstrap (#3215): a
    # command run in CI, as tools is.
    "bootstrap": set(words("SystemExit")),
    # Stewardship's table of every host path its tools use.
    "paths": set(words("path:/ pathlib.PurePosixPath")),
    # Its releases: pure logic over the shared modules' values.
    "release": set(),
    # What its updates need of a host: values.
    "needs": set(),
    # The check of every call: pure logic over the call it is given.
    "programs": set(),
    # The hooks (#3549), the table of the calls they make, and the releases
    # the engine asks about: pure logic over the run they are given.
    "docker": set(),
    "change": set(words("import:contextlib contextlib.suppress")),
    "published": set(),
    # A schema's fingerprint read and compared (#3591): pure logic, over the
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
    # The notice of a failed update (#3590): logic over the run it is given.
    "notice": set(),
    "before": set(
        words("import:contextlib contextlib.contextmanager contextlib.suppress")
    ),
    # The installer's questions (#3655): pure logic over the lookup it is
    # given; ipaddress reads an address's form.
    "install_questions": set(words("import:ipaddress ipaddress.ip_address")),
    # The installer's checks of the server (#3662): logic over the lookup
    # and the store it is given; ipaddress reads networks.
    "install_host": set(
        words(
            "import:contextlib contextlib.contextmanager import:ipaddress "
            "ipaddress.ip_address ipaddress.ip_network"
        )
    ),
    # The installer's runtime root, its settings and credentials (#3668,
    # #3674): logic over the run and the store it is given.
    "install_setup": set(words("import:stat stat.S_IROTH stat.S_ISDIR")),
    # Its firewall unit and status directory (#3674): the same.
    "install_server": set(words("import:stat stat.S_ISDIR")),
    # The first start (#3679): logic over the run and the store it is given.
    "install_start": set(words("import:contextlib contextlib.contextmanager")),
    # The backup's cron file (#3677): logic over the store it is given.
    "install_cron": set(),
    # The installer's Docker (#3665): logic over the run, the store and the
    # package layer it is given.
    "install_docker": set(),
    # Docker's public key (#3665), alone in its module: no path, but a line
    # of it starts with a slash.
    "docker_key": set(words("path:/")),
    # The installation's end (#3680): logic over the run it is given.
    "install_end": set(),
    # The installer's entry point (#3685): it reads its arguments and the
    # path of its own file, and the shared install builds the real machine.
    "installer": set(words("import:parishkit.hosttools.install import:sys sys.argv")),
    # The updater's entry point: it reads its arguments and the path of its
    # own file, which its lock holder starts, and the shared one (updater,
    # over entry) builds the real machine for it.
    "update": set(
        words(
            "import:parishkit.hosttools.updater import:posixpath import:sys "
            "posixpath.realpath sys.argv"
        )
    ),
}

# What Stewardship's fake host may use, by its short name.
HARNESS_TABLE = {
    "fakedocker": set(
        words(
            "hosttools.fakeprogram.Outcome hosttools.fakeprogram.ended "
            "relative1:stewardshiphost.StewardshipHost"
        )
    ),
    "stewardshiphost": set(
        words(
            "hosttools.fakecosign.FakeCosign hosttools.fakehost.FakeHost "
            "hosttools.fakehost.HARNESS_ONLY"
        )
    ),
}

# Both, by full dotted name. A module missing here fails, and so does a
# declared name the module no longer uses.
OWN = {**named(PACKAGE_NAME, TABLE), **named(HARNESS_NAME, HARNESS_TABLE)}


# Which of Stewardship's modules own which kinds of name, beside the
# shared owners (``structure.RULES``).
OWNERS = {
    # Stewardship's tools, the command that runs build, and its bootstrap's.
    "exiting": {f"{PACKAGE_NAME}.tools", f"{PACKAGE_NAME}.bootstrap"},
    # Stewardship's table of every host path its tools use.
    # (And the text of Docker's key, which only looks like one.)
    "holding a host path": {f"{PACKAGE_NAME}.paths", f"{PACKAGE_NAME}.docker_key"},
    # The updater's entry point, which runs through the shared one
    # (updater), never through entry itself; and the installer's.
    "importing the update tool's entry point": {f"{PACKAGE_NAME}.update"},
    "importing the installer's entry point": {f"{PACKAGE_NAME}.installer"},
}

SOURCES = structure.modules(
    {PACKAGE_NAME: PACKAGE, **structure.PACKAGES},
    {**structure.HARNESS_MODULES, **HARNESS_MODULES},
)
ALLOWED = {**structure.ALLOWED, **OWN}
RULES = structure.rules(OWNERS)
