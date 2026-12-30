"""Deterministic, complete test partitions for isolated CI runners."""

import hashlib
import math
from fractions import Fraction
from pathlib import Path

BROWSER_ENGINES = ("chromium", "firefox", "webkit")

# The most partitions one engine may be split into. It only guards the
# INDEX/COUNT input (parse_browser_partition and browser_partition) against
# a typo such as "1/90"; nothing in ci.yml caps the matrix. It sits a few
# splits above BROWSER_JOBS's largest COUNT, so the next split or two is a
# BROWSER_JOBS edit alone. WebKit runs one partition to a job, the others two
# (#4235), so every engine in twelfths would take 24 jobs, more than the 20
# shared runners: look at the runner pool before splitting that far, or
# raising this. test_browser_ci.py's rejection cases and its split test's
# collection follow this constant.
MAX_BROWSER_PARTITIONS = 12

# The browser CI jobs (#627), one workflow matrix entry each, in every run
# but a pull request's (BROWSER_PR_JOBS below, #2788). ci.yml's decide job
# writes the matrix (quality_browser --plan), and test_browser_ci.py requires
# every engine's partitions to appear exactly once. Firefox in eighths and
# Chromium in sixths run two partitions of one engine side by side in each job
# (side_by_side, #4235): measured so in two full runs of December 29, 2026, a
# Firefox eighth took 1,020 to 1,740 s and a Chromium sixth 790 to 1,310 s.
# The slowest Firefox eighth is thus at 58% of the budget, so Firefox is the
# next to split (tenths, one job more). WebKit runs one eighth to a job, to be
# safe: on the tests that all the compared runs have, a pair took 1.40 times
# as long as alone, right at the limit at which an engine leaves the pairs;
# one of the two runs was over it, and its longest pair took 32 minutes.
# Alone, by estimate from four full runs of December 27 to 29, an eighth takes
# 1,140 to 1,520 s. Each partition may use the whole budget
# (quality_browser.JOB_SECONDS). The longer
# partitions are paired with the shorter ones, so that a long one has the
# runner to itself at its end; new tests move files, so this is only roughly
# right. docs/guides/stewardship-browser-ci.md ("The full run") says how to
# measure it, and when an engine goes back to one partition a job. That, or
# the former plan (Firefox in quarters, alone, and a Chromium and a WebKit
# ninth in turn), is an edit of this list alone. In a job of several engines
# WebKit, the slowest, runs last, so it inherits whatever time the others
# leave (quality_browser.partition_limit, #1112). When a partition's tests, as
# its job runs them (beside another or alone), near 60% of the budget, refit the
# hints below and split further rather than raising the budget, up to
# MAX_BROWSER_PARTITIONS per engine (raise it, and see its comment, beyond
# that).
BROWSER_JOBS = (
    "firefox:1/8 firefox:8/8",
    "firefox:5/8 firefox:7/8",
    "firefox:2/8 firefox:4/8",
    "firefox:3/8 firefox:6/8",
    "webkit:1/8",
    "webkit:2/8",
    "webkit:3/8",
    "webkit:4/8",
    "webkit:5/8",
    "webkit:6/8",
    "webkit:7/8",
    "webkit:8/8",
    "chromium:4/6 chromium:6/6",
    "chromium:1/6 chromium:2/6",
    "chromium:3/6 chromium:5/6",
)

# A pull request's run tests Chromium alone (#2788): engine-specific breaks
# are rare, and every dispatched full run (release trains and evidence, and
# the nightly run on main, #2787) still runs BROWSER_JOBS, every engine, so
# one shows within a day. Chromium alone runs in sixths, three side by side in
# each job (#4231; two since #4090): one pytest process drives one page at a
# time and leaves most of a runner's four CPUs idle. Chromium's suite is about
# 5,650 s in full run 52487862713; replayed on it, a sixth takes 860 to 1,000 s
# alone. docs/guides/stewardship-browser-ci.md ("Partitions side by side") says
# how to measure what sharing the runner costs, and when to go back to two on
# each of three runners. The label below asks a pull request's run for every
# engine; a run reads it when it starts, so it takes effect at the pull
# request's next run (a push, or reopening it). It asks for Sync's browser
# jobs in every engine too (tools/ci/sync_browser.py, #3334).
BROWSER_PR_JOBS = (
    "chromium:1/6 chromium:2/6 chromium:3/6",
    "chromium:4/6 chromium:5/6 chromium:6/6",
)
ALL_ENGINES_LABEL = "ci: all-engines"


def browser_jobs(event, all_engines=False):
    """The browser CI jobs a run of EVENT runs: BROWSER_PR_JOBS or BROWSER_JOBS.

    Only a pull request's run narrows to Chromium, unless ALL_ENGINES says
    the pull request carries the ALL_ENGINES_LABEL label; every other event,
    above all the dispatched full runs that release evidence reads, runs
    every engine.
    """
    if event == "pull_request" and not all_engines:
        return BROWSER_PR_JOBS
    return BROWSER_JOBS


def browser_job_engines(jobs):
    """The engines JOBS run, in BROWSER_ENGINES order."""
    named = {engine for job in jobs for engine, _, _ in parse_browser_runs(job)}
    return tuple(engine for engine in BROWSER_ENGINES if engine in named)


# Scheduling hints only, fitted by quality_browser_hints to the per-test
# CI_PROGRESS seconds of every browser job of the three newest green full
# runs of December 27 to 29, 2026 (52058745285, 52236828448 and 52448820152,
# each test's median; #4235). The last was green at its third attempt; the
# failed ones are in the medians too.
# docs/guides/stewardship-browser-ci.md says how to refit.
# A test file costs its engine's fixed seconds (opening pages and module
# fixtures) plus its per-case seconds for each case, plus any
# BROWSER_FILE_EXTRA_SECONDS: fixed waits in that file that cost about the
# same on every engine. Hints never select or exclude a
# test; they only balance whole files (which keeps module-scoped fixtures
# together) across an engine's partitions, and give each partition's logged
# estimate.
BROWSER_ENGINE_SECONDS = {
    # engine: (seconds per file, seconds per case)
    "chromium": (2, 0.31),
    "firefox": (3, 0.64),
    "webkit": (3, 0.87),
}
BROWSER_FILE_EXTRA_SECONDS = {
    "test_go_live_prepare.py": 110,
    "test_export_in_place.py": 89,
    "test_one_step_indicator.py": 78,
    "test_go_live_check_clear.py": 63,
    "test_send_progress.py": 57,
    "test_help_panel_component.py": 53,
    "test_family_cannot_participate.py": 48,
    "test_campaign_comparison.py": 45,
    "test_updates_page.py": 40,
    "test_participation_in_place.py": 39,
    "test_live_status_in_place.py": 39,
    "test_change_waits.py": 33,
    "test_campaign_stepper.py": 32,
    "test_refresh_stage_boxes.py": 32,
    "test_admin_stepper_row.py": 31,
    "test_system_health_clear_halt.py": 31,
    "test_editor_gates.py": 28,
    "test_system_health.py": 28,
    "test_shared_tiles_cards.py": 26,
    "test_acknowledgment_gating.py": 24,
    "test_acknowledgment_hints.py": 24,
    "test_admin_menu.py": 24,
    "test_acknowledge_in_place.py": 23,
    "test_system_health_page.py": 22,
    "test_leader_import_then_email.py": 21,
    "test_report_email_editor.py": 21,
    "test_family_review_changes.py": 19,
    "test_financial_report.py": 19,
    "test_chart_scheme.py": 19,
    "test_campaign_suggested_schedules.py": 18,
    "test_refresh_schedule_editor.py": 18,
    "test_family_member_pages.py": 18,
    "test_schedule_calendar.py": 17,
    "test_share_options_preview.py": 17,
    "test_family_ministry_card.py": 17,
    "test_editor_replacing.py": 17,
    "test_go_live_pages.py": 17,
    "test_family_reads_alike.py": 16,
    "test_report_workspace.py": 16,
    "test_census_worklist.py": 16,
    "test_ministries_live_notice.py": 15,
    "test_schedule_fields.py": 15,
    "test_family_test_in_place.py": 15,
    "test_toggletip_component.py": 14,
    "test_content_pages.py": 14,
    "test_send_count_notice.py": 14,
    "test_share_options_table.py": 14,
    "test_family_acceptance.py": 14,
    "test_schedule_list.py": 14,
    "test_admin_fit_narrow.py": 13,
    "test_page_help.py": 13,
    "test_refusal_focus.py": 12,
    "test_signed_out_page.py": 12,
    "test_users_tabs.py": 12,
    "test_review_worklist_compact.py": 12,
    "test_editor_images.py": 11,
    "test_setup_source_check.py": 11,
    "test_dialog_refusal_levels.py": 11,
    "test_review_wizard.py": 11,
    "test_home_getting_started.py": 11,
    "test_report_figures.py": 10,
    "test_editor_layout.py": 10,
    "test_find_family.py": 10,
}


