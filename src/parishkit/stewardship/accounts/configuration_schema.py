"""Strict non-secret schema for the first configuration preparation increment.

This is intentionally not the complete product schema: nonempty sections owned
by later packages fail closed. Extend their schemas before preparing documents
that contain them. Neither arbitrary JSON nor caller-supplied validators may
bypass this boundary when persisting canonical documents.
"""

import re
from types import MappingProxyType

from parishkit.config import ConfigError
from parishkit.stewardship.campaigns.configuration import validate_campaign_sections
from parishkit.stewardship.schema_primitives import (
    SchemaEnvironmentError as SchemaEnvironmentError,
)
from parishkit.stewardship.schema_primitives import (
    invalid,
    text,
    timezone_names,
    typed,
)
from parishkit.stewardship.sender_name import clean_sender_name
from parishkit.stewardship.web import dates
from parishkit.stewardship.web.design_tokens import PALETTES

from . import reports_schema, series_schema, source_cadence_schema, users_schema
from .bootstrap_schema import (
    BOOTSTRAP_SCHEMA,
    USERS_BOOTSTRAP_SCHEMA,
    validate_bootstrap_sections,
    validate_users_bootstrap_sections,
)
from .content_schema import SCHEMA as CONTENT_SCHEMA
from .content_schema import validate_content_records
from .ministry_activity import SCHEMA as MINISTRY_SCHEMA
from .ministry_activity import validate_records as validate_ministry_records

VALIDATION_SCHEMA = "parish-integrations-v1"
# Every key of the parish's values. The campaign setup file decides about each
# one (campaign_setup_file.PARISH), so a new one fails its test until somebody has.
PARISH_KEYS = frozenset({"name", "website", "timezone", "phone", "branding"})
OPTIONAL_PARISH_KEYS = frozenset({"online_giving_url", "date_format", "palette"})
FINGERPRINT_PATTERN = r"[0-9a-f]{64}"
INTEGRATION_FIELDS = {
    "parishsoft": {"organization_id": "text"},
    "google_oauth": {"client_id": "text"},
    "google_workspace": {"delegated_email": "email"},
    "email": {"sender": "email", "reply_to": "email"},
    "slack": {"channel_id": "text"},
    "backup": {"target": "url"},
    # The public key backups are sealed to (#198); never a private key. Its
    # own type: the stored ML-KEM-1024 form is longer than other text
    # settings (``_backup_public_key``, #2548).
    "backup_key": {"public_key": "backup_public_key"},
}


def _validate_v1_sections(document):
    """Validate an envelope-normalized document before any database writes.

    Only the configured parish profile and non-secret integration metadata are
    admitted here. Branding references identify already normalized media objects;
    upload decoding and existence checks remain ARC-03/ADM-03 responsibilities.
    """
    sections = document["sections"]
    if any(
        records
        for name, records in sections.items()
        if name not in {"parish", "integrations"}
    ):
        invalid()
    parishes = sections.get("parish", [])
    if len(parishes) != 1:
        invalid()
    parish = parishes[0]["values"]
    if set(parish) - OPTIONAL_PARISH_KEYS != PARISH_KEYS:
        invalid()
    text(parish["name"])
    typed(parish["website"], "url")
    # Optional and absent when unset; Families are only ever sent to HTTPS.
    if "online_giving_url" in parish:
        typed(parish["online_giving_url"], "link")
        if not parish["online_giving_url"].lower().startswith("https://"):
            invalid()
    # Optional and absent in documents written before the setting existed.
    if "date_format" in parish and parish["date_format"] not in dates.FORMATS:
        invalid()
    if "palette" in parish and parish["palette"] not in tuple(PALETTES):
        invalid()
    text(parish["timezone"])
    if parish["timezone"] not in timezone_names():
        invalid()
    if (
        type(parish["phone"]) is not str
        or re.fullmatch(r"\+1[2-9][0-9]{2}[2-9][0-9]{6}", parish["phone"]) is None
    ):
        invalid()
    branding = parish["branding"]
    if not isinstance(branding, dict) or set(branding) != {
        "large",
        "menu",
        "icon",
        "favicon",
    }:
        invalid()
    for reference in branding.values():
        typed(reference, "uuid")
    seen = set()
    for record in sections.get("integrations", []):
        values = record["values"]
        if set(values) != {"kind", "settings", "credential_fingerprint"}:
            invalid()
        kind = values["kind"]
        if type(kind) is not str or kind not in INTEGRATION_FIELDS or kind in seen:
            invalid()
        seen.add(kind)
        settings = values["settings"]
        fields = INTEGRATION_FIELDS[kind]
        # The email From name is optional and absent when unset.
        optional = {"sender_name"} if kind == "email" else set()
        if not isinstance(settings, dict) or set(settings) - optional != set(fields):
            invalid()
        for name, value_type in fields.items():
            # The backup key is checked whole by _backup_public_key below.
            if value_type != "backup_public_key":
                typed(settings[name], value_type)
        if "sender_name" in settings:
            try:
                name = clean_sender_name(settings["sender_name"])
            except ValueError:
                invalid()
            if not name or name != settings["sender_name"]:
                invalid()
        if kind == "backup":
            _drive_folder(settings["target"])
        if kind == "backup_key":
            _backup_public_key(settings["public_key"], values)
        fingerprint = values["credential_fingerprint"]
        if fingerprint is not None and (
            type(fingerprint) is not str
            or re.fullmatch(FINGERPRINT_PATTERN, fingerprint) is None
        ):
            invalid()


