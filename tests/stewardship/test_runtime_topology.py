"""The resolved runtime never turns broad host trees into container authority."""

import json
import re
from dataclasses import replace
from ipaddress import ip_network
from pathlib import Path

import pytest

from parishkit.config import ConfigError
from parishkit.stewardship import update_policy, update_status
from parishkit.stewardship.deployment import (
    SECRET_NAMES,
    DeploymentProfile,
    load_deployment,
)
from parishkit.stewardship.disk_space import STORES, elsewhere
from parishkit.stewardship.runtime_ingress import (
    ARCHIVE_REVIEW_LIMIT,
    HOSTED_FILE_UPLOAD_LIMIT,
    LONGEST_READ_SECONDS,
    MAINTENANCE_PAGE,
    ORDINARY_BODY_LIMIT,
    REQUEST_BUFFER,
    SETUP_FILE_READ_RATE,
    SETUP_FILE_UPLOAD_LIMIT,
    TOO_LARGE_PAGE,
    render_caddy,
)
from parishkit.stewardship.runtime_network import OFFLINE_PROFILES, RuntimeNetwork
from parishkit.stewardship.runtime_paths import RuntimeLayout
from parishkit.stewardship.runtime_topology import (
    CADDY_IMAGE,
    POSTGRES_LOCKS_PER_TRANSACTION,
    render_runtime,
)
from parishkit.stewardship.service_boundaries import ROTATING_TARGETS
from parishkit.stewardship.web import design_tokens as tokens

IMAGE = "ghcr.io/example/parishkit/stewardship@sha256:" + "a" * 64


def configuration_at(path, *, production=False):
    """Use no real secrets or host provisioning for pure rendering tests."""
    configuration = load_deployment(environ={"PARISHKIT_ROOT": str(path)})
    return replace(
        configuration,
        profile=(
            DeploymentProfile.PRODUCTION
            if production
            else DeploymentProfile.DEVELOPMENT
        ),
        public_origin="https://parish.example"
        if production
        else "http://localhost:8010",
        trusted_proxy_hops=int(production),
        valkey=replace(configuration.valkey, password_file=path / "broker-password"),
    )


@pytest.mark.parametrize("production", [False, True])
def test_operational_fixture_does_not_mount_host_temporary_paths(tmp_path, production):
    """Linux host staging cannot make writable /tmp an ancestor of credentials."""
    from .test_operational_compose import seed_runtime

    staging = tmp_path / "host-temporary-seed"
    configuration, compose = seed_runtime(staging, production=production)
    container_root = configuration.paths.root
    assert container_root == Path("/opt/parishkit-integration")
    for service in compose["services"].values():
        for mount in service["volumes"]:
            source, target = Path(mount["source"]), Path(mount["target"])
            assert not target.is_relative_to(staging)
            if source.is_relative_to(container_root):
                seed = staging / source.relative_to(container_root)
                # Bootstrap generates purpose keys later; their private parent
                # already exists, but the seed must not fabricate their values.
                assert seed.exists() or seed.parent.exists()
    layout = RuntimeLayout(configuration)
    for name in ("web", "config-installer", "bootstrap"):
        document = staging / (layout.service_directory / f"{name}.yaml").relative_to(
            container_root
        )
        loaded = load_deployment(document, environ={})
        assert loaded.paths.root == container_root
        assert str(staging) not in document.read_text()


def test_operational_fixture_takes_a_lane_s_own_networks(tmp_path, monkeypatch):
    """A CI lane's own subnets replace the defaults, so lanes never overlap.

    Docker refuses overlapping subnets, and CI runs two scenarios at once on
    one daemon (#2845). Unset, the fixture keeps the Production defaults.
    """
    from .test_operational_compose import NETWORKS_VARIABLE, seed_runtime

    monkeypatch.delenv(NETWORKS_VARIABLE, raising=False)
    configuration, _ = seed_runtime(tmp_path / "default")
    assert configuration.runtime_network == RuntimeNetwork()
    monkeypatch.setenv(NETWORKS_VARIABLE, "10.211.0.0/24 10.212.0.0/24 10.213.0.0/24")
    configuration, compose = seed_runtime(tmp_path / "lane", production=True)
    assert configuration.runtime_network == RuntimeNetwork(
        backend="10.211.0.0/24", proxy="10.212.0.0/24", offline="10.213.0.0/24"
    )
    subnets = {
        config["subnet"]
        for network in compose["networks"].values()
        for config in network.get("ipam", {}).get("config", [])
    }
    assert {"10.211.0.0/24", "10.212.0.0/24"} <= subnets
    # Every fixed subnet, the one-shot /28s included, is the lane's own.
    own = [ip_network(f"10.{second}.0.0/24") for second in (211, 212, 213)]
    assert all(
        any(ip_network(subnet).subnet_of(block) for block in own) for subnet in subnets
    )