def parse_browser_partition(value):
    """Parse a browser job's INDEX/COUNT, such as "2/2"."""
    try:
        index, count = (int(part) for part in value.split("/"))
    except (AttributeError, ValueError):
        raise ValueError("Invalid browser partition") from None
    if not 1 <= index <= count <= MAX_BROWSER_PARTITIONS:
        raise ValueError("Invalid browser partition")
    return (index, count)


def parse_browser_runs(value):
    """Parse one job's space-separated ENGINE:INDEX/COUNT partitions.

    A job names either several engines, each once, or several partitions of
    one engine, each once and all of the same COUNT (``side_by_side``).
    """
    if type(value) is not str:
        raise ValueError("Invalid browser job")
    runs = []
    for part in value.split():
        engine, _, partition = part.partition(":")
        if engine not in BROWSER_ENGINES:
            raise ValueError("Invalid browser job")
        runs.append((engine, *parse_browser_partition(partition)))
    engines = {engine for engine, _, _ in runs}
    one_split = len({(engine, count) for engine, _, count in runs}) == 1
    if (
        not runs
        or len(set(runs)) != len(runs)
        or not (one_split or len(engines) == len(runs))
    ):
        raise ValueError("Invalid browser job")
    return runs


def side_by_side(runs):
    """Whether a job runs RUNS, its parsed partitions, at once, not in turn.

    Only partitions of one engine do (#4090); those of several engines run in
    turn. Today every job of more than one partition does (#4235).
    """
    return len(runs) > 1 and len({engine for engine, _, _ in runs}) == 1


def browser_label(engine, index, count):
    """Name a browser job in logs: the engine alone when it is not split."""
    return engine if count == 1 else f"{engine} {index}/{count}"


def node_files(nodes):
    """Group node IDs by their test file path, in first-seen order."""
    files = {}
    for node in nodes:
        files.setdefault(node.split("::", 1)[0], []).append(node)
    return files


def browser_file_seconds(path, size, engine):
    """Estimated ENGINE seconds for the test file PATH with SIZE cases."""
    per_file, per_case = BROWSER_ENGINE_SECONDS[engine]
    name = path.rsplit("/", 1)[-1]
    return per_file + size * per_case + BROWSER_FILE_EXTRA_SECONDS.get(name, 0)


def browser_estimate(nodes, engine):
    """Estimated ENGINE seconds for NODES, the sum the split balances."""
    files = node_files(nodes)
    return sum(
        browser_file_seconds(path, len(group), engine) for path, group in files.items()
    )


def browser_partition(cases, engine, index=1, count=1):
    """Assign every browser case by its actual fixture parameter, not its name.

    Require one supported owner for each unique node and all three engines in
    the complete collection. A new unowned case must fail CI rather than vanish
    from every partition. Ordinary local runs do not call this selector.

    With COUNT above one, the engine's cases are further split into COUNT
    disjoint jobs by whole test file: heaviest file first (by the engine's
    hints above), each to the least-loaded job, ties broken by name and job
    number. The split depends only on the collected node IDs, never their order, so
    every job computes the same assignment and together they run every case
    exactly once. A job that would receive no files fails instead.
    """
    if (
        engine not in BROWSER_ENGINES
        or type(cases) is not list
        or not cases
        or any(
            type(case) is not tuple
            or len(case) != 2
            or type(case[0]) is not str
            or not case[0]
            or type(case[1]) is not str
            or case[1] not in BROWSER_ENGINES
            for case in cases
        )
    ):
        raise ValueError("Browser cases require explicit supported engine ownership")
    if len({node for node, _ in cases}) != len(cases):
        raise ValueError("Browser collection contains duplicate cases")
    if {owner for _, owner in cases} != set(BROWSER_ENGINES):
        raise ValueError("Browser collection must exercise every supported engine")
    if (
        type(index) is not int
        or type(count) is not int
        or not 1 <= index <= count <= MAX_BROWSER_PARTITIONS
    ):
        raise ValueError("Invalid browser partition")
    files = node_files(node for node, owner in cases if owner == engine)
    if len(files) < count:
        raise ValueError("Browser partition would select no tests")

    def weight(path):
        """This file's scheduling estimate."""
        return browser_file_seconds(path, len(files[path]), engine)

    loads = [0] * count
    mine = []
    for path in sorted(files, key=lambda path: (-weight(path), path)):
        target = min(range(count), key=lambda job: (loads[job], job))
        loads[target] += weight(path)
        if target == index - 1:
            mine.extend(files[path])
    return sorted(mine)


