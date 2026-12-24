"""Explicit offline commands, never available through web or background queues."""

import json
import logging
import secrets
from importlib import import_module
from uuid import UUID, uuid4

from parishkit.config import ConfigError

from .deployment import ServiceRole, load_deployment
from .offline_boundaries import admit_offline_service
from .runtime_paths import RuntimeLayout
from .startup_interlock import StartupLease


def configure_operator_database(configuration):
    """Configure Django once for a non-HTTP process with no provider/session runtime."""
    import django
    from django.conf import settings

    from .runtime_database import database_settings, profile_settings

    if settings.configured:
        raise ConfigError("Operator startup requires a fresh process.")
    base = import_module("parishkit.stewardship.settings.base")
    values = {key: getattr(base, key) for key in dir(base) if key.isupper()}
    values.update(
        SECRET_KEY=secrets.token_urlsafe(48),
        DATABASES={"default": database_settings(configuration)},
        STEWARDSHIP_OPERATIONAL_POLICY=configuration.operational_alerts,
        **profile_settings(configuration),
    )
    settings.configure(**values)
    django.setup()


def _uuid(value):
    """Reject missing/noncanonical confirmations without echoing private input."""
    try:
        result = UUID(value)
        if str(result) != value:
            raise ValueError
        return result
    except (ValueError, TypeError, AttributeError):
        raise ConfigError("An explicit canonical UUID is required.") from None


def bootstrap_command(configuration, *, phase, deployment_id, admin_email):
    """Run one phase under the bootstrap-only kernel and lifecycle boundary."""
    from .bootstrap import (
        BootstrapIdentity,
        materialize_initial_files,
        provision_initial_files,
    )

    if admit_offline_service(configuration) is not ServiceRole.BOOTSTRAP:
        raise ConfigError("Bootstrap requires its explicit operator profile.")
    identity = BootstrapIdentity(_uuid(deployment_id), admin_email)
    if phase == "prepare":
        version = provision_initial_files(configuration, identity)
    elif phase == "import":
        from .runtime_database import admit_offline_database

        configure_operator_database(configuration)
        admit_offline_database(configuration)
        version = materialize_initial_files(configuration, identity)
    else:
        raise ConfigError("An explicit bootstrap phase is required.")
    return {
        "bootstrap_phase": phase,
        "configuration_version": str(version.version_id),
        "completed": True,
        "setup_complete": False,
    }