@pytest.mark.parametrize("production", [False, True])
def test_rendered_foundation_enforces_individual_mounts_and_profiles(
    tmp_path, production
):
    """Every active process is unprivileged; offline authority is explicit-only."""
    configuration = configuration_at(tmp_path, production=production)
    compose, documents = render_runtime(
        configuration,
        image=IMAGE if production else "parishkit-stewardship:development",
    )
    services, layout = compose["services"], RuntimeLayout(configuration)
    for name, service in services.items():
        assert service["user"] == "10001:10001"
        assert service["read_only"] is True
        assert service["init"] is True
        assert service["cap_drop"] == ["ALL"]
        assert service.get("cap_add", []) == (
            ["NET_BIND_SERVICE"] if name == "caddy" else []
        )
        assert service["security_opt"] == ["no-new-privileges:true"]
        for mount in service["volumes"]:
            # Only the updater's two directories (#3553 and #3214, below) may
            # be made by Docker; any other source is the operator's to provide.
            created = Path(mount["source"]) in {
                update_status.DIRECTORY,
                update_policy.DIRECTORY,
            }
            assert mount["bind"]["create_host_path"] is created
            assert Path(mount["source"]) != configuration.paths.root
            assert Path(mount["source"]) != Path("/var/run/docker.sock")
            # Only the one-shot backup profile reads the whole configuration and
            # credentials trees, read-only, to seal them to the operator's key.
            if name != "backup-worker":
                assert Path(mount["source"]) not in {
                    configuration.paths["config"],
                    configuration.paths["credentials"],
                }
        if name == "backup-worker":
            mounts = {Path(m["source"]): m["read_only"] for m in service["volumes"]}
            assert mounts[configuration.paths["config"]] is True
            assert mounts[configuration.paths["credentials"]] is True
            assert mounts[configuration.paths["backups"]] is False
            assert service["command"][0] == "backup"
            # No route out (#235, contract): its own internal network alone;
            # the off-site uploader copies the sets.
            assert set(service["networks"]) == {"offline-backup-worker"}
        if name == "backup-uploader":
            # The off-site uploader (#235): its own one-shot network and the
            # route out, never backend; every mount read-only, and only the
            # documented inventory (no tree, no recipient key, no record).
            mounts = {Path(m["source"]): m["read_only"] for m in service["volumes"]}
            assert mounts == {
                layout.service_directory / "backup-uploader.yaml": True,
                layout.database_password("backup-uploader"): True,
                layout.interlock: True,
                layout.credential("google_workspace").parent: True,
                configuration.paths["backups"]: True,
            }
            assert service["command"] == [
                "upload",
                "--config",
                str(layout.service_directory / "backup-uploader.yaml"),
            ]
            assert set(service["networks"]) == {
                "offline-backup-uploader",
                "application-egress",
            }
        if name in {
            "bootstrap",
            "migration",
            "admin-recovery",
            "database-provision",
            "backup-worker",
            "backup-uploader",
            *IDLE_INSTALLERS,
        }:
            assert service["profiles"] == [name]
            assert service["restart"] == "no"
        else:
            assert service["restart"] == ("unless-stopped" if production else "no")
            assert service["healthcheck"]["timeout"]
        if name not in {"caddy", "web"}:
            assert "ports" not in service
    web = services["web"]
    mounts = {Path(item["source"]): item for item in web["volumes"]}
    assert mounts[configuration.paths["authority"]]["read_only"] is True
    assert mounts[layout.database_password("download")]["read_only"] is True
    assert layout.credential("token_private") not in mounts
    assert layout.credential("google_workspace") not in mounts
    assert layout.interlock in mounts
    for name in ("worker", "scheduler", "mail-dispatch"):
        background = services[name]
        selected = documents[layout.service_directory / f"{name}.yaml"]
        mounts = {Path(item["source"]): item for item in background["volumes"]}
        assert background["command"] == [
            "runtime",
            "--config",
            str(layout.service_directory / f"{name}.yaml"),
        ]
        assert mounts[layout.valkey_password(name)]["read_only"]
        assert mounts[layout.database_password(name)]["read_only"]
        assert mounts[configuration.paths["authority"]]["read_only"]
        assert layout.database_password("web") not in mounts
        assert layout.valkey_password("web") not in mounts
        assert (layout.credential("token_private") in mounts) is (
            name == "mail-dispatch"
        )
        # Rotatable integration credentials mount their read-only directory so a
        # running consumer sees an installed replacement without recreation.
        assert (layout.credential_directory("google_workspace") in mounts) is (
            name == "mail-dispatch"
        )
        assert layout.credential("google_workspace") not in mounts
        assert layout.credential("token_public") in mounts
        for path in ("media", "reports"):
            if name == "worker":
                assert mounts[configuration.paths[path]]["read_only"] is False
            else:
                assert configuration.paths[path] not in mounts
        assert selected["deployment"]["service_role"] == name
        # The scheduler stays off application-egress: its web probe relies on
        # "web" resolving only to web's backend address (jobs.web_health).
        assert set(background["networks"]) == (
            {"backend", "application-egress"} if name != "scheduler" else {"backend"}
        )
        assert (layout.credential_directory("parishsoft") in mounts) is (
            name == "worker"
        )
        for directory in map(layout.credential_directory, ("parishsoft", "slack")):
            assert mounts.get(directory, {"read_only": True})["read_only"] is True
    for target in SECRET_NAMES - {"handoff_private"}:
        name = "credential-installer-" + target.replace("_", "-")
        mounts = services[name]["volumes"]
        writable = [item["source"] for item in mounts if not item["read_only"]]
        assert writable == [str(layout.credential_directory(target))]
        assert str(layout.handoff(target)) in [item["source"] for item in mounts]
        assert ("application-egress" in services[name]["networks"]) is (
            target in {"parishsoft", "google_workspace", "slack"}
        )
    for path, document in documents.items():
        if path.suffix != ".yaml":
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(document))
        assert load_deployment(path, environ={}).configuration_file == path
    if production:
        caddy = services["caddy"]
        assert caddy["image"] == CADDY_IMAGE
        assert caddy["ports"] == ["80:8080", "443:8443"]
        assert set(caddy["networks"]) == {"proxy", "ingress"}
        assert set(services["postgres"]["networks"]) == {
            "backend",
            *(f"offline-{profile}" for profile in OFFLINE_PROFILES),
        }
        assert set(services["valkey"]["networks"]) == {"backend"}
        assert "ports" not in web
        assert documents[layout.service_directory / "Caddyfile"] == render_caddy(
            configuration
        )
    else:
        assert "caddy" not in services
        assert web["ports"] == ["127.0.0.1:8010:8000"]


