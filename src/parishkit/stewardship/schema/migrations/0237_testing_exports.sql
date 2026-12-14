-- Frozen forward migration file 0237 (the repository-wide file sequence):
-- exports of Testing answers, and their deletion at go-live (#3151 slice 4;
-- reports spec "Testing answers in an export", data spec "Testing records
-- deleted at go-live"). This file is installed by its Django migration in
-- the campaigns app and must never change once released;
-- tests/stewardship/test_schema_migration_files.py pins its digest and
-- checks that its copies of the cleanup functions equal the fresh-install
-- baseline's (schema/cleanup.sql and schema/production.sql). Reversing
-- needs its own forward migration.
--
-- Until now only the Campaign Family directory could export a rehearsal,
-- its file outlived go-live until its download window ended, and the
-- Timeline's Testing capture was an Administrator's alone. A request and
-- its capture made from Testing answers carry one marker in their
-- parameters: mode 'testing' and the rehearsal (epoch, or the Timeline's
-- rehearsal_epoch_id). A Production request has no such keys (a Timeline's
-- says production) and takes the branches it took before.
--
-- It adds
--   stewardship_export_rehearsal_v1        the rehearsal a marker names;
--   stewardship_export_rehearsal_open_v1   whether that rehearsal is the
--       campaign's active one;
--   stewardship_export_record_purged_v1    whether an export record belongs
--       to a Testing export the go-live cleanup is deleting now;
--   stewardship_testing_export_purge_v1    deletes a Testing export's
--       attempts, receipts, download grants and capture with its request
--       (trigger export_testing_purge). One unit, not a cleanup category
--       each: a download grant or a discard can still be added after the
--       cleanup's inventory is sealed, and goes with its request too.
-- and replaces, each its latest copy whole,
--   stewardship_export_immutable_v1 (0109) and the five capture triggers
--       (information 0109, directory and financial 0228, timeline 0144,
--       participation 0224)   a delete is admitted for such a record only;
--   the information capture   a rehearsal's requests, derived from its
--       answers by the web, each checked to be that rehearsal's;
--   the financial capture   a rehearsal's pledges, through 0234's scoped
--       selection;
--   the timeline capture   Staff's Testing records as well;
--   the participation capture, the request guard (0144), the pin guard and
--       the publication guard (0084)   a rehearsal's Response dashboard
--       export keeps its days in its own capture and has no fact
--       generation;
--   stewardship_cleanup_relation_v1 and stewardship_cleanup_inventory_v1
--       (0236)   with the category report_exports.
-- The cleanup worker removes the files themselves before it deletes the
-- first request (campaigns/cleanup_tasks.py). The DO block at the end
-- refuses to commit unless all of it is installed as declared.
SET LOCAL check_function_bodies = false;
SET LOCAL search_path = public;

-- The replaced functions' grants and settings before the replacement,
-- compared in the DO block. A transaction-local setting holds them, not a
-- temporary table: the migration login has no TEMP privilege.
SELECT set_config('stewardship.migration_0237_acl', (
    SELECT count(*)||':'||coalesce(string_agg(p.proname||'='||coalesce(p.proacl::text,'default')
            ||'/'||coalesce((SELECT array_agg(c ORDER BY c) FROM unnest(p.proconfig) c)::text,'')
            ||'/'||p.proowner::regrole::text||'/'||p.prosecdef::text,';'
        ORDER BY p.proname),'')
    FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
    WHERE n.nspname='public' AND p.proname IN ('stewardship_cleanup_relation_v1',
        'stewardship_cleanup_inventory_v1',
        'stewardship_export_immutable_v1',
        'stewardship_information_export_capture_v2',
        'stewardship_directory_export_capture_v1',
        'stewardship_financial_export_capture_v1',
        'stewardship_timeline_export_capture_v1',
        'stewardship_participation_export_capture_v1',
        'stewardship_export_request_guard_v1',
        'stewardship_export_pin_guard_v1',
        'stewardship_export_publication_guard_v1')), true);

-- The cleanup categories: today's, in their order, then exports.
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
        ('review_runs'::varchar)::text,('report_email_tests'::varchar)::text,
        ('report_exports'::varchar)::text
    ]));

-- The two cleanup functions that name categories, exactly as the
-- fresh-install files cleanup.sql and production.sql define them at this
-- release. CREATE OR REPLACE keeps every replaced function's owner and
-- grants; none is SECURITY DEFINER, so no ALTER follows.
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
        WHEN 'report_email_tests' THEN 'stewardship_report_email_test'
        WHEN 'report_exports' THEN 'stewardship_export_request'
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
    -- A report email test made in Testing: the email it kept counted the
    -- rehearsal's answers (#3151 slice 4).
    UNION ALL SELECT 'report_email_tests',id FROM public.stewardship_report_email_test
        WHERE campaign_id=campaign_uuid AND mode='testing'
    -- An export made from Testing answers, by its marker. Its attempts,
    -- receipts and captures are deleted with it
    -- (stewardship_testing_export_purge_v1).
    UNION ALL SELECT 'report_exports',id FROM public.stewardship_export_request
        WHERE campaign_id=campaign_uuid AND parameters->>'mode'='testing'
$$;

-- The rehearsal whose answers an export's parameters say it holds, or NULL
-- for a Production one. The Timeline names it rehearsal_epoch_id (0063).
CREATE FUNCTION public.stewardship_export_rehearsal_v1(parameters jsonb) RETURNS uuid
LANGUAGE sql IMMUTABLE SET search_path TO pg_catalog, public, pg_temp AS $$
    SELECT CASE WHEN parameters->>'mode'='testing'
        THEN coalesce(parameters->>'epoch',parameters->>'rehearsal_epoch_id')::uuid END
$$;

-- Whether that rehearsal is the campaign's active one, whose answers count
-- now. Every new Testing capture requires it.
CREATE FUNCTION public.stewardship_export_rehearsal_open_v1(campaign_uuid uuid, parameters jsonb) RETURNS boolean
LANGUAGE sql STABLE SET search_path TO pg_catalog, public, pg_temp AS $$
    SELECT EXISTS(SELECT 1 FROM stewardship_rehearsal_epoch e
        WHERE e.id=stewardship_export_rehearsal_v1(parameters)
          AND e.campaign_id=campaign_uuid AND e.state='active')
$$;