# Scheduling hints in seconds, from CI run 35438716036. The entries marked
# #1200 below (and the revised reference-population and upgrade-parity
# figures) come from the per-test CI_PROGRESS seconds of runs 38324583316,
# 38330576705 and 38336036264, three partitions to a hosted runner. #2739
# refitted every hint here, and DEFAULT_SECONDS, that was off by more than
# about 30% or 15 s from the per-test CI_PROGRESS seconds of eleven full
# PostgreSQL runs of 2026-12-07 (dispatches 47722100940, 47738692802 and
# 47759604805; pull request runs 47752199867, 47752872245, 47766853859,
# 47769954492, 47785958155, 47788780596, 47789074215 and 47789334927): each
# test's median, averaged over its parametrizations and rounded up, leaving
# out each partition's first case. Hints never select or exclude tests:
# unknown/new cases receive DEFAULT_SECONDS. Keep full-duration lease/drain
# checks; distribute their waiting time instead of shortening it. One
# coupling: quality_ci keeps its hang stack dump at least twice the largest
# hint in these maps, so a much slower hint asks for that review.
#
# #3334 refitted these maps and DEFAULT_SECONDS by the same rule after #3374
# made the database tests cheaper, from four full PostgreSQL runs of
# 2026-12-17 and 18 (pull request runs 50174846217, 50248285981,
# 50283953380 and 50283975350): each test's median after dividing out its
# runner's speed (the median, over that job's tests, of each one's seconds
# against its own median), the functions of 15 s or more that were off
# joining below. docs/guides/stewardship-test-efficiency.md ("Refitting the
# hints") says how to measure again. #4209 refitted these maps and
# MODULE_SECONDS by the same rule from the two dispatched full runs since
# #4125 made emptying the tables cheaper (52342232694 and 52448820152). #4411
# measured them again a day later and left them: replayed on 60 slightly
# different suites, the refitted ones took about 12 s off a full run's longest
# partition on average and added about 9 s to a pull request's.
SLOW_TEST_SECONDS = {
    "test_cancel_cleans_catalog_and_its_final_load_but_keeps_bound_receipts": 100,
    "test_real_finalization_producer_and_compiled_worker": 11,
    "test_failed_helper_drain_keeps_checkpoint_until_real_lease_expiry": 60,
    "test_first_setup_is_atomic_and_has_real_family_codes": 15,
    "test_late_failures_roll_back_every_effect_and_allow_same_live_owner_retry": 16,
    "test_prepared_receipt_does_not_replace_current_consumer_proof": 7,
    "test_final_load_has_new_fences_and_exact_selected_financial_coverage": 10,
    "test_original_cancel_between_final_pages_stops_staging": 5,
    "test_wrong_mounted_key_prevents_final_provider_reads": 4,
    # The existing short fake-provider budget now removes an unrelated wait.
    "test_real_worker_removes_only_expired_setup_rows": 10,
    "test_reference_family_population_does_not_expand_interactive_queries": 35,
    "test_production_lookup_and_sessions_at_reference_population": 30,
    "test_reference_population_capture_is_one_query_and_within_page_budget": 73,
    "test_forced_shutdown_waits_for_real_deadline_then_never_resends": 36,
    "test_blocked_prefix_advances_without_rescanning": 15,
    "test_installed_request_expiry_restores_prior_before_terminal_receipt": 6,
    "test_crash_after_ack_decision_completes_even_after_deadline": 6,
    "test_metrics_expiry_restores_prior_without_persisting_its_hash": 6,
    "test_all_entity_kinds_stage_in_bounded_batches_at_reference_scale": 23,
    "test_reference_confirmation_and_family_submit_during_incomplete_catchup": 90,
    # 2,700 Families populated and their occurrences seeded in bulk (#640);
    # about 5 s locally, 16 s in CI (#2739).
    "test_a_realistic_population_goes_idle_cheaply": 16,
    # Measured in #1200; each had been weighted as an ordinary case (then 1 s).
    "test_closure_functions_list_every_granted_routine_the_swap_closure_adds": 203,
    "test_scope_cost_on_a_history_sized_roster": 66,
    "test_a_stop_between_claim_and_send_holds_the_message_until_restart": 5,
    "test_complete_capture_is_not_the_interactive_page": 30,
    "test_funnel_from_real_paths_as_of_cutoffs_modes_and_parity": 20,
    # Restoring the scheduled campaign's snapshot (SNAPSHOT_AFFINITY), its
    # retired command line twin's setup took about 6 s, and 30 s while it
    # built the campaign itself.
    "test_a_closed_campaigns_held_mail_is_resolved_through_post": 7,
    # Measured in #2739, each more than 25 s above DEFAULT_SECONDS.
    "test_database_grants_wait_for_the_swap_closures_functions": 53,
    "test_sql_admits_three_load_agains_and_refuses_a_fourth": 33,
    # Each of its three parts reads every Admin page one way. As one test it
    # took 294 s on the median runner; locally a part now takes 0.21 times as
    # long as the whole did, under the same coverage measurement (#3367).
    "test_no_page_or_secret_form_leaks_a_secret_csrf_token_or_family_data": 84,
    # Measured in #3365 (the closure case above too). Its sibling
    # test_the_cases_of_the_issues has a hint per case in CASE_SECONDS.
    "test_random_sequences_follow_the_model": 33,
    # Three subprocess migrations into two extra databases (issue #487);
    # about 130 s on a packed runner (#1200), 146 s median and up to 215 s
    # in #2739's runs, 178 s in #3334's.
    "test_previous_release_upgraded_matches_fresh_install": 178,
    # The same from the floor (#3517), when the floor is not the previous
    # release; it passes at once when it is.
    "test_the_floor_upgraded_matches_fresh_install": 178,
    # #3334: unhinted tests of 15 s or more, each off by more than 30% or 15 s
    # from its module's weight or DEFAULT_SECONDS.
    "test_a_misspelled_rename_keeps_the_old_set_until_a_refresh_finds_it": 32,
    "test_recipient_refusals_are_at_the_field": 18,
    "test_a_reminder_stopped_redated_and_stopped_again_keeps_its_new_time": 27,
    "test_start_go_live_reviews_and_applies_and_records_the_irreversible_step": 26,
    "test_directory_response_filters_follow_the_dashboard_rows": 25,
    "test_an_outage_pause_lifts_after_its_cooldown": 24,
    "test_load_again_runs_the_failed_final_load_again_and_setup_completes": 24,
    "test_cancel_go_live_through_its_review": 22,
    "test_the_page_and_pk_admin_export_the_same_timeline": 22,
    "test_the_rest_get_the_invitation_and_skip_the_reminders_already_sent": 22,
    "test_a_pause_is_resumed_through_get_and_post": 21,
    "test_cancel_after_a_failed_load_again_disposes_of_every_run": 21,
    "test_check_follows_a_stop_through_failure_retry_and_end": 6,
    "test_dispatch_cancels_a_prepared_reminder_the_family_skips": 21,
    "test_resume_cancels_a_delivered_workgroup_familys_prepared_reminder": 21,
    "test_retry_failed_mail_preparation": 21,
    "test_a_schedule_edit_in_the_lead_window_sends_each_family_once": 20,
    "test_an_idle_loop_takes_no_work_order_lock": 20,
    "test_resume_skips_workgroup_reminders_and_keeps_the_invitation": 20,
    "test_each_loop_reads_its_own_settings": 19,
    "test_resume_keeps_a_renamed_workgroups_families_until_a_refresh": 19,
    "test_a_census_backed_campaign_is_navigable_without_naming_the_campaign": 18,
    "test_a_newer_stop_with_nobody_left_does_not_hide_an_older_one": 18,
    "test_a_reminder_is_sent_to_the_rest": 18,
    "test_an_abandoned_test_delivery_is_cancelled_once_its_attempts_are_spent": 18,
    "test_any_order_of_steps_leaves_one_open_change": 18,
    "test_family_and_leader_mail_due_together": 18,
    "test_native_queue_detail_and_edit_without_assignment": 18,
    "test_two_consumers_never_send_an_email_twice": 18,
    "test_a_boundary_falling_due_starts_on_that_loop": 17,
    "test_a_paused_production_send_to_the_rest_waits_for_resume": 17,
    "test_a_response_in_the_lead_window_cancels_that_familys_reminder": 17,
    "test_batches_send_faster_than_one_at_a_time": 17,
    "test_download_form_queues_each_format_from_a_protected_capture": 17,
    "test_prepared_reminder_is_sent_once_with_unchanged_credentials": 17,
    "test_the_mail_queue_sends_a_stopped_send_to_the_rest_in_place": 17,
    "test_a_change_to_the_email_keeps_the_send_stopped_until_sent_to_the_rest": 16,
    "test_a_pause_in_the_lead_window_holds_every_prepared_reminder": 16,
    "test_a_reminder_prepared_ahead_is_not_sent_during_a_pending_rename": 16,
    "test_edit_entered_by_hand_and_bulk_post_their_own_forms": 16,
    "test_timeline_for_administrators_and_staff": 16,
    # #4209: functions of 15 s or more, off their weight as in #3334.
    "test_live_answers_cost_no_more_as_a_parish_grows": 67,
    "test_twenty_wrong_first_choices_leave_sixty_sign_ins_within_the_limits": 33,
    "test_each_of_three_reminders_is_measured_by_its_own_time": 30,
    "test_a_fault_that_keeps_coming_back_sends_one_notice_a_gap": 29,
    "test_several_thousand_memberships_are_one_quick_pass": 29,
    "test_mail_paused_at_the_close_is_counted_as_not_sent": 26,
    "test_a_leader_added_on_the_users_page_does_not_stop_confirm": 24,
    "test_the_newer_one_still_goes_after_a_late_older_one": 24,
    "test_a_stopped_reminder_dated_later_reaches_the_families_invited_late": 22,
    "test_the_catch_up_records_the_version_in_use": 22,
    "test_a_prepared_email_is_cancelled_and_says_why": 21,
    "test_a_resume_sends_the_newer_one_after_a_late_older_one": 21,
    "test_one_moved_past_the_later_one_is_the_later_one": 21,
    "test_a_later_reminder_replaces_it": 20,
    "test_a_resume_and_planning_skip_an_unused_row": 20,
    "test_a_stopped_one_names_the_later_reminder_not_the_stop": 20,
    "test_missing_again_before_it_goes": 20,
    "test_send_to_the_rest_leaves_the_family_out": 20,
    "test_still_after_a_later_one_failed_too": 20,
    "test_the_counts_and_the_resume_stay_cheap_for_many_families": 20,
    "test_the_last_tries_alone_can_be_stopped": 20,
    "test_a_rehearsal_follows_the_same_rule": 19,
    "test_an_unused_row_waits_while_the_later_one_is_unsure": 19,
    "test_many_families_back_at_once": 19,
    "test_next_go_live_requires_new_test_cleanup_and_confirmation_not_links": 19,
    "test_the_preview_counts_the_others_and_says_who_is_left_out": 19,
    "test_the_preview_names_no_reminder_that_nobody_gets": 19,
    "test_a_change_sends_no_earlier_one_after_a_later_one": 18,
    "test_a_changed_or_expired_confirmation_acknowledges_nothing": 18,
    "test_a_refused_send_waits_for_resume_and_goes_to_who_missed_it": 18,
    "test_a_restore_holds_what_may_have_been_made_again": 18,
    "test_a_testing_resume_waits_for_the_change_too": 18,
    "test_a_waiting_newer_one_goes_before_the_older_sent_to_the_rest": 18,
    "test_an_invitations_follow_up": 18,
    "test_not_after_a_later_one_reached_the_family": 18,
    "test_the_later_of_two_missed_reminders_comes_back": 18,
    "test_a_change_sends_it_when_no_later_one_reached_the_family": 17,
    "test_a_changed_text_makes_one_email": 17,
    "test_a_reminder_prepared_ahead_is_not_sent_once_the_family_is_excluded": 17,
    "test_a_reminders_follow_up": 17,
    "test_a_stop_counts_the_tries_beside_the_emails_left": 17,
    "test_every_automatic_read_is_held_to_the_new_role": 17,
    "test_live_reads_find_each_familys_response_by_itself": 17,
    "test_testing_mode_follows_the_same_rule": 17,
    "test_the_tick_box_and_the_binding_are_checked_by_the_server": 17,
    "test_workgroup_family_gets_no_reminder_and_keeps_everything_else": 17,
    "test_a_correction_that_was_not_applied_is_named": 16,
    "test_a_pause_keeps_it_until_mail_resumes": 16,
    "test_a_removed_reminder_never_comes_back": 16,
    "test_a_resume_never_sends_the_text_that_was_corrected": 16,
    "test_only_a_reminder_of_the_same_send_counts": 16,
    "test_send_to_the_rest_brings_one_email": 16,
    "test_the_campaigns_end_counts_as_it_stands_then": 16,
    "test_two_planners_make_it_once": 16,
    "test_what_arrives_between_the_look_and_the_send_counts": 16,
}

