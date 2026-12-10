"""Immutable YAML policy projections and separately mutable Google identities."""

from django.db import models
from django.db.models.functions import Coalesce
from django.db.models.lookups import Exact

from parishkit.stewardship.storage import (
    ImmutableRecord,
    MutableRecord,
    UTCDateTimeField,
)


class PolicyProjection(ImmutableRecord):
    """Stable YAML record identity within a protected immutable configuration."""

    configuration = models.ForeignKey(
        "AppliedConfigurationVersion", on_delete=models.PROTECT
    )
    record_id = models.UUIDField()

    class Meta:
        abstract = True
        constraints = [
            models.UniqueConstraint(
                fields=["configuration", "record_id"], name="%(class)s_record"
            )
        ]


class DomainRule(PolicyProjection):
    """Workspace hosted-domain policy; suffix-only matching is never sufficient."""

    domain = models.CharField(max_length=253)
    roles = models.JSONField()

    class Meta(PolicyProjection.Meta):
        db_table = "stewardship_domain_rule"
        constraints = PolicyProjection.Meta.constraints + [
            models.UniqueConstraint(
                fields=["configuration", "domain"], name="domain_rule_identity"
            )
        ]


def _user_shape(role, roles):
    """One users-form row (#952): a Name, this role, its cumulative roles."""
    return models.Q(
        role=role,
        roles=roles,
        name__isnull=False,
        creation_origin__isnull=True,
        creation_operation__isnull=True,
    )


class AddressRule(PolicyProjection):
    """One address's sign-in rule: an older exact-address rule, or a user.

    Older rows (configurations before the users upgrade, #952) carry a
    creation origin and operation, may hold any role set including none (an
    explicit deny) and have no Name or role. A user row carries a Name and
    one ``role``, and ``roles`` is that role's cumulative set, so every SQL
    check of ``roles`` keeps its meaning; it has no origin and no grants.
    ``address_rule_shape`` keeps the two shapes apart and ties ``roles`` to
    ``role``. ``pledges`` is the Family pledges designation (#3018), which
    only a Staff user's row may carry (``address_rule_pledges``); an
    Administrator holds it by role, so its row never sets it.
    """

    email = models.EmailField()
    roles = models.JSONField()
    creation_origin = models.CharField(max_length=16, null=True)
    creation_operation = models.UUIDField(null=True)
    name = models.CharField(max_length=200, null=True)
    role = models.CharField(max_length=32, null=True)
    pledges = models.BooleanField(default=False, db_default=False)

    class Meta(PolicyProjection.Meta):
        db_table = "stewardship_address_rule"
        constraints = PolicyProjection.Meta.constraints + [
            models.UniqueConstraint(
                fields=["configuration", "email"], name="address_rule_identity"
            ),
            models.CheckConstraint(
                condition=models.Q(
                    role__isnull=True,
                    name__isnull=True,
                    creation_origin__isnull=False,
                    creation_operation__isnull=False,
                )
                | _user_shape("ministry_leader", ["ministry_leader"])
                | _user_shape("staff", ["ministry_leader", "staff"])
                | _user_shape(
                    "administrator", ["administrator", "ministry_leader", "staff"]
                ),
                name="address_rule_shape",
            ),
            # NULL-safe (#3018 review): a sign-in rule's NULL role must not
            # pass, as ``role = 'staff'`` alone would let it.
            models.CheckConstraint(
                condition=models.Q(pledges=False)
                | Exact(Coalesce("role", models.Value("")), "staff"),
                name="address_rule_pledges",
            ),
        ]


class AddressRoleGrant(ImmutableRecord):
    """Each configured role retains every explicitly granted provenance origin."""

    rule = models.ForeignKey(
        AddressRule, on_delete=models.PROTECT, related_name="grants"
    )
    role = models.CharField(max_length=32)
    origins = models.JSONField()

    class Meta:
        db_table = "stewardship_address_grant"
        constraints = [
            models.UniqueConstraint(fields=["rule", "role"], name="address_grant_role")
        ]


class MinistryAssignment(PolicyProjection):
    """Configured assignment, separate from source-driven suppression."""

    email = models.EmailField()
    ministry_duid = models.PositiveBigIntegerField()
    source = models.CharField(max_length=16)
    operation_id = models.UUIDField()

    class Meta(PolicyProjection.Meta):
        db_table = "stewardship_ministry_assignment"
        constraints = PolicyProjection.Meta.constraints + [
            models.UniqueConstraint(
                fields=["configuration", "email", "ministry_duid", "source"],
                name="ministry_assignment_identity",
            )
        ]


class PortalUser(MutableRecord):
    """Google's stable subject owns identity, never a mutable email address."""

    immutable_fields = MutableRecord.immutable_fields + ("google_subject",)
    google_subject = models.CharField(max_length=255, unique=True)
    email = models.EmailField(db_index=True)
    hosted_domain = models.CharField(max_length=253, null=True)
    verified_at = UTCDateTimeField()
    disabled = models.BooleanField(default=False)

    class Meta(MutableRecord.Meta):
        db_table = "stewardship_portal_user"


class AssignmentOverlay(MutableRecord):
    """Latest promoted-source decision for a stable seeded assignment ID."""

    immutable_fields = MutableRecord.immutable_fields + ("assignment_record_id",)
    assignment_record_id = models.UUIDField(unique=True)
    active = models.BooleanField()
    source_snapshot_id = models.UUIDField()
    reason = models.CharField(max_length=32)

    class Meta(MutableRecord.Meta):
        db_table = "stewardship_assignment_overlay"


class PolicySecurityEvent(ImmutableRecord):
    """Durable expansion alert/notification intent, independent of delivery."""

    activation = models.ForeignKey("ConfigurationActivation", on_delete=models.PROTECT)
    rule_record_id = models.UUIDField()
    target = models.CharField(max_length=254)
    kind = models.CharField(max_length=32)
    before_roles = models.JSONField()
    after_roles = models.JSONField()
    recipients = models.JSONField()

    class Meta:
        db_table = "stewardship_policy_security_event"
        constraints = [
            models.UniqueConstraint(
                fields=["activation", "rule_record_id"],
                name="policy_security_event_identity",
            )
        ]


class PolicySecurityAcknowledgement(ImmutableRecord):
    """One Administrator's acknowledgement of an expansion, by the address held then.

    The acknowledging identity is the audit actor; its address is what the event's
    recipients are keyed on, since several Google identities may share one
    address and an address may change. Whether the acknowledgement is the
    granting actor's own is decided when it is recorded, so a later change of
    address cannot turn it into another Administrator's.
    """

    event = models.ForeignKey(
        PolicySecurityEvent, on_delete=models.PROTECT, related_name="acknowledgements"
    )
    email = models.EmailField()
    own = models.BooleanField()

    class Meta:
        db_table = "stewardship_policy_security_ack"
        constraints = [
            models.UniqueConstraint(
                fields=["event", "email"], name="policy_security_ack_identity"
            )
        ]


class PolicyEpoch(ImmutableRecord):
    """Namespace generations prevent old denied-login counters blocking new grants."""

    activation = models.OneToOneField(
        "ConfigurationActivation", on_delete=models.PROTECT
    )
    sequence = models.PositiveBigIntegerField(unique=True)

    class Meta:
        db_table = "stewardship_policy_epoch"


class AdminRevocation(ImmutableRecord):
    """Operator activation invalidates all older Admin OAuth/session generations."""

    activation = models.OneToOneField(
        "ConfigurationActivation", on_delete=models.PROTECT
    )

    class Meta:
        db_table = "stewardship_admin_revocation"