def migrate_command(configuration, *, users_upgrade_base=False):
    """Run first-deployment migrations once, never race online or imply upgrade safety.

    Configured-deployment upgrades remain held until OPS-05 supplies verified
    backup evidence; directly invoking migrate must not bypass that future owner.

    ``users_upgrade_base`` (#952 slice 4) applies every pending migration
    except the users swap and what depends on it: the base on which
    database-grants and the offline ``upgrade-users`` conversion run before
    the full migration, whose swap refuses an unconverted configuration.
    """
    from django.core.management import call_command
    from django.db import connection
    from django.db.migrations.loader import MigrationLoader

    if admit_offline_service(configuration) is not ServiceRole.MIGRATION:
        raise ConfigError("Migrations require their explicit operator profile.")
    with StartupLease(RuntimeLayout(configuration).interlock, offline=True) as lease:
        configure_operator_database(configuration)
        from .database_provisioning import isolation_drift, migration_exemption

        with connection.cursor() as cursor:
            # The migration login has no runtime admission, so it is checked
            # here for the isolation drift every runtime login's admission
            # refuses; it owns the schema, so ownership alone is waived.
            cursor.execute(
                "SELECT current_user,session_user,rolsuper,rolbypassrls,rolcreatedb,"
                "rolcreaterole,rolreplication,rolinherit,"
                f"{isolation_drift(migration_exemption(ServiceRole.MIGRATION))} "
                "FROM pg_roles r WHERE rolname=current_user"
            )
            row = cursor.fetchone()
            if (
                row is None
                or row[:2] != ("pk_stewardship_migration",) * 2
                or any(row[2:])
            ):
                raise ConfigError(
                    "Migrations require their isolated schema-owner login."
                )
            cursor.execute(
                "SELECT to_regclass('public.stewardship_system_configuration')"
            )
            if cursor.fetchone()[0] is not None:
                cursor.execute(
                    "SELECT EXISTS(SELECT 1 FROM "
                    "public.stewardship_system_configuration)"
                )
                from .backup import require_recent_backup

                # The v1 reduction of the deferred upgrade admission: a
                # configured deployment migrates only behind a recent backup.
                if cursor.fetchone()[0]:
                    require_recent_backup(cursor)
        from .runtime_database import require_role_capacity

        require_role_capacity(configuration)
        loader = MigrationLoader(connection)
        loader.check_consistent_history(connection)
        if set(loader.applied_migrations) - set(loader.disk_migrations):
            raise ConfigError("This application cannot migrate a newer database.")
        lease.check()
        if users_upgrade_base:
            for app, name in users_upgrade_targets(loader):
                call_command("migrate", app, name, interactive=False, verbosity=0)
        else:
            call_command("migrate", interactive=False, verbosity=0)
        lease.check()
        from .runtime_database import require_current_schema

        require_current_schema(users_swap_pending=users_upgrade_base)
        # This command has proved there is no configured deployment and holds
        # offline exclusion. Establish the selected initial budget through the
        # existing version/active-download SQL guard, never by disabling it.
        capacity = configuration.runtime_budget.download_capacity
        with connection.cursor() as cursor:
            cursor.execute(
                "UPDATE public.stewardship_download_policy "
                "SET capacity=%s,version=version+1 WHERE id=1 AND capacity<>%s",
                [capacity, capacity],
            )
            cursor.execute(
                "SELECT capacity FROM public.stewardship_download_policy WHERE id=1"
            )
            if cursor.fetchone() != (capacity,):
                raise ConfigError("Initial download capacity was not established.")
        connection.close()
    return {"migrations_current": True}


def users_upgrade_targets(loader):
    """The per-app migrate targets that stop just before the users swap (#952).

    Each app's leaf is its target, unless the leaf is the users swap or
    depends on it; then the target is that app's newest migration outside
    the swap's closure, and an app with none is left alone. A target never
    unapplies anything: once the swap is applied (a repeated upgrade), or
    when this image has no swap, every leaf is the target, which is the full
    migration. Before that, nothing in the swap's closure can be applied.

    Walking back from a leaf follows the one same-app parent of each
    migration in the closure. A merge migration there has two or more, and
    ``migrate APP NAME`` takes one target per app, so no single target
    applies every branch outside the closure: that graph is refused rather
    than a branch silently left pending.
    """
    from .runtime_database import USERS_SWAP, users_swap_closure

    graph = loader.graph
    closure = (
        set()
        if USERS_SWAP in loader.applied_migrations
        else (users_swap_closure(graph))
    )
    targets = []
    for node in sorted(graph.leaf_nodes()):
        while node is not None and node in closure:
            parents = [key for key in graph.node_map[node].parents if key[0] == node[0]]
            if len(parents) > 1:
                raise ConfigError(
                    f"Migration {node[0]}.{node[1]} is the users swap or depends "
                    "on it and merges several of its app's migrations; the users "
                    "upgrade's base has no single target for that app."
                )
            node = parents[0] if parents else None
        if node is not None:
            targets.append(node)
    return targets


