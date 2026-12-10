"""Internal offline recovery protocol; no web or queue exposure.

Operational commands supply a real offline/startup interlock and explicit
operator confirmation. The required trusted context manager must
verify that all online services are stopped and prevent concurrent startup for
its full duration. A plain UUID, boolean or ordinary Admin identity is not that
authority. Unit/database tests may supply a synthetic interlock over disposable
storage; composed operator tests exercise the actual kernel lease.
"""

from uuid import UUID, uuid4

from django.db import transaction

from parishkit.config import ConfigError

from . import users_schema as users
from .bootstrap_schema import USERS_BOOTSTRAP_SCHEMA
from .configuration_installation import (
    _install_request,
    _selected_over,
    abandon_interrupted_upgrade,
    coherent_configuration,
    interrupted_upgrade,
    restore_refused,
)
from .configuration_requests import _own_transaction, _status
from .policy_schema import normalized_email
from .request_admission import intake_base
from .request_models import ConfigurationChangeRequest
from .request_patch import build_candidate
from .runtime_models import SystemConfiguration

# Each base configuration schema's recovery request format. A users
# bootstrap (#993) uses the users format, whose candidate keeps the base's
# schema, so recovery works during initial setup too, and so does a
# configuration with remembered reminder series (#469).
RECOVERY_SCHEMAS = {
    users.SCHEMA: users.RECOVERY_SCHEMA,
    users.SERIES_SCHEMA: users.RECOVERY_SCHEMA,
    users.REPORTS_SCHEMA: users.RECOVERY_SCHEMA,
    USERS_BOOTSTRAP_SCHEMA: users.RECOVERY_SCHEMA,
    "source-cadence-v8": "operator-recovery-cadence-v8",
    "bootstrap-policy-v1": "operator-recovery-bootstrap-v1",
    "campaign-content-v5": "operator-recovery-content-v5",
    "ministry-activity-v4": "operator-recovery-ministry-v4",
    "campaign-foundation-v3": "operator-recovery-patch-v2",
}


def _text(value, limit):
    """Retain required operator attribution without accepting control characters."""
    if (
        type(value) is not str
        or not 1 <= len(value) <= limit
        or value != value.strip()
        or any(ord(char) < 32 or 127 <= ord(char) < 160 for char in value)
    ):
        raise ConfigError("Explicit operator name and reason are required.")


def _name(email, name):
    """A new Administrator user's Name: ``--name``, or the address's local part."""
    if name is None:
        return users.local_part_name(email)
    try:
        return users.valid_name(name)
    except ConfigError:
        raise ConfigError(
            "The Name must be 1 to 200 characters, trimmed, with no control characters."
        ) from None


def _users_patch(records, email, name):
    """Raise the address's user to Administrator, or add it as one (#952).

    An existing user keeps its Name: a different ``--name`` is refused
    rather than silently ignored, since recovery changes nothing but the role
    (and drops a Staff user's Family pledges key, #3018, which the role
    then implies).
    """
    user = next(
        (record for record in records if record["values"]["email"] == email), None
    )
    if user is None:
        return [
            {
                "operation": "add",
                "section": "login_rules",
                "id": str(uuid4()),
                "values": {
                    "kind": "user",
                    "email": email,
                    "name": _name(email, name),
                    "role": "administrator",
                },
            }
        ]
    if user["values"]["role"] == "administrator":
        raise ConfigError("The target is already an Administrator.")
    if name is not None and name != user["values"]["name"]:
        raise ConfigError("Recovery keeps an existing user's Name.")
    # A designated Staff user (#3018) drops the ``pledges`` key: only a
    # Staff user may carry it, and an Administrator holds it by role.
    values = {"role": "administrator"}
    if "pledges" in user["values"]:
        values["pledges"] = None
    return [
        {
            "operation": "update",
            "section": "login_rules",
            "id": user["id"],
            "values": values,
        }
    ]


def _patch(version, email, operation_id, name=None):
    """Generate exactly one manual Admin addition while preserving other origins.

    In the users form (#952) that is an Administrator user. A sign-in rule
    has no Name, so ``name`` is refused for one.
    """
    if users.uses_users(version.document()):
        return _users_patch(version.document()["sections"]["login_rules"], email, name)
    if name is not None:
        raise ConfigError("Only a configuration in the users form keeps a Name.")
    rule = next(
        (
            record
            for record in version.document()["sections"].get("login_rules", [])
            if record["values"]["kind"] == "address"
            and record["values"]["email"] == email
        ),
        None,
    )
    manual = {"manual": str(operation_id)}
    if rule is None:
        return [
            {
                "operation": "add",
                "section": "login_rules",
                "id": str(uuid4()),
                "values": {
                    "kind": "address",
                    "email": email,
                    "roles": ["administrator"],
                    "creation_origin": "manual",
                    "creation_operation": str(operation_id),
                    "grants": {"administrator": manual},
                },
            }
        ]
    values = rule["values"]
    if "administrator" in values["roles"]:
        raise ConfigError("The target already has an explicit Administrator grant.")
    return [
        {
            "operation": "update",
            "section": "login_rules",
            "id": rule["id"],
            "values": {
                "roles": sorted([*values["roles"], "administrator"]),
                "grants": values["grants"] | {"administrator": manual},
            },
        }
    ]