-- Whether one export record belongs to a Testing export whose request the
-- cleanup's checkpoint is deleting now. PL/pgSQL, never inlined: the effect
-- predicate is private to the schema owner, and the triggers that call this
-- run for other logins' inserts too, which never reach it.
CREATE FUNCTION public.stewardship_export_record_purged_v1(relation text, old jsonb) RETURNS boolean
LANGUAGE plpgsql VOLATILE SET search_path TO pg_catalog, public, pg_temp AS $$
DECLARE identifier uuid:=(old->>'id')::uuid; request uuid;
BEGIN
    IF relation='stewardship_export_request' THEN
        RETURN stewardship_export_rehearsal_v1(old->'parameters') IS NOT NULL
            AND stewardship_cleanup_effect_v1('report_exports',identifier);
    ELSIF relation IN ('stewardship_information_export_snapshot','stewardship_directory_export_snapshot',
            'stewardship_financial_export_snapshot','stewardship_timeline_export_snapshot') THEN
        -- A capture can serve several requests; the last one takes it.
        RETURN stewardship_export_rehearsal_v1(old->'parameters') IS NOT NULL
            AND EXISTS(SELECT 1 FROM stewardship_export_request r
                WHERE (r.information_snapshot_id=identifier OR r.directory_snapshot_id=identifier
                    OR r.financial_snapshot_id=identifier OR r.timeline_snapshot_id=identifier)
                  AND stewardship_cleanup_effect_v1('report_exports',r.id));
    ELSIF relation='stewardship_export_cleanup' THEN
        SELECT a.request_id INTO request FROM stewardship_export_attempt a
            WHERE a.id=(old->>'attempt_id')::uuid;
    ELSIF relation='stewardship_export_download_grant' THEN
        SELECT p.request_id INTO request FROM stewardship_export_publication p
            WHERE p.id=(old->>'publication_id')::uuid;
    ELSIF relation='stewardship_export_download_use' THEN
        SELECT p.request_id INTO request FROM stewardship_export_download_grant g
            JOIN stewardship_export_publication p ON p.id=g.publication_id
            WHERE g.id=(old->>'grant_id')::uuid;
    ELSIF relation IN ('stewardship_export_attempt','stewardship_export_publication',
            'stewardship_export_cancellation','stewardship_export_discard',
            'stewardship_participation_export_snapshot') THEN
        request:=(old->>'request_id')::uuid;
    END IF;
    -- The request is still there (BEFORE DELETE), so it is checked whole.
    RETURN request IS NOT NULL AND EXISTS(SELECT 1 FROM stewardship_export_request r
        WHERE r.id=request AND stewardship_export_rehearsal_v1(r.parameters) IS NOT NULL
          AND stewardship_cleanup_effect_v1('report_exports',r.id));
END $$;

-- A Testing export's records and capture go with its request, children
-- first. Its task runs stay: the task history names no Family or answer.
-- The trigger's name sorts after export_immutable, which admits the delete.
CREATE FUNCTION public.stewardship_testing_export_purge_v1() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path TO pg_catalog, public, pg_temp AS $$
BEGIN
    DELETE FROM stewardship_export_download_use u USING stewardship_export_download_grant g,
        stewardship_export_publication p
        WHERE g.id=u.grant_id AND p.id=g.publication_id AND p.request_id=OLD.id;
    DELETE FROM stewardship_export_download_grant g USING stewardship_export_publication p
        WHERE p.id=g.publication_id AND p.request_id=OLD.id;
    DELETE FROM stewardship_export_publication WHERE request_id=OLD.id;
    DELETE FROM stewardship_export_cleanup c USING stewardship_export_attempt a
        WHERE a.id=c.attempt_id AND a.request_id=OLD.id;
    DELETE FROM stewardship_export_attempt WHERE request_id=OLD.id;
    DELETE FROM stewardship_export_cancellation WHERE request_id=OLD.id;
    DELETE FROM stewardship_export_discard WHERE request_id=OLD.id;
    DELETE FROM stewardship_participation_export_snapshot WHERE request_id=OLD.id;
    DELETE FROM stewardship_information_export_snapshot s WHERE s.id=OLD.information_snapshot_id
        AND NOT EXISTS(SELECT 1 FROM stewardship_export_request r
            WHERE r.information_snapshot_id=s.id AND r.id<>OLD.id);
    DELETE FROM stewardship_directory_export_snapshot s WHERE s.id=OLD.directory_snapshot_id
        AND NOT EXISTS(SELECT 1 FROM stewardship_export_request r
            WHERE r.directory_snapshot_id=s.id AND r.id<>OLD.id);
    DELETE FROM stewardship_financial_export_snapshot s WHERE s.id=OLD.financial_snapshot_id
        AND NOT EXISTS(SELECT 1 FROM stewardship_export_request r
            WHERE r.financial_snapshot_id=s.id AND r.id<>OLD.id);
    DELETE FROM stewardship_timeline_export_snapshot s WHERE s.id=OLD.timeline_snapshot_id
        AND NOT EXISTS(SELECT 1 FROM stewardship_export_request r
            WHERE r.timeline_snapshot_id=s.id AND r.id<>OLD.id);
    RETURN OLD;
END $$;
REVOKE ALL ON FUNCTION public.stewardship_testing_export_purge_v1() FROM PUBLIC;
DROP TRIGGER IF EXISTS export_testing_purge ON public.stewardship_export_request;
CREATE TRIGGER export_testing_purge BEFORE DELETE ON public.stewardship_export_request
    FOR EACH ROW EXECUTE FUNCTION public.stewardship_testing_export_purge_v1();
DROP TRIGGER IF EXISTS production_cleanup_protect ON public.stewardship_export_request;
CREATE TRIGGER production_cleanup_protect BEFORE DELETE ON public.stewardship_export_request
    FOR EACH ROW EXECUTE FUNCTION public.stewardship_cleanup_protect_v1('report_exports');

