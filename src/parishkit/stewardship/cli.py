"""Safe scaffold diagnostics using ParishKit's shared argument/YAML helpers."""

import json
import sys
from collections.abc import Sequence
from pathlib import Path

from parishkit.cli_arguments import add_common_arguments
from parishkit.config import ConfigError, load_yaml_config

from .arguments import StewardshipArgumentParser
from .deployment import DeploymentProfile, ServiceRole, load_deployment
from .services import healthcheck, prepare_development, run_service
from .version import VERSION

_COMMAND_OPTIONS = {
    "config-check": {"config"},
    "validate-deployment": {
        "config",
        "profile",
        "service_role",
        "public_origin",
        "runtime_root",
    },
    "service": {"profile", "service_role", "bind_all_interfaces"},
    "healthcheck": set(),
    "installer-healthcheck": set(),
    "health": {"config"},
    "load-check": {"config", "samples", "concurrency"},
    "source-form-check": {"config"},
    "engagement-backfill": {"config"},
    "runtime": {"config", "queue"},
    "acknowledge-credential": {"config", "request_id"},
    "collect-static": {"destination"},
    "provision-runtime": {"config", "image", "checkout", "bind_source_root"},
    "retarget-image": {"config", "image"},
    "upgrade-check": {"config", "confirm_deployment"},
    # PostgreSQL's per-login source rules (#2111): the password-free probe
    # from inside one service, and the reload check the upgrade runs.
    "database-sources": {"config"},
    "hba-check": {"config"},
    "prepare-development": {"runtime_root"},
    "bootstrap": {"config", "phase", "deployment_id", "admin_email"},
    "migrate": {"config", "users_upgrade_base"},
    "backup": {"config", "request", "users_upgrade_resume"},
    # The key pair is made and proved with openssl on the parish's own
    # computer (#2548); the image opens sets and checks a public key. An
    # encrypted key's passphrase comes from a prompt or a file, never an
    # option value or the environment.
    "backup-open": {"key", "input", "destination", "passphrase_file"},
    "backup-key-check": {"public_key"},
    # Compares a backup set with this image before a restore (#608).
    "restore-check": {"manifest", "dump"},
    # Compares a set's schema with this image's in a scratch database (#608).
    "restore-compare": {
        "dump",
        "scratch_host",
        "scratch_port",
        "scratch_password_file",
        "keep",
    },
    # The live database's schema, read only: its fingerprint, or what differs
    # from a given one (#3467).
    "schema-fingerprint": {"config", "expected"},
    # Tells Administrators that an update failed, from facts on stdin (#3590).
    "update-notice": {"config"},
    "smoke": {
        "config",
        "target",
        "organization_id",
        "delegated_email",
        "send_to",
        "channel_id",
        "folder_link",
        # The Member contact round trip's one chosen test Member (#528).
        "member_id",
        "confirm_member_id",
        "field",
        "send",
    },
    "database-roles": {"config", "confirm_deployment"},
    # --after-restore: pk-restore step 7 only (#235, "Restore admission").
    # --limits-only: the upgrade's connection limits before its migration (#2333).
    "database-grants": {"config", "confirm_deployment", "after_restore", "limits_only"},
    # The off-site uploader's password against a stored verifier on stdin
    # (#235); also the upgrade script's "image has the uploader" marker.
    "uploader-password-check": {"config"},
    # The off-site uploader's copy (#235): cron's five-minute pass, and the
    # upgrade's step 1 with a bounded lock wait and the step-1 set's digest.
    "upload": {"config", "wait_lock", "require_digest"},
    # The backup profile's proof that it has no route out (#235, contract):
    # the upgrade's preflight passes the network's gateway, the host's
    # listening ports, a Google API address and the Engine version.
    "egress-probe": {"gateway", "google_address", "listen", "engine_version"},
    "recover-admin": {
        "config",
        "confirm_deployment",
        "operation_id",
        "target_email",
        "confirm_email",
        "operator_name",
        "reason",
        # A new Administrator user's Name in the users form (#952).
        "name",
    },
    "preview-admin-recovery": {"config", "confirm_deployment", "target_email", "name"},
    # The one offline conversion of sign-in rules into users (#952).
    "upgrade-users": {
        "config",
        "confirm_deployment",
        "preview",
        "operation_id",
        "operator_name",
        "reason",
        "confirm_administrators",
    },
    # The one offline conversion of the digests into report emails (#1786).
    "upgrade-reports": {"config", "confirm_deployment"},
    # Ends every live Admin automation session (ADM-11); run in every restore.
    "revoke-automation-sessions": {"config", "reason"},
    # Closes the site for a restore review (#537); run in every real restore.
    "restore-begin": {"config", "backup_at", "reason"},
    # Clears System health's debug-off switch, offline (#530).
    "debug-off-clear": {"config"},
    # The local environment's fake ParishSoft service (#476); LOCAL only.
    "fake-parishsoft": {"config", "profile", "fake_config", "port"},
    "local-sign-in": {"config", "email"},
    # The local environment's campaign seeder (#476); LOCAL only.
    "local-seed": {
        "config",
        "profile",
        "step",
        "seed",
        "families",
        "anchor_date",
        "now",
        "response_scale",
        "clock_dir",
        "admin_email",
        "seeded_now",
        "due_at",
    },
    # The BG-12 rehearsal's offline report over the files `rehearse` collected.
    "local-rehearsal-report": {"input"},
    # One shard of the launch-day spike check (#392 M3); LOCAL only.
    "local-spike": {
        "profile",
        "shard",
        "shards",
        "families",
        "concurrency",
        "since",
        "wait_seconds",
        "ca_file",
    },
    # The spike check's offline report over the shard documents.
    "local-spike-report": {"input"},
}


