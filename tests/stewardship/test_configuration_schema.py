"""Pure non-secret schema validation, including hostile types and private errors."""

import base64
from uuid import uuid4

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from parishkit.config import ConfigError
from parishkit.stewardship.accounts.authority import ConfigurationVersion, parse_version
from parishkit.stewardship.accounts.configuration_schema import (
    INTEGRATION_FIELDS,
)
from parishkit.stewardship.accounts.configuration_snapshots import prepare_snapshot

from .backup_keys import OLD_STORED_KEY, private_key, public_pem, stored
from .configuration_factory import configuration_document, configuration_version

# The stored form of a throwaway ML-KEM-1024 key (2,120 characters).
PUBLIC_KEY = stored(private_key())
# A stored-form RSA key, as the unreleased RSA design wrote it: no longer
# admitted. A fixed throwaway public key, so its test ID is stable.
RSA_STORED = base64.b64encode(
    rsa.generate_private_key(public_exponent=65537, key_size=2048)
    .public_key()
    .public_bytes(
        serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
    )
).decode("ascii")


@pytest.mark.parametrize("kind,fields", INTEGRATION_FIELDS.items())
def test_supported_integration_shapes(kind, fields):
    """Every supported integration accepts explicit metadata, never credentials."""
    document = configuration_document()
    document["sections"]["integrations"][0]["values"] = {
        "kind": kind,
        "settings": {
            name: {
                "email": "staff@example.org",
                "url": "https://drive.google.com/drive/folders/1AbCdEfGhIjKlMn",
                "text": "example-id",
                "backup_public_key": PUBLIC_KEY,
            }[value_type]
            for name, value_type in fields.items()
        },
        "credential_fingerprint": None,
    }
    assert configuration_version(document).document() == document


@pytest.mark.parametrize(
    "target",
    [
        "https://backup.example.org/bucket",
        "https://drive.google.com/drive/folders/1AbCdEfGhIjKlMn?usp=sharing",
        "1AbCdEfGhIjKlMn",
        7,
    ],
)
def test_backup_target_must_be_a_canonical_drive_folder_link(target):
    """A YAML request cannot apply a destination the off-site copy cannot use."""
    document = configuration_document()
    document["sections"]["integrations"][0]["values"] = {
        "kind": "backup",
        "settings": {"target": target},
        "credential_fingerprint": None,
    }
    with pytest.raises(ConfigError):
        configuration_version(document)


def backup_key_document(key, fingerprint=None):
    """A document whose one integration is the backup key ``key``."""
    document = configuration_document()
    document["sections"]["integrations"][0]["values"] = {
        "kind": "backup_key",
        "settings": {"public_key": key},
        "credential_fingerprint": fingerprint,
    }
    return document


def test_the_stored_backup_key_form_validates():
    """The stored ML-KEM-1024 form, and nothing older, is admitted (#2548)."""
    assert len(PUBLIC_KEY) == 2120
    document = backup_key_document(PUBLIC_KEY)
    assert configuration_version(document).document() == document


@pytest.mark.parametrize(
    "key,fingerprint",
    [
        ("example-id", None),
        # No older form (no backward compatibility, #2548): an X25519 line,
        # padded or not, or the unreleased RSA design's stored form.
        (OLD_STORED_KEY, None),
        (OLD_STORED_KEY.rstrip("="), None),
        (RSA_STORED, None),
        # Surrounding whitespace, Unicode or not.
        (PUBLIC_KEY + "\u00a0", None),
        (PUBLIC_KEY + "\n", None),
        (" " + PUBLIC_KEY, None),
        # The PEM itself, or a damaged stored form, is not the stored form.
        (public_pem(private_key()), None),
        (PUBLIC_KEY[:-8], None),
        ("A" * 2121, None),
        ('{"public_key": "' + PUBLIC_KEY + '"}', None),
        (PUBLIC_KEY, "a" * 64),
        (OLD_STORED_KEY, "a" * 64),
        (7, None),
    ],
    # Fixed IDs: several keys are generated per process, so IDs taken from
    # the values would differ between the host's and the image's collection
    # (test_compose's parity check) and between runs.
    ids=[
        "not-base64",
        "x25519",
        "x25519-unpadded",
        "rsa",
        "nbsp",
        "trailing-newline",
        "leading-space",
        "pem",
        "truncated",
        "too-long",
        "json",
        "with-fingerprint",
        "x25519-with-fingerprint",
        "not-a-string",
    ],
)
def test_backup_key_must_be_one_canonical_usable_public_key(key, fingerprint):
    """The stored backup key is an admitted public key and nothing else."""
    with pytest.raises(ConfigError):
        configuration_version(backup_key_document(key, fingerprint))


