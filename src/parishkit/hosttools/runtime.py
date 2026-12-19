"""The checks every host tool makes before anything else (R-REF-9).

The build tool copies this file's source into each zipapp's
``__main__.py`` and appends the tool's launcher, so the checks run before
any module of the package is imported. That is why this module imports
nothing of the package, writes its own refusal, and uses only syntax old
Pythons parse (no f-strings, annotations, ``:=`` or ``match``): a host
whose ``python3`` is too old must get the refusal below, not a
``SyntaxError``. A structural test holds it to that. Messages are joined
with ``+``, since the linter would turn ``%`` into f-strings.

The checks run in the order of the spec's Runtime section: the platform,
the Python version, the standard modules the tool needs, then root.
"""

import importlib
import os
import sys

MINIMUM = (3, 12)

# The kernel's own name for itself. An inherited environment can change
# neither this nor sys.platform, so a tool started on a Mac or under an
# emulation layer that only claims to be Linux is refused here.
OSTYPE = "/proc/sys/kernel/ostype"


def platform_refusal(platform, ostype):
    """Refuse anything but Linux, by both the interpreter and the kernel."""
    if platform == "linux" and ostype == "Linux":
        return None
    return (
        "This tool runs only on Linux (Ubuntu 24.04). This machine reports "
        "the platform " + repr(platform) + " and the kernel " + repr(ostype) + "."
    )


def version_refusal(version, executable):
    """Refuse a Python older than ``MINIMUM``, naming the one running."""
    if tuple(version[:2]) >= MINIMUM:
        return None
    return (
        "This tool needs Python "
        + _dotted(MINIMUM)
        + " or newer; "
        + str(executable)
        + " is Python "
        + _dotted(version[:2])
        + ". Run it "
        "with /usr/bin/python3 (Ubuntu 24.04's is new enough)."
    )


def _dotted(version):
    """Write a version as numbers joined by dots."""
    return ".".join(str(number) for number in version)


def modules_refusal(missing):
    """Refuse when standard modules the tool needs are not installed."""
    if not missing:
        return None
    return (
        "Python's standard modules " + ", ".join(missing) + " are not "
        "installed. On Ubuntu, install them with: "
        "sudo apt-get install python3 libpython3-stdlib"
    )


def root_refusal(euid):
    """Refuse anyone but root, naming the user ID it runs as."""
    if euid == 0:
        return None
    return (
        "This tool must run as root, and this is user ID "
        + str(euid)
        + ": run it with sudo."
    )


def read_ostype(path=OSTYPE):
    """Return the kernel's name for itself, or None if it can't be read."""
    try:
        with open(path, encoding="ascii") as handle:
            return handle.read(64).strip()
    except (OSError, ValueError):
        return None


def missing_modules(names):
    """List the modules of ``names`` that can't be imported.

    Some distributions split ``ssl`` or ``sqlite3`` (or the C extensions
    they load, ``_ssl`` and ``_sqlite3``) into packages of their own, so a
    tool names the ones it needs and is refused before it starts rather
    than failing halfway. Each is imported, not only found: ``ssl.py`` can
    be there while ``_ssl`` is not.
    """
    missing = []
    for name in names:
        try:
            importlib.import_module(name)
        except ImportError:
            missing.append(name)
    return missing


def refusal(needed):
    """Return why this host can't run the tool, or None if it can.

    The checks short-circuit, so each one only runs once those before it
    have passed: the root check never runs off Linux, for example.
    """
    return (
        platform_refusal(sys.platform, read_ostype())
        or version_refusal(sys.version_info, sys.executable)
        or modules_refusal(missing_modules(needed))
        or root_refusal(os.geteuid())
    )


def launch(modules, entry, release):
    """Import every module the tool uses, then run its entry point.

    A zipapp is read again by path whenever a module is first imported, so
    a file replaced while the tool runs must never be read: every module is
    imported here, before the tool does anything. ``entry`` names the
    module whose ``main(release)`` runs the tool; its result is the exit
    status.
    """
    loaded = {}
    for name in modules:
        loaded[name] = importlib.import_module(name)
    return loaded[entry].main(release)


def run(tool, needed, modules, entry, release):
    """Check the host, then launch the tool; exit with its status.

    This is what each zipapp's ``__main__.py`` calls. A refusal is written
    here, directly, because no module of the package (``output`` included)
    may be imported before the checks pass.
    """
    reason = refusal(needed)
    if reason is not None:
        sys.stderr.write(tool + ": " + reason + "\n")
        sys.exit(1)
    sys.exit(launch(modules, entry, release))