-- Export history's guard, the five captures', and the request, pin and
-- publication guards, as the header says.
CREATE OR REPLACE FUNCTION public.stewardship_export_immutable_v1() RETURNS trigger
LANGUAGE plpgsql SET search_path TO pg_catalog,public,pg_temp AS $$
BEGIN
    -- The one admitted change (#1398, migration 0109): once an ended
    -- export's saved data is discarded, its discard, run as the schema
    -- owner, clears the request's or the latest-data resolution's link to
    -- the fact generation it used, so fact compaction may remove it.
    IF TG_OP='UPDATE'
       AND TG_TABLE_NAME IN ('stewardship_export_request','stewardship_exact_export_resolution')
       AND to_jsonb(OLD)->>'fact_set_id' IS NOT NULL
       AND to_jsonb(NEW)->'fact_set_id'='null'::jsonb
       AND to_jsonb(NEW)-'fact_set_id'=to_jsonb(OLD)-'fact_set_id'
       AND pg_has_role(current_user,(SELECT relowner FROM pg_class WHERE oid=TG_RELID),'USAGE')
       AND EXISTS(SELECT 1 FROM stewardship_export_discard d
           WHERE (TG_TABLE_NAME='stewardship_export_request'
                  AND d.request_id=(to_jsonb(OLD)->>'id')::uuid)
              OR (TG_TABLE_NAME='stewardship_exact_export_resolution'
                  AND d.exact_request_id=(to_jsonb(OLD)->>'request_id')::uuid)) THEN
        RETURN NEW;
    END IF;
    -- A Testing export's records go with their request at go-live
    -- (stewardship_testing_export_purge_v1, 0237).
    IF TG_OP='DELETE' AND stewardship_export_record_purged_v1(TG_TABLE_NAME,to_jsonb(OLD)) THEN
        RETURN OLD;
    END IF;
    RAISE EXCEPTION 'Export history is immutable' USING ERRCODE = '23514';
END $$;

CREATE OR REPLACE FUNCTION public.stewardship_information_export_capture_v2() RETURNS trigger
LANGUAGE plpgsql SET search_path TO pg_catalog,public,pg_temp AS $$
BEGIN
    -- An ended export's discard (#1398, migration 0109), run as the schema
    -- owner, may clear the document; nothing else is ever changed.
    IF TG_OP='UPDATE' AND stewardship_export_capture_cleared_v1(
           TG_RELID,to_jsonb(OLD),to_jsonb(NEW)) THEN
        RETURN NEW;
    END IF;
    -- A Testing export's capture goes with its request at go-live
    -- (stewardship_testing_export_purge_v1, 0237); nothing else deletes one.
    IF TG_OP='DELETE' AND stewardship_export_record_purged_v1(TG_TABLE_NAME,to_jsonb(OLD)) THEN
        RETURN OLD;
    END IF;
    IF TG_OP<>'INSERT' THEN
        RAISE EXCEPTION 'Information export snapshots are immutable' USING ERRCODE='23514';
    END IF;
    PERFORM stewardship_export_campaign_lock_v1(NEW.campaign_id,false);
    IF NOT stewardship_export_authorized_v1(NEW.actor_id)
       OR NOT stewardship_export_admitted_v1(NEW.campaign_id,true)
       OR current_user='pk_stewardship_worker'
       OR NOT EXISTS(SELECT 1 FROM stewardship_system_configuration
           WHERE active_configuration_id=NEW.configuration_id)
    THEN RAISE EXCEPTION 'Information export capture is unavailable' USING ERRCODE='23514'; END IF;
    NEW.created_at:=statement_timestamp();
    -- A Testing rehearsal's requests (0237, #3151) are read from its
    -- answers in Python (reports/information_testing.py), so the web
    -- supplies that document; every row must be one of that rehearsal's.
    IF NEW.parameters OPERATOR(pg_catalog.?) 'mode' THEN
        IF NOT stewardship_export_rehearsal_open_v1(NEW.campaign_id,NEW.parameters)
           OR NOT NEW.parameters OPERATOR(pg_catalog.?&) ARRAY['filters','history']
           OR NEW.parameters-ARRAY['filters','history','mode','epoch']<>'{}'::jsonb
           OR jsonb_typeof(NEW.document) IS DISTINCT FROM 'object'
           OR (SELECT array_agg(k ORDER BY k) FROM jsonb_object_keys(NEW.document) k)
               IS DISTINCT FROM ARRAY['metadata','rows','total']
           OR jsonb_typeof(NEW.document->'rows') IS DISTINCT FROM 'array'
           OR jsonb_typeof(NEW.document->'total') IS DISTINCT FROM 'number'
           OR NOT EXISTS(SELECT 1 FROM stewardship_source_current sc
               WHERE sc.singleton AND sc.snapshot_id::text=NEW.document->'metadata'->>'source_id')
        THEN RAISE EXCEPTION 'Invalid Testing information export' USING ERRCODE='23514'; END IF;
        IF jsonb_array_length(NEW.document->'rows')<>(NEW.document->>'total')::integer
           OR EXISTS(SELECT 1 FROM jsonb_array_elements(NEW.document->'rows') r
               WHERE NOT EXISTS(SELECT 1 FROM stewardship_submission s
                   WHERE s.campaign_id=NEW.campaign_id AND s.mode='test'
                     AND s.rehearsal_epoch_id=stewardship_export_rehearsal_v1(NEW.parameters)
                     AND (s.id::text=r->>'id' OR EXISTS(SELECT 1
                         FROM stewardship_additional_information i
                         WHERE i.submission_id=s.id AND i.id::text=r->>'id'))))
        THEN RAISE EXCEPTION 'Invalid Testing information export' USING ERRCODE='23514'; END IF;
        NEW.source_id:=(NEW.document->'metadata'->>'source_id')::uuid;
        NEW.row_count:=(NEW.document->>'total')::integer;
        RETURN NEW;
    END IF;
    -- Filters with a zone are browser-local days (#558); without one they are
    -- the campaign-zone days of a release from before 0064 (a rollback).
    NEW.document:=CASE WHEN NEW.parameters->'filters' OPERATOR(pg_catalog.?) 'zone'
        THEN stewardship_information_report_v2(NEW.campaign_id,NEW.parameters)
        ELSE stewardship_information_report_v1(NEW.campaign_id,NEW.parameters) END;
    IF NEW.document IS NULL THEN
        RAISE EXCEPTION 'Information export inputs are unavailable' USING ERRCODE='23514';
    END IF;
    NEW.source_id:=(NEW.document->'metadata'->>'source_id')::uuid;
    NEW.row_count:=(NEW.document->>'total')::integer;
    RETURN NEW;
END $$;

CREATE OR REPLACE FUNCTION public.stewardship_directory_export_capture_v1() RETURNS trigger
LANGUAGE plpgsql SET search_path TO pg_catalog,public,pg_temp AS $$
DECLARE postal boolean; phones boolean;
BEGIN
    -- An ended export's discard (#1398, migration 0109), run as the schema
    -- owner, may clear the document; nothing else is ever changed.
    IF TG_OP='UPDATE' AND stewardship_export_capture_cleared_v1(
           TG_RELID,to_jsonb(OLD),to_jsonb(NEW)) THEN
        RETURN NEW;
    END IF;
    -- A Testing export's capture goes with its request at go-live
    -- (stewardship_testing_export_purge_v1, 0237); nothing else deletes one.
    IF TG_OP='DELETE' AND stewardship_export_record_purged_v1(TG_TABLE_NAME,to_jsonb(OLD)) THEN
        RETURN OLD;
    END IF;
    IF TG_OP<>'INSERT' THEN
        RAISE EXCEPTION 'Directory export snapshots are immutable' USING ERRCODE='23514';
    END IF;
    PERFORM stewardship_export_campaign_lock_v1(NEW.campaign_id,false);
    -- Both files hold each Family's code: Administrators and Staff with the
    -- Family pledges designation only (#3018, migration 0228). The role
    -- check stays, as earlier migrations' checks read it.
    IF NOT stewardship_export_authorized_v1(NEW.actor_id)
       OR NOT stewardship_pledges_authorized_v1(NEW.actor_id)
       OR NOT stewardship_export_admitted_v1(NEW.campaign_id,true)
       OR current_user='pk_stewardship_worker'
       OR NOT EXISTS(SELECT 1 FROM stewardship_system_configuration
           WHERE active_configuration_id=NEW.configuration_id)
    THEN RAISE EXCEPTION 'Directory export capture is unavailable' USING ERRCODE='23514'; END IF;
    NEW.created_at:=statement_timestamp();
    NEW.document:=stewardship_directory_report_v2(NEW.campaign_id,NEW.parameters);
    IF NEW.document IS NULL THEN
        RAISE EXCEPTION 'Directory export inputs are unavailable' USING ERRCODE='23514';
    END IF;
    NEW.source_id:=(NEW.document->'metadata'->>'source_id')::uuid;
    NEW.row_count:=(NEW.document->>'total')::integer;
    -- Keep only the private contact columns the requested file renders
    -- (#388 L6; reports.directory_documents): the postal mail merge uses the
    -- address, and the code list uses phones only for reach 'neither' and the
    -- envelope number (#933). The keys stay, emptied, so the document keeps
    -- its shape; heads (names and head emails) are in both.
    postal:=coalesce((NEW.parameters->>'postal')::boolean,false);
    phones:=NOT postal AND NEW.parameters->'filters'->>'reach' IS NOT DISTINCT FROM 'neither';
    NEW.document:=jsonb_set(NEW.document,'{rows}',coalesce((SELECT jsonb_agg(
        e.r||CASE WHEN postal THEN jsonb_build_object('envelope',NULL) ELSE '{}'::jsonb END
           ||CASE WHEN postal THEN '{}'::jsonb ELSE jsonb_build_object('address','{}'::jsonb) END
           ||CASE WHEN phones THEN '{}'::jsonb ELSE jsonb_build_object('phones','[]'::jsonb) END
        ORDER BY e.ordinal)
        FROM jsonb_array_elements(NEW.document->'rows') WITH ORDINALITY e(r,ordinal)),
        '[]'::jsonb));
    RETURN NEW;
END $$;

CREATE OR REPLACE FUNCTION public.stewardship_financial_export_capture_v1() RETURNS trigger
LANGUAGE plpgsql SET search_path TO pg_catalog,public,pg_temp AS $$
BEGIN
    -- An ended export's discard (#1398, migration 0109), run as the schema
    -- owner, may clear the document; nothing else is ever changed.
    IF TG_OP='UPDATE' AND stewardship_export_capture_cleared_v1(
           TG_RELID,to_jsonb(OLD),to_jsonb(NEW)) THEN
        RETURN NEW;
    END IF;
    -- A Testing export's capture goes with its request at go-live
    -- (stewardship_testing_export_purge_v1, 0237); nothing else deletes one.
    IF TG_OP='DELETE' AND stewardship_export_record_purged_v1(TG_TABLE_NAME,to_jsonb(OLD)) THEN
        RETURN OLD;
    END IF;
    IF TG_OP<>'INSERT' THEN
        RAISE EXCEPTION 'Financial export snapshots are immutable' USING ERRCODE='23514';
    END IF;
    PERFORM stewardship_export_campaign_lock_v1(NEW.campaign_id,false);
    -- Each Family's pledge is for Administrators and Staff with the Family
    -- pledges designation (#3018, migration 0228); a Ministry leader or an
    -- undesignated Staff member never captures it, whatever the
    -- application asked. The role check stays, as earlier migrations'
    -- checks read it.
    IF NOT stewardship_export_authorized_v1(NEW.actor_id)
       OR NOT stewardship_pledges_authorized_v1(NEW.actor_id)
       OR NOT stewardship_export_admitted_v1(NEW.campaign_id,true)
       OR current_user='pk_stewardship_worker'
       OR NOT EXISTS(SELECT 1 FROM stewardship_system_configuration
           WHERE active_configuration_id=NEW.configuration_id)
    THEN RAISE EXCEPTION 'Financial export capture is unavailable' USING ERRCODE='23514'; END IF;
    NEW.created_at:=statement_timestamp();
    IF NEW.parameters OPERATOR(pg_catalog.?) 'mode' THEN
        -- One open Testing rehearsal's pledges (0237, #3151), through 0234's
        -- answers-scoped selection.
        IF NOT stewardship_export_rehearsal_open_v1(NEW.campaign_id,NEW.parameters) THEN
            RAISE EXCEPTION 'Invalid Testing financial export' USING ERRCODE='23514';
        END IF;
        NEW.document:=stewardship_financial_report_v2(NEW.campaign_id,
            NEW.parameters-ARRAY['mode','epoch'],'test',
            stewardship_export_rehearsal_v1(NEW.parameters),NULL,NULL);
    ELSE
        NEW.document:=stewardship_financial_report_v1(NEW.campaign_id,NEW.parameters,NULL,NULL);
    END IF;
    IF NEW.document IS NULL OR NEW.document OPERATOR(pg_catalog.?|) ARRAY['disabled','unavailable'] THEN
        RAISE EXCEPTION 'Financial export inputs are unavailable' USING ERRCODE='23514';
    END IF;
    NEW.source_id:=(NEW.document->'metadata'->>'source_id')::uuid;
    NEW.row_count:=(NEW.document->>'total')::integer;
    RETURN NEW;
END $$;

CREATE OR REPLACE FUNCTION public.stewardship_timeline_export_capture_v1() RETURNS trigger
LANGUAGE plpgsql SET search_path TO pg_catalog,public,pg_temp AS $$
DECLARE event jsonb;
BEGIN
    -- An ended export's discard (#1398, migration 0109), run as the schema
    -- owner, may clear the document; nothing else is ever changed.
    IF TG_OP='UPDATE' AND stewardship_export_capture_cleared_v1(
           TG_RELID,to_jsonb(OLD),to_jsonb(NEW)) THEN
        RETURN NEW;
    END IF;
    -- A Testing export's capture goes with its request at go-live
    -- (stewardship_testing_export_purge_v1, 0237); nothing else deletes one.
    IF TG_OP='DELETE' AND stewardship_export_record_purged_v1(TG_TABLE_NAME,to_jsonb(OLD)) THEN
        RETURN OLD;
    END IF;
    IF TG_OP<>'INSERT' THEN
        RAISE EXCEPTION 'Timeline export snapshots are immutable' USING ERRCODE='23514';
    END IF;
    PERFORM stewardship_export_campaign_lock_v1(NEW.campaign_id,false);
    IF current_user='pk_stewardship_worker'
       -- A current Administrator or Staff member (#1799): the page's full
       -- view is theirs since #1774.
       OR NOT stewardship_export_authorized_v1(NEW.actor_id)
       OR NOT stewardship_export_admitted_v1(NEW.campaign_id,true)
       OR NOT EXISTS(SELECT 1 FROM stewardship_system_configuration
           WHERE active_configuration_id=NEW.configuration_id)
       OR NOT EXISTS(SELECT 1 FROM stewardship_family_campaign f
           WHERE f.id=NEW.family_id AND f.campaign_id=NEW.campaign_id)
    THEN RAISE EXCEPTION 'Timeline export capture is unavailable' USING ERRCODE='23514'; END IF;
    IF jsonb_typeof(NEW.parameters) IS DISTINCT FROM 'object'
       OR (SELECT array_agg(k ORDER BY k) FROM jsonb_object_keys(NEW.parameters) k)
           IS DISTINCT FROM ARRAY['family_id','mode','rehearsal_epoch_id']
       OR NEW.parameters->>'family_id' IS DISTINCT FROM NEW.family_id::text
       OR NOT ((NEW.parameters->>'mode'='production'
               AND NEW.parameters->'rehearsal_epoch_id'='null'::jsonb)
           OR (NEW.parameters->>'mode'='testing'
               -- Testing records are Staff's as well as an Administrator's
               -- (#3151, 0237), as the page's are; the check above admits both.
               AND jsonb_typeof(NEW.parameters->'rehearsal_epoch_id')='string'
               AND EXISTS(SELECT 1 FROM stewardship_rehearsal_epoch e
                   WHERE e.id::text=NEW.parameters->>'rehearsal_epoch_id'
                     AND e.campaign_id=NEW.campaign_id AND e.state='active')))
    THEN RAISE EXCEPTION 'Invalid timeline export parameters' USING ERRCODE='23514'; END IF;
    IF jsonb_typeof(NEW.document) IS DISTINCT FROM 'object'
       OR (SELECT array_agg(k ORDER BY k) FROM jsonb_object_keys(NEW.document) k)
           IS DISTINCT FROM ARRAY['as_of','events','family','mode','summary']
       OR NEW.document->>'mode' IS DISTINCT FROM NEW.parameters->>'mode'
       OR jsonb_typeof(NEW.document->'as_of') IS DISTINCT FROM 'string'
       OR jsonb_typeof(NEW.document->'family') IS DISTINCT FROM 'object'
       OR jsonb_typeof(NEW.document->'events') IS DISTINCT FROM 'array'
       OR jsonb_typeof(NEW.document->'summary') IS DISTINCT FROM 'object'
       OR (SELECT array_agg(k ORDER BY k) FROM jsonb_object_keys(NEW.document->'summary') k)
           IS DISTINCT FROM ARRAY['first_submitted_at','furthest_at','furthest_step',
               'last_email','last_seen_at','last_submitted_at','submissions']
       OR jsonb_typeof(NEW.document->'summary'->'submissions') IS DISTINCT FROM 'number'
       OR EXISTS(SELECT 1 FROM unnest(ARRAY['first_submitted_at','last_submitted_at',
               'furthest_step','furthest_at','last_seen_at']) field
           WHERE jsonb_typeof(NEW.document->'summary'->field) NOT IN ('string','null'))
       OR jsonb_typeof(NEW.document->'summary'->'last_email') NOT IN ('object','null')
       OR (jsonb_typeof(NEW.document->'summary'->'last_email')='object'
           AND (SELECT array_agg(k ORDER BY k)
               FROM jsonb_object_keys(NEW.document->'summary'->'last_email') k)
               IS DISTINCT FROM ARRAY['at','name','outcome'])
    THEN RAISE EXCEPTION 'Invalid timeline export document' USING ERRCODE='23514'; END IF;
    IF (SELECT array_agg(k ORDER BY k) FROM jsonb_object_keys(NEW.document->'family') k)
           IS DISTINCT FROM ARRAY['duid','envelope','id','name','reach','reminder_workgroup']
       OR NEW.document->'family'->>'id' IS DISTINCT FROM NEW.family_id::text
       OR jsonb_typeof(NEW.document->'family'->'duid') IS DISTINCT FROM 'number'
       OR NOT EXISTS(SELECT 1 FROM stewardship_family_campaign f WHERE f.id=NEW.family_id
           AND f.family_duid::text=NEW.document->'family'->>'duid')
       OR jsonb_typeof(NEW.document->'family'->'name') NOT IN ('string','null')
       OR jsonb_typeof(NEW.document->'family'->'envelope') NOT IN ('number','null')
       OR jsonb_typeof(NEW.document->'family'->'reach') IS DISTINCT FROM 'string'
       OR jsonb_typeof(NEW.document->'family'->'reminder_workgroup') NOT IN ('string','null')
       -- One Family's timeline is small; a bound keeps a capture from
       -- growing without limit, as the Ministry capture's search bound does.
       -- 1 MiB since #1799 (128 KiB before): the review lines (#1774)
       -- lengthen a busy Family's timeline.
       OR octet_length(NEW.document::text)>1048576
    THEN RAISE EXCEPTION 'Invalid timeline export document' USING ERRCODE='23514'; END IF;
    FOR event IN SELECT value FROM jsonb_array_elements(NEW.document->'events') LOOP
        IF jsonb_typeof(event) IS DISTINCT FROM 'object' THEN
            RAISE EXCEPTION 'Invalid timeline export document' USING ERRCODE='23514';
        END IF;
        IF (SELECT array_agg(k ORDER BY k) FROM jsonb_object_keys(event) k)
               IS DISTINCT FROM ARRAY['at','detail','what']
           OR jsonb_typeof(event->'at') IS DISTINCT FROM 'string'
           OR jsonb_typeof(event->'what') IS DISTINCT FROM 'string'
           OR jsonb_typeof(event->'detail') IS DISTINCT FROM 'string'
        THEN RAISE EXCEPTION 'Invalid timeline export document' USING ERRCODE='23514'; END IF;
    END LOOP;
    NEW.created_at:=statement_timestamp();
    NEW.row_count:=jsonb_array_length(NEW.document->'events');
    RETURN NEW;
END $$;

CREATE OR REPLACE FUNCTION public.stewardship_participation_export_capture_v1() RETURNS trigger
LANGUAGE plpgsql SET search_path TO pg_catalog,public,pg_temp AS $$
DECLARE request stewardship_export_request%ROWTYPE;
BEGIN
    IF TG_OP='UPDATE' AND stewardship_export_capture_cleared_v1(
           TG_RELID,to_jsonb(OLD),to_jsonb(NEW)) THEN
        RETURN NEW;
    END IF;
    -- A Testing export's capture goes with its request at go-live
    -- (stewardship_testing_export_purge_v1, 0237); nothing else deletes one.
    IF TG_OP='DELETE' AND stewardship_export_record_purged_v1(TG_TABLE_NAME,to_jsonb(OLD)) THEN
        RETURN OLD;
    END IF;
    IF TG_OP<>'INSERT' THEN
        RAISE EXCEPTION 'Participation export captures are immutable' USING ERRCODE='23514';
    END IF;
    PERFORM stewardship_export_campaign_lock_v1(NEW.campaign_id,false);
    SELECT * INTO request FROM stewardship_export_request WHERE id=NEW.request_id;
    IF current_user='pk_stewardship_worker'
       OR request.id IS NULL OR request.report<>'participation'
       OR request.campaign_id<>NEW.campaign_id OR request.requester_id<>NEW.actor_id
       OR request.created_at<transaction_timestamp()
       OR NOT stewardship_export_authorized_v1(NEW.actor_id)
       OR NOT stewardship_export_admitted_v1(NEW.campaign_id,true)
       OR NOT EXISTS(SELECT 1 FROM stewardship_task_run t
           WHERE t.id=request.task_id AND t.state='queued')
       OR EXISTS(SELECT 1 FROM stewardship_export_attempt a WHERE a.request_id=request.id)
       OR EXISTS(SELECT 1 FROM stewardship_exact_export_resolution x
           WHERE x.export_id=request.id)
    THEN RAISE EXCEPTION 'Participation export capture is unavailable' USING ERRCODE='23514'; END IF;
    IF jsonb_typeof(NEW.document) IS DISTINCT FROM 'object'
       OR (SELECT array_agg(k ORDER BY k) FROM jsonb_object_keys(NEW.document) k)
           -- A Testing rehearsal's export keeps its days here (0237, #3151):
           -- no fact generation is stored for one.
           IS DISTINCT FROM (CASE WHEN stewardship_export_rehearsal_v1(request.parameters) IS NULL
               THEN ARRAY['observed_at','population','stages']
               ELSE ARRAY['days','observed_at','population','stages'] END)
       OR jsonb_typeof(NEW.document->'observed_at') IS DISTINCT FROM 'string'
       OR NEW.document->>'observed_at'
           !~ '^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(\.[0-9]{1,6})?(Z|[+-][0-9]{2}:[0-9]{2})$'
       OR jsonb_typeof(NEW.document->'population') IS DISTINCT FROM 'array'
       OR jsonb_typeof(NEW.document->'stages') IS DISTINCT FROM 'array'
       -- Two tiles, or with giving four (before #2922) or five (with the
       -- Not attached to a current Family line); one tile per funnel stage.
       OR jsonb_array_length(NEW.document->'population') NOT IN (2,4,5)
       OR jsonb_array_length(NEW.document->'stages') NOT BETWEEN 1 AND 8
       OR octet_length((NEW.document-'days')::text)>16384
       OR octet_length(NEW.document::text)>4194304
       OR jsonb_typeof(coalesce(NEW.document->'days','[]'::jsonb)) IS DISTINCT FROM 'array'
       OR EXISTS(SELECT 1 FROM jsonb_array_elements(NEW.document->'population') p
           WHERE jsonb_typeof(p) IS DISTINCT FROM 'object'
              OR (SELECT array_agg(k ORDER BY k) FROM jsonb_object_keys(p) k)
                  IS DISTINCT FROM ARRAY['label','note','value']
              OR jsonb_typeof(p->'label')<>'string' OR p->>'label'=''
              OR jsonb_typeof(p->'note')<>'string'
              OR NOT (p->'value'='null'::jsonb
                  OR (jsonb_typeof(p->'value')='number' AND p->>'value' ~ '^[0-9]{1,12}$')
                  OR (jsonb_typeof(p->'value')='object'
                      AND (SELECT array_agg(k) FROM jsonb_object_keys(p->'value') k)=ARRAY['money']
                      AND jsonb_typeof(p->'value'->'money')='string'
                      AND p->'value'->>'money' ~ '^-?[0-9]{1,20}\.[0-9]{2}$')))
       OR EXISTS(SELECT 1 FROM jsonb_array_elements(NEW.document->'stages') s
           WHERE jsonb_typeof(s) IS DISTINCT FROM 'object'
              OR (SELECT array_agg(k ORDER BY k) FROM jsonb_object_keys(s) k)
                  IS DISTINCT FROM ARRAY['count','label','note']
              OR jsonb_typeof(s->'label')<>'string' OR s->>'label'=''
              OR jsonb_typeof(s->'note')<>'string'
              OR jsonb_typeof(s->'count')<>'number' OR s->>'count' !~ '^[0-9]{1,12}$')
    THEN RAISE EXCEPTION 'Invalid participation export summary' USING ERRCODE='23514'; END IF;
    NEW.created_at:=statement_timestamp();
    RETURN NEW;
END $$;

CREATE OR REPLACE FUNCTION public.stewardship_export_request_guard_v1() RETURNS trigger
LANGUAGE plpgsql SET search_path TO pg_catalog,public,pg_temp AS $$
DECLARE facts stewardship_daily_fact_set%ROWTYPE;
        snapshot stewardship_information_export_snapshot%ROWTYPE;
        directory stewardship_directory_export_snapshot%ROWTYPE;
        ministry stewardship_ministry_export_snapshot%ROWTYPE;
        financial stewardship_financial_export_snapshot%ROWTYPE;
        names stewardship_family_test_names_export_snapshot%ROWTYPE;
        timeline stewardship_timeline_export_snapshot%ROWTYPE;
        comparison stewardship_comparison_export_snapshot%ROWTYPE;
        handoff boolean; inputs_valid boolean:=false;
BEGIN
    PERFORM stewardship_export_campaign_lock_v1(NEW.campaign_id,false);
    SELECT EXISTS(SELECT 1 FROM stewardship_exact_export_resolution x
        JOIN stewardship_exact_export_request r ON r.id=x.request_id
        WHERE x.export_id=NEW.id AND x.fact_set_id=NEW.fact_set_id
          AND ROW(NEW.campaign_id,NEW.requester_id,NEW.request_key,NEW.configuration_id,NEW.format,NEW.browser_timezone)=
              ROW(r.campaign_id,r.requester_id,NEW.id,r.configuration_id,r.format,r.browser_timezone)
          AND stewardship_fact_live(x.run_id,x.fence,x.worker_id)) INTO handoff;
    IF NEW.report='participation' AND NEW.parameters OPERATOR(pg_catalog.?) 'mode' THEN
        -- A Testing rehearsal's figures are calculated for the export and
        -- kept in its own capture (0237, #3151): no fact generation.
        inputs_valid:=NEW.fact_set_id IS NULL
            AND NEW.parameters->>'population_scope' IN ('historical','current')
            AND NEW.parameters=jsonb_build_object(
                'population_scope',NEW.parameters->>'population_scope',
                'sort','date_asc','selected_ids','[]'::jsonb,'filters','{}'::jsonb,
                'mode','testing','epoch',NEW.parameters->>'epoch')
            AND stewardship_export_rehearsal_open_v1(NEW.campaign_id,NEW.parameters);
    ELSIF NEW.report='participation' THEN
        SELECT * INTO facts FROM stewardship_daily_fact_set WHERE id=NEW.fact_set_id FOR SHARE;
        inputs_valid:=facts.id IS NOT NULL AND facts.state='ready'
            AND facts.campaign_id=NEW.campaign_id
            AND NEW.parameters=jsonb_build_object('population_scope',facts.population_scope,
                'sort','date_asc','selected_ids','[]'::jsonb,'filters','{}'::jsonb);
    ELSIF NEW.report='ministry' THEN
        SELECT * INTO ministry FROM stewardship_ministry_export_snapshot WHERE id=NEW.ministry_snapshot_id;
        inputs_valid:=ministry.id IS NOT NULL AND ministry.campaign_id=NEW.campaign_id
            AND NEW.parameters=ministry.parameters AND NEW.authorization_scope=ministry.authorization_scope
            AND (ministry.actor_id=NEW.requester_id
                OR stewardship_export_authorized_v1(NEW.requester_id,true)
                OR EXISTS(SELECT 1 FROM stewardship_export_request prior
                    WHERE prior.ministry_snapshot_id=ministry.id AND prior.requester_id=NEW.requester_id));
    ELSIF NEW.report='additional_information' THEN
        SELECT * INTO snapshot FROM stewardship_information_export_snapshot WHERE id=NEW.information_snapshot_id;
        inputs_valid:=snapshot.id IS NOT NULL AND snapshot.campaign_id=NEW.campaign_id
            AND NEW.parameters=snapshot.parameters
            AND (snapshot.actor_id=NEW.requester_id
                OR stewardship_export_authorized_v1(NEW.requester_id,true)
                OR EXISTS(SELECT 1 FROM stewardship_export_request prior
                    WHERE prior.information_snapshot_id=snapshot.id
                      AND prior.requester_id=NEW.requester_id));
    ELSIF NEW.report IN ('family_directory','postal_outreach') THEN
        SELECT * INTO directory FROM stewardship_directory_export_snapshot WHERE id=NEW.directory_snapshot_id;
        inputs_valid:=directory.id IS NOT NULL AND directory.campaign_id=NEW.campaign_id
            AND NEW.parameters=directory.parameters
            AND (NEW.report='postal_outreach')=(directory.parameters->>'postal')::boolean
            AND (directory.actor_id=NEW.requester_id
                OR stewardship_export_authorized_v1(NEW.requester_id,true)
                OR EXISTS(SELECT 1 FROM stewardship_export_request prior
                    WHERE prior.directory_snapshot_id=directory.id
                      AND prior.requester_id=NEW.requester_id));
    ELSIF NEW.report='financial' THEN
        SELECT * INTO financial FROM stewardship_financial_export_snapshot WHERE id=NEW.financial_snapshot_id;
        inputs_valid:=financial.id IS NOT NULL AND financial.campaign_id=NEW.campaign_id
            AND NEW.parameters=financial.parameters
            AND (financial.actor_id=NEW.requester_id
                OR stewardship_export_authorized_v1(NEW.requester_id,true)
                OR EXISTS(SELECT 1 FROM stewardship_export_request prior
                    WHERE prior.financial_snapshot_id=financial.id
                      AND prior.requester_id=NEW.requester_id));
    ELSIF NEW.report='family_test_names' THEN
        SELECT * INTO names FROM stewardship_family_test_names_export_snapshot
            WHERE id=NEW.family_test_names_snapshot_id;
        inputs_valid:=names.id IS NOT NULL AND names.campaign_id=NEW.campaign_id
            AND NEW.parameters=names.parameters
            AND (names.actor_id=NEW.requester_id
                OR stewardship_export_authorized_v1(NEW.requester_id,true)
                OR EXISTS(SELECT 1 FROM stewardship_export_request prior
                    WHERE prior.family_test_names_snapshot_id=names.id
                      AND prior.requester_id=NEW.requester_id));
    ELSIF NEW.report='family_timeline' THEN
        -- One Family's timeline (migration 0063): its own capture, for the
        -- requester who captured it or an Administrator, who may also
        -- regenerate another's. Staff may request it since #1799; the
        -- request authorization checks the requester's role.
        SELECT * INTO timeline FROM stewardship_timeline_export_snapshot WHERE id=NEW.timeline_snapshot_id;
        inputs_valid:=timeline.id IS NOT NULL AND timeline.campaign_id=NEW.campaign_id
            AND NEW.parameters=timeline.parameters
            AND (timeline.actor_id=NEW.requester_id
                OR stewardship_export_authorized_v1(NEW.requester_id,true));
    ELSIF NEW.report='campaign_comparison' THEN
        -- The Campaign comparison (migration 0071): its own capture, for
        -- the requester who captured it, an Administrator, or a requester
        -- of an earlier export of it, as the financial capture.
        SELECT * INTO comparison FROM stewardship_comparison_export_snapshot
            WHERE id=NEW.comparison_snapshot_id;
        inputs_valid:=comparison.id IS NOT NULL AND comparison.campaign_id=NEW.campaign_id
            AND NEW.parameters=comparison.parameters
            AND (comparison.actor_id=NEW.requester_id
                OR stewardship_export_authorized_v1(NEW.requester_id,true)
                OR EXISTS(SELECT 1 FROM stewardship_export_request prior
                    WHERE prior.comparison_snapshot_id=comparison.id
                      AND prior.requester_id=NEW.requester_id));
    ELSIF NEW.report='campaign_archive' THEN
        -- The campaign archive workbook (migration 0084): an Administrator's
        -- XLSX of one ready historical fact set, cut off at a day that set
        -- holds, final or partial, named for its stewardship year. The
        -- worker reads the submissions itself under those pins.
        SELECT * INTO facts FROM stewardship_daily_fact_set WHERE id=NEW.fact_set_id FOR SHARE;
        inputs_valid:=facts.id IS NOT NULL AND facts.state='ready'
            AND facts.population_scope='historical' AND facts.campaign_id=NEW.campaign_id
            AND NEW.format='xlsx' AND jsonb_typeof(NEW.parameters)='object'
            AND (SELECT array_agg(k ORDER BY k) FROM jsonb_object_keys(NEW.parameters) k)
                =ARRAY['cutoff_date','final','year']
            AND jsonb_typeof(NEW.parameters->'final')='boolean'
            AND jsonb_typeof(NEW.parameters->'year')='number'
            AND NEW.parameters->>'year' ~ '^2[01][0-9]{2}$'
            AND jsonb_typeof(NEW.parameters->'cutoff_date')='string'
            AND NEW.parameters->>'cutoff_date' ~ '^[0-9]{4}-[0-9]{2}-[0-9]{2}$'
            AND EXISTS(SELECT 1 FROM stewardship_daily_fact d WHERE d.fact_set_id=facts.id
                AND d.local_date::text=NEW.parameters->>'cutoff_date')
            -- Only a closed or archived campaign's archive may be final.
            AND (NEW.parameters->'final'='false'::jsonb OR EXISTS(SELECT 1
                FROM stewardship_campaign c WHERE c.id=NEW.campaign_id
                  AND c.state IN ('closed','archived')))
            AND stewardship_export_authorized_v1(NEW.requester_id,true);
    END IF;
    IF inputs_valid IS DISTINCT FROM true OR NEW.actor_id IS DISTINCT FROM NEW.requester_id
       OR NOT stewardship_export_request_authorized_v1(NEW.requester_id,NEW)
       OR NOT stewardship_export_admitted_v1(NEW.campaign_id,true)
       OR (NOT handoff AND NOT EXISTS(SELECT 1 FROM stewardship_system_configuration
           WHERE active_configuration_id=NEW.configuration_id))
       OR (current_user='pk_stewardship_worker' AND NOT handoff)
       OR (NEW.report<>'ministry' AND NEW.authorization_scope<>'{"capability":"campaign_report"}'::jsonb)
       -- A capture an ended export's discard cleared is never used again
       -- (#1398, migration 0109): its file could not be made.
       OR '{}'::jsonb IN (snapshot.document,directory.document,ministry.document,
           financial.document,names.document,timeline.document,comparison.document)
       OR NOT EXISTS(SELECT 1 FROM pg_timezone_names
           WHERE name=public.stewardship_timezone_name_v1(NEW.browser_timezone))
       OR NOT EXISTS(SELECT 1 FROM stewardship_task_run t WHERE t.id=NEW.task_id
           AND t.root_id=t.id AND t.task_type='report_export' AND t.domain_request_id=NEW.id
           AND t.initiated_by_id=NEW.requester_id AND t.idempotency_key=NEW.id::text
           AND t.state='queued')
    THEN RAISE EXCEPTION 'Export request lacks exact authorized input/task binding'
        USING ERRCODE='23514'; END IF;
    RETURN NEW;
END $$;

CREATE OR REPLACE FUNCTION public.stewardship_export_pin_guard_v1() RETURNS trigger
LANGUAGE plpgsql SET search_path TO pg_catalog,public,pg_temp AS $$
BEGIN
    -- A Testing rehearsal's export uses no fact generation to pin (0237).
    IF NEW.report IN ('participation','campaign_archive')
       AND stewardship_export_rehearsal_v1(NEW.parameters) IS NULL AND NOT EXISTS(SELECT 1 FROM stewardship_fact_pin WHERE fact_set_id=NEW.fact_set_id
        AND parent_kind='export' AND parent_id=NEW.id)
    THEN RAISE EXCEPTION 'Export requires its retained fact pin' USING ERRCODE='23514'; END IF;
    RETURN NULL;
END $$;

CREATE OR REPLACE FUNCTION public.stewardship_export_publication_guard_v1() RETURNS trigger
LANGUAGE plpgsql SET search_path TO pg_catalog,public,pg_temp AS $$
DECLARE request stewardship_export_request%ROWTYPE;
BEGIN
    PERFORM pg_advisory_xact_lock(736220,1);
    SELECT * INTO request FROM stewardship_export_request WHERE id=NEW.request_id;
    IF request.id IS NULL OR NOT stewardship_export_admitted_v1(request.campaign_id,true)
       OR NOT stewardship_export_request_authorized_v1(request.requester_id,request)
       OR EXISTS(SELECT 1 FROM stewardship_export_cancellation WHERE request_id=request.id)
       OR NEW.expires_at > NEW.created_at + interval '7 days 1 minute'
       OR NOT (
           (request.report='participation' AND EXISTS(SELECT 1 FROM stewardship_daily_fact_set f
               WHERE f.id=request.fact_set_id AND f.state='ready' AND f.expected_count=NEW.row_count))
           -- A Testing rehearsal's days are in the export's own capture (0237).
           OR (request.report='participation'
               AND stewardship_export_rehearsal_v1(request.parameters) IS NOT NULL AND EXISTS(
               SELECT 1 FROM stewardship_participation_export_snapshot s
               WHERE s.request_id=request.id
                 AND jsonb_array_length(s.document->'days')=NEW.row_count))
           OR (request.report='additional_information' AND EXISTS(
               SELECT 1 FROM stewardship_information_export_snapshot s
               WHERE s.id=request.information_snapshot_id AND s.row_count=NEW.row_count))
           OR (request.report IN ('family_directory','postal_outreach') AND EXISTS(
               SELECT 1 FROM stewardship_directory_export_snapshot s
               WHERE s.id=request.directory_snapshot_id AND s.row_count=NEW.row_count))
           OR (request.report='ministry' AND EXISTS(
               SELECT 1 FROM stewardship_ministry_export_snapshot s
               WHERE s.id=request.ministry_snapshot_id AND s.row_count=NEW.row_count))
           OR (request.report='financial' AND EXISTS(
               SELECT 1 FROM stewardship_financial_export_snapshot s
               WHERE s.id=request.financial_snapshot_id AND s.row_count=NEW.row_count))
           OR (request.report='family_test_names' AND EXISTS(
               SELECT 1 FROM stewardship_family_test_names_export_snapshot s
               WHERE s.id=request.family_test_names_snapshot_id AND s.row_count=NEW.row_count))
           OR (request.report='family_timeline' AND EXISTS(
               SELECT 1 FROM stewardship_timeline_export_snapshot s
               WHERE s.id=request.timeline_snapshot_id AND s.row_count=NEW.row_count))
           OR (request.report='campaign_comparison' AND EXISTS(
               SELECT 1 FROM stewardship_comparison_export_snapshot s
               WHERE s.id=request.comparison_snapshot_id AND s.row_count=NEW.row_count))
           OR (request.report='campaign_archive' AND NEW.row_count>0 AND EXISTS(
               SELECT 1 FROM stewardship_daily_fact_set f
               WHERE f.id=request.fact_set_id AND f.state='ready')))
       OR NOT EXISTS(SELECT 1 FROM stewardship_export_attempt a JOIN stewardship_task_run t ON t.id=a.run_id
           WHERE a.id=NEW.attempt_id AND a.request_id=request.id AND a.actor_id=NEW.actor_id
             AND t.state='running' AND t.fence=a.fence AND t.worker_id=a.actor_id
             AND t.lease_expires_at>clock_timestamp())
    THEN RAISE EXCEPTION 'Export publication lacks live authorized ownership' USING ERRCODE='23514'; END IF;
    RETURN NEW;
END $$;

-- Refuse to commit unless everything above is installed as declared.
DO $check$
DECLARE part record;
BEGIN
    IF public.stewardship_export_rehearsal_v1('{"mode":"production","epoch":null}'::jsonb) IS NOT NULL
       OR public.stewardship_export_rehearsal_v1('{"filters":{}}'::jsonb) IS NOT NULL
       OR public.stewardship_export_rehearsal_v1(
            '{"mode":"testing","epoch":"00000000-0000-0000-0000-000000000001"}'::jsonb)
            IS DISTINCT FROM '00000000-0000-0000-0000-000000000001'::uuid
       OR public.stewardship_export_rehearsal_v1(
            '{"mode":"testing","rehearsal_epoch_id":"00000000-0000-0000-0000-000000000002"}'::jsonb)
            IS DISTINCT FROM '00000000-0000-0000-0000-000000000002'::uuid THEN
        RAISE EXCEPTION 'Migration 0237: the Testing export marker is not read as declared';
    END IF;
    -- Each replaced guard has its Testing branch, and the request guard, the
    -- publication guard and the captures keep their Production one.
    FOR part IN SELECT * FROM (VALUES
        ('stewardship_export_immutable_v1','stewardship_export_record_purged_v1(TG_TABLE_NAME'),
        ('stewardship_export_immutable_v1','stewardship_export_discard d'),
        ('stewardship_information_export_capture_v2','stewardship_export_record_purged_v1(TG_TABLE_NAME'),
        ('stewardship_information_export_capture_v2','s.rehearsal_epoch_id=stewardship_export_rehearsal_v1(NEW.parameters)'),
        ('stewardship_information_export_capture_v2','stewardship_information_report_v2(NEW.campaign_id,NEW.parameters)'),
        ('stewardship_directory_export_capture_v1','stewardship_export_record_purged_v1(TG_TABLE_NAME'),
        ('stewardship_directory_export_capture_v1','stewardship_pledges_authorized_v1(NEW.actor_id)'),
        ('stewardship_financial_export_capture_v1','stewardship_export_record_purged_v1(TG_TABLE_NAME'),
        ('stewardship_financial_export_capture_v1','stewardship_pledges_authorized_v1(NEW.actor_id)'),
        ('stewardship_financial_export_capture_v1','stewardship_financial_report_v2(NEW.campaign_id'),
        ('stewardship_financial_export_capture_v1','stewardship_financial_report_v1(NEW.campaign_id,NEW.parameters,NULL,NULL)'),
        ('stewardship_timeline_export_capture_v1','stewardship_export_record_purged_v1(TG_TABLE_NAME'),
        ('stewardship_timeline_export_capture_v1','e.campaign_id=NEW.campaign_id AND e.state=''active'''),
        ('stewardship_participation_export_capture_v1','stewardship_export_record_purged_v1(TG_TABLE_NAME'),
        ('stewardship_participation_export_capture_v1','ARRAY[''days'',''observed_at'',''population'',''stages'']'),
        ('stewardship_participation_export_capture_v1','NOT IN (2,4,5)'),
        ('stewardship_export_request_guard_v1','stewardship_export_rehearsal_open_v1(NEW.campaign_id,NEW.parameters)'),
        ('stewardship_export_request_guard_v1','facts.state=''ready'''),
        ('stewardship_export_pin_guard_v1','stewardship_export_rehearsal_v1(NEW.parameters) IS NULL'),
        ('stewardship_export_publication_guard_v1','jsonb_array_length(s.document->''days'')=NEW.row_count'),
        ('stewardship_export_publication_guard_v1','f.expected_count=NEW.row_count'),
        ('stewardship_cleanup_inventory_v1','''report_exports'''),
        ('stewardship_cleanup_inventory_v1','''report_email_tests''')
        ) v(name,words)
    LOOP
        IF NOT EXISTS(SELECT 1 FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
            WHERE n.nspname='public' AND p.proname=part.name AND strpos(p.prosrc,part.words)>0) THEN
            RAISE EXCEPTION 'Migration 0237: % is not installed as declared', part.name;
        END IF;
    END LOOP;
    IF strpos((SELECT p.prosrc FROM pg_proc p
            WHERE p.oid=to_regprocedure('public.stewardship_timeline_export_capture_v1()')),
            'stewardship_export_authorized_v1(NEW.actor_id,true)')>0 THEN
        RAISE EXCEPTION 'Migration 0237: a Testing timeline export is still an Administrator''s alone';
    END IF;
    IF public.stewardship_cleanup_relation_v1('report_exports') IS DISTINCT FROM 'stewardship_export_request'
       OR public.stewardship_cleanup_relation_v1('report_email_tests') IS DISTINCT FROM 'stewardship_report_email_test'
       OR strpos(pg_get_constraintdef((SELECT oid FROM pg_constraint
              WHERE conname='production_target_category'
                AND conrelid='public.stewardship_production_target'::regclass)),'''report_exports''')=0 THEN
        RAISE EXCEPTION 'Migration 0237: the export cleanup category is not installed as declared';
    END IF;
    -- tgtype 11: row, before, delete. The purge runs as the schema owner.
    IF (SELECT count(*) FROM pg_trigger t JOIN pg_proc p ON p.oid=t.tgfoid
            WHERE t.tgrelid='public.stewardship_export_request'::regclass
              AND t.tgtype=11 AND t.tgenabled='O'
              AND ((t.tgname='export_testing_purge' AND p.prosecdef AND p.proacl IS NOT NULL
                    AND p.proname='stewardship_testing_export_purge_v1')
                OR (t.tgname='production_cleanup_protect'
                    AND p.proname='stewardship_cleanup_protect_v1'
                    AND t.tgargs=convert_to('report_exports','UTF8')||'\x00'::bytea)))<>2 THEN
        RAISE EXCEPTION 'Migration 0237: a Testing export trigger is not installed as declared';
    END IF;
    IF current_setting('stewardship.migration_0237_acl', true) IS DISTINCT FROM (
    SELECT count(*)||':'||coalesce(string_agg(p.proname||'='||coalesce(p.proacl::text,'default')
            ||'/'||coalesce((SELECT array_agg(c ORDER BY c) FROM unnest(p.proconfig) c)::text,'')
            ||'/'||p.proowner::regrole::text||'/'||p.prosecdef::text,';'
        ORDER BY p.proname),'')
    FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
    WHERE n.nspname='public' AND p.proname IN ('stewardship_cleanup_relation_v1',
        'stewardship_cleanup_inventory_v1',
        'stewardship_export_immutable_v1',
        'stewardship_information_export_capture_v2',
        'stewardship_directory_export_capture_v1',
        'stewardship_financial_export_capture_v1',
        'stewardship_timeline_export_capture_v1',
        'stewardship_participation_export_capture_v1',
        'stewardship_export_request_guard_v1',
        'stewardship_export_pin_guard_v1',
        'stewardship_export_publication_guard_v1')) THEN
        RAISE EXCEPTION 'Migration 0237: a replaced function''s owner, grants or settings changed';
    END IF;
END
$check$;
