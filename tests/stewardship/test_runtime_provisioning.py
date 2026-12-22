"""Fresh storage creation is resumable without adopting data or changing secrets."""

import hashlib
import json
from dataclasses import replace
from itertools import product

import pytest

from parishkit.config import ConfigError
from parishkit.stewardship import runtime_provisioning as provisioning
from parishkit.stewardship.accounts.key_files import read_private, write_private
from parishkit.stewardship.cli import main
from parishkit.stewardship.deployment import DeploymentProfile, load_deployment
from parishkit.stewardship.runtime_network import RuntimeNetwork
from parishkit.stewardship.runtime_paths import RuntimeLayout
from parishkit.stewardship.runtime_retarget import TOPOLOGIES
from parishkit.stewardship.startup_interlock import MARKER

from .test_local_profile import LOCAL_IMAGE, PRODUCTION_IMAGE, configuration_for

IMAGE = "parishkit-stewardship:development"


def configuration_at(root):
    """Minimal operator input contains no credentials and opens no database."""
    return load_deployment(environ={"PARISHKIT_ROOT": str(root)})


def test_fresh_provisioning_creates_narrow_files_but_no_provider_or_app_secrets(
    tmp_path,
):
    """Only SQL/Valkey passwords and metadata precede the separate bootstrap phase."""
    root = tmp_path / "runtime"
    configuration = configuration_at(root)
    result = provisioning.provision_runtime(configuration, image=IMAGE)
    assert result["runtime_storage_provisioned"] is True
    assert result["services_started"] is False
    layout = RuntimeLayout(configuration)
    assert read_private(layout.interlock) == MARKER
    assert len(read_private(layout.database_password("web"))) == 43
    assert read_private(layout.database_password("web")) != read_private(
        layout.database_password("operator")
    )
    assert not layout.credential("google_oauth").exists()
    assert not layout.credential("metrics").exists()
    assert not layout.credential("token_private").exists()
    compose = json.loads(read_private(layout.service_directory / "compose.json"))
    assert "web" in compose["services"]
    # compose-initial.json is the configured topology itself (#2228).
    assert read_private(layout.service_directory / "compose-initial.json") == (
        read_private(layout.service_directory / "compose.json")
    )
    assert not (layout.service_directory / "worker-initial.yaml").exists()
    for filename, worker_file in (
        ("compose-initial.json", "worker.yaml"),
        ("compose-slack.json", "worker-slack.yaml"),
    ):
        variant = json.loads(read_private(layout.service_directory / filename))
        assert variant["name"] == compose["name"]
        assert variant["services"].keys() == compose["services"].keys()
        assert variant["services"]["worker"]["command"][-1] == str(
            layout.service_directory / worker_file
        )
        assert (
            load_deployment(
                layout.service_directory / worker_file, environ={}
            ).service_role.value
            == "worker"
        )
    for path in root.rglob("*"):
        assert path.stat().st_mode & 0o777 == (0o700 if path.is_dir() else 0o600)
    with pytest.raises(ConfigError, match="already provisioned"):
        provisioning.provision_runtime(configuration, image=IMAGE)


PROFILE_IMAGES = {
    DeploymentProfile.PRODUCTION: PRODUCTION_IMAGE,
    DeploymentProfile.LOCAL: LOCAL_IMAGE,
}


