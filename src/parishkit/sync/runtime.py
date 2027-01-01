"""Bootstrap configuration for the Sync portal: paths and network trust only.

Everything an administrator configures lives in SQLite (see the core spec's
Settings). What must be known *before* the database can be opened lives in a
small bootstrap YAML file instead:

* ``data_dir``: the data volume (default ``$PARISHKIT_ROOT/sync``);
* ``database``, ``secret_key_file``, ``maintenance_file``, ``static_root``:
  files (and the collected static directory) inside it by default;
* ``keyring_dir``: the credential master keys, outside the data volume
  (default ``$PARISHKIT_ROOT/credentials/sync-keys``; see
  ``parishkit.sync.secrets.keyring``);
* ``keyring_host_dir``: where that directory is on the host, for the
  command the escrow step shows (default: ``keyring_dir``, as when Sync
  runs directly on the host);
* ``allowed_hosts``: the portal's DNS name(s);
* ``trusted_proxies``: networks whose forwarded headers are trusted;
* ``bind``: gunicorn's listen address on the private container network.

The file is found from the ``parishkit-sync --config`` option, else the
``PARISHKIT_SYNC_CONFIG`` environment variable, else
``$PARISHKIT_ROOT/config/sync.yaml``. Only that last, default location may be
absent (every value then takes its default); a file named explicitly must
exist. Each path can also be overridden on the ``parishkit-sync`` command
line, which wins over the file. Relative paths in the file are resolved
against the file's own directory.

The command line resolves a ``Bootstrap`` and calls ``install()`` before
Django loads its settings; the settings module then reads ``current()``.
A process that was not started that way (for example a bare WSGI import)
loads the file on first use.
"""

import ipaddress
import os
import secrets
import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from parishkit.config import (
    ConfigError,
    load_yaml_config,
    reject_unknown_keys,
    resolve_path,
)
from parishkit.paths import runtime_root

CONFIG_ENV = "PARISHKIT_SYNC_CONFIG"
DEFAULT_BIND = "0.0.0.0:8000"

# The bootstrap keys that name files or directories. The command line can
# override exactly these.
PATH_KEYS = (
    "data_dir",
    "database",
    "secret_key_file",
    "maintenance_file",
    "static_root",
    "keyring_dir",
)
_KEYS = {*PATH_KEYS, "keyring_host_dir", "allowed_hosts", "trusted_proxies", "bind"}

Network = ipaddress.IPv4Network | ipaddress.IPv6Network


@dataclass(frozen=True)
class Bootstrap:
    """Validated bootstrap values for one Sync process."""

    data_dir: Path
    database: Path
    secret_key_file: Path
    maintenance_file: Path
    static_root: Path
    keyring_dir: Path
    # A path on the host, shown in the escrow command; never opened here.
    keyring_host_dir: str
    allowed_hosts: tuple[str, ...]
    trusted_proxies: tuple[Network, ...]
    bind: str


def default_config_path(environ: Mapping[str, str] | None = None) -> Path:
    """Return the bootstrap file location under ``PARISHKIT_ROOT``."""
    return runtime_root(environ) / "config" / "sync.yaml"


def _strings(value: Any, name: str) -> tuple[str, ...]:
    """Return a list of non-empty strings from the file, or raise."""
    if value is None:
        return ()
    if not isinstance(value, list) or not all(
        isinstance(item, str) and item.strip() for item in value
    ):
        raise ConfigError(f"{name} must be a list of non-empty strings")
    return tuple(item.strip() for item in value)


def _networks(value: Any) -> tuple[Network, ...]:
    """Parse ``trusted_proxies``; a malformed entry stops startup.

    Silently skipping an entry would trust less (or, with a typo in a
    prefix length, more) than the operator wrote, which is hard to notice.
    """
    try:
        return tuple(
            ipaddress.ip_network(item, strict=False)
            for item in _strings(value, "trusted_proxies")
        )
    except ValueError as exc:
        raise ConfigError(f"trusted_proxies has an invalid network: {exc}") from None


