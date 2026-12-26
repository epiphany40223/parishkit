"""Pure rules for changing a live campaign's Ministries (#342)."""

import pytest

from parishkit.stewardship.audit.schemas import ContextKind, sanitize
from parishkit.stewardship.campaigns.live_ministries import live_change_admitted


@pytest.mark.parametrize(
    ("state", "locked", "admitted"),
    [
        ("scheduled", True, True),
        ("active", True, True),
        # An unlocked draft edits everything on Campaign settings instead.
        ("draft", False, False),
        ("closed", True, False),
        ("archived", True, False),
    ],
)
def test_only_open_locked_campaigns_take_the_exemption(state, locked, admitted):
    """Removal and addition both stop once the campaign closes."""
    assert live_change_admitted(state, locked=locked) is admitted


@pytest.mark.parametrize(
    ("before", "after", "said"),
    [([4, 9], [9], False), ([4, 9], [4], True), ([4], [4, 9], False), ([9], [], True)],
)
def test_a_review_says_when_a_removal_cannot_be_undone(
    monkeypatch, before, after, said
):
    """ParishSoft lists Ministry 4 and no longer 9 (#3774)."""
    from types import SimpleNamespace

    from django.template.loader import render_to_string

    from parishkit.stewardship.accounts import campaign_ministry_changes as changes

    counts = {duid: {"answers": 0, "open": 0} for duid in (4, 9)}
    monkeypatch.setattr(changes, "impact", lambda campaign, duids: (0, counts))
    monkeypatch.setattr(changes, "listed", lambda source: {"4"})
    names = {"4": "Choir", "9": "Greeters (no longer in ParishSoft)"}
    context, _ = changes.review(SimpleNamespace(pk=1), names, before, after, None)
    html = render_to_string(
        "stewardship/campaign-ministries-review.html", {"ministries": context}
    )
    assert ("add back a Ministry that is no longer in ParishSoft" in html) is said


def test_audit_context_accepts_the_change_lists():
    """Each list is sorted, distinct positive DUIDs, like ministry_duids."""
    context = {
        "previous_ministry_duids": [4, 9],
        "ministry_duids": [4],
        "added_ministry_duids": [],
        "removed_ministry_duids": [9],
    }
    assert sanitize(ContextKind.ACTION, context) == context
    for bad in ([9, 4], [4, 4], [0], ["4"]):
        with pytest.raises(ValueError):
            sanitize(ContextKind.ACTION, {"removed_ministry_duids": bad})