def recover_admin_command(
    configuration,
    *,
    deployment_id,
    operation_id,
    target_email,
    confirmed_email,
    operator_name,
    reason,
    name=None,
):
    """Apply only explicit additive recovery, retaining the ordinary Google login.

    ``name`` is a new Administrator user's Name in the users form (#952);
    without it the Name is the address's local part.
    """
    from .accounts.authority import AuthorityStore
    from .accounts.configuration_schema import validate_sections

    if admit_offline_service(configuration) is not ServiceRole.ADMIN_RECOVERY:
        raise ConfigError("Admin recovery requires its explicit operator profile.")
    configure_operator_database(configuration)
    from .accounts.operator_recovery import recover_admin
    from .runtime_database import admit_offline_database

    # Recovery also runs with only the users swap pending (#952 slice 4).
    admit_offline_database(configuration, users_swap_pending=True)
    store = AuthorityStore(configuration.paths["authority"], validate_sections)
    result = recover_admin(
        store,
        deployment_id=_uuid(deployment_id),
        operation_id=_uuid(operation_id),
        target_email=target_email,
        confirmed_email=confirmed_email,
        operator_name=operator_name,
        reason=reason,
        name=name,
        correlation_id=uuid4(),
        offline_interlock=lambda: StartupLease(
            RuntimeLayout(configuration).interlock, offline=True
        ),
        before_apply=lambda preview: print(
            json.dumps({"recovery_preview": preview}, sort_keys=True)
        ),
    )
    if result.state != "applied":
        raise ConfigError("Admin recovery did not reach an applied durable receipt.")
    return {
        "recovery_applied": True,
        "operation_id": operation_id,
        "ordinary_google_login_required": True,
    }


def preview_recovery_command(configuration, *, deployment_id, target_email, name=None):
    """Display coherent current rules and the exact proposed change without writing.

    A manifest left ahead of the database by a recorded activation refusal,
    or by a users upgrade interrupted before it activated, is not
    incoherence the operator must resolve first: recovery itself selects the
    base again before it begins, so the preview shows that base rather than
    refusing (#952). ``name`` previews a new Administrator
    user's Name in the users form.
    """
    if admit_offline_service(configuration) is not ServiceRole.ADMIN_RECOVERY:
        raise ConfigError("Recovery preview requires its explicit operator profile.")
    with StartupLease(RuntimeLayout(configuration).interlock, offline=True):
        configure_operator_database(configuration)
        from .accounts.authority import AuthorityStore
        from .accounts.configuration_schema import validate_sections
        from .accounts.operator_recovery import recovery_preview, recovery_runtime
        from .accounts.request_admission import intake_base
        from .runtime_database import admit_offline_database

        admit_offline_database(configuration, users_swap_pending=True)
        runtime = recovery_runtime(
            AuthorityStore(configuration.paths["authority"], validate_sections)
        )
        if runtime.pk != _uuid(deployment_id):
            raise ConfigError("The confirmed deployment does not match.")
        _, version = intake_base(runtime.active_configuration.digest)
        return {
            "recovery_preview": recovery_preview(
                version, runtime.pk, target_email, name=name
            )
        }


def upgrade_users_command(
    configuration,
    *,
    deployment_id,
    preview,
    operation_id=None,
    operator_name=None,
    reason=None,
    confirmed_administrators=None,
):
    """Preview, or convert once, the sign-in rules into users (#952), offline.

    The preview changes nothing. The conversion needs a named operator and
    reason, a new operation ID (a repeat resumes it) and the exact list of
    Administrators the preview shows, comma-separated; the preview is printed
    first. It runs on the schema `migrate --users-upgrade-base` leaves, before
    the users swap, as well as on a current one.
    """
    if admit_offline_service(configuration) is not ServiceRole.ADMIN_RECOVERY:
        raise ConfigError("The users upgrade requires the admin-recovery profile.")
    if preview:
        if any(
            value is not None
            for value in (operation_id, operator_name, reason, confirmed_administrators)
        ):
            raise ConfigError("The upgrade preview takes no conversion inputs.")
        with StartupLease(RuntimeLayout(configuration).interlock, offline=True):
            configure_operator_database(configuration)
            from .accounts.authority import AuthorityStore
            from .accounts.configuration_schema import validate_sections
            from .accounts.request_admission import intake_base
            from .accounts.users_upgrade import upgrade_preview, upgrade_runtime
            from .runtime_database import admit_offline_database

            admit_offline_database(
                configuration, users_upgrade=True, users_swap_pending=True
            )
            runtime = upgrade_runtime(
                AuthorityStore(configuration.paths["authority"], validate_sections)
            )
            if runtime.pk != _uuid(deployment_id):
                raise ConfigError("The confirmed deployment does not match.")
            _, version = intake_base(runtime.active_configuration.digest)
            return {"users_upgrade_preview": upgrade_preview(version)}
    if not isinstance(confirmed_administrators, str):
        raise ConfigError("Confirm the Administrators the upgrade keeps.")
    configure_operator_database(configuration)
    from .accounts.authority import AuthorityStore
    from .accounts.configuration_schema import validate_sections
    from .accounts.users_upgrade import upgrade_users
    from .runtime_database import admit_offline_database

    admit_offline_database(configuration, users_upgrade=True, users_swap_pending=True)
    result = upgrade_users(
        AuthorityStore(configuration.paths["authority"], validate_sections),
        deployment_id=_uuid(deployment_id),
        operation_id=_uuid(operation_id),
        operator_name=operator_name,
        reason=reason,
        confirmed_administrators=[
            address.strip() for address in confirmed_administrators.split(",")
        ],
        correlation_id=uuid4(),
        offline_interlock=lambda: StartupLease(
            RuntimeLayout(configuration).interlock, offline=True
        ),
        before_apply=lambda plan: print(
            json.dumps({"users_upgrade_preview": plan}, sort_keys=True)
        ),
    )
    if result is None:
        return {"users_upgrade_applied": False, "already_users": True}
    if result.state != "applied":
        raise ConfigError("The users upgrade did not reach an applied receipt.")
    return {"users_upgrade_applied": True, "operation_id": operation_id}


