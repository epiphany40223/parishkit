"""Kernel mount evidence, not role strings, admits isolated online services."""

import os
import re
from dataclasses import dataclass, field
from pathlib import Path

from parishkit.config import ConfigError

from .deployment import DeploymentConfiguration, DeploymentProfile, ServiceRole
from .local.clock import CLOCK_MOUNT_TARGET
from .update_policy import DIRECTORY as UPDATE_POLICY_DIRECTORY
from .update_status import DIRECTORY as UPDATE_STATUS_DIRECTORY

ALLOWED_SECRETS = {
    ServiceRole.WEB: frozenset(
        {
            "django_signing",
            "general_encryption",
            "family_code_mac",
            "token_public",
            "google_oauth",
            "metrics",
        }
    ),
    ServiceRole.WORKER: frozenset(
        {"general_encryption", "family_code_mac", "token_public", "parishsoft", "slack"}
    ),
    ServiceRole.SCHEDULER: frozenset({"token_public"}),
    ServiceRole.CONFIG_INSTALLER: frozenset(),
    ServiceRole.BACKUP_WORKER: frozenset({"backup_target", "backup_data"}),
    ServiceRole.MAIL_DISPATCH: frozenset(
        {"token_private", "token_public", "google_workspace"}
    ),
    ServiceRole.TOKEN_KEY_ROTATION: frozenset({"token_private", "token_public"}),
    ServiceRole.MIGRATION: frozenset(),
}


# Integration credentials an Administrator may replace from the web. Their
# consumers mount the target's whole read-only directory, not the single file,
# so a running process reads the installer's renamed replacement on its next
# task and can acknowledge it without the container being recreated.
ROTATING_TARGETS = frozenset({"parishsoft", "google_workspace", "slack"})
# Credentials a consumer mounts before they are installed; Slack is optional
# and may be added after setup.
OPTIONAL_SECRETS = frozenset({"slack"})
# Credentials setup installs into the consumers' already-mounted directories
# (#2228, operations "Setup credential pickup"). Unlike OPTIONAL_SECRETS, a
# consumer may start without one only on the bootstrap evidence
# (runtime_background.bootstrap_evidence), and the process records that it
# did (consumer_runtime "deferred" receipts); everywhere else it is required.
SETUP_DEFERRED_SECRETS = frozenset({"parishsoft", "google_workspace"})


def rotating_directories(configuration):
    """Map each rotatable consumer credential to its own read-only directory.

    Only the default ``credentials/<target>/credential`` layout qualifies: an
    individually overridden path could sit in a directory holding unrelated
    files, so it keeps its single-file mount and manual recreation.
    """
    if configuration.service_role not in {
        ServiceRole.WORKER,
        ServiceRole.MAIL_DISPATCH,
        ServiceRole.BACKUP_UPLOADER,
    }:
        return {}
    root = configuration.paths["credentials"]
    return {
        name: path.parent
        for name, path in configuration.secrets.items()
        if name in ROTATING_TARGETS and path == root / name / "credential"
    }


@dataclass(frozen=True)
class Mount:
    """Expose mount destination/access, never host source paths in diagnostics."""

    target: Path
    read_only: bool
    filesystem: str = ""
    root: str = field(default="", repr=False, compare=False)
    source: str = field(default="", repr=False, compare=False)
    # The mounted filesystem's device (mountinfo's major:minor) and whether
    # the filesystem itself, not just this mount of it, is read-only. A bind
    # keeps its origin's filesystem type and source, so these are what tell a
    # runtime's kernel mask from a bind of some other tmpfs or proc (#2503).
    device: str = field(default="", repr=False, compare=False)
    super_read_only: bool = field(default=False, repr=False, compare=False)


def parse_mounts(value):
    """Parse bounded Linux mountinfo and its documented destination escapes."""
    if type(value) is not str or len(value) > 1024 * 1024:
        raise ConfigError("Service mount inventory is unavailable.")
    result = []
    for line in value.splitlines():
        columns = line.split()
        if len(columns) < 10 or "-" not in columns[6:]:
            raise ConfigError("Service mount inventory is invalid.")
        target = re.sub(
            r"\\(040|011|012|134)", lambda match: chr(int(match[1], 8)), columns[4]
        )
        flags = set(columns[5].split(","))
        # The optional fields end at the first lone "-" after the six fixed
        # columns; a "-" earlier would be a root or target, never the end.
        separator = columns.index("-", 6)
        if (
            not target.startswith("/")
            or ("ro" in flags) == ("rw" in flags)
            or separator + 3 >= len(columns)
        ):
            raise ConfigError("Service mount inventory is invalid.")
        result.append(
            Mount(
                Path(target),
                "ro" in flags,
                columns[separator + 1],
                columns[3],
                columns[separator + 2],
                columns[2],
                "ro" in columns[separator + 3].split(","),
            )
        )
    if not result or len(result) > 4096:
        raise ConfigError("Service mount inventory is unavailable.")
    return tuple(result)