@pytest.mark.parametrize("mode", ["initial", "configured", "configured-slack"])
def test_provider_modes_keep_service_identity_and_owned_mounts(tmp_path, mode):
    """Every mode mounts every owned provider directory, before any file exists.

    Setup's consumers pick up its keys from these directories (#2228), so
    the initial topology renders the same mounts and documents as configured.
    """
    configuration = configuration_at(tmp_path)
    compose, documents = render_runtime(
        configuration, image="parishkit-stewardship:development", provider_mode=mode
    )
    layout = RuntimeLayout(configuration)
    assert {"worker", "mail-dispatch"} <= compose["services"].keys()
    for name, providers in (
        ("worker", {"parishsoft", "slack"}),
        ("mail-dispatch", {"google_workspace"}),
    ):
        service = compose["services"][name]
        mounted = {Path(item["target"]): item for item in service["volumes"]}
        document = documents[Path(service["command"][-1])]["deployment"]
        assert document["service_role"] == name
        assert document["postgres"]["user"] == "pk_stewardship_" + name.replace(
            "-", "_"
        )
        # Each service mounts only its own providers' folders, read-only.
        assert (
            set(document["secrets"]) & {"parishsoft", "slack", "google_workspace"}
            == providers
        )
        for provider in providers:
            path = layout.credential(provider)
            assert path not in mounted
            assert mounted[path.parent]["read_only"] is True


@pytest.mark.parametrize("production", [False, True])
def test_web_and_worker_alone_see_the_updaters_status_directory(tmp_path, production):
    """Only they mount it, read-only and whole, and only behind the site's own
    proxy (#3553). Docker may make it, so a server that never had it starts."""
    compose, _ = render_runtime(
        configuration_at(tmp_path, production=production),
        image=IMAGE if production else "parishkit-stewardship:development",
    )
    status = str(update_status.DIRECTORY)
    found = [
        (name, mount)
        for name, service in compose["services"].items()
        for mount in service["volumes"]
        if mount["source"].startswith("/var/lib/") or mount["target"] == status
    ]
    mount = {
        "type": "bind",
        "source": status,
        "target": status,
        "read_only": True,
        "bind": {"create_host_path": True},
    }
    wanted = [(name, mount) for name in ("web", "worker")] if production else []
    assert sorted(found, key=lambda pair: pair[0]) == wanted


@pytest.mark.parametrize("production", [False, True])
def test_web_alone_may_write_the_update_policys_directory(tmp_path, production):
    """#3214: the whole directory, never its parent or the file, and only behind
    the site's own proxy. Docker may make it, so a server restored or upgraded
    by hand starts."""
    compose, _ = render_runtime(
        configuration_at(tmp_path, production=production),
        image=IMAGE if production else "parishkit-stewardship:development",
    )
    policy = str(update_policy.DIRECTORY)
    found = [
        (name, mount)
        for name, service in compose["services"].items()
        for mount in service["volumes"]
        if mount["source"].startswith("/etc/parishkit-stewardship")
        or mount["target"].startswith("/etc/parishkit-stewardship")
    ]
    mount = {
        "type": "bind",
        "source": policy,
        "target": policy,
        "read_only": False,
        "bind": {"create_host_path": True},
    }
    assert found == ([("web", mount)] if production else [])


def test_web_measures_the_databases_disk_through_the_mounts_it_has(tmp_path):
    """#3768 added no mount: web still has none of the database's folder, and
    in a default installation the uploaded files are beside it."""
    configuration = configuration_at(tmp_path, production=True)
    paths = configuration.paths
    compose, _ = render_runtime(configuration, image=IMAGE)
    mounts = {Path(m["source"]) for m in compose["services"]["web"]["volumes"]}
    assert {paths[name] for name in STORES} <= mounts
    database = paths["postgresql"]
    assert not mounts & {database, *database.parents}
    assert not any(mount.is_relative_to(database) for mount in mounts)
    assert database.parent == paths["media"].parent
    assert not elsewhere(paths, "postgresql")


