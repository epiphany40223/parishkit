"""Explicit SQL access for Family form metadata and its scoped source reads."""


def add_response_web_grants(tables, columns):
    """Give web final responses, not source mutation or background fact claims."""
    for table in (
        "stewardship_snapshot_member",
        "stewardship_source_member",
        "stewardship_snapshot_contact",
        "stewardship_source_contact",
        "stewardship_snapshot_ministry",
        "stewardship_source_ministry",
        "stewardship_snapshot_roster",
        "stewardship_source_roster",
        "stewardship_snapshot_pledge",
        "stewardship_source_pledge",
        "stewardship_snapshot_contribution",
        "stewardship_source_contribution",
        # The giving no current Family holds (#2922), which parish-wide
        # report totals read beside the Family-linked giving.
        "stewardship_snapshot_unattributed",
        "stewardship_source_unattributed",
        "stewardship_submission",
    ):
        tables[table] = {"SELECT"}
    tables["stewardship_family_form_baseline"] = {"SELECT", "INSERT"}
    columns["stewardship_family_form_baseline"] = {
        "UPDATE": {"state", "ended_at", "version"}
    }
    # The source-pin trigger additionally restricts this login to form pins.
    tables["stewardship_source_pin"] = {"SELECT", "INSERT", "DELETE"}
    columns["stewardship_source_current"] = {"UPDATE": {"id"}}
    # Extend, never replace, the setup catalog's task/fence metadata reads.
    snapshot = columns.setdefault("stewardship_source_snapshot", {})
    snapshot.setdefault("SELECT", set()).update(
        {"id", "promoted_at", "state", "compacted_at", "generation", "cursor"}
    )
    snapshot.setdefault("UPDATE", set()).add("id")
    for table in (
        "stewardship_submission",
        "stewardship_submission_receipt",
        "stewardship_proposed_change",
        "stewardship_ministry_request",
        "stewardship_additional_information",
        "stewardship_fact_demand",
    ):
        tables[table] = {"SELECT", "INSERT"}
    # A census change's resolution (#528) changes its decision; the guard
    # admits it only with its paired stewardship_proposal_resolution row. An
    # Administrator's Edit value (ADM-09.04) changes the edit fields, only
    # with its paired stewardship_proposal_review row.
    columns["stewardship_proposed_change"] = {
        "UPDATE": {
            "execution",
            "decision",
            "superseded_by_id",
            "version",
            "admin_value_set",
            "admin_value",
        }
    }
    tables["stewardship_proposal_resolution"] = {"SELECT", "INSERT"}
    # An Administrator's review of an Automatic change (#528, ADM-09) changes
    # its decision, admitted only with its paired stewardship_proposal_review.
    tables["stewardship_proposal_review"] = {"SELECT", "INSERT"}
    # A census change the parish added (#1710) and its one later step;
    # each guard admits INSERT only (migration 0129).
    tables["stewardship_census_addition"] = {"SELECT", "INSERT"}
    tables["stewardship_census_addition_resolution"] = {"SELECT", "INSERT"}
    # The guard sets resolved_at itself; Staff never write roster evidence.
    # An Edit's Ministry (#1684) changes only with its paired revision.
    columns["stewardship_ministry_request"] = {
        "UPDATE": {
            "state",
            "superseded_by_id",
            "version",
            "outcome",
            "assignee_id",
            "reviewed_ministry_duid",
        }
    }
    tables["stewardship_ministry_revision"] = {"SELECT", "INSERT"}
    # The roster Entered in ParishSoft tick's history (#528, step 4).
    tables["stewardship_ministry_roster_entry"] = {"SELECT", "INSERT"}
    # The refresh checks (#1689) place final census changes and decided
    # requests; web only reads them and the Not seen start.
    tables["stewardship_refresh_check"] = {"SELECT"}
    tables["stewardship_refresh_check_start"] = {"SELECT"}
    # A pledge's review history (#1686): Staff and Administrators record
    # each decision; its guard checks the actor, the item and its stage.
    tables["stewardship_pledge_review"] = {"SELECT", "INSERT"}
    # A decided pledge's refresh checks (#1704) place it; web only reads them.
    tables["stewardship_pledge_refresh_check"] = {"SELECT"}
    # A To review pledge's refresh checks (#1747) place it too.
    tables["stewardship_pledge_open_check"] = {"SELECT"}
    # Added Member links (#1670): the Ministry selections read them for the
    # cannot-participate contact rule; only the worker records them.
    tables["stewardship_added_member_link"] = {"SELECT"}
    # Publication plans and outcomes (#528, DAT-09.01): web reads them all and
    # writes only an Administrator's confirmation; the worker writes the rest.
    for table in (
        "stewardship_publication_plan",
        "stewardship_publication_entity",
        "stewardship_publication_field",
        "stewardship_publication_outcome",
    ):
        tables[table] = {"SELECT"}
    tables["stewardship_publication_confirmation"] = {"SELECT", "INSERT"}
    columns["stewardship_additional_information"] = {
        "UPDATE": {
            "disposition",
            "replacement_id",
            "version",
            "follow_up_needed",
            "followed_up_at",
        }
    }
    tables["stewardship_information_revision"] = {"SELECT", "INSERT"}
    # Review decisions on cannot-participate and cannot-attend answers
    # (#1685, migration 0126), each admitted by its own guard.
    tables["stewardship_limitation_review"] = {"SELECT", "INSERT"}
    columns["stewardship_family_campaign"]["UPDATE"].update(
        {"first_live_submission_id", "effective_submission_id"}
    )
    columns["stewardship_fact_demand"] = {
        "UPDATE": {
            "requested_source_id",
            "requested_source_generation",
            "requested_submission_watermark",
            "requested_review_watermark",
            "requested_timezone_configuration_id",
            "requested_through_date",
            "pending_revision",
            "pending_first_at",
            "pending_last_at",
            "pending_due_at",
            "version",
        }
    }
