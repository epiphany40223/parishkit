"""Immutable prepared YAML snapshots and their protected normalized projections.

Preparation is not activation. The request/installer increment will add the
runtime active pointer and atomic activation effects; no active flag on these
historical rows can become an independent configuration authority.
"""

from django.db import models
from django.db.models.lookups import In

from parishkit.stewardship.storage import ImmutableRecord
from parishkit.stewardship.web import dates
from parishkit.stewardship.web.design_tokens import PALETTES


class AppliedConfigurationVersion(ImmutableRecord):
    """A canonical candidate, prepared atomically with all its projections.

    The primary key is the authoritative YAML version UUID. ``record_id`` on a
    projection is instead that YAML record's stable identity across versions.
    Validation evidence names the concrete schema and exact normalized digest,
    never raw validation errors or secret-bearing input.
    """

    digest = models.CharField(max_length=64, unique=True)
    schema_version = models.PositiveSmallIntegerField()
    predecessor = models.ForeignKey(
        "self",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="successors",
    )
    canonical_document = models.JSONField()
    normalized_digest = models.CharField(max_length=64)
    validation_schema = models.CharField(max_length=64)

    class Meta:
        db_table = "stewardship_configuration_version"
        constraints = [
            models.UniqueConstraint(
                models.Value(1),
                condition=models.Q(predecessor__isnull=True),
                name="configuration_single_root",
            ),
            models.CheckConstraint(
                condition=models.Q(schema_version=1), name="configuration_schema_v1"
            ),
            models.CheckConstraint(
                condition=models.Q(
                    validation_schema__in=[
                        "parish-integrations-v1",
                        "foundation-policy-v2",
                        "campaign-foundation-v3",
                        "bootstrap-policy-v1",
                        "ministry-activity-v4",
                        "campaign-content-v5",
                        "source-cadence-v8",
                        "users-v10",
                        "bootstrap-users-v10",
                        "campaign-series-v11",
                        "campaign-series-v12",
                    ]
                ),
                name="configuration_validation_schema",
            ),
            models.CheckConstraint(
                condition=models.Q(digest__regex=r"^[0-9a-f]{64}$")
                & models.Q(normalized_digest__regex=r"^[0-9a-f]{64}$"),
                name="configuration_valid_digests",
            ),
            models.CheckConstraint(
                condition=~models.Q(predecessor_id=models.F("id")),
                name="configuration_not_own_predecessor",
            ),
            # A document without a palette gives NULL, which passes: teal. A
            # JSON null does not. The codes are compared as JSON's text.
            models.CheckConstraint(
                condition=In(
                    models.Func(
                        models.F("canonical_document"),
                        template="(%(expressions)s"
                        " #> '{sections,parish,0,values,palette}')::text",
                        output_field=models.TextField(),
                    ),
                    tuple(f'"{code}"' for code in PALETTES),
                ),
                name="configuration_palette",
            ),
        ]

    @property
    def palette(self):
        """The code of the parish's palette (#3012); None, none chosen, is teal.

        It lives only in the document, with no column on ``Parish``: the
        offline users upgrade reads and writes that table before any
        migration newer than the users swap, so a new column would break it.
        """
        parishes = self.canonical_document["sections"].get("parish")
        return parishes[0]["values"].get("palette") if parishes else None


class Parish(ImmutableRecord):
    """One immutable parish profile for each prepared YAML version, never a tenant.

    Campaigns and audits may protect a specific profile version without making
    its display name/timezone mutable or cascading parish history into a campaign.
    The preparation service preserves record_id through the predecessor chain.
    """

    configuration = models.OneToOneField(
        AppliedConfigurationVersion, on_delete=models.PROTECT, related_name="parish"
    )
    record_id = models.UUIDField(db_index=True)
    name = models.CharField(max_length=254)
    website = models.URLField(max_length=2048)
    timezone = models.CharField(max_length=254)
    phone = models.CharField(max_length=12)
    large_logo_id = models.UUIDField()
    menu_logo_id = models.UUIDField()
    icon_logo_id = models.UUIDField()
    favicon_id = models.UUIDField()
    # Optional: a canonical document omits the key when no URL is configured.
    online_giving_url = models.URLField(max_length=2048, null=True, blank=True)
    # Optional like the giving URL; unset means the default US long style.
    date_format = models.CharField(max_length=16, null=True, blank=True)

    class Meta:
        db_table = "stewardship_parish"
        # Simple structural checks complement strict service validation. IANA
        # membership uses frozen application schema data, not a drifting server
        # timezone catalog; URL semantics likewise remain in the strict schema.
        constraints = [
            models.CheckConstraint(
                condition=~models.Q(name="") & ~models.Q(timezone=""),
                name="parish_nonempty_identity",
            ),
            models.CheckConstraint(
                condition=models.Q(phone__regex=r"^\+1[2-9][0-9]{2}[2-9][0-9]{6}$"),
                name="parish_us_phone",
            ),
            models.CheckConstraint(
                condition=models.Q(website__iregex=r"^https?://"),
                name="parish_website_scheme",
            ),
            models.CheckConstraint(
                condition=models.Q(online_giving_url__isnull=True)
                | models.Q(online_giving_url__iregex=r"^https://"),
                name="parish_online_giving_https",
            ),
            models.CheckConstraint(
                condition=models.Q(date_format__isnull=True)
                | models.Q(date_format__in=dates.FORMATS),
                name="parish_date_format",
            ),
        ]


class AppliedIntegration(ImmutableRecord):
    """Explicitly allowlisted non-secret settings and credential fingerprints."""

    configuration = models.ForeignKey(
        AppliedConfigurationVersion,
        on_delete=models.PROTECT,
        related_name="integrations",
    )
    record_id = models.UUIDField()
    kind = models.CharField(max_length=32)
    settings = models.JSONField()
    credential_fingerprint = models.CharField(max_length=64, null=True, blank=True)

    class Meta:
        db_table = "stewardship_applied_integration"
        constraints = [
            models.UniqueConstraint(
                fields=["configuration", "kind"], name="configuration_integration_kind"
            ),
            models.UniqueConstraint(
                fields=["configuration", "record_id"],
                name="configuration_integration_id",
            ),
            models.CheckConstraint(
                condition=models.Q(
                    kind__in=[
                        "parishsoft",
                        "google_oauth",
                        "google_workspace",
                        "email",
                        "slack",
                        "backup",
                        "backup_key",
                    ]
                ),
                name="integration_known_kind",
            ),
            models.CheckConstraint(
                condition=models.Q(credential_fingerprint__isnull=True)
                | models.Q(credential_fingerprint__regex=r"^[0-9a-f]{64}$"),
                name="integration_safe_fingerprint",
            ),
        ]