def recovery_preview(version, deployment_id, target_email, name=None):
    """Describe only the additive address grant, without creating an intent or user.

    ``form`` says which policy form the configuration holds; in the users
    form (#952) ``current_admin_rules`` lists the Administrator users and
    ``name`` is the target user's Name after recovery. A sign-in rule has no
    Name, so it is null there.
    """
    email = normalized_email(target_email)
    sections = version.document()["sections"]
    rules = [record["values"] for record in sections.get("login_rules", [])]
    parishes = sections.get("parish", [])
    identity = {
        "deployment_id": str(deployment_id),
        "parish_name": parishes[0]["values"]["name"] if parishes else None,
        "configuration_digest": version.digest,
        "target_email": email,
        "provenance": "manual",
    }
    if users.uses_users(version.document()):
        user = next((rule for rule in rules if rule["email"] == email), None)
        # The preview refuses exactly what recovery itself refuses
        # (``_users_patch``), so it never promises a Name apply rejects.
        if user is not None and name is not None and name != user["name"]:
            raise ConfigError("Recovery keeps an existing user's Name.")
        return identity | {
            "form": "users",
            "current_admin_rules": sorted(
                rule["email"] for rule in rules if rule["role"] == "administrator"
            ),
            "before_roles": (
                [] if user is None else users.cumulative_roles(user["role"])
            ),
            "after_roles": users.cumulative_roles("administrator"),
            "adds_access_to_explicit_deny": False,
            "already_granted": user is not None and user["role"] == "administrator",
            "name": _name(email, name) if user is None else user["name"],
        }
    if name is not None:
        raise ConfigError("Only a configuration in the users form keeps a Name.")
    existing = next(
        (
            rule
            for rule in rules
            if rule["kind"] == "address" and rule["email"] == email
        ),
        None,
    )
    before = existing["roles"] if existing is not None else []
    return identity | {
        "form": "sign_in_rules",
        "name": None,
        "current_admin_rules": sorted(
            [
                rule["email"]
                for rule in rules
                if rule["kind"] == "address" and "administrator" in rule["roles"]
            ]
        ),
        "before_roles": sorted(before),
        "after_roles": sorted(set(before) | {"administrator"}),
        "adds_access_to_explicit_deny": existing is not None and not before,
        "already_granted": "administrator" in before,
    }


def recovery_runtime(store):
    """The runtime recovery works from, even with a refused candidate selected.

    A refused activation (``failed`` with ``actor_unauthorized`` or
    ``invalid_candidate``) leaves the manifest naming its candidate until the
    installer selects the base again, and so does a users upgrade
    interrupted before it activated (``interrupted_upgrade``); recovery
    restores the base itself before it begins. So neither state is the
    incoherence the operator must resolve first, and the preview reads the
    database's active configuration, the base. Any other disagreement still
    refuses (#952).
    """
    try:
        return coherent_configuration(store)
    except ConfigError:
        if not _refused_selection(store) and interrupted_upgrade(store) is None:
            raise
    return SystemConfiguration.objects.select_related("active_configuration").get()


def _refused_selection(store):
    """True when the manifest names a refused request's candidate over its base."""
    selected = _selected_over(store)
    if selected is None:
        return False
    (version_id, _), active_digest = selected
    return any(
        (status.state, status.failure_code)
        in {("failed", "actor_unauthorized"), ("failed", "invalid_candidate")}
        for status in map(
            _status,
            ConfigurationChangeRequest.objects.filter(
                candidate_version_id=version_id, base__digest=active_digest
            ),
        )
    )


def _stored_name(request, version, email):
    """The Name for the preview: the one the stored request gives a new user.

    The preview then shows what the request applies even on a replay, which
    never uses that run's ``--name``. None when there is no Name to show
    beyond the configuration's own: a sign-in rule has none, and a user the
    configuration already holds keeps (and the preview shows) its own Name.
    """
    document = version.document()
    if not users.uses_users(document) or any(
        record["values"]["email"] == email
        for record in document["sections"]["login_rules"]
    ):
        return None
    operation = request.patch[0]
    return operation["values"].get("name") if operation["operation"] == "add" else None