def upgrade_reports_command(configuration, *, deployment_id):
    """Convert the Daily and Weekly digests into report emails once, offline (#1786).

    No operator inputs: the conversion is fixed by the report-emails spec and
    recorded as the system's, reason "#1786 conversion". It runs after the
    release's migrations and grants; a repeat resumes an unfinished run and
    a converted configuration is left alone.
    """
    if admit_offline_service(configuration) is not ServiceRole.ADMIN_RECOVERY:
        raise ConfigError("The report conversion requires the admin-recovery profile.")
    configure_operator_database(configuration)
    from .accounts.authority import AuthorityStore
    from .accounts.configuration_schema import validate_sections
    from .accounts.reports_upgrade import upgrade_reports
    from .runtime_database import admit_offline_database

    admit_offline_database(configuration)
    result = upgrade_reports(
        AuthorityStore(configuration.paths["authority"], validate_sections),
        deployment_id=_uuid(deployment_id),
        correlation_id=uuid4(),
        offline_interlock=lambda: StartupLease(
            RuntimeLayout(configuration).interlock, offline=True
        ),
    )
    if result is None:
        return {"reports_upgrade_applied": False, "already_reports": True}
    if result.state != "applied":
        raise ConfigError("The report conversion did not reach an applied receipt.")
    return {"reports_upgrade_applied": True}


def revoke_automation_command(configuration, *, reason):
    """End every live Admin automation session, offline (restore or operator).

    Runs as the offline admin-recovery login, with every online service
    stopped, after a restored database and before ``web`` starts (see the
    Admin automation specification, "Session rules"). ``reason`` is
    ``restore`` or ``revoked_by_operator``. Prints only a count.
    """
    if reason not in {"restore", "revoked_by_operator"}:
        raise ConfigError("The reason is restore or revoked_by_operator.")
    if admit_offline_service(configuration) is not ServiceRole.ADMIN_RECOVERY:
        raise ConfigError("Revocation requires the admin-recovery profile.")
    with StartupLease(RuntimeLayout(configuration).interlock, offline=True):
        configure_operator_database(configuration)
        from django.db import connection

        from .accounts.automation_sessions import revoke_all_offline
        from .runtime_database import admit_offline_database

        try:
            admit_offline_database(configuration)
            count = revoke_all_offline(reason, correlation_id=uuid4())
        finally:
            connection.close()
    return {"automation_sessions_revoked": count, "end_reason": reason}


