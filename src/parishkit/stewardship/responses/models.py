"""Immutable final answers and answer-free, session-bound form metadata.

Baseline rows contain only retained-input references, comparison digests and
lifecycle metadata. No field can store an in-progress answer. Submission rows
are complete historical aggregates; mutable selectors and derived proposals
have separate owners and may never rewrite a submitted Family value.
"""

from django.db import models
from django.db.models import F, Func, Value
from django.db.models.lookups import Exact

from parishkit.stewardship.storage import (
    ImmutableRecord,
    MutableRecord,
    UTCDateTimeField,
)

from .open_answers import additions_open


def shown_shape(name):
    """The check that pairs ``reviewed_view`` with its ``shown_items`` (0143).

    A form not drawn as the reviewed form records no shown items (SQL NULL);
    a reviewed form records a JSON array of entries, possibly empty. The
    baseline and the Submission carry the same check.
    """
    return models.CheckConstraint(
        condition=models.Q(reviewed_view=False, shown_items__isnull=True)
        | (
            models.Q(reviewed_view=True, shown_items__isnull=False)
            & Exact(
                Func(
                    F("shown_items"),
                    function="jsonb_typeof",
                    output_field=models.TextField(),
                ),
                Value("array"),
            )
        ),
        name=name,
    )


class FamilyFormBaseline(MutableRecord):
    """Trusted reviewed inputs, retained independently of the browser's memory."""

    family = models.ForeignKey(
        "stewardship_campaigns.FamilyCampaign", on_delete=models.PROTECT
    )
    # Session UUID is attribution, not the cookie/session key. Keeping it soft
    # allows normal expired-session deletion without deleting response history.
    family_session_id = models.UUIDField()
    mode = models.CharField(max_length=4)
    rehearsal_epoch_id = models.UUIDField(null=True)
    source = models.ForeignKey(
        "stewardship_source.SourceSnapshot", on_delete=models.PROTECT
    )
    configuration = models.ForeignKey(
        "stewardship_accounts.AppliedConfigurationVersion", on_delete=models.PROTECT
    )
    prior_submission = models.ForeignKey(
        "Submission",
        on_delete=models.PROTECT,
        null=True,
        related_name="later_baselines",
    )
    form_schema = models.CharField(max_length=48)
    projection_version = models.CharField(max_length=48)
    projection_digest = models.CharField(max_length=64)
    definition_digest = models.CharField(max_length=64)
    expires_at = UTCDateTimeField()
    state = models.CharField(max_length=12, default="open")
    ended_at = UTCDateTimeField(null=True)
    # What the form showed (#1705, migration 0143): whether it was drawn as
    # the reviewed Family form, and then one entry per census, Ministry or
    # pledge item naming which immutable value it showed. Both are fixed
    # when the baseline is issued and copied, unchanged, to the Submission,
    # so the submit judges the form by the rule it was drawn under. Every
    # new baseline is drawn as the reviewed form (``baselines._shown``); one
    # from before #1705 turned it on is false with no entries.
    reviewed_view = models.BooleanField(default=False, db_default=False)
    shown_items = models.JSONField(null=True)

    immutable_fields = MutableRecord.immutable_fields + (
        "family_id",
        "family_session_id",
        "mode",
        "rehearsal_epoch_id",
        "source_id",
        "configuration_id",
        "prior_submission_id",
        "form_schema",
        "projection_version",
        "projection_digest",
        "definition_digest",
        "expires_at",
        "reviewed_view",
        "shown_items",
    )

    class Meta(MutableRecord.Meta):
        db_table = "stewardship_family_form_baseline"
        indexes = [
            models.Index(fields=["state", "expires_at"], name="family_baseline_expiry"),
            models.Index(
                fields=["family_session_id", "state"], name="family_baseline_session"
            ),
        ]
        constraints = MutableRecord.Meta.constraints + [
            models.CheckConstraint(
                condition=models.Q(mode="live", rehearsal_epoch_id__isnull=True)
                | models.Q(mode="test", rehearsal_epoch_id__isnull=False),
                name="family_baseline_mode_epoch",
            ),
            models.CheckConstraint(
                condition=models.Q(state="open", ended_at__isnull=True)
                | models.Q(
                    state__in=["submitted", "replaced", "cancelled", "expired"],
                    ended_at__isnull=False,
                    ended_at__gte=models.F("created_at"),
                ),
                name="family_baseline_state_shape",
            ),
            models.CheckConstraint(
                condition=models.Q(expires_at__gt=models.F("created_at")),
                name="family_baseline_future_expiry",
            ),
            models.CheckConstraint(
                condition=models.Q(projection_digest__regex=r"^[0-9a-f]{64}$")
                & models.Q(definition_digest__regex=r"^[0-9a-f]{64}$")
                & ~models.Q(form_schema="")
                & ~models.Q(projection_version=""),
                name="family_baseline_contract_identity",
            ),
            shown_shape("family_baseline_shown_shape"),
        ]