@pytest.mark.parametrize(
    ("profile", "form"),
    [
        *product(DeploymentProfile, ("plain", "overrides", "source root")),
        # No other profile may run a checkout.
        (DeploymentProfile.DEVELOPMENT, "checkout"),
    ],
)
def test_the_compose_files_differ_only_in_the_workers_settings_file(
    tmp_path, profile, form
):
    """So a command, and a cron line above all, may name ``compose.json`` from
    the first day on, whatever the setup wizard and Slack add later (#3677)."""
    configuration, given = configuration_for(profile, tmp_path), {}
    if form == "overrides":
        secrets = tmp_path / "elsewhere"
        configuration = replace(
            configuration,
            secrets={
                name: secrets / name / "key"
                for name in ("slack", "parishsoft", "google_workspace", "backup_data")
            },
            postgres=replace(
                configuration.postgres,
                password_files={
                    "worker": secrets / "w",
                    "backup-worker": secrets / "b",
                },
            ),
            runtime_network=RuntimeNetwork(
                backend="10.211.0.0/24", proxy="10.212.0.0/24", offline="10.213.0.0/24"
            ),
        )
    elif form == "source root":
        given = {"bind_source_root": tmp_path / "daemon"}
    elif form == "checkout":
        given = {"checkout": tmp_path / "checkout"}
    image = PROFILE_IMAGES.get(profile, IMAGE)
    configuration, *_, documents, _, _ = provisioning.provisioning_plan(
        configuration, image=image, **given
    )
    services = RuntimeLayout(configuration).service_directory
    # LOCAL's fake clock is a file over these three, not a fourth.
    rendered = {path.name for path in documents if path.name.startswith("compose")}
    assert rendered - {"compose.faketime.json"} == set(TOPOLOGIES)
    configured, initial, slack = (documents[services / name] for name in TOPOLOGIES)
    assert initial == configured
    assert slack != configured
    assert slack.replace(b"/worker-slack.yaml", b"/worker.yaml") == configured
    # And the two settings files say the same.
    assert (
        documents[services / "worker-slack.yaml"]
        == (documents[services / "worker.yaml"])
    )
    if form == "overrides":
        assert str(secrets / "slack" / "key").encode() in configured


def test_interrupted_provisioning_keeps_passwords_and_requires_exact_intent(
    tmp_path, monkeypatch
):
    """A retry reuses complete password files and refuses unrelated metadata edits."""
    root = tmp_path / "runtime"
    configuration = configuration_at(root)
    original = provisioning._retain

    def interrupt(path, value):
        """Fail after password generation, before the first derived ACL document."""
        raise OSError("synthetic private path")

    monkeypatch.setattr(provisioning, "_retain", interrupt)
    with pytest.raises(OSError):
        provisioning.provision_runtime(configuration, image=IMAGE)
    layout = RuntimeLayout(configuration)
    before = read_private(layout.database_password("web"))
    with pytest.raises(ConfigError, match="different deployment inputs"):
        provisioning.provision_runtime(
            replace(configuration, public_origin="http://localhost:9999"), image=IMAGE
        )
    monkeypatch.setattr(provisioning, "_retain", original)
    assert provisioning.provision_runtime(configuration, image=IMAGE)[
        "runtime_storage_provisioned"
    ]
    assert read_private(layout.database_password("web")) == before


def test_independent_broker_credentials_survive_exact_resume_and_document_roundtrip(
    tmp_path, monkeypatch
):
    """The ACL contains hashes; web mounts none of the consumer passwords."""
    configuration = configuration_at(tmp_path / "runtime")
    selected = tmp_path / "broker-passwords"
    overrides = {name: selected / name for name in provisioning.VALKEY_SERVICES}
    configuration = replace(
        configuration, valkey=replace(configuration.valkey, password_files=overrides)
    )
    original = provisioning._retain

    def interrupt(path, value):
        """Stop after password allocation without publishing the server ACL."""
        raise OSError("synthetic interruption")

    with monkeypatch.context() as patch:
        patch.setattr(provisioning, "_retain", interrupt)
        with pytest.raises(OSError):
            provisioning.provision_runtime(configuration, image=IMAGE)
    before = {name: read_private(path) for name, path in overrides.items()}
    assert len(set(before.values())) == 4
    changed = replace(
        configuration,
        valkey=replace(
            configuration.valkey,
            password_files=overrides | {"worker": selected / "changed"},
        ),
    )
    with pytest.raises(ConfigError, match="different deployment inputs"):
        provisioning.provision_runtime(changed, image=IMAGE)
    assert provisioning._retain is original
    provisioning.provision_runtime(configuration, image=IMAGE)
    assert before == {name: read_private(path) for name, path in overrides.items()}
    layout = RuntimeLayout(configuration)
    acl = read_private(configuration.paths["credentials"] / "valkey" / "server.acl")
    assert acl.startswith(b"user default off\n")
    for name, password in before.items():
        assert password not in acl
        assert (
            f"user {name} on #" + hashlib.sha256(password).hexdigest()
        ).encode() in acl
    assert b"user mail-dispatch" in acl and b"user backup-worker" not in acl
    loaded = load_deployment(layout.service_directory / "web.yaml", environ={})
    assert loaded.valkey.password_files == overrides
    assert loaded.valkey.password_file == overrides["web"]
    compose = json.loads(read_private(layout.service_directory / "compose.json"))
    mounts = {item["source"] for item in compose["services"]["web"]["volumes"]}
    assert mounts & {str(path) for path in overrides.values()} == {
        str(overrides["web"])
    }
    assert RuntimeLayout(configuration).valkey_password("mail-dispatch").exists()


