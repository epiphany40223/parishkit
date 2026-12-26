"""Bounded stable-record patches for the configuration preparation subset.

This is an internal intent format, not a public JSON Patch API. Operations on
distinct records commute and canonicalize by section/ID. An update replaces
named top-level values (including a complete nested settings/branding value),
never recursively guesses how to merge an object or recreates a missing record.
"""

import hashlib
import json
from dataclasses import dataclass, field
from types import MappingProxyType
from uuid import UUID

from parishkit.config import ConfigError

from . import reports_schema as reports
from . import series_schema as series
from . import source_cadence_schema as cadence
from . import users_schema as users
from .authority import ConfigurationVersion, parse_version
from .bootstrap_schema import USERS_BOOTSTRAP_SCHEMA
from .chair_confirmation import REQUEST_SCHEMA as CHAIR_REQUEST_SCHEMA
from .configuration_schema import schema_for, validator_for
from .content_schema import RECOVERY_SCHEMA as CONTENT_RECOVERY_SCHEMA
from .content_schema import REQUEST_SCHEMA as CONTENT_REQUEST_SCHEMA
from .content_schema import SCHEMA as CONTENT_SCHEMA
from .content_schema import validate_content_change
from .content_trust import records_of, trusted_content
from .ministry_activity import RECOVERY_SCHEMA as MINISTRY_RECOVERY_SCHEMA
from .ministry_activity import REQUEST_SCHEMA as MINISTRY_REQUEST_SCHEMA
from .ministry_activity import SCHEMA as MINISTRY_SCHEMA
from .setup_configuration import REQUEST_SCHEMA as SETUP_REQUEST_SCHEMA
from .setup_configuration import USERS_REQUEST_SCHEMA as USERS_SETUP_REQUEST_SCHEMA
from .setup_configuration import build_setup_candidate, build_users_setup_candidate

REQUEST_SCHEMA = "parish-integrations-patch-v1"
POLICY_REQUEST_SCHEMA = "foundation-policy-patch-v2"
POLICY_SCHEMA = "foundation-policy-v2"
# The users upgrade removes every sign-in rule and adds every user in one
# request (#952); this bounds that one request, not ordinary edits.
UPGRADE_LIMIT = 4000
CAMPAIGN_REQUEST_SCHEMA = "campaign-foundation-patch-v3"
CREDENTIAL_REQUEST_SCHEMA = "integration-credential-patch-v6"
MANUAL_POLICY_REQUEST_SCHEMAS = frozenset(
    {
        POLICY_REQUEST_SCHEMA,
        CAMPAIGN_REQUEST_SCHEMA,
        MINISTRY_REQUEST_SCHEMA,
        CONTENT_REQUEST_SCHEMA,
        cadence.REQUEST_SCHEMA,
    }
)

# The most changes that one request may hold.
MAX_OPERATIONS = 100


def _invalid():
    """Do not echo submitted values, keys, IDs, or possibly private target names."""
    raise ConfigError("Invalid or unsupported configuration patch.")


@dataclass(frozen=True)
class PatchedConfiguration:
    """Immutable validated candidate and canonical bytes of its minimal intent."""

    candidate: ConfigurationVersion
    canonical_patch: bytes = field(repr=False)
    payload_fingerprint: str

    def patch(self):
        """Return a fresh JSON value, not a mutable reference into the intent."""
        return json.loads(self.canonical_patch)


def _build_v1_candidate(base, patch, *, candidate_id):
    """Validate up to 100 disjoint operations and the complete resulting schema.

    Only parish updates and integration additions/updates/removals are implemented.
    Login-rule, recovery, campaign, content, and schedule edits remain disabled until
    their concrete schemas and admission policies land. No raw secret is admitted.
    """
    return _build_records(
        base,
        patch,
        candidate_id=candidate_id,
        schema="parish-integrations-v1",
        sections={"parish", "integrations"},
    )


