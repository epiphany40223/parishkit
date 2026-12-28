"""Installer preflight for campaign configuration and safe schedule replacement.

Invalid intent produces terminal receipts; temporary admission gates stay retryable.
SQL repeats the transactional invariants. The serialized installer is currently
the only configuration writer; lifecycle/purge decisions join the same lock.
"""

from parishkit.config import ConfigError


class CampaignAdmissionUnavailable(RuntimeError):
    """Deployment state temporarily blocks configuration; this is not invalid intent."""


def _locked_part(values, editable):
    """The part of a campaign's values a structural lock keeps fixed.

    Every key outside ``editable``, with the share options compared without
    their short labels (#1569), which stay editable on a live campaign, as
    SQL's stewardship_campaign_pointer_v1 compares them (migration 0166).
    """
    from .configuration import without_short_labels

    return {
        key: without_short_labels(value) if key == "share_options" else value
        for key, value in values.items()
        if key not in editable
    }


def close_work_running(campaign_id):
    """Reject claimed or undrained close work, including pre-binding task claims."""
    from django.db.models import CharField, Q
    from django.db.models.functions import Cast

    from parishkit.stewardship.jobs.models import TaskRun

    from .models import CampaignBoundaryOccurrence

    pending = CampaignBoundaryOccurrence.objects.filter(
        campaign_id=campaign_id, kind="close", state="pending"
    )
    return (
        TaskRun.objects.filter(
            task_type="campaign_boundary",
            domain_request_id=campaign_id,
            state__in=["running", "abandoned"],
        )
        .filter(
            Q(pk__in=pending.values("task_id"))
            | Q(
                root__idempotency_key__in=pending.annotate(
                    key=Cast("pk", CharField())
                ).values("key")
            )
        )
        .exists()
    )


