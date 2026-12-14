"""Closed cleanup target vocabulary, independent of ORM and transport admission."""

from dataclasses import dataclass
from enum import StrEnum
from uuid import UUID


class CleanupCategory(StrEnum):
    """Exact record classes, excluding permanent history and live credentials."""

    BASELINE = "baselines"
    SESSION_DATA = "session_data"
    SESSION = "family_sessions"
    MINISTRY = "ministry_requests"
    OCCURRENCE = "occurrences"
    OCCURRENCE_EVENT = "occurrence_events"
    OUTBOX_EVENT = "outbox_events"
    OUTBOX = "outbox_messages"
    OUTBOX_RENDER = "outbox_renders"
    PROPOSAL = "proposals"
    FULFILLMENT = "schedule_fulfillments"
    PIN = "source_pins"
    RECEIPT = "submission_receipts"
    SUBMISSION = "submissions"
    PRIOR_INVENTORY = "prior_inventory_targets"
    DIGEST_RECIPIENT = "daily_digest_recipients"
    DIGEST_READY = "daily_digest_ready"
    DIGEST_SNAPSHOT = "daily_digest_snapshots"
    DIGEST_FACT_PIN = "daily_digest_fact_pins"
    RECOVERY_REPLACEMENT = "recovery_replacements"
    WEEKLY_RECIPIENT = "weekly_digest_recipients"
    WEEKLY_SNAPSHOT = "weekly_digest_snapshots"
    # Testing Family engagement rows (#477): behavioural evidence about real
    # Families collected during rehearsal, deleted with the other Testing detail.
    ENGAGEMENT = "engagement"
    # A report email's rehearsal sends (#1786): their snapshots, recipients
    # and fact pins. The source pins are in PIN; preparations are history.
    REPORT_RECIPIENT = "report_email_recipients"
    REPORT_SNAPSHOT = "report_email_snapshots"
    REPORT_FACT_PIN = "report_email_fact_pins"
    # What a review, follow-up or ParishSoft update could make from a Testing
    # answer (#3151 slice 2), deleted before Production begins. Each hangs off
    # a Testing submission, except where its comment says otherwise.
    PROPOSAL_REVIEW = "proposal_reviews"
    PROPOSAL_RESOLUTION = "proposal_resolutions"
    ADDED_MEMBER_LINK = "added_member_links"
    REFRESH_CHECK = "refresh_checks"
    # A parish-added census change names its Family, not an answer: it is a
    # Testing one while its Family has no live submission (SQL lets a live
    # addition be made only beside a live submission).
    CENSUS_ADDITION = "census_additions"
    CENSUS_ADDITION_RESOLUTION = "census_addition_resolutions"
    MINISTRY_REVISION = "ministry_revisions"
    MINISTRY_ROSTER = "ministry_roster_entries"
    PLEDGE_REVIEW = "pledge_reviews"
    PLEDGE_REFRESH_CHECK = "pledge_refresh_checks"
    PLEDGE_OPEN_CHECK = "pledge_open_checks"
    LIMITATION_REVIEW = "limitation_reviews"
    INFORMATION_ITEM = "information_items"
    INFORMATION_REVISION = "information_revisions"
    # A ParishSoft update plan made in Testing mode (its ``testing`` flag),
    # with its entities and fields; a Testing plan is never confirmed.
    PUBLICATION_PLAN = "publication_plans"
    PUBLICATION_ENTITY = "publication_entities"
    PUBLICATION_FIELD = "publication_fields"
    # A review wizard run of the campaign: only a Testing draft is ever
    # cleaned up, and a draft has no live answer to start a run on.
    REVIEW_RUN = "review_runs"
    # A report email test made in Testing (#3151 slice 4): it kept the email
    # it drew, whose figures counted the rehearsal's answers.
    REPORT_TEST = "report_email_tests"
    # An export made from a rehearsal's answers (#3151 slice 4), by the
    # marker in its parameters. Its attempts, receipts, download grants and
    # capture go with it in SQL, its files before it (``cleanup_tasks``).
    REPORT_EXPORT = "report_exports"


# The rehearsal credentials' categories retired with their tables (#205). No
# new inventory has them; the target table's check keeps the names, in their
# old position, for the history of earlier go-lives.
RETIRED_CATEGORIES = ("rehearsal_credentials", "rehearsal_macs")
_CURRENT = [item.value for item in CleanupCategory]
_POSITION = _CURRENT.index(CleanupCategory.FULFILLMENT.value)
RECORDED_CATEGORIES = [
    *_CURRENT[:_POSITION],
    *RETIRED_CATEGORIES,
    *_CURRENT[_POSITION:],
]


@dataclass(frozen=True, repr=False)
class CleanupTarget:
    """One private manifest identity, without census values or bearer secrets.

    SESSION_DATA uses the owning FamilySession UUID, not the Django session key.
    Its deletion unit must resolve that exact protected parent before deleting
    the metadata and parent together. The key never enters retained inventory.
    """

    category: CleanupCategory
    identifier: UUID

    def __post_init__(self):
        """Reject strings/coercions so arbitrary table names cannot become targets."""
        if not isinstance(self.category, CleanupCategory) or not isinstance(
            self.identifier, UUID
        ):
            raise ValueError("Cleanup targets require canonical category and identity.")
