"""One fake-backed foundation starts through the real CLI and kernel boundaries."""

import json
import os
import secrets
import shutil
import time
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from threading import Lock
from uuid import uuid4

import pytest

from parishkit.stewardship.accounts.key_files import write_private
from parishkit.stewardship.bootstrap import HANDOFF_TARGETS, INITIAL_TARGETS
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.runtime_identities import database_identities
from parishkit.stewardship.runtime_network import RuntimeNetwork
from parishkit.stewardship.runtime_paths import RuntimeLayout
from parishkit.stewardship.runtime_topology import render_runtime
from parishkit.stewardship.runtime_valkey import server_acl
from parishkit.stewardship.startup_interlock import MARKER

from . import compose_commands
from .compose_commands import compose_run, timed_run
from .test_container_isolation import _fixture_volume
from .test_runtime_topology import IMAGE as PRODUCTION_IMAGE
from .test_runtime_topology import configuration_at

pytestmark = pytest.mark.skipif(
    os.environ.get("PARISHKIT_RUN_RUNTIME_TESTS") != "1",
    reason="Requires explicitly opted-in disposable Docker runtime validation",
)
# The image under test; a branch's own build may be named instead, as the
# database layout test allows (#235).
IMAGE = os.environ.get(
    "PARISHKIT_RUNTIME_TEST_IMAGE", "parishkit-stewardship:development"
)
# "BACKEND PROXY OFFLINE" subnets in place of RuntimeNetwork's defaults.
# Docker refuses overlapping subnets, so when CI runs scenarios at once on
# one daemon (#2845), every lane but one names its own disjoint set.
NETWORKS_VARIABLE = "PARISHKIT_OPERATIONAL_NETWORKS"
# Seconds for one migration one-off; the first applies every migration to an
# empty database. A 90 s limit stopped it four times on slow runners (#3185).
# A passing one takes about 60-100 s (estimated from sampled passing jobs,
# 0.8-1.3 times the median), and this is over twice that. The log's
# COMPOSE_STEP lines give the real times.
MIGRATION_LIMIT = 240


@pytest.fixture(autouse=True)
def steps_shown(capsys, monkeypatch):
    """Show each Compose step's time in the log, of a passing scenario too.

    pytest would drop a passing test's output. The lock is for the setup
    scenarios, which run Compose commands from two threads.
    """
    lock = Lock()

    def show(line):
        """Print one line past pytest's capture."""
        with lock, capsys.disabled():
            print(line, flush=True)

    monkeypatch.setattr(compose_commands, "show_step", show)