def test_only_the_config_installer_may_read_the_catalog_function():
    """The definer catalog read is granted to one login; web keeps Family login."""
    from parishkit.stewardship.deployment import ServiceRole
    from parishkit.stewardship.runtime_grants import (
        ADDRESS_RETRY_OPEN_FUNCTION,
        ADDRESS_RETRY_TOKEN_FUNCTION,
        AUTOMATION_REQUEST_FUNCTION,
        DEBUG_OFF_FUNCTION,
        DRAFT_LINKS_FUNCTION,
        EDITS_IN_FORCE_FUNCTION,
        EXPORT_DISCARD_FUNCTION,
        FACT_EDITS_FUNCTION,
        FAMILY_ASSISTED_LOGIN_FUNCTION,
        FAMILY_LOGIN_FUNCTION,
        LEADER_CHANGES_FUNCTION,
        LEADER_SCOPE_FUNCTION,
        MINISTRY_CATALOG_FUNCTION,
        REVIEW_WATERMARK_FUNCTION,
        SCOPED_EDITS_IN_FORCE_FUNCTION,
        SCOPED_FACT_EDITS_FUNCTION,
        runtime_functions,
    )

    # The installer and the worker also count the Ministry leader pairs
    # an activation or a promotion gained and lost (#1034). Every runtime
    # login reads whether the debug-off switch is set (0078, #530).
    assert runtime_functions(ServiceRole.CONFIG_INSTALLER) == {
        MINISTRY_CATALOG_FUNCTION,
        LEADER_CHANGES_FUNCTION,
        DEBUG_OFF_FUNCTION,
    }
    # Web also reads the 24-hour Family mail count and when it falls below the
    # Family limit for System health (ADM-13, #530),
    # checks that a secret request's named automation session is live (#1763)
    # and reads a
    # user's role-derived Ministry scope (#922), the users upgrade
    # preview's identities and Member names, New user's Name lookup and the
    # Users page's ParishSoft leaders without a user (#952) and its Email
    # Ministry leaders review's leader users, Ministries and open request
    # counts (#1592; no address, no parishioner data) and, for an
    # Administrator, one email's recipient addresses (#1024) and each one's
    # latest outcome and any follow-up retry (#806) and records a reported
    # bounce (#806 slice 4), the campaign comparison report's aggregates
    # (#1018), and Sent mail's emails for one address and its page's
    # Administrator addresses (#1562), and the Ministries one user's address
    # leads, for an Administrator reading that user's Timeline (#1925), and,
    # for Staff and Administrators, Ministry requests' count-only leader
    # coverage (#1594), and the statistics capture's pledge Edits in force
    # and review watermark (0184, 0185, #2202), and Open form's sign-in
    # (0188, #2294), and the counts a Stop this send preview shows (0208,
    # #531), and a Testing report email's open requests (0236, #3151), and
    # the scoped pledge Edits a Testing figure counts (0239, #3173), and
    # the failed Family submits that are still a problem (0248, #3317).
    assert runtime_functions(ServiceRole.WEB) == {
        "stewardship_current_submit_failures_v1(integer)",
        FAMILY_LOGIN_FUNCTION,
        FAMILY_ASSISTED_LOGIN_FUNCTION,
        "stewardship_family_daily_sends_v1()",
        "stewardship_family_daily_resume_v1()",
        AUTOMATION_REQUEST_FUNCTION,
        LEADER_SCOPE_FUNCTION,
        "stewardship_portal_identities_v1()",
        "stewardship_member_names_v1()",
        "stewardship_member_names_for_v1(text, text, uuid)",
        "stewardship_leaders_without_user_v1(text, uuid)",
        "stewardship_leader_emails_v1(text, uuid)",
        "stewardship_ministry_leader_coverage_v1(text, uuid)",
        "stewardship_ministry_leader_list_v1(text, uuid)",
        "stewardship_delivery_recipients_v1(uuid, uuid)",
        "stewardship_campaign_comparison_v1(uuid, date, numeric[], uuid)",
        "stewardship_campaign_archive_renewal_v1(uuid, uuid, integer)",
        "stewardship_delivery_recipient_outcomes_v1(uuid, uuid)",
        "stewardship_delivery_address_retries_v1(uuid, uuid)",
        "stewardship_report_recipient_bounce_v1(uuid, uuid, text, uuid, text)",
        "stewardship_delivery_ids_for_address_v1(text, uuid)",
        "stewardship_delivery_page_recipients_v1(uuid[], uuid)",
        "stewardship_delivery_page_member_names_v1(uuid[], uuid)",
        "stewardship_address_people_v1(text, uuid)",
        "stewardship_family_users_v1(bigint, uuid)",
        "stewardship_report_email_waiting_v1(uuid)",
        "stewardship_report_email_requests_v3"
        "(uuid, uuid, timestamp with time zone, uuid)",
        "stewardship_address_leader_scope_v1(text, uuid)",
        DEBUG_OFF_FUNCTION,
        EDITS_IN_FORCE_FUNCTION,
        REVIEW_WATERMARK_FUNCTION,
        SCOPED_EDITS_IN_FORCE_FUNCTION,
        SCOPED_FACT_EDITS_FUNCTION,
        "stewardship_family_send_stop_impact_v1(uuid, uuid, text, bigint)",
    }
    # The worker's definer routines purge ended Admin sessions (ADM-11),
    # count an export's read-guard stops (#386) and read a user's
    # role-derived Ministry scope (#922), as a download does. It also
    # reads the campaign comparison's aggregates for the daily digest's
    # "Compared with past campaigns" section (#1018).
    assert runtime_functions(ServiceRole.WORKER) == {
        # The failed Family submits that are still a problem (0248, #3317).
        "stewardship_current_submit_failures_v1(integer)",
        "stewardship_admin_session_purge_v1(uuid[])",
        # The same task's Family and anonymous session purges (0199, #2362).
        "stewardship_family_session_purge_v1(uuid[])",
        "stewardship_anonymous_session_purge_v1(integer)",
        "stewardship_read_guard_kills_v1(uuid)",
        "stewardship_task_event_prune_v1(integer, integer, integer)",
        LEADER_SCOPE_FUNCTION,
        LEADER_CHANGES_FUNCTION,
        "stewardship_campaign_comparison_v1(uuid, date, numeric[], uuid)",
        "stewardship_campaign_archive_renewal_v1(uuid, uuid, integer)",
        # The archive's parts of each live answer, for the campaign archive
        # workbook (#1018 part (a)).
        "stewardship_campaign_archive_answers_v1(uuid, timestamp with time zone)",
        # Its answers to the parish's own questions (0280, #1063).
        "stewardship_campaign_archive_questions_v1(uuid, timestamp with time zone)",
        # A Testing rehearsal's open requests, for its report email (0236,
        # #3151).
        "stewardship_report_email_requests_v3"
        "(uuid, uuid, timestamp with time zone, uuid)",
        # Analyze a staged snapshot's tables before the ready transition
        # (0086, #895).
        "stewardship_source_snapshot_analyze_v1(uuid)",
        # Analyze the Family campaign tables after a first load (0172, #1932).
        "stewardship_family_campaign_analyze_v1(uuid)",
        # The publication plans' audit answer (0087, #528).
        "stewardship_publication_audited_v1(text, uuid, uuid, jsonb)",
        # The pledges a refresh re-evaluates (0135, #1747), v1's successor.
        "stewardship_pledge_refresh_items_v2(uuid, uuid, uuid)",
        # The added Members a promotion may link (0141, #1670).
        "stewardship_added_member_candidates_v1(uuid, uuid)",
        # The fact generations' pledge Edits and review watermark (0184,
        # 0185, #2202).
        EDITS_IN_FORCE_FUNCTION,
        REVIEW_WATERMARK_FUNCTION,
        FACT_EDITS_FUNCTION,
        SCOPED_EDITS_IN_FORCE_FUNCTION,
        SCOPED_FACT_EDITS_FUNCTION,
        DEBUG_OFF_FUNCTION,
        # Queue the pending off-site backup check when setup completes
        # (0186, #2200).
        "stewardship_setup_backup_check_v1()",
        # The Testing draft's Family links, made as a refresh promotes (0212,
        # #205).
        DRAFT_LINKS_FUNCTION,
    }
    assert runtime_functions("download") == {LEADER_SCOPE_FUNCTION}
    # Mail dispatch reads one claimed message's link token (0073, #389) and
    # opens and re-tokens an address follow-up send (0077, #806).
    assert runtime_functions(ServiceRole.MAIL_DISPATCH) == {
        "stewardship_dispatch_family_token_v1(uuid, uuid, uuid, bigint, uuid)",
        ADDRESS_RETRY_OPEN_FUNCTION,
        ADDRESS_RETRY_TOKEN_FUNCTION,
        DEBUG_OFF_FUNCTION,
    }
    # The scheduler also discards ended exports' saved data (0109, #1398) and
    # reads the review watermark for the fact sweeps (0185, #2202).
    assert runtime_functions(ServiceRole.SCHEDULER) == {
        DEBUG_OFF_FUNCTION,
        EXPORT_DISCARD_FUNCTION,
        REVIEW_WATERMARK_FUNCTION,
    }