def kernel_mounts():
    """Linux-only production isolation includes Docker on macOS/Windows hosts."""
    try:
        with Path("/proc/self/mountinfo").open() as stream:
            return parse_mounts(stream.read(1024 * 1024 + 1))
    except OSError:
        raise ConfigError("Kernel service-mount evidence is unavailable.") from None


def validate_mounts(configuration, mounts):
    """Pure policy checker; operational callers must use kernel evidence below."""
    if not isinstance(configuration, DeploymentConfiguration):
        raise ConfigError("A validated deployment configuration is required.")
    role = configuration.service_role
    installer = role is ServiceRole.CREDENTIAL_INSTALLER
    if role not in ALLOWED_SECRETS and not installer:
        raise ConfigError("This profile needs its separate offline mount policy.")
    allowed = (
        {configuration.credential_target, "handoff_private"}
        if installer
        else ALLOWED_SECRETS[role]
    )
    if configuration.secrets.keys() - allowed:
        raise ConfigError("Service configuration contains forbidden secret paths.")
    required = {
        # Bootstrap setup uses an ephemeral Workspace relay before installation.
        # Runtime DB/coherence admission requires the working file thereafter.
        ServiceRole.MAIL_DISPATCH: {"token_private", "token_public"},
        ServiceRole.TOKEN_KEY_ROTATION: {"token_private", "token_public"},
        ServiceRole.BACKUP_WORKER: {"backup_target", "backup_data"},
    }.get(
        role,
        {"handoff_private", configuration.credential_target} if installer else set(),
    )
    if required - configuration.secrets.keys():
        raise ConfigError("Service credential mounts are incomplete.")
    mount_map = {mount.target: mount for mount in mounts}
    if len(mount_map) != len(mounts):
        raise ConfigError("Overmounted service paths are not admitted.")
    credential_root = configuration.paths["credentials"]
    authority = configuration.paths["authority"]
    target_directory = (
        configuration.secrets[configuration.credential_target].parent
        if installer
        else credential_root / str(configuration.credential_target)
    )
    if installer:
        from .runtime_paths import RuntimeLayout

        # Overrides change the narrow target, never the installer's breadth.
        RuntimeLayout(configuration).validate()
    files = set(configuration.secrets.values())
    connection_paths = [
        path
        for path in (
            configuration.postgres.password_file,
            configuration.valkey.password_file,
            configuration.postgres.download_password_file,
        )
        if path is not None
    ]
    if (
        configuration.postgres.download_password_file is not None
        and role is not ServiceRole.WEB
    ):
        raise ConfigError(
            "Only web receives its isolated download database credential."
        )
    files.update(connection_paths)
    if len(files) != len(configuration.secrets) + len(connection_paths):
        raise ConfigError("Independent service credentials cannot alias one file.")
    rotating = set(rotating_directories(configuration).values())
    for path in files:
        if (
            installer
            and path.parent == target_directory
            and path == configuration.secrets.get(configuration.credential_target)
        ):
            continue
        if (
            path.parent in rotating
            and path.parent in mount_map
            and mount_map[path.parent].read_only
        ):
            continue
        if path not in mount_map or not mount_map[path].read_only:
            raise ConfigError(
                "Consumers require individual read-only credential mounts."
            )
    if installer and (
        target_directory not in mount_map or mount_map[target_directory].read_only
    ):
        raise ConfigError("Installer requires exactly its target directory writable.")
    if authority not in mount_map or mount_map[authority].read_only != (
        role is not ServiceRole.CONFIG_INSTALLER
    ):
        raise ConfigError("Configuration authority mount has incorrect access.")
    for mount in mounts:
        _check_extra(
            configuration, mount, files, authority, target_directory, installer, mounts
        )
    return role