def debug_off_clear_command(configuration):
    """Clear System health's debug-off switch, as the admin-recovery login (#530).

    The switch turns debug logging off in every process until it is
    cleared; clearing lets processes started with the setting log in debug
    form again. Run with every online service stopped (the offline lease),
    then start them again. The clear runs only through
    ``stewardship_debug_off_clear_v2()``, which only this login may execute,
    and records ``cleared_by`` "operator" on the switch. In the same
    transaction it records ``debug_logging_allowed`` with actor kind
    ``operator``, as ``revoke-automation-sessions`` records its endings,
    naming the cleared switch as its subject (the definer returns its id,
    since this login cannot read the switch table; #1229). Prints whether a
    set switch was cleared; clearing when none is set changes nothing and
    records nothing.
    """
    if admit_offline_service(configuration) is not ServiceRole.ADMIN_RECOVERY:
        raise ConfigError(
            "Clearing the debug-off switch requires the admin-recovery profile."
        )
    with StartupLease(RuntimeLayout(configuration).interlock, offline=True):
        configure_operator_database(configuration)
        from django.db import connection, transaction

        from .audit.schemas import Action, Outcome
        from .audit.services import record_operator_action
        from .runtime_database import admit_offline_database
        from .runtime_grants import DEBUG_OFF_CLEAR_FUNCTION

        try:
            admit_offline_database(configuration)
            with transaction.atomic(), connection.cursor() as cursor:
                # Admission keeps admin recovery's definers optional, so it
                # works before database-grants; this one is required here.
                cursor.execute(
                    "SELECT coalesce(has_function_privilege("
                    "to_regprocedure(%s),'EXECUTE'),false)",
                    [f"public.{DEBUG_OFF_CLEAR_FUNCTION}"],
                )
                if not cursor.fetchone()[0]:
                    raise ConfigError(
                        "Clearing the debug-off switch needs its database "
                        "function grant; run database-grants after migrating."
                    )
                cursor.execute(f"SELECT public.{DEBUG_OFF_CLEAR_FUNCTION}")
                # The cleared switch's id, or None when none was set.
                cleared = cursor.fetchone()[0]
                if cleared is not None:
                    record_operator_action(
                        Action.DEBUG_LOGGING_ALLOWED,
                        correlation_id=uuid4(),
                        subject_id=cleared,
                        context={"outcome": Outcome.SUCCEEDED},
                    )
        finally:
            connection.close()
    return {"debug_off_cleared": cleared is not None}


def parse_backup_time(value):
    """Read the restored backup's time: its set's name or an ISO 8601 instant.

    A set is named for its start in UTC (``20261007T020000Z``); an ISO 8601
    value must carry its offset, so a local time is never guessed.
    """
    from datetime import UTC, datetime

    if not isinstance(value, str):
        raise ConfigError("--backup-at is required (the backup set's name).")
    try:
        if len(value) == 16 and value.endswith("Z") and value[8] == "T":
            return datetime.strptime(value, "%Y%m%dT%H%M%SZ").replace(tzinfo=UTC)
        instant = datetime.fromisoformat(value)
    except ValueError:
        raise ConfigError("--backup-at must be a set name or ISO 8601 time.") from None
    if instant.tzinfo is None:
        raise ConfigError("--backup-at needs a UTC offset or a trailing Z.")
    return instant


def restore_begin_command(configuration, *, backup_at, reason):
    """Close the site for a restore review (#537), as the admin-recovery login.

    Run after the database is restored and before web starts. Family access,
    Family mail and ordinary background work stay stopped until an
    Administrator releases the site from the Restore review page. Every
    restored Admin and Family session and pending sign-in ends (#3727). No
    Family code or link changes. Prints the new review's id and the backup time.
    Re-running it for the backup whose review is open changes nothing and
    reports that review as already open (#799).
    """
    instant = parse_backup_time(backup_at)
    if admit_offline_service(configuration) is not ServiceRole.ADMIN_RECOVERY:
        raise ConfigError("A restore review starts from the admin-recovery profile.")
    with StartupLease(RuntimeLayout(configuration).interlock, offline=True):
        configure_operator_database(configuration)
        from django.db import connection

        from .campaigns.restore_review import begin_review
        from .runtime_database import admit_offline_database

        try:
            admit_offline_database(configuration)
            review = begin_review(
                backup_at=instant,
                reason=reason or "restore",
                correlation_id=uuid4(),
            )
        finally:
            connection.close()
    return {
        "restore_review_started": review.started,
        "restore_review_already_open": not review.started,
        "restore_id": str(review.restore_id),
        "backup_at": review.backup_at.isoformat(),
    }


