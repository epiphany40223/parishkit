"""Every host path Sync's tools use, in one table, and each tool's layout.

These are the host's layout (docs/specs/sync/deployment/spec.md), not
settings: no environment variable or option moves them, so a published
tool cannot be pointed somewhere else (R-REF-7). Tests never touch them;
they run against a fake host. A structural test keeps every other
absolute path out of the package (but ``layout``'s, the paths every host
has, which this table takes from there), and ``/proc`` to the host alone,
except ``runtime``'s kernel-name check, which runs before this module may
be imported. The layouts, at the end, are what the shared modules are
given of Sync's own (``layout.Layout``), its secrets' shape among them:
``LAYOUT`` for the host command, ``INSTALL_LAYOUT`` and ``UPDATE_LAYOUT``.
Each later pull request adds the paths its flow uses.
"""

import dataclasses
import re
from pathlib import PurePosixPath

from parishkit.hosttools import layout

# The root, where every walk to a directory starts (R-OTH-11).
ROOT = layout.ROOT

# Sync's database, by its file's name wherever a copy of it is kept: in
# its data volume, with its write-ahead log beside it there, in a
# backup's working directory and in a restore's staging.
DATABASE = "sync.sqlite3"
DATABASE_WAL = f"{DATABASE}-wal"

# Sync's state on the host: which release the database is, and the
# records of an unfinished change.
STATE_DIR = PurePosixPath("/var/lib/parishkit-sync")
# The files the shared installer and updater keep there (``statefiles``),
# and the two of them that Sync's own tools name.
FILES = layout.StateFiles(STATE_DIR)
STATE = FILES.state
CHANGING = FILES.changing
SNAPSHOT = STATE_DIR / "snapshot.sqlite3"
# What makes it count: whose database it is, its size and its sha256. And what
# there is only while it is made (``snapshot``): root's copy where a file needs a
# name from the start, and the directory that Sync's own copy is written in.
SNAPSHOT_FOR = STATE_DIR / "snapshot.for"
SNAPSHOT_NEW = STATE_DIR / "snapshot.sqlite3.new"
SNAPSHOT_WORK = STATE_DIR / "snapshotting"
# The start hold (Sync's unit does not start while it exists) and the
# restarts and reload an unfinished change still needs.
HOLD = STATE_DIR / "hold"
PENDING = STATE_DIR / "pending"
# The event a one-off gives to ``parishkit-sync host-event``, kept until the
# image has recorded it (``calls``, "host event").
EVENT = STATE_DIR / "event.json"
# What the tools installed from a release, by name and sha256, and the subnet
# they wrote into ``sync.yaml`` (``hostfiles``).
HOST_FILES = STATE_DIR / "host-files.json"
ROLLBACK_DIR = STATE_DIR / "rollback"
# What says that a person had Sync go back to an older release, or to a backup:
# until that has ended and is recorded (``state.read_going_back``).
GOING_BACK = ROLLBACK_DIR / "going-back.json"
# Where the installer's restore one-off reads the copy it restores: a
# directory root makes for it, root's with the image's group, and the copy
# inside, which the image's user may read but neither write nor change
# (the host-tooling spec's Backup and restore). A fixed name, so a run
# killed outright leaves nothing a later run cannot find by name.
RESTORING = STATE_DIR / "restoring"
RESTORE_COPY = RESTORING / DATABASE
# The dedicated backup directory the host command's messages suggest for
# ``backup DIR`` (root:root, 0700, holding nothing but backups): an
# example only, as DIR is always the administrator's choice.
BACKUP_EXAMPLE = PurePosixPath("/var/backups/parishkit-sync")

# Each tool's log, which its every message also reaches (setup codes
# scrubbed), in the directory every product's tools share. The installer's
# and the updater's are JSON events, as the shared tools write them; the
# host command's lines are text, so its log is its own: a file has one form.
LOG_DIR = PurePosixPath("/var/log/parishkit")
INSTALL_LOG = LOG_DIR / "sync-install.log"
UPDATE_LOG = LOG_DIR / "sync-update.log"
COMMAND_LOG = LOG_DIR / "sync-command.log"

# The deployment, intent and host-command locks (host-tooling spec,
# Locks). They live on /run, a tmpfs a reboot empties, and are opened in
# place, never replaced; only the host-command lock's file holds anything,
# a note its holder writes in place. So none is written atomically, and
# none is in the table of files written atomically below.
DEPLOYMENT_LOCK = PurePosixPath("/run/parishkit-sync-install.lock")
INTENT_LOCK = PurePosixPath("/run/parishkit-sync-install.intent")
COMMAND_LOCK = PurePosixPath("/run/parishkit-sync-command.lock")