class Submission(ImmutableRecord):
    """A complete final answer, never a draft or an Administrator's reviewed edit."""

    family = models.ForeignKey(
        "stewardship_campaigns.FamilyCampaign", on_delete=models.PROTECT
    )
    campaign = models.ForeignKey(
        "stewardship_campaigns.Campaign", on_delete=models.PROTECT
    )
    campaign_sequence = models.PositiveBigIntegerField()
    baseline = models.OneToOneField(FamilyFormBaseline, on_delete=models.PROTECT)
    reviewed_source = models.ForeignKey(
        "stewardship_source.SourceSnapshot",
        on_delete=models.PROTECT,
        related_name="reviewed_submissions",
    )
    validation_source = models.ForeignKey(
        "stewardship_source.SourceSnapshot",
        on_delete=models.PROTECT,
        related_name="validated_submissions",
    )
    configuration = models.ForeignKey(
        "stewardship_accounts.AppliedConfigurationVersion", on_delete=models.PROTECT
    )
    prior_submission = models.ForeignKey("self", on_delete=models.PROTECT, null=True)
    mode = models.CharField(max_length=4)
    rehearsal_epoch_id = models.UUIDField(null=True)
    family_version = models.PositiveBigIntegerField()
    submitted_at = UTCDateTimeField()
    submitted_on = models.DateField()
    form_schema = models.CharField(max_length=48)
    answers = models.JSONField()
    annual_pledge = models.DecimalField(max_digits=14, decimal_places=2, null=True)
    # The Admin (Staff or Administrator) who entered this response for the
    # Family through Open form (#529), or None when the Family entered it.
    # A soft reference like ``actor_id``: no foreign key, so history outlives
    # the portal user. Added by frozen migration 0065.
    entered_by_id = models.UUIDField(null=True)
    # ParishSoft's pledge for the campaign's upcoming financial period in the
    # validation snapshot, recorded at the submit only for a response that
    # answers the financial questions and only with that snapshot's proven
    # giving read, else None (#1753, frozen migration 0136, provisional). The
    # financial stream's A for the pledge; a guard checks it in SQL.
    upcoming_pledge = models.DecimalField(max_digits=24, decimal_places=2, null=True)
    # The baseline's record of what its form showed (#1705, migration 0143),
    # copied unchanged by the submit, so every stream can read what this
    # response's form showed after the baseline itself is gone.
    reviewed_view = models.BooleanField(default=False, db_default=False)
    shown_items = models.JSONField(null=True)
    # How each existing Member's cards (#3319) and the household's (#3376) were
    # answered, All correct or Change details (migration 0247; ``card_answers``),
    # or None from a form opened before that. Only the Family's next form reads
    # them, and ``not_asked``, which its "cannot participate" box needs (#3491).
    # Beside them, for the Family's page, ``unseen`` names the Members the
    # Family never saw (#3483), and ``not_asked`` everybody whose Ministry answer
    # nobody was asked for (#3490), also for the Ministry leaders' contact rule and
    # for which answers Limitations lists (#3497) and whether Staff's decision on one
    # holds (#3495).
    card_answers = models.JSONField(null=True)

    class Meta:
        db_table = "stewardship_submission"
        indexes = [
            models.Index(
                fields=["family", "mode", "submitted_at"], name="submission_family_time"
            ),
            models.Index(fields=["mode", "submitted_on"], name="submission_local_day"),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=["campaign", "mode", "campaign_sequence"],
                name="submission_campaign_sequence",
            ),
            models.UniqueConstraint(
                fields=["family", "mode", "family_version"],
                name="submission_family_version",
            ),
            models.CheckConstraint(
                condition=models.Q(mode="live", rehearsal_epoch_id__isnull=True)
                | models.Q(mode="test", rehearsal_epoch_id__isnull=False),
                name="submission_mode_epoch",
            ),
            models.CheckConstraint(
                condition=models.Q(family_version__gt=0, campaign_sequence__gt=0)
                & ~models.Q(form_schema=""),
                name="submission_version_identity",
            ),
            models.CheckConstraint(
                condition=models.Q(annual_pledge__isnull=True)
                | models.Q(annual_pledge__gte=0, annual_pledge__lte="999999999.99"),
                name="submission_supported_pledge",
            ),
            models.CheckConstraint(
                condition=~models.Q(prior_submission_id=models.F("id")),
                name="submission_not_own_predecessor",
            ),
            shown_shape("submission_shown_shape"),
            models.CheckConstraint(
                condition=models.Q(card_answers__isnull=True)
                | Exact(
                    Func(
                        F("card_answers"),
                        function="jsonb_typeof",
                        output_field=models.TextField(),
                    ),
                    Value("object"),
                ),
                name="submission_card_answers_shape",
            ),
        ]