def _build_v2_candidate(base, patch, *, candidate_id):
    """Admit normal manual policy edits without changing retained v1 retry behavior."""
    from .policy_schema import validate_policy_change

    result = _build_records(
        base,
        patch,
        candidate_id=candidate_id,
        schema="foundation-policy-v2",
        sections={"parish", "integrations", "login_rules"},
    )
    validate_policy_change(
        base.document()["sections"].get("login_rules", []),
        result.candidate.document()["sections"].get("login_rules", []),
    )
    return result


def _build_v3_candidate(base, patch, *, candidate_id):
    """Admit campaign drafts and schedules with unchanged manual-policy provenance."""
    from parishkit.stewardship.campaigns.configuration import validate_campaign_change

    from .policy_schema import validate_policy_change

    result = _build_records(
        base,
        patch,
        candidate_id=candidate_id,
        schema="campaign-foundation-v3",
        sections={"parish", "integrations", "login_rules", "campaigns", "schedules"},
    )
    validate_policy_change(
        base.document()["sections"].get("login_rules", []),
        result.candidate.document()["sections"].get("login_rules", []),
    )
    validate_campaign_change(base.document(), result.candidate.document())
    return result


def _build_v4_candidate(base, patch, *, candidate_id):
    """Add local activity without weakening campaign or policy change validation."""
    from parishkit.stewardship.campaigns.configuration import validate_campaign_change

    from .policy_schema import validate_policy_change

    result = _build_records(
        base,
        patch,
        candidate_id=candidate_id,
        schema=MINISTRY_SCHEMA,
        sections={
            "parish",
            "integrations",
            "login_rules",
            "campaigns",
            "schedules",
            "ministries",
        },
    )
    old, new = base.document(), result.candidate.document()
    validate_policy_change(
        old["sections"].get("login_rules", []),
        new["sections"].get("login_rules", []),
    )
    validate_campaign_change(old, new)
    return result


def _build_v5_candidate(
    base,
    patch,
    *,
    candidate_id,
    schema=CONTENT_SCHEMA,
    policy_change=None,
    extra=frozenset(),
):
    """Add immutable content while retaining policy, campaign and Ministry fences.

    ``policy_change`` replaces the sign-in rules' change check for the users
    form (#952), whose list has its own; every other fence is the same.
    ``extra`` names sections a later schema adds to the editable set, as the
    users form adds remembered reminder series (#469).
    """
    from parishkit.stewardship.campaigns.configuration import validate_campaign_change

    from .policy_schema import validate_policy_change

    result = _build_records(
        base,
        patch,
        candidate_id=candidate_id,
        schema=schema,
        sections={
            "parish",
            "integrations",
            "login_rules",
            "campaigns",
            "schedules",
            "ministries",
            "content",
            *extra,
        },
    )
    old, new = base.document(), result.candidate.document()
    (policy_change or validate_policy_change)(
        old["sections"].get("login_rules", []),
        new["sections"].get("login_rules", []),
    )
    validate_campaign_change(old, new)
    validate_content_change(old, new)
    return result


def _credential_schema_v6(document):
    """Freeze v6 receipt replay against its original five supported public schemas."""
    sections = document["sections"]
    if "content" in sections:
        return "campaign-content-v5"
    if sections.get("ministries"):
        return "ministry-activity-v4"
    if any(sections.get(name) for name in ("campaigns", "schedules")):
        return "campaign-foundation-v3"
    if sections.get("login_rules"):
        return "foundation-policy-v2"
    return "parish-integrations-v1"


# An integration an Administrator may add after setup, with its first key.
OPTIONAL_INTEGRATIONS = frozenset({"slack"})