# Per-test fixture construction is often more expensive than the assertion.
# Rounded module means include setup/call/teardown, excluding each runner's
# first case (which pays session-wide schema creation). Expensive exact cases
# above take precedence. New modules still get the conservative default; these
# hints affect distribution only, never which tests must execute. The modules
# of SNAPSHOT_AFFINITY's groups below weigh what their tests take restoring a
# snapshot, not building it (#2742); see there.
#
# #3334 refitted the map, in name order: every module whose other tests (those
# no hint above covers) were off their weight by 30 s or more and 30% in all,
# at their mean, rounded (at least 1). #3374 left many modules' tests well
# under a second, and some (sending and refreshing) far over the default, so
# the map is long; a module within that of DEFAULT_SECONDS has no entry.
MODULE_SECONDS = {
    "test_accept_once_postgresql.py": 10,
    "test_activation_postgresql.py": 1,
    "test_activation_sql_races_postgresql.py": 5,
    "test_activation_views_postgresql.py": 8,
    "test_active_roles_postgresql.py": 4,
    "test_added_member_links_postgresql.py": 4,
    "test_address_retry_ends_postgresql.py": 13,
    "test_address_retry_postgresql.py": 5,
    "test_admin_defect_errors_postgresql.py": 1,
    "test_admin_generic_content_postgresql.py": 7,
    "test_admin_generic_postgresql.py": 6,
    "test_admin_generic_report_emails_postgresql.py": 7,
    "test_admin_generic_worklists_postgresql.py": 7,
    "test_admin_help_postgresql.py": 4,
    "test_admin_input_refusal_log_postgresql.py": 1,
    "test_admin_reachability_postgresql.py": 10,
    "test_alert_repeat_backoff_postgresql.py": 1,
    "test_audit_context_postgresql.py": 1,
    "test_audit_ownership_postgresql.py": 1,
    "test_automation_fresh_confirmation_postgresql.py": 7,
    "test_automation_sessions_postgresql.py": 1,
    "test_background_grants_postgresql.py": 1,
    "test_backup_offsite_postgresql.py": 1,
    "test_backup_request_postgresql.py": 1,
    "test_bootstrap_postgresql.py": 1,
    "test_bulk_try_again_postgresql.py": 8,
    "test_by_hand_while_off_postgresql.py": 5,
    "test_campaign_archive_download_postgresql.py": 6,
    "test_campaign_comparison_postgresql.py": 6,
    "test_campaign_create_from_file_postgresql.py": 4,
    "test_campaign_end_counts_postgresql.py": 5,
    "test_campaign_postgresql.py": 1,
    "test_campaign_review4_postgresql.py": 1,
    "test_campaign_review_guards_postgresql.py": 1,
    "test_campaign_setup_upload_postgresql.py": 1,
    "test_cancel_event_author_postgresql.py": 1,
    "test_card_answers_postgresql.py": 5,
    "test_census_addition_undo_postgresql.py": 4,
    "test_census_addition_withdraw_postgresql.py": 5,
    "test_census_additions_postgresql.py": 4,
    "test_census_conflict_postgresql.py": 4,
    "test_census_edit_postgresql.py": 4,
    "test_census_pipeline_review_postgresql.py": 4,
    "test_census_publication_postgresql.py": 5,
    "test_census_refresh_sources_postgresql.py": 5,
    "test_census_reports_taken_back_postgresql.py": 8,
    "test_census_reports_walk_postgresql.py": 21,
    "test_census_resolution_postgresql.py": 4,
    "test_census_review_postgresql.py": 4,
    "test_census_taken_back_postgresql.py": 7,
    "test_census_terminal_undo_postgresql.py": 5,
    "test_census_undo_open_changes_postgresql.py": 7,
    "test_census_worklist_page_postgresql.py": 4,
    "test_cleanup_tasks_postgresql.py": 4,
    "test_cleared_value_conflict_postgresql.py": 8,
    "test_clock_set_back_postgresql.py": 4,
    "test_comparison_exports_postgresql.py": 8,
    "test_configuration_postgresql.py": 1,
    "test_confirmation_guards_postgresql.py": 5,
    "test_confirmation_readiness_postgresql.py": 23,
    "test_confirmation_sql_postgresql.py": 4,
    "test_db_snapshots_postgresql.py": 1,
    "test_debug_off_switch_postgresql.py": 1,
    "test_delivery_closed_postgresql.py": 5,
    "test_delivery_control_postgresql.py": 18,
    "test_delivery_digest_recovery_postgresql.py": 10,
    "test_delivery_guards_postgresql.py": 1,
    "test_delivery_reach_postgresql.py": 9,
    "test_delivery_resolution_postgresql.py": 4,
    "test_delivery_views_postgresql.py": 3,
    "test_directories_postgresql.py": 3,
    "test_drop_exact_exports_postgresql.py": 1,
    "test_due_work_health_postgresql.py": 1,
    "test_email_opt_out_prefill_postgresql.py": 4,
    "test_entered_incorrectly_postgresql.py": 6,
    "test_family_auth_postgresql.py": 1,
    "test_family_census_postgresql.py": 1,
    "test_family_mail_bulk_postgresql.py": 6,
    "test_family_mail_prepare_ahead_postgresql.py": 10,
    "test_family_mail_session_postgresql.py": 5,
    "test_family_mail_test_postgresql.py": 5,
    "test_family_mail_worker_postgresql.py": 4,
    "test_family_questions_postgresql.py": 1,
    "test_family_search_postgresql.py": 4,
    "test_family_send_rest_postgresql.py": 10,
    "test_family_send_stop_postgresql.py": 5,
    "test_find_names_postgresql.py": 2,
    "test_financial_guard_postgresql.py": 1,
    "test_financial_report_postgresql.py": 5,
    "test_financial_responses_postgresql.py": 4,
    "test_finish_campaign_postgresql.py": 5,
    "test_gender_as_word_postgresql.py": 6,
    "test_go_live_changes_postgresql.py": 4,
    "test_go_live_check_postgresql.py": 6,
    "test_go_live_cleanup_postgresql.py": 4,
    "test_go_live_confirm_postgresql.py": 5,
    "test_go_live_prepare_postgresql.py": 5,
    "test_google_postgresql.py": 1,
    "test_guard_speed_postgresql.py": 4,
    "test_home_address_prefill_postgresql.py": 3,
    "test_home_stopped_send_postgresql.py": 10,
    "test_hosted_files_postgresql.py": 1,
    "test_ignored_member_requests_postgresql.py": 4,
    "test_incident_ends_postgresql.py": 1,
    "test_information_limitation_review_postgresql.py": 3,
    "test_integration_views_postgresql.py": 1,
    "test_kept_response_postgresql.py": 5,
    "test_last_box_answer_postgresql.py": 7,
    "test_leader_email_bulk_postgresql.py": 5,
    "test_leader_emails_postgresql.py": 4,
    "test_limiter_recovery_postgresql.py": 1,
    "test_limiting_postgresql.py": 1,
    "test_live_ministries_postgresql.py": 5,
    "test_local_sign_in_postgresql.py": 1,
    "test_log_detail_postgresql.py": 1,
    "test_log_views_postgresql.py": 1,
    "test_mail_daily_limit_postgresql.py": 3,
    "test_mail_halt_again_postgresql.py": 10,
    "test_mail_health_postgresql.py": 7,
    "test_member_requests_postgresql.py": 3,
    "test_ministry_activity_postgresql.py": 1,
    "test_ministry_contacts_postgresql.py": 7,
    "test_ministry_count_links_postgresql.py": 5,
    "test_ministry_followup_postgresql.py": 6,
    "test_ministry_reports_postgresql.py": 7,
    "test_ministry_responses_postgresql.py": 4,
    "test_ministry_review_postgresql.py": 6,
    "test_ministry_submit_postgresql.py": 5,
    "test_ministry_terminal_undo_postgresql.py": 5,
    "test_new_member_id_correction_postgresql.py": 5,
    "test_new_member_requests_postgresql.py": 6,
    "test_on_the_way_postgresql.py": 9,
    "test_open_form_opener_postgresql.py": 5,
    "test_open_limitation_postgresql.py": 5,
    "test_outbox_boundaries_postgresql.py": 1,
    "test_outbox_postgresql.py": 1,
    "test_outcome_cuts_postgresql.py": 6,
    "test_page_boxes_postgresql.py": 6,
    "test_pledge_conflicts_postgresql.py": 4,
    "test_pledge_refresh_postgresql.py": 4,
    "test_pledge_review_postgresql.py": 4,
    "test_pledge_terminal_undo_postgresql.py": 4,
    "test_publication_tasks_postgresql.py": 4,
    "test_publication_worker_postgresql.py": 4,
    "test_published_refresh_postgresql.py": 5,
    "test_receipt_dispatch_postgresql.py": 3,
    "test_recovery_postgresql.py": 1,
    "test_refresh_checks_postgresql.py": 5,
    "test_refresh_schedule_postgresql.py": 1,
    "test_refused_row_postgresql.py": 8,
    "test_reminder_again_postgresql.py": 13,
    "test_reminder_workgroup_postgresql.py": 10,
    "test_reminder_workgroup_rename_postgresql.py": 9,
    "test_remove_mailing_address_postgresql.py": 7,
    "test_removed_value_refresh_postgresql.py": 5,
    "test_renewals_postgresql.py": 7,
    "test_repeated_spaces_postgresql.py": 6,
    "test_report_conversion_postgresql.py": 5,
    "test_report_delivery_postgresql.py": 7,
    "test_report_email_charts_postgresql.py": 7,
    "test_report_email_copy_postgresql.py": 6,
    "test_report_email_editor_postgresql.py": 4,
    "test_report_leaving_recipient_postgresql.py": 10,
    "test_report_pipeline_postgresql.py": 1,
    "test_report_recovery_coverage_postgresql.py": 1,
    "test_report_schedules_postgresql.py": 10,
    "test_report_workspace_postgresql.py": 8,
    "test_requests_postgresql.py": 1,
    "test_response_authority_postgresql.py": 1,
    "test_resubmission_phase_order_postgresql.py": 5,
    "test_resume_waits_postgresql.py": 9,
    "test_review_live_postgresql.py": 5,
    "test_review_round2_postgresql.py": 1,
    "test_review_wizard_postgresql.py": 5,
    "test_review_wizard_sections_postgresql.py": 6,
    "test_reviewed_form_additions_postgresql.py": 5,
    "test_reviewed_form_postgresql.py": 5,
    "test_roster_entries_postgresql.py": 5,
    "test_same_address_postgresql.py": 4,
    "test_schedule_reconciliation_postgresql.py": 1,
    "test_schema_fingerprint_postgresql.py": 1,
    "test_secret_requests_postgresql.py": 1,
    "test_send_alerts_postgresql.py": 4,
    "test_send_by_hand_waits_postgresql.py": 8,
    "test_send_rest_after_reminder_postgresql.py": 16,
    "test_series_in_force_postgresql.py": 4,
    "test_settle_leader_emails_postgresql.py": 5,
    "test_setup_backup_step_postgresql.py": 6,
    "test_setup_completion_postgresql.py": 1,
    "test_setup_credentials_postgresql.py": 1,
    "test_setup_final_execution_postgresql.py": 5,
    "test_setup_users_postgresql.py": 1,
    "test_shifted_scan_reason_postgresql.py": 1,
    "test_source_attempts_postgresql.py": 1,
    "test_source_compaction_postgresql.py": 1,
    "test_source_corpus_evidence_postgresql.py": 1,
    "test_source_data_age_postgresql.py": 1,
    "test_source_failures_postgresql.py": 1,
    "test_source_payloads_postgresql.py": 1,
    "test_source_requests_postgresql.py": 1,
    "test_source_send_hold_postgresql.py": 1,
    "test_source_snapshots_postgresql.py": 1,
    "test_stale_submit_postgresql.py": 5,
    "test_storage_postgresql.py": 1,
    "test_stuck_mail_postgresql.py": 4,
    "test_submit_failure_postgresql.py": 1,
    "test_system_health_records_postgresql.py": 1,
    "test_task_logins_postgresql.py": 1,
    "test_task_status_postgresql.py": 1,
    "test_taskrun_postgresql.py": 1,
    "test_testing_before_start_postgresql.py": 3,
    "test_testing_exports_postgresql.py": 4,
    "test_testing_review_actions_postgresql.py": 4,
    "test_testing_review_streams_postgresql.py": 4,
    "test_timeline_reviews_postgresql.py": 5,
    "test_timeout_logging_postgresql.py": 1,
    "test_unattributed_giving_postgresql.py": 1,
    "test_update_notice_postgresql.py": 1,
    "test_update_runs_postgresql.py": 1,
    "test_update_settings_postgresql.py": 1,
    "test_waiting_mail_postgresql.py": 6,
    "test_wide_menu_logo_postgresql.py": 1,
    "test_withdrawal_postgresql.py": 6,
}

