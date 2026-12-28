"""Every host path Stewardship's updater uses, in one table, and its
``LAYOUT``.

These are the host's layout, the shared host-tooling spec's fixed paths
(HT-R-018), not settings: no environment variable or option moves them,
so a published tool cannot be pointed somewhere else (R-REF-7). Tests
never touch them; they run against a fake host. A structural test keeps
every other absolute path out of the package (but ``layout``'s, the
paths every host has, which this table takes from there). ``LAYOUT``,
at the end, is what the shared modules are given of Stewardship's own
(``layout.Layout``). Each later pull request adds the paths its flow
uses.
"""

import re
from pathlib import PurePosixPath

from parishkit.hosttools import layout

# The updater's log, which every message also reaches (HT-R-018's
# /var/log/parishkit/PRODUCT-update.log).
LOG_DIR = PurePosixPath("/var/log/parishkit")
UPDATE_LOG = LOG_DIR / "stewardship-update.log"
# And the installer's own (``installer``).
INSTALL_LOG = LOG_DIR / "stewardship-install.log"

# The state directory and the shared updater's own files in it
# (HT-R-018's /var/lib/parishkit-PRODUCT): state.json, the records of a
# change and of a hand-off, and the status file. The status file's own
# directory (FILES.status_dir) is mounted read-only into web, which reads
# it as the images' group (runtime_paths.APPLICATION_GID); the host half
# of the upgrade makes it too, with this owner, group and mode. The portal
# cannot import this package, so test_status_mount.py holds its copies of
# these to this table.
STATE_DIR = PurePosixPath("/var/lib/parishkit-stewardship")
FILES = layout.StateFiles(STATE_DIR)
STATUS_GID = 10001
# The account web runs as (runtime_paths.APPLICATION_UID), which may own the
# update policy's directory and file, as root may (P-9).
ACCOUNT_UID = 10001
# That directory, which web mounts writable (#3214): the host half of the
# upgrade and the installer give it to web's account. Its parent is root's alone,
# so that nobody else can put a link in its place or reach what web puts in it.
POLICY_DIR = PurePosixPath("/etc/parishkit-stewardship/policy")
# The upgrade's host half's own report of one run (HT-R-047), which it
# makes: on disk, since a power cut is when it matters most, and never in
# the working directory, which goes with the run.
PROGRESS = STATE_DIR / "change-progress"
# The same of a run of its last checks alone (#3664), beside the report of the
# change itself, which stays the proof of how far that got.
CHECKS_PROGRESS = STATE_DIR / "checks-progress"
# The same of going back by itself after a change that failed (P-7).
BACK_PROGRESS = STATE_DIR / "back-progress"
# What the notice of a failed update is given (``notice``, #3590): its
# facts, and the one-off's image and mount. They are written for each try
# and mean nothing after it, so they are in /run, where a full disk, which
# may be what failed the update, cannot keep a notice from going.
NOTICE_FACTS = PurePosixPath("/run/parishkit-stewardship-notice.json")
NOTICE_SERVICE = PurePosixPath("/run/parishkit-stewardship-notice-service.json")
# And its transcripts, as messages name them.
TRANSCRIPTS = "/var/log/stewardship-upgrade-*.log"
BACK_TRANSCRIPTS = "/var/log/stewardship-rollback-*.log"

# The deployment, intent and host-command locks (HT-R-018). They live on
# /run, a tmpfs a reboot empties, and are opened in place, never
# replaced, so none is in the table of files written atomically below.
DEPLOYMENT_LOCK = PurePosixPath("/run/parishkit-stewardship-install.lock")
INTENT_LOCK = PurePosixPath("/run/parishkit-stewardship-install.intent")
COMMAND_LOCK = PurePosixPath("/run/parishkit-stewardship-command.lock")

# Downloads (``download``, R-OTH-8): curl, and the system's certificate
# authorities alone (``layout``'s, every host's). Each download but
# cosign's is written into the updater's working directory in /run,
# which ``download`` holds to 16 MiB a file there.
CURL = layout.CURL
WORK_DIR = PurePosixPath("/run/parishkit-stewardship-update")
# The live database's schema fingerprint, and the Compose file that gives
# the one-off reading it its release's own image (``change``, #3591).
SCHEMA_LIVE = WORK_DIR / "live-schema.json"
SCHEMA_SERVICE = WORK_DIR / "schema-service.json"
# The pinned cosign the updater verifies a release with (HT-R-018's
# library directory): written atomically, its temporary file downloaded
# by curl into its own directory on disk, never into /run
# (``download.COSIGN_LIMIT``).
LIB_DIR = PurePosixPath("/usr/local/lib/parishkit-stewardship")
COSIGN = LIB_DIR / "cosign"
# cosign's HOME while it verifies: a directory of root's, 0700, under
# the working directory, so what cosign keeps there (sigstore's trust
# root) goes with it, and no file of the host's is read for it.
COSIGN_HOME = WORK_DIR / "home"