# What every program the tools start reads as standard input, and its
# search path; where a call's output goes (``layout``'s, every host's).
DEV_NULL = layout.DEV_NULL
PROGRAM_PATH = layout.PROGRAM_PATH
OUTPUT_DIR = layout.OUTPUT_DIR

# The programs the tools run, and the host's own Python, which starts a
# tool's zipapp again as a lock holder.
PODMAN = PurePosixPath("/usr/bin/podman")
# Opens the file a call reads, then becomes Podman (``oneoff.READ``).
BASH = PurePosixPath("/usr/bin/bash")
PYTHON = PurePosixPath("/usr/bin/python3")
# Sync's account and group on the host, and their uid and gid: the
# image's user's (deploy/sync/Dockerfile's USER), which its containers
# run as and its keyring belongs to.
ACCOUNT = "parishkit-sync"
ACCOUNT_ID = 10001

# Downloads (``download``, R-OTH-8): curl, and the system's certificate
# authorities alone (``layout``'s, every host's).
# Each download but cosign's is written into the tool's own working
# directory in /run, a small RAM tmpfs that systemd, Podman and the
# locks share (R-PROC-22), so ``download`` holds each to 16 MiB there.
CURL = layout.CURL
CA_BUNDLE = layout.CA_BUNDLE
NO_CA_DIR = layout.NO_CA_DIR
WORK_DIR = PurePosixPath("/run/parishkit-sync-install")
UPDATE_WORK_DIR = PurePosixPath("/run/parishkit-sync-update")
# The pinned cosign the installer verifies the release with, where the
# bash installer kept it (7.2-Q5): written atomically by the installer,
# its temporary file downloaded by curl into its own directory on disk,
# never into /run (``download.COSIGN_LIMIT``).
LIB_DIR = PurePosixPath("/usr/local/lib/parishkit-sync")
COSIGN = LIB_DIR / "cosign"
# cosign's HOME while it verifies (7.2-Q6): a directory of root's, 0700,
# under the working directory, so what cosign keeps there (sigstore's
# trust root) goes with it, and no file of the host's is read for it.
COSIGN_HOME = WORK_DIR / "home"
UPDATE_COSIGN_HOME = UPDATE_WORK_DIR / "home"

# The installer's lookups before any change (``preflight``): accounts
# and groups; systemd's services; what listens; whether the server is a
# container; and the kernel's tables of its swap and its memory.
GETENT = PurePosixPath("/usr/bin/getent")
SYSTEMCTL = PurePosixPath("/usr/bin/systemctl")
# A path with its links followed, for the updater (``before``).
REALPATH = PurePosixPath("/usr/bin/realpath")
SS = PurePosixPath("/usr/bin/ss")
DETECT_VIRT = PurePosixPath("/usr/bin/systemd-detect-virt")
SWAPS = PurePosixPath("/proc/swaps")
MEMORY = PurePosixPath("/proc/meminfo")
# Podman's generator of systemd services from units, where systemd finds it.
GENERATOR = PurePosixPath("/usr/lib/systemd/system-generators/podman-system-generator")
# The ranges of subordinate IDs each account may map into a user
# namespace (subuid(5), subgid(5)): none may contain Sync's.
SUBUID = PurePosixPath("/etc/subuid")
SUBGID = PurePosixPath("/etc/subgid")
# The static table of names (hosts(5)): never read, only named to the
# administrator, since an entry there passes the name's check.
HOSTS = PurePosixPath("/etc/hosts")