def _check_extra(
    configuration, mount, files, authority, target_directory, installer, mounts
):
    """Unexpected mounts outside the configured credential root are forbidden too."""
    path, role = mount.target, configuration.service_role
    from .runtime_paths import RuntimeLayout

    if path == RuntimeLayout(configuration).interlock and mount.read_only:
        return
    if path == configuration.configuration_file and mount.read_only:
        return
    credential_root = configuration.paths["credentials"]
    if path == Path("/"):
        if not mount.read_only:
            raise ConfigError("Online application root filesystem must be read-only.")
        return
    if path in files or path == authority or (installer and path == target_directory):
        return
    if path in rotating_directories(configuration).values():
        if not mount.read_only:
            raise ConfigError("Consumer credential directories must be read-only.")
        return
    if (
        path == credential_root
        or path in credential_root.parents
        or credential_root in path.parents
        or path in authority.parents
        or authority in path.parents
        or path.name in {"docker.sock", "containerd.sock"}
    ):
        raise ConfigError("Service has a broad or unrelated privileged mount.")
    if path in {Path("/etc/hosts"), Path("/etc/hostname"), Path("/etc/resolv.conf")}:
        return
    if _kernel_pseudo_mount(mount, mounts):
        return
    if (
        configuration.profile is DeploymentProfile.DEVELOPMENT
        and path == Path("/app/src")
        and mount.read_only
    ):
        return
    if path == configuration.paths["config"] / "deployment.yaml" and mount.read_only:
        return
    if (
        configuration.profile.behind_proxy
        and role in {ServiceRole.WEB, ServiceRole.WORKER}
        and path == UPDATE_STATUS_DIRECTORY
        and mount.read_only
    ):
        # What the server's updater last did, for Admin Home and the worker's
        # alerts (#3553), mounted behind the site's proxy alone
        # (runtime_topology._update_status).
        return
    if (
        configuration.profile.behind_proxy
        and role is ServiceRole.WEB
        and path == UPDATE_POLICY_DIRECTORY
        and not mount.read_only
    ):
        # Where the portal's settings say when the server may update itself
        # (#3214, runtime_topology._update_policy): web's alone, and
        # writable, or no setting could be saved.
        return
    if (
        configuration.profile is DeploymentProfile.LOCAL
        and path == CLOCK_MOUNT_TARGET
        and mount.read_only
    ):
        # The fake-clock override's one mount (#476): the shared offset file,
        # read-only, admitted for LOCAL alone. A writable clock, or the mount
        # under any other profile, falls through to the refusal below.
        return
    data_paths = {
        ServiceRole.WEB: {"media", "reports"},
        ServiceRole.WORKER: {"media", "reports", "cache", "logs"},
        ServiceRole.BACKUP_WORKER: {"media"},
    }.get(role, set())
    if path in {configuration.paths[name] for name in data_paths}:
        if role is ServiceRole.BACKUP_WORKER and not mount.read_only:
            raise ConfigError("Backup service data mounts must be read-only.")
        return
    raise ConfigError("Service contains an unrecognized mount.")


def _empty_directory(path):
    """Whether path is a directory with no entries right now (False if it
    cannot be read). Paired with a read-only filesystem, empty now means
    empty for good: nothing can be added to it."""
    try:
        with os.scandir(path) as entries:
            return next(entries, None) is None
    except OSError:
        return False


def _kernel_pseudo_mount(mount, mounts, is_empty=_empty_directory):
    """Admit container infrastructure, never broad /proc or /dev binds.

    Exact paths for the runtime's own mounts; the runtime's kernel masks by
    shape (``_kernel_mask``), checked against ``mounts``, the whole inventory
    the mount came from.

    Kernel evidence detects accidental excess mounts, not a malicious host root
    capable of replacing both this program and its mountinfo view. Sources/roots
    inform policy but never appear in rejection messages or Mount repr output.
    """
    path = str(mount.target)
    if path in {"/sbin/docker-init", "/usr/sbin/docker-init"}:
        # Compose init:true adds this one readonly executable bind. Its source
        # is a stock Docker init path, not an arbitrary host file or directory.
        return mount.read_only and mount.root in {
            "/usr/libexec/docker/docker-init",
            "/usr/libexec/docker-init",
            "/usr/bin/docker-init",
            "/usr/local/bin/docker-init",
        }
    ordinary = {
        "/proc": "proc",
        "/dev": "tmpfs",
        "/dev/pts": "devpts",
        "/sys": "sysfs",
        "/sys/fs/cgroup": "cgroup2",
        "/dev/mqueue": "mqueue",
        "/dev/shm": "tmpfs",
        "/tmp": "tmpfs",
    }
    if path in ordinary:
        return (
            mount.filesystem == ordinary[path]
            and mount.root == "/"
            and mount.source
            in (
                {"tmpfs", "shm"}
                if path == "/dev/shm"
                else {"cgroup", "cgroup2"}
                if path == "/sys/fs/cgroup"
                else {mount.filesystem}
            )
        )
    return _kernel_mask(mount, path, mounts, is_empty)