def test_initial_topology_is_the_configured_one(tmp_path):
    """compose-initial.json is kept for tooling but identical to compose.json."""
    configuration = configuration_at(tmp_path)
    image = "parishkit-stewardship:development"
    assert render_runtime(
        configuration, image=image, provider_mode="initial"
    ) == render_runtime(configuration, image=image, provider_mode="configured")


@pytest.mark.parametrize("mode", [True, None, "all", "../../worker"])
def test_provider_mode_is_closed_before_rendering(tmp_path, mode):
    """A caller cannot invent a service/configuration-path mode."""
    with pytest.raises(ConfigError, match="mount mode"):
        render_runtime(
            configuration_at(tmp_path),
            image="parishkit-stewardship:development",
            provider_mode=mode,
        )


def test_development_source_is_read_only_and_live(tmp_path):
    """Only the development source directory can be bind-mounted into the image."""
    configuration = configuration_at(tmp_path)
    compose, _ = render_runtime(
        configuration, image="parishkit-stewardship:development", checkout=tmp_path
    )
    for name, service in compose["services"].items():
        if name in {"postgres", "valkey"}:
            continue
        assert any(
            mount["source"] == str(tmp_path / "src")
            and mount["target"] == "/app/src"
            and mount["read_only"]
            for mount in service["volumes"]
        )
    configuration = replace(configuration, public_origin="http://[::1]:8011")
    compose, _ = render_runtime(
        configuration, image="parishkit-stewardship:development"
    )
    assert compose["services"]["web"]["ports"] == ["[::1]:8011:8000"]


@pytest.mark.parametrize(
    "origin",
    ["https://127.0.0.1", "https://localhost", "https://example.test:8443"],
)
def test_production_ingress_requires_standard_public_dns_origin(tmp_path, origin):
    """Do not advertise successful ACME setup for unsupported address/port inputs."""
    configuration = replace(
        configuration_at(tmp_path, production=True), public_origin=origin
    )
    with pytest.raises(ConfigError):
        render_runtime(configuration, image=IMAGE)


def test_runtime_refuses_unbounded_or_ambiguous_configuration(tmp_path):
    """A valid deployment parser value may still be unsuitable for concrete Compose."""
    configuration = configuration_at(tmp_path, production=True)
    for kwargs in (
        {"image": "ghcr.io/example/parishkit/stewardship:latest"},
        {"image": IMAGE, "checkout": tmp_path},
    ):
        with pytest.raises(ConfigError):
            render_runtime(configuration, **kwargs)
    for replacement in (
        replace(configuration.postgres, host="external.example"),
        replace(configuration.postgres, port=55432),
    ):
        with pytest.raises(ConfigError):
            render_runtime(replace(configuration, postgres=replacement), image=IMAGE)


def test_ingress_has_ordered_denials_bounded_transport_and_no_private_logs(tmp_path):
    """Log filtering applies to errors as well as successful HTTP requests."""
    configuration = configuration_at(tmp_path, production=True)
    output = render_caddy(configuration)
    assert output.index("respond @internal 404") < output.index("reverse_proxy")
    assert "path /health/* /metrics /metrics/*" in output
    assert output.count("request delete") == 2
    assert output.count("resp_headers delete") == 2
    assert output.count("error delete") == 2
    assert "max_size 6MB" in output
    assert "admin off" in output
    assert "read_timeout 380s" in output
    assert "health_uri" not in output
    assert "https://acme-v02.api.letsencrypt.org/directory" in output


def test_ingress_serves_a_self_contained_maintenance_page_only_when_web_is_down(
    tmp_path,
):
    """Caddy answers an unreachable web with its own page, never a real error.

    Only the proxy's own upstream failures (502 dial or reset, 503 no
    upstream) reach handle_errors; application responses, 500s included, pass
    through, and a slow request (504) is not dressed up as an upgrade (#162).
    """
    configuration = configuration_at(tmp_path, production=True)
    output = render_caddy(configuration)
    block = output[output.index("handle_errors") : output.index("handle_errors 413")]
    assert output.index("reverse_proxy") < output.index("handle_errors")
    assert block.startswith("handle_errors 502 503 {")
    assert "504" not in block.splitlines()[0]
    assert "MAINTENANCE 503" in block
    assert 'Retry-After "120"' in block
    assert 'Cache-Control "no-store"' in block
    assert "default-src 'none'" in block
    # Self-contained: no scripts, no application assets, and no braces the
    # Caddyfile placeholder syntax would claim.
    assert "<script" not in MAINTENANCE_PAGE
    assert "/static/" not in MAINTENANCE_PAGE
    assert "{" not in MAINTENANCE_PAGE and "}" not in MAINTENANCE_PAGE
    assert "We&rsquo;re updating the site" in MAINTENANCE_PAGE
    # A failed update leaves the page up: it says whom to ask (#4081).
    assert (
        "If this lasts more than an hour, contact the parish office."
        in MAINTENANCE_PAGE
    )