def seed_runtime(root, *, production=False, provider_mode="configured"):
    """Only synthetic credentials; fixture ownership is translated on native Linux."""
    # The host's pytest directory may live under /tmp. It is staging, not a
    # container deployment path: placing credentials beneath writable /tmp
    # correctly fails the runtime's broad-ancestor mount guard on Linux.
    runtime_root = Path("/opt/parishkit-integration")
    configuration = configuration_at(runtime_root, production=production)
    if networks := os.environ.get(NETWORKS_VARIABLE, "").split():
        backend, proxy, offline = networks
        configuration = replace(
            configuration,
            runtime_network=RuntimeNetwork(
                backend=backend, proxy=proxy, offline=offline
            ),
        )

    def staged(path):
        """Map a container-owned path into this test's private host seed tree."""
        return root / path.relative_to(runtime_root)

    configuration = replace(
        configuration,
        public_origin="https://parish.example"
        if production
        else "http://localhost:8000",
        valkey=replace(
            configuration.valkey,
            password_file=runtime_root / "credentials" / "valkey" / "web",
        ),
        postgres=replace(
            configuration.postgres,
            password_files={
                name: runtime_root / "credentials" / "selected-sql" / name
                for name in (
                    "operator",
                    "web",
                    "download",
                    "credential-installer-metrics",
                )
            },
        ),
        runtime_budget=replace(configuration.runtime_budget, download_capacity=3),
    )
    layout = RuntimeLayout(configuration)
    directories = [
        *configuration.paths.values.values(),
        layout.deployment_directory,
        layout.service_directory,
        layout.hba_directory,
        layout.database_password("operator").parent,
        *(layout.database_password(name).parent for name, *_ in database_identities()),
        configuration.valkey.password_file.parent,
        *(layout.credential_directory(name) for name in INITIAL_TARGETS),
        layout.credential_directory("google_oauth"),
        *(layout.credential_directory(name) for name in HANDOFF_TARGETS),
        *(layout.handoff(name).parent for name in HANDOFF_TARGETS),
        configuration.paths["caddy"] / "data",
        configuration.paths["caddy"] / "config",
        configuration.paths["cache"] / "static",
    ]
    for directory in directories:
        directory = staged(directory)
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        directory.chmod(0o700)
    for name in ["operator", *(item[0] for item in database_identities())]:
        write_private(
            staged(layout.database_password(name)), secrets.token_urlsafe(32).encode()
        )
    write_private(staged(layout.interlock), MARKER)
    write_private(
        staged(layout.credential("google_oauth")),
        b'{"client_id":"fake-client","client_secret":"fake-secret"}',
    )
    passwords = {ServiceRole.WEB: b"disposable-valkey-only"}
    write_private(
        staged(configuration.valkey.password_file), passwords[ServiceRole.WEB]
    )
    for role in (ServiceRole.WORKER, ServiceRole.SCHEDULER, ServiceRole.MAIL_DISPATCH):
        passwords[role] = ("disposable-" + role.value).encode()
        write_private(staged(layout.valkey_password(role.value)), passwords[role])
    write_private(
        staged(configuration.paths["cache"] / "static" / "synthetic.txt"),
        b"Synthetic static fixture",
    )
    # The fixture uses the same restricted vocabulary needed by limiter/metrics.
    write_private(
        staged(configuration.valkey.password_file.parent / "server.acl"),
        server_acl(passwords),
    )
    compose, documents = render_runtime(
        configuration,
        image=PRODUCTION_IMAGE if production else IMAGE,
        provider_mode=provider_mode,
    )
    if provider_mode == "initial":
        # Production provisioning still renders every mount variant; since
        # #2228 they are all the configured topology, so the documents agree.
        for mode in ("configured", "configured-slack"):
            _, variants = render_runtime(
                configuration,
                image=PRODUCTION_IMAGE if production else IMAGE,
                provider_mode=mode,
            )
            documents = variants | documents
    for path, document in documents.items():
        if isinstance(document, str):
            # Test-only local CA: no ACME request, DNS dependency or real TLS key.
            document = document.replace(
                "issuer acme {\n"
                "            dir https://acme-v02.api.letsencrypt.org/directory\n"
                "        }",
                "issuer internal",
            )
            write_private(staged(path), document.encode())
        else:
            write_private(staged(path), json.dumps(document).encode())
    if production:
        for service in compose["services"].values():
            if service["image"] == PRODUCTION_IMAGE:
                service["image"] = (
                    IMAGE  # Synthetic local image, never a registry push.
                )
        compose["services"]["caddy"]["ports"] = ["127.0.0.1::8080", "127.0.0.1::8443"]
    # A random local port avoids interacting with any developer's running app.
    else:
        compose["services"]["web"]["ports"] = ["127.0.0.1::8000"]
    return configuration, compose