class ProposedChange(MutableRecord):
    """One atomic Family request with independent decision/execution dimensions."""

    submission = models.ForeignKey(Submission, on_delete=models.PROTECT)
    entity_kind = models.CharField(max_length=20)
    entity_key = models.CharField(max_length=36)
    field = models.CharField(max_length=40)
    baseline_available = models.BooleanField()
    baseline_value = models.JSONField(null=True)
    submitted_value = models.JSONField(null=True)
    current_available = models.BooleanField()
    current_value = models.JSONField(null=True)
    current_source = models.ForeignKey(
        "stewardship_source.SourceSnapshot", on_delete=models.PROTECT
    )
    admin_value_set = models.BooleanField(default=False)
    admin_value = models.JSONField(null=True)
    handling = models.CharField(max_length=12)
    decision = models.CharField(max_length=12, default="unreviewed")
    execution = models.CharField(max_length=20, default="pending")
    superseded_by = models.ForeignKey("self", on_delete=models.PROTECT, null=True)

    immutable_fields = MutableRecord.immutable_fields + (
        "submission_id",
        "entity_kind",
        "entity_key",
        "field",
        "baseline_available",
        "baseline_value",
        "submitted_value",
        "handling",
    )

    class Meta(MutableRecord.Meta):
        db_table = "stewardship_proposed_change"
        constraints = MutableRecord.Meta.constraints + [
            models.UniqueConstraint(
                fields=["submission", "entity_kind", "entity_key", "field"],
                name="proposal_atomic_identity",
            ),
            models.CheckConstraint(
                condition=models.Q(
                    entity_kind__in=["family", "member", "proposed_member"]
                )
                & ~models.Q(entity_key="")
                & ~models.Q(field=""),
                name="proposal_entity_shape",
            ),
            models.CheckConstraint(
                condition=models.Q(handling__in=["api", "manual", "report-only"]),
                name="proposal_handling",
            ),
            models.CheckConstraint(
                condition=models.Q(decision__in=["unreviewed", "approved", "ignored"]),
                name="proposal_decision",
            ),
            models.CheckConstraint(
                condition=models.Q(
                    execution__in=[
                        "pending",
                        "conflict",
                        "queued",
                        "published",
                        "resolved_upstream",
                        "resolved_external",
                        "failed",
                        "superseded",
                        "cancelled",
                    ]
                ),
                name="proposal_execution",
            ),
            models.CheckConstraint(
                condition=models.Q(baseline_available=True)
                | models.Q(baseline_value__isnull=True),
                name="proposal_baseline_availability",
            ),
            models.CheckConstraint(
                condition=models.Q(current_available=True)
                | models.Q(current_value__isnull=True),
                name="proposal_current_availability",
            ),
            models.CheckConstraint(
                condition=models.Q(admin_value_set=True)
                | models.Q(admin_value__isnull=True),
                name="proposal_admin_value_shape",
            ),
            models.CheckConstraint(
                condition=~models.Q(superseded_by_id=models.F("id")),
                name="proposal_not_own_successor",
            ),
        ]
        indexes = [
            models.Index(fields=["decision", "execution"], name="proposal_review_queue")
        ]