# Database tests that restore one prepared-database snapshot (#2742). A
# partition's pytest session builds a snapshot the first time one of its
# tests needs it, and its later tests restore a copy instead, so a key's
# tests spread over many partitions built it in each: about 15 s for the
# confirmed campaign and 17 s for the scheduled one (each test's median
# before snapshots less its restoring seconds in pull request run
# 47957134123), 61 builds in that run. partition() keeps each group's
# collected tests in one partition, as baseline_partition does for
# BASELINE_AFFINITY. A group is (seconds of one build, members). A member
# names a database test module (every test in it) or a module and
# module-level test function, which wins over another group's module. A
# member module's tests that build normally (a patched input or another
# start offset) come along at their own hints.
#
# Each chain is split in two by module name. A partition runs its tests in
# name order, so a half's tests run close together, within the ten-minute
# snapshot age limit (snapshots.TTL_ENV), and build about once; a whole
# chain spans most of a partition's run and was rebuilt once more. Halves
# also bound the damage when every test builds again (snapshots switched
# off, or a regression that always falls back): before snapshots a whole
# chain's tests took 1,185 to 1,384 s, more than an ordinary partition, but
# a half at most about 700 s. Replayed with every test building, the
# slowest partition took 1,230 to 1,550 s (1,120 to 1,280 s ungrouped), so
# switching snapshots off in CI for good means emptying this map and
# refitting its modules' hints in the same change.
#
# Those modules' hints above are refitted to their tests' restoring
# seconds, from that run and, less the build, six earlier full pull request
# runs of 2026-12-07 (47886349826, 47887295327, 47907112304, 47918129629,
# 47931187267 and 47947015106), wherever off by more than about 30% or
# 15 s (#2739's rule). Replayed on all nine runs of that day, the groups
# cut each run's database seconds by about 830 s (750 to 860), and with the
# refitted hints the slowest ordinary partition went from a median 28% over
# the mean to 12%. Each half weighed at most about 340 s of estimate, a third
# of an ordinary partition's share; since #4209 the heaviest weighs about
# 590 s, two thirds of one. test_quality_ci checks that
# every member still names a snapshot user, and that every module using
# db_snapshots is a member or named as one that never restores.
_DATABASE = "tests/stewardship/database/test_"


def _modules(*names):
    """The database test modules NAMES, as SNAPSHOT_AFFINITY members."""
    return tuple(f"{_DATABASE}{name}_postgresql.py" for name in names)


SNAPSHOT_AFFINITY = {
    # ready_cleanup and ready_links, undated.
    "confirmed campaign, first half": (
        15,
        _modules(
            "activation_sql_races",
            "activation_views",
            "admin_generic_go_live",
            "automation_fresh_confirmation",
            "confirmation_guards",
            "confirmation_readiness",
            "confirmation_sql",
        ),
    ),
    "confirmed campaign, second half": (
        15,
        _modules(
            "go_live_changes",
            "go_live_check",
            "go_live_cleanup",
            "go_live_confirm",
            "testing_exports",
            "testing_pause",
        )
        + (
            f"{_DATABASE}resume_waits_postgresql.py"
            "::test_a_testing_resume_waits_for_the_change_too",
        ),
    ),
    # The scheduled campaign: ready_cleanup, ready_links and the confirmed
    # level, dated two days ahead (dated_setup). One test in the confirmed
    # campaign's modules calls confirmed(days=2) in its body, which
    # restores this chain's snapshot when its partition holds one.
    "scheduled campaign, first half": (
        17,
        _modules(
            "admin_generic",
            "admin_generic_mail",
            "admin_generic_reviews",
            "delivery_closed",
            "generic_command_page",
        )
        + (
            f"{_DATABASE}admin_generic_go_live_postgresql.py"
            "::test_cancel_go_live_through_its_review",
            f"{_DATABASE}finish_campaign_postgresql.py"
            "::test_mail_paused_at_the_close_is_counted_as_not_sent",
        ),
    ),
    "scheduled campaign, second half": (
        17,
        _modules(
            "delivery_control",
            "delivery_digest_recovery",
            "resume_paused_reports",
            "resume_sender_check",
            "schedule_test_link",
            "withdrawal",
            "withdrawal_work",
        ),
    ),
}

# Cases of one test function that cost very different amounts, each weighed
# on its own (an exact case's hint wins over its function's).
CASE_SECONDS = {
    # Only the loaded case retains a real source lease. Do not assign the
    # unloaded case its sibling's 90-second expiry cost simply because they
    # share a name.
    "test_cancel_cleans_catalog_and_its_final_load_but_keeps_bound_receipts[False]": 5,
    # Measured in #3365 at 80 s for the function; in #3334's runs the member
    # case took 132 to 135 s and the new member case 39 to 55 s.
    "test_the_cases_of_the_issues[member]": 134,
    "test_the_cases_of_the_issues[new member]": 64,
}