@pytest.mark.parametrize("page", [MAINTENANCE_PAGE, TOO_LARGE_PAGE])
def test_caddy_pages_draw_in_the_design_tokens(page):
    """Caddy's own pages look like a portal panel (#732, #2435): every colour
    on them is a light design token, with the panel's corners and shadow, and
    the portal's sans font stack."""
    colors = set(re.findall(r"#[0-9a-fA-F]{3,6}\b", page))
    assert colors == {
        tokens.COLORS[name] for name in ("page", "ink", "paper", "border", "muted")
    }
    assert "rgba(" not in page
    assert f"border-radius:{tokens.RADII['radius']}" in page
    assert f"box-shadow:{tokens.SHADOW['shadow']}" in page
    assert tokens.SANS.replace('"', "'") in page


def test_ingress_answers_its_own_413_with_a_self_contained_page(tmp_path):
    """Caddy's request_body refusal shows a plain too-large page (#2435).

    The 413 route follows the maintenance route and shares its strict
    headers, but has no Retry-After and the page does not reload: the same
    body would fail again. The page has no scripts, assets or Caddy braces,
    and names no route or limit, since every route's backstop reaches it.
    """
    output = render_caddy(configuration_at(tmp_path, production=True))
    block = output[output.index("handle_errors 413 {") :]
    assert output.index("handle_errors 502 503 {") < output.index("handle_errors 413")
    assert output.count("handle_errors") == 2
    assert "TOOLARGE 413" in block
    assert 'Cache-Control "no-store"' in block
    assert "default-src 'none'" in block
    assert 'X-Content-Type-Options "nosniff"' in block
    assert "Retry-After" not in block
    assert TOO_LARGE_PAGE.replace("\n", "\n            ") in block
    assert "<script" not in TOO_LARGE_PAGE
    assert "/static/" not in TOO_LARGE_PAGE
    assert "refresh" not in TOO_LARGE_PAGE
    assert "{" not in TOO_LARGE_PAGE and "}" not in TOO_LARGE_PAGE
    assert "That is too large to send" in TOO_LARGE_PAGE
    assert "MB" not in TOO_LARGE_PAGE and "/admin" not in TOO_LARGE_PAGE


def test_ingress_keeps_running_through_offline_work(tmp_path):
    """Caddy holds no startup-interlock lease, so upgrades need not stop it."""
    configuration = configuration_at(tmp_path, production=True)
    compose, _ = render_runtime(configuration, image=IMAGE)
    caddy = compose["services"]["caddy"]
    layout = RuntimeLayout(configuration)
    assert str(layout.interlock) not in [m["source"] for m in caddy["volumes"]]
    assert "startup.lock" not in " ".join(caddy["command"])
    assert "flock" not in " ".join(caddy["command"])
    # web still holds the lease, so nothing behind caddy runs offline.
    web = compose["services"]["web"]
    assert str(layout.interlock) in [m["source"] for m in web["volumes"]]


def test_individual_sql_overrides_reach_provisioner_and_only_their_consumers(tmp_path):
    """A generated profile must not silently return to default password paths."""
    configuration = configuration_at(tmp_path)
    selected = tmp_path / "selected-sql"
    overrides = {
        "operator": selected / "operator",
        "config-installer": selected / "configuration",
        "credential-installer-metrics": selected / "metrics",
    }
    configuration = replace(
        configuration,
        postgres=replace(
            configuration.postgres,
            password_file=selected / "web",
            download_password_file=selected / "download",
            password_files=overrides,
        ),
    )
    compose, documents = render_runtime(
        configuration, image="parishkit-stewardship:development"
    )
    expected = overrides | {"web": selected / "web", "download": selected / "download"}
    services = compose["services"]
    provisioning_mounts = {
        Path(mount["source"]) for mount in services["database-provision"]["volumes"]
    }
    assert set(expected.values()) <= provisioning_mounts
    for name in ("web", "config-installer", "credential-installer-metrics"):
        mounts = {Path(mount["source"]) for mount in services[name]["volumes"]}
        allowed = {expected[name]}
        if name == "web":
            allowed.add(expected["download"])
        assert mounts & set(expected.values()) == allowed
    documents.pop(RuntimeLayout(configuration).hba_directory / "pg_hba.conf")
    for path, document in documents.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(document))
        loaded = load_deployment(path, environ={})
        assert loaded.configuration_file == path
        assert loaded.postgres.password_files == expected


def test_disagreeing_scalar_and_identity_password_overrides_are_refused(tmp_path):
    """Neither a scalar nor map silently wins when they nominate different files."""
    configuration = configuration_at(tmp_path)
    configuration = replace(
        configuration,
        postgres=replace(
            configuration.postgres,
            password_file=tmp_path / "one",
            password_files={"web": tmp_path / "two"},
        ),
    )
    with pytest.raises(ConfigError, match="disagree"):
        render_runtime(configuration, image="parishkit-stewardship:development")


def test_renderer_refuses_unsupported_multi_container_runtime(tmp_path):
    """Rendering and provisioning share the same operational support boundary."""
    configuration = configuration_at(tmp_path)
    configuration = replace(
        configuration,
        runtime_budget=replace(
            configuration.runtime_budget,
            replicas=2,
            auxiliary_connections=24,
            database_connections=200,
        ),
    )
    with pytest.raises(ConfigError, match="one web container"):
        render_runtime(configuration, image="parishkit-stewardship:development")