# The programs an update's host half runs that a host may lack, or have in
# a version that will not do (``needs``): the updater itself only asks
# them, in ``--check-host``.
DOCKER = PurePosixPath("/usr/bin/docker")
JQ = PurePosixPath("/usr/bin/jq")
FLOCK = PurePosixPath("/usr/bin/flock")
IPTABLES = PurePosixPath("/usr/sbin/iptables")
TIMEOUT = PurePosixPath("/usr/bin/timeout")
# GNU's, where ``timeout`` is another's (Ubuntu 26.04): used instead
# wherever it is there, as the host half's ``timeout_cmd`` is (#3671).
GNU_TIMEOUT = PurePosixPath("/usr/bin/gnutimeout")
SS = PurePosixPath("/usr/bin/ss")
IP = PurePosixPath("/usr/bin/ip")
# systemd's, asked whether Docker runs before Docker is asked anything.
SYSTEMCTL = PurePosixPath("/usr/bin/systemctl")

# What the installer corrects the owner of a directory with
# (``install_server``, #3214).
INSTALL = PurePosixPath("/usr/bin/install")

# What the installer's questions look the site's name up with
# (``install_questions``, #3655).
GETENT = PurePosixPath("/usr/bin/getent")

# What the installer's checks of the server read and ask (``install_host``,
# #3662). First, where a site is: its runtime root (P-13's, also the older
# command-line tools' directory) and the database's data in it, its
# deployment YAML where the operators' tools look for it, and the unit of
# the backup networks' INPUT drop.
RUNTIME_ROOT = PurePosixPath("/opt/parishkit")
DATABASE_DATA = RUNTIME_ROOT / "run/persistent/postgresql"
DEPLOYMENT_YAML = PurePosixPath("/etc/parishkit/stewardship-deployment.yaml")
INPUT_DROP = layout.UNIT_DIR / "stewardship-offline-input-drop.service"
# Where the site records its first Administrator (``bootstrap``'s marker).
BOOTSTRAPPED = RUNTIME_ROOT / "config/deployment/bootstrap.json"
# Where the static files are collected, in the root's cache, before they are
# put in place: the upgrade's host half's own name for it.
STATIC_NEXT = "static.next"
STATIC_NEXT_AT = f"/cache/{STATIC_NEXT}"
# The copy of a backup public key that the image's own check reads (#3674),
# and where it sees it.
KEY_GIVEN = WORK_DIR / "stewardship-backup.pub"
IMAGE_KEY = PurePosixPath("/key") / KEY_GIVEN.name
# Every crontab: the system's, its directory of them, and the users' own.
CRONTAB = PurePosixPath("/etc/crontab")
CRON_DIR = PurePosixPath("/etc/cron.d")
USER_CRONTABS = PurePosixPath("/var/spool/cron/crontabs")
# The installer's own file of the backups' cron lines (``install_cron``,
# #3677), and the log that they and the upgrade's own backups write to.
BACKUP_CRON = CRON_DIR / "parishkit-stewardship"
BACKUP_LOG = PurePosixPath("/var/log/stewardship-backup.log")
# When two of the lines start: no path, but the structural test takes its
# slash for one.
EVERY_FIVE_MINUTES = "*/5 * * * *"
# Docker's data, if not set up otherwise, and Docker installed as a snap.
DOCKER_DATA = PurePosixPath("/var/lib/docker")
SNAP_DOCKER = PurePosixPath("/snap/bin/docker")
# The C library's program that tells the memory, and systemd's that tells a
# container.
GETCONF = PurePosixPath("/usr/bin/getconf")
DETECT_VIRT = PurePosixPath("/usr/bin/systemd-detect-virt")

# What the installer's Docker step (``install_docker``, #3665) writes and
# reads: its own source of packages for apt, Docker's settings, and the
# server's groups.
DOCKER_SOURCE = layout.APT_SOURCES_DIR / "parishkit-docker.sources"
DOCKER_CONFIG = PurePosixPath("/etc/docker/daemon.json")
GROUPS = PurePosixPath("/etc/group")