@pytest.mark.parametrize(
    "name,valid",
    [
        ("St. Example Stewardship", True),
        ("Parroquia Señora, Corresponsabilidad", True),
        ("", False),
        (" padded ", False),
        ("Evil <a@example.org>", False),
        ("two\nlines", False),
        ("x" * 101, False),
        (7, False),
    ],
)
def test_email_integration_accepts_only_a_clean_optional_from_name(name, valid):
    """The From name is optional, canonical and never an address in disguise."""
    document = configuration_document()
    document["sections"]["integrations"][0]["values"] = {
        "kind": "email",
        "settings": {
            "sender": "staff@example.org",
            "reply_to": "office@example.org",
            "sender_name": name,
        },
        "credential_fingerprint": None,
    }
    if valid:
        assert configuration_version(document).document() == document
    else:
        with pytest.raises(ConfigError):
            configuration_version(document)


@pytest.mark.parametrize(
    "field,value",
    [
        ("name", ""),
        ("name", " x "),
        ("name", "a" * 255),
        ("name", "bad\x7f"),
        ("website", "https://user:private-secret@example.org"),
        ("website", "https://example.org/?token=private-secret"),
        ("website", "https://example.org/#private-secret"),
        ("website", "file:///tmp/a"),
        ("website", 1),
        ("timezone", "No/Such_Zone"),
        ("timezone", "/etc/passwd"),
        ("phone", "+11025550123"),
        ("phone", 2025550123),
        ("branding", []),
        ("branding", {}),
        ("unknown_private_key", "private-secret"),
    ],
)
def test_parish_rejects_invalid_or_unknown_fields(field, value):
    """Invalid private values never appear in user-visible validation errors."""
    document = configuration_document()
    document["sections"]["parish"][0]["values"][field] = value
    with pytest.raises(ConfigError) as error:
        configuration_version(document)
    assert "private-secret" not in str(error.value)
    assert "unknown_private_key" not in str(error.value)


@pytest.mark.parametrize(
    "value", ["not-uuid", "AAAAAAAA-BBBB-CCCC-DDDD-EEEEEEEEEEEE", 12]
)
def test_branding_requires_canonical_opaque_references(value):
    """Unvalidated paths or implicit identifier encodings cannot reach projections."""
    document = configuration_document()
    document["sections"]["parish"][0]["values"]["branding"]["large"] = value
    with pytest.raises(ConfigError):
        configuration_version(document)


@pytest.mark.parametrize(
    "field,value",
    [
        ("kind", []),
        ("kind", "unknown"),
        ("settings", []),
        ("settings", {"api_key": "private-secret"}),
        ("settings", {"organization_id": "x", "api_key": "private-secret"}),
        ("credential_fingerprint", "private-secret"),
        ("credential_fingerprint", 1),
        ("extra", "private-secret"),
    ],
)
def test_integration_rejects_arbitrary_metadata(field, value):
    """There is no untyped metadata escape hatch for plaintext credentials."""
    document = configuration_document()
    document["sections"]["integrations"][0]["values"][field] = value
    with pytest.raises(ConfigError) as error:
        configuration_version(document)
    assert "private-secret" not in str(error.value)