def _failure_summary(error):
    """Name an operator failure without any value it may carry.

    The exception's class and, for a database error (or one raised from
    it, as Django wraps psycopg's), its SQLSTATE say what failed. Neither
    ``str(error)`` nor a PostgreSQL DETAIL is printed, since they can hold
    parameter or row values such as addresses. A ConfigError's message is
    a reviewed sentence, so it is shown whole.
    """
    summary = type(error).__name__
    if isinstance(error, ConfigError):
        summary += f": {error}"
    sqlstate = getattr(error.__cause__ or error, "sqlstate", None)
    if sqlstate:
        summary += f" (SQLSTATE {sqlstate})"
    return summary


def execute_operator(args):
    """Report reviewed status fields only; arbitrary exception messages stay private."""
    import sys

    try:
        if args.config is None:
            raise ConfigError("An explicit operator configuration file is required.")
        configuration = load_deployment(args.config)
        if args.command == "bootstrap":
            result = bootstrap_command(
                configuration,
                phase=args.phase,
                deployment_id=args.deployment_id,
                admin_email=args.admin_email,
            )
        elif args.command == "migrate":
            result = migrate_command(
                configuration, users_upgrade_base=bool(args.users_upgrade_base)
            )
        elif args.command in {"database-roles", "database-grants"}:
            from .database_provisioning import provision_grants, provision_roles

            if (
                admit_offline_service(configuration)
                is not ServiceRole.DATABASE_PROVISION
            ):
                raise ConfigError(
                    "SQL provisioning requires its operator-only profile."
                )
            with StartupLease(RuntimeLayout(configuration).interlock, offline=True):
                configure_operator_database(configuration)
                if args.command == "database-roles":
                    result = provision_roles(
                        configuration, _uuid(args.confirm_deployment)
                    )
                else:
                    result = provision_grants(
                        configuration,
                        _uuid(args.confirm_deployment),
                        after_restore=args.after_restore,
                        limits_only=bool(args.limits_only),
                    )
        elif args.command == "preview-admin-recovery":
            result = preview_recovery_command(
                configuration,
                deployment_id=args.confirm_deployment,
                target_email=args.target_email,
                name=args.name,
            )
        elif args.command == "upgrade-users":
            result = upgrade_users_command(
                configuration,
                deployment_id=args.confirm_deployment,
                preview=bool(args.preview),
                operation_id=args.operation_id,
                operator_name=args.operator_name,
                reason=args.reason,
                confirmed_administrators=args.confirm_administrators,
            )
        elif args.command == "upgrade-reports":
            result = upgrade_reports_command(
                configuration, deployment_id=args.confirm_deployment
            )
        elif args.command == "revoke-automation-sessions":
            result = revoke_automation_command(configuration, reason=args.reason)
        elif args.command == "debug-off-clear":
            result = debug_off_clear_command(configuration)
        elif args.command == "restore-begin":
            result = restore_begin_command(
                configuration, backup_at=args.backup_at, reason=args.reason
            )
        elif args.command == "recover-admin":
            result = recover_admin_command(
                configuration,
                deployment_id=args.confirm_deployment,
                operation_id=args.operation_id,
                target_email=args.target_email,
                confirmed_email=args.confirm_email,
                operator_name=args.operator_name,
                reason=args.reason,
                name=args.name,
            )
        else:
            raise ConfigError("Unsupported operator command.")
    except Exception as error:
        from .backup import RecentBackupRequired

        if type(error) is RecentBackupRequired:
            # The one refusal whose remedy is always the same: name it in the
            # process log with a reviewed event the log formatter keeps.
            from .observability import Event, FailureKind, emit

            emit(
                Event.STARTUP_REJECTED,
                level=logging.ERROR,
                failure_kind=FailureKind.BACKUP_REQUIRED,
            )
        print(
            "ERROR: offline operation refused or failed; verify profile, inputs, "
            "permissions, interlock and database readiness",
            file=sys.stderr,
        )
        print(f"ERROR: {_failure_summary(error)}", file=sys.stderr)
        return 2
    print(json.dumps(result, sort_keys=True))
    return 0