# Every other database test's seconds. In #2739's runs the tests without a
# hint took about 2.5 s on average (median 1.5 s), not the one second they
# had been weighted. Replayed on those runs with the refitted hints above, a
# one-second default left the carriers, which take the last and cheapest
# looking tests, 25 to 40% over their half share. Three, slightly high,
# kept them at it and put the slowest ordinary partition 14% over the
# mean on average across the runs, against 30% with the old hints. After
# #3374 the tests without a hint took 2.3 s on average (median 1.4 s), and
# with the modules above refitted around it (#3334) the rest average two.
# The carriers depend on it, although in a full run their baseline parts end
# last since #4209.
DEFAULT_SECONDS = 2


# The leading partitions that carry the CPU-heavy non-database baseline's
# parts beside their database tests (quality_ci.baseline_parts and
# run_with_baseline), each alone in its CI job, so that no runner holds more
# than three parts (quality_ci.BASELINE_PARTS; #2707, #3856). ci.yml names
# the carriers' jobs: the contract tests say where.
BASELINE_CARRIERS = 3
# Each carrier's share of the database seconds, as a fraction of an ordinary
# partition's: with a whole one beside the baseline, partition one was
# stopped at its deadline (#2065). It was half until #3856. With the baseline
# on three carriers, three quarters still end well inside the deadline, and
# leave less for the other jobs, which are one fewer.
FIRST_SHARE = Fraction(3, 4)


def carriers(count):
    """Return how many leading partitions of ``count`` carry baseline parts.

    At least one, and never every partition: the carriers' reduced shares
    need an ordinary partition to take the rest, so a two-partition run
    (as in the tests) keeps the single carrier it always had.
    """
    return max(1, min(BASELINE_CARRIERS, count - 1))


# Partitions one CI job runs concurrently, each against its own PostgreSQL
# cluster and Valkey (issue #625). This is the one tuning knob: the contract
# tests derive the workflow's job matrix and its Valkey services from it, and
# fail naming what to change (the job starts one PostgreSQL cluster per
# partition itself, quality_template). Three per job keeps a full run's
# PostgreSQL group to sixteen of the account's twenty concurrent job slots
# for DATABASE_PARTITIONS (#625, #2707, #3365, #3856, #4209). It also
# fits a 4 vCPU / 16 GB hosted runner: the partitions spend much of their
# time waiting on PostgreSQL and on real lease and drain deadlines, and three
# 2 GiB tmpfs clusters plus three pytest processes stay well inside 16 GB.
# They do slow each other: beside one other partition a test took 10% less
# time than beside two, and alone 19% less (#3365).
# Each carrier job holds only its carrier partition and that carrier's
# baseline parts, which need no cluster.
PARTITIONS_PER_JOB = 3
# A full run's partitions: the carriers and thirteen jobs of three.
# quality_ci.SHARD_TIMEOUT says when to raise it. ci.yml's gate repeats this
# count, the next one and the jobs each needs (database_plan); the contract
# tests compare them.
DATABASE_PARTITIONS = 42
# A pull request's: the carriers and ten jobs. It measures no coverage
# (#4088), so its tests take about 0.7 times as long and 33 stay far from the
# limit, while three more jobs would fill the account's twenty and hold back
# its other jobs and other pull requests by up to ten minutes (#4209).
PULL_REQUEST_PARTITIONS = 33
# The most partitions ``partition`` deals to: a bound on a mistyped count.
MAX_PARTITIONS = 48