def _build_credential_candidate(base, patch, *, candidate_id, schema=None):
    """A separate explicit format changes one integration's fingerprint.

    The same update may also carry that integration's public settings, so an
    Administrator can save a new key together with the settings it was checked
    against (such as a new ParishSoft organization ID) in one request.

    Slack, the one optional integration, may instead be added by this format
    with its first key, as ``kind``, ``settings`` and ``credential_fingerprint``.

    Parsing binds immutable intent, not installed-credential authority. The
    selection owner and installer verify target receipts/ACKs independently,
    including that the key was checked against exactly these settings.
    Default and retained v1-v5 parsers continue to reject fingerprint edits.
    """
    if not isinstance(base, ConfigurationVersion):
        raise TypeError("An explicit configuration version is required.")
    shapes = {
        "update": (
            {"credential_fingerprint"},
            {"credential_fingerprint", "settings"},
        ),
        "add": ({"kind", "credential_fingerprint", "settings"},),
    }
    if (
        type(patch) is not list
        or len(patch) != 1
        or type(patch[0]) is not dict
        or patch[0].get("operation") not in shapes
        or patch[0].get("section") != "integrations"
        or type(patch[0].get("values")) is not dict
        or set(patch[0]["values"]) not in shapes[patch[0]["operation"]]
        or patch[0]["values"]["credential_fingerprint"] is None
        or (
            patch[0]["operation"] == "add"
            and patch[0]["values"]["kind"] not in OPTIONAL_INTEGRATIONS
        )
    ):
        _invalid()
    result = _build_records(
        base,
        patch,
        candidate_id=candidate_id,
        schema=schema or _credential_schema_v6(base.document()),
        sections={"integrations"},
        credential_reference=True,
    )
    record = next(
        row
        for row in result.candidate.document()["sections"]["integrations"]
        if row["id"] == patch[0]["id"]
    )
    if record["values"]["kind"] not in {"parishsoft", "google_workspace", "slack"}:
        _invalid()
    return result