class AdditionalInformationItem(MutableRecord):
    """Follow-up text with explicit correction/withdrawal rather than deletion.

    A live response's, or a Testing one's among its own rehearsal's, which
    go-live deletes (#3151).
    """

    submission = models.OneToOneField(Submission, on_delete=models.PROTECT)
    text = models.TextField()
    disposition = models.CharField(max_length=20, default="current_actionable")
    replacement = models.OneToOneField(
        "self", on_delete=models.PROTECT, null=True, related_name="replaces"
    )
    follow_up_needed = models.BooleanField(default=False)
    followed_up_at = UTCDateTimeField(null=True)

    immutable_fields = MutableRecord.immutable_fields + ("submission_id", "text")

    class Meta(MutableRecord.Meta):
        db_table = "stewardship_additional_information"
        constraints = MutableRecord.Meta.constraints + [
            models.CheckConstraint(
                condition=~models.Q(text=""), name="additional_nonblank_text"
            ),
            models.CheckConstraint(
                condition=models.Q(disposition="superseded", replacement__isnull=False)
                | models.Q(
                    disposition__in=["current_actionable", "withdrawn"],
                    replacement__isnull=True,
                ),
                name="additional_disposition_shape",
            ),
            models.CheckConstraint(
                condition=~models.Q(replacement_id=models.F("id")),
                name="additional_not_own_replacement",
            ),
        ]
        indexes = [
            models.Index(
                fields=["disposition", "created_at"], name="additional_actionable_queue"
            )
        ]


INFORMATION_DECISIONS = ("accepted", "ignored", "none")


class AdditionalInformationRevision(ImmutableRecord):
    """An authorized Staff edit with immutable notes and completion attribution.

    The item retains current checkbox state; this history owns notes and the
    completing Staff identity. Family-driven disposition changes still advance
    the same item version, invalidating stale Staff forms without erasing notes.
    """

    item = models.ForeignKey(
        AdditionalInformationItem, on_delete=models.PROTECT, related_name="revisions"
    )
    expected_version = models.PositiveBigIntegerField()
    request_key = models.UUIDField()
    follow_up_needed = models.BooleanField()
    followed_up = models.BooleanField()
    confirm_clear = models.BooleanField(default=False)
    notes = models.TextField(default="", blank=True)
    followed_up_at = UTCDateTimeField(null=True)
    followed_up_by_id = models.UUIDField(null=True)
    # The review decision this revision records (#1685, schema migration
    # 0126): ``accepted`` (to handle, or handled once followed up),
    # ``ignored`` or ``none`` (to review). Every revision since 0126 states
    # it; an older one has none, and is read by its follow-up flags
    # (``pipeline.information_placement``).
    review_decision = models.CharField(max_length=12, null=True)

    class Meta:
        db_table = "stewardship_information_revision"
        constraints = [
            models.UniqueConstraint(
                fields=("item", "expected_version"), name="information_revision_version"
            ),
            models.UniqueConstraint(
                fields=("actor_id", "request_key"), name="information_revision_replay"
            ),
            models.CheckConstraint(
                condition=models.Q(expected_version__gte=1, actor_id__isnull=False),
                name="information_revision_identity",
            ),
            models.CheckConstraint(
                condition=models.Q(
                    followed_up=True,
                    followed_up_at__isnull=False,
                    followed_up_by_id__isnull=False,
                )
                | models.Q(
                    followed_up=False,
                    followed_up_at__isnull=True,
                    followed_up_by_id__isnull=True,
                ),
                name="information_revision_completion",
            ),
            # Accepted needs follow-up needed or completed; Ignored and To
            # review (none) need neither.
            models.CheckConstraint(
                condition=models.Q(review_decision__isnull=True)
                | models.Q(review_decision="accepted", follow_up_needed=True)
                | models.Q(review_decision="accepted", followed_up=True)
                | models.Q(
                    review_decision__in=INFORMATION_DECISIONS[1:],
                    follow_up_needed=False,
                    followed_up=False,
                ),
                name="information_revision_decision",
            ),
        ]