def test_future_sections_and_duplicate_singletons_fail_closed():
    """Only empty future sections are tolerated; implemented records are unique."""
    for section in ("campaigns", "parish", "integrations"):
        document = configuration_document()
        record = {"id": str(uuid4()), "values": {}}
        if section == "integrations":
            record["values"] = document["sections"][section][0]["values"]
        document["sections"].setdefault(section, []).append(record)
        with pytest.raises(ConfigError):
            configuration_version(document)
    document = configuration_document()
    document["sections"]["parish"] = []
    with pytest.raises(ConfigError):
        configuration_version(document)
    document = configuration_document()
    document["sections"]["campaigns"] = []
    configuration_version(document)


def test_preparation_revalidates_before_opening_database():
    """A permissive envelope parser cannot inject secrets into persisted JSON."""
    document = configuration_document()
    document["sections"]["parish"][0]["values"]["api_key"] = "private-secret"
    forged = parse_version(document, validate_sections=lambda unused: None)
    with pytest.raises(ConfigError):
        prepare_snapshot(forged, actor_id=None, correlation_id=uuid4())
    valid = configuration_version()
    with pytest.raises(ConfigError, match="metadata"):
        prepare_snapshot(
            ConfigurationVersion(uuid4(), None, valid.canonical),
            actor_id=None,
            correlation_id=uuid4(),
        )


@pytest.mark.parametrize(
    "version,actor,correlation",
    [
        ({}, None, uuid4()),
        (configuration_version(), "private", uuid4()),
        (configuration_version(), None, "private"),
    ],
)
def test_storage_attribution_rejects_invalid_types_before_io(
    version, actor, correlation
):
    """A caller cannot reach a transaction using malformed authority metadata."""
    with pytest.raises(TypeError):
        prepare_snapshot(version, actor_id=actor, correlation_id=correlation)


def test_history_walk_rejects_cycles_without_a_recursion_limit():
    """Even malformed imported graphs terminate; long legitimate chains work."""
    from types import SimpleNamespace

    from parishkit.stewardship.accounts.configuration_snapshots import _history

    head = SimpleNamespace(pk=uuid4(), predecessor=None)
    head.predecessor = head
    with pytest.raises(ConfigError, match="cycle"):
        list(_history(head))
    head = None
    for _ in range(1100):
        head = SimpleNamespace(pk=uuid4(), predecessor=head)
    assert len(list(_history(head))) == 1100


@pytest.mark.parametrize(
    "zone", ["America", "Europe", "Etc", "US", "posix", "private-zone"]
)
def test_nonleaf_timezone_rejected_without_path_disclosure(zone):
    """User input is only looked up in a leaf-name set, never opened as a path."""
    document = configuration_document()
    document["sections"]["parish"][0]["values"]["timezone"] = zone
    with pytest.raises(ConfigError) as error:
        configuration_version(document)
    assert zone not in str(error.value)


def test_timezone_validation_ignores_host_only_catalog(tmp_path):
    """An OS-installed zone outside the pinned application catalog stays invalid."""
    import zoneinfo
    from importlib.resources import files

    (tmp_path / "HostOnly").write_bytes(
        files("tzdata.zoneinfo").joinpath("UTC").read_bytes()
    )
    old_path = zoneinfo.TZPATH
    try:
        zoneinfo.reset_tzpath([str(tmp_path)])
        assert zoneinfo.ZoneInfo.no_cache("HostOnly").key == "HostOnly"
        document = configuration_document()
        document["sections"]["parish"][0]["values"]["timezone"] = "HostOnly"
        with pytest.raises(ConfigError):
            configuration_version(document)
        # The normal bundled leaf remains valid even with the OS path replaced.
        configuration_version()
    finally:
        zoneinfo.reset_tzpath(old_path)


