"""The host's layout: the paths every product's tools share, and one
product's own.

The modules of this package, which every product's host tools share
(``runtime``, ``build``, this one, ``output``, ``supervise``,
``syscalls``, ``durable``, ``records``, ``statefiles``, ``locks``,
``host``, ``flow``, ``hooks``, ``handoff``, ``engine``, ``entry``,
``updater``, ``selfupdate``, ``download``, ``cosign``, ``jsondata``,
``releases``, ``resolve``, ``workdir``, ``platforms``, ``policy``,
``timer``, ``distro``, ``questions``, ``install`` and ``install_steps``;
#3469, #3216, #3521, #3526, #3527, #3528, #3551, #3574, #3611, #3653, #3656,
#3659), import none of a product's modules: a test in
``tests/hosttools/test_imports.py`` fails one that does. What every
product's tools use alike is here; what is a product's own reaches them
as a ``Layout``, which each product defines (Sync's is ``paths.LAYOUT``)
and its tools pass in where one is needed. Like ``paths``, these are the
host's layout, not settings: no environment variable or option moves them
(R-REF-7).
"""

import re
from dataclasses import dataclass
from pathlib import PurePosixPath

# The root, where every walk to a directory starts (R-OTH-11).
ROOT = PurePosixPath("/")

# What every program the tools start reads as standard input, and its
# search path (each program is named by an absolute path all the same).
DEV_NULL = PurePosixPath("/dev/null")
PROGRAM_PATH = "/usr/sbin:/usr/bin:/sbin:/bin"
# Where a call's output goes: an unlinked temporary file (O_TMPFILE) in
# root's own tmpfs, so no other user can put anything in its way.
OUTPUT_DIR = PurePosixPath("/run")

# Downloads (``download``, R-OTH-8): curl, and the system's certificate
# authorities alone, the bundle the ca-certificates package keeps and a
# directory that cannot exist, so curl reads no default directory of its
# own: nothing, root included, makes a name under a device (ENOTDIR).
# The bundle's path is Debian's and Ubuntu's, the one distribution the
# tools run on today; the RHEL family's will come by the host's family
# when a product's tools first support it (the installer's work, slice
# 8; ``distro``, #3611, has none yet), not with a product.
CURL = PurePosixPath("/usr/bin/curl")
CA_BUNDLE = PurePosixPath("/etc/ssl/certs/ca-certificates.crt")
NO_CA_DIR = DEV_NULL / "nonexistent"

# What the platform checks read and ask (``platforms``, HT-R-001 to
# HT-R-004): os-release, the file first, else its fallback (os-release(5));
# the directory that is there only when systemd is PID 1 (sd_booted(3));
# SELinux's mode, whose file is there only when SELinux is enabled, and
# the configuration that turns it off; the programs asked, OpenSSH's
# client and server and systemd's timedatectl; and the SSH server's
# privilege separation directory, which its service makes when it
# starts, and without which ``sshd -T`` will not answer.
OS_RELEASE = PurePosixPath("/etc/os-release")
OS_RELEASE_FALLBACK = PurePosixPath("/usr/lib/os-release")
SYSTEMD_BOOTED = PurePosixPath("/run/systemd/system")
SELINUX_ENFORCE = PurePosixPath("/sys/fs/selinux/enforce")
SELINUX_CONFIG = PurePosixPath("/etc/selinux/config")
SSH = PurePosixPath("/usr/bin/ssh")
SSHD = PurePosixPath("/usr/sbin/sshd")
SSHD_RUN = PurePosixPath("/run/sshd")
TIMEDATECTL = PurePosixPath("/usr/bin/timedatectl")
# The distribution layer (``distro``, #3611): each family's package
# manager and the program that says what is installed; systemd's
# systemctl, asked whether a firewall's service runs; and the three
# firewalls P-20 names, by the program each is asked and changed
# through, with the file the nftables service loads in each family.
APT_GET = PurePosixPath("/usr/bin/apt-get")
DPKG_QUERY = PurePosixPath("/usr/bin/dpkg-query")
# Where apt reads its package sources: one file, and a directory of them.
APT_SOURCES = PurePosixPath("/etc/apt/sources.list")
APT_SOURCES_DIR = PurePosixPath("/etc/apt/sources.list.d")
DNF = PurePosixPath("/usr/bin/dnf")
RPM = PurePosixPath("/usr/bin/rpm")
SYSTEMCTL = PurePosixPath("/usr/bin/systemctl")
UFW = PurePosixPath("/usr/sbin/ufw")
FIREWALL_CMD = PurePosixPath("/usr/bin/firewall-cmd")
NFT = PurePosixPath("/usr/sbin/nft")
NFTABLES_DEBIAN = PurePosixPath("/etc/nftables.conf")
NFTABLES_RHEL = PurePosixPath("/etc/sysconfig/nftables.conf")
# Where each product's tools keep their state and their configuration
# (HT-R-018), by which another product's tools are found on a host (P-14).
STATE_ROOT = PurePosixPath("/var/lib")
CONFIG_ROOT = PurePosixPath("/etc")
# *Proposed (#3574):* where each product's update tool is installed
# (``parishkit-PRODUCT-update``, as Sync's host command is), which its
# timer's service runs.
TOOLS_DIR = PurePosixPath("/usr/local/sbin")
# Root's home, where a refusal has a person move a file aside (#3635).
ROOT_HOME = PurePosixPath("/root")
# Where an updater installs its two systemd units, and the program it asks
# about the one it runs in and reloads them with (HT-R-048, The units;
# #3584).
UNIT_DIR = PurePosixPath("/etc/systemd/system")
SYSTEMCTL = PurePosixPath("/usr/bin/systemctl")