LIMITATION_KINDS = ("member", "proposed_member", "family")
LIMITATION_DECISIONS = ("accepted", "ignored", "none", "handled")


class LimitationReview(ImmutableRecord):
    """One review decision on a cannot-participate or cannot-attend answer (#1685).

    Nothing is stored when a Family submits: the answer is the Family's live
    response, as the Limitations report reads it (or, in Testing, its latest
    in the current rehearsal, #3151). Each Accept, Ignore,
    Handled or Back to review (``none``) is one immutable row naming the
    answer (``kind`` and, for a Member, ``member_key``: the key the
    response's service answers use), the effective live response it was
    decided on, and ``expected_version``, the number of decisions recorded
    for the answer before it. A decision stays in force while every later
    response of the same mode and rehearsal gives the same answer
    (schema/migrations/0238_testing_review_streams.sql).
    """

    family = models.ForeignKey(
        "stewardship_campaigns.FamilyCampaign",
        on_delete=models.PROTECT,
        related_name="+",
    )
    submission = models.ForeignKey(
        Submission, on_delete=models.PROTECT, related_name="+"
    )
    kind = models.CharField(max_length=16)
    member_key = models.CharField(max_length=64, blank=True, default="")
    expected_version = models.PositiveBigIntegerField()
    request_key = models.UUIDField()
    decision = models.CharField(max_length=12)
    note = models.TextField(default="", blank=True)

    class Meta:
        db_table = "stewardship_limitation_review"
        constraints = [
            models.UniqueConstraint(
                fields=("family", "kind", "member_key", "expected_version"),
                name="limitation_review_version",
            ),
            models.UniqueConstraint(
                fields=("actor_id", "request_key"), name="limitation_review_replay"
            ),
            models.CheckConstraint(
                condition=models.Q(actor_id__isnull=False),
                name="limitation_review_identity",
            ),
            models.CheckConstraint(
                condition=models.Q(kind__in=LIMITATION_KINDS),
                name="limitation_review_kind",
            ),
            models.CheckConstraint(
                condition=models.Q(decision__in=LIMITATION_DECISIONS),
                name="limitation_review_decision",
            ),
            # A Family's own answer has no Member key; a Member's has one.
            models.CheckConstraint(
                condition=models.Q(kind="family", member_key="")
                | (~models.Q(kind="family") & ~models.Q(member_key="")),
                name="limitation_review_key",
            ),
        ]


RESOLUTION_ACTIONS = ("entered", "ignored", "reopened")


class ProposalResolution(ImmutableRecord):
    """One Staff or Admin resolution of a census change, kept as history (#528).

    ``entered`` records that a person entered a By-hand change in ParishSoft
    (the proposal's execution becomes ``resolved_external``), ``ignored``
    that it will not be entered (its decision becomes ``ignored``), and
    ``reopened`` an Administrator's undoing of an Ignore (its decision is
    ``unreviewed`` again). Who, when and the optional note live here; the
    proposal carries only the resulting state, which SQL pairs with this row
    (schema/migrations/0060_census_resolution.sql).
    """

    proposal = models.ForeignKey(
        ProposedChange, on_delete=models.PROTECT, related_name="resolutions"
    )
    expected_version = models.PositiveBigIntegerField()
    request_key = models.UUIDField()
    action = models.CharField(max_length=12)
    note = models.TextField(default="", blank=True)
    # The ParishSoft Member DUID Staff give when they mark a New Member
    # entered (#1749): the Member they added, which the refresh confirms the
    # change by (``refresh_checks``). Only on an ``entered`` row; SQL also
    # requires a New Member change and no Member the Family's response
    # listed (schema/migrations/0138_published_refresh_conflicts.sql).
    member_duid = models.BigIntegerField(null=True, blank=True)

    class Meta:
        db_table = "stewardship_proposal_resolution"
        constraints = [
            models.UniqueConstraint(
                fields=("proposal", "expected_version"),
                name="proposal_resolution_version",
            ),
            models.UniqueConstraint(
                fields=("actor_id", "request_key"), name="proposal_resolution_replay"
            ),
            models.CheckConstraint(
                condition=models.Q(actor_id__isnull=False, expected_version__gte=1),
                name="proposal_resolution_identity",
            ),
            models.CheckConstraint(
                condition=models.Q(action__in=RESOLUTION_ACTIONS),
                name="proposal_resolution_action",
            ),
            models.CheckConstraint(
                condition=models.Q(member_duid__isnull=True)
                | models.Q(member_duid__gt=0, action="entered"),
                name="proposal_resolution_member",
            ),
        ]


