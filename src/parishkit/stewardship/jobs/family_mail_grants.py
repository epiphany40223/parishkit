"""Preparation grants do not confer dispatch, private-token reads or outbox edits."""


def add_family_mail_grants(tables, columns, *, worker):
    """Schedulers allocate opaque tickets; workers insert narrowly guarded mail."""
    tables.setdefault("stewardship_family_mail_preparation", set()).add("SELECT")
    # Chosen-Family test tickets: the worker completes one under its live claim,
    # the scheduler settles stale ones; SQL guards own both transitions. Web
    # alone inserts them.
    tables.setdefault("stewardship_family_mail_test", set()).update(
        {"SELECT", "UPDATE"}
    )
    if not worker:
        tables["stewardship_family_mail_preparation"].add("INSERT")
        tables.setdefault("stewardship_rehearsal_epoch", set()).add("INSERT")
        columns.setdefault("stewardship_campaign_credentials", {}).setdefault(
            "UPDATE", set()
        ).update({"rehearsal_epoch_id", "version", "actor_id", "correlation_id"})
        return
    for table in (
        "stewardship_outbox_message",
        "stewardship_outbox_render",
        "stewardship_outbox_event",
    ):
        tables.setdefault(table, set()).update({"SELECT", "INSERT"})
    # {{ families_responded }} (#3261) counts the Families that were in the
    # campaign at a send's one instant (reports.responded): the history's
    # eligibility flag, beside the columns planning already reads.
    columns.setdefault("stewardship_family_eligibility", {}).setdefault(
        "SELECT", set()
    ).update({"family_id", "family_version", "created_at", "portal_eligible"})
    columns.setdefault("stewardship_family_token", {}).setdefault(
        "SELECT", set()
    ).update({"id", "family_id", "campaign_id", "generation_id", "destroyed_at"})