def product_dirs(product):
    """The state and configuration directories of ``product``'s tools,
    as HT-R-018 names them (``/var/lib/parishkit-PRODUCT``,
    ``/etc/parishkit-PRODUCT``)."""
    return tuple(root / f"parishkit-{product}" for root in (STATE_ROOT, CONFIG_ROOT))


# The server-wide update lock (HT-R-018, P-14): every run that changes a
# product takes it first, before the product's own locks, so two
# products' tools never change one server at once.
SERVER_LOCK = PurePosixPath("/run/parishkit-server.lock")


@dataclass(frozen=True)
class StateFiles:
    """The shared updater's own files in a product's state directory
    (HT-R-018, ``/var/lib/parishkit-PRODUCT``), which ``statefiles``
    reads and writes: ``state.json`` (the running release, HT-R-033),
    the record of a change in progress (``changing``, HT-R-046), the
    hand-off record (``handoff``, HT-R-051) and the status file
    (``update-status.json``, HT-R-031); and the last good copy of the
    update policy (``update-policy.json``, P-9), which ``policy`` reads
    and writes; and the notice the product's hooks keep (``notice``,
    HT-R-026), whose fields are theirs; and the installer's saved answers
    (``answers.json``, HT-R-012), which ``questions`` reads and writes.
    Tier L points ``directory`` at a fake host's; every product's is its
    own. The status file alone is in a directory of its own under it
    (``status_dir``), which the product's portal mounts: the portal sees
    none of the others."""

    directory: PurePosixPath

    @property
    def state(self):
        """``state.json``: which release runs (HT-R-033)."""
        return self.directory / "state.json"

    @property
    def changing(self):
        """The record of a change in progress (HT-R-046)."""
        return self.directory / "changing"

    @property
    def handoff(self):
        """The hand-off record between two updaters (HT-R-051)."""
        return self.directory / "handoff"

    @property
    def status_dir(self):
        """The directory the product's portal mounts, read-only."""
        return self.directory / "status"

    @property
    def status(self):
        """The status file the product's portal reads (HT-R-031)."""
        return self.status_dir / "update-status.json"

    @property
    def policy(self):
        """The last good copy of the update policy (P-9)."""
        return self.directory / "update-policy.json"

    @property
    def notice(self):
        """What the product's hooks keep of a notice (HT-R-026,
        *Proposed, #3590*): told, or to be tried again."""
        return self.directory / "notice.json"

    @property
    def answers(self):
        """The installer's saved answers (HT-R-012, *Proposed, #3653*). It
        never says that the product is installed: ``state`` alone does."""
        return self.directory / "answers.json"

    @property
    def written(self):
        """Every file the shared tools write here, atomically: the names
        the updater's own sweep of an atomic write's leftovers will look
        for (R-DUR-26)."""
        ours = (self.state, self.changing, self.handoff, self.status, self.policy)
        return (*ours, self.notice, self.answers)


@dataclass(frozen=True)
class LockFiles:
    """Where a product's three locks are (``locks``): the deployment, intent
    and host-command locks. Tier P points them at a scratch directory."""

    deployment: object
    intent: object
    command: object


@dataclass(frozen=True)
class Secrets:
    """What a product's secrets look like, and what a message says in
    place of one (#3538). ``pattern`` is one compiled regular expression,
    each of whose matches must lie within one run of word characters
    (letters, digits, ``_`` and ``-``), which ``output.shown`` never cuts
    through (HT-R-030). ``removed`` is the product's own words for a
    secret taken out (Sync's "[setup code removed]"), which the pattern
    must not match."""

    pattern: re.Pattern
    removed: str


@dataclass(frozen=True)
class Layout:
    """One tool's product's own names and places on the host, as the
    shared modules need them; every field must be given.

    ``product`` is the product's name as messages say it ("Sync").
    ``log`` is the log the tool writes, which every message also reaches
    (``flow``, ``output``), and ``log_label`` what messages call it
    ("install log" for Sync's tools; an updater's would be its "update
    log"): ``log_name`` puts the two together. The log is a file in a
    directory of its own in ``/var/log`` (``/var/log/DIRECTORY/NAME``),
    the shape ``durable.Durable.open_log`` walks. A product whose tools
    write different logs gives each tool its own ``Layout``
    (``dataclasses.replace`` of one). ``locks`` are its lock files;
    ``work_dir`` the working directory in ``/run`` its downloads go to,
    and ``lib_dir`` the directory on disk that keeps its pinned
    ``cosign`` (``download``), the one program a call may run through a
    held descriptor (``held_programs``). ``secrets`` (``Secrets``) is
    what the product's secrets look like and the words that replace
    one: every message its tools write is scrubbed of them, wherever it
    goes (``output.Output``, #3538).
    """

    product: str
    log: PurePosixPath
    log_label: str
    locks: LockFiles
    work_dir: PurePosixPath
    lib_dir: PurePosixPath
    cosign: PurePosixPath
    secrets: Secrets

    @property
    def log_name(self):
        """The log as messages name it: its label and path ("install log
        /var/log/parishkit-sync/install.log" for Sync's tools)."""
        return f"{self.log_label} {self.log}"

    @property
    def held_programs(self):
        """The programs a call may run through a held descriptor
        (``Call.program_fd``), as ``supervise.Supervisor`` is given them:
        the pinned cosign alone (R-OTH-5)."""
        return (str(self.cosign),)
