"""Every host path the tools use, in one table.

These are the host's layout (docs/specs/sync/deployment/spec.md), not
settings: no environment variable or option moves them, so a published
tool cannot be pointed somewhere else (R-REF-7). Tests never touch them;
they run against a fake host. A structural test keeps every other
absolute path out of the package, and ``/proc`` to the host alone, except
``runtime``'s kernel-name check, which runs before this module may be
imported.
Each later pull request adds the paths its flow uses.
"""

from pathlib import PurePosixPath

# Sync's state on the host: which release the database is, and the
# records of an unfinished change.
STATE_DIR = PurePosixPath("/var/lib/parishkit-sync")
STATE = STATE_DIR / "state.json"
CHANGING = STATE_DIR / "changing"
SNAPSHOT = STATE_DIR / "snapshot.sqlite3"
ROLLBACK_DIR = STATE_DIR / "rollback"

# The installer's log, which every message also reaches (setup codes
# scrubbed).
LOG_DIR = PurePosixPath("/var/log/parishkit-sync")
INSTALL_LOG = LOG_DIR / "install.log"

# The deployment and intent locks (host-tooling spec, Locks).
DEPLOYMENT_LOCK = PurePosixPath("/run/parishkit-sync-install.lock")
INTENT_LOCK = PurePosixPath("/run/parishkit-sync-install.intent")

# What every program the tools start reads as standard input, and its
# search path (each program is named by an absolute path all the same).
DEV_NULL = PurePosixPath("/dev/null")
PROGRAM_PATH = "/usr/sbin:/usr/bin:/sbin:/bin"

# The host command, and where the image keeps the host files the installer
# copies out after verifying it.
HOST_COMMAND = PurePosixPath("/usr/local/sbin/parishkit-sync")
IMAGE_HOST_FILES = PurePosixPath("/usr/local/share/parishkit-sync/host")