def _build_records(
    base,
    patch,
    *,
    candidate_id,
    schema,
    sections,
    credential_reference=False,
    base_schema=None,
    limit=MAX_OPERATIONS,
):
    """Shared mechanical patch application; each stored parser chooses its schema.

    The base is revalidated under ``schema`` too, unless ``base_schema`` names
    the schema it was written in: only the users upgrade (#952) changes the
    schema, and only it raises the operation ``limit``, since it replaces
    every sign-in rule at once.
    """
    if not isinstance(base, ConfigurationVersion) or not isinstance(candidate_id, UUID):
        raise TypeError("Explicit configuration and candidate identities are required.")
    if candidate_id == base.version_id:
        _invalid()
    if type(patch) is not list or not 1 <= len(patch) <= limit:
        _invalid()
    document = base.document()
    validate_sections = validator_for(schema)
    # Revalidate the base too: the caller cannot manufacture an invalid envelope.
    # Its content is applied and digest-verified, so today's content text rules
    # do not re-run on it (content_trust, #187).
    with trusted_content():
        if (
            parse_version(
                document,
                validate_sections=validator_for(base_schema or schema),
            )
            != base
        ):
            _invalid()
    carried = records_of(document)
    document["version_id"] = str(candidate_id)
    document["predecessor_digest"] = base.digest
    normalized = []
    seen = set()
    for operation in patch:
        if type(operation) is not dict:
            _invalid()
        action = operation.get("operation")
        if type(action) is not str or action not in {"add", "update", "remove"}:
            _invalid()
        fields = {"operation", "section", "id"}
        if action != "remove":
            fields.add("values")
        if set(operation) != fields:
            _invalid()
        section, identifier = operation["section"], operation["id"]
        if type(section) is not str or section not in sections:
            _invalid()
        if section == "parish" and action != "update":
            _invalid()
        try:
            if type(identifier) is not str or str(UUID(identifier)) != identifier:
                _invalid()
        except ValueError:
            _invalid()
        if (section, identifier) in seen:
            _invalid()
        seen.add((section, identifier))
        records = document["sections"].setdefault(section, [])
        existing = next((item for item in records if item["id"] == identifier), None)
        if (action == "add") != (existing is None):
            _invalid()
        item = {"operation": action, "section": section, "id": identifier}
        if action == "remove":
            records.remove(existing)
        else:
            values = operation["values"]
            if type(values) is not dict or not values:
                _invalid()
            if section == "integrations":
                if action == "add":
                    # Only the credential format may add an integration together
                    # with its installed key; ordinary edits add none.
                    if (
                        values.get("credential_fingerprint") is not None
                        and not credential_reference
                    ):
                        _invalid()
                elif "kind" in values or (
                    "credential_fingerprint" in values and not credential_reference
                ):
                    # These are identity/installer evidence, not Admin-editable
                    # settings. Even resubmitting an unchanged value is refused.
                    _invalid()
            if action == "add":
                records.append({"id": identifier, "values": values})
            else:
                existing["values"].update(values)
                # Clearing the optional giving URL removes its key, which is
                # the canonical "not configured" form the schema accepts.
                if section == "parish" and values.get("online_giving_url", "") is None:
                    del existing["values"]["online_giving_url"]
                # Likewise, clearing a campaign's artwork (#248) removes the
                # optional key rather than storing an empty mapping.
                if section == "campaigns" and values.get("artwork", "") is None:
                    existing["values"].pop("artwork", None)
                # And clearing the Reminder WorkGroup (#861) turns it off.
                if (
                    section == "campaigns"
                    and values.get("reminder_workgroup", "") is None
                ):
                    existing["values"].pop("reminder_workgroup", None)
                # The built-in order of the Family form's pages (#1063) is
                # stored as no order, and its three boxes as they always were
                # as no value.
                for key in ("family_pages", "family_boxes"):
                    if section == "campaigns" and values.get(key, "") is None:
                        existing["values"].pop(key, None)
                # Taking away the Family pledges designation (#3018), or a
                # user's move off Staff, removes the optional key: a user
                # without it has no key at all.
                if section == "login_rules" and values.get("pledges", "") is None:
                    existing["values"].pop("pledges", None)
                # A daily digest's Compared with past campaigns (#1018) is
                # saved only while on, so a complete schedule record (the
                # Schedules form sends every key, including ``kind``) without
                # it turns it off (#1698). A partial update, such as the local
                # seeder's date/time move, keeps the saved option.
                if (
                    section == "schedules"
                    and "kind" in values
                    and "comparison" not in values
                ):
                    existing["values"].pop("comparison", None)
            item["values"] = values
        normalized.append(item)
    # Content records carried unchanged from the base keep their applied
    # validation; added or changed records meet the current text rules.
    with trusted_content(carried):
        candidate = parse_version(document, validate_sections=validate_sections)
    # The complete schema/envelope validation above rejects non-JSON values,
    # excessive nesting/size, unknown fields, and credential-bearing syntax.
    canonical_patch = json.dumps(
        sorted(normalized, key=lambda item: (item["section"], item["id"])),
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")
    fingerprint = hashlib.sha256(
        base.digest.encode("ascii") + canonical_patch
    ).hexdigest()
    return PatchedConfiguration(candidate, canonical_patch, fingerprint)


# Freeze each accepted intent's parser and candidate schema. Future schemas add
# another builder and database-admitted name; retries dispatch the stored name.
def _build_recovery_candidate(
    base, patch, *, candidate_id, schema="foundation-policy-v2"
):
    """The dedicated recovery format admits only an additive exact-address Admin."""
    result = _build_records(
        base,
        patch,
        candidate_id=candidate_id,
        schema=schema,
        sections={"login_rules"},
    )
    if len(patch) != 1 or patch[0]["operation"] not in {"add", "update"}:
        _invalid()
    operation = patch[0]
    identifier = operation["id"]
    old = next(
        (
            item["values"]
            for item in base.document()["sections"].get("login_rules", [])
            if item["id"] == identifier
        ),
        None,
    )
    new = next(
        item["values"]
        for item in result.candidate.document()["sections"]["login_rules"]
        if item["id"] == identifier
    )
    if new["kind"] != "address" or (old is not None and old["kind"] != "address"):
        _invalid()
    if old is None:
        if (
            new["roles"] != ["administrator"]
            or new["creation_origin"] != "manual"
            or set(new["grants"]["administrator"]) != {"manual"}
            or new["creation_operation"] != new["grants"]["administrator"].get("manual")
        ):
            _invalid()
    else:
        if "administrator" in old["roles"] or set(operation["values"]) != {
            "roles",
            "grants",
        }:
            _invalid()
        expected = old | {
            "roles": sorted([*old["roles"], "administrator"]),
            "grants": old["grants"]
            | {"administrator": new["grants"].get("administrator")},
        }
        if new != expected or set(new["grants"]["administrator"]) != {"manual"}:
            _invalid()
    return result


def _build_recovery_v2_candidate(base, patch, *, candidate_id):
    """Preserve additive-only operator recovery after campaign schema adoption."""
    return _build_recovery_candidate(
        base, patch, candidate_id=candidate_id, schema="campaign-foundation-v3"
    )


def _build_recovery_bootstrap_candidate(base, patch, *, candidate_id):
    """Allow additive offline Admin recovery before the setup wizard completes."""
    return _build_recovery_candidate(
        base, patch, candidate_id=candidate_id, schema="bootstrap-policy-v1"
    )


def _build_recovery_ministry_candidate(base, patch, *, candidate_id):
    """Retain local activity during additive-only offline Admin recovery."""
    return _build_recovery_candidate(
        base, patch, candidate_id=candidate_id, schema=MINISTRY_SCHEMA
    )


def _build_recovery_content_candidate(base, patch, *, candidate_id):
    """Preserve selected content during additive-only offline Admin recovery."""
    return _build_recovery_candidate(
        base, patch, candidate_id=candidate_id, schema=CONTENT_SCHEMA
    )


def _build_cadence_candidate(base, patch, *, candidate_id):
    """Preserve every content, campaign and policy edit rule with nightly settings."""
    return _build_v5_candidate(
        base, patch, candidate_id=candidate_id, schema=cadence.SCHEMA
    )


def _build_recovery_cadence_candidate(base, patch, *, candidate_id):
    """Offline recovery remains additive-only without dropping selected cadence."""
    return _build_recovery_candidate(
        base, patch, candidate_id=candidate_id, schema=cadence.SCHEMA
    )


def _build_credential_cadence_candidate(base, patch, *, candidate_id):
    """Fingerprint-only selection retains public cadence and frozen v6 replay."""
    return _build_credential_candidate(
        base, patch, candidate_id=candidate_id, schema=cadence.SCHEMA
    )


def credential_request_schema(document):
    """Select the newest receipt parser the configuration's form needs.

    A users configuration (#952) has its own; otherwise the cadence parser
    only for configuration containing cadence.
    """
    if users.uses_users(document):
        return users.CREDENTIAL_SCHEMA
    return (
        cadence.CREDENTIAL_SCHEMA
        if cadence.uses_cadence(document)
        else CREDENTIAL_REQUEST_SCHEMA
    )


def _users_schema(base, patch=()):
    """The users-form schema of a candidate built from ``base`` and ``patch``.

    ``campaign-series-v12`` (#1786) when the base holds a report email or the
    patch adds or changes one; else ``campaign-series-v11`` (#469) when the
    base has the remembered reminder series section or the patch edits it,
    otherwise ``users-v10``. Only the
    base and patch decide, so a retry rebuilds the same candidate, and every
    request stored before series existed rebuilds exactly as it did.
    """
    if not isinstance(base, ConfigurationVersion):
        raise TypeError("An explicit configuration version is required.")
    # A base holding a report email, or a patch adding or changing one, is
    # ``campaign-series-v12`` (#1786), the schema that admits report records
    # (and no digest record). Removing the last report keeps the stricter
    # validator; the stored schema then follows the content (schema_for).
    if reports.uses_reports(base.document()) or (
        type(patch) is list
        and any(
            type(item) is dict
            and item.get("section") == "schedules"
            and type(item.get("values")) is dict
            and item["values"].get("kind") == "report"
            for item in patch
        )
    ):
        return reports.SCHEMA
    if series.SECTION in base.document()["sections"] or (
        type(patch) is list
        and any(
            type(item) is dict and item.get("section") == series.SECTION
            for item in patch
        )
    ):
        return series.SCHEMA
    return users.SCHEMA


def _build_users_candidate(base, patch, *, candidate_id):
    """Ordinary Admin edits of a users configuration (#952 slice 3).

    Every fence of the cadence format holds, with the users list's own change
    rule in place of the sign-in rules' provenance rules: a user keeps its
    address. The base must already be in the users form, as ``_build_records``
    revalidates it under the users schema; only the offline upgrade converts.
    The same format edits remembered reminder series (#469), whose candidate
    is ``campaign-series-v11`` (``_users_schema``); a series never moves to
    another campaign.
    """
    result = _build_v5_candidate(
        base,
        patch,
        candidate_id=candidate_id,
        schema=_users_schema(base, patch),
        policy_change=users.validate_user_change,
        extra={series.SECTION},
    )
    series.validate_series_change(base.document(), result.candidate.document())
    return result


def _build_users_credential_candidate(base, patch, *, candidate_id):
    """Fingerprint-only selection over a users configuration (#952).

    The candidate keeps the base's users-form schema (``_users_schema``).
    """
    return _build_credential_candidate(
        base, patch, candidate_id=candidate_id, schema=_users_schema(base)
    )


def _build_users_recovery_candidate(base, patch, *, candidate_id):
    """Offline Admin-access recovery over a users configuration (#952).

    Exactly one operation: it adds a new Administrator user, or raises one
    existing user who is not yet an Administrator to Administrator and
    changes nothing else about them, except that a designated Staff user's
    ``pledges`` key comes off (#3018). Every other user and every other
    section stays as it was. Over a users bootstrap (#993), recovery during
    initial setup, the candidate stays a users bootstrap: the base's own
    schema, which ``_build_records`` also revalidates the base under. A
    configuration with remembered reminder series (#469) keeps them.
    """
    result = _build_records(
        base,
        patch,
        candidate_id=candidate_id,
        schema=(
            USERS_BOOTSTRAP_SCHEMA
            if schema_for(base.document()) == USERS_BOOTSTRAP_SCHEMA
            else _users_schema(base)
        ),
        sections={"login_rules"},
    )
    if len(patch) != 1 or patch[0]["operation"] not in {"add", "update"}:
        _invalid()
    identifier = patch[0]["id"]
    old = next(
        (
            item["values"]
            for item in base.document()["sections"]["login_rules"]
            if item["id"] == identifier
        ),
        None,
    )
    # A raised Staff user's Family pledges key (#3018) must come off with
    # the raise, since only Staff may carry it: exactly ``pledges: None``,
    # and only when the key is there.
    raised = {"role": "administrator"}
    if old is not None and "pledges" in old:
        raised["pledges"] = None
    if patch[0]["values"].get("role") != "administrator" or (
        old is not None
        and (old["role"] == "administrator" or patch[0]["values"] != raised)
    ):
        _invalid()
    return result


def _build_chair_seed_candidate(base, patch, *, candidate_id):
    """Admit exactly a Chairperson confirmation's effects over the newest schema.

    The confirmation is the sole creator of Chairperson-seeded authority, so
    its validator replaces the ordinary policy-change rule; every other fence
    of the newest format holds, and the cadence setting stays optional.
    """
    from parishkit.stewardship.campaigns.configuration import validate_campaign_change

    from .chair_confirmation import validate_seed_change

    # Only login rules may appear in the patch: a confirmation carries no
    # other edit, whatever the other sections' own rules would admit.
    result = _build_records(
        base,
        patch,
        candidate_id=candidate_id,
        schema=cadence.SCHEMA,
        sections={"login_rules"},
    )
    old, new = base.document(), result.candidate.document()
    validate_seed_change(
        old["sections"].get("login_rules", []),
        new["sections"].get("login_rules", []),
        str(candidate_operation(patch)),
    )
    validate_campaign_change(old, new)
    validate_content_change(old, new)
    return result


# The bases the users upgrade converts: every post-setup schema of sign-in
# rules. A bootstrap configuration is converted by finishing setup first.
UPGRADE_BASES = frozenset(
    {
        POLICY_SCHEMA,
        "campaign-foundation-v3",
        MINISTRY_SCHEMA,
        CONTENT_SCHEMA,
        cadence.SCHEMA,
    }
)


def _build_users_upgrade_candidate(base, patch, *, candidate_id):
    """Admit exactly the one offline conversion of sign-in rules into users (#952).

    Only login rules change: every old rule is removed and the users added,
    so the candidate is in the users form and every other section is carried
    unchanged. Independently of how the conversion chose its users, every
    address that held Administrator keeps an Administrator user, and no
    address gains Administrator (a converted hosted-domain person gets at
    most Staff). SQL's activation guard repeats the first rule.
    """
    base_schema = schema_for(base.document())
    if base_schema not in UPGRADE_BASES:
        _invalid()
    result = _build_records(
        base,
        patch,
        candidate_id=candidate_id,
        schema=users.SCHEMA,
        sections={"login_rules"},
        base_schema=base_schema,
        limit=UPGRADE_LIMIT,
    )
    administrators = {
        record["values"]["email"]
        for record in base.document()["sections"]["login_rules"]
        if record["values"]["kind"] == "address"
        and "administrator" in record["values"]["roles"]
    }
    kept = {
        record["values"]["email"]
        for record in result.candidate.document()["sections"]["login_rules"]
        if record["values"]["role"] == "administrator"
    }
    if kept != administrators:
        _invalid()
    return result


def _build_reports_upgrade_candidate(base, patch, *, candidate_id):
    """Admit exactly the one offline conversion of the digests (#1786).

    The patch must be the base's own conversion (``reports_conversion``):
    every Daily and Weekly digest record, and nothing else, gets its report
    values, which replace the digest values whole (an ordinary update
    merges). Every other record is carried unchanged, so the candidate is
    the base in ``campaign-series-v12``. The base must already be in the
    users form; ``upgrade-users`` converts sign-in rules first.
    """
    from .reports_conversion import upgrade_patch

    if not isinstance(base, ConfigurationVersion) or not isinstance(candidate_id, UUID):
        raise TypeError("Explicit configuration and candidate identities are required.")
    document = base.document()
    if (
        candidate_id == base.version_id
        or not users.uses_users(document)
        or type(patch) is not list
        or not 1 <= len(patch) <= UPGRADE_LIMIT
        or patch != upgrade_patch(document)
    ):
        _invalid()
    with trusted_content():
        if (
            parse_version(
                document, validate_sections=validator_for(schema_for(document))
            )
            != base
        ):
            _invalid()
    carried = records_of(document)
    replaced = {item["id"]: item["values"] for item in patch}
    for row in document["sections"]["schedules"]:
        if row["id"] in replaced:
            row["values"] = replaced[row["id"]]
    document["version_id"] = str(candidate_id)
    document["predecessor_digest"] = base.digest
    with trusted_content(carried):
        candidate = parse_version(
            document, validate_sections=validator_for(reports.SCHEMA)
        )
    canonical_patch = json.dumps(
        patch, sort_keys=True, ensure_ascii=False, separators=(",", ":")
    ).encode("utf-8")
    fingerprint = hashlib.sha256(
        base.digest.encode("ascii") + canonical_patch
    ).hexdigest()
    return PatchedConfiguration(candidate, canonical_patch, fingerprint)


def candidate_operation(patch):
    """The one operation identity a confirmation patch names, or refuse.

    A confirmation binds every seeded origin and assignment to the request
    that carries it; the request identity is not known to the builder, so the
    patch must name exactly one, which intake and the installer then hold to
    the request's own identity.
    """
    operations = {
        item["values"].get("operation_id")
        for item in patch
        if type(item) is dict
        and type(item.get("values")) is dict
        and item["values"].get("kind") == "assignment"
    }
    if len(operations) != 1:
        _invalid()
    return operations.pop()


BUILDERS = MappingProxyType(
    {
        "parish-integrations-patch-v1": _build_v1_candidate,
        POLICY_REQUEST_SCHEMA: _build_v2_candidate,
        CAMPAIGN_REQUEST_SCHEMA: _build_v3_candidate,
        MINISTRY_REQUEST_SCHEMA: _build_v4_candidate,
        MINISTRY_RECOVERY_SCHEMA: _build_recovery_ministry_candidate,
        CONTENT_REQUEST_SCHEMA: _build_v5_candidate,
        CONTENT_RECOVERY_SCHEMA: _build_recovery_content_candidate,
        CREDENTIAL_REQUEST_SCHEMA: _build_credential_candidate,
        SETUP_REQUEST_SCHEMA: build_setup_candidate,
        USERS_SETUP_REQUEST_SCHEMA: build_users_setup_candidate,
        cadence.REQUEST_SCHEMA: _build_cadence_candidate,
        cadence.RECOVERY_SCHEMA: _build_recovery_cadence_candidate,
        cadence.CREDENTIAL_SCHEMA: _build_credential_cadence_candidate,
        "operator-recovery-patch-v1": _build_recovery_candidate,
        "operator-recovery-patch-v2": _build_recovery_v2_candidate,
        "operator-recovery-bootstrap-v1": _build_recovery_bootstrap_candidate,
        CHAIR_REQUEST_SCHEMA: _build_chair_seed_candidate,
        users.UPGRADE_REQUEST_SCHEMA: _build_users_upgrade_candidate,
        reports.UPGRADE_REQUEST_SCHEMA: _build_reports_upgrade_candidate,
        users.REQUEST_SCHEMA: _build_users_candidate,
        users.CREDENTIAL_SCHEMA: _build_users_credential_candidate,
        users.RECOVERY_SCHEMA: _build_users_recovery_candidate,
    }
)


def build_candidate(base, patch, *, candidate_id, request_schema=None):
    """Dispatch a stored request format, or the current format for new intent."""
    try:
        builder = BUILDERS[
            default_schema(base, patch) if request_schema is None else request_schema
        ]
    except (KeyError, TypeError):
        raise ConfigError("Unsupported configuration request schema.") from None
    return builder(base, patch, candidate_id=candidate_id)


def default_schema(base, patch):
    """Choose a new intent schema while keeping every stored retry discriminator."""
    # A users configuration (#952) has one format for every ordinary edit.
    # Only the base decides: no patch converts sign-in rules into users.
    if isinstance(base, ConfigurationVersion) and users.uses_users(base.document()):
        return users.REQUEST_SCHEMA
    if (
        isinstance(base, ConfigurationVersion) and cadence.uses_cadence(base.document())
    ) or (
        type(patch) is list
        and any(
            type(item) is dict
            and item.get("section") == "integrations"
            and type(item.get("values")) is dict
            and type(item["values"].get("settings")) is dict
            and set(cadence.CADENCE_SETTINGS) & item["values"]["settings"].keys()
            for item in patch
        )
    ):
        return cadence.REQUEST_SCHEMA
    if (
        isinstance(base, ConfigurationVersion)
        and "content" in base.document()["sections"]
    ) or (
        type(patch) is list
        and any(
            type(item) is dict and item.get("section") == "content" for item in patch
        )
    ):
        return CONTENT_REQUEST_SCHEMA
    if (
        isinstance(base, ConfigurationVersion)
        and base.document()["sections"].get("ministries")
    ) or (
        type(patch) is list
        and any(
            type(item) is dict and item.get("section") == "ministries" for item in patch
        )
    ):
        return MINISTRY_REQUEST_SCHEMA
    if (
        isinstance(base, ConfigurationVersion)
        and any(
            base.document()["sections"].get(name) for name in ("campaigns", "schedules")
        )
    ) or (
        type(patch) is list
        and any(
            type(item) is dict and item.get("section") in ("campaigns", "schedules")
            for item in patch
        )
    ):
        return CAMPAIGN_REQUEST_SCHEMA
    policy = isinstance(base, ConfigurationVersion) and base.document()["sections"].get(
        "login_rules"
    )
    touches_policy = type(patch) is list and any(
        type(item) is dict and item.get("section") == "login_rules" for item in patch
    )
    return POLICY_REQUEST_SCHEMA if policy or touches_policy else REQUEST_SCHEMA