REVIEW_DECISIONS = ("approved", "ignored", "unreviewed")


class ProposalReview(ImmutableRecord):
    """One Administrator's review of an Automatic census change (#528, ADM-09).

    An Automatic change (an API-writable Member field) is published only once
    an Administrator approves it. Each Approve, Ignore or Back to To review is
    one immutable row: who, when, the optional note, and the review state the
    proposal carries afterwards (its ``decision`` and edit fields), which SQL
    pairs with the proposal (schema/migrations/0096_proposal_review.sql). The
    edit fields record the whole resulting state. A row is either a decision
    (the edit fields stay the proposal's own) or, since 0107, an Edit value
    or Clear edit (ADM-09.04: the decision stays and the edit fields change).

    Since 0108 a row may instead resolve a Conflict (ADM-09.03, "Use the
    Family's value anyway"): ``accepted_base`` is set, the decision becomes
    approved, and ``accepted_value``/``accepted_source_id`` record the
    ParishSoft value the Administrator accepted and the snapshot it came
    from. The base is active while that snapshot is still the proposal's
    ``current_source_id`` (``accepted_base.with_accepted_base``); publication
    then merges against it rather than the Family's baseline.
    """

    proposal = models.ForeignKey(
        ProposedChange, on_delete=models.PROTECT, related_name="reviews"
    )
    expected_version = models.PositiveBigIntegerField()
    request_key = models.UUIDField()
    decision = models.CharField(max_length=12)
    admin_value_set = models.BooleanField(default=False)
    admin_value = models.JSONField(null=True)
    note = models.TextField(default="", blank=True)
    # A conflict resolution's accepted ParishSoft value (0108). No foreign
    # key on the snapshot: source retention must stay free to drop it.
    accepted_base = models.BooleanField(default=False, db_default=False)
    accepted_value = models.JSONField(null=True)
    accepted_source_id = models.UUIDField(null=True)

    class Meta:
        db_table = "stewardship_proposal_review"
        constraints = [
            models.UniqueConstraint(
                fields=("proposal", "expected_version"),
                name="proposal_review_version",
            ),
            models.UniqueConstraint(
                fields=("actor_id", "request_key"), name="proposal_review_replay"
            ),
            models.CheckConstraint(
                condition=models.Q(actor_id__isnull=False, expected_version__gte=1),
                name="proposal_review_identity",
            ),
            models.CheckConstraint(
                condition=models.Q(decision__in=REVIEW_DECISIONS),
                name="proposal_review_decision",
            ),
            models.CheckConstraint(
                condition=models.Q(admin_value_set=True)
                | models.Q(admin_value__isnull=True),
                name="proposal_review_admin_value_shape",
            ),
            models.CheckConstraint(
                condition=models.Q(
                    accepted_base=False,
                    accepted_value__isnull=True,
                    accepted_source_id__isnull=True,
                )
                | models.Q(
                    accepted_base=True,
                    decision="approved",
                    accepted_source_id__isnull=False,
                ),
                name="proposal_review_accepted_shape",
            ),
        ]


ADDITION_ENTITIES = ("family", "member")
ADDITION_ACTIONS = ("entered", "withdrawn", "reopened")