def test_atomic_writer_residue_does_not_strand_exact_provisioning_retry(
    tmp_path, monkeypatch
):
    """A killed writer's private temporary is preserved, never adopted as a password."""
    config = configuration_at(tmp_path / "runtime")
    layout = RuntimeLayout(config)

    def interrupted(path, value):
        raise OSError("simulated interruption")

    with monkeypatch.context() as patch:
        patch.setattr(provisioning, "_retain", interrupted)
        with pytest.raises(OSError):
            provisioning.provision_runtime(config, image=IMAGE)
    password = read_private(layout.database_password("web"))
    residue = layout.database_password("web").with_name(
        "." + layout.database_password("web").name + ".a1234567.tmp"
    )
    write_private(residue, b"partial-private-unpublished-bytes")
    assert provisioning.provision_runtime(config, image=IMAGE)[
        "runtime_storage_provisioned"
    ]
    assert read_private(layout.database_password("web")) == password
    assert read_private(residue) == b"partial-private-unpublished-bytes"


@pytest.mark.parametrize("spoil", [None, "mode", "symlink", "name"])
def test_a_stop_while_writing_the_completed_marker_can_be_finished(
    tmp_path, monkeypatch, spoil
):
    """A writer killed at its last file leaves only a private temporary file,
    and the next run finishes (#3672). Anything but that file is refused."""
    config = configuration_at(tmp_path / "runtime")
    completed = config.paths.root / provisioning.PROVISIONING_RECORD
    residue = completed.with_name(f".{completed.name}.a1234567.tmp")
    if spoil == "name":
        residue = completed.with_name(".another.json.a1234567.tmp")
    retain = provisioning._retain

    def killed(path, value):
        """Leave the last file's temporary behind, in place of the file."""
        if path != completed:
            return retain(path, value)
        if spoil == "symlink":
            residue.symlink_to(tmp_path / "elsewhere")
        else:
            write_private(residue, b"partial")
        if spoil == "mode":
            residue.chmod(0o640)
        raise OSError("simulated kill")

    with monkeypatch.context() as patch:
        patch.setattr(provisioning, "_retain", killed)
        with pytest.raises(OSError, match="simulated kill"):
            provisioning.provision_runtime(config, image=IMAGE)
    if spoil:
        with pytest.raises(ConfigError):
            provisioning.provision_runtime(config, image=IMAGE)
        assert not completed.exists()
    else:
        provisioning.provision_runtime(config, image=IMAGE)
        assert completed.is_file()
        assert read_private(residue) == b"partial"


def test_interrupted_provisioning_does_not_overwrite_changed_artifact(
    tmp_path, monkeypatch
):
    """A different existing metadata file is a mismatch, not an invitation to repair."""
    root = tmp_path / "runtime"
    configuration = configuration_at(root)
    original = provisioning._retain

    def interrupt(path, value):
        """Leave generated documents but no completion marker."""
        if path.name == ".stewardship-provisioned.json":
            raise OSError("interrupt")
        return original(path, value)

    monkeypatch.setattr(provisioning, "_retain", interrupt)
    with pytest.raises(OSError):
        provisioning.provision_runtime(configuration, image=IMAGE)
    target = RuntimeLayout(configuration).service_directory / "web.yaml"
    write_private(target, b"changed operator document")
    monkeypatch.setattr(provisioning, "_retain", original)
    with pytest.raises(ConfigError, match="differs"):
        provisioning.provision_runtime(configuration, image=IMAGE)
    assert read_private(target) == b"changed operator document"