@pytest.mark.parametrize("mode", ["initial", "configured", "configured-slack"])
def test_every_rendered_service_document_carries_the_alert_policy(tmp_path, mode):
    """Services load the renderer's documents, so every one must keep the policy.

    This checks the documents render_runtime actually writes, in every provider
    mode, for every role (online services, the backup worker, migration,
    bootstrap and credential installers), not a hand-built configuration.
    """
    from parishkit.stewardship.jobs.operational_policy import IncidentPolicy

    policy = IncidentPolicy(
        suppression_seconds=120, escalation_seconds=180, source_stale_seconds=2400
    )
    configuration = replace(configuration_at(tmp_path), operational_alerts=policy)
    _, documents = render_runtime(
        configuration, image="parishkit-stewardship:development", provider_mode=mode
    )
    rendered = [
        value
        for value in documents.values()
        if isinstance(value, dict) and "deployment" in value
    ]
    roles = {document["deployment"]["service_role"] for document in rendered}
    assert {"web", "worker", "scheduler", "mail-dispatch", "backup-worker"} <= roles
    for document in rendered:
        assert document["deployment"]["operational_alerts"] == {
            "suppression_seconds": 120,
            "escalation_seconds": 180,
            "source_stale_seconds": 2400,
        }


@pytest.mark.parametrize("provider_mode", ["initial", "configured", "configured-slack"])
def test_worker_receives_the_source_loss_override_from_the_operator_shell(
    tmp_path, provider_mode
):
    """#320: the runbook's one-refresh override reaches the source worker.

    It is empty unless the operator's shell exports it when running Compose,
    which keeps the 25% default.
    """
    compose, _ = render_runtime(
        configuration_at(tmp_path, production=True),
        image=IMAGE,
        provider_mode=provider_mode,
    )
    environment = compose["services"]["worker"]["environment"]
    assert environment["PARISHKIT_SOURCE_MAX_DROP_PERCENT"] == (
        "${PARISHKIT_SOURCE_MAX_DROP_PERCENT:-}"
    )


def test_only_mail_dispatch_and_scheduler_receive_the_transport_switch(tmp_path):
    """#284: the batched-mail fallback reaches the mail worker from the shell.

    It is empty unless the operator's shell exports it when running Compose,
    which keeps the rendered deployment setting (batched by default). The
    scheduler gets it too (#2520), so the same one-command fallback makes it
    hint every due Family delivery Task to consumers that no longer drain.
    """
    compose, _ = render_runtime(
        configuration_at(tmp_path, production=True), image=IMAGE
    )
    name = "PARISHKIT_STEWARDSHIP_FAMILY_MAIL_TRANSPORT"
    services = compose["services"]
    for service in ("mail-dispatch", "scheduler"):
        assert services[service]["environment"][name] == "${" + name + ":-}"
    assert sorted(
        service
        for service, values in services.items()
        if name in values.get("environment", {})
    ) == ["mail-dispatch", "scheduler"]


@pytest.mark.parametrize("production", [False, True])
def test_every_service_caps_its_container_log(tmp_path, production):
    """#326 M1: no container, database and ingress included, logs without limit.

    Docker's default json-file driver never rotates, so each service keeps
    at most five 10 MB files.
    """
    compose, _ = render_runtime(
        configuration_at(tmp_path, production=production),
        image=IMAGE if production else "parishkit-stewardship:development",
    )
    services = compose["services"]
    assert {"postgres", "valkey", "web", "worker", "backup-worker"} <= set(services)
    assert production == ("caddy" in services)
    for name, service in services.items():
        assert service["logging"] == {
            "driver": "json-file",
            "options": {"max-size": "10m", "max-file": "5"},
        }, name
    # Each service owns its copy, so a later edit to one cannot move another.
    assert services["web"]["logging"] is not services["worker"]["logging"]


@pytest.mark.parametrize("production", [False, True])
def test_postgres_has_room_for_a_restores_one_transaction_load(tmp_path, production):
    """#2625: max_locks_per_transaction 512, not the default 64.

    A same-host restore drops and recreates the whole schema in one
    transaction; the default lock table overflows ("out of shared memory").
    The PostgreSQL test of the real schema checks the margin.
    """
    compose, _ = render_runtime(
        configuration_at(tmp_path, production=production),
        image=IMAGE if production else "parishkit-stewardship:development",
    )
    command = compose["services"]["postgres"]["command"]
    setting = "max_locks_per_transaction=512"
    assert POSTGRES_LOCKS_PER_TRANSACTION == 512
    assert command.count(setting) == 1
    assert command[command.index(setting) - 1] == "-c"


@pytest.mark.parametrize("production", [False, True])
def test_the_oom_killer_takes_application_processes_before_the_database(
    tmp_path, production
):
    """#392 L3: under memory exhaustion PostgreSQL is not the kernel's pick.

    Every service that runs the application image, the one-shot profiles
    included, raises its OOM score; the stock database and broker images keep
    the default. Caddy, which comes back by itself, goes a little before the
    application. Nothing gets a hard memory limit.
    """
    compose, _ = render_runtime(
        configuration_at(tmp_path, production=production),
        image=IMAGE if production else "parishkit-stewardship:development",
    )
    services = compose["services"]
    application = services["web"]["image"]
    if production:
        caddy = services.pop("caddy")
        assert caddy["oom_score_adj"] == 600
        assert caddy["restart"] == "unless-stopped"
    raised = {name for name, service in services.items() if "oom_score_adj" in service}
    assert raised == {
        name for name, service in services.items() if service["image"] == application
    }
    assert {"web", "worker", "mail-dispatch", "scheduler", "backup-worker"} <= raised
    assert {services[name]["oom_score_adj"] for name in raised} == {500}
    assert not {"postgres", "valkey"} & raised
    for service in services.values():
        assert not {"mem_limit", "cpus", "deploy"} & set(service)