@pytest.mark.parametrize("failure", [OSError, UnicodeError, ModuleNotFoundError])
def test_timezone_catalog_failure_is_safe(monkeypatch, failure):
    """Broken installations fail closed without exposing resource paths."""
    from parishkit.stewardship import schema_primitives as schema

    def fail(package):
        """Simulate unreadable/corrupt/missing installed resources, not input files."""
        raise failure("private-resource-location")

    schema.timezone_names.cache_clear()
    monkeypatch.setattr(schema, "files", fail)
    try:
        with pytest.raises(
            schema.SchemaEnvironmentError, match="catalog is unavailable"
        ) as error:
            configuration_version()
        assert "private-resource-location" not in str(error.value)
    finally:
        schema.timezone_names.cache_clear()


def test_frozen_catalog_ignores_changed_dependency(monkeypatch):
    """Changing the installed tzdata catalog cannot change the v1 accepted set."""
    from parishkit.stewardship import schema_primitives as schema

    original = schema.files
    requests = []

    def only_application_data(package):
        """A missing or changed dependency must never be consulted for membership."""
        requests.append(package)
        if package == "tzdata":
            raise ModuleNotFoundError("Synthetic upgraded dependency")
        return original(package)

    schema.timezone_names.cache_clear()
    monkeypatch.setattr(schema, "files", only_application_data)
    try:
        configuration_version()
        assert requests == [schema.SCHEMA_ASSET_PACKAGE]
    finally:
        schema.timezone_names.cache_clear()


def test_frozen_catalog_digest_rejects_asset_drift(tmp_path, monkeypatch):
    """A damaged or silently regenerated schema asset is an installation error."""
    from parishkit.stewardship import schema_primitives as schema

    (tmp_path / "timezone_names_v1.txt").write_text("Synthetic/NewZone\n")
    monkeypatch.setattr(schema, "files", lambda package: tmp_path)
    schema.timezone_names.cache_clear()
    try:
        with pytest.raises(schema.SchemaEnvironmentError):
            configuration_version()
    finally:
        schema.timezone_names.cache_clear()


def test_unknown_schema_never_selects_current_validator():
    """Unknown stored discriminators are rejected, not silently upgraded."""
    from parishkit.stewardship.accounts.configuration_schema import validator_for

    with pytest.raises(ConfigError, match="Unsupported"):
        validator_for("private-unknown-schema")


def test_wheel_includes_frozen_schema_catalog(tmp_path):
    """Normal credential-free package builds retain the exact application asset,
    and every help topic (#2606)."""
    import hashlib
    import subprocess
    import sys
    from pathlib import Path
    from zipfile import ZipFile

    from parishkit.stewardship.schema_primitives import _TIMEZONE_NAMES_SHA256

    subprocess.run(
        [
            sys.executable,
            "-m",
            "build",
            "--wheel",
            "--no-isolation",
            "--outdir",
            str(tmp_path),
        ],
        cwd=Path(__file__).resolve().parents[2],
        check=True,
        capture_output=True,
        text=True,
        timeout=60,
    )
    with ZipFile(next(tmp_path.glob("*.whl"))) as wheel:
        payload = wheel.read("parishkit/stewardship/accounts/timezone_names_v1.txt")
        names = set(wheel.namelist())
    topics = Path(__file__).resolve().parents[2] / "src/parishkit/stewardship/help/en"
    shipped = {f"parishkit/stewardship/help/en/{p.name}" for p in topics.glob("*.md")}
    assert shipped and shipped <= names
    assert hashlib.sha256(payload).hexdigest() == _TIMEZONE_NAMES_SHA256


@pytest.mark.parametrize(
    "value,valid",
    [
        ("https://giving.example.org/app/giving/Parish-1?tab=home", True),
        ("https://giving.example.org/give#top", True),
        ("https://user:private-secret@giving.example.org/", False),
        ("http://giving.example.org/?tab=home", False),
    ],
)
def test_online_giving_link_allows_query_but_not_credentials(value, valid):
    """Giving providers need query parameters; credentials and plain HTTP stay out."""
    document = configuration_document()
    document["sections"]["parish"][0]["values"]["online_giving_url"] = value
    if valid:
        assert configuration_version(document).document() == document
    else:
        with pytest.raises(ConfigError) as error:
            configuration_version(document)
        assert "private-secret" not in str(error.value)