def teardown_project(project, file, volumes=()):
    """Remove one scenario's Compose project; return what could not be removed.

    Every step is bounded and runs even when an earlier one failed. A
    ``compose run`` client stopped at its limit leaves its one-off container
    running on the project's networks, and a plain ``down`` then exits 0
    while those networks are "still in use"; they survive, and the next
    scenario's fixed subnets overlap them (#2894). So the project's
    containers go first, found by its exact project label, and teardown
    waits until none is listed: a ``run --rm`` container may already be
    being removed ("removal already in progress"), and ``down`` would keep
    the networks it is still attached to. Then ``down`` removes the rest.
    Any project network still left is removed by its ID, and only one that
    survives that is reported.
    """
    label = "label=com.docker.compose.project=" + project
    problems = []

    def step(what, command, timeout, noted=problems):
        """One bounded command; any failure is noted and teardown goes on."""
        try:
            result = timed_run(command, timeout)
        # Not only a timeout: an OSError (say, no docker binary) must not
        # replace the scenario's own failure either.
        except Exception as error:
            noted.append(f"{what}: {error}")
            return None
        if result.returncode:
            noted.append(f"{what} exited {result.returncode}: {result.stderr}")
            return None
        return result

    def listed(what, kind):
        """IDs of the project's containers or networks; none if listing failed."""
        found = step(
            f"list {what}", ["docker", *kind, "--quiet", "--filter", label], 30
        )
        return found.stdout.split() if found else []

    if containers := listed("containers", ["ps", "--all"]):
        # A failed removal matters only if the containers outlive the wait;
        # "removal already in progress" is the race, not a leak.
        removal = []
        step(
            "remove containers",
            ["docker", "rm", "--force", "--volumes", *containers],
            60,
            removal,
        )
        deadline = time.monotonic() + 30
        while (containers := listed("containers", ["ps", "--all"])) and (
            time.monotonic() < deadline
        ):
            time.sleep(1)
        if containers:
            problems += removal
            problems.append("containers left after 30 s: " + " ".join(containers))
    # Without its file, Compose would look for one in the working directory;
    # the file is written before the project's first command, so a project
    # without one never started anything.
    if file.exists():
        step(
            "compose down",
            [
                "docker",
                "compose",
                "--project-name",
                project,
                "--file",
                str(file),
                "down",
                "--remove-orphans",
                "--volumes",
                "--timeout",
                "10",
            ],
            120,
        )
    for volume in volumes:
        step("remove volume " + volume, ["docker", "volume", "rm", volume], 30)
    # ``down`` can exit 0, or stop at its limit, and still keep a network.
    if networks := listed("networks", ["network", "ls"]):
        step("remove networks", ["docker", "network", "rm", *networks], 30)
        networks = listed("networks", ["network", "ls"])
    if networks:
        problems.append("networks left behind: " + " ".join(networks))
    return problems


@contextmanager
def torn_down(project, file, volumes=(), private=()):
    """Run a scenario, then always tear its project down (#2894).

    Teardown runs after any outcome: a pass, an early return, a failed
    assertion or a ComposeTimeout. Its own problems never replace the
    scenario's failure; they are added to it as notes. After a scenario that
    passed, they fail it, so a leak is never silent. ``private`` directories
    (the throwaway backup key) are removed in every case.
    """
    try:
        yield
    except BaseException as error:
        for problem in teardown_project(project, file, volumes):
            error.add_note("Teardown: " + problem)
        raise
    finally:
        for path in private:
            shutil.rmtree(path, ignore_errors=True)
    if problems := teardown_project(project, file, volumes):
        pytest.fail("Teardown failed:\n" + "\n".join(problems))