class CensusAddition(ImmutableRecord):
    """A census change the parish added that no Family answer asked for (#1710).

    Staff and Administrators **Add** it on the Census changes review worklist
    (review pipeline spec, "Reviewed stage"): one Member field or Family
    address of a Family that responded, with the value to carry into
    ParishSoft, shown as *Added by the parish*. It never touches the
    Family's submitted answers or the proposals derived from them, so the
    Family submit path and its guards are unchanged. It may name the
    Family's ignored change it was added in place of (``in_place_of``),
    and the database records ParishSoft's value of the field at that moment
    (``baseline``).
    Who, when and the note are the row's own; its later steps (Entered by
    hand, withdrawn, or reopened by Back to review) are
    ``CensusAdditionResolution`` rows. SQL checks the
    actor, the campaign, the Family, the field and the value's shape again
    (schema/migrations/0129_census_additions.sql).
    """

    family = models.ForeignKey(
        "stewardship_campaigns.FamilyCampaign", on_delete=models.PROTECT
    )
    entity_kind = models.CharField(max_length=20)
    entity_key = models.CharField(max_length=36)
    field = models.CharField(max_length=40)
    value = models.JSONField()
    in_place_of = models.ForeignKey(
        ProposedChange,
        on_delete=models.PROTECT,
        null=True,
        related_name="additions_in_place",
    )
    request_key = models.UUIDField()
    note = models.TextField(default="", blank=True)
    # ParishSoft's value of the field when the change was added, as the
    # census source reads it ({"available": ..., "value": ...}), and the
    # snapshot it came from: the baseline a refresh re-evaluates the
    # addition against (review pipeline, "Baseline refresh re-evaluation",
    # #1689). The guard sets both; NULL when the source has no such field.
    baseline = models.JSONField(null=True, editable=False)
    baseline_source_id = models.UUIDField(null=True, editable=False)

    class Meta:
        db_table = "stewardship_census_addition"
        constraints = [
            models.UniqueConstraint(
                fields=("actor_id", "request_key"), name="census_addition_replay"
            ),
            models.CheckConstraint(
                condition=models.Q(actor_id__isnull=False)
                & models.Q(entity_kind__in=ADDITION_ENTITIES)
                & ~models.Q(entity_key="")
                & ~models.Q(field=""),
                name="census_addition_identity",
            ),
        ]


class CensusAdditionResolution(ImmutableRecord):
    """One later step of a parish-added census change (#1710, #1840).

    ``entered`` records that a person typed it into ParishSoft (Entered by
    hand); ``withdrawn`` is Withdraw on an open addition, or accepting the
    Family's own change of its field (#2041), and is final; ``reopened`` is
    Not entered yet (Back to review) on an entered one, which undoes the mark
    with a required note, so the addition is To enter by hand again (spec,
    "Undoing a terminal stage"). Each addition's steps are numbered from 1
    (``sequence``), so its version is its latest sequence plus one, and
    two readers' steps at the same time cannot both be recorded (the
    unique sequence). SQL checks which step may follow which
    (schema/migrations/0147_census_addition_undo.sql).
    """

    addition = models.ForeignKey(
        CensusAddition, on_delete=models.PROTECT, related_name="resolutions"
    )
    sequence = models.IntegerField()
    action = models.CharField(max_length=12)
    request_key = models.UUIDField()
    note = models.TextField(default="", blank=True)

    class Meta:
        db_table = "stewardship_census_addition_resolution"
        constraints = [
            models.UniqueConstraint(
                fields=("actor_id", "request_key"),
                name="census_addition_resolution_replay",
            ),
            models.UniqueConstraint(
                fields=("addition", "sequence"),
                name="census_addition_resolution_sequence",
            ),
            models.CheckConstraint(
                condition=models.Q(actor_id__isnull=False)
                & models.Q(action__in=ADDITION_ACTIONS)
                & models.Q(sequence__gte=1),
                name="census_addition_resolution_identity",
            ),
        ]


# An addition with no later step yet, or whose latest step reopened it.
_OPEN = models.Q(last_step__isnull=True) | models.Q(last_step="reopened")


def open_additions():
    """The parish-added census changes still To enter by hand (#1710, #1840).

    Open means no later step yet, or a latest step that reopened it; an
    entered or withdrawn one is not open, nor is one added in a Testing
    rehearsal that ended (``_with_last_step``).
    """
    return _with_last_step().filter(_OPEN)