def test_removal_reads_no_catalog(monkeypatch):
    """Only an addition reads the catalog the installer may lack access to."""
    from types import SimpleNamespace

    from parishkit.stewardship.campaigns import live_ministries

    def unavailable(document):
        """Fail the test if the catalog is read."""
        raise AssertionError("catalog read")

    monkeypatch.setattr(live_ministries, "addable_ministries", unavailable)
    campaign = SimpleNamespace(state="active", structural_locked=True)
    live_ministries.check_live_selection(campaign, [4, 9], [4], {})


def test_every_configuration_activator_is_accounted_for():
    """The logins that can move the pointer guard, and which hold the catalog.

    Only the installer adds a Ministry to a live campaign. Setup completion
    (worker) activates a draft, bootstrap creates the singleton, and admin
    recovery changes login rules, so none reaches the guard's catalog read.
    A new activator must be checked against it (#342).
    """
    from parishkit.config import ConfigError
    from parishkit.stewardship.deployment import ServiceRole
    from parishkit.stewardship.runtime_grants import (
        MINISTRY_CATALOG_FUNCTION,
        runtime_functions,
        runtime_grants,
    )

    activators = set()
    for role in ServiceRole:
        try:
            tables, _columns = runtime_grants(role)
        except ConfigError:
            continue
        if "INSERT" in tables.get("stewardship_config_activation", ()):
            activators.add(role)
    assert activators == {
        ServiceRole.WORKER,
        ServiceRole.CONFIG_INSTALLER,
        ServiceRole.BOOTSTRAP,
        ServiceRole.ADMIN_RECOVERY,
    }
    holders = {
        role
        for role in activators - {ServiceRole.BOOTSTRAP}
        if MINISTRY_CATALOG_FUNCTION in runtime_functions(role)
    }
    assert holders == {ServiceRole.CONFIG_INSTALLER}
