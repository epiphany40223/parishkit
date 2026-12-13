-- Frozen forward migration file 0232 (the repository-wide file sequence):
-- go-live deletes every record a review, follow-up or ParishSoft update
-- could make from a Testing answer (#3151 slice 2; data spec "Retention
-- and deletion"). This file is installed by its Django migration in the
-- campaigns app and must never change once released;
-- tests/stewardship/test_schema_migration_files.py pins its digest and
-- checks that its copies of the replaced functions equal the fresh-install
-- baseline's (schema/cleanup.sql and schema/production.sql). Reversing
-- needs its own forward migration.
--
-- Until now the go-live cleanup deleted Testing submissions with the
-- census changes (proposals) and Ministry requests made from them, and
-- every review path refused a Testing answer, so nothing else could hang
-- off one. Review actions are to work on Testing answers (#3151 slice 3);
-- this file comes first, so nothing they make can outlive go-live. It
-- adds eighteen cleanup categories:
--
-- - from a Testing proposal: its review and resolution history, an added
--   Member's ParishSoft link and a refresh's checks;
-- - parish-added census changes and their later steps, a Testing one
--   being one whose Family has no live submission (its guard admits a
--   live one only beside a live submission);
-- - from a Testing Ministry request: its follow-up history, roster
--   entries and a refresh's checks;
-- - from a Testing submission: its pledge reviews with their refresh
--   checks, its pledge open checks, its Limitations reviews and its
--   Additional information item with that item's follow-up history;
-- - ParishSoft update plans made in Testing mode (never confirmed), with
--   their entities and fields;
-- - the campaign's review wizard runs: only a Testing draft is cleaned up,
--   and a draft has no live answer to start one on.
--
-- It replaces stewardship_cleanup_relation_v1 (the categories' tables),
-- stewardship_cleanup_inventory_v1 (the exact Testing selection, which the
-- manifest guard compares with the Python catalog both ways and the
-- completion guard requires to be empty) and
-- stewardship_cleanup_batch_targets_v1 (a submission, proposal, Ministry
-- request, pledge review, census addition, Additional information item,
-- plan or plan entity waits for the records made from it, and a Ministry
-- request for the one added in its place), and widens the category check.
-- Each of the sixteen append-only guards involved keeps refusing every
-- UPDATE; its DELETE moves to a retention trigger that admits only the
-- cleanup worker's checkpoint effect on the exact planned record. Every new
-- category gets the cleanup protect trigger the others have. No live,
-- operational or other-campaign row is selected, and no row is written.
-- The DO block at the end refuses to commit unless all of it is installed
-- as declared.
SET LOCAL check_function_bodies = false;
SET LOCAL search_path = public;

-- The replaced functions' grants and settings before the replacement,
-- compared in the DO block. A transaction-local setting holds them, not a
-- temporary table: the migration login has no TEMP privilege.
SELECT set_config('stewardship.migration_0232_acl', (
    SELECT count(*)||':'||coalesce(string_agg(p.proname||'='||coalesce(p.proacl::text,'default')
            ||'/'||coalesce((SELECT array_agg(c ORDER BY c) FROM unnest(p.proconfig) c)::text,'')
            ||'/'||p.proowner::regrole::text||'/'||p.prosecdef::text,';'
        ORDER BY p.proname),'')
    FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
    WHERE n.nspname='public' AND p.proname IN ('stewardship_cleanup_relation_v1',
        'stewardship_cleanup_inventory_v1','stewardship_cleanup_batch_targets_v1')), true);

-- The cleanup categories: today's, in their order (the two retired names
-- kept for the history of earlier go-lives), then the new ones.
ALTER TABLE public.stewardship_production_target DROP CONSTRAINT production_target_category;
ALTER TABLE public.stewardship_production_target ADD CONSTRAINT production_target_category CHECK (category::text = ANY (ARRAY[
        ('baselines'::varchar)::text,('session_data'::varchar)::text,('family_sessions'::varchar)::text,
        ('ministry_requests'::varchar)::text,('occurrences'::varchar)::text,('occurrence_events'::varchar)::text,
        ('outbox_events'::varchar)::text,('outbox_messages'::varchar)::text,('outbox_renders'::varchar)::text,
        ('proposals'::varchar)::text,('rehearsal_credentials'::varchar)::text,('rehearsal_macs'::varchar)::text,
        ('schedule_fulfillments'::varchar)::text,('source_pins'::varchar)::text,('submission_receipts'::varchar)::text,
        ('submissions'::varchar)::text,('prior_inventory_targets'::varchar)::text,('daily_digest_recipients'::varchar)::text,
        ('daily_digest_ready'::varchar)::text,('daily_digest_snapshots'::varchar)::text,('daily_digest_fact_pins'::varchar)::text,
        ('recovery_replacements'::varchar)::text,('weekly_digest_recipients'::varchar)::text,('weekly_digest_snapshots'::varchar)::text,
        ('engagement'::varchar)::text,('report_email_recipients'::varchar)::text,('report_email_snapshots'::varchar)::text,
        ('report_email_fact_pins'::varchar)::text,('proposal_reviews'::varchar)::text,('proposal_resolutions'::varchar)::text,
        ('added_member_links'::varchar)::text,('refresh_checks'::varchar)::text,('census_additions'::varchar)::text,
        ('census_addition_resolutions'::varchar)::text,('ministry_revisions'::varchar)::text,('ministry_roster_entries'::varchar)::text,
        ('pledge_reviews'::varchar)::text,('pledge_refresh_checks'::varchar)::text,('pledge_open_checks'::varchar)::text,
        ('limitation_reviews'::varchar)::text,('information_items'::varchar)::text,('information_revisions'::varchar)::text,
        ('publication_plans'::varchar)::text,('publication_entities'::varchar)::text,('publication_fields'::varchar)::text,
        ('review_runs'::varchar)::text
    ]));

-- The three cleanup functions that name categories, exactly as the
-- fresh-install files cleanup.sql and production.sql define them at this
-- release (a test keeps the latest migration's copy equal to the baseline).
-- CREATE OR REPLACE keeps their owner and grants; none is SECURITY
-- DEFINER, so no ALTER follows.
CREATE OR REPLACE FUNCTION public.stewardship_cleanup_relation_v1(target_category text)
RETURNS text LANGUAGE sql IMMUTABLE SET search_path TO pg_catalog, public, pg_temp AS $$
    SELECT CASE target_category
        WHEN 'baselines' THEN 'stewardship_family_form_baseline'
        WHEN 'family_sessions' THEN 'stewardship_family_session'
        WHEN 'ministry_requests' THEN 'stewardship_ministry_request'
        WHEN 'occurrences' THEN 'stewardship_schedule_occurrence'
        WHEN 'occurrence_events' THEN 'stewardship_occurrence_transition'
        WHEN 'outbox_events' THEN 'stewardship_outbox_event'
        WHEN 'outbox_messages' THEN 'stewardship_outbox_message'
        WHEN 'outbox_renders' THEN 'stewardship_outbox_render'
        WHEN 'proposals' THEN 'stewardship_proposed_change'
        WHEN 'schedule_fulfillments' THEN 'stewardship_schedule_fulfillment'
        WHEN 'source_pins' THEN 'stewardship_source_pin'
        WHEN 'submission_receipts' THEN 'stewardship_submission_receipt'
        WHEN 'submissions' THEN 'stewardship_submission'
        WHEN 'prior_inventory_targets' THEN 'stewardship_production_target'
        WHEN 'daily_digest_recipients' THEN 'stewardship_daily_digest_recipient'
        WHEN 'daily_digest_ready' THEN 'stewardship_daily_digest_ready'
        WHEN 'daily_digest_snapshots' THEN 'stewardship_daily_digest_snapshot'
        WHEN 'daily_digest_fact_pins' THEN 'stewardship_fact_pin'
        WHEN 'recovery_replacements' THEN 'stewardship_recovery_replacement'
        WHEN 'weekly_digest_recipients' THEN 'stewardship_weekly_digest_recipient'
        WHEN 'weekly_digest_snapshots' THEN 'stewardship_weekly_digest_snapshot'
        WHEN 'engagement' THEN 'stewardship_family_engagement'
        WHEN 'report_email_recipients' THEN 'stewardship_report_email_recipient'
        WHEN 'report_email_snapshots' THEN 'stewardship_report_email_snapshot'
        WHEN 'report_email_fact_pins' THEN 'stewardship_fact_pin'
        WHEN 'proposal_reviews' THEN 'stewardship_proposal_review'
        WHEN 'proposal_resolutions' THEN 'stewardship_proposal_resolution'
        WHEN 'added_member_links' THEN 'stewardship_added_member_link'
        WHEN 'refresh_checks' THEN 'stewardship_refresh_check'
        WHEN 'census_additions' THEN 'stewardship_census_addition'
        WHEN 'census_addition_resolutions' THEN 'stewardship_census_addition_resolution'
        WHEN 'ministry_revisions' THEN 'stewardship_ministry_revision'
        WHEN 'ministry_roster_entries' THEN 'stewardship_ministry_roster_entry'
        WHEN 'pledge_reviews' THEN 'stewardship_pledge_review'
        WHEN 'pledge_refresh_checks' THEN 'stewardship_pledge_refresh_check'
        WHEN 'pledge_open_checks' THEN 'stewardship_pledge_open_check'
        WHEN 'limitation_reviews' THEN 'stewardship_limitation_review'
        WHEN 'information_items' THEN 'stewardship_additional_information'
        WHEN 'information_revisions' THEN 'stewardship_information_revision'
        WHEN 'publication_plans' THEN 'stewardship_publication_plan'
        WHEN 'publication_entities' THEN 'stewardship_publication_entity'
        WHEN 'publication_fields' THEN 'stewardship_publication_field'
        WHEN 'review_runs' THEN 'stewardship_review_run'
        ELSE NULL END
$$;

CREATE OR REPLACE FUNCTION public.stewardship_cleanup_inventory_v1(campaign_uuid uuid)
RETURNS TABLE(category text, target_id uuid)
LANGUAGE sql STABLE AS $$
    WITH epochs AS NOT MATERIALIZED (
        SELECT id FROM public.stewardship_rehearsal_epoch WHERE campaign_id=campaign_uuid
    ), responses AS NOT MATERIALIZED (
        SELECT id FROM public.stewardship_submission
        WHERE campaign_id=campaign_uuid AND mode='test'
          AND rehearsal_epoch_id IN (SELECT id FROM epochs)
    ), baselines AS NOT MATERIALIZED (
        SELECT b.id FROM public.stewardship_family_form_baseline b
        JOIN public.stewardship_family_campaign f ON f.id=b.family_id
        WHERE f.campaign_id=campaign_uuid AND b.mode='test'
          AND b.rehearsal_epoch_id IN (SELECT id FROM epochs)
    ), sessions AS NOT MATERIALIZED (
        SELECT s.id,s.session_id FROM public.stewardship_family_session s
        JOIN public.stewardship_family_campaign f ON f.id=s.family_id
        WHERE f.campaign_id=campaign_uuid AND s.mode='testing'
          AND s.rehearsal_epoch_id IN (SELECT id FROM epochs)
    ), messages AS NOT MATERIALIZED (
        SELECT id FROM public.stewardship_outbox_message
        WHERE campaign_id=campaign_uuid AND mode='testing' AND routing='testing_override'
    ), occurrences AS NOT MATERIALIZED (
        SELECT o.id FROM public.stewardship_schedule_occurrence o
        JOIN public.stewardship_schedule_definition d ON d.id=o.definition_id
        WHERE d.campaign_id=campaign_uuid AND o.mode='testing' AND o.routing='testing_override'
    ), digest_snapshots AS NOT MATERIALIZED (
        SELECT s.id FROM public.stewardship_daily_digest_snapshot s
        JOIN public.stewardship_daily_digest_preparation p ON p.id=s.preparation_id
        WHERE s.campaign_id=campaign_uuid AND p.mode='testing'
          AND p.rehearsal_epoch_id IN (SELECT id FROM epochs)
    ), digest_ready AS NOT MATERIALIZED (
        SELECT id FROM public.stewardship_daily_digest_ready
        WHERE snapshot_id IN (SELECT id FROM digest_snapshots)
    ), weekly_snapshots AS NOT MATERIALIZED (
        SELECT s.id FROM public.stewardship_weekly_digest_snapshot s
        JOIN public.stewardship_weekly_digest_preparation p ON p.id=s.preparation_id
        WHERE s.campaign_id=campaign_uuid AND p.mode='testing'
          AND p.rehearsal_epoch_id IN (SELECT id FROM epochs)
    ), report_preparations AS NOT MATERIALIZED (
        -- Report emails (#1786): the rehearsal's sends. Their preparations
        -- are retained history, as the digests' are.
        SELECT id FROM public.stewardship_report_email_preparation
        WHERE campaign_id=campaign_uuid AND mode='testing'
          AND rehearsal_epoch_id IN (SELECT id FROM epochs)
    ), report_snapshots AS NOT MATERIALIZED (
        SELECT id FROM public.stewardship_report_email_snapshot
        WHERE preparation_id IN (SELECT id FROM report_preparations)
    ), proposals AS NOT MATERIALIZED (
        SELECT id FROM public.stewardship_proposed_change
        WHERE submission_id IN (SELECT id FROM responses)
    ), ministry AS NOT MATERIALIZED (
        SELECT id FROM public.stewardship_ministry_request
        WHERE submission_id IN (SELECT id FROM responses)
    ), pledges AS NOT MATERIALIZED (
        SELECT id FROM public.stewardship_pledge_review
        WHERE submission_id IN (SELECT id FROM responses)
    ), items AS NOT MATERIALIZED (
        SELECT id FROM public.stewardship_additional_information
        WHERE submission_id IN (SELECT id FROM responses)
    ), additions AS NOT MATERIALIZED (
        -- A parish-added census change (#3151) names its Family, not an
        -- answer: a Testing one while the Family has no live submission,
        -- since its guard admits a live one only beside a live submission.
        SELECT a.id FROM public.stewardship_census_addition a
        JOIN public.stewardship_family_campaign f ON f.id=a.family_id
        WHERE f.campaign_id=campaign_uuid AND NOT EXISTS (
            SELECT 1 FROM public.stewardship_submission s
            WHERE s.family_id=a.family_id AND s.mode='live')
    ), plans AS NOT MATERIALIZED (
        -- A ParishSoft update plan made in Testing mode, never confirmed.
        SELECT id FROM public.stewardship_publication_plan
        WHERE campaign_id=campaign_uuid AND testing
    ), entities AS NOT MATERIALIZED (
        SELECT id FROM public.stewardship_publication_entity
        WHERE plan_id IN (SELECT id FROM plans)
    )
    SELECT 'baselines',id FROM baselines
    UNION ALL SELECT 'family_sessions',id FROM sessions
    UNION ALL SELECT 'session_data',id FROM sessions WHERE session_id IS NOT NULL
    UNION ALL SELECT 'submissions',id FROM responses
    UNION ALL SELECT 'proposals',id FROM proposals
    UNION ALL SELECT 'ministry_requests',id FROM ministry
    UNION ALL SELECT 'submission_receipts',id FROM public.stewardship_submission_receipt
        WHERE submission_id IN (SELECT id FROM responses)
    UNION ALL SELECT 'source_pins',id FROM public.stewardship_source_pin
        WHERE (parent_kind='submission' AND parent_id IN (SELECT id FROM responses))
           OR (parent_kind='form_baseline' AND parent_id IN (SELECT id FROM baselines))
           OR (parent_kind='digest' AND parent_id IN (SELECT id FROM digest_snapshots))
           OR (parent_kind='digest' AND parent_id IN (SELECT id FROM report_preparations))
    UNION ALL SELECT 'daily_digest_snapshots',id FROM digest_snapshots
    UNION ALL SELECT 'daily_digest_ready',id FROM digest_ready
    UNION ALL SELECT 'daily_digest_recipients',id FROM public.stewardship_daily_digest_recipient
        WHERE ready_id IN (SELECT id FROM digest_ready)
    UNION ALL SELECT 'daily_digest_fact_pins',id FROM public.stewardship_fact_pin
        WHERE parent_kind='digest' AND parent_id IN (SELECT id FROM digest_snapshots)
    UNION ALL SELECT 'weekly_digest_snapshots',id FROM weekly_snapshots
    UNION ALL SELECT 'weekly_digest_recipients',id FROM public.stewardship_weekly_digest_recipient
        WHERE snapshot_id IN (SELECT id FROM weekly_snapshots)
    UNION ALL SELECT 'report_email_snapshots',id FROM report_snapshots
    UNION ALL SELECT 'report_email_recipients',id FROM public.stewardship_report_email_recipient
        WHERE snapshot_id IN (SELECT id FROM report_snapshots)
    UNION ALL SELECT 'report_email_fact_pins',id FROM public.stewardship_fact_pin
        WHERE parent_kind='digest' AND parent_id IN (SELECT id FROM report_preparations)
    UNION ALL SELECT 'occurrences',id FROM occurrences
    UNION ALL SELECT 'recovery_replacements',id FROM public.stewardship_recovery_replacement
        WHERE previous_id IN (SELECT id FROM occurrences)
          AND replacement_id IN (SELECT id FROM occurrences)
    UNION ALL SELECT 'occurrence_events',id FROM public.stewardship_occurrence_transition
        WHERE occurrence_id IN (SELECT id FROM occurrences)
    UNION ALL SELECT 'schedule_fulfillments',f.id FROM public.stewardship_schedule_fulfillment f
        JOIN public.stewardship_schedule_definition d ON d.id=f.definition_id
        WHERE d.campaign_id=campaign_uuid AND f.mode='testing'
          AND f.occurrence_id IN (SELECT id FROM occurrences)
    UNION ALL SELECT 'outbox_messages',id FROM messages
    UNION ALL SELECT 'outbox_renders',id FROM public.stewardship_outbox_render
        WHERE message_id IN (SELECT id FROM messages)
    UNION ALL SELECT 'outbox_events',id FROM public.stewardship_outbox_event
        WHERE message_id IN (SELECT id FROM messages)
    UNION ALL SELECT 'prior_inventory_targets',i.id FROM public.stewardship_production_target i
        JOIN public.stewardship_production_request r ON r.id=i.request_id
        WHERE r.campaign_id=campaign_uuid AND r.state='cancelled'
    -- Testing Family engagement (#477; the table arrives in campaigns 0002,
    -- after this file, which function-body deferral allows at installation).
    UNION ALL SELECT 'engagement',e.id FROM public.stewardship_family_engagement e
        JOIN public.stewardship_family_campaign f ON f.id=e.family_id
        WHERE f.campaign_id=campaign_uuid AND e.mode='test'
          AND e.rehearsal_epoch_id IN (SELECT id FROM epochs)
    -- What a review, follow-up or ParishSoft update could make from a
    -- Testing answer (#3151; these tables arrive after this file too).
    UNION ALL SELECT 'proposal_reviews',id FROM public.stewardship_proposal_review
        WHERE proposal_id IN (SELECT id FROM proposals)
    UNION ALL SELECT 'proposal_resolutions',id FROM public.stewardship_proposal_resolution
        WHERE proposal_id IN (SELECT id FROM proposals)
    UNION ALL SELECT 'added_member_links',id FROM public.stewardship_added_member_link
        WHERE proposal_id IN (SELECT id FROM proposals)
    UNION ALL SELECT 'refresh_checks',id FROM public.stewardship_refresh_check
        WHERE proposal_id IN (SELECT id FROM proposals)
           OR request_id IN (SELECT id FROM ministry)
    UNION ALL SELECT 'census_additions',id FROM additions
    UNION ALL SELECT 'census_addition_resolutions',id FROM public.stewardship_census_addition_resolution
        WHERE addition_id IN (SELECT id FROM additions)
    UNION ALL SELECT 'ministry_revisions',id FROM public.stewardship_ministry_revision
        WHERE request_id IN (SELECT id FROM ministry)
    UNION ALL SELECT 'ministry_roster_entries',id FROM public.stewardship_ministry_roster_entry
        WHERE request_id IN (SELECT id FROM ministry)
    UNION ALL SELECT 'pledge_reviews',id FROM pledges
    UNION ALL SELECT 'pledge_refresh_checks',id FROM public.stewardship_pledge_refresh_check
        WHERE review_id IN (SELECT id FROM pledges)
    UNION ALL SELECT 'pledge_open_checks',id FROM public.stewardship_pledge_open_check
        WHERE submission_id IN (SELECT id FROM responses)
    UNION ALL SELECT 'limitation_reviews',id FROM public.stewardship_limitation_review
        WHERE submission_id IN (SELECT id FROM responses)
    UNION ALL SELECT 'information_items',id FROM items
    UNION ALL SELECT 'information_revisions',id FROM public.stewardship_information_revision
        WHERE item_id IN (SELECT id FROM items)
    UNION ALL SELECT 'publication_plans',id FROM plans
    UNION ALL SELECT 'publication_entities',id FROM entities
    UNION ALL SELECT 'publication_fields',id FROM public.stewardship_publication_field
        WHERE entity_id IN (SELECT id FROM entities)
    -- A review wizard run: only a Testing draft is cleaned up, and a draft
    -- has no live answer to start one on.
    UNION ALL SELECT 'review_runs',id FROM public.stewardship_review_run
        WHERE campaign_id=campaign_uuid
$$;

CREATE OR REPLACE FUNCTION public.stewardship_cleanup_batch_targets_v1(request_uuid uuid, maximum_rows integer)
RETURNS TABLE(category text, target_id uuid)
LANGUAGE plpgsql STABLE SET search_path TO pg_catalog, public, pg_temp AS $$
DECLARE
    candidate record;
    companion uuid;
    companion_category text;
    eligible boolean;
    used integer := 0;
    unit_size integer;
BEGIN
    IF maximum_rows NOT BETWEEN 1 AND 1000 THEN
        RAISE EXCEPTION 'Cleanup requires a bounded batch' USING ERRCODE='23514';
    END IF;
    -- The indexed durable cursor caps inspected candidates BEFORE evaluating
    -- dependencies. Scan-only checkpoints advance over blocked prefixes; the
    -- next sweep revisits parents whose children were deleted in earlier units.
    FOR candidate IN SELECT i.category,i.target_id
        FROM public.stewardship_cleanup_scan_window_v1(request_uuid,maximum_rows) i
        WHERE CASE i.category
            WHEN 'session_data' THEN false
            WHEN 'baselines' THEN NOT EXISTS (
                SELECT 1 FROM public.stewardship_submission WHERE baseline_id=i.target_id)
            WHEN 'family_sessions' THEN NOT EXISTS (
                SELECT 1 FROM public.stewardship_family_form_baseline WHERE family_session_id=i.target_id)
            WHEN 'source_pins' THEN NOT EXISTS (
                SELECT 1 FROM public.stewardship_source_pin WHERE id=i.target_id
                  AND (parent_kind='form_baseline' OR (parent_kind='digest'
                    AND EXISTS(SELECT 1 FROM public.stewardship_daily_digest_snapshot WHERE id=parent_id))))
            WHEN 'daily_digest_ready' THEN NOT EXISTS (
                SELECT 1 FROM public.stewardship_daily_digest_recipient WHERE ready_id=i.target_id)
            WHEN 'weekly_digest_snapshots' THEN NOT EXISTS (
                SELECT 1 FROM public.stewardship_weekly_digest_recipient WHERE snapshot_id=i.target_id)
            WHEN 'daily_digest_fact_pins' THEN NOT EXISTS (
                SELECT 1 FROM public.stewardship_fact_pin p
                JOIN public.stewardship_daily_digest_ready r ON r.snapshot_id=p.parent_id
                WHERE p.id=i.target_id)
            WHEN 'daily_digest_snapshots' THEN NOT EXISTS (
                SELECT 1 FROM public.stewardship_daily_digest_ready WHERE snapshot_id=i.target_id)
                AND NOT EXISTS (SELECT 1 FROM public.stewardship_fact_pin
                    WHERE parent_kind='digest' AND parent_id=i.target_id)
            -- A report email's snapshot (#1786) goes after its recipients.
            WHEN 'report_email_snapshots' THEN NOT EXISTS (
                SELECT 1 FROM public.stewardship_report_email_recipient WHERE snapshot_id=i.target_id)
            -- A proposal and a Ministry request go after every review,
            -- follow-up and ParishSoft plan record made from them (#3151).
            WHEN 'proposals' THEN NOT EXISTS (
                SELECT 1 FROM public.stewardship_proposed_change WHERE superseded_by_id=i.target_id)
                AND NOT EXISTS (SELECT 1 FROM public.stewardship_proposal_review WHERE proposal_id=i.target_id)
                AND NOT EXISTS (SELECT 1 FROM public.stewardship_proposal_resolution WHERE proposal_id=i.target_id)
                AND NOT EXISTS (SELECT 1 FROM public.stewardship_added_member_link WHERE proposal_id=i.target_id)
                AND NOT EXISTS (SELECT 1 FROM public.stewardship_refresh_check WHERE proposal_id=i.target_id)
                AND NOT EXISTS (SELECT 1 FROM public.stewardship_census_addition WHERE in_place_of_id=i.target_id)
                AND NOT EXISTS (SELECT 1 FROM public.stewardship_publication_field WHERE proposal_id=i.target_id)
            WHEN 'ministry_requests' THEN NOT EXISTS (
                SELECT 1 FROM public.stewardship_ministry_request WHERE superseded_by_id=i.target_id)
                AND NOT EXISTS (SELECT 1 FROM public.stewardship_ministry_request WHERE added_in_place_of_id=i.target_id)
                AND NOT EXISTS (SELECT 1 FROM public.stewardship_ministry_revision WHERE request_id=i.target_id)
                AND NOT EXISTS (SELECT 1 FROM public.stewardship_ministry_roster_entry WHERE request_id=i.target_id)
                AND NOT EXISTS (SELECT 1 FROM public.stewardship_refresh_check WHERE request_id=i.target_id)
            WHEN 'pledge_reviews' THEN NOT EXISTS (
                SELECT 1 FROM public.stewardship_pledge_refresh_check WHERE review_id=i.target_id)
            WHEN 'census_additions' THEN NOT EXISTS (
                SELECT 1 FROM public.stewardship_census_addition_resolution WHERE addition_id=i.target_id)
            WHEN 'information_items' THEN NOT EXISTS (
                SELECT 1 FROM public.stewardship_information_revision WHERE item_id=i.target_id)
                AND NOT EXISTS (SELECT 1 FROM public.stewardship_additional_information WHERE replacement_id=i.target_id)
            WHEN 'publication_entities' THEN NOT EXISTS (
                SELECT 1 FROM public.stewardship_publication_field WHERE entity_id=i.target_id)
                AND NOT EXISTS (SELECT 1 FROM public.stewardship_publication_outcome WHERE entity_id=i.target_id)
            WHEN 'publication_plans' THEN NOT EXISTS (
                SELECT 1 FROM public.stewardship_publication_entity WHERE plan_id=i.target_id)
                AND NOT EXISTS (SELECT 1 FROM public.stewardship_publication_confirmation WHERE plan_id=i.target_id)
            WHEN 'outbox_renders' THEN NOT EXISTS (
                SELECT 1 FROM public.stewardship_outbox_message WHERE render_id=i.target_id)
                AND NOT EXISTS (SELECT 1 FROM public.stewardship_outbox_event WHERE render_id=i.target_id)
            WHEN 'outbox_messages' THEN NOT EXISTS (
                SELECT 1 FROM public.stewardship_outbox_event WHERE message_id=i.target_id)
                AND NOT EXISTS (SELECT 1 FROM public.stewardship_submission_receipt WHERE outbox_id=i.target_id)
                AND NOT EXISTS (SELECT 1 FROM public.stewardship_daily_digest_recipient WHERE outbox_id=i.target_id)
                AND NOT EXISTS (SELECT 1 FROM public.stewardship_weekly_digest_recipient WHERE outbox_id=i.target_id)
                AND NOT EXISTS (SELECT 1 FROM public.stewardship_report_email_recipient WHERE outbox_id=i.target_id)
                AND NOT EXISTS (SELECT 1 FROM public.stewardship_outbox_render r
                    JOIN public.stewardship_outbox_message m ON m.id=r.message_id
                    WHERE m.id=i.target_id AND r.id<>m.render_id)
            WHEN 'submissions' THEN NOT EXISTS (
                SELECT 1 FROM public.stewardship_proposed_change WHERE submission_id=i.target_id)
                AND NOT EXISTS (SELECT 1 FROM public.stewardship_ministry_request WHERE submission_id=i.target_id)
                AND NOT EXISTS (SELECT 1 FROM public.stewardship_submission_receipt WHERE submission_id=i.target_id)
                AND NOT EXISTS (SELECT 1 FROM public.stewardship_outbox_message WHERE semantic_key=i.target_id AND purpose='receipt')
                AND NOT EXISTS (SELECT 1 FROM public.stewardship_source_pin WHERE parent_kind='submission' AND parent_id=i.target_id)
                AND NOT EXISTS (SELECT 1 FROM public.stewardship_submission WHERE prior_submission_id=i.target_id)
                AND NOT EXISTS (SELECT 1 FROM public.stewardship_family_form_baseline WHERE prior_submission_id=i.target_id)
                AND NOT EXISTS (SELECT 1 FROM public.stewardship_additional_information WHERE submission_id=i.target_id)
                AND NOT EXISTS (SELECT 1 FROM public.stewardship_pledge_review WHERE submission_id=i.target_id)
                AND NOT EXISTS (SELECT 1 FROM public.stewardship_pledge_open_check WHERE submission_id=i.target_id)
                AND NOT EXISTS (SELECT 1 FROM public.stewardship_limitation_review WHERE submission_id=i.target_id)
            WHEN 'occurrences' THEN NOT EXISTS (
                SELECT 1 FROM public.stewardship_occurrence_transition WHERE occurrence_id=i.target_id)
                AND NOT EXISTS (SELECT 1 FROM public.stewardship_recovery_replacement
                    WHERE previous_id=i.target_id OR replacement_id=i.target_id)
                AND NOT EXISTS (SELECT 1 FROM public.stewardship_schedule_fulfillment WHERE occurrence_id=i.target_id)
                AND NOT EXISTS (SELECT 1 FROM public.stewardship_schedule_occurrence WHERE replacement_id=i.target_id)
                AND NOT EXISTS (SELECT 1 FROM public.stewardship_restore_delivery_hold WHERE recovery_occurrence_id=i.target_id)
                AND NOT EXISTS (SELECT 1 FROM public.stewardship_restore_hold_resolution WHERE recovery_occurrence_id=i.target_id)
                AND NOT EXISTS (SELECT 1 FROM public.stewardship_postclose_resolution WHERE occurrence_id=i.target_id)
                AND NOT EXISTS (SELECT 1 FROM public.stewardship_schedule_occurrence o
                    JOIN public.stewardship_outbox_message m ON m.id=o.outbox_id WHERE o.id=i.target_id)
            ELSE true END
        ORDER BY i.cursor_position
    LOOP
        EXIT WHEN used=maximum_rows;
        companion := NULL;
        companion_category := NULL;
        unit_size := 1;
        eligible := true;
        CASE candidate.category
        WHEN 'baselines' THEN
            SELECT id INTO companion FROM public.stewardship_source_pin
                WHERE parent_kind='form_baseline' AND parent_id=candidate.target_id;
            IF companion IS NOT NULL THEN
                companion_category := 'source_pins';
                unit_size := 2;
                eligible := EXISTS (SELECT 1 FROM public.stewardship_production_target i
                    WHERE i.request_id=request_uuid AND i.category=companion_category AND i.target_id=companion);
            END IF;
        WHEN 'family_sessions' THEN
            IF EXISTS (SELECT 1 FROM public.stewardship_production_target i
                WHERE i.request_id=request_uuid AND i.category='session_data' AND i.target_id=candidate.target_id) THEN
                companion := candidate.target_id;
                companion_category := 'session_data';
                unit_size := 2;
            END IF;
        WHEN 'daily_digest_snapshots' THEN
            -- A snapshot and its source pin form one indivisible private unit.
            -- Removing the snapshot alone would orphan the inventory selector.
            SELECT id INTO companion FROM public.stewardship_source_pin
                WHERE parent_kind='digest' AND parent_id=candidate.target_id;
            IF companion IS NOT NULL THEN
                companion_category := 'source_pins';
                unit_size := 2;
                eligible := EXISTS (SELECT 1 FROM public.stewardship_production_target i
                    WHERE i.request_id=request_uuid AND i.category=companion_category AND i.target_id=companion);
            END IF;
        WHEN 'outbox_messages' THEN
            SELECT render_id INTO companion FROM public.stewardship_outbox_message WHERE id=candidate.target_id;
            companion_category := 'outbox_renders';
            unit_size := 2;
            eligible := EXISTS (SELECT 1 FROM public.stewardship_production_target i
                    WHERE i.request_id=request_uuid AND i.category='outbox_renders' AND i.target_id=companion);
        ELSE NULL;
        END CASE;
        IF NOT eligible OR used+unit_size>maximum_rows THEN CONTINUE; END IF;
        IF companion IS NOT NULL THEN
            category := companion_category;
            target_id := companion;
            RETURN NEXT;
        END IF;
        category := candidate.category;
        target_id := candidate.target_id;
        RETURN NEXT;
        used := used+unit_size;
    END LOOP;
END $$;

-- Deleting a review or plan record is retention work, never an ordinary
-- privilege: only the go-live cleanup's checkpoint effect deletes one, and
-- only a record its batch planned from the Testing inventory. Its argument
-- is the record's cleanup category; the second is the refusal its own
-- guard has always given, so nothing else reads differently. SECURITY
-- DEFINER as the cleanup protect guard is, because the effect predicate is
-- private to the schema owner.
CREATE FUNCTION public.stewardship_review_record_retention_v1() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path TO pg_catalog, public, pg_temp AS $$
BEGIN
    IF public.stewardship_cleanup_effect_v1(TG_ARGV[0],OLD.id) THEN
        RETURN OLD;
    END IF;
    RAISE EXCEPTION '%', TG_ARGV[1] USING ERRCODE='23514';
END $$;
REVOKE ALL ON FUNCTION public.stewardship_review_record_retention_v1() FROM PUBLIC;

-- Each append-only guard keeps INSERT and UPDATE (it refuses every UPDATE
-- first, as before); its DELETE moves to the retention trigger. Additional
-- information's guard already admits a Testing answer's retention owner,
-- and a review wizard run has no delete guard. Every trigger is dropped
-- first if present. The file itself runs once: the plain CREATE FUNCTION
-- above refuses a second run unless that function is dropped first.
DROP TRIGGER IF EXISTS stewardship_proposal_review_guard ON public.stewardship_proposal_review;
CREATE TRIGGER stewardship_proposal_review_guard BEFORE INSERT OR UPDATE ON public.stewardship_proposal_review
    FOR EACH ROW EXECUTE FUNCTION public.stewardship_proposal_review_guard_v1();
DROP TRIGGER IF EXISTS stewardship_proposal_review_retention ON public.stewardship_proposal_review;
CREATE TRIGGER stewardship_proposal_review_retention BEFORE DELETE ON public.stewardship_proposal_review
    FOR EACH ROW EXECUTE FUNCTION public.stewardship_review_record_retention_v1('proposal_reviews','Census change reviews are immutable');
DROP TRIGGER IF EXISTS stewardship_proposal_resolution_guard ON public.stewardship_proposal_resolution;
CREATE TRIGGER stewardship_proposal_resolution_guard BEFORE INSERT OR UPDATE ON public.stewardship_proposal_resolution
    FOR EACH ROW EXECUTE FUNCTION public.stewardship_proposal_resolution_guard_v1();
DROP TRIGGER IF EXISTS stewardship_proposal_resolution_retention ON public.stewardship_proposal_resolution;
CREATE TRIGGER stewardship_proposal_resolution_retention BEFORE DELETE ON public.stewardship_proposal_resolution
    FOR EACH ROW EXECUTE FUNCTION public.stewardship_review_record_retention_v1('proposal_resolutions','Census change resolutions are immutable');
DROP TRIGGER IF EXISTS stewardship_added_member_link_guard ON public.stewardship_added_member_link;
CREATE TRIGGER stewardship_added_member_link_guard BEFORE INSERT OR UPDATE ON public.stewardship_added_member_link
    FOR EACH ROW EXECUTE FUNCTION public.stewardship_added_member_link_guard_v1();
DROP TRIGGER IF EXISTS stewardship_added_member_link_retention ON public.stewardship_added_member_link;
CREATE TRIGGER stewardship_added_member_link_retention BEFORE DELETE ON public.stewardship_added_member_link
    FOR EACH ROW EXECUTE FUNCTION public.stewardship_review_record_retention_v1('added_member_links','Added Member links are immutable');
DROP TRIGGER IF EXISTS stewardship_refresh_check_guard ON public.stewardship_refresh_check;
CREATE TRIGGER stewardship_refresh_check_guard BEFORE INSERT OR UPDATE ON public.stewardship_refresh_check
    FOR EACH ROW EXECUTE FUNCTION public.stewardship_refresh_check_guard_v1();
DROP TRIGGER IF EXISTS stewardship_refresh_check_retention ON public.stewardship_refresh_check;
CREATE TRIGGER stewardship_refresh_check_retention BEFORE DELETE ON public.stewardship_refresh_check
    FOR EACH ROW EXECUTE FUNCTION public.stewardship_review_record_retention_v1('refresh_checks','Refresh checks are immutable');
DROP TRIGGER IF EXISTS stewardship_census_addition_guard ON public.stewardship_census_addition;
CREATE TRIGGER stewardship_census_addition_guard BEFORE INSERT OR UPDATE ON public.stewardship_census_addition
    FOR EACH ROW EXECUTE FUNCTION public.stewardship_census_addition_guard_v1();
DROP TRIGGER IF EXISTS stewardship_census_addition_retention ON public.stewardship_census_addition;
CREATE TRIGGER stewardship_census_addition_retention BEFORE DELETE ON public.stewardship_census_addition
    FOR EACH ROW EXECUTE FUNCTION public.stewardship_review_record_retention_v1('census_additions','Census additions are immutable');
DROP TRIGGER IF EXISTS stewardship_census_addition_resolution_guard ON public.stewardship_census_addition_resolution;
CREATE TRIGGER stewardship_census_addition_resolution_guard BEFORE INSERT OR UPDATE ON public.stewardship_census_addition_resolution
    FOR EACH ROW EXECUTE FUNCTION public.stewardship_census_addition_resolution_guard_v1();
DROP TRIGGER IF EXISTS stewardship_census_addition_resolution_retention ON public.stewardship_census_addition_resolution;
CREATE TRIGGER stewardship_census_addition_resolution_retention BEFORE DELETE ON public.stewardship_census_addition_resolution
    FOR EACH ROW EXECUTE FUNCTION public.stewardship_review_record_retention_v1('census_addition_resolutions','Census addition resolutions are immutable');
DROP TRIGGER IF EXISTS stewardship_ministry_revision_guard ON public.stewardship_ministry_revision;
CREATE TRIGGER stewardship_ministry_revision_guard BEFORE INSERT OR UPDATE ON public.stewardship_ministry_revision
    FOR EACH ROW EXECUTE FUNCTION public.stewardship_ministry_revision_guard_v1();
DROP TRIGGER IF EXISTS stewardship_ministry_revision_retention ON public.stewardship_ministry_revision;
CREATE TRIGGER stewardship_ministry_revision_retention BEFORE DELETE ON public.stewardship_ministry_revision
    FOR EACH ROW EXECUTE FUNCTION public.stewardship_review_record_retention_v1('ministry_revisions','Ministry follow-up history is immutable');
DROP TRIGGER IF EXISTS stewardship_ministry_roster_entry_guard ON public.stewardship_ministry_roster_entry;
CREATE TRIGGER stewardship_ministry_roster_entry_guard BEFORE INSERT OR UPDATE ON public.stewardship_ministry_roster_entry
    FOR EACH ROW EXECUTE FUNCTION public.stewardship_ministry_roster_entry_guard_v1();
DROP TRIGGER IF EXISTS stewardship_ministry_roster_entry_retention ON public.stewardship_ministry_roster_entry;
CREATE TRIGGER stewardship_ministry_roster_entry_retention BEFORE DELETE ON public.stewardship_ministry_roster_entry
    FOR EACH ROW EXECUTE FUNCTION public.stewardship_review_record_retention_v1('ministry_roster_entries','Roster entry history is immutable');
DROP TRIGGER IF EXISTS stewardship_pledge_review_guard ON public.stewardship_pledge_review;
CREATE TRIGGER stewardship_pledge_review_guard BEFORE INSERT OR UPDATE ON public.stewardship_pledge_review
    FOR EACH ROW EXECUTE FUNCTION public.stewardship_pledge_review_guard_v1();
DROP TRIGGER IF EXISTS stewardship_pledge_review_retention ON public.stewardship_pledge_review;
CREATE TRIGGER stewardship_pledge_review_retention BEFORE DELETE ON public.stewardship_pledge_review
    FOR EACH ROW EXECUTE FUNCTION public.stewardship_review_record_retention_v1('pledge_reviews','Pledge reviews are immutable');
DROP TRIGGER IF EXISTS stewardship_pledge_refresh_check_guard ON public.stewardship_pledge_refresh_check;
CREATE TRIGGER stewardship_pledge_refresh_check_guard BEFORE INSERT OR UPDATE ON public.stewardship_pledge_refresh_check
    FOR EACH ROW EXECUTE FUNCTION public.stewardship_pledge_refresh_check_guard_v1();
DROP TRIGGER IF EXISTS stewardship_pledge_refresh_check_retention ON public.stewardship_pledge_refresh_check;
CREATE TRIGGER stewardship_pledge_refresh_check_retention BEFORE DELETE ON public.stewardship_pledge_refresh_check
    FOR EACH ROW EXECUTE FUNCTION public.stewardship_review_record_retention_v1('pledge_refresh_checks','Pledge refresh checks are immutable');
DROP TRIGGER IF EXISTS stewardship_pledge_open_check_guard ON public.stewardship_pledge_open_check;
CREATE TRIGGER stewardship_pledge_open_check_guard BEFORE INSERT OR UPDATE ON public.stewardship_pledge_open_check
    FOR EACH ROW EXECUTE FUNCTION public.stewardship_pledge_open_check_guard_v1();
DROP TRIGGER IF EXISTS stewardship_pledge_open_check_retention ON public.stewardship_pledge_open_check;
CREATE TRIGGER stewardship_pledge_open_check_retention BEFORE DELETE ON public.stewardship_pledge_open_check
    FOR EACH ROW EXECUTE FUNCTION public.stewardship_review_record_retention_v1('pledge_open_checks','Pledge open checks are immutable');
DROP TRIGGER IF EXISTS stewardship_limitation_review_guard ON public.stewardship_limitation_review;
CREATE TRIGGER stewardship_limitation_review_guard BEFORE INSERT OR UPDATE ON public.stewardship_limitation_review
    FOR EACH ROW EXECUTE FUNCTION public.stewardship_limitation_review_guard_v1();
DROP TRIGGER IF EXISTS stewardship_limitation_review_retention ON public.stewardship_limitation_review;
CREATE TRIGGER stewardship_limitation_review_retention BEFORE DELETE ON public.stewardship_limitation_review
    FOR EACH ROW EXECUTE FUNCTION public.stewardship_review_record_retention_v1('limitation_reviews','Limitation reviews are immutable');
DROP TRIGGER IF EXISTS stewardship_information_revision_guard ON public.stewardship_information_revision;
CREATE TRIGGER stewardship_information_revision_guard BEFORE INSERT OR UPDATE ON public.stewardship_information_revision
    FOR EACH ROW EXECUTE FUNCTION public.stewardship_information_revision_guard_v1();
DROP TRIGGER IF EXISTS stewardship_information_revision_retention ON public.stewardship_information_revision;
CREATE TRIGGER stewardship_information_revision_retention BEFORE DELETE ON public.stewardship_information_revision
    FOR EACH ROW EXECUTE FUNCTION public.stewardship_review_record_retention_v1('information_revisions','Staff follow-up history is immutable');
DROP TRIGGER IF EXISTS stewardship_publication_plan_guard ON public.stewardship_publication_plan;
CREATE TRIGGER stewardship_publication_plan_guard BEFORE INSERT OR UPDATE ON public.stewardship_publication_plan
    FOR EACH ROW EXECUTE FUNCTION public.stewardship_publication_plan_guard_v1();
DROP TRIGGER IF EXISTS stewardship_publication_plan_retention ON public.stewardship_publication_plan;
CREATE TRIGGER stewardship_publication_plan_retention BEFORE DELETE ON public.stewardship_publication_plan
    FOR EACH ROW EXECUTE FUNCTION public.stewardship_review_record_retention_v1('publication_plans','Publication plans are immutable');
DROP TRIGGER IF EXISTS stewardship_publication_entity_guard ON public.stewardship_publication_entity;
CREATE TRIGGER stewardship_publication_entity_guard BEFORE INSERT OR UPDATE ON public.stewardship_publication_entity
    FOR EACH ROW EXECUTE FUNCTION public.stewardship_publication_entity_guard_v1();
DROP TRIGGER IF EXISTS stewardship_publication_entity_retention ON public.stewardship_publication_entity;
CREATE TRIGGER stewardship_publication_entity_retention BEFORE DELETE ON public.stewardship_publication_entity
    FOR EACH ROW EXECUTE FUNCTION public.stewardship_review_record_retention_v1('publication_entities','Publication plan entities are immutable');
DROP TRIGGER IF EXISTS stewardship_publication_field_guard ON public.stewardship_publication_field;
CREATE TRIGGER stewardship_publication_field_guard BEFORE INSERT OR UPDATE ON public.stewardship_publication_field
    FOR EACH ROW EXECUTE FUNCTION public.stewardship_publication_field_guard_v1();
DROP TRIGGER IF EXISTS stewardship_publication_field_retention ON public.stewardship_publication_field;
CREATE TRIGGER stewardship_publication_field_retention BEFORE DELETE ON public.stewardship_publication_field
    FOR EACH ROW EXECUTE FUNCTION public.stewardship_review_record_retention_v1('publication_fields','Publication plan fields are immutable');

-- An inventoried record is deleted only by its cleanup worker, as every
-- other category's is.
DROP TRIGGER IF EXISTS production_cleanup_protect ON public.stewardship_proposal_review;
CREATE TRIGGER production_cleanup_protect BEFORE DELETE ON public.stewardship_proposal_review
    FOR EACH ROW EXECUTE FUNCTION public.stewardship_cleanup_protect_v1('proposal_reviews');
DROP TRIGGER IF EXISTS production_cleanup_protect ON public.stewardship_proposal_resolution;
CREATE TRIGGER production_cleanup_protect BEFORE DELETE ON public.stewardship_proposal_resolution
    FOR EACH ROW EXECUTE FUNCTION public.stewardship_cleanup_protect_v1('proposal_resolutions');
DROP TRIGGER IF EXISTS production_cleanup_protect ON public.stewardship_added_member_link;
CREATE TRIGGER production_cleanup_protect BEFORE DELETE ON public.stewardship_added_member_link
    FOR EACH ROW EXECUTE FUNCTION public.stewardship_cleanup_protect_v1('added_member_links');
DROP TRIGGER IF EXISTS production_cleanup_protect ON public.stewardship_refresh_check;
CREATE TRIGGER production_cleanup_protect BEFORE DELETE ON public.stewardship_refresh_check
    FOR EACH ROW EXECUTE FUNCTION public.stewardship_cleanup_protect_v1('refresh_checks');
DROP TRIGGER IF EXISTS production_cleanup_protect ON public.stewardship_census_addition;
CREATE TRIGGER production_cleanup_protect BEFORE DELETE ON public.stewardship_census_addition
    FOR EACH ROW EXECUTE FUNCTION public.stewardship_cleanup_protect_v1('census_additions');
DROP TRIGGER IF EXISTS production_cleanup_protect ON public.stewardship_census_addition_resolution;
CREATE TRIGGER production_cleanup_protect BEFORE DELETE ON public.stewardship_census_addition_resolution
    FOR EACH ROW EXECUTE FUNCTION public.stewardship_cleanup_protect_v1('census_addition_resolutions');
DROP TRIGGER IF EXISTS production_cleanup_protect ON public.stewardship_ministry_revision;
CREATE TRIGGER production_cleanup_protect BEFORE DELETE ON public.stewardship_ministry_revision
    FOR EACH ROW EXECUTE FUNCTION public.stewardship_cleanup_protect_v1('ministry_revisions');
DROP TRIGGER IF EXISTS production_cleanup_protect ON public.stewardship_ministry_roster_entry;
CREATE TRIGGER production_cleanup_protect BEFORE DELETE ON public.stewardship_ministry_roster_entry
    FOR EACH ROW EXECUTE FUNCTION public.stewardship_cleanup_protect_v1('ministry_roster_entries');
DROP TRIGGER IF EXISTS production_cleanup_protect ON public.stewardship_pledge_review;
CREATE TRIGGER production_cleanup_protect BEFORE DELETE ON public.stewardship_pledge_review
    FOR EACH ROW EXECUTE FUNCTION public.stewardship_cleanup_protect_v1('pledge_reviews');
DROP TRIGGER IF EXISTS production_cleanup_protect ON public.stewardship_pledge_refresh_check;
CREATE TRIGGER production_cleanup_protect BEFORE DELETE ON public.stewardship_pledge_refresh_check
    FOR EACH ROW EXECUTE FUNCTION public.stewardship_cleanup_protect_v1('pledge_refresh_checks');
DROP TRIGGER IF EXISTS production_cleanup_protect ON public.stewardship_pledge_open_check;
CREATE TRIGGER production_cleanup_protect BEFORE DELETE ON public.stewardship_pledge_open_check
    FOR EACH ROW EXECUTE FUNCTION public.stewardship_cleanup_protect_v1('pledge_open_checks');
DROP TRIGGER IF EXISTS production_cleanup_protect ON public.stewardship_limitation_review;
CREATE TRIGGER production_cleanup_protect BEFORE DELETE ON public.stewardship_limitation_review
    FOR EACH ROW EXECUTE FUNCTION public.stewardship_cleanup_protect_v1('limitation_reviews');
DROP TRIGGER IF EXISTS production_cleanup_protect ON public.stewardship_additional_information;
CREATE TRIGGER production_cleanup_protect BEFORE DELETE ON public.stewardship_additional_information
    FOR EACH ROW EXECUTE FUNCTION public.stewardship_cleanup_protect_v1('information_items');
DROP TRIGGER IF EXISTS production_cleanup_protect ON public.stewardship_information_revision;
CREATE TRIGGER production_cleanup_protect BEFORE DELETE ON public.stewardship_information_revision
    FOR EACH ROW EXECUTE FUNCTION public.stewardship_cleanup_protect_v1('information_revisions');
DROP TRIGGER IF EXISTS production_cleanup_protect ON public.stewardship_publication_plan;
CREATE TRIGGER production_cleanup_protect BEFORE DELETE ON public.stewardship_publication_plan
    FOR EACH ROW EXECUTE FUNCTION public.stewardship_cleanup_protect_v1('publication_plans');
DROP TRIGGER IF EXISTS production_cleanup_protect ON public.stewardship_publication_entity;
CREATE TRIGGER production_cleanup_protect BEFORE DELETE ON public.stewardship_publication_entity
    FOR EACH ROW EXECUTE FUNCTION public.stewardship_cleanup_protect_v1('publication_entities');
DROP TRIGGER IF EXISTS production_cleanup_protect ON public.stewardship_publication_field;
CREATE TRIGGER production_cleanup_protect BEFORE DELETE ON public.stewardship_publication_field
    FOR EACH ROW EXECUTE FUNCTION public.stewardship_cleanup_protect_v1('publication_fields');
DROP TRIGGER IF EXISTS production_cleanup_protect ON public.stewardship_review_run;
CREATE TRIGGER production_cleanup_protect BEFORE DELETE ON public.stewardship_review_run
    FOR EACH ROW EXECUTE FUNCTION public.stewardship_cleanup_protect_v1('review_runs');

-- Refuse to commit unless everything above is installed as declared.
DO $check$
BEGIN
    -- Every new category names its table, is in the category check and in
    -- the inventory, and the inventory still has today's categories.
    IF (SELECT count(*) FROM (VALUES
            ('proposal_reviews','stewardship_proposal_review'),
            ('proposal_resolutions','stewardship_proposal_resolution'),
            ('added_member_links','stewardship_added_member_link'),
            ('refresh_checks','stewardship_refresh_check'),
            ('census_additions','stewardship_census_addition'),
            ('census_addition_resolutions','stewardship_census_addition_resolution'),
            ('ministry_revisions','stewardship_ministry_revision'),
            ('ministry_roster_entries','stewardship_ministry_roster_entry'),
            ('pledge_reviews','stewardship_pledge_review'),
            ('pledge_refresh_checks','stewardship_pledge_refresh_check'),
            ('pledge_open_checks','stewardship_pledge_open_check'),
            ('limitation_reviews','stewardship_limitation_review'),
            ('information_items','stewardship_additional_information'),
            ('information_revisions','stewardship_information_revision'),
            ('publication_plans','stewardship_publication_plan'),
            ('publication_entities','stewardship_publication_entity'),
            ('publication_fields','stewardship_publication_field'),
            ('review_runs','stewardship_review_run')
        ) expected(category, relation_name)
        WHERE public.stewardship_cleanup_relation_v1(expected.category)=expected.relation_name
          AND strpos(pg_get_functiondef('public.stewardship_cleanup_inventory_v1(uuid)'::regprocedure),
              ''''||expected.category||'''')>0
          AND strpos(pg_get_constraintdef((SELECT oid FROM pg_constraint
              WHERE conname='production_target_category'
                AND conrelid='public.stewardship_production_target'::regclass)),
              ''''||expected.category||'''')>0)<>18
       OR public.stewardship_cleanup_relation_v1('report_email_fact_pins') IS DISTINCT FROM 'stewardship_fact_pin'
       OR strpos(pg_get_functiondef('public.stewardship_cleanup_inventory_v1(uuid)'::regprocedure),'''engagement''')=0
       OR strpos(pg_get_constraintdef((SELECT oid FROM pg_constraint
              WHERE conname='production_target_category'
                AND conrelid='public.stewardship_production_target'::regclass)),'''rehearsal_macs''')=0 THEN
        RAISE EXCEPTION 'Migration 0232: a cleanup category is not installed as declared';
    END IF;
    -- A parent is deleted only after the records made from it.
    IF strpos(pg_get_functiondef('public.stewardship_cleanup_batch_targets_v1(uuid,integer)'::regprocedure),
            'stewardship_proposal_review WHERE proposal_id=i.target_id')=0
       OR strpos(pg_get_functiondef('public.stewardship_cleanup_batch_targets_v1(uuid,integer)'::regprocedure),
            'stewardship_ministry_request WHERE added_in_place_of_id=i.target_id')=0
       OR strpos(pg_get_functiondef('public.stewardship_cleanup_batch_targets_v1(uuid,integer)'::regprocedure),
            'stewardship_limitation_review WHERE submission_id=i.target_id')=0
       OR strpos(pg_get_functiondef('public.stewardship_cleanup_batch_targets_v1(uuid,integer)'::regprocedure),
            'stewardship_publication_confirmation WHERE plan_id=i.target_id')=0 THEN
        RAISE EXCEPTION 'Migration 0232: the cleanup deletion order is not installed as declared';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
            WHERE n.nspname='public' AND p.proname='stewardship_review_record_retention_v1'
              AND p.prosecdef AND p.proconfig=ARRAY['search_path=pg_catalog, public, pg_temp']
              AND p.proacl IS NOT NULL
              AND strpos(p.prosrc,'stewardship_cleanup_effect_v1(TG_ARGV[0],OLD.id)')>0) THEN
        RAISE EXCEPTION 'Migration 0232: the review record retention guard is not installed as declared';
    END IF;
    -- Each guard admits INSERT and UPDATE only (tgtype 23: row, before,
    -- insert, update), and its retention trigger every DELETE (tgtype 11)
    -- with its category and refusal.
    IF (SELECT count(*) FROM (VALUES
            ('stewardship_proposal_review','stewardship_proposal_review_guard','proposal_reviews','Census change reviews are immutable'),
            ('stewardship_proposal_resolution','stewardship_proposal_resolution_guard','proposal_resolutions','Census change resolutions are immutable'),
            ('stewardship_added_member_link','stewardship_added_member_link_guard','added_member_links','Added Member links are immutable'),
            ('stewardship_refresh_check','stewardship_refresh_check_guard','refresh_checks','Refresh checks are immutable'),
            ('stewardship_census_addition','stewardship_census_addition_guard','census_additions','Census additions are immutable'),
            ('stewardship_census_addition_resolution','stewardship_census_addition_resolution_guard','census_addition_resolutions','Census addition resolutions are immutable'),
            ('stewardship_ministry_revision','stewardship_ministry_revision_guard','ministry_revisions','Ministry follow-up history is immutable'),
            ('stewardship_ministry_roster_entry','stewardship_ministry_roster_entry_guard','ministry_roster_entries','Roster entry history is immutable'),
            ('stewardship_pledge_review','stewardship_pledge_review_guard','pledge_reviews','Pledge reviews are immutable'),
            ('stewardship_pledge_refresh_check','stewardship_pledge_refresh_check_guard','pledge_refresh_checks','Pledge refresh checks are immutable'),
            ('stewardship_pledge_open_check','stewardship_pledge_open_check_guard','pledge_open_checks','Pledge open checks are immutable'),
            ('stewardship_limitation_review','stewardship_limitation_review_guard','limitation_reviews','Limitation reviews are immutable'),
            ('stewardship_information_revision','stewardship_information_revision_guard','information_revisions','Staff follow-up history is immutable'),
            ('stewardship_publication_plan','stewardship_publication_plan_guard','publication_plans','Publication plans are immutable'),
            ('stewardship_publication_entity','stewardship_publication_entity_guard','publication_entities','Publication plan entities are immutable'),
            ('stewardship_publication_field','stewardship_publication_field_guard','publication_fields','Publication plan fields are immutable')
        ) expected(relation_name, guard, category, refusal)
        WHERE EXISTS (SELECT 1 FROM pg_trigger t
                WHERE t.tgrelid=('public.'||expected.relation_name)::regclass
                  AND t.tgname=expected.guard AND t.tgtype=23 AND t.tgenabled='O')
          AND EXISTS (SELECT 1 FROM pg_trigger t JOIN pg_proc p ON p.oid=t.tgfoid
                WHERE t.tgrelid=('public.'||expected.relation_name)::regclass
                  AND t.tgname=expected.relation_name||'_retention' AND t.tgtype=11
                  AND t.tgenabled='O' AND p.proname='stewardship_review_record_retention_v1'
                  AND t.tgargs=convert_to(expected.category,'UTF8')||'\x00'::bytea
                      ||convert_to(expected.refusal,'UTF8')||'\x00'::bytea))<>16
    THEN
        RAISE EXCEPTION 'Migration 0232: a review record guard or retention trigger is not installed as declared';
    END IF;
    IF (SELECT count(*) FROM (VALUES
            ('proposal_reviews','stewardship_proposal_review'),
            ('proposal_resolutions','stewardship_proposal_resolution'),
            ('added_member_links','stewardship_added_member_link'),
            ('refresh_checks','stewardship_refresh_check'),
            ('census_additions','stewardship_census_addition'),
            ('census_addition_resolutions','stewardship_census_addition_resolution'),
            ('ministry_revisions','stewardship_ministry_revision'),
            ('ministry_roster_entries','stewardship_ministry_roster_entry'),
            ('pledge_reviews','stewardship_pledge_review'),
            ('pledge_refresh_checks','stewardship_pledge_refresh_check'),
            ('pledge_open_checks','stewardship_pledge_open_check'),
            ('limitation_reviews','stewardship_limitation_review'),
            ('information_items','stewardship_additional_information'),
            ('information_revisions','stewardship_information_revision'),
            ('publication_plans','stewardship_publication_plan'),
            ('publication_entities','stewardship_publication_entity'),
            ('publication_fields','stewardship_publication_field'),
            ('review_runs','stewardship_review_run')
        ) expected(category, relation_name)
        WHERE EXISTS (SELECT 1 FROM pg_trigger t JOIN pg_proc p ON p.oid=t.tgfoid
            WHERE t.tgrelid=('public.'||expected.relation_name)::regclass
              AND t.tgname='production_cleanup_protect' AND t.tgtype=11 AND t.tgenabled='O'
              AND p.proname='stewardship_cleanup_protect_v1'
              AND t.tgargs=convert_to(expected.category,'UTF8')||'\x00'::bytea))<>18 THEN
        RAISE EXCEPTION 'Migration 0232: a cleanup protect trigger is not installed as declared';
    END IF;
    IF current_setting('stewardship.migration_0232_acl') IS DISTINCT FROM (
        SELECT count(*)||':'||coalesce(string_agg(p.proname||'='||coalesce(p.proacl::text,'default')
                ||'/'||coalesce((SELECT array_agg(c ORDER BY c) FROM unnest(p.proconfig) c)::text,'')
                ||'/'||p.proowner::regrole::text||'/'||p.prosecdef::text,';'
            ORDER BY p.proname),'')
        FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
        WHERE n.nspname='public' AND p.proname IN ('stewardship_cleanup_relation_v1',
            'stewardship_cleanup_inventory_v1','stewardship_cleanup_batch_targets_v1')) THEN
        RAISE EXCEPTION 'Migration 0232: a replaced function''s owner, grants or settings changed';
    END IF;
END
$check$;