# Sync's configuration on the host: its bootstrap file and the keyring of
# credential master keys (deployment spec, Installer).
CONFIG_DIR = PurePosixPath("/etc/parishkit-sync")
SYNC_YAML = CONFIG_DIR / "sync.yaml"
KEYRING = CONFIG_DIR / "keys"
# Where the first key is made, before the whole directory takes the keyring's name.
NEW_KEYRING = CONFIG_DIR / ".keys.new"
CADDYFILE = CONFIG_DIR / "Caddyfile"
# Where Sync's units are installed (quadlet's directory), and where
# Podman keeps its images and, below, its named volumes, each a
# directory of the volume's name (what shows an installation when
# state.json is missing, R-REF-2) with the volume's files in ``_data``.
QUADLET_DIR = PurePosixPath("/etc/containers/systemd")
# Every unit that any release of Sync has shipped, for the sweep below. One that
# a later release drops stays here: going back installs it again.
UNITS = tuple(
    QUADLET_DIR / name
    for name in (
        *("parishkit-sync.container", "parishkit-sync-caddy.container"),
        *("parishkit-sync.network", "parishkit-sync-data.volume"),
        *("parishkit-sync-static.volume", "parishkit-sync-caddy-data.volume"),
        "parishkit-sync-caddy-config.volume",
    )
)
STORAGE_DIR = PurePosixPath("/var/lib/containers/storage")
# Where a pull first puts what it downloads, if Podman does not say.
STAGING_DIR = PurePosixPath("/var/tmp")
VOLUMES_DIR = STORAGE_DIR / "volumes"
VOLUME_DATA = "_data"
# The swapfile the installer makes (14.2) on a host without swap: a name
# of its own, so it is never taken for the administrator's.
SWAPFILE = PurePosixPath("/swapfile.parishkit-sync")
# What the server mounts, and swaps to, as it starts (fstab(5)); and the links to
# its disks by what they are, which say whether one has more than one path.
FSTAB = PurePosixPath("/etc/fstab")
DISK_IDS = PurePosixPath("/dev/disk/by-id")
# The disks that multipathd was ever told are its own, in use now or not.
MULTIPATH_IDS = PurePosixPath("/etc/multipath/wwids")
# The programs that change the server (``install_server``), and the home and the
# shell of Sync's account: a path that Debian's policy has never there, and a
# program that refuses a login.
GROUPADD = PurePosixPath("/usr/sbin/groupadd")
USERADD = PurePosixPath("/usr/sbin/useradd")
FALLOCATE = PurePosixPath("/usr/bin/fallocate")
MKSWAP = PurePosixPath("/usr/sbin/mkswap")
SWAPON = PurePosixPath("/usr/sbin/swapon")
LSATTR = PurePosixPath("/usr/bin/lsattr")
NO_HOME = PurePosixPath("/nonexistent")
NO_LOGIN = PurePosixPath("/usr/sbin/nologin")

# Inside Sync's image (deploy/sync/Dockerfile): where its unit mounts the
# data and static volumes and the bootstrap file, and its private /tmp.
IMAGE_DATA = PurePosixPath("/parishkit/sync")
IMAGE_STATIC = IMAGE_DATA / "static"
IMAGE_SYNC_YAML = PurePosixPath("/parishkit/config/sync.yaml")
IMAGE_TMP = PurePosixPath("/tmp")
# Where a backup's one-off writes its copy (its working directory,
# mounted read-write), and where the restore one-off reads the copy it
# restores (``RESTORING``, mounted read-only): each the file ``sync.sqlite3``
# there, a fixed name, so no caller chooses a path inside the image.
IMAGE_BACKUP = PurePosixPath("/parishkit/backup")
IMAGE_RESTORE = PurePosixPath("/parishkit/restore")

# The host command, and where the image keeps the host files the installer
# copies out after verifying it.
HOST_COMMAND = PurePosixPath("/usr/local/sbin/parishkit-sync")
# The directories the installer writes Sync's own files into, each of
# which must be one only root can change before it reads or writes
# anything there (``preflight.trusted_paths``, B-18); the state directory
# first, which the installer walks before the rest. The status file's own
# directory (``StateFiles.status_dir``) is mounted read-only into the portal.
OWN_DIRS = (STATE_DIR, CONFIG_DIR, QUADLET_DIR, HOST_COMMAND.parent, LIB_DIR)
OWN_DIRS += (FILES.status_dir,)
# The two that every server has, where the installer writes one file each: a line
# of fstab, and the swapfile. They are on the way to each of ``OWN_DIRS``, so the
# walk there proves them too: root's, and writable by nobody else, whatever else
# their mode says.
SERVER_DIRS = (FSTAB.parent, SWAPFILE.parent)
# Those that the installer's ``setup`` makes if they are missing, a parent first. The
# shared tools make the others.
MADE_DIRS = (CONFIG_DIR, QUADLET_DIR.parent, QUADLET_DIR, HOST_COMMAND.parent)
# What only a Stewardship site has on a server, one that somebody set up by hand long
# ago too: what its provisioning leaves, its containers' file, its database, and its
# settings. ``/opt/parishkit`` itself is no sign, nor is a directory that it shares
# with the older command-line tools (``config``, ``credentials``, ``run`` and so on).
STEWARDSHIP = tuple(
    PurePosixPath("/opt/parishkit", each)
    for each in (
        ".stewardship-provisioning.json",
        ".stewardship-provisioned.json",
        "config/services/compose.json",
        "run/persistent/postgresql",
    )
)
STEWARDSHIP += (PurePosixPath("/etc/parishkit/stewardship-deployment.yaml"),)
IMAGE_SHARE = PurePosixPath("/usr/local/share/parishkit-sync")
IMAGE_HOST_FILES = IMAGE_SHARE / "host"
# What is in it, and not the directory itself, as ``podman cp`` is told.
IMAGE_HOST_CONTENTS = f"{IMAGE_HOST_FILES}/."
# A plain path below one of these, as a pattern: no empty name, and none that
# starts with a dot or a dash.
PLAIN = r"(?:\x2f[A-Za-z0-9_][A-Za-z0-9._-]*)+"

