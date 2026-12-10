"""One capability vocabulary for future views, jobs, downloads and report columns.

Principals are point-in-time decisions, not authorization tokens. Mutations
must reload policy under their own configuration/admission serialization. Google
verification and session lifecycle are ARC-04's boundary, not trusted UUID input.
"""

import json
from dataclasses import dataclass
from enum import StrEnum
from uuid import UUID

from parishkit.config import ConfigError

from .policy_schema import normalized_domain, normalized_email
from .users_schema import ROLE_LEVELS, designated, record_roles


class Capability(StrEnum):
    """Canonical operations rather than scattered role-name comparisons."""

    CONFIGURE = "configure"
    MANAGE_USERS = "manage_users"
    # A Family's code and links, Open form and the code-bearing directory
    # downloads: the Family pledges designation's (#3018), since a code
    # opens the Family's own form, pledge included.
    FAMILY_CODES = "family_codes"
    # The Campaign Family directory and ParishSoft fixes, without codes
    # (#3018 split them from FAMILY_CODES): every Staff member's.
    FAMILY_DIRECTORY = "family_directory"
    BACKGROUND_WORK = "background_work"
    REPORT_EXPORT = "report_export"
    CAMPAIGN_REPORT = "campaign_report"
    MINISTRY_REPORT = "ministry_report"
    FINANCIAL_DETAIL = "financial_detail"
    ADDITIONAL_FOLLOWUP = "additional_followup"
    MINISTRY_FOLLOWUP = "ministry_followup"
    MANUAL_CENSUS = "manual_census"
    VIEW_CENSUS = "view_census"
    PUBLISH_CENSUS = "publish_census"
    SYSTEM_LOGS = "system_logs"
    PURGE = "purge"
    FAMILY_READ = "family_read"
    FAMILY_SUBMIT = "family_submit"


@dataclass(frozen=True)
class Principal:
    """Immutable current roles and object scopes, without credentials or email.

    ``pledges`` is the Family pledges designation (#3018) a Staff user's own
    rule grants. An Administrator holds everything by role, so ``allows``
    never reads it for one; a Ministry leader and a Family never hold it.
    """

    identity: UUID
    roles: frozenset[str] = frozenset()
    ministries: frozenset[int] = frozenset()
    family_id: UUID | None = None
    pledges: bool = False

    def __post_init__(self):
        """Keep principal namespaces and scopes disjoint and immutable."""
        if (
            not isinstance(self.identity, UUID)
            or type(self.roles) is not frozenset
            or type(self.ministries) is not frozenset
        ):
            raise TypeError("Invalid principal identity or scopes.")
        if self.roles - {"administrator", "staff", "ministry_leader"} or any(
            type(item) is not int or not 1 <= item <= 2**63 - 1
            for item in self.ministries
        ):
            raise ValueError("Invalid principal roles or ministry scope.")
        if self.family_id is not None and (
            not isinstance(self.family_id, UUID) or self.roles or self.ministries
        ):
            raise ValueError("Family and administration principals are separate.")
        if type(self.pledges) is not bool or (
            self.pledges and "staff" not in self.roles
        ):
            raise ValueError("Only Staff and Administrators hold Family pledges.")


def resolve_roles(email, hosted_domain, records, led=frozenset()):
    """The roles and Ministry scope one address holds now.

    An exact-address rule replaces any domain rule, and the rule's roles are
    the roles held: only a rule admits anyone (Administrator decision,
    2026-10-10). An Administrator is also Staff and a Ministry leader. In the
    users form (#952) the address's one user is its rule, holding its role's
    cumulative set, and there are no domain rules.
    ``led`` is the address's role-derived Ministry scope, ``leader_scope()``'s
    answer: the Ministries it leads in ParishSoft (#922), which SQL already
    gives only to a user whose rule grants a role. The login rules' Ministry
    assignments grant nothing. A Ministry leader with no ParishSoft Ministry
    signs in and sees no Ministry; no role at all means no scope either.
    """
    email = normalized_email(email)
    domain = email.rsplit("@", 1)[1]
    try:
        hosted = None if hosted_domain is None else normalized_domain(hosted_domain)
    except ConfigError:
        # Bad optional hosted-domain evidence grants no domain authority; it
        # must not override an otherwise valid exact-address decision.
        hosted = None
    rule = next(
        (
            record["values"]
            for record in records
            if record["values"]["kind"] in ("address", "user")
            and record["values"]["email"] == email
        ),
        None,
    )
    if rule is None:
        rule = next(
            (
                record["values"]
                for record in records
                if record["values"]["kind"] == "domain"
                and record["values"]["domain"] == domain == hosted
            ),
            # No rule: an explicit empty grant, which admits no one.
            {"kind": "address", "roles": []},
        )
    roles = set(record_roles(rule))
    if "administrator" in roles:
        roles.update(("staff", "ministry_leader"))
    return frozenset(roles), frozenset(led) if roles else frozenset()


