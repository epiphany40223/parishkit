-- Frozen forward migration file 0271 (the repository-wide file sequence,
-- assigned centrally): the latest-data ("exact") participation export goes
-- (#3902). No page has offered one since #1537, no command since #2780
-- (release 1.42.0), and its status page went with #3902's first part.
--
-- This file is installed by its Django migration in the reports app and must
-- never change once released; tests/stewardship/test_schema_migration_files.py
-- pins its digest. Reversing needs its own forward migration.
--
-- It refuses to run while such an export is unfinished, or failed so lately
-- that it could still be retried. Otherwise it removes the export's three
-- tables with their rows, their column in stewardship_export_discard, the
-- discards and source pins that only they made, twelve functions, and the
-- worker's right to create an export. Its old background tasks and audit
-- entries stay: that history is shared by all work.
--
-- Thirteen functions are replaced, each its latest body without the removed
-- export's part and otherwise unchanged (the file each comes from):
--   stewardship_source_pin_guard (0196), stewardship_exact_fact_pin_guard_v1
--   (0161; it guards report emails' pins, so it stays),
--   stewardship_fact_runtime_binding_v1 (0230),
--   stewardship_fact_input_pin_commit_v1 (0196), stewardship_fact_disposable
--   (0185), stewardship_export_immutable_v1, ..._export_request_guard_v1 and
--   ..._participation_export_capture_v1 (0237),
--   stewardship_participation_export_summary_v1 (0142),
--   stewardship_export_discard_batch_v1 and ..._due_v1 (0109),
--   stewardship_task_type_creators_v1 (0205) and ..._login_v1 (0173).
-- The two discard functions name SECURITY DEFINER in their own headers, as in
-- 0109; no file alters any of the thirteen, so nothing is repeated.
--
-- A fresh install still makes the tables (schema/exact_exports.sql), because
-- 0109 and 0185 alter them, and drops them here.
SET LOCAL check_function_bodies = false;
SET LOCAL search_path = public;

-- No request may arrive between this count and the drop below.
LOCK TABLE public.stewardship_exact_export_request IN SHARE ROW EXCLUSIVE MODE;

-- Four hours is the longest Retry window (stewardship_export_window_v1).
DO $guard$
DECLARE unfinished integer; failed integer;
BEGIN
    SELECT count(*) FILTER (WHERE x.live), count(*) FILTER (WHERE x.retryable AND NOT x.live)
        INTO unfinished, failed
    FROM (SELECT EXISTS(SELECT 1 FROM public.stewardship_task_run t WHERE t.root_id=r.task_id
                AND t.state IN ('queued','running','retry_wait','abandoned')) AS live,
            NOT EXISTS(SELECT 1 FROM public.stewardship_exact_export_cancel c WHERE c.request_id=r.id)
                AND (SELECT t.state='failed' AND t.updated_at+interval '4 hours'>clock_timestamp()
                    FROM public.stewardship_task_run t WHERE t.root_id=r.task_id
                    ORDER BY t.retry_sequence DESC LIMIT 1) AS retryable
        FROM public.stewardship_exact_export_request r) x;
    IF unfinished>0 THEN
        RAISE EXCEPTION 'Migration 0271: % latest-data participation export(s) are unfinished. This migration changed nothing. Restore the pre-upgrade backup with the previous release, let each such export finish or cancel it on its page if that release has one (after a failure, four hours must pass), then upgrade again', unfinished;
    ELSIF failed>0 THEN
        RAISE EXCEPTION 'Migration 0271: % latest-data participation export(s) failed less than four hours ago. This migration changed nothing. Wait until four hours after the last failure, then run the upgrade again', failed;
    END IF;
END
$guard$;

-- The replaced functions, and their owners, grants and settings before the
-- replacement, compared in the last DO block. Transaction-local settings hold
-- both, not a temporary table: the migration login has no TEMP privilege.
SELECT set_config('stewardship.migration_0271_functions', '{stewardship_source_pin_guard,
    stewardship_exact_fact_pin_guard_v1,stewardship_fact_runtime_binding_v1,
    stewardship_fact_input_pin_commit_v1,stewardship_fact_disposable,
    stewardship_export_immutable_v1,stewardship_export_request_guard_v1,
    stewardship_participation_export_capture_v1,stewardship_participation_export_summary_v1,
    stewardship_export_discard_batch_v1,stewardship_export_discard_due_v1,
    stewardship_task_type_creators_v1,stewardship_task_type_login_v1}', true);
SELECT set_config('stewardship.migration_0271_acl', (
    SELECT count(*)||':'||coalesce(string_agg(p.proname||'='||coalesce(p.proacl::text,'default')
            ||'/'||coalesce((SELECT array_agg(c ORDER BY c) FROM unnest(p.proconfig) c)::text,'')
            ||'/'||p.proowner::regrole::text||'/'||p.prosecdef::text,';'
        ORDER BY p.proname),'')
    FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
    WHERE n.nspname='public'
      AND p.proname=ANY(current_setting('stewardship.migration_0271_functions')::name[])), true);

CREATE OR REPLACE FUNCTION public.stewardship_source_pin_guard() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
DECLARE snapshot record;
BEGIN
    -- Separate role branches before planning their private table queries.
    -- A boolean AND does not prevent PostgreSQL privilege checks on subqueries.
    IF current_user='pk_stewardship_worker' THEN
      IF TG_OP='DELETE' THEN
        -- Source retention deletes a superseded, disposable fact generation
        -- and then releases its now-orphaned source input pin, only while it
        -- owns the live compaction lease. The fact rows' own guards admit
        -- only stewardship_fact_disposable generations.
        IF OLD.parent_kind='facts'
           AND NOT EXISTS (SELECT 1 FROM public.stewardship_daily_fact_set
               WHERE id=OLD.parent_id)
           AND EXISTS (SELECT 1 FROM public.stewardship_source_lease l
               JOIN public.stewardship_task_run t ON t.id=l.owner_id
               WHERE l.phase='compaction' AND l.expires_at > clock_timestamp()
                 AND t.state='running' AND t.fence=l.task_fence
                 AND t.worker_id=l.worker_id
                 AND t.lease_expires_at > clock_timestamp())
        THEN
            -- Same snapshot row lock as every other pin release.
            PERFORM 1 FROM stewardship_source_snapshot WHERE id=OLD.snapshot_id
                FOR UPDATE;
            RETURN OLD;
        END IF;
        IF OLD.parent_kind <> 'submission'
           OR NOT public.stewardship_response_source_owner_v1(
               (SELECT snapshot_id FROM public.stewardship_source_current))
           OR public.stewardship_response_pin_required_v1(OLD.parent_id,OLD.snapshot_id)
        THEN
            RAISE EXCEPTION 'Worker may release only unused response comparison inputs'
                USING ERRCODE='23514';
        END IF;
      ELSIF TG_OP='INSERT' AND NEW.parent_kind='digest' THEN
        -- A report email's inputs (#1786) pin the current promoted source to
        -- its preparation, by its live claim, as it records them.
        IF NEW.expires_at IS NOT NULL OR NOT EXISTS (
            SELECT 1 FROM stewardship_report_email_preparation p
            JOIN stewardship_task_run t ON t.root_id=p.task_id AND t.state='running'
            JOIN stewardship_source_current current ON current.snapshot_id=NEW.snapshot_id
            WHERE p.id=NEW.parent_id AND p.phase='inputs' AND p.source_id IS NULL
              AND stewardship_report_email_live_v1(p.id,t.id,t.fence,t.worker_id)
        ) OR NOT EXISTS (SELECT 1 FROM pg_locks WHERE pid=pg_backend_pid()
            AND locktype='advisory' AND classid=736220 AND objid=1 AND objsubid=2
            AND mode='ExclusiveLock' AND granted) THEN
            RAISE EXCEPTION 'Report source protection requires its live preparation'
                USING ERRCODE='23514';
        END IF;
      ELSIF TG_OP='INSERT' AND NEW.parent_kind='facts' THEN
        IF NEW.expires_at IS NOT NULL OR NOT (EXISTS (
            SELECT 1 FROM stewardship_task_run t JOIN stewardship_fact_demand d
                ON d.id=t.domain_request_id
            WHERE t.task_type='report_facts' AND t.state='running'
                AND t.lease_expires_at>clock_timestamp()
                AND d.population_scope='current'
                AND d.requested_source_id=NEW.snapshot_id
                AND d.claimed_generation_id IS NULL
        ) OR EXISTS (
            -- A report email's capture builds its current generation from
            -- the source its inputs recorded, by its live claim (0196,
            -- #2331).
            SELECT 1 FROM stewardship_report_email_preparation p
            JOIN stewardship_task_run t ON t.root_id=p.task_id AND t.state='running'
            WHERE t.task_type='report_email_prepare' AND p.phase='capture'
                AND p.source_id=NEW.snapshot_id
                AND stewardship_report_email_live_v1(p.id,t.id,t.fence,t.worker_id)
        )) OR NOT EXISTS (SELECT 1 FROM pg_locks WHERE pid=pg_backend_pid()
            AND locktype='advisory' AND classid=736220 AND objid=1 AND objsubid=2
            AND mode='ExclusiveLock' AND granted) THEN
            RAISE EXCEPTION 'Worker fact input protection requires its live demand'
                USING ERRCODE='23514';
        END IF;
      ELSE
      IF (
        TG_OP <> 'INSERT' OR NEW.parent_kind <> 'submission' OR NEW.expires_at IS NOT NULL
        OR NOT EXISTS (SELECT 1 FROM pg_locks WHERE pid=pg_backend_pid()
            AND locktype='advisory' AND classid=736220 AND objid=1 AND objsubid=2
            AND mode='ExclusiveLock' AND granted)
        OR NOT (EXISTS (
            SELECT 1 FROM public.stewardship_proposed_change change
            JOIN public.stewardship_submission response ON response.id=change.submission_id
            WHERE response.id=NEW.parent_id
              AND change.execution IN ('pending','conflict','queued','failed')
        ) OR EXISTS (
            SELECT 1 FROM public.stewardship_ministry_request request
            WHERE request.submission_id=NEW.parent_id AND request.entity_kind='member'
              AND request.state IN ('new','assigned','in_progress')
        ) OR EXISTS (
            -- An Updated in ParishSoft change this promotion found
            -- ParishSoft no longer holds (#1749): its conflict check, at
            -- its version and in this snapshot, comes first; the census
            -- guard then moves it to conflict at this pinned snapshot.
            SELECT 1 FROM public.stewardship_proposed_change change
            JOIN public.stewardship_refresh_check k ON k.proposal_id=change.id
                AND k.item_version=change.version AND k.outcome='conflict'
                AND k.snapshot_id=NEW.snapshot_id
            WHERE change.submission_id=NEW.parent_id AND change.execution='published'
        ))
        OR NOT public.stewardship_response_source_owner_v1(NEW.snapshot_id)
    ) THEN
        RAISE EXCEPTION 'Worker source protection requires current response reconciliation'
            USING ERRCODE='23514';
      END IF;
      END IF;
    END IF;
    IF current_user='pk_stewardship_web' THEN
      IF (
        (TG_OP <> 'INSERT' AND OLD.parent_kind <> 'form_baseline') OR
        (TG_OP <> 'DELETE' AND NEW.parent_kind NOT IN ('form_baseline','submission'))
    ) THEN
        RAISE EXCEPTION 'Web source protection is limited to Family forms'
            USING ERRCODE='23514';
    END IF;
    IF TG_OP='INSERT' AND NEW.parent_kind='form_baseline' AND NOT EXISTS (
        SELECT 1 FROM stewardship_family_form_baseline
        WHERE id=NEW.parent_id AND source_id=NEW.snapshot_id AND state='open'
          AND expires_at=NEW.expires_at
    ) THEN
        RAISE EXCEPTION 'Web form protection requires its owned baseline'
            USING ERRCODE='23514';
    END IF;
    IF TG_OP='INSERT' AND NEW.parent_kind='submission' AND NOT EXISTS (
        SELECT 1 FROM stewardship_submission response
        JOIN stewardship_family_form_baseline baseline ON baseline.id=response.baseline_id
        WHERE response.id=NEW.parent_id AND baseline.state='open'
          AND NEW.snapshot_id IN (response.reviewed_source_id,response.validation_source_id)
          AND NEW.expires_at IS NULL
    ) THEN
        RAISE EXCEPTION 'Web response protection requires its final submission'
            USING ERRCODE='23514';
    END IF;
    END IF;
    IF TG_OP='DELETE' THEN
        PERFORM 1 FROM stewardship_source_snapshot WHERE id=OLD.snapshot_id FOR UPDATE;
        RETURN OLD;
    END IF;
    SELECT state, compacted_at INTO snapshot FROM stewardship_source_snapshot WHERE id=NEW.snapshot_id
        FOR UPDATE;
    IF NOT FOUND OR snapshot.state <> 'promoted'
       OR snapshot.compacted_at IS NOT NULL THEN
        RAISE EXCEPTION 'Only reconstructable promoted snapshots can be protected'
            USING ERRCODE='23514';
    END IF;
    RETURN NEW;
END;
$$;

CREATE OR REPLACE FUNCTION public.stewardship_exact_fact_pin_guard_v1() RETURNS trigger
LANGUAGE plpgsql SET search_path TO pg_catalog,public,pg_temp AS $$
BEGIN
    -- A report email's facts (#1786) are pinned to its preparation, with
    -- the snapshot that names them, by its live capture.
    IF current_user='pk_stewardship_worker' AND NEW.parent_kind='digest' THEN
        IF NOT EXISTS(SELECT 1 FROM stewardship_report_email_snapshot s
            WHERE s.preparation_id=NEW.parent_id AND s.fact_set_id=NEW.fact_set_id
              AND stewardship_report_email_live_v1(s.preparation_id,s.run_id,s.fence,s.worker_id)) THEN
            RAISE EXCEPTION 'Report fact protection requires its exact snapshot' USING ERRCODE='23514';
        END IF;
        RETURN NEW;
    END IF;
    IF current_user='pk_stewardship_worker' THEN
        RAISE EXCEPTION 'Worker fact protection is limited to report emails' USING ERRCODE='23514';
    END IF;
    RETURN NEW;
END $$;

CREATE OR REPLACE FUNCTION public.stewardship_fact_runtime_binding_v1() RETURNS trigger
LANGUAGE plpgsql SET search_path TO pg_catalog,public,pg_temp AS $$
DECLARE demand stewardship_fact_demand%ROWTYPE;
        owned_task stewardship_task_run%ROWTYPE;
        exact_request record;
BEGIN
    IF current_user<>'pk_stewardship_worker' THEN RETURN NEW; END IF;
    SELECT * INTO owned_task FROM stewardship_task_run WHERE id=NEW.task_id;
    -- A report email's capture (#1786) builds exactly its recorded inputs:
    -- the generation its snapshot pins counts today's campaign Families
    -- (current), and its Compared with past campaigns block reads a
    -- historical one at the same inputs (0196, #2331).
    IF owned_task.task_type='report_email_prepare' THEN
        SELECT p.* INTO exact_request FROM stewardship_report_email_preparation p
            WHERE p.id=owned_task.domain_request_id AND p.task_id=owned_task.root_id
              AND p.phase='capture';
        -- A send whose inputs were recorded before 0185 (#2202) has no
        -- pledge review watermark; it pinned a generation of watermark 0.
        IF NOT FOUND OR NEW.population_scope NOT IN ('current','historical')
            OR ROW(NEW.campaign_id,NEW.source_id,
            NEW.submission_watermark,NEW.review_watermark,
            NEW.timezone_configuration_id,NEW.through_date)
            IS DISTINCT FROM ROW(exact_request.campaign_id,
                exact_request.source_id,exact_request.submission_watermark,
                coalesce(exact_request.review_watermark,0),
                exact_request.timezone_configuration_id,exact_request.through_date)
            OR NOT stewardship_report_email_live_v1(exact_request.id,
                NEW.task_id,NEW.task_fence,NEW.worker_id) THEN
            RAISE EXCEPTION 'Report builder differs from its recorded inputs' USING ERRCODE='23514';
        END IF;
        IF TG_OP='UPDATE' AND NOT EXISTS(SELECT 1 FROM stewardship_task_run
            WHERE id=OLD.task_id AND root_id=owned_task.root_id)
            AND NOT EXISTS(SELECT 1 FROM stewardship_task_run prior
                WHERE prior.id=OLD.task_id AND prior.task_type IN ('daily_digest_prepare','report_email_prepare')
                  AND NOT EXISTS(SELECT 1 FROM stewardship_task_run active
                    WHERE active.root_id=prior.root_id AND active.state IN ('queued','running','retry_wait','abandoned'))
                  AND NOT EXISTS(SELECT 1 FROM stewardship_fact_demand WHERE claimed_generation_id=OLD.id)) THEN
            RAISE EXCEPTION 'Report recovery cannot replace a recoverable root' USING ERRCODE='23514';
        END IF;
        RETURN NEW;
    END IF;
    SELECT * INTO owned_task FROM stewardship_task_run
        WHERE id=NEW.task_id AND task_type='report_facts';
    SELECT * INTO demand FROM stewardship_fact_demand WHERE id=owned_task.domain_request_id;
    IF NOT FOUND OR demand.campaign_id<>NEW.campaign_id
        OR demand.population_scope<>NEW.population_scope THEN
        RAISE EXCEPTION 'Fact builder is not bound to this demand' USING ERRCODE='23514';
    END IF;
    IF TG_OP='INSERT' THEN
        IF demand.claimed_generation_id IS NOT NULL
            OR ROW(NEW.source_id,NEW.submission_watermark,NEW.review_watermark,
                NEW.timezone_configuration_id,NEW.through_date)
                IS DISTINCT FROM ROW(demand.requested_source_id,demand.requested_submission_watermark,
                    demand.requested_review_watermark,
                    demand.requested_timezone_configuration_id,demand.requested_through_date)
            OR EXISTS(SELECT 1 FROM stewardship_daily_fact_set f
                JOIN stewardship_task_run t ON t.id=f.task_id WHERE t.root_id=owned_task.root_id) THEN
            RAISE EXCEPTION 'Fact allocation differs from its unclaimed window' USING ERRCODE='23514';
        END IF;
    ELSIF demand.claimed_generation_id IS NULL
        AND demand.pending_due_at<=clock_timestamp()
        AND ROW(NEW.source_id,NEW.submission_watermark,NEW.review_watermark,
                NEW.timezone_configuration_id,NEW.through_date)
            IS NOT DISTINCT FROM ROW(demand.requested_source_id,demand.requested_submission_watermark,
                demand.requested_review_watermark,
                demand.requested_timezone_configuration_id,demand.requested_through_date)
        AND EXISTS(SELECT 1 FROM stewardship_task_run prior
            WHERE prior.id=OLD.task_id AND prior.task_type IN ('daily_digest_prepare','report_email_prepare')
              AND NOT EXISTS(SELECT 1 FROM stewardship_task_run active
                WHERE active.root_id=prior.root_id AND active.state='running'
                  AND active.lease_expires_at>clock_timestamp())
              AND NOT EXISTS(SELECT 1 FROM stewardship_fact_demand WHERE claimed_generation_id=OLD.id)) THEN
        -- Exact work none of whose runs holds a live lease (ended, waiting
        -- out a retry, queued again, or crashed; 0230, #3064) may be adopted
        -- into a new ordinary window. The normal demand guard then freezes
        -- this exact key and live fence.
        RETURN NEW;
    ELSIF demand.claimed_generation_id IS DISTINCT FROM NEW.id
        OR NOT EXISTS(SELECT 1 FROM stewardship_task_run WHERE id=OLD.task_id AND root_id=owned_task.root_id) THEN
        RAISE EXCEPTION 'Fact mutation differs from its frozen root' USING ERRCODE='23514';
    END IF;
    RETURN NEW;
END $$;

CREATE OR REPLACE FUNCTION public.stewardship_fact_input_pin_commit_v1() RETURNS trigger
LANGUAGE plpgsql SET search_path TO pg_catalog,public,pg_temp AS $$
BEGIN
    IF current_user='pk_stewardship_worker' AND NEW.parent_kind='facts'
        AND NOT EXISTS(SELECT 1 FROM stewardship_daily_fact_set f
            JOIN stewardship_task_run t ON t.id=f.task_id
            WHERE f.id=NEW.parent_id AND f.source_id=NEW.snapshot_id
                AND f.population_scope='current' AND f.state='building'
                AND t.task_type IN ('report_facts','report_email_prepare')
                AND stewardship_fact_live(f.task_id,f.task_fence,f.worker_id)) THEN
        RAISE EXCEPTION 'Worker fact input pin requires its exact retained builder'
            USING ERRCODE='23514';
    END IF;
    RETURN NULL;
END $$;

CREATE OR REPLACE FUNCTION public.stewardship_fact_disposable(identifier uuid) RETURNS boolean
    LANGUAGE sql
    AS $$
    SELECT EXISTS(SELECT 1 FROM stewardship_daily_fact_set old
        JOIN stewardship_daily_fact_set newer ON newer.campaign_id=old.campaign_id
            AND newer.population_scope=old.population_scope AND newer.state='ready'
            AND newer.id<>old.id AND newer.created_at>=old.created_at
            AND newer.source_generation>=old.source_generation
            AND newer.submission_watermark>=old.submission_watermark
            -- A newer pledge review watermark too (0185, #2202).
            AND newer.review_watermark>=old.review_watermark
            AND ((newer.timezone_configuration_id=old.timezone_configuration_id
                    AND newer.through_date>=old.through_date)
                OR (newer.timezone_configuration_id<>old.timezone_configuration_id
                    AND EXISTS (SELECT 1 FROM public.stewardship_campaign c
                        WHERE c.id=newer.campaign_id
                            AND c.active_configuration_id=newer.timezone_configuration_id)))
        WHERE old.id=identifier AND old.state='ready')
    AND NOT EXISTS(SELECT 1 FROM stewardship_fact_pointer WHERE fact_set_id=identifier)
    AND NOT EXISTS(SELECT 1 FROM stewardship_fact_verification_request r
        JOIN stewardship_task_run t ON t.root_id=r.task_id
        WHERE r.fact_set_id=identifier
            AND t.state IN ('queued','running','retry_wait','abandoned'))
    AND NOT EXISTS(SELECT 1 FROM stewardship_fact_pin WHERE fact_set_id=identifier)
    -- An export still linked to the generation keeps it; an ended export's
    -- discard clears the link (#1398), so only those go.
    AND NOT EXISTS(SELECT 1 FROM stewardship_export_request WHERE fact_set_id=identifier)
    AND NOT EXISTS(SELECT 1 FROM stewardship_report_email_snapshot r WHERE r.fact_set_id=identifier)
    AND NOT EXISTS(SELECT 1 FROM stewardship_daily_digest_snapshot r
        JOIN stewardship_daily_fact_set f ON f.id=identifier
        WHERE ROW(r.campaign_id,r.population_scope,r.source_id,r.submission_watermark,
                r.timezone_configuration_id,r.through_date)=
            ROW(f.campaign_id,f.population_scope,f.source_id,f.submission_watermark,
                f.timezone_configuration_id,f.through_date))
    AND NOT EXISTS(SELECT 1 FROM stewardship_fact_demand
        WHERE claimed_generation_id=identifier);
$$;

CREATE OR REPLACE FUNCTION public.stewardship_export_immutable_v1() RETURNS trigger
LANGUAGE plpgsql SET search_path TO pg_catalog,public,pg_temp AS $$
BEGIN
    -- The one admitted change (#1398, migration 0109): once an ended
    -- export's saved data is discarded, its discard, run as the schema
    -- owner, clears the request's link to the fact generation it used, so
    -- fact compaction may remove it.
    IF TG_OP='UPDATE'
       AND TG_TABLE_NAME='stewardship_export_request'
       AND to_jsonb(OLD)->>'fact_set_id' IS NOT NULL
       AND to_jsonb(NEW)->'fact_set_id'='null'::jsonb
       AND to_jsonb(NEW)-'fact_set_id'=to_jsonb(OLD)-'fact_set_id'
       AND pg_has_role(current_user,(SELECT relowner FROM pg_class WHERE oid=TG_RELID),'USAGE')
       AND EXISTS(SELECT 1 FROM stewardship_export_discard d
           WHERE d.request_id=(to_jsonb(OLD)->>'id')::uuid) THEN
        RETURN NEW;
    END IF;
    -- A Testing export's records go with their request at go-live
    -- (stewardship_testing_export_purge_v1, 0237).
    IF TG_OP='DELETE' AND stewardship_export_record_purged_v1(TG_TABLE_NAME,to_jsonb(OLD)) THEN
        RETURN OLD;
    END IF;
    RAISE EXCEPTION 'Export history is immutable' USING ERRCODE = '23514';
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
        inputs_valid boolean:=false;
BEGIN
    PERFORM stewardship_export_campaign_lock_v1(NEW.campaign_id,false);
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
       OR NOT EXISTS(SELECT 1 FROM stewardship_system_configuration
           WHERE active_configuration_id=NEW.configuration_id)
       OR current_user='pk_stewardship_worker'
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

CREATE OR REPLACE FUNCTION public.stewardship_participation_export_summary_v1() RETURNS trigger
LANGUAGE plpgsql SET search_path TO pg_catalog,public,pg_temp AS $$
BEGIN
    IF NEW.report='participation'
       AND NOT EXISTS(SELECT 1 FROM stewardship_participation_export_snapshot s
           WHERE s.request_id=NEW.id AND s.campaign_id=NEW.campaign_id
             AND s.actor_id=NEW.requester_id)
    THEN RAISE EXCEPTION 'Participation export requires its Summary capture' USING ERRCODE='23514'; END IF;
    RETURN NULL;
END $$;

CREATE OR REPLACE FUNCTION public.stewardship_export_discard_batch_v1(batch integer, by_deploy boolean)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER
SET search_path TO pg_catalog,public,pg_temp AS $$
DECLARE identifier uuid; done integer:=0; skipped integer:=0;
BEGIN
    IF batch IS NULL OR batch NOT BETWEEN 1 AND 1000 THEN
        RAISE EXCEPTION 'A discard batch is 1 to 1000 exports' USING ERRCODE='22023';
    END IF;
    FOR identifier IN SELECT r.id FROM stewardship_export_request r
        WHERE NOT EXISTS(SELECT 1 FROM stewardship_export_discard d WHERE d.request_id=r.id)
          AND r.created_at<=clock_timestamp()-interval '15 minutes'
          AND coalesce(stewardship_export_ended_v1(r.id),false)
        ORDER BY random() LIMIT batch
    LOOP
        BEGIN
            PERFORM stewardship_export_discard_v1(identifier,by_deploy);
            done:=done+1;
        EXCEPTION
            WHEN lock_not_available OR query_canceled THEN RAISE;
            WHEN others THEN skipped:=skipped+1;
        END;
    END LOOP;
    -- Skips are a WARNING in the operational log (the System logs page),
    -- not only in the server's: what failed, how many, and that it retries.
    IF skipped>0 THEN
        INSERT INTO stewardship_operational_log(id,correlation_id,event,level,schema,context)
        VALUES (gen_random_uuid(),gen_random_uuid(),'task_failed','WARNING','failure',
            jsonb_build_object('failure','export_discard','count',skipped,'outcome','retry'));
    END IF;
    RETURN jsonb_build_object('discarded',done,'skipped',skipped);
END $$;

CREATE OR REPLACE FUNCTION public.stewardship_export_discard_due_v1(batch integer)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER
SET search_path TO pg_catalog,public,pg_temp AS $$
BEGIN
    IF batch=0 THEN
        RETURN jsonb_build_object('pending',
            EXISTS(SELECT 1 FROM stewardship_export_request r
                WHERE NOT EXISTS(SELECT 1 FROM stewardship_export_discard d WHERE d.request_id=r.id)
                  AND r.created_at<=clock_timestamp()-interval '15 minutes'
                  AND coalesce(stewardship_export_ended_v1(r.id),false)));
    END IF;
    RETURN stewardship_export_discard_batch_v1(batch,false);
END $$;

CREATE OR REPLACE FUNCTION public.stewardship_task_type_creators_v1(task_type text) RETURNS text[]
    LANGUAGE sql IMMUTABLE STRICT
    SET search_path TO 'pg_catalog', 'public', 'pg_temp'
    AS $$ SELECT CASE task_type
        -- The logins whose code creates each type, by enqueue or explicit
        -- retry (tests/stewardship/test_task_creators.py pins every call
        -- site). NULL is an unknown type.
        WHEN 'activation_catchup' THEN ARRAY['pk_stewardship_web']
        WHEN 'automation_maintenance' THEN ARRAY['pk_stewardship_scheduler']
        WHEN 'branding_cleanup' THEN ARRAY['pk_stewardship_scheduler']
        WHEN 'campaign_boundary' THEN ARRAY['pk_stewardship_scheduler']
        WHEN 'campaign_mail_test' THEN ARRAY['pk_stewardship_web']
        WHEN 'census_publication' THEN ARRAY['pk_stewardship_web']
        WHEN 'census_publication_preflight' THEN ARRAY['pk_stewardship_web']
        WHEN 'family_address_retry' THEN ARRAY[]::text[]
        WHEN 'family_mail_prepare' THEN ARRAY['pk_stewardship_scheduler','pk_stewardship_web']
        WHEN 'family_mail_test' THEN ARRAY['pk_stewardship_web']
        WHEN 'leader_email_prepare' THEN ARRAY['pk_stewardship_scheduler']
        WHEN 'operational_collect' THEN ARRAY['pk_stewardship_scheduler']
        WHEN 'operational_prepare' THEN ARRAY['pk_stewardship_scheduler']
        WHEN 'operational_slack' THEN ARRAY['pk_stewardship_scheduler']
        WHEN 'outbox_delivery' THEN ARRAY['pk_stewardship_web','pk_stewardship_worker']
        WHEN 'production_cleanup' THEN ARRAY['pk_stewardship_web']
        WHEN 'production_token_cleanup' THEN ARRAY['pk_stewardship_scheduler','pk_stewardship_web']
        WHEN 'production_tokens' THEN ARRAY['pk_stewardship_scheduler','pk_stewardship_web']
        WHEN 'report_email_finalize' THEN ARRAY['pk_stewardship_scheduler','pk_stewardship_web']
        WHEN 'report_email_prepare' THEN ARRAY['pk_stewardship_scheduler','pk_stewardship_web']
        WHEN 'report_email_test' THEN ARRAY['pk_stewardship_web']
        WHEN 'report_export' THEN ARRAY['pk_stewardship_web']
        WHEN 'report_export_cleanup' THEN ARRAY['pk_stewardship_scheduler','pk_stewardship_web']
        WHEN 'report_fact_verification' THEN ARRAY['pk_stewardship_scheduler']
        WHEN 'report_facts' THEN ARRAY['pk_stewardship_scheduler']
        WHEN 'security_prepare' THEN ARRAY['pk_stewardship_scheduler']
        WHEN 'setup_finalize' THEN ARRAY['pk_stewardship_scheduler','pk_stewardship_web']
        WHEN 'setup_mail_test' THEN ARRAY['pk_stewardship_web']
        WHEN 'setup_source_cleanup' THEN ARRAY['pk_stewardship_scheduler']
        WHEN 'setup_source_load' THEN ARRAY['pk_stewardship_web']
        WHEN 'source_refresh' THEN ARRAY['pk_stewardship_scheduler','pk_stewardship_web','pk_stewardship_worker']
    END $$;

CREATE OR REPLACE FUNCTION public.stewardship_task_type_login_v1(task_type text) RETURNS text
    LANGUAGE sql IMMUTABLE STRICT
    SET search_path TO 'pg_catalog', 'public', 'pg_temp'
    AS $$ SELECT CASE
        -- The login whose compiled registry executes each task type
        -- (runtime_background.py): general-queue types run in the worker,
        -- mail-queue types in mail dispatch. NULL is an unknown type.
        WHEN task_type IN (
            'activation_catchup',
            'automation_maintenance',
            'branding_cleanup',
            'campaign_boundary',
            'census_publication',
            'census_publication_preflight',
            'family_mail_prepare',
            'family_mail_test',
            'leader_email_prepare',
            'operational_collect',
            'operational_prepare',
            'operational_slack',
            'production_cleanup',
            'production_token_cleanup',
            'production_tokens',
            'report_email_finalize',
            'report_email_prepare',
            'report_email_test',
            'report_export',
            'report_export_cleanup',
            'report_fact_verification',
            'report_facts',
            'security_prepare',
            'setup_finalize',
            'setup_source_cleanup',
            'setup_source_load',
            'source_refresh')
        THEN 'pk_stewardship_worker'
        WHEN task_type IN (
            'campaign_mail_test',
            'family_address_retry',
            'outbox_delivery',
            'setup_mail_test')
        THEN 'pk_stewardship_mail_dispatch'
    END $$;

-- The source pins that only this export made. Left alone, each would keep its
-- old ParishSoft snapshot for good.
DROP TRIGGER IF EXISTS exact_source_pin_retained ON public.stewardship_source_pin;
DELETE FROM public.stewardship_source_pin WHERE parent_kind='report';

-- Its discard records. A discard is never changed or removed, so its trigger
-- is off for this one statement, inside this transaction.
ALTER TABLE public.stewardship_export_discard DISABLE TRIGGER export_immutable;
DELETE FROM public.stewardship_export_discard WHERE request_id IS NULL;
ALTER TABLE public.stewardship_export_discard ENABLE TRIGGER export_immutable;
ALTER TABLE public.stewardship_export_discard DROP CONSTRAINT export_discard_one_request;
ALTER TABLE public.stewardship_export_discard DROP COLUMN exact_request_id;
ALTER TABLE public.stewardship_export_discard ALTER COLUMN request_id SET NOT NULL;

-- Without CASCADE, so anything unknown that depends on a table stops this.
DROP TABLE public.stewardship_exact_export_resolution;
DROP TABLE public.stewardship_exact_export_cancel;
DROP TABLE public.stewardship_exact_export_request;

-- IF EXISTS: a fresh install's baseline no longer has all of them.
DROP FUNCTION IF EXISTS public.stewardship_exact_matches_v1(uuid,uuid);
DROP FUNCTION IF EXISTS public.stewardship_exact_claimable_v1(uuid);
DROP FUNCTION IF EXISTS public.stewardship_exact_priority_v1(uuid,text);
DROP FUNCTION IF EXISTS public.stewardship_exact_request_guard_v1();
DROP FUNCTION IF EXISTS public.stewardship_exact_request_commit_v1();
DROP FUNCTION IF EXISTS public.stewardship_exact_cancel_guard_v1();
DROP FUNCTION IF EXISTS public.stewardship_exact_resolution_guard_v1();
DROP FUNCTION IF EXISTS public.stewardship_exact_resolution_commit_v1();
DROP FUNCTION IF EXISTS public.stewardship_exact_handoff_v1(uuid,boolean);
DROP FUNCTION IF EXISTS public.stewardship_exact_source_pin_guard_v1();
DROP FUNCTION IF EXISTS public.stewardship_exact_export_ended_v1(uuid);
DROP FUNCTION IF EXISTS public.stewardship_exact_export_discard_v1(uuid,boolean);

-- The worker made one export request: the one a finished calculation handed on.
DO $revoke$
BEGIN
    IF EXISTS(SELECT 1 FROM pg_roles WHERE rolname='pk_stewardship_worker') THEN
        REVOKE INSERT ON public.stewardship_export_request FROM pk_stewardship_worker;
    END IF;
END
$revoke$;

-- Refuse to commit unless all of it is as declared.
DO $check$
DECLARE part record;
BEGIN
    IF EXISTS(SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
            WHERE n.nspname='public' AND c.relname ~ '^stewardship_exact_export_')
       OR EXISTS(SELECT 1 FROM pg_attribute WHERE attrelid='public.stewardship_export_discard'::regclass
            AND attname='exact_request_id' AND NOT attisdropped)
       OR NOT EXISTS(SELECT 1 FROM pg_attribute WHERE attrelid='public.stewardship_export_discard'::regclass
            AND attname='request_id' AND attnotnull)
       OR EXISTS(SELECT 1 FROM public.stewardship_source_pin WHERE parent_kind='report') THEN
        RAISE EXCEPTION 'Migration 0271: a record of the latest-data export is left';
    END IF;
    -- Also proves that no replaced function has an older body.
    FOR part IN SELECT p.proname FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
        WHERE n.nspname='public' AND (p.prosrc ~ 'exact_export|exact_request_id|stewardship_exact_'
            OR p.proname ~ '^stewardship_exact_' AND p.proname<>'stewardship_exact_fact_pin_guard_v1')
    LOOP
        RAISE EXCEPTION 'Migration 0271: % still belongs to the latest-data export', part.proname;
    END LOOP;
    -- What each guard on the path of a Family form, a report email, a figures
    -- update or an ordinary export must keep.
    FOR part IN SELECT * FROM (VALUES
        ('stewardship_source_pin_guard','NEW.parent_kind NOT IN (''form_baseline'',''submission''))'),
        ('stewardship_source_pin_guard','WHERE id=NEW.parent_id AND source_id=NEW.snapshot_id AND state=''open'''),
        ('stewardship_source_pin_guard','AND NEW.snapshot_id IN (response.reviewed_source_id,response.validation_source_id)'),
        ('stewardship_source_pin_guard','WHERE p.id=NEW.parent_id AND p.phase=''inputs'' AND p.source_id IS NULL'),
        ('stewardship_source_pin_guard','WHERE t.task_type=''report_facts'' AND t.state=''running'''),
        ('stewardship_source_pin_guard','WHERE t.task_type=''report_email_prepare'' AND p.phase=''capture'''),
        ('stewardship_exact_fact_pin_guard_v1','stewardship_report_email_live_v1(s.preparation_id,s.run_id,s.fence,s.worker_id)'),
        ('stewardship_exact_fact_pin_guard_v1','IF current_user=''pk_stewardship_worker'' THEN'),
        ('stewardship_fact_runtime_binding_v1','stewardship_report_email_live_v1(exact_request.id'),
        ('stewardship_fact_runtime_binding_v1','AND active.lease_expires_at>clock_timestamp())'),
        ('stewardship_fact_input_pin_commit_v1','(''report_facts'',''report_email_prepare'')'),
        ('stewardship_fact_disposable','stewardship_export_request WHERE fact_set_id=identifier'),
        ('stewardship_export_immutable_v1','WHERE d.request_id=(to_jsonb(OLD)->>''id'')::uuid)'),
        ('stewardship_export_request_guard_v1','OR current_user=''pk_stewardship_worker'''),
        ('stewardship_participation_export_summary_v1','WHERE s.request_id=NEW.id AND s.campaign_id=NEW.campaign_id'),
        ('stewardship_export_discard_batch_v1','PERFORM stewardship_export_discard_v1(identifier,by_deploy)')
        ) v(name,words)
    LOOP
        IF NOT EXISTS(SELECT 1 FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
            WHERE n.nspname='public' AND p.proname=part.name AND strpos(p.prosrc,part.words)>0) THEN
            RAISE EXCEPTION 'Migration 0271: % is not installed as declared', part.name;
        END IF;
    END LOOP;
    IF (SELECT count(*) FROM pg_trigger t WHERE t.tgenabled='O' AND (t.tgrelid,t.tgname,t.tgfoid) IN (
            ('public.stewardship_source_pin'::regclass,'source_pin_guard',
                'public.stewardship_source_pin_guard()'::regprocedure),
            ('public.stewardship_fact_pin'::regclass,'exact_fact_pin_insert',
                'public.stewardship_exact_fact_pin_guard_v1()'::regprocedure),
            ('public.stewardship_export_discard'::regclass,'export_immutable',
                'public.stewardship_export_immutable_v1()'::regprocedure)))<>3 THEN
        RAISE EXCEPTION 'Migration 0271: a guard trigger is missing or off';
    END IF;
    IF (SELECT count(*) FROM pg_proc p WHERE p.prosecdef
            AND p.oid IN ('public.stewardship_export_discard_batch_v1(integer,boolean)'::regprocedure,
                'public.stewardship_export_discard_due_v1(integer)'::regprocedure)
            AND p.proowner=(SELECT relowner FROM pg_class WHERE oid='public.stewardship_export_discard'::regclass)
            AND NOT has_function_privilege('public',p.oid,'EXECUTE'))<>2 THEN
        RAISE EXCEPTION 'Migration 0271: a discard function lost its owner''s rights or is open to PUBLIC';
    END IF;
    IF (SELECT count(*)||':'||coalesce(string_agg(p.proname||'='||coalesce(p.proacl::text,'default')
                ||'/'||coalesce((SELECT array_agg(c ORDER BY c) FROM unnest(p.proconfig) c)::text,'')
                ||'/'||p.proowner::regrole::text||'/'||p.prosecdef::text,';'
            ORDER BY p.proname),'')
        FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
        WHERE n.nspname='public'
          AND p.proname=ANY(current_setting('stewardship.migration_0271_functions')::name[]))
        IS DISTINCT FROM current_setting('stewardship.migration_0271_acl')
       OR current_setting('stewardship.migration_0271_acl') NOT LIKE '13:%' THEN
        RAISE EXCEPTION 'Migration 0271: a replaced function''s owner, grants or settings changed';
    END IF;
    IF EXISTS(SELECT 1 FROM pg_roles WHERE rolname='pk_stewardship_worker')
       AND has_any_column_privilege('pk_stewardship_worker','public.stewardship_export_request','INSERT') THEN
        RAISE EXCEPTION 'Migration 0271: the worker can still create an export';
    END IF;
END
$check$;