def standing_additions(family):
    """A Family's parish-added census changes that are not withdrawn (#2008).

    Open or Entered by hand (``is_open`` says which), in the order the
    reviewed form reads them, keeping the last of each field
    (``reviewed.census_entries``): Entered by hand ones first, oldest
    first, then open ones. So a field's open addition (it has at most one)
    wins over any Entered by hand one, even an Entered one added later (A
    Entered, B added and Entered, A reopened: the form shows A), and
    otherwise the newest Entered one wins.
    """
    return (
        _with_last_step()
        .filter(family=family)
        # Spelled out: NOT (last_step = 'withdrawn') is NULL, so it would
        # drop an addition with no step yet.
        .filter(models.Q(last_step__isnull=True) | ~models.Q(last_step="withdrawn"))
        .annotate(
            is_open=models.Case(
                models.When(_OPEN, then=models.Value(True)),
                default=models.Value(False),
                output_field=models.BooleanField(),
            )
        )
        .order_by("is_open", "created_at", "id")
    )


def _with_last_step():
    """Census additions annotated with their latest step's action (or None).

    Only those that may be worked now: live ones, or the current Testing
    rehearsal's (``open_answers.additions_open``, #3151).
    """
    latest = (
        CensusAdditionResolution.objects.filter(addition=models.OuterRef("pk"))
        .order_by("-sequence")
        .values("action")[:1]
    )
    return CensusAddition.objects.filter(additions_open()).annotate(
        last_step=models.Subquery(latest)
    )


class SubmissionReceiptOccurrence(ImmutableRecord):
    """One atomic receipt or proven no-recipient outcome per accepted submission.

    Preparation is a write-only command input consumed by the database trigger;
    the retained row points to the outbox, never to answers or credentials.
    """

    submission = models.OneToOneField(Submission, on_delete=models.PROTECT)
    disposition = models.CharField(max_length=28)
    outbox = models.OneToOneField(
        "stewardship_jobs.OutboxMessage", null=True, on_delete=models.PROTECT
    )
    preparation = models.JSONField(null=True)

    class Meta:
        db_table = "stewardship_submission_receipt"
        constraints = [
            models.CheckConstraint(
                condition=models.Q(disposition="queued", outbox__isnull=False)
                | models.Q(disposition="no_deliverable_recipient", outbox__isnull=True),
                name="submission_receipt_disposition",
            ),
            models.CheckConstraint(
                condition=models.Q(preparation__isnull=True),
                name="submission_receipt_scrubbed",
            ),
        ]


# Publication plans and outcomes (#528, DAT-09.01) live in their own module.
from .publication_models import (  # noqa: E402,F401
    PublicationConfirmation,
    PublicationEntity,
    PublicationField,
    PublicationOutcome,
    PublicationPlan,
)


class AddedMemberLink(ImmutableRecord):
    """The ParishSoft Member a Member the Family added on the form became.

    A Member added on the form has only the form's local UUID
    (``proposed_key``, the ``proposed_member`` entity key); once Staff
    create the person in ParishSoft the Family answers for them under the
    new Member DUID (``member_key``). Promotion records this link when the
    evidence is causal and unique (``responses/added_members.py``; data
    spec, "Proposed changes"; #1670), and the Ministry leader contact rule
    reads both keys as one person. ``proposal`` is the Entered by hand New
    Member change the link rests on and ``snapshot_id`` the promoted snapshot
    that showed the Member. Only the promoting source worker inserts one,
    SQL checks the evidence again, and a link never changes
    (schema/migrations/0141_added_member_links.sql).
    """

    family = models.ForeignKey(
        "stewardship_campaigns.FamilyCampaign",
        on_delete=models.PROTECT,
        related_name="+",
    )
    proposed_key = models.CharField(max_length=36)
    member_key = models.CharField(max_length=20)
    proposal = models.ForeignKey(
        ProposedChange, on_delete=models.PROTECT, related_name="+"
    )
    snapshot_id = models.UUIDField()

    class Meta:
        db_table = "stewardship_added_member_link"
        constraints = [
            models.UniqueConstraint(
                fields=("family", "proposed_key"),
                name="added_member_link_proposed_once",
            ),
            models.UniqueConstraint(
                fields=("family", "member_key"), name="added_member_link_member_once"
            ),
            models.CheckConstraint(
                condition=models.Q(actor_id__isnull=True),
                name="added_member_link_identity",
            ),
        ]
