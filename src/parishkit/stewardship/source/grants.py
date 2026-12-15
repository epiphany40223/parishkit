"""Explicit SQL authority for the read-only upstream refresh owner.

Refreshing writes local source and population state, not upstream data. Payloads
are append-only; compaction, credential rotation, campaign transitions and role
configuration remain separate owners. Keep this inventory closed when adding
future source models.
"""

SOURCE_READ = frozenset(
    {
        "stewardship_applied_integration",
        "stewardship_source_current",
        "stewardship_source_lease",
        "stewardship_source_snapshot",
        "stewardship_source_refresh_request",
        "stewardship_source_refresh_command",
        "stewardship_source_refresh_attempt",
        "stewardship_source_refresh_fallback",
        "stewardship_ministry_assignment",
        "stewardship_chair_seed_evidence",
        "stewardship_current_chair",
        "stewardship_chair_reconciliation",
        "stewardship_chair_review",
        "stewardship_assignment_overlay",
        "stewardship_credential_deployment",
        "stewardship_credential_key_state",
        "stewardship_family_campaign",
        "stewardship_family_code_mac",
        "stewardship_family_token_generation",
        "stewardship_recipient_refusal",
        "stewardship_recipient_resolution",
        "stewardship_source_compaction",
        # Every count a refused load was checked on (ADM-13), written with
        # the refusal; read back for the insert's returned creation time.
        "stewardship_source_drop_count",
    }
)

SOURCE_APPEND = frozenset(
    {
        "stewardship_source_snapshot",
        "stewardship_source_refresh_request",
        "stewardship_source_refresh_command",
        "stewardship_source_refresh_attempt",
        "stewardship_source_refresh_fallback",
        "stewardship_chair_reconciliation",
        "stewardship_chair_review",
        "stewardship_assignment_overlay",
        "stewardship_family_campaign",
        "stewardship_family_code_mac",
        "stewardship_family_eligibility",
        "stewardship_family_token",
        "stewardship_campaign_credentials",
        "stewardship_recipient_resolution",
        "stewardship_source_compaction",
        # Every count a refused load was checked on (ADM-13), written with
        # the refusal; read back for the insert's returned creation time.
        "stewardship_source_drop_count",
    }
)

SCHEDULER_CANCEL_COLUMNS = frozenset(
    {
        "id",
        "state",
        "action",
        "actor_id",
        "correlation_id",
        "version",
        "lease_expires_at",
    }
)


def add_configuration_reads(tables):
    """Read complete public projections for startup parity, without config writes.

    Parish and login-rule fields are part of the selected canonical document
    these roles already read. Do not describe them as column-restricted; private
    identity/session, source payload and credential grants are separate below.
    """
    for table in (
        "stewardship_parish",
        "stewardship_applied_integration",
        "stewardship_domain_rule",
        "stewardship_address_rule",
        "stewardship_address_grant",
        "stewardship_ministry_assignment",
        "stewardship_schedule_revision",
        "stewardship_content_version",
    ):
        tables.setdefault(table, set()).add("SELECT")


def add_refresh_scheduler_grants(tables, columns):
    """Scheduling reads scope metadata but never source payloads or Family codes."""
    add_configuration_reads(tables)
    for table in (
        "stewardship_applied_integration",
        "stewardship_source_current",
        "stewardship_source_lease",
        "stewardship_source_snapshot",
        "stewardship_source_refresh_request",
        "stewardship_source_refresh_command",
        "stewardship_source_refresh_attempt",
        "stewardship_source_refresh_fallback",
        "stewardship_source_refresh_tick",
        # The slot decision record (#632): skipped and held slots, which
        # the scheduler writes and the refresh-tick guard reads.
        "stewardship_source_slot_decision",
    ):
        tables[table] = {"SELECT"}
    for table in (
        "stewardship_source_refresh_request",
        "stewardship_source_refresh_command",
        "stewardship_source_refresh_tick",
        "stewardship_source_slot_decision",
    ):
        tables[table].add("INSERT")
    # The windows around Family emails (#632, send_windows) estimate a send's
    # length from when its last message reached a final state; the other
    # message metadata the scheduler reads is granted with Family dispatch.
    columns.setdefault("stewardship_outbox_message", {}).setdefault(
        "SELECT", set()
    ).add("updated_at")
    # A separate SQL trigger limits these columns to waiting-source cancellation;
    # knowing a worker UUID cannot let this login impersonate its live claim.
    columns["stewardship_task_run"] = {"UPDATE": set(SCHEDULER_CANCEL_COLUMNS)}
    columns["stewardship_source_lease"] = {"UPDATE": {"id"}}