def test_static_files_are_revalidated_on_every_use(tmp_path):
    """#326 M4: fixed-name scripts and styles never outlive a hotfix in a cache."""
    output = render_caddy(configuration_at(tmp_path, production=True))
    block = output[output.index("handle_path /static/* {") :]
    block = block[: block.index("}")]
    assert 'header Cache-Control "no-cache"' in block
    assert "file_server" in block
    # Only static files: the application sets its own headers.
    # This one, the maintenance page and the too-large page (#2435).
    assert output.count("Cache-Control") == 3


def test_static_files_are_sent_precompressed_never_encoded(tmp_path):
    """#3095: Caddy sends collect-static's .gz copies and compresses nothing.

    The static block's ``file_server`` names ``precompressed gzip`` and
    nothing else, and no ``encode`` appears anywhere: runtime compression
    would reach the compression code whose scan findings .grype.yaml
    ignores as unreachable (#2450). The Cache-Control header is unchanged.
    LOCAL keeps this body unchanged (test_local_topology).
    """
    output = render_caddy(configuration_at(tmp_path, production=True))
    start = output.index("handle_path /static/* {")
    block = output[start : output.index("\n        }\n", start)]
    assert block.split("\n")[1:] == [
        '            header Cache-Control "no-cache"',
        "            root * /srv/static",
        "            file_server {",
        "                precompressed gzip",
        "            }",
    ]
    assert output.count("precompressed") == 1
    assert output.count("file_server") == 1
    assert not re.search(r"^\s*encode\b", output, re.MULTILINE)


# The service list before #336. The source consumer is a second process inside
# the worker container, so the topology (and retarget-image's rendering of an
# existing deployment) gains no service, mount, login or broker credential.
ONLINE_SERVICES = {
    "web",
    "config-installer",
    "worker",
    "mail-dispatch",
    "scheduler",
    "credential-installer-google-workspace",
    "credential-installer-parishsoft",
    "credential-installer-slack",
    "postgres",
    "valkey",
}
# Defined with their login, address and mounts, but started by nothing (#3901).
IDLE_INSTALLERS = {
    "credential-installer-backup-data",
    "credential-installer-backup-target",
    "credential-installer-django-signing",
    "credential-installer-family-code-mac",
    "credential-installer-general-encryption",
    "credential-installer-google-oauth",
    "credential-installer-metrics",
    "credential-installer-token-private",
    "credential-installer-token-public",
}
PROFILED_SERVICES = {
    "bootstrap",
    "migration",
    "admin-recovery",
    "database-provision",
    "backup-worker",
    "backup-uploader",
    *IDLE_INSTALLERS,
}


def test_only_the_installers_that_can_get_work_are_started(tmp_path):
    """The other nine keep all but their start (#3901): what a site already
    has for them stays valid, and one still runs when it is named."""
    compose, documents = render_runtime(
        configuration_at(tmp_path, production=True), image=IMAGE
    )
    installers = {
        name: service
        for name, service in compose["services"].items()
        if name.startswith("credential-installer-")
    }
    started = {name for name, one in installers.items() if "profiles" not in one}
    assert started == {
        "credential-installer-" + target.replace("_", "-")
        for target in ROTATING_TARGETS
    }
    assert installers.keys() - started == IDLE_INSTALLERS
    (hba,) = (text for path, text in documents.items() if path.name == "pg_hba.conf")
    for name, service in installers.items():
        assert service["command"][0] == "runtime"
        assert service["healthcheck"]["test"][-1] == "installer"
        assert service["networks"]["backend"]["ipv4_address"] + "/32" in hba, name


@pytest.mark.parametrize("production", [False, True])
@pytest.mark.parametrize("mode", ["initial", "configured", "configured-slack"])
def test_source_consumer_adds_no_service_to_any_compose_variant(
    tmp_path, production, mode
):
    """The worker container starts its source sibling itself (#336)."""
    from parishkit.stewardship.runtime_process import split_source

    configuration = configuration_at(tmp_path, production=production)
    compose, documents = render_runtime(
        configuration,
        image=IMAGE if production else "parishkit-stewardship:development",
        provider_mode=mode,
    )
    services = compose["services"]
    expected = ONLINE_SERVICES | PROFILED_SERVICES
    assert set(services) == (expected | {"caddy"} if production else expected)
    worker = services["worker"]
    # One entry command; --queue is only ever passed to the sibling.
    assert worker["command"][:2] == ["runtime", "--config"]
    assert "--queue" not in worker["command"]
    # Docker's init reaps the sibling, and the grace period covers both drains.
    assert worker["init"] is True
    assert worker["stop_grace_period"] == (
        f"{configuration.runtime_budget.drain_seconds}s"
    )
    document = next(
        value for path, value in documents.items() if str(path) == worker["command"][2]
    )
    rendered = load_deployment(document=document, environ={})
    assert split_source(rendered)