def load(
    config_file: str | Path | None = None,
    *,
    overrides: Mapping[str, str | Path | None] | None = None,
    environ: Mapping[str, str] | None = None,
    paths_only: bool = False,
) -> Bootstrap:
    """Read and validate the bootstrap file, then apply command-line overrides.

    ``config_file`` is the ``--config`` value, if any. ``overrides`` maps a
    key in ``PATH_KEYS`` to a command-line path; ``None`` values are ignored.

    ``paths_only`` reads the keys in ``PATH_KEYS`` and looks at no other,
    each of which then has its default: for what must work also when an
    update changed the file, to a newer release's say (``cli.OUTLASTS``).
    """
    env = os.environ if environ is None else environ
    explicit = config_file or env.get(CONFIG_ENV, "").strip() or None
    path = Path(explicit).expanduser() if explicit else default_config_path(env)
    data = load_yaml_config(path, required=bool(explicit), reject_duplicate_keys=True)
    if paths_only:
        data = {key: data[key] for key in PATH_KEYS if key in data}
    reject_unknown_keys(data, _KEYS, f"Sync bootstrap file {path}")

    base = path.parent
    paths: dict[str, Path] = {}
    for key in PATH_KEYS:
        if data.get(key) is not None:
            paths[key] = resolve_path(data[key], key, base_dir=base)
    for key, value in (overrides or {}).items():
        if key not in PATH_KEYS:
            raise ValueError(f"not a bootstrap path: {key}")
        if value is not None:
            paths[key] = resolve_path(value, key)

    # Files default to living inside the (possibly overridden) data directory.
    data_dir = paths.get("data_dir", runtime_root(env) / "sync")
    bind = data.get("bind", DEFAULT_BIND)
    if not isinstance(bind, str) or not bind.strip():
        raise ConfigError("bind must be a non-empty host:port string")
    # The master keys stay off the data volume unless the file says otherwise.
    # Absolute, so the default host path (the same directory) is absolute
    # even when --keyring-dir was given relative to the working directory.
    keyring_dir = paths.get(
        "keyring_dir", runtime_root(env) / "credentials" / "sync-keys"
    ).absolute()
    host_dir = data.get("keyring_host_dir", str(keyring_dir))
    if not isinstance(host_dir, str) or not host_dir.strip().startswith("/"):
        raise ConfigError("keyring_host_dir must be an absolute path on the host")
    return Bootstrap(
        data_dir=data_dir,
        database=paths.get("database", data_dir / "sync.sqlite3"),
        secret_key_file=paths.get("secret_key_file", data_dir / "secret_key"),
        maintenance_file=paths.get("maintenance_file", data_dir / "maintenance"),
        static_root=paths.get("static_root", data_dir / "static"),
        keyring_dir=keyring_dir,
        keyring_host_dir=host_dir.strip(),
        allowed_hosts=_strings(data.get("allowed_hosts"), "allowed_hosts"),
        trusted_proxies=_networks(data.get("trusted_proxies")),
        bind=bind.strip(),
    )


_current: Bootstrap | None = None


def install(bootstrap: Bootstrap) -> None:
    """Make ``bootstrap`` the process's configuration, before Django starts.

    gunicorn forks its worker from the process that called this, so the
    worker inherits it.
    """
    global _current
    _current = bootstrap


def current() -> Bootstrap:
    """Return the installed bootstrap, loading the default file if none is."""
    if _current is None:
        install(load())
    return _current


def secret_key(path: Path) -> str:
    """Read Django's signing key from ``path``, creating it (0600) on first start.

    The key signs sessions and OAuth state; it is not the credential master
    key, which the host keeps outside the data volume. A new key is written
    in full to a private temporary file and then hard-linked into place,
    which fails if the file already exists. Two processes starting at once
    therefore cannot each write a different key, and neither can read a
    half-written file: the loser reads the winner's complete key.
    """
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(f".{path.name}.{secrets.token_hex(8)}")
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            with os.fdopen(fd, "w", encoding="ascii") as handle:
                handle.write(secrets.token_urlsafe(50))
            os.link(temporary, path)
        except FileExistsError:
            pass
        finally:
            temporary.unlink(missing_ok=True)
    value = path.read_text(encoding="ascii").strip()
    if not value:
        raise ConfigError(f"The Sync secret key file is empty: {path}")
    return value


def initialize_database(path: Path) -> bool:
    """Create the SQLite database file at ``path`` if it does not exist yet.

    Returns whether it created the file. ``auto_vacuum=INCREMENTAL`` lets
    log retention shrink the file in small steps (see the logging spec's
    Retention), but SQLite honours it only before the file is first
    written, and setting it later takes the write lock. So it is set here,
    once, before WAL mode writes the header and before any table exists.
    Only ``parishkit-sync migrate`` calls this; every other connection opens
    the file ``mode=rw`` and fails if it is missing.
    """
    if path.exists():
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path)
    try:
        connection.execute("PRAGMA auto_vacuum=INCREMENTAL")
        connection.execute("PRAGMA journal_mode=WAL")
    finally:
        connection.close()
    return True