def _kernel_mask(mount, path, mounts, is_empty):
    """Admit the container runtime's masks under /proc and /sys by shape.

    Docker hides or freezes kernel paths in every container, and which paths
    it touches depends on the host: /proc/asound exists only with a sound
    driver, the thermal_throttle directories only with CPU thermal support,
    and each Docker release changes the lists (#2503). Listing paths would
    break installs on hardware nobody predicted, so a mask is recognized by
    its shape, strictly below /proc or /sys:

    - a masked directory: a tmpfs whose filesystem (not just this mount)
      is read-only and which is empty when checked, source tmpfs, root
      ``/``; a filled tmpfs can be switched to read-only afterwards, so the
      read-only flag alone does not prove it empty, but read-only and empty
      now means nothing can ever appear in it (``is_empty`` checks the live
      directory; tests substitute it);
    - a masked file: the container's own /dev/null bound over the file, on
      the same device as the inventory's /dev tmpfs, root ``/null``; writes
      to it are discarded, so its read-write flag does not matter;
    - a read-only proc path: a read-only bind of the container's own proc
      (the same device as the inventory's /proc) whose root is the path
      below /proc.

    Each can only hide or freeze kernel information. A bind of some other
    tmpfs or proc keeps the same type and source, so the device and the
    filesystem's own read-only flag are what refuse a read-only bind of a
    host tmpfs such as /run (whose filesystem is writable and holds the
    Docker socket), a ``null`` file from another tmpfs, or another proc.
    Anything else there (writable, a host bind, another filesystem or shape)
    is refused. Hiding /proc/self/mountinfo itself fails closed: admission
    then reads no mounts and refuses.
    """
    if not any(Path(tree) in mount.target.parents for tree in ("/proc", "/sys")):
        return False
    anchors = {other.target: other for other in mounts}
    dev, proc = anchors.get(Path("/dev")), anchors.get(Path("/proc"))
    if mount.filesystem == "tmpfs" and mount.source == "tmpfs":
        if mount.root == "/":
            return mount.read_only and mount.super_read_only and is_empty(mount.target)
        return (
            mount.root == "/null"
            and dev is not None
            and dev.filesystem == "tmpfs"
            and bool(mount.device)
            and mount.device == dev.device
        )
    if mount.filesystem == "proc" and mount.source == "proc":
        return (
            path.startswith("/proc/")
            and mount.root == path.removeprefix("/proc")
            and mount.read_only
            and proc is not None
            and proc.filesystem == "proc"
            and bool(mount.device)
            and mount.device == proc.device
        )
    return False


def _refuse_root():
    """Refuse a process that runs as root, before any mount is read."""
    if os.geteuid() == 0:
        raise ConfigError("Online application services cannot run as root.")


def admit_online_service(configuration):
    """Entry-point admission cannot substitute supplied data for kernel evidence."""
    _refuse_root()
    return _admit(configuration, kernel_mounts())


def admit_update_notice(configuration):
    """Admit the one-off that tells of a failed update (#3590, update_notice).

    It runs in mail-dispatch's own service, so with that service's mounts, and
    may have one more: the Slack credential's directory, read-only, which its
    caller adds where Slack is set up. The service itself never has it
    (``ALLOWED_SECRETS``). Returns the credential's path there, else None.
    """
    from .runtime_paths import RuntimeLayout

    _refuse_root()
    path = RuntimeLayout(configuration).credential("slack")
    mounts = kernel_mounts()
    others = tuple(
        mount
        for mount in mounts
        if not (mount.target == path.parent and mount.read_only)
    )
    if _admit(configuration, others) is not ServiceRole.MAIL_DISPATCH:
        raise ConfigError("This command runs in the mail-dispatch service alone.")
    return path if len(others) < len(mounts) else None


def _admit(configuration, mounts):
    """Admit this process as its online service with ``mounts``; its role."""
    role = validate_mounts(configuration, mounts)
    if role is ServiceRole.CREDENTIAL_INSTALLER:
        from .runtime_paths import admit_credential_directory

        admit_credential_directory(
            configuration.secrets[configuration.credential_target]
        )
    return role
