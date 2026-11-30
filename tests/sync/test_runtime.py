"""Bootstrap file loading, defaults, overrides and the secret key."""

import ipaddress
import os
import stat

import pytest

from parishkit.config import ConfigError
from parishkit.sync import runtime


def test_defaults_follow_parishkit_root(tmp_path):
    """With no file, every path sits under $PARISHKIT_ROOT/sync."""
    boot = runtime.load(environ={"PARISHKIT_ROOT": str(tmp_path)})
    assert boot.data_dir == tmp_path / "sync"
    assert boot.database == tmp_path / "sync" / "sync.sqlite3"
    assert boot.secret_key_file == tmp_path / "sync" / "secret_key"
    assert boot.maintenance_file == tmp_path / "sync" / "maintenance"
    assert boot.static_root == tmp_path / "sync" / "static"
    assert boot.allowed_hosts == ()
    assert boot.trusted_proxies == ()
    assert boot.bind == runtime.DEFAULT_BIND


def test_fallback_root_is_opt_parishkit():
    """Without PARISHKIT_ROOT the CLAUDE.md fallback root applies."""
    assert runtime.default_config_path({}) == runtime.Path(
        "/opt/parishkit/config/sync.yaml"
    )
    assert runtime.load(environ={}).data_dir == runtime.Path("/opt/parishkit/sync")


def test_default_file_is_read(tmp_path):
    """The file under $PARISHKIT_ROOT/config is used when present."""
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "sync.yaml").write_text(
        "data_dir: data\n"
        "allowed_hosts: [sync.example.org]\n"
        "trusted_proxies: [10.89.0.0/24, 'fd00::/64']\n"
        "bind: 10.89.0.5:8000\n"
    )
    boot = runtime.load(environ={"PARISHKIT_ROOT": str(tmp_path)})
    # Relative paths resolve against the file's directory.
    assert boot.data_dir == tmp_path / "config" / "data"
    assert boot.database == tmp_path / "config" / "data" / "sync.sqlite3"
    assert boot.allowed_hosts == ("sync.example.org",)
    assert boot.trusted_proxies == (
        ipaddress.ip_network("10.89.0.0/24"),
        ipaddress.ip_network("fd00::/64"),
    )
    assert boot.bind == "10.89.0.5:8000"


def test_environment_names_the_file(tmp_path):
    """PARISHKIT_SYNC_CONFIG points at a file outside the root."""
    config = tmp_path / "elsewhere.yaml"
    config.write_text(f"database: {tmp_path / 'db.sqlite3'}\n")
    boot = runtime.load(environ={"PARISHKIT_SYNC_CONFIG": str(config)})
    assert boot.database == tmp_path / "db.sqlite3"


def test_option_wins_over_environment(tmp_path):
    """--config is used even when the environment names another file."""
    chosen = tmp_path / "chosen.yaml"
    chosen.write_text("bind: 127.0.0.1:1\n")
    boot = runtime.load(
        chosen, environ={"PARISHKIT_SYNC_CONFIG": str(tmp_path / "missing.yaml")}
    )
    assert boot.bind == "127.0.0.1:1"


@pytest.mark.parametrize("via_env", [False, True])
def test_named_file_must_exist(tmp_path, via_env):
    """A file named explicitly must exist; only the default may be absent."""
    missing = str(tmp_path / "missing.yaml")
    with pytest.raises(ConfigError):
        if via_env:
            runtime.load(environ={"PARISHKIT_SYNC_CONFIG": missing})
        else:
            runtime.load(missing, environ={})


def test_overrides_win_over_file(tmp_path):
    """Command-line paths replace the file's, and files follow the data dir."""
    config = tmp_path / "sync.yaml"
    config.write_text("data_dir: /from/file\ndatabase: /from/file/db\n")
    boot = runtime.load(
        config,
        overrides={
            "data_dir": tmp_path / "cli",
            "database": None,
            "maintenance_file": str(tmp_path / "flag"),
            "static_root": str(tmp_path / "assets"),
        },
        environ={},
    )
    assert boot.data_dir == tmp_path / "cli"
    assert boot.database == runtime.Path("/from/file/db")
    assert boot.secret_key_file == tmp_path / "cli" / "secret_key"
    assert boot.maintenance_file == tmp_path / "flag"
    assert boot.static_root == tmp_path / "assets"


def test_override_of_non_path_key_is_refused(tmp_path):
    """Only path keys can be overridden on the command line."""
    with pytest.raises(ValueError):
        runtime.load(overrides={"bind": "x"}, environ={"PARISHKIT_ROOT": "/r"})


@pytest.mark.parametrize(
    "text",
    [
        "unknown_key: 1\n",
        "allowed_hosts: sync.example.org\n",
        "allowed_hosts: ['']\n",
        "trusted_proxies: [not-a-network]\n",
        "trusted_proxies: [10.0.0.0/99]\n",
        "bind: ''\n",
        "data_dir: 5\n",
        "bind: a\nbind: b\n",
    ],
)
def test_invalid_files_stop_startup(tmp_path, text):
    """Typos and malformed values fail loudly instead of being skipped."""
    config = tmp_path / "sync.yaml"
    config.write_text(text)
    with pytest.raises(ConfigError):
        runtime.load(config, environ={})


def test_install_and_current(tmp_path, monkeypatch):
    """current() returns the installed bootstrap, else loads the default file."""
    monkeypatch.setattr(runtime, "_current", None)
    monkeypatch.setenv("PARISHKIT_ROOT", str(tmp_path))
    monkeypatch.delenv("PARISHKIT_SYNC_CONFIG", raising=False)
    assert runtime.current().data_dir == tmp_path / "sync"
    other = runtime.load(overrides={"data_dir": tmp_path / "x"})
    runtime.install(other)
    assert runtime.current() is other


def test_secret_key_is_created_once_and_private(tmp_path):
    """The key is created 0600 on first use, then read back unchanged."""
    path = tmp_path / "new" / "secret_key"
    first = runtime.secret_key(path)
    assert len(first) >= 50
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    assert runtime.secret_key(path) == first
    # No temporary files are left behind.
    assert os.listdir(path.parent) == ["secret_key"]


def test_secret_key_race_keeps_the_existing_key(tmp_path, monkeypatch):
    """If another process links its key first, that key is the one read."""
    path = tmp_path / "secret_key"
    real_link = os.link

    def racing_link(source, target):
        target.write_text("winner")
        real_link(source, target)

    monkeypatch.setattr(runtime.os, "link", racing_link)
    assert runtime.secret_key(path) == "winner"
    assert os.listdir(tmp_path) == ["secret_key"]


def test_empty_secret_key_is_refused(tmp_path):
    """An empty key file is an error, never an empty signing key."""
    path = tmp_path / "secret_key"
    path.write_text("\n")
    with pytest.raises(ConfigError):
        runtime.secret_key(path)