def _drive_folder(target):
    """Admit only the canonical Drive folder link the off-site copy can use.

    No stored configuration has ever held a ``backup`` record, so this
    tightening changes no historical document's meaning.
    """
    from parishkit.stewardship.backup_drive import folder_id_from_url

    try:
        folder = folder_id_from_url(target)
    except ValueError:
        invalid()
    if target != f"https://drive.google.com/drive/folders/{folder}":
        invalid()


def _backup_public_key(value, values):
    """Admit a backup public key in its stored form only (#2548).

    The stored form is admitted only as the one parser's own output
    (``backup_sealing.parse_stored_key``): base64 of the DER
    SubjectPublicKeyInfo of an ML-KEM-1024 key, 2,120 characters, which
    PostgreSQL's base64 decoding in the activation trigger reads unchanged.
    No older form (an X25519 line or the unreleased RSA design's) is
    admitted, under any validation schema name (operations specification,
    "No older configured key"). The setting has its own limit, 2,120
    characters, the stored form's exact length. The key is public and
    key-less in the credential sense: no installer holds a file for it.
    """
    from parishkit.stewardship.backup_sealing import (
        MAX_STORED_KEY,
        SealError,
        parse_stored_key,
    )

    if values["credential_fingerprint"] is not None:
        invalid()
    text(value, MAX_STORED_KEY)
    try:
        parse_stored_key(value)
    except SealError:
        invalid()


# A historical row chooses its validator, not the currently emitted schema.
# Add future validators and a migration admitting their names; retain old
# functions and their schema data unchanged while historical versions exist.
def _validate_v2_sections(document, policy=None):
    """Extend the frozen parish schema with explicitly versioned login policy.

    ``policy`` replaces the login-rule check for a later schema whose policy
    has another form (the users form of ``users-v10``); every other rule of
    this and the later schemas stays exactly as it was.
    """
    from .policy_schema import validate_policy_records

    records = document["sections"].get("login_rules", [])
    base = document | {
        "sections": {
            key: value
            for key, value in document["sections"].items()
            if key != "login_rules"
        }
    }
    _validate_v1_sections(base)
    (validate_policy_records if policy is None else policy)(records)


def _validate_v3_sections(document, policy=None):
    """Add campaign configuration without reinterpreting historical policy schemas."""
    if not document["sections"].get("login_rules"):
        invalid()
    base = document | {
        "sections": {
            name: records
            for name, records in document["sections"].items()
            if name not in {"campaigns", "schedules"}
        }
    }
    _validate_v2_sections(base, policy)
    validate_campaign_sections(document)


def _validate_v4_sections(document, policy=None):
    """Add local Ministry overrides without changing any retained v1-v3 meaning."""
    base = document | {
        "sections": {
            name: records
            for name, records in document["sections"].items()
            if name != "ministries"
        }
    }
    _validate_v3_sections(base, policy)
    validate_ministry_records(document["sections"].get("ministries", []))


def _validate_v5_sections(document, policy=None):
    """Add canonical content without relaxing the frozen prior configuration schemas."""
    base = document | {
        "sections": {
            name: rows
            for name, rows in document["sections"].items()
            if name != "content"
        }
    }
    _validate_v4_sections(base, policy)
    validate_content_records(document)


VALIDATORS = MappingProxyType(
    {
        "parish-integrations-v1": _validate_v1_sections,
        "foundation-policy-v2": _validate_v2_sections,
        "campaign-foundation-v3": _validate_v3_sections,
        MINISTRY_SCHEMA: _validate_v4_sections,
        BOOTSTRAP_SCHEMA: validate_bootstrap_sections,
        USERS_BOOTSTRAP_SCHEMA: validate_users_bootstrap_sections,
        CONTENT_SCHEMA: _validate_v5_sections,
        source_cadence_schema.SCHEMA: source_cadence_schema.validate_sections,
        users_schema.SCHEMA: users_schema.validate_sections,
        series_schema.SCHEMA: series_schema.validate_sections,
        reports_schema.SCHEMA: reports_schema.validate_sections,
    }
)


def validator_for(schema):
    """Resolve an explicit supported historical discriminator without guessing."""
    try:
        return VALIDATORS[schema]
    except KeyError:
        raise ConfigError("Unsupported configuration validation schema.") from None


def validate_sections(document):
    """Validate a newly prepared document using the current emitted schema."""
    validator_for(schema_for(document))(document)


def schema_for(document):
    """Keep legacy documents on their retained schema until new policy is present.

    A document of login rules alone is a bootstrap, in the users form (#993)
    when it holds users. A users-form document with remembered reminder
    series (#469) keeps its schema while the section is present, even empty.
    One holding a report email (#1786) is ``campaign-series-v12``.
    """
    if set(document["sections"]) == {"login_rules"}:
        return (
            USERS_BOOTSTRAP_SCHEMA
            if users_schema.uses_users(document)
            else BOOTSTRAP_SCHEMA
        )
    if users_schema.uses_users(document):
        if reports_schema.uses_reports(document):
            return reports_schema.SCHEMA
        return (
            series_schema.SCHEMA
            if series_schema.SECTION in document["sections"]
            else users_schema.SCHEMA
        )
    if source_cadence_schema.uses_cadence(document):
        return source_cadence_schema.SCHEMA
    if "content" in document["sections"]:
        return CONTENT_SCHEMA
    if document["sections"].get("ministries"):
        return MINISTRY_SCHEMA
    if any(document["sections"].get(name) for name in ("campaigns", "schedules")):
        return "campaign-foundation-v3"
    return (
        "foundation-policy-v2"
        if document["sections"].get("login_rules")
        else VALIDATION_SCHEMA
    )