def resolve_pledges(email, records, roles):
    """Whether the address holds the Family pledges designation now (#3018).

    Its own user entry decides, as for its role (``resolve_roles``): a
    designated Staff user, or an Administrator, who holds it by role.
    ``roles`` are ``resolve_roles``'s answer, so an address that holds no
    Staff role holds no designation either.
    """
    if "staff" not in roles:
        return False
    email = normalized_email(email)
    return any(
        record["values"].get("email") == email and designated(record["values"])
        for record in records
    )


def leader_scope(user_id):
    """The Ministries this portal user leads now through a ParishSoft role.

    SQL holds the one definition (stewardship_ministry_leader_scope_v1, #922),
    which every SQL scope, session and export check also uses, so Python never
    restates who leads what and can never grant a wider scope than SQL. A
    disabled or unknown user leads nothing.
    """
    from django.db import connection

    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT public.stewardship_ministry_leader_scope_v1(%s)", [user_id]
        )
        value = cursor.fetchone()[0]
    return frozenset(json.loads(value) if isinstance(value, str) else value)


def address_leader_scope(address, actor_id):
    """The Ministries ``address`` leads now, read for an Administrator (#1925).

    The same answer ``leader_scope`` gives a Google account with this
    address, for a user who has never signed in and so has no portal user
    row. SQL holds it (stewardship_address_leader_scope_v1, frozen
    migration 0167), built on the one leader definition. The definer admits
    only the web login and an Administrator ``actor_id``; a refusal raises
    ``PermissionError``, so the page answers with its denial. The call runs
    in its own savepoint, so a refusal does not abort the caller's
    transaction.
    """
    from django.db import DatabaseError, connection, transaction

    try:
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute(
                "SELECT public.stewardship_address_leader_scope_v1(%s, %s)",
                [address, actor_id],
            )
            value = cursor.fetchone()[0]
    except DatabaseError as error:
        if getattr(error.__cause__, "sqlstate", None) != "42501":
            raise
        raise PermissionError("A user's Ministries require an Administrator.") from None
    return frozenset(json.loads(value) if isinstance(value, str) else value)


# The roles are levels (#952): each holds every capability of the role
# below it, plus its own. A Ministry leader's capabilities apply only within
# the Ministries it leads; Staff and Administrators see every Ministry.
LEADER_CAPABILITIES = frozenset(
    {
        Capability.MINISTRY_REPORT,
        Capability.MINISTRY_FOLLOWUP,
        Capability.REPORT_EXPORT,
    }
)
STAFF_CAPABILITIES = LEADER_CAPABILITIES | {
    Capability.FAMILY_DIRECTORY,
    Capability.CAMPAIGN_REPORT,
    Capability.ADDITIONAL_FOLLOWUP,
    Capability.MANUAL_CENSUS,
    Capability.VIEW_CENSUS,
}
# What the Family pledges designation adds for Staff (#3018): one Family's
# pledge, to see or review, and its code, links and Open form, which open
# the Family's own form. Administrators hold them by role.
PLEDGE_CAPABILITIES = frozenset(
    {
        Capability.FINANCIAL_DETAIL,
        Capability.FAMILY_CODES,
    }
)


def role_level(roles):
    """The highest of the ladder's roles held, or None for none (#952)."""
    held = [role for role in ROLE_LEVELS if role in roles]
    return held[-1] if held else None