@pytest.mark.parametrize("kind", ["populated", "public", "symlink", "file"])
def test_initial_provisioning_refuses_existing_unsafe_root(tmp_path, kind):
    """No chmod, chown, recursive deletion or adoption of an existing tree occurs."""
    root = tmp_path / "runtime"
    if kind == "file":
        root.write_bytes(b"preserve")
    elif kind == "symlink":
        root.symlink_to(tmp_path, target_is_directory=True)
    else:
        root.mkdir(mode=0o755 if kind == "public" else 0o700)
        if kind == "populated":
            (root / "preserve").write_bytes(b"preserve")
    with pytest.raises(ConfigError):
        provisioning.provision_runtime(configuration_at(root), image=IMAGE)
    assert not (root / ".stewardship-provisioning.json").exists()
    if kind == "populated":
        assert (root / "preserve").read_bytes() == b"preserve"


def test_external_overrides_are_created_only_when_empty_and_safe(tmp_path):
    """Explicit independent targets need not live below the default runtime root."""
    root = tmp_path / "runtime"
    configuration = configuration_at(root)
    selected = tmp_path / "external-passwords"
    configuration = replace(
        configuration,
        postgres=replace(
            configuration.postgres, password_files={"web": selected / "web"}
        ),
    )
    assert provisioning.provision_runtime(configuration, image=IMAGE)[
        "runtime_storage_provisioned"
    ]
    assert len(read_private(selected / "web")) == 43


def test_populated_external_override_refuses_before_creating_root(tmp_path):
    """The preflight inspects all destinations before claiming the fresh root."""
    selected = tmp_path / "external-passwords"
    selected.mkdir(mode=0o700)
    write_private(selected / "preserve", b"existing-user-data")
    root = tmp_path / "runtime"
    configuration = configuration_at(root)
    configuration = replace(
        configuration,
        postgres=replace(
            configuration.postgres, password_files={"web": selected / "web"}
        ),
    )
    with pytest.raises(ConfigError, match="must be empty"):
        provisioning.provision_runtime(configuration, image=IMAGE)
    assert not root.exists()
    assert read_private(selected / "preserve") == b"existing-user-data"


def test_provisioning_cli_never_echoes_private_error_or_input(capsys):
    """No default target, traceback or raw configuration error reaches the console."""
    assert main(["provision-runtime", "--config", "private-input"]) == 2
    captured = capsys.readouterr()
    assert "private-input" not in captured.out + captured.err
    assert "owner-only targets" in captured.err


@pytest.mark.parametrize("prefix_length", [0, 17])
def test_initial_intent_partial_write_resumes_only_without_side_effects(
    tmp_path, monkeypatch, prefix_length
):
    """An empty or partially written first marker does not strand a fresh root."""
    configuration = configuration_at(tmp_path / "runtime")
    original = provisioning._write_intent

    def interrupt(descriptor, intent):
        """Model a process exit before the initial intent fsync."""
        provisioning.os.write(descriptor, intent[:prefix_length])
        raise OSError("interrupted")

    monkeypatch.setattr(provisioning, "_write_intent", interrupt)
    with pytest.raises(OSError):
        provisioning.provision_runtime(configuration, image=IMAGE)
    monkeypatch.setattr(provisioning, "_write_intent", original)
    assert provisioning.provision_runtime(configuration, image=IMAGE)[
        "runtime_storage_provisioned"
    ]


@pytest.mark.parametrize("destination", ["root", "postgresql", "metrics"])
def test_interrupted_retry_refuses_unplanned_storage(
    tmp_path, monkeypatch, destination
):
    """A matching intent does not authorize adoption of data added after a crash."""
    configuration = configuration_at(tmp_path / "runtime")
    original = provisioning._retain

    def interrupt(path, value):
        """Stop after creating directories/passwords but before completion."""
        raise OSError("interrupted")

    monkeypatch.setattr(provisioning, "_retain", interrupt)
    with pytest.raises(OSError):
        provisioning.provision_runtime(configuration, image=IMAGE)
    directory = (
        configuration.paths.root
        if destination == "root"
        else RuntimeLayout(configuration).credential_directory("metrics")
        if destination == "metrics"
        else configuration.paths["postgresql"]
    )
    write_private(directory / "preserve", b"unrelated data")
    monkeypatch.setattr(provisioning, "_retain", original)
    with pytest.raises(ConfigError):
        provisioning.provision_runtime(configuration, image=IMAGE)
    assert read_private(directory / "preserve") == b"unrelated data"
    assert not (configuration.paths.root / ".stewardship-provisioned.json").exists()