def validate_installation(document, *, request_id=None):
    """Reject unsupported draft operations without changing YAML or runtime state."""
    from parishkit.stewardship.accounts.runtime_models import SystemConfiguration

    from .campaign_families import KEY as FAMILIES
    from .configuration import DIGEST_KINDS
    from .family_pages import KEY as FAMILY_PAGES
    from .family_pages import keeps_ids
    from .family_questions import KEY as FAMILY_QUESTIONS
    from .family_questions import keeps_ids as keeps_question_ids
    from .models import (
        Campaign,
        CampaignConfigurationIntent,
        CampaignWorkGate,
        ScheduleRevision,
    )

    records = document["sections"].get("campaigns", [])
    runtime = SystemConfiguration.objects.first()
    candidates = {row["id"]: row for row in records}
    existing = {
        str(row.pk): row
        for row in Campaign.objects.select_related("active_configuration")
    }
    current = runtime.current_campaign_id if runtime is not None else None
    intent = (
        CampaignConfigurationIntent.objects.filter(request_id=request_id).first()
        if request_id
        else None
    )
    if intent is not None:
        from .configuration import campaign_values
        from .runtime import _now

        row = existing.get(str(intent.campaign_id))
        proposed = candidates.get(str(intent.campaign_id))
        if row is None or proposed is None:
            raise ConfigError("Exceptional edit requires its current campaign.")
        interval = campaign_values(proposed["values"])
        prior = row.active_configuration
        now = _now()
        if (
            interval.end == prior.ends_at
            or interval.end <= now
            or (
                intent.action == "reopen"
                and (row.state != "closed" or interval.end <= prior.ends_at)
            )
            or (
                intent.action == "edit_end"
                and (row.state not in {"scheduled", "active"} or now >= prior.ends_at)
            )
        ):
            raise ConfigError("Exceptional edit requires a valid changed end date.")
        if (
            # Both the allocation key and later execution binding matter. A
            # worker can have claimed its root before binding the occurrence.
            # Queued/backoff work is replaceable; running/undrained work is not.
            close_work_running(row.pk)
            or CampaignWorkGate.objects.filter(
                state__in=["preparing", "running"]
            ).exists()
        ):
            raise CampaignAdmissionUnavailable("Exceptional end changes are held.")
    added = set(candidates) - set(existing)
    if len(added) > 1 or (current is not None and added):
        raise ConfigError("Only one current campaign can be configured.")
    for identifier, row in existing.items():
        if identifier not in candidates:
            raise ConfigError("Campaign history cannot be removed.")
        values = candidates[identifier]["values"]
        if identifier != str(current) and values != row.active_configuration.values:
            raise ConfigError("Historical campaign configuration cannot be edited.")
        # The Families rule (#1393) is fixed when the campaign is created, in
        # every state, and an absent one (the legacy rule) stays absent, as
        # SQL's stewardship_campaign_pointer_v1 requires (migration 0175).
        if values.get(FAMILIES) != row.active_configuration.values.get(FAMILIES):
            raise ConfigError("The campaign's Families cannot be changed.")
        # An own page's ID is never given again (#1063), in any state, as the
        # same trigger requires (migration 0274).
        if not keeps_ids(
            row.active_configuration.values.get(FAMILY_PAGES), values.get(FAMILY_PAGES)
        ):
            raise ConfigError("A Family page's ID cannot be used again.")
        # Nor a question's or a choice's (#1063, migration 0279).
        if not keeps_question_ids(
            row.active_configuration.values.get(FAMILY_QUESTIONS),
            values.get(FAMILY_QUESTIONS),
        ):
            raise ConfigError("A Family question's ID cannot be used again.")
        # Campaign artwork (#248) is presentation, so it stays editable live,
        # and so does the Reminder WorkGroup (#861): staff mark Families in
        # ParishSoft while the campaign runs. So are the Ministry leader roles
        # (#922): which ParishSoft roles lead may change while it runs, and
        # which count as active in a Ministry (#3369). So are the Family form's
        # pages (#1063): a complete order keeps each page that holds a part.
        editable = {
            "name",
            "year_label",
            "content_versions",
            "artwork",
            "reminder_workgroup",
            "ministry_leader_roles",
            "ministry_inactive_roles",
            FAMILY_PAGES,
        }
        if intent and intent.campaign_id == row.pk:
            editable.add("end_date")
        before = row.active_configuration.values.get("ministry_duids")
        if (
            row.structural_locked
            and type(values.get("ministry_duids")) is list
            and values["ministry_duids"] != before
        ):
            # The one live structural exemption (#342), checked like SQL does.
            from .live_ministries import check_live_selection

            check_live_selection(row, before, values["ministry_duids"], document)
            editable.add("ministry_duids")
        if row.structural_locked and _locked_part(values, editable) != _locked_part(
            row.active_configuration.values, editable
        ):
            raise ConfigError("Campaign structural settings are locked.")
    target = (
        candidates.get(str(current))
        if current
        else (candidates[next(iter(added))] if added else None)
    )
    if target is not None:
        _refuse_inactive_leaders(target["values"])
        changed = (
            target["id"] not in existing
            or target["values"] != existing[target["id"]].active_configuration.values
        )
        if runtime is not None and runtime.restore_review_required and changed:
            raise CampaignAdmissionUnavailable(
                "Campaign configuration is not currently admitted."
            )
        if current is None:
            if (runtime is not None and runtime.mode != "testing") or (
                CampaignWorkGate.objects.filter(
                    state__in=["preparing", "running"]
                ).exists()
            ):
                raise CampaignAdmissionUnavailable("New campaign creation is held.")
            if any(
                row.state not in {"archived", "purged"} for row in existing.values()
            ):
                raise ConfigError("Previous campaigns must be archived.")
            # A new draft may start in any catalog zone, not only the parish
            # zone (#1330); its dates are resolved in its own zone.
    # Check retired definition identities before immutable projection insertion;
    # otherwise the SQL defense would leave the installer at 'validating'.
    _validate_content_installation(
        document, runtime, target_id=target["id"] if target is not None else None
    )
    schedules = document["sections"].get("schedules", [])
    if next(schedules_in_flight(document, runtime, existing), None) is not None:
        raise CampaignAdmissionUnavailable(
            "Schedule replacement must wait for in-flight work."
        )
    identities = {
        row["id"]: (row["values"]["campaign_id"], row["values"]["kind"])
        for row in schedules
    }
    for identifier, campaign_id, kind in (
        ScheduleRevision.objects.filter(record_id__in=identities)
        .values_list("record_id", "campaign_id", "kind")
        .distinct()
    ):
        proposed_owner, proposed_kind = identities[str(identifier)]
        # The report conversion (#1786) retypes a digest in place; a change
        # cannot add a digest (configuration.validate_campaign_change).
        retyped = proposed_kind == "report" and kind in DIGEST_KINDS
        if proposed_owner != str(campaign_id) or (
            proposed_kind != kind and not retyped
        ):
            raise ConfigError("Logical schedule identities cannot be repurposed.")