# Pages of the portal, each of which answers before its setup is finished too: its own
# health, and where the setup code is entered.
HEALTH_PAGE = "/health"
SETUP_PAGE = "/setup/"

# Every file the tools write atomically (``durable``'s ``write`` and
# ``write_by``). A power cut mid-write can leave ``.NAME.TOKEN.tmp``
# beside one, which the installer removes by exactly those names
# (R-DUR-26), so a file written atomically but missing here would leave
# its leftovers for ever. ``FILES.written`` are the shared tools' files. A
# structural test holds every such write to a name in this table, and every
# directory in it to ``OWN_DIRS`` and ``SERVER_DIRS``; each later task that writes
# another file atomically adds it here (the rollback
# copy's ``.for``, 14.5, at a fixed name, since this table holds fixed names only).
WRITTEN_ATOMICALLY = frozenset(
    {*FILES.written, HOLD, PENDING, EVENT, HOST_FILES, HOST_COMMAND, COSIGN}
    | {*UNITS, CADDYFILE, SYNC_YAML, FSTAB, SWAPFILE, SNAPSHOT_FOR}
)

# Sync's secrets, which every message its tools write is scrubbed of
# (``layout.Layout.secrets``). A setup code is ``secrets.token_urlsafe(32)``
# (parishkit.sync.setup's TOKEN_BYTES): 43 characters of the URL-safe
# base64 alphabet. Anything of that shape standing on its own is scrubbed,
# whether or not this run saw it printed; a test ties the shape to the
# real tokens.
# A one-off container's name (``oneoff.NAME``'s pattern, which a test
# holds this to) is never taken for one: with a seven-digit process ID it
# is 43 such characters too, and a refusal that names a leftover one-off
# and its removal must name it whole, on the terminal and in the log
# (R-LCK-12, R-PROC-10). It is no secret, and no setup code has its shape.
ONE_OFF = r"parishkit-sync-run-[1-9][0-9]*-[0-9a-f]{16}"
_EDGE = r"(?![A-Za-z0-9_-])"
SETUP_CODE = re.compile(
    rf"(?<![A-Za-z0-9_-])(?!{ONE_OFF}{_EDGE})[A-Za-z0-9_-]{{43}}{_EDGE}"
)
# What messages say in place of one: the words Sync's logs have always had.
SECRETS = layout.Secrets(SETUP_CODE, "[setup code removed]")

# What the shared modules are given of Sync's own (``layout.Layout``):
# its name in messages, the tool's log and what messages call it, the
# three locks, where its downloads and its pinned cosign go, and its
# secrets. The host command's, then the two that differ from it by tool.
LAYOUT = layout.Layout(
    product="Sync",
    log=COMMAND_LOG,
    log_label="command log",
    locks=layout.LockFiles(DEPLOYMENT_LOCK, INTENT_LOCK, COMMAND_LOCK),
    work_dir=WORK_DIR,
    lib_dir=LIB_DIR,
    cosign=COSIGN,
    secrets=SECRETS,
)
INSTALL_LAYOUT = dataclasses.replace(LAYOUT, log=INSTALL_LOG, log_label="install log")
UPDATE_LAYOUT = dataclasses.replace(
    LAYOUT, log=UPDATE_LOG, log_label="update log", work_dir=UPDATE_WORK_DIR
)