def add_refresh_worker_grants(tables, columns):
    """Extend fresh task maps with only implemented source/population effects."""
    add_configuration_reads(tables)
    tables["stewardship_proposed_change"] = {"SELECT"}
    tables["stewardship_ministry_request"] = {"SELECT"}
    columns["stewardship_ministry_request"] = {
        "UPDATE": {"state", "outcome", "resolved_at", "resolution_source_id", "version"}
    }
    # The decision only so reconciliation can send an approval resting on a
    # now stale accepted ParishSoft value back to To review (#528,
    # ADM-09.03); the derived guard admits no other decision change here.
    columns["stewardship_proposed_change"] = {
        "UPDATE": {
            "current_available",
            "current_value",
            "current_source_id",
            "execution",
            "version",
            "decision",
        }
    }
    # Whether a proposal's conflict was resolved at its current ParishSoft
    # value (the accepted base), read by reconciliation and publication.
    tables["stewardship_proposal_review"] = {"SELECT"}
    # The ParishSoft Member DUID a New Member's mark recorded, which the refresh
    # checks confirm it by (#1749): the mark's identity and the ID, never
    # who made it or the note. The table is the users swap's closure table
    # (runtime_grants.CLOSURE_TABLES), made again with its new column, so
    # the column needs no CLOSURE_COLUMNS entry.
    columns["stewardship_proposal_resolution"] = {
        "SELECT": {"proposal_id", "expected_version", "action", "member_duid"}
    }
    # Added Member links (#1670): promotion records them; its guard admits
    # INSERT alone, and only for a link the snapshot's evidence supports.
    # The worker also reads them through the Ministry selections.
    tables["stewardship_added_member_link"] = {"SELECT", "INSERT"}
    columns["stewardship_submission"] = {
        "SELECT": {
            "id",
            "campaign_id",
            "family_id",
            "reviewed_source_id",
            "validation_source_id",
        }
    }
    # SQL limits deletion to unused intermediate response comparison inputs.
    tables["stewardship_source_pin"] = {"SELECT", "INSERT", "DELETE"}
    for table in SOURCE_READ:
        tables.setdefault(table, set()).add("SELECT")
    for table in SOURCE_APPEND:
        tables.setdefault(table, set()).add("INSERT")
    # An explicit entity vocabulary, not model discovery or a prefix wildcard.
    for entity in (
        "family",
        "member",
        "contact",
        "address",
        "ministry",
        "roster",
        "fund",
        "pledge",
        "contribution",
        # The giving no current Family holds (#2922, 0223).
        "unattributed",
    ):
        for prefix in ("stewardship_source_", "stewardship_snapshot_"):
            # DELETE is separately SQL-guarded to expired setup's exact source
            # Task/fence. Ordinary refresh/retention cannot use this authority.
            tables[prefix + entity] = {"SELECT", "INSERT", "DELETE"}
    for table in (
        "stewardship_source_current",
        "stewardship_source_lease",
        "stewardship_source_snapshot",
        "stewardship_chair_review",
        "stewardship_assignment_overlay",
    ):
        tables[table].add("UPDATE")
    columns["stewardship_credential_deployment"] = {"UPDATE": {"id"}}
    # Issuing links for newly eligible Families takes the generation's SHARE
    # lock; an id-only grant admits that lock, not generation mutation.
    columns.setdefault("stewardship_family_token_generation", {}).setdefault(
        "UPDATE", set()
    ).add("id")
    # Existing sealed links are only tested for membership. The general worker
    # has the public sealing key, not private decryption or token-read authority.
    columns["stewardship_family_token"] = {
        "SELECT": {"id", "created_at", "updated_at", "family_id", "generation_id"}
    }
    columns["stewardship_family_eligibility"] = {"SELECT": {"created_at"}}
    columns["stewardship_family_campaign"] = {
        "UPDATE": {
            "code_ciphertext",
            "version",
            "actor_id",
            "correlation_id",
            "active",
            "portal_eligible",
            "email_eligible",
            "email_deliverable",
            "status_reason",
            "deliverability_reason",
            "eligibility_changed_at",
            "first_eligible_at",
            "first_eligible_source_generation",
            "source_generation",
        }
    }
    columns["stewardship_campaign_credentials"]["UPDATE"].update(
        {
            "source_snapshot_id",
            "source_generation",
            "eligibility_digest",
            "eligible_count",
            "population_dirty",
            "version",
        }
    )