def recover_admin(
    store,
    *,
    operation_id,
    operator_name,
    reason,
    deployment_id,
    target_email,
    confirmed_email,
    correlation_id,
    offline_interlock,
    before_apply=None,
    name=None,
):
    """Resume one confirmed offline operation through the ordinary checkpoint engine.

    Interlock acquisition is repeated even for a completed replay. Metadata is
    checked before returning an existing operation, and unresolved unrelated
    YAML/DB disagreement is never overwritten. No provider call is made here.

    Only state='applied' is success. A failed/cancelled receipt is terminal and
    requires diagnosis and a newly confirmed operation ID; replay preserves
    that receipt, never silently retries a different intent. OPS-04 must inspect
    state and failure_code before reporting recovery success.

    In the users form (#952) the target becomes an Administrator user, whose
    Name for a new user is ``name`` or the address's local part. A manifest
    left ahead of the database by a recorded activation refusal (such as SQL
    refusing the users upgrade) is first returned to its base, so recovery
    works in that state too. So is one left by a users upgrade that stopped
    before activating (a crash or a lost connection): recovery records that
    upgrade failed and restores its base first, so no failed upgrade can
    lock the Administrator out.
    """
    if any(
        not isinstance(value, UUID)
        for value in (operation_id, deployment_id, correlation_id)
    ):
        raise TypeError(
            "Explicit operation, deployment and correlation UUIDs are required."
        )
    _text(operator_name, 254)
    _text(reason, 1024)
    email = normalized_email(target_email)
    if normalized_email(confirmed_email) != email:
        raise ConfigError("Recovery target confirmation does not match.")
    if not callable(offline_interlock):
        raise ConfigError("An offline interlock is required.")
    if before_apply is not None and not callable(before_apply):
        raise TypeError("Recovery preview output requires a callable.")
    _own_transaction()
    with offline_interlock():
        try:
            runtime = SystemConfiguration.objects.get()
        except (
            SystemConfiguration.DoesNotExist,
            SystemConfiguration.MultipleObjectsReturned,
        ):
            raise ConfigError("Recovery requires one initialized deployment.") from None
        if runtime.pk != deployment_id:
            raise ConfigError("The confirmed deployment does not match.")
        # Undo a users upgrade that stopped before activating (#952): the
        # database never left its base, so only the manifest moves back.
        abandon_interrupted_upgrade(store, correlation_id=correlation_id)
        request = ConfigurationChangeRequest.objects.filter(
            authority="operator_recovery", request_key=operation_id
        ).first()
        if request is not None:
            if (
                request.operator_name,
                request.operator_reason,
                request.confirmed_deployment_id,
                request.recovery_target,
            ) != (operator_name, reason, deployment_id, email):
                raise ConfigError(
                    "Recovery operation is already bound to another intent."
                )
        else:
            # Finish a refused activation's restore first (#952): until then
            # the manifest names the refused candidate and nothing is coherent.
            restore_refused(store)
            runtime = coherent_configuration(store)
            base, version = intake_base(runtime.active_configuration.digest)
            schema = RECOVERY_SCHEMAS.get(
                base.validation_schema, "operator-recovery-patch-v1"
            )
            intent = build_candidate(
                version,
                _patch(version, email, operation_id, name),
                candidate_id=uuid4(),
                request_schema=schema,
            )
            with transaction.atomic(durable=True):
                request = ConfigurationChangeRequest.objects.create(
                    base=base,
                    patch=intent.patch(),
                    actor_id=None,
                    request_key=operation_id,
                    request_schema=schema,
                    correlation_id=correlation_id,
                    payload_fingerprint=intent.payload_fingerprint,
                    candidate_version_id=intent.candidate.version_id,
                    candidate_digest=intent.candidate.digest,
                    authority="operator_recovery",
                    operator_name=operator_name,
                    operator_reason=reason,
                    confirmed_deployment_id=deployment_id,
                    recovery_target=email,
                )
        if before_apply is not None:
            # The selected SQL policy remains authoritative during a resumable
            # YAML/DB activation window. Do not require a newly coherent YAML
            # manifest here and thereby prevent replay of this exact operation.
            _, current = intake_base(runtime.active_configuration.digest)
            before_apply(
                recovery_preview(
                    current, deployment_id, email, _stored_name(request, current, email)
                )
            )
        result = _install_request(store, request=request, correlation_id=correlation_id)
        if result.state == "applied":
            from .policy_models import AdminRevocation

            coherent_configuration(store)
            if not AdminRevocation.objects.filter(activation__request=request).exists():
                raise ConfigError("Recovery activation evidence is incomplete.")
        return _status(request)
