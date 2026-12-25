"""Independent, non-secret YAML candidates for pure and PostgreSQL tests."""

from uuid import uuid4

from parishkit.stewardship.accounts.authority import parse_version
from parishkit.stewardship.accounts.configuration_schema import validate_sections

# The synthetic parish timezone. A regression test swaps in a legacy alias,
# which Debian's PostgreSQL tzdata no longer ships, to prove SQL normalizes it.
PARISH_TIMEZONE = "America/New_York"

# The query of the backup runbook's repair of a restored set whose settings
# file and database disagree (#3805): it prints the active.yaml that names the
# database's active version, or nothing when a save stands at yaml_activated,
# which the repair would leave blocking the queue. test_activation_postgresql.py
# runs it, and test_authority.py holds the runbook to it.
REPAIRED_MANIFEST_SQL = r"""SELECT format(
     E'digest: %L\nschema_version: 1\nversion_id: %L', v.digest, v.id)
     FROM stewardship_system_configuration c
     JOIN stewardship_configuration_version v ON v.id = c.active_configuration_id
     WHERE 'yaml_activated' NOT IN (SELECT DISTINCT ON (request_id) state
     FROM stewardship_config_checkpoint ORDER BY request_id, sequence DESC)"""


def configuration_document():
    """Create fresh IDs and public synthetic metadata without shared mutation."""
    return {
        "schema_version": 1,
        "version_id": str(uuid4()),
        "predecessor_digest": None,
        "sections": {
            "parish": [
                {
                    "id": str(uuid4()),
                    "values": {
                        "name": "Example Parish",
                        "website": "https://parish.example.org/",
                        "timezone": PARISH_TIMEZONE,
                        "phone": "+12025550123",
                        "branding": {
                            name: str(uuid4())
                            for name in ("large", "menu", "icon", "favicon")
                        },
                    },
                }
            ],
            "integrations": [
                {
                    "id": str(uuid4()),
                    "values": {
                        "kind": "parishsoft",
                        "settings": {"organization_id": "12345"},
                        "credential_fingerprint": "a" * 64,
                    },
                }
            ],
        },
    }


def configuration_version(document=None):
    """Pass every fixture through the same strict parser as the storage service."""
    return parse_version(
        configuration_document() if document is None else document,
        validate_sections=validate_sections,
    )


def successor_document(version):
    """Preserve record IDs while advancing the immutable configuration envelope."""
    document = version.document()
    document["version_id"] = str(uuid4())
    document["predecessor_digest"] = version.digest
    document["sections"]["parish"][0]["values"]["name"] = "Updated Example Parish"
    return document