def allows(principal, capability, *, ministry_id=None, family_id=None):
    """Deny unknown capabilities and enforce object scope independently of roles.

    An administration principal is judged by its highest role: an
    Administrator may do everything, Staff its capabilities, which include
    a Ministry leader's everywhere, plus the pledge capabilities when it
    holds the Family pledges designation (#3018), and a Ministry leader its
    own only within a Ministry it leads.
    """
    if not isinstance(principal, Principal) or not isinstance(capability, Capability):
        return False
    if principal.family_id is not None:
        return family_id == principal.family_id and capability in {
            Capability.FAMILY_READ,
            Capability.FAMILY_SUBMIT,
            Capability.FINANCIAL_DETAIL,
        }
    if capability in {Capability.FAMILY_READ, Capability.FAMILY_SUBMIT}:
        return False
    level = role_level(principal.roles)
    if level == "administrator":
        return True
    if level == "staff":
        return capability in STAFF_CAPABILITIES or (
            principal.pledges and capability in PLEDGE_CAPABILITIES
        )
    return (
        level == "ministry_leader"
        and type(ministry_id) is int
        and 1 <= ministry_id <= 2**63 - 1
        and ministry_id in principal.ministries
        and capability in LEADER_CAPABILITIES
    )


def report_columns(principal, requested, *, ministry_id=None):
    """Ministry-only exports cannot leak financial fields or Family manual codes."""
    if not isinstance(principal, Principal):
        return ()
    if "administrator" in principal.roles or "staff" in principal.roles:
        return tuple(requested)
    if not allows(principal, Capability.MINISTRY_REPORT, ministry_id=ministry_id):
        return ()
    permitted = {
        "member_name",
        "member_duid",
        "gender",
        "age",
        "phones",
        "emails",
        "addresses",
        "ministry",
        "chairs",
        "year",
        "interest",
        "outcome",
        "email_date",
        "phone_date",
    }
    return tuple(column for column in requested if column in permitted)


def current_principal(store, user_id):
    """Reload verified YAML-backed policy and ParishSoft leadership every request."""
    from .configuration_installation import coherent_configuration
    from .policy_models import PortalUser

    if not isinstance(user_id, UUID):
        raise TypeError("An opaque user identity is required.")
    runtime = coherent_configuration(store)
    user = PortalUser.objects.only("id", "email", "hosted_domain", "disabled").get(
        pk=user_id, disabled=False
    )
    email = normalized_email(user.email)
    # Coherence already verified this exact canonical document against every
    # normalized projection. Filter once, without a second corpus materialization.
    records = _address_records(runtime.active_configuration.canonical_document, email)
    roles, ministries = resolve_roles(
        email, user.hosted_domain, records, leader_scope(user.pk)
    )
    return Principal(
        user.pk, roles, ministries, pledges=resolve_pledges(email, records, roles)
    )


def _address_records(document, email):
    """The login rules of a configuration ``document`` that can apply to ``email``."""
    return [
        record
        for record in document["sections"].get("login_rules", [])
        if record["values"].get("email") == email
        or record["values"].get("domain") == email.rsplit("@", 1)[1]
    ]


def held_pledges(configuration_id, user_id):
    """Whether ``user_id`` held the Family pledges designation under a configuration.

    ``configuration_id`` names an applied configuration version, typically
    the one an export was requested under (#3018): an Administrator there
    holds it by role, a Staff user by the designation. A Timeline file made
    for such a requester may hold the Family's code and pledge lines, so its
    download needs the designation now too (``export_services.authorize``),
    as SQL's ``stewardship_export_request_authorized_v1`` checks against the
    same configuration's projection. A user record that is gone held
    nothing, as SQL finds no row for it.
    """
    from .configuration_models import AppliedConfigurationVersion
    from .policy_models import PortalUser

    user = PortalUser.objects.only("email", "hosted_domain").filter(pk=user_id).first()
    if user is None:
        return False
    email = normalized_email(user.email)
    document = AppliedConfigurationVersion.objects.values_list(
        "canonical_document", flat=True
    ).get(pk=configuration_id)
    records = _address_records(document, email)
    roles, _ministries = resolve_roles(email, user.hosted_domain, records)
    return "administrator" in roles or resolve_pledges(email, records, roles)
