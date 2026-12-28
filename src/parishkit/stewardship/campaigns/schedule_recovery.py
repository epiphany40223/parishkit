"""Pure, deterministic missed-work decisions shared by schedule producers.

These values are not admission evidence. The durable owner supplies one complete
locked group, rechecks mode/revision/Family/hold state, and atomically persists
the outcomes and semantic coverage before making the selected work dispatchable.
Large groups are staged by that owner; never run this on an arbitrary first page.
No function here renders content, retries terminal failure, or calls a provider.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import UUID

# The retired Daily and Weekly digests (#1834) have no schedule left.
KINDS = frozenset({"initial", "reminder", "report"})
STATES = frozenset(
    {
        "pending",
        "running",
        "delivery_unknown",
        "succeeded",
        "failed",
        "skipped",
        "coalesced",
    }
)


def digest_recovery_kind(kind, candidate_count):
    """Choose from a complete count, never a partial materialization page.

    Durable owners retain the exact original rows and can apply this decision
    in bounded coverage batches. A count is selection metadata, not proof that
    enumeration, coverage or provider delivery has completed. A report email
    (#1786) coalesces into its latest send, which reports the whole covered
    range (report-emails spec, "Catch-up, recovery and holds"); report emails
    are the only Admin mail left since the digests retired (#1834).
    """
    if kind != "report" or type(candidate_count) is not int or candidate_count < 0:
        raise ValueError("Digest recovery requires a complete candidate count.")
    return "empty" if candidate_count == 0 else "latest"


@dataclass(frozen=True)
class RecoverySlot:
    """Nonprivate locked-input projection; cancellation proof remains with owner."""

    occurrence_id: UUID
    definition_id: UUID
    kind: str
    mode: str
    target: str
    slot: str
    due_at: datetime
    state: str = "pending"
    safely_cancellable: bool = False
    held: bool = False
    # A reminder's own time, which orders it among the Family's others (#4145).
    # None: its due time does.
    own_at: datetime | None = None

    def __post_init__(self):
        """Reject coerced identities, unbounded keys and ambiguous clock inputs."""
        if (
            not isinstance(self.occurrence_id, UUID)
            or not isinstance(self.definition_id, UUID)
            or type(self.kind) is not str
            or self.kind not in KINDS
            or type(self.mode) is not str
            or self.mode not in {"testing", "production"}
            or type(self.state) is not str
            or self.state not in STATES
            or type(self.due_at) is not datetime
            or self.due_at.utcoffset() != timedelta(0)
            or (
                self.own_at is not None
                and (
                    type(self.own_at) is not datetime
                    or self.own_at.utcoffset() != timedelta(0)
                )
            )
            or type(self.safely_cancellable) is not bool
            or type(self.held) is not bool
            or any(
                type(value) is not str or not value or len(value) > 128
                for value in (self.target, self.slot)
            )
        ):
            raise ValueError("Recovery requires bounded canonical slot metadata.")


@dataclass(frozen=True)
class RecoveryPlan:
    """One group outcome; unchanged/held/terminal slots are deliberately omitted.

    A blocked plan makes no mutations, even if some siblings are cancellable.
    """

    selected: UUID | None = None
    coalesced: tuple[UUID, ...] = ()
    skipped: tuple[UUID, ...] = ()
    reason: str = ""
    blocked: bool = False


# The skip reason of Family mail not sent because the Family has answered.
FAMILY_RESPONDED = "family_responded"

# The skip reason of a reminder not sent because its Family is in the
# campaign's Reminder WorkGroup (#861).
WORKGROUP_EXCLUDED = "workgroup_excluded"

# The skip reason of Family mail of a send an Administrator stopped (#531).
SEND_STOPPED = "send_stopped"

# The skip reason of a stopped reminder's resend for a Family whose
# invitation reached it at or after that reminder's time (#2563): the
# Family skips that reminder, as the Administrator decided. It never
# coalesces into anything (background-processing spec, "Reminders already
# sent").
INVITATION_AFTER_REMINDER = "invitation_after_reminder"

# The skip reason of a reminder for a Family that a later reminder reached, or
# may have (#4145): its text or time was changed, or it was sent to the rest,
# after that. It never coalesces into anything.
LATER_REMINDER = "later_reminder"


def plan_recovery(
    slots,
    *,
    cutoff,
    closed=False,
    eligible=True,
    responded=False,
    deliverable=True,
    initial_delivered=False,
    excluded=False,
    stopped=False,
    initial_stopped=False,
    late=False,
    overtaken=False,
):
    """Choose at most one due Family message or report email send.

    The latest reminder by its own time is chosen (``own_at``): one sent to the
    rest late doesn't replace a newer one that still waits (#4145).
    Stable UUID tie-breaking makes equal-due reminders deterministic. Future,
    restore-held and terminal work cannot be consumed by an overdue group.
    Uncertain provider acceptance blocks the group before any safe cancellations.
    Family status affects only Family mail, never completed-day reporting.
    ``excluded`` skips the group's due Family mail as ``workgroup_excluded``:
    the caller passes it only for a group of a Reminder WorkGroup Family's
    reminders (#861), never with its invitation. ``stopped`` skips it as
    ``send_stopped``: the caller passes it only for a group of the rows of
    sends an Administrator stopped (#531). ``initial_stopped`` says the
    Family's undelivered invitation belongs to a stopped send, so, as for a
    skipped invitation, no reminder replaces it (``initial_unfulfilled``).
    ``late`` skips it as ``invitation_after_reminder``: the caller passes it
    only for a group of a stopped reminder's resend rows that the Family is
    no longer owed, because its invitation came after that reminder's time
    (#2563). ``overtaken`` skips it as ``later_reminder``: the caller passes it
    only for a group of reminders that a later one overtook (#4145).
    """
    if (
        type(slots) is not tuple
        or len(slots) > 1000
        or any(not isinstance(row, RecoverySlot) for row in slots)
        or type(cutoff) is not datetime
        or cutoff.utcoffset() != timedelta(0)
        or any(
            type(value) is not bool
            for value in (
                closed,
                eligible,
                responded,
                deliverable,
                initial_delivered,
                excluded,
                stopped,
                initial_stopped,
                late,
                overtaken,
            )
        )
    ):
        raise ValueError("Recovery requires a complete bounded group and UTC cutoff.")
    if not slots:
        return RecoveryPlan()
    _validate_group(slots)
    overdue = sorted(
        (row for row in slots if row.due_at <= cutoff and not row.held),
        key=lambda row: (
            row.own_at or row.due_at,
            row.due_at,
            row.definition_id.int,
            row.occurrence_id.int,
        ),
    )
    if any(
        row.state == "delivery_unknown"
        or (row.state in {"pending", "running"} and not row.safely_cancellable)
        for row in overdue
    ):
        return RecoveryPlan(blocked=True, reason="delivery_unresolved")
    candidates = [row for row in overdue if row.state in {"pending", "running"}]
    if not candidates:
        return RecoveryPlan()
    kind = slots[0].kind
    if kind in {"initial", "reminder"}:
        reason = (
            SEND_STOPPED
            if stopped
            else INVITATION_AFTER_REMINDER
            if late
            else "campaign_closed"
            if closed
            else "family_ineligible"
            if not eligible
            else FAMILY_RESPONDED
            if responded
            else WORKGROUP_EXCLUDED
            if excluded
            else LATER_REMINDER
            if overtaken
            else "no_deliverable_recipient"
            if not deliverable
            else ""
        )
        if reason:
            return RecoveryPlan(
                skipped=tuple(row.occurrence_id for row in candidates), reason=reason
            )
        if not initial_delivered and (
            initial_stopped
            or any(
                row.kind == "initial"
                and row.state in {"failed", "skipped", "coalesced"}
                for row in overdue
            )
        ):
            # A reminder cannot replace an unsuccessful initial invitation.
            # Only explicit retry/resolution or the deliverability-recovery
            # owner may supply a new initial attempt; never revive this row.
            return RecoveryPlan(blocked=True, reason="initial_unfulfilled")
        initials = [row for row in candidates if row.kind == "initial"]
        # Successful initial coverage is supplied independently of current
        # revision rows. It is not inferred from a coalesced or skipped outcome.
        if initial_delivered and initials:
            raise ValueError("Fulfilled initial slots must be excluded by their owner.")
        selected = initials[0] if initials else candidates[-1]
    else:
        selected = candidates[-1]
    return RecoveryPlan(
        selected=selected.occurrence_id,
        coalesced=tuple(row.occurrence_id for row in candidates if row is not selected),
        reason=(
            "missed_family_recovery"
            if kind in {"initial", "reminder"}
            else "missed_report_recovery"
        )
        if len(candidates) > 1
        else "",
    )


def _validate_group(slots):
    """Reject cross-target/mode/type mixtures and duplicate semantic obligations."""
    first = slots[0]
    kinds = (
        {"initial", "reminder"}
        if first.kind in {"initial", "reminder"}
        else {first.kind}
    )
    if (
        any(
            row.mode != first.mode
            or row.target != first.target
            or row.kind not in kinds
            for row in slots
        )
        or len({row.occurrence_id for row in slots}) != len(slots)
        or len({(row.definition_id, row.slot) for row in slots}) != len(slots)
        or (
            first.kind not in {"initial", "reminder"}
            and len({row.definition_id for row in slots}) != 1
        )
        or sum(row.kind == "initial" for row in slots) > 1
    ):
        raise ValueError("Recovery slots must form one distinct semantic group.")