# The host's own Python, which starts the updater as a lock holder.
PYTHON = PurePosixPath("/usr/bin/python3")
# What else the hooks run (``docker``): bash (the images' own scripts, and
# a call's input or output file) and find.
BASH = PurePosixPath("/usr/bin/bash")
FIND = PurePosixPath("/usr/bin/find")
# Where containerd keeps its data, if not set up otherwise.
CONTAINERD = "/var/lib/containerd"
# Where an image carries the host files (#3473) and, beside them, the
# updater's zipapp (#3582, HT-R-049), and where a one-off of it sees the
# deployment YAML. An updater takes the zipapp from wherever under
# IMAGE_SHARE the target's record names it (Proposed, #3582), so a later
# release may move it within.
IMAGE_SHARE = PurePosixPath("/usr/local/share/parishkit-stewardship")
IMAGE_FILES = IMAGE_SHARE / "host"
IMAGE_UPDATER = IMAGE_FILES / "parishkit-stewardship-update"
IMAGE_YAML = PurePosixPath("/run/operator.yaml")
IMAGE_TMP = "/tmp:rw,nosuid,nodev,noexec,mode=1777"
# The web and scheduler services' rendered settings, under the runtime
# root, and the scheduler's the same in its container, as are those of
# mail-dispatch, whose one-off tells of a failed update.
WEB_SETTINGS = "/config/services/web.yaml"
SCHEDULER_SETTINGS = "/config/services/scheduler.yaml"
MAIL_SETTINGS = "/config/services/mail-dispatch.yaml"
# And the migration service's, whose login reads the schema (#3591).
MIGRATION_SETTINGS = "/config/services/migration.yaml"
# The rendered Compose file that every cron line names, and the settings of
# the backup's service, both under the runtime root too.
COMPOSE = "/config/services/compose.json"
BACKUP_SETTINGS = "/config/services/backup-worker.yaml"
# The settings of the two services that a first start's commands run in, and
# the file of the Google sign-in client (``install_start``, #3679).
PROVISION_SETTINGS = "/config/services/database-provision.yaml"
BOOTSTRAP_SETTINGS = "/config/services/bootstrap.yaml"
GOOGLE_CLIENT = "/credentials/google_oauth/credential"
# The site's page that HT-R-027's check asks for (``before.Before.page``),
# as the host half asks for it: no file of the host.
SIGN_IN = "/admin/login"
# The public address an outside uptime service watches (#3764).
OUTSIDE_STATUS = "/status"
# The site's pages that the installer's closing words send a person to, and
# the addresses that its proxy keeps from visitors (``install_end``, #3680).
# ``/health/live`` answers 200 inside the server; ``/health/`` itself, no
# page, would answer 404 to anybody.
SETUP_PAGE = "/admin/setup"
HEALTH_PAGE = "/admin/system/health/"
OFFSITE_PAGE = "/admin/system/integrations/backup/"
INNER = ("/health/live", "/metrics")
# A plain absolute path, as a pattern: no "..", no space, and no comma,
# which would add an option to a mount.
PLAIN = r"(?:/(?!\.\.?(?![A-Za-z0-9._-]))[A-Za-z0-9._-]+)+"

# Every file the updater writes atomically (``durable``'s ``write`` and
# ``write_by``): a power cut mid-write can leave ``.NAME.TOKEN.tmp``
# beside one, which a later run is to remove by exactly those names
# (R-DUR-26; the sweep comes with a run cut short, slice 10 of #3216). A
# structural test holds every such write to a name in this table. The
# shared updater's own files are not here: they are ``FILES.written``,
# which that sweep is to add.
# The installer's credential files are not here either: ``install_setup``
# removes what is left of its own writes in their directories.
WRITTEN_ATOMICALLY = frozenset(
    {
        COSIGN,
        NOTICE_FACTS,
        NOTICE_SERVICE,
        SCHEMA_SERVICE,
        DEPLOYMENT_YAML,
        KEY_GIVEN,
        INPUT_DROP,
        BACKUP_CRON,
    }
)

# Stewardship's secrets, which every message its updater writes is
# scrubbed of (``layout.Layout.secrets``): ``secrets.token_urlsafe(32)``,
# 43 characters of the URL-safe base64 alphabet standing on their own,
# the shape of its database passwords (``runtime_provisioning``), its
# Family links and its sign-in, automation and other tokens. A test holds
# the code that makes and checks the passwords, and the local sign-in and
# automation tokens, to this shape. A message says "[secret removed]" in
# place of one: Stewardship has no setup codes. The start of a Google
# client ID can be 43 characters too (a project number of 10 digits, "-"
# and 32 more). It is no secret, and is left alone, but only as digits,
# "-", then lowercase letters and digits, right before Google's own ending.
# So can the names of the database's own objects be, 199 of them in 1.56.0,
# which a schema that differs is reported by (#3591): left alone are only
# "stewardship_" and a migration's four digits and "_", each with lowercase
# letters, digits and "_" to exactly that length. A random token has such a
# form less than once in 10^14.
TOKEN = re.compile(
    r"(?<![A-Za-z0-9_-])"
    r"(?![0-9]+-[a-z0-9]+\.apps\.googleusercontent\.com(?!\.?[\w-]))"
    r"(?!(?:stewardship_[a-z0-9_]{31}|[0-9]{4}_[a-z0-9_]{38})(?![A-Za-z0-9_-]))"
    r"[A-Za-z0-9_-]{43}(?![A-Za-z0-9_-])"
)
SECRETS = layout.Secrets(TOKEN, "[secret removed]")

# What the shared modules are given of Stewardship's own
# (``layout.Layout``): its name in messages, the update log and what
# messages call it, the three locks, where its downloads and its pinned
# cosign go, and its secrets.
LAYOUT = layout.Layout(
    product="Stewardship",
    log=UPDATE_LOG,
    log_label="update log",
    locks=layout.LockFiles(DEPLOYMENT_LOCK, INTENT_LOCK, COMMAND_LOCK),
    work_dir=WORK_DIR,
    lib_dir=LIB_DIR,
    cosign=COSIGN,
    secrets=SECRETS,
)


def oauth_callback(name):
    """The address on the site ``name`` that Google sends a browser back to
    after a sign-in: no host path, but this module holds every path."""
    return f"https://{name}/admin/oauth/callback"