def caddy_bytes(size):
    """Bytes in a Caddyfile size such as ``12MiB``, ``6MB`` or ``8KB``.

    Caddy reads ``MiB`` as binary (1024-based) and ``MB`` and ``KB`` as decimal;
    only the units the ingress uses are accepted here.
    """
    number, unit = re.fullmatch(r"([0-9]+)(MiB|MB|KB)", size).groups()
    return int(number) * {"MiB": 1024 * 1024, "MB": 1000 * 1000, "KB": 1000}[unit]


def test_ingress_admits_large_bodies_only_for_the_three_upload_routes(tmp_path):
    """Hosted files (#346): 12 MiB on their upload route, buffered when served.
    Past campaigns (#1018): 22 MiB on the archive Review. Each is one MiB
    above its view's own bound, so the view refuses and explains (#2435). Last
    year's starting file (#527): 29 MiB, above its view's by less, as asked.
    Every other route keeps 6 MB."""
    from parishkit.stewardship.accounts.campaign_setup_file import FILE_LIMIT
    from parishkit.stewardship.accounts.campaign_setup_upload_views import MAX_REQUEST
    from parishkit.stewardship.accounts.hosted_file_views import MAX_UPLOAD_REQUEST
    from parishkit.stewardship.reports.past_campaign_views import MAX_REVIEW_REQUEST

    output = render_caddy(configuration_at(tmp_path, production=True))
    assert "@hosted_file_upload path /admin/parish/files/uploads/\n" in output
    assert "request_body @hosted_file_upload {\n            max_size 12MiB" in output
    assert "@archive_review path /admin/parish/past-campaigns/review/\n" in output
    assert "request_body @archive_review {\n            max_size 22MiB" in output
    # Caddy refuses an over-limit Content-Length before the view can, so its
    # limit must stay above the view's; a MiB leaves room without letting a
    # much larger body through.
    for limit, bound in (
        (HOSTED_FILE_UPLOAD_LIMIT, MAX_UPLOAD_REQUEST),
        (ARCHIVE_REVIEW_LIMIT, MAX_REVIEW_REQUEST),
    ):
        assert caddy_bytes(limit) == bound + 1024 * 1024
    assert "@setup_file_upload path /admin/campaign/first/file/uploads/\n" in output
    assert "request_body @setup_file_upload {\n            max_size 29MiB" in output
    # This route alone may take longer than 30 seconds: about three minutes for the
    # largest body, well within the time that an answer has. The server's own limit
    # caps every route, so it admits that, and the others get their 30 seconds here.
    slow = (
        "timeouts @setup_file_upload {\n            read_timeout "
        f"30s {SETUP_FILE_READ_RATE}\n        }}\n"
        "        @ordinary_time not path /admin/campaign/first/file/uploads/\n"
        "        timeouts @ordinary_time {\n            read_timeout 30s 1000000000\n"
    )
    assert output.count(slow) == 1 and output.count("timeouts @") == 2
    assert output.count(f"read_body {LONGEST_READ_SECONDS}s") == 1
    assert output.count("read_body") == 1
    # A piece of an answer waits a minute for its reader, the whole answer longer.
    assert output.count("            write 380s\n            write_idle 60s\n") == 1
    longest = 30 + caddy_bytes(SETUP_FILE_UPLOAD_LIMIT) / SETUP_FILE_READ_RATE
    assert longest < LONGEST_READ_SECONDS < longest + 5
    assert (
        configuration_at(tmp_path, production=True).runtime_budget.proxy_timeout_seconds
        - 120
        > LONGEST_READ_SECONDS
    )
    assert FILE_LIMIT == 28 * 1024 * 1024
    assert FILE_LIMIT < MAX_REQUEST < caddy_bytes(SETUP_FILE_UPLOAD_LIMIT)
    assert caddy_bytes(ORDINARY_BODY_LIMIT) == 6_000_000
    assert (
        "@ordinary_body not path /admin/parish/files/uploads/ "
        "/admin/parish/past-campaigns/review/ /admin/campaign/first/file/uploads/\n"
    ) in output
    assert "request_body @ordinary_body {\n            max_size 6MB" in output
    only_reads = "@only_reads method GET HEAD\n        request_body @only_reads {\n"
    assert only_reads + "            max_size 8KB\n" in output
    # Web gets a form whole (#4282), on both proxied routes, and no ordinary body
    # fills the buffer. The parish's images are buffered like hosted files.
    assert output.count("            request_buffers 7MB\n") == 2
    assert output.count("reverse_proxy ") == 2
    assert caddy_bytes(REQUEST_BUFFER) > caddy_bytes(ORDINARY_BODY_LIMIT)
    assert "@hosted_file path /files/* /branding/*\n" in output
    hosted = output.index("reverse_proxy @hosted_file")
    ordinary = output.index("\n        reverse_proxy ", hosted)
    assert hosted < output.index("response_buffers 11MB", hosted) < ordinary
    assert "response_buffers" not in output[ordinary:]
    assert output.count("header_up -Forwarded") == 2