def schedules_in_flight(document, runtime, existing, *, schedule_work=None):
    """The ids of the schedules ``document`` replaces whose email is in flight.

    An email still being sent, or Not sure it arrived, holds the change: the
    installer refuses it at the first id yielded, and Change status says why it
    waits (``accounts.change_waits``, #4055). ``existing`` holds the campaigns
    by id; ``schedule_work``, the work summaries already read, by campaign id.
    """
    from parishkit.stewardship.accounts.schedule_preview import work_summary

    from .configuration import schedule_window_changed
    from .models import ScheduleDefinition

    candidates = {row["id"]: row for row in document["sections"].get("campaigns", [])}
    schedules = document["sections"].get("schedules", [])
    proposed_schedules = {row["id"]: row["values"] for row in schedules}
    definitions = list(ScheduleDefinition.objects.select_related("current_revision"))
    schedule_work = {} if schedule_work is None else schedule_work
    if (
        runtime is not None
        and runtime.restore_review_required
        and set(proposed_schedules) - {str(row.pk) for row in definitions}
    ):
        raise CampaignAdmissionUnavailable(
            "Schedule changes are held for restore review."
        )
    for definition in definitions:
        proposed = proposed_schedules.get(str(definition.pk))
        old = (
            definition.current_revision.values if definition.current_revision else None
        )
        owner = str(definition.campaign_id)
        changed_window = (
            owner in existing
            and owner in candidates
            and schedule_window_changed(
                existing[owner].active_configuration.values,
                candidates[owner]["values"],
                kind=definition.kind,
            )
        )
        if proposed == old and (old is None or not changed_window):
            continue
        if runtime is not None and runtime.restore_review_required:
            raise CampaignAdmissionUnavailable(
                "Schedule changes are held for restore review."
            )
        if owner not in schedule_work:
            schedule_work[owner] = work_summary(definition.campaign_id)
        if schedule_work[owner].get(str(definition.pk), {}).get("blocking", 0):
            yield definition.pk


def _refuse_inactive_leaders(values):
    """A leader role always counts as active in its Ministry (#3369).

    ``campaign_values`` compares the two saved lists; this also covers the
    default leader roles of a campaign without a list, which SQL alone knows.
    SQL's stewardship_campaign_pointer_v1 refuses the same (migration 0253).
    """
    from .active_roles import inactive_keys
    from .configuration import leader_role_key
    from .leader_roles import effective_roles

    inactive = inactive_keys(values)
    if inactive and inactive & {leader_role_key(n) for n in effective_roles(values)}:
        raise ConfigError("A Ministry leader role must count as active.")


def _validate_content_installation(document, runtime, *, target_id):
    """Only the admitted current/new campaign may receive changed content.

    Creation admission above owns the Testing/single-current/history gates.
    This permits one atomic clone without letting it rewrite the source's text.
    """
    from .models import CampaignWorkGate

    old = (
        runtime.active_configuration.canonical_document["sections"].get("content", [])
        if runtime is not None
        else []
    )
    new = document["sections"].get("content", [])
    before = {row["id"]: row for row in old}
    after = {row["id"]: row for row in new}
    if before == after:
        return
    changed = [
        row for identifier, row in before.items() if after.get(identifier) != row
    ] + [row for identifier, row in after.items() if before.get(identifier) != row]
    if target_id is None or any(
        row["values"]["campaign_id"] != str(target_id) for row in changed
    ):
        raise ConfigError("Content can only be edited for the current campaign.")
    if (
        runtime is not None and runtime.restore_review_required
    ) or CampaignWorkGate.objects.filter(state__in=["preparing", "running"]).exists():
        raise CampaignAdmissionUnavailable("Content changes are currently held.")