def job_count(count, per_job=PARTITIONS_PER_JOB):
    """Return how many packed CI jobs run ``count`` partitions."""
    light = carriers(count)
    return light + -(-(count - light) // per_job)


def database_plan(event):
    """The partitions a run of EVENT deals its database tests to, and the
    shard jobs that run them: only a pull request takes the smaller plan. An
    applied selection (selected_count) may then need fewer of them."""
    pull_request = event == "pull_request"
    count = PULL_REQUEST_PARTITIONS if pull_request else DATABASE_PARTITIONS
    return count, list(range(1, job_count(count) + 1))


# A ready pull request's applied database test selection (#2844) runs in as
# few shard jobs as it needs: each ordinary partition is planned at about
# this many estimated seconds (``estimated_seconds``), a little under a full
# run's share. By the hints, the 10,014 tests of 2026-12-17 took about
# 34,000 s, 1,000 s an ordinary partition of 35, whose tests really take
# about 800 s on an ordinary runner and 1,100 on a slow one, against
# quality_ci.SHARD_TIMEOUT's 1,800 s (#3365); this was 900. #3334's refit
# brought the estimates near the real seconds: the 9,983 tests of 2026-12-18
# weigh about 28,300 s instead of 33,900, so this fell by the same ratio, to
# 750; with #4209's refit its 12,093 tests weigh 37,200 s instead of 33,800. A
# small selection (up to about 45 modules) keeps its job count; a larger one
# can move by one job either way, as the modules were refitted unevenly and
# its estimate is now nearer its real seconds. In random selections of 60
# modules, 24 of 400 moved: one went from 3,372 old estimated seconds at
# 900 a partition (three jobs) to 3,105 new ones at 750 (four). The
# margin is for tests the selector cannot size: those main added since the
# map (at most about 1% of the suite's seconds a day) and a new test file's
# parametrized cases (quality_select.unknown_seconds counts each function
# once).
SELECTED_PARTITION_SECONDS = 830


def selected_count(seconds, count, per_job=PARTITIONS_PER_JOB):
    """The partition count for a selection of ``seconds`` estimated seconds.

    A selection runs in as few CI jobs as it needs (#2844): the carriers,
    which always run with the non-database baseline, take their
    ``FIRST_SHARE`` of a ``SELECTED_PARTITION_SECONDS`` partition each, and
    whole jobs of ``per_job`` ordinary partitions take the rest: at least
    one such job, so a selection's tests the map does not know always have
    an ordinary partition. Never more than ``count``, the full run's
    partitions.
    """
    light = carriers(count)
    rest = Fraction(seconds) / SELECTED_PARTITION_SECONDS - light * FIRST_SHARE
    jobs = max(1, math.ceil(rest / per_job))
    return min(count, light + per_job * jobs)


def estimated_seconds(nodeid):
    """Estimate execution only; parameter changes remain independently assigned."""
    case = nodeid.rsplit("::", 1)[-1]
    module = nodeid.split("::", 1)[0].rsplit("/", 1)[-1]
    return CASE_SECONDS.get(
        case,
        SLOW_TEST_SECONDS.get(
            case.split("[", 1)[0], MODULE_SECONDS.get(module, DEFAULT_SECONDS)
        ),
    )


def partition(
    nodeids: list[str],
    index: int,
    count: int,
    cost=estimated_seconds,
    first_share=FIRST_SHARE,
    affinity=None,
) -> list[str]:
    """Assign every unique test once, independently of collection ordering.

    ``cost`` estimates one node's seconds; the database hints above by
    default. Whatever it returns, every node lands in exactly one partition.
    Each of the ``carriers(count)`` leading partitions ends with about
    ``first_share`` of an ordinary partition's estimated seconds (see
    FIRST_SHARE); ``1`` gives every partition an equal share.

    ``affinity`` maps group names to (setup seconds, members), as
    SNAPSHOT_AFFINITY (the default) does; ``{}`` groups nothing. The nodes
    of each group travel as one unit, weighed as their costs plus the setup
    once, so they all land in one partition. Any other node is its own unit.
    """
    if (
        type(index) is not int
        or type(count) is not int
        or not 1 <= index <= count <= MAX_PARTITIONS
        or len(nodeids) != len(set(nodeids))
    ):
        raise ValueError("Invalid or duplicate CI test partition")
    affinity = SNAPSHOT_AFFINITY if affinity is None else affinity
    # A unit is a lone node (its ID) or a group's nodes (the 1-tuple of the
    # group's name, which no node ID can equal). A unit is labelled by its
    # lowest node ID for the digest tie-break, so a lone node sorts exactly
    # as it did before groups existed.
    units = {}
    for node in nodeids:
        name = affinity_group(node, affinity)
        units.setdefault(node if name is None else (name,), []).append(node)
    weight = {
        unit: sum(cost(node) for node in nodes)
        + (affinity[unit[0]][0] if type(unit) is tuple else 0)
        for unit, nodes in units.items()
    }
    label = {unit: min(nodes) for unit, nodes in units.items()}
    groups = [[] for _ in range(count)]
    loads = [0] * count
    # Heaviest-first assignment fills the least-loaded partition, so a head
    # start of (1 - share) ordinary shares leaves each of the ``light``
    # carriers with about ``share`` of one: with every partition at load L,
    # the total is (count - light + light * share) * L. Fractions keep the
    # arithmetic exact for the integer hint seconds, so every runner
    # computes the same assignment.
    share = Fraction(first_share)
    if not 0 < share <= 1:
        raise ValueError("Invalid first partition share")
    if count > 1 and share != 1:
        light = carriers(count)
        total = sum(weight.values())
        start = (1 - share) * total / (count - light + light * share)
        loads[:light] = [start] * light
    # Lexical ties repeatedly put the same parameter positions on one runner.
    # A stable digest spreads those unrelated fixture costs without randomizing
    # collection or omitting any node. Return each owner's nodes in normal order.
    for unit in sorted(
        units,
        key=lambda unit: (
            -weight[unit],
            hashlib.sha256(label[unit].encode()).digest(),
            label[unit],
        ),
    ):
        target = min(range(count), key=lambda shard: (loads[shard], shard))
        groups[target].extend(units[unit])
        loads[target] += weight[unit]
    return sorted(groups[index - 1])


# Scheduling hints for the non-database baseline's parts (#2508): the median
# seconds of its slowest cases in the 46 job-one logs of 2026-11-30 and
# 2026-12-01, keyed by exact case like CASE_SECONDS. Every other baseline
# node costs its file's rate below, or else BASELINE_DEFAULT_SECONDS.
# Unweighted, the first of these landed wherever the node digest dealt it,
# and the slowest of three parts ran 4 to 14% over their mean. Like the
# database hints, these change placement only. The
# task-creator scans' 155 and 21 s hints went when #2675 made them share one
# parse and one import index. #2739 refitted the hints off by more than
# about 30% or 15 s from the slowest-20 durations of the nine full runs of
# 2026-12-07 that had #2795 and #2815 (dispatch 47759604805 and pull request
# runs 47752199867, 47752872245, 47766853859, 47769954492, 47785958155,
# 47788780596, 47789074215 and 47789334927): each case's median setup, call
# and teardown, rounded up. After #2732, #2733 and #2734 the validation-code,
# traceability and retired-word scans took about 5 s or less (when they
# showed in their part's slowest 20 at all), so they lost their hints;
# cases that took 15 s or more gained one. #3133 refitted them by the same
# rule from the runs named below, and added test_quality_select.py's eight
# cases of 25 s or more, most of that file's time. #3334 refitted them by the
# same rule (each runner's speed divided out, as for the rates below) from
# the carrier logs of eleven full runs of 2026-12-17 and 18 (pull request
# runs 50122505817, 50155069475, 50170183835, 50174846217, 50206536283,
# 50222445675, 50248285981, 50283953380 and 50283975350, dispatches
# 50197945606 and 50236742026), and added the cases of 15 s or more in files
# without a rate: test_quality_select.py's newest real-tree case took 214 s
# at a weight of 1/32 s, and its part was the slowest in most of those runs.
# #3856 refitted them by the same rule from the carrier logs of ten full
# runs of 2026-12-24 (51511096748, 51590276634, 51601093798, 51605705142,
# 51608774431, 51617674677, 51628014038, 51637213750, 51642163228 and
# 51653052184), and took out five that no part's slowest 20 named any more:
# test_quality_select.py weighed 503 s and took 258. #4209 refitted them from
# the carriers of its two runs (above), and #4411 from those of the three full
# runs on forty-two partitions of 2026-12-29 and 30 (52586885978, 52687476620
# and 52771100757), each carrier's speed taken from its database tests: some
# heavy files were on the third carrier each time, whose runner was slow each
# time, and looked slow themselves.
BASELINE_CASE_SECONDS = {
    "test_real_tree_src_change_narrows_unless_beside_the_helper": 87,
    "test_real_tree_fake_gmail_helper_keeps_every_shard_job": 14,
    "test_real_test_parishsoft_source_change_selects_its_database_tests": 25,
    "test_real_suite_import_graph_traces_shared_test_helpers": 47,
    "test_real_tree_template_rule_with_a_synthetic_map": 9,
    "test_nothing_outside_the_package_and_its_tests_imports_it": 53,
    "test_nothing_but_the_host_packages_and_their_tests_imports_the_shared": 37,
    "test_checks_turned_off_and_on_again_alert_nobody[daily]": 32,
    "test_checks_turned_off_and_on_again_alert_nobody[weekly]": 32,
    "test_a_run_killed_at_any_moment_is_finished_by_the_next": 19,
    "test_a_run_killed_before_any_call_is_finished_by_the_next": 17,
    "test_package_code_starts_children_only_through_start_child": 17,
    "test_the_scan_reads_every_kind_of_admin_text": 16,
    # #2794 stopped laying out every row of its 306-page PDF (95 s before).
    "test_annual_and_multi_year_documents_render_all_observations[3653]": 34,
    "test_no_product_imports_another_and_shared_code_imports_neither": 31,
    "test_reference_volume_preserves_latest_pledges_and_first_responses"
    "[historical]": 15,
    "test_reference_volume_preserves_latest_pledges_and_first_responses[current]": 13,
    "test_stewardship_python_starts_no_ssh": 16,
    "test_only_the_gateway_builds_the_put_session_and_only_the_worker_writes": 20,
    "test_share_wording_beyond_a_spreadsheet_cell_continues_in_later_rows": 11,
    # #4209.
    "test_the_real_host_tooling_helpers_do_not_count": 55,
    "test_every_database_test_that_names_the_help_or_a_document_is_listed": 40,
    "test_no_change_of_any_value_crashes_the_reader": 22,
    "test_only_the_shared_rule_orders_members_in_python": 16,
}
# Seconds per case of the baseline files whose many cases are all slow, such
# as those that run a real script (#3133): what the file's cases without a
# hint above took on average. At the former 1/16 s each,
# test_upgrade_script.py weighed 26 s and took 600, and its part took 84% of
# its deadline (1,518 of 1,800 s in #3130's run). A rate, not a total, so a
# file's weight follows its size. Fitted to 26 runs of 2026-12-08 to
# 2026-12-12 (full dispatches and pull requests), each runner's speed divided
# out, for the files of 30 s or more at twice the default or more; the
# upgrade script's rose with #3129 and fell when #3139 made its stand-ins
# cheaper. A new file of slow cases, or one split off a file here, needs its
# own entry. #3334 refitted the rates off by 30% or 15 s in all and gave one
# to every other file whose weight was off by 15 s or more, from the eleven
# runs above (its affinity group's setup counted, in proportion to the
# files' seconds, where it has one). #3856 refitted them alike from its ten
# runs above, #4209 from its two and #4411 from its three. That took out
# test_ui_pinned_actions.py's 51 s a case: its two cases took 0.4 s here.
# docs/guides/stewardship-test-efficiency.md says how to measure again.
BASELINE_FILE_CASE_SECONDS = {
    f"tests/{name}.py": Fraction(seconds)
    for name, seconds in {
        "hosttools/test_guard": "0.52",
        "hosttools/test_policy": "0.092",
        "stewardship/host/test_change": "0.11",
        "stewardship/host/test_install_start": "0.068",
        "stewardship/host/test_notice": "0.29",
        "stewardship/host/test_status_mount": "1.9",
        "stewardship/test_admin_help_coverage": "0.86",
        "stewardship/test_admin_help_topics": "0.11",
        "stewardship/test_archive_export": "0.41",
        "stewardship/test_backup": "3.2",
        "stewardship/test_browser_ci": "0.2",
        "stewardship/test_campaign_setup_file_reader": "0.33",
        "stewardship/test_converted_sheet_rules": "0.49",
        "stewardship/test_daily_digest_content": "0.22",
        "stewardship/test_database_gate": "0.96",
        "stewardship/test_export_columns": "1.1",
        "stewardship/test_family_mail_session": "0.58",
        "stewardship/test_install_script_terminal": "1.1",
        "stewardship/test_local_branch_inventory": "6.5",
        "stewardship/test_local_faketime": "0.45",
        "stewardship/test_local_script": "0.25",
        "stewardship/test_local_topology": "0.7",
        "stewardship/test_log_contract": "1",
        "stewardship/test_ministry_submit_rule": "2.6",
        "stewardship/test_offline_boundaries": "1.2",
        "stewardship/test_ops_pid_checks": "0.058",
        "stewardship/test_ops_scripts": "1.5",
        "stewardship/test_participation_rendering": "0.3",
        "stewardship/test_pk_admin": "0.4",
        "stewardship/test_pk_restore": "0.9",
        "stewardship/test_quality_ci": "0.64",
        "stewardship/test_quality_paths": "1.3",
        "stewardship/test_quality_select": "0.15",
        "stewardship/test_quality_template": "0.31",
        "stewardship/test_refusal_levels": "0.12",
        "stewardship/test_refused_form_page": "0.046",
        "stewardship/test_release_image": "0.28",
        "stewardship/test_report_blocks": "0.35",
        "stewardship/test_runtime_hba": "0.39",
        "stewardship/test_runtime_provisioning": "3.2",
        "stewardship/test_runtime_retarget": "5.7",
        "stewardship/test_runtime_topology": "0.51",
        "stewardship/test_source_cadence": "0.65",
        "stewardship/test_unsent_in_outage": "0.41",
        "stewardship/test_updater_recovery": "0.7",
        "stewardship/test_upgrade_host_progress": "1.3",
        "stewardship/test_upgrade_script": "1.1",
        # With the import closures it scans again when test_quality_paths.py,
        # which computes the same ones, runs in another part (below).
        "test_ci_affected": "0.22",
    }.items()
}
# Every other baseline node: the same runs' average, with the database tests
# it only skips (about 5 ms each) counted in. It was 1/16 s before #3133 took
# the slow files out, and 1/32 s until #3334 measured 1/44 s: at 1/32 s the
# files of many quick cases (the browser page files, the Admin table and help
# guards) weighed up to twice their time. #3856 measured 1/46 s, #4209 1/43 s,
# #4411 1/47 s.
BASELINE_DEFAULT_SECONDS = Fraction(1, 47)

# Baseline tests that share one expensive setup per process (#2801). Each
# baseline part is its own pytest process, so a setup shared through
# functools.cache or a module-scoped fixture runs again in every part that
# holds one of its tests. baseline_partition keeps each group's collected
# tests in one part and counts the setup once. A group is (seconds of the
# shared setup, members); a member names a test module (every test in it)
# or a module and module-level test function (every parametrization).
# Parts hold whole files (#2789), so a function member brings its whole
# module along, and no test file may belong to two groups. A member that
# matches no collected test is ignored, and a group with none collected
# costs nothing; test_quality_ci checks that each member still names a real
# test, so a rename cannot silently drop it.
_BUILD = "tests/stewardship/test_build.py::"
BASELINE_AFFINITY = {
    # repository_modules/repository_units, one cached scan of the package:
    # the first of these in a part took 34.6 to 36.5 s in all four parts of
    # CI run 47634433843; #2794 cut the scan to about 6.3/9.1 of that. In
    # #3334's runs the file took 34 s more than its cases' weight.
    "test_build package scan": (
        34,
        (
            f"{_BUILD}test_namespace_imports_name_their_submodule",
            f"{_BUILD}test_image_lock_covers_every_import_of_the_shipped_package",
            f"{_BUILD}test_stewardship_never_reaches_a_package_the_image_lacks",
            f"{_BUILD}test_reach_check_refuses_injected_uses",
            f"{_BUILD}test_reach_check_accepts_what_stewardship_may_use",
        ),
    ),
    # The module-scoped package_sources fixture parses the package: 11.3 and
    # 11.8 s of setup in the two parts of that run that showed it; the file
    # took 25 s more than its cases' weight in #3334's runs, 23 s in #4411's.
    "task creator sources": (23, ("tests/stewardship/test_task_creators.py",)),
    # Not a group: test_quality_paths.py and test_ci_affected.py, which share
    # test_quality_paths.reachable(), the browser tests' import closure (a
    # median 32 s in #2739's runs). Kept together to pay it once, they had
    # grown to a unit of 910 s, more than any even share, so their part was
    # each run's slowest whatever the weights or the number of parts, and
    # took up to 1,805 s (#3856). Apart, they cost the scan once more.
}


def baseline_seconds(nodeid):
    """Estimate one baseline node's seconds for the part split."""
    path, case = nodeid.split("::", 1)[0], nodeid.rsplit("::", 1)[-1]
    return BASELINE_CASE_SECONDS.get(
        case, BASELINE_FILE_CASE_SECONDS.get(path, BASELINE_DEFAULT_SECONDS)
    )


def affinity_group(nodeid, affinity):
    """The name of the group in ``affinity`` holding a node, or None.

    ``affinity`` is BASELINE_AFFINITY or SNAPSHOT_AFFINITY. A group naming
    the node's module-level test function wins over one naming its module.
    """
    path, _, case = nodeid.partition("::")
    function = f"{path}::{case.split('[', 1)[0]}"
    for wanted in (function, path):
        for name, (_, members) in affinity.items():
            if wanted in members:
                return name
    return None


def baseline_partition(nodeids: list[str], index: int, count: int) -> list[str]:
    """Split the non-database baseline into ``count`` parts by test file.

    Each part is its own pytest process (#1205), and collection costs per
    file, so a part that holds whole files collects only those files
    (``split_baseline``, #2789). A file weighs its nodes' baseline seconds;
    the database hints above would misweight the database tests, which the
    baseline collects and only skips. Heaviest file first, each goes to the
    least-loaded part, ties dealt by the stable file-name digest, whatever
    order pytest collected them in. A file that outgrows an even share fills
    its part alone, as test_upgrade_script.py briefly did (#3139); only
    cheaper cases or splitting the file makes such a part shorter. A group
    that does so (below) can be taken apart instead (#3856).

    Each BASELINE_AFFINITY group's files travel as one unit (#2801), named
    by its first file and weighed as the shared setup once plus its files'
    seconds; the part that unit lands in receives all of them. A group
    within one file stays in one part anyway, so for it this only counts
    its setup in the estimate; a group spanning files also keeps them
    together.
    """
    if len(nodeids) != len(set(nodeids)):
        raise ValueError("Invalid or duplicate CI test partition")
    files = node_files(nodeids)
    seconds = {path: sum(map(baseline_seconds, nodes)) for path, nodes in files.items()}
    groups = {}
    for node in nodeids:
        if (name := affinity_group(node, BASELINE_AFFINITY)) is not None:
            groups.setdefault(name, set()).add(node.split("::", 1)[0])
    # Each unit is one file, or a group's files under its first file's name.
    units = {path: [path] for path in files}
    grouped = set()
    for name, paths in groups.items():
        if grouped & paths:
            raise ValueError("BASELINE_AFFINITY groups share a test file")
        grouped |= paths
        unit = min(paths)
        for path in paths - {unit}:
            units[unit] += units.pop(path)
        seconds[unit] = sum(seconds[path] for path in units[unit])
        seconds[unit] += BASELINE_AFFINITY[name][0]
    # The units are already grouped (and the database modules SNAPSHOT_AFFINITY
    # names are only skipped here), so the split groups nothing more.
    share = partition(
        list(units), index, count, cost=seconds.get, first_share=1, affinity={}
    )
    return sorted(
        node for unit in share for path in units[unit] for node in files[path]
    )


def split_baseline(nodeids, count):
    """Precompute every baseline part from one collection of the suite (#2789).

    Return the document a baseline part reads (``quality_pytest``): the
    whole suite's summary, and each part's files and the summary of the
    tests they must collect. A part then collects only its own files rather
    than the whole suite, and still proves it ran exactly its share. Every
    part must hold at least one file.
    """
    universe = sorted(nodeids)
    parts = []
    for index in range(1, count + 1):
        share = baseline_partition(universe, index, count)
        if not share:
            raise ValueError("A baseline part would have no tests")
        parts.append({"files": sorted(node_files(share)), **node_summary(share)})
    return {"parts": count, "universe": node_summary(universe), "split": parts}


def node_summary(nodeids):
    """A set of node IDs' count and ``nodes_digest``, as receipts record it."""
    return {"count": len(nodeids), "sha256": nodes_digest(nodeids)}


def nodes_digest(nodeids) -> str:
    """Digest a set of node IDs, independently of their order.

    Baseline evidence records these digests rather than the IDs themselves:
    a few parametrized node IDs carry megabytes of test payload, and the
    whole baseline's IDs come to about 18 MB.
    """
    digest = hashlib.sha256()
    for node in sorted(nodeids):
        body = node.encode("utf-8", "surrogatepass")
        digest.update(len(body).to_bytes(8, "big") + body)
    return digest.hexdigest()


def tree_digest(root: Path) -> str:
    """Bind evidence to source, tests, dependency locks and validation settings."""
    paths = {root / "pyproject.toml", root / "coverage-stewardship.toml"}
    for directory, pattern in (
        ("src", "*.py"),
        ("src", "*.sql"),
        ("src", "*.html"),
        ("src", "*.css"),
        ("src", "*.js"),
        ("src", "*.svg"),
        ("src", "*.png"),
        ("src", "*.ico"),
        ("src", "*.txt"),
        # The help topics (#2606), which the image ships.
        ("src", "*.md"),
        ("tests", "*.py"),
        ("tests", "*.json"),
        ("tests", "*.yaml"),
        ("tests", "*.toml"),
        ("requirements", "*.txt"),
        (".github/workflows", "*.yml"),
        ("deploy", "*"),
        ("scripts", "*.py"),
        ("tools", "*.py"),
        ("docs", "*.md"),
        ("docs", "*.yaml"),
    ):
        paths.update(
            path
            for path in (root / directory).rglob(pattern)
            if not path.is_dir() and "__pycache__" not in path.parts
        )
    paths.update(root.glob("requirements*.txt"))
    paths.update(
        root / name
        for name in (
            ".dockerignore",
            ".pymarkdown.json",
            "install.py",
            "README.md",
            "CLAUDE.md",
        )
        if (root / name).exists()
    )
    digest = hashlib.sha256()
    for path in sorted(paths):
        if path.is_symlink() or path.resolve() != path or not path.is_file():
            raise ValueError("CI evidence requires real repository inputs")
        name = path.relative_to(root).as_posix().encode()
        body = path.read_bytes()
        digest.update(len(name).to_bytes(8, "big") + name)
        digest.update(len(body).to_bytes(8, "big") + body)
    return digest.hexdigest()