def main(argv: Sequence[str] | None = None) -> int:
    """Dispatch explicit scaffold commands without disclosing configuration.

    Syntax validation is explicitly not deployment readiness. Do not configure
    Django, contact providers, or perform writes from syntax diagnostics.
    Service execution and new development-tree provisioning are explicit commands.

    ``pk-stewardship admin <area> <verb> …`` (the Admin automation command
    line) has its own subparser tree in ``admin_cli`` and its own options, so
    it is handed over before this flat parser sees any of them, as is
    ``pk-stewardship archive-check <file>…``, which takes file arguments,
    and ``pk-stewardship fake-parishsoft-edit <word>…`` (#1780), which
    takes command words.
    """
    arguments = list(sys.argv[1:] if argv is None else argv)
    if arguments[:1] == ["admin"]:
        from .admin_cli import main as admin_main

        return admin_main(arguments[1:])
    if arguments[:1] == ["archive-check"]:
        # Takes file arguments, which the flat parser below has no place
        # for; it needs no configuration, database or session (#1018).
        from .archive.check import main as archive_check_main

        return archive_check_main(arguments[1:])
    if arguments[:1] == ["fake-parishsoft-edit"]:
        # pk-local only in effect: it rewrites the fake ParishSoft's
        # configuration document from stdin to stdout and opens nothing.
        from .local.fake_edits import execute as fake_edit_main

        return fake_edit_main(arguments[1:])
    parser = StewardshipArgumentParser(
        "pk-stewardship",
        description="Stewardship application commands",
        error_hints={
            "command": "invalid command; choose "
            + ", ".join(
                [
                    *_COMMAND_OPTIONS,
                    "admin (first word only)",
                    "archive-check (first word only)",
                    "fake-parishsoft-edit (first word only)",
                ]
            ),
            "--profile": "--profile requires a valid value; choose "
            + ", ".join(DeploymentProfile),
            "--service-role": "--service-role requires a valid value; choose "
            + ", ".join(ServiceRole),
            "--config": "--config requires a configuration file path (value redacted)",
            "--public-origin": "--public-origin requires a URL (value redacted)",
            "--runtime-root": "--runtime-root requires a path (value redacted)",
            "--email": "--email requires an email address (value redacted)",
            "--version": "--version does not accept a value",
            "--bind-all-interfaces": "--bind-all-interfaces does not accept a value",
        },
    )
    add_common_arguments(parser, options="config")
    parser.add_argument("--version", action="store_true")
    parser.add_argument(
        "command",
        nargs="?",
        choices=list(_COMMAND_OPTIONS),
    )
    parser.add_argument("--profile", choices=list(DeploymentProfile))
    parser.add_argument("--service-role", choices=list(ServiceRole))
    parser.add_argument("--public-origin")
    parser.add_argument("--runtime-root")
    parser.add_argument("--destination")
    parser.add_argument("--image")
    parser.add_argument("--checkout")
    parser.add_argument("--bind-source-root")
    parser.add_argument("--phase", choices=["prepare", "import"])
    # Internal: the worker process starts its source-queue sibling with
    # "source", and mail dispatch its second mail consumer with "mail".
    parser.add_argument("--queue", choices=["source", "mail"])
    for option in (
        "deployment-id",
        "admin-email",
        "confirm-deployment",
        "operation-id",
        "target-email",
        "confirm-email",
        "operator-name",
        "reason",
        "request-id",
        "key",
        "input",
        "target",
        "organization-id",
        "delegated-email",
        "send-to",
        "channel-id",
        "folder-link",
        "member-id",
        "confirm-member-id",
        "field",
        "samples",
        "concurrency",
        "fake-config",
        "port",
        "email",
        "step",
        "seed",
        "families",
        "anchor-date",
        "now",
        "response-scale",
        "clock-dir",
        "seeded-now",
        "due-at",
        "manifest",
        "dump",
        "expected",
        "scratch-host",
        "scratch-port",
        "scratch-password-file",
        "shard",
        "shards",
        "since",
        "wait-seconds",
        "ca-file",
        "backup-at",
        "after-restore",
        "wait-lock",
        "require-digest",
        "gateway",
        "google-address",
        "listen",
        "engine-version",
        "confirm-administrators",
        "name",
        "passphrase-file",
        "public-key",
    ):
        parser.add_argument("--" + option)
    parser.add_argument(
        "--send",
        action="store_true",
        default=None,
        help=(
            "smoke only: post the one fixed Slack message, copy the newest "
            "backup set to the Drive folder, or round-trip one test Member's "
            "contact field, after a valid check"
        ),
    )
    parser.add_argument(
        "--limits-only",
        action="store_true",
        default=None,
        help=(
            "database-grants only: set the logins' connection limits to this "
            "release's and grant nothing (the upgrade runs it before migrating)"
        ),
    )
    parser.add_argument(
        "--preview",
        action="store_true",
        default=None,
        help="upgrade-users only: print what the conversion would do, change nothing",
    )
    parser.add_argument(
        "--users-upgrade-base",
        action="store_true",
        default=None,
        help=(
            "migrate only: stop before the users swap, so database-grants and "
            "upgrade-users can run before the full migration (#952)"
        ),
    )
    parser.add_argument(
        "--users-upgrade-resume",
        action="store_true",
        default=None,
        help=(
            "backup only: when a users upgrade's base migration stopped "
            "partway, report the run's recent pre-upgrade backup instead (#952)"
        ),
    )
    parser.add_argument(
        "--keep",
        action="store_true",
        default=None,
        help="restore-compare only: keep the scratch databases afterwards",
    )
    parser.add_argument(
        "--request",
        action="store_true",
        default=None,
        help=(
            "backup only: the five-minute poll for a backup an Administrator "
            "requested; silent when none is waiting"
        ),
    )
    parser.add_argument(
        "--bind-all-interfaces",
        action="store_true",
        default=None,
        help="development web only: listen on every interface (container opt-in)",
    )
    args = parser.parse_args(argv)
    supplied = {
        name
        for name, value in vars(args).items()
        if name not in {"command", "version"} and value is not None
    }
    if args.version:
        if args.command is not None or supplied:
            parser.usage_error("--version must be used alone")
        print(f"pk-stewardship {VERSION}")
        return 0
    if args.command is None:
        if supplied:
            parser.usage_error("options require a command")
        parser.print_help()
        return 2
    unsupported = supplied - _COMMAND_OPTIONS[args.command]
    if unsupported:
        # Check before any filesystem, network, or process operation. Report
        # option names only: the values may contain credential paths or URLs.
        names = ", ".join("--" + name.replace("_", "-") for name in sorted(unsupported))
        parser.usage_error(f"options not supported by {args.command}: {names}")
    if args.command in {
        "bootstrap",
        "migrate",
        "recover-admin",
        "preview-admin-recovery",
        "upgrade-users",
        "upgrade-reports",
        "revoke-automation-sessions",
        "restore-begin",
        "debug-off-clear",
        "database-roles",
        "database-grants",
    }:
        from .operator_commands import execute_operator

        return execute_operator(args)
    if args.command == "runtime":
        from .runtime_process import execute_runtime

        return execute_runtime(args)
    if args.command == "acknowledge-credential":
        from .credential_runtime import execute_acknowledgement

        return execute_acknowledgement(args)
    if args.command == "health":
        from .runtime_diagnostics import execute_health

        return execute_health(args)
    if args.command == "load-check":
        from .load_check import execute_load_check

        return execute_load_check(args)
    if args.command == "source-form-check":
        from .source_form_check import execute_source_form_check

        return execute_source_form_check(args)
    if args.command == "engagement-backfill":
        from .engagement_backfill import execute_engagement_backfill

        return execute_engagement_backfill(args)
    if args.command in {"backup", "backup-open", "backup-key-check"}:
        from .backup_commands import execute_backup_command

        return execute_backup_command(args)
    if args.command == "restore-check":
        from .restore_check import execute_restore_check

        return execute_restore_check(args)
    if args.command == "restore-compare":
        from .restore_compare import execute_restore_compare

        return execute_restore_compare(args)
    if args.command == "schema-fingerprint":
        from .schema_read import execute_schema_fingerprint

        return execute_schema_fingerprint(args)
    if args.command == "update-notice":
        from .update_notice import execute_update_notice

        return execute_update_notice(args)
    if args.command == "smoke":
        from .smoke import execute_smoke

        return execute_smoke(args)
    if args.command == "fake-parishsoft":
        from .local.fake_parishsoft import execute_fake_parishsoft

        return execute_fake_parishsoft(args)
    if args.command == "local-sign-in":
        from .accounts.local_sign_in import execute_local_sign_in

        for name in ("config", "email"):
            if getattr(args, name) is None:
                parser.usage_error(f"local-sign-in requires --{name}")
        return execute_local_sign_in(args)
    if args.command == "local-seed":
        from .local.seeder import execute_local_seed

        return execute_local_seed(args)
    if args.command == "local-rehearsal-report":
        from .local.rehearsal_report import execute_rehearsal_report

        if args.input is None:
            parser.usage_error("local-rehearsal-report requires --input")
        return execute_rehearsal_report(args.input)
    if args.command == "local-spike":
        from .local.spike import execute_spike

        return execute_spike(args)
    if args.command == "local-spike-report":
        from .local.spike import execute_spike_report

        if args.input is None:
            parser.usage_error("local-spike-report requires --input")
        return execute_spike_report(args.input)
    if args.command == "collect-static":
        from .static_assets import collect_static

        try:
            if args.destination is None:
                raise ConfigError("An explicit static destination is required.")
            result = collect_static(args.destination)
        except Exception:
            print(
                "ERROR: static collection refused or failed; use a fresh process "
                "and an empty owner-only destination",
                file=sys.stderr,
            )
            return 2
        print(json.dumps(result, sort_keys=True))
        return 0
    if args.command == "provision-runtime":
        from .runtime_provisioning import provision_runtime

        try:
            if args.config is None or args.image is None:
                raise ConfigError(
                    "Explicit deployment configuration and image required."
                )
            result = provision_runtime(
                load_deployment(args.config),
                image=args.image,
                checkout=Path(args.checkout) if args.checkout is not None else None,
                bind_source_root=Path(args.bind_source_root)
                if args.bind_source_root is not None
                else None,
            )
        except Exception:
            print(
                "ERROR: runtime provisioning refused or interrupted; use empty "
                "owner-only targets or resume the exact original inputs",
                file=sys.stderr,
            )
            return 2
        print(json.dumps(result, sort_keys=True))
        return 0
    if args.command == "retarget-image":
        from .runtime_retarget import retarget_image

        # The upgrade path for a provisioned root: only the image may change.
        # Like provisioning, refusals stay generic so no private input or
        # configuration detail reaches the console.
        try:
            if args.config is None or args.image is None:
                raise ConfigError(
                    "Explicit deployment configuration and image required."
                )
            result = retarget_image(load_deployment(args.config), image=args.image)
        except Exception:
            print(
                "ERROR: image retarget refused; stop online services, keep the "
                "recorded deployment inputs and use an approved image",
                file=sys.stderr,
            )
            return 2
        print(json.dumps(result, sort_keys=True))
        return 0
    if args.command == "upgrade-check":
        from .operator_commands import _uuid
        from .upgrade_check import (
            BackupKeyRefused,
            YamlChanged,
            require_backup_key,
            require_recorded_yaml,
            upgrade_noop_query,
        )

        # Prints the read-only query an upgrade runs as the database
        # superuser, once the online services are stopped, to learn whether
        # this image's migration and grants would change nothing. Rendering
        # it opens no database, so it runs before anything stops. It first
        # refuses a deployment YAML that retarget-image would refuse later,
        # with the site down (#4181; first of all, since a changed path would
        # also hide the key), then an upgrade that would leave no backup key
        # this release reads (#2548), each with its own line, so the run
        # stops unchanged. A note that the YAML could not be compared comes
        # last: the updater's reason keeps only the start of what is said,
        # which must be the error.
        note = None
        try:
            if args.config is None:
                raise ConfigError("Explicit deployment configuration required.")
            configuration = load_deployment(args.config)
            deployment = _uuid(args.confirm_deployment)
            note = require_recorded_yaml(configuration)
            require_backup_key(configuration)
            query = upgrade_noop_query(configuration, deployment)
        except YamlChanged as error:
            print(f"ERROR: {error}", file=sys.stderr)
            return 2
        except BackupKeyRefused as error:
            print(f"ERROR: upgrade refused: {error}", file=sys.stderr)
            return 2
        except Exception:
            print(
                "ERROR: upgrade check unavailable; run migration and grants",
                file=sys.stderr,
            )
            return 2
        finally:
            if note:
                print(note, file=sys.stderr)
        print(query, end="")
        return 0
    if args.command in {"database-sources", "hba-check"}:
        from .database_sources import execute

        return execute(args)
    if args.command == "uploader-password-check":
        from .uploader_password import execute_password_check

        return execute_password_check(args)
    if args.command == "upload":
        from .uploader_commands import execute_upload

        return execute_upload(args)
    if args.command == "egress-probe":
        from .egress_probe import execute as execute_egress_probe

        return execute_egress_probe(args)
    if args.command == "service":
        if args.bind_all_interfaces and (
            args.profile != DeploymentProfile.DEVELOPMENT
            or args.service_role != ServiceRole.WEB
        ):
            parser.usage_error(
                "--bind-all-interfaces requires --profile development "
                "and --service-role web"
            )
        return run_service(
            args.profile,
            args.service_role,
            bind_all_interfaces=args.bind_all_interfaces is True,
        )
    if args.command == "healthcheck":
        return healthcheck()
    if args.command == "installer-healthcheck":
        from .installer_health import healthcheck as installer_healthcheck

        return installer_healthcheck()
    if args.command == "prepare-development":
        if args.runtime_root is None:
            parser.usage_error(
                "prepare-development requires an explicit --runtime-root"
            )
        try:
            root = Path(args.runtime_root).expanduser().absolute()
        except (OSError, ValueError, RuntimeError):
            print(
                "ERROR: runtime path cannot be resolved; no existing data was replaced",
                file=sys.stderr,
            )
            return 2
        try:
            prepare_development(root)
        except OSError:
            print(
                "ERROR: use a new writable runtime directory with an existing parent; "
                "no existing data was replaced",
                file=sys.stderr,
            )
            return 2
        print("Created local scaffold storage; application bootstrap is still required")
        return 0
    if args.command == "validate-deployment":
        overrides = {
            key: value
            for key, value in {
                "PARISHKIT_STEWARDSHIP_PROFILE": args.profile,
                "PARISHKIT_STEWARDSHIP_SERVICE_ROLE": args.service_role,
                "PARISHKIT_STEWARDSHIP_PUBLIC_ORIGIN": args.public_origin,
                "PARISHKIT_ROOT": args.runtime_root,
            }.items()
            if value is not None
        }
        try:
            load_deployment(args.config, overrides=overrides)
        except ConfigError:
            print("ERROR: deployment configuration is invalid", file=sys.stderr)
            return 2
        print(json.dumps({"deployment_syntax_valid": True, "startup_validated": False}))
        return 0
    if args.config is None:
        parser.usage_error("config-check requires --config")
    try:
        load_yaml_config(args.config, required=True, reject_duplicate_keys=True)
    except (ConfigError, OSError, UnicodeError):
        # YAML parser errors can embed source lines containing secret values.
        print("ERROR: configuration must be a readable YAML mapping", file=sys.stderr)
        return 2
    print(json.dumps({"yaml_mapping_valid": True, "deployment_validated": False}))
    return 0