@pytest.mark.parametrize("production", [False, True])
@pytest.mark.parametrize(
    "provider_mode", ["configured", "initial", "complete", "abort"]
)
def test_complete_foundation_bootstrap_and_online_exclusion(
    tmp_path, production, provider_mode
):
    """Use real operator profiles, narrow mounts, SQL identities and native inodes."""
    root = tmp_path / "seed"
    configuration, compose = seed_runtime(
        root,
        production=production,
        provider_mode="initial"
        if provider_mode in {"complete", "abort"}
        else provider_mode,
    )
    layout = RuntimeLayout(configuration)
    project = "parishkit-runtime-" + uuid4().hex
    volume = project + "-state"
    file = tmp_path / "compose.json"
    deployment = str(uuid4())
    if provider_mode in {"complete", "abort"}:
        from .runtime_setup_compose import inject_providers

        inject_providers(compose)
    # One scenario also backs up its completed setup and restores the set
    # into a fresh PostgreSQL with the image's own tools (#305): Production,
    # as the host runs it, after the wizard has filled a realistic database.
    restore = provider_mode == "complete" and production
    # Only this fixture's project, named volume and throwaway private backup
    # key are removed, whatever the outcome, so a timed-out case cannot leave
    # networks that fail the next one (#2894).
    with torn_down(project, file, volumes=(volume,), private=(tmp_path / "keys",)):
        if restore:
            from .runtime_backup_restore import install_backup_key

            fingerprint = install_backup_key(
                IMAGE,
                tmp_path / "keys",
                root,
                configuration,
                # The record names the rendered Production image, but every
                # container runs IMAGE; restore-check compares migrations,
                # not image references, so the mismatch is harmless.
                recorded_image=PRODUCTION_IMAGE,
            )
        mountpoint = _fixture_volume(root, IMAGE, volume, owner=10001)
        for service in compose["services"].values():
            for mount in service["volumes"]:
                path = Path(mount["source"])
                if path.is_relative_to(configuration.paths.root):
                    mount["source"] = str(
                        mountpoint / path.relative_to(configuration.paths.root)
                    )
        file.write_text(json.dumps(compose))
        compose_run(file, project, "up", "--detach", "--wait", "postgres", "valkey")
        # Twice: a repeat must pass under the rendered source rules, which
        # accept only the operator from this profile's network (#3682).
        for command in ("database-roles", "database-roles"):
            compose_run(
                file,
                project,
                "run",
                "--rm",
                "database-provision",
                command,
                "--config",
                str(layout.service_directory / "database-provision.yaml"),
                "--confirm-deployment",
                deployment,
            )
        for phase in ("prepare", "import"):
            if phase == "import":
                compose_run(
                    file, project, "run", "--rm", "migration", timeout=MIGRATION_LIMIT
                )
                policy_command = (
                    "exec",
                    "-T",
                    "postgres",
                    "psql",
                    "-U",
                    "pk_stewardship_operator",
                    "-d",
                    configuration.postgres.name,
                    "-Atc",
                    "SELECT capacity,version FROM stewardship_download_policy "
                    "WHERE id=1",
                )
                first_policy = compose_run(
                    file, project, *policy_command
                ).stdout.strip()
                assert first_policy.startswith("3|")
                compose_run(
                    file, project, "run", "--rm", "migration", timeout=MIGRATION_LIMIT
                )
                assert (
                    compose_run(file, project, *policy_command).stdout.strip()
                    == first_policy
                )
                compose_run(
                    file,
                    project,
                    "run",
                    "--rm",
                    "database-provision",
                    "database-grants",
                    "--config",
                    str(layout.service_directory / "database-provision.yaml"),
                    "--confirm-deployment",
                    deployment,
                )
            compose_run(
                file,
                project,
                "run",
                "--rm",
                "bootstrap",
                "bootstrap",
                "--config",
                str(layout.service_directory / "bootstrap.yaml"),
                "--phase",
                phase,
                "--deployment-id",
                deployment,
                "--admin-email",
                "admin@example.org",
            )
        preview = compose_run(
            file,
            project,
            "run",
            "--rm",
            "admin-recovery",
            "preview-admin-recovery",
            "--config",
            str(layout.service_directory / "admin-recovery.yaml"),
            "--confirm-deployment",
            deployment,
            "--target-email",
            "Replacement@Example.org",
        )
        proposed = json.loads(preview.stdout)["recovery_preview"]
        # Bootstrap writes users (#998), so the preview is in the users form:
        # its roles are the cumulative set the projection and the security
        # alert record, and a new user's Name defaults to the local part.
        assert proposed["form"] == "users"
        assert proposed["current_admin_rules"] == ["admin@example.org"]
        assert proposed["target_email"] == "replacement@example.org"
        assert proposed["before_roles"] == []
        assert proposed["after_roles"] == ["administrator", "ministry_leader", "staff"]
        assert proposed["name"] == "replacement"
        assert proposed["parish_name"] is None
        # No online process holds the interlock yet: this must be the configured
        # upgrade hold, not the later online/offline mutual-exclusion assertion.
        held = compose_run(
            file,
            project,
            "run",
            "--rm",
            "migration",
            check=False,
            timeout=MIGRATION_LIMIT,
        )
        assert held.returncode != 0
        assert "offline operation refused" in held.stderr
        compose_run(file, project, "up", "--detach", "web", "config-installer")
        deadline = time.monotonic() + 45
        while True:
            health = compose_run(
                file,
                project,
                "exec",
                "-T",
                "web",
                "pk-stewardship",
                "healthcheck",
                check=False,
            )
            if health.returncode == 0:
                break
            if time.monotonic() >= deadline:
                logs = compose_run(file, project, "logs", "web", "config-installer")
                probe = (
                    "import sys\nfrom pathlib import Path\n"
                    "from parishkit.stewardship.deployment import load_deployment\n"
                    "from parishkit.stewardship.runtime_web import configure_web\n"
                    "configure_web(load_deployment(Path(sys.argv[1])))\n"
                )
                diagnostic = compose_run(
                    file,
                    project,
                    "run",
                    "--rm",
                    "--entrypoint",
                    "python",
                    "web",
                    "-c",
                    probe,
                    str(layout.service_directory / "web.yaml"),
                    check=False,
                )
                pytest.fail(
                    "Synthetic runtime liveness failed: "
                    + logs.stdout
                    + diagnostic.stderr
                )
            time.sleep(0.5)
        diagnosis = compose_run(
            file,
            project,
            "exec",
            "-T",
            "web",
            "pk-stewardship",
            "health",
            "--config",
            str(layout.service_directory / "web.yaml"),
        )
        assert json.loads(diagnosis.stdout)["ready"] is True
        if provider_mode in {"initial", "complete", "abort"}:
            started = compose_run(
                file,
                project,
                "up",
                "--detach",
                "--wait",
                "--wait-timeout",
                "60",
                "worker",
                "scheduler",
                "mail-dispatch",
                timeout=90,
                check=False,
            )
            if started.returncode:
                logs = compose_run(
                    file,
                    project,
                    "logs",
                    "worker",
                    "scheduler",
                    "mail-dispatch",
                    check=False,
                )
                details = []
                for name in ("worker", "scheduler", "mail-dispatch"):
                    config_name = name
                    diagnostic = compose_run(
                        file,
                        project,
                        "run",
                        "--rm",
                        "--entrypoint",
                        "python",
                        name,
                        "-c",
                        "import sys; from pathlib import Path; "
                        "from threading import Event; "
                        "from parishkit.stewardship.deployment import load_deployment; "
                        "from parishkit.stewardship.runtime_background "
                        "import configure_background; "
                        "r=configure_background(load_deployment(Path(sys.argv[1])), "
                        "stop=Event(), heartbeat=lambda: None); r.broker.app.close()",
                        str(layout.service_directory / f"{config_name}.yaml"),
                        check=False,
                    )
                    details.append(diagnostic.stdout + diagnostic.stderr)
                pytest.fail(
                    started.stderr + logs.stdout + logs.stderr + "\n".join(details)
                )
            # The consumers start before setup with their credential
            # directories mounted but empty (#2228).
            for name, providers in (
                ("worker", "{'parishsoft','slack'}"),
                ("mail-dispatch", "{'google_workspace'}"),
            ):
                probe = compose_run(
                    file,
                    project,
                    "exec",
                    "-T",
                    name,
                    "python",
                    "-c",
                    "from pathlib import Path; import sys; "
                    "from parishkit.stewardship.deployment import load_deployment; "
                    "c=load_deployment(Path(sys.argv[1])); "
                    f"assert {providers} <= c.secrets.keys(); "
                    f"assert not any(c.secrets[n].exists() for n in {providers}); "
                    "assert Path('/tmp/stewardship-consumer/background.json')"
                    '.read_text().count(\'"deferred":["\') == 1',
                    str(layout.service_directory / f"{name}.yaml"),
                )
                assert probe.returncode == 0
        # PostgreSQL's per-login source rules (#2111): the password-free
        # check from every started service and one-shot, then real passwords
        # from the wrong sources. The worker runs only in the initial modes.
        from .runtime_source_checks import (
            check_database_sources,
            check_refused_sources,
        )

        background = provider_mode != "configured"
        running = ["web", "config-installer"]
        if background:
            running += ["worker", "scheduler", "mail-dispatch"]
        # The metrics installer starts only for the rotation below.
        check_database_sources(
            file,
            project,
            running,
            compose_run,
            stopped=("credential-installer-metrics",),
        )

        def password(name):
            """A login's synthetic password, from this fixture's seed tree."""
            path = layout.database_password(name)
            return (root / path.relative_to(configuration.paths.root)).read_text()

        check_refused_sources(
            file,
            project,
            configuration,
            password,
            "worker" if background else "config-installer",
            compose_run,
        )
        if provider_mode in {"complete", "abort"}:
            from .runtime_setup_compose import complete_setup

            complete_setup(
                file, project, configuration, mountpoint, abort=provider_mode == "abort"
            )
            if restore:
                from .runtime_backup_restore import check_backup_restore
                from .runtime_setup_compose import SETUP_PROOF

                check_backup_restore(
                    file,
                    project,
                    configuration,
                    volume,
                    deployment,
                    image=IMAGE,
                    keys=tmp_path / "keys",
                    fingerprint=fingerprint,
                    work=tmp_path / "restore",
                    invariants=SETUP_PROOF,
                )
            return
        auth_probe = compose_run(
            file,
            project,
            "exec",
            "-T",
            "web",
            "python",
            "-c",
            Path(__file__).with_name("runtime_auth_probe.py").read_text(),
            str(layout.service_directory / "web.yaml"),
        )
        assert auth_probe.stdout.strip() == "RUNTIME_AUTH_CONSUMERS_OK"
        from .runtime_health_checks import check_dependency_failure, wait_for_background

        if production:
            from .runtime_ingress_checks import check_ingress, start_ingress

            # Before Valkey is stopped (#4231).
            start_ingress(
                file, project, configuration, compose_run, background=background
            )
        check_dependency_failure(
            file, project, layout.service_directory / "web.yaml", compose_run
        )
        if provider_mode == "configured":
            # Both development and production run the real child hook. This
            # read-only probe makes no HTTP/auth calls that could create proof.
            periodic = compose_run(
                file,
                project,
                "exec",
                "-T",
                "web",
                "python",
                "-c",
                Path(__file__).with_name("runtime_periodic_auth_probe.py").read_text(),
                str(layout.service_directory / "web.yaml"),
                timeout=90,
            )
            assert periodic.stdout.strip() == "PERIODIC_AUTH_OBSERVATION_OK"
        if production:
            check_ingress(file, project, configuration, compose_run)
            # Only Production's containers restart by themselves.
            if background:
                restarts = wait_for_background(file, project, compose_run)
        cohort_probe = (
            "import json, sys\nfrom pathlib import Path\n"
            "from parishkit.stewardship.deployment import load_deployment\n"
            "from parishkit.stewardship import consumer_runtime as consumers\n"
            "value = consumers.loaded_service_receipts("
            "load_deployment(Path(sys.argv[1])))\n"
            "print(json.dumps({'targets': sorted(value), 'workers_agree': True}))\n"
        )
        from .runtime_health_checks import wait_for_consumer_cohort

        workers = wait_for_consumer_cohort(
            file,
            project,
            cohort_probe,
            layout.service_directory / "web.yaml",
            compose_run,
        )
        assert json.loads(workers.stdout) == {
            "workers_agree": True,
            "targets": [
                "django_signing",
                "family_code_mac",
                "general_encryption",
                "google_oauth",
                "metrics",
                "token_public",
            ],
        }
        # A newly launched one-off container may reopen the same files but has
        # no admitted supervisor/worker cohort, and cannot attest for the service.
        one_off_document = json.loads(file.read_text())
        for network in one_off_document["services"]["web"]["networks"].values():
            network.pop("ipv4_address", None)
        one_off_file = file.with_name("one-off.json")
        one_off_file.write_text(json.dumps(one_off_document))
        one_off = compose_run(
            one_off_file,
            project,
            "run",
            "--rm",
            "--entrypoint",
            "python",
            "web",
            "-c",
            cohort_probe,
            str(layout.service_directory / "web.yaml"),
            check=False,
        )
        assert one_off.returncode != 0
        assert "Runtime directory is unavailable" in one_off.stderr
        rotation_script = (
            Path(__file__).with_name("runtime_rotation_probe.py").read_text()
        )
        installer = "credential-installer-metrics"
        installer_configuration = str(layout.service_directory / (installer + ".yaml"))
        public = compose_run(
            file,
            project,
            "run",
            "--rm",
            "--entrypoint",
            "python",
            installer,
            "-c",
            rotation_script,
            installer_configuration,
            "public",
        )
        staged = compose_run(
            file,
            project,
            "exec",
            "-T",
            "web",
            "python",
            "-c",
            rotation_script,
            str(layout.service_directory / "web.yaml"),
            "stage",
            public.stdout.strip(),
        )
        identifier = json.loads(staged.stdout)["request_id"]
        compose_run(file, project, "up", "--detach", installer)

        def wait_for_state(expected):
            """Observe only the exact synthetic request through web's normal grants."""
            deadline = time.monotonic() + 30
            while True:
                result = compose_run(
                    file,
                    project,
                    "exec",
                    "-T",
                    "web",
                    "python",
                    "-c",
                    rotation_script,
                    str(layout.service_directory / "web.yaml"),
                    "state",
                    identifier,
                )
                state = json.loads(result.stdout)["state"]
                if state == expected:
                    return
                if time.monotonic() >= deadline:
                    logs = compose_run(file, project, "logs", installer)
                    pytest.fail(f"Synthetic rotation stayed {state}: {logs.stdout}")
                time.sleep(0.5)

        wait_for_state("awaiting_ack")
        acknowledgement = (
            "exec",
            "-T",
            "web",
            "pk-stewardship",
            "acknowledge-credential",
            "--config",
            str(layout.service_directory / "web.yaml"),
            "--request-id",
            identifier,
        )
        old_consumer = compose_run(file, project, *acknowledgement, check=False)
        assert old_consumer.returncode == 2
        assert "acknowledgement refused" in old_consumer.stderr
        # Compose stops/removes the old process namespace and remounts the new
        # credential inode. An ordinary worker reload cannot accomplish this.
        compose_run(file, project, "up", "--detach", "--force-recreate", "web")
        deadline = time.monotonic() + 30
        while True:
            result = compose_run(file, project, *acknowledgement, check=False)
            if result.returncode == 0:
                break
            if time.monotonic() >= deadline:
                from .runtime_health_checks import background_failure

                # All of it is safe to show: web's log and this command's
                # errors are fixed words and reviewed fields, never a value.
                status = compose_run(
                    file,
                    project,
                    "ps",
                    "--all",
                    "--format",
                    "{{.Status}}",
                    "web",
                    check=False,
                ).stdout.strip()
                raise background_failure(
                    file,
                    project,
                    compose_run,
                    "web",
                    f"({status}) could not acknowledge after it was recreated; "
                    f"last answer {result.returncode}: {result.stderr[-500:]}",
                )
            time.sleep(0.5)
        wait_for_state("applied")
        for live_installer in ("config-installer", installer):
            compose_run(
                file,
                project,
                "exec",
                "-T",
                live_installer,
                "pk-stewardship",
                "installer-healthcheck",
            )
        # The upgrade's step 6 (#3901): `rm` with the names of the services
        # that have a profile leaves a running one and removes a stopped one,
        # though Compose itself starts neither.
        document = json.loads(file.read_text())
        profiled = [n for n, s in document["services"].items() if "profiles" in s]
        assert installer in profiled and "web" not in profiled

        def containers():
            """The services that have a container, running or not."""
            listed = compose_run(
                file, project, "ps", "--all", "--format", "{{.Service}}", installer
            )
            return listed.stdout.split()

        compose_run(file, project, "rm", "--force", *profiled)
        assert containers() == [installer]
        compose_run(file, project, "stop", "--timeout", "10", installer)
        compose_run(file, project, "rm", "--force", *profiled)
        assert containers() == []
        if production:
            from .runtime_health_checks import check_web_crash_recovery

            check_web_crash_recovery(file, project, compose_run)
        denied = compose_run(
            file,
            project,
            "run",
            "--rm",
            "migration",
            check=False,
            timeout=MIGRATION_LIMIT,
        )
        assert denied.returncode != 0
        assert "offline operation refused" in denied.stderr
        if production and background:
            from .runtime_health_checks import check_background_stayed

            check_background_stayed(file, project, compose_run, restarts)
