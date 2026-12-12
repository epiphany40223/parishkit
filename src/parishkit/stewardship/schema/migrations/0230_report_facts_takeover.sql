-- Frozen forward migration file 0230 (the repository-wide file sequence):
-- an ordinary report-facts build may take over an exact generation whose
-- owner holds no live lease (#3064; reports spec "Participation fact
-- materialization"). This file is installed by the Django migration that
-- names it in FROZEN_SQL and must never change once released;
-- tests/stewardship/test_schema_migration_files.py pins its digest and
-- checks that its copy of the replaced function equals the fresh-install
-- baseline's (schema/report_facts.sql). Reversing needs its own forward
-- migration.
--
-- A report_facts claim could adopt an exact export's or report email's
-- building generation only once the owner's task root had no nonterminal
-- run at all. An owner parked in retry_wait, queued again, or crashed and
-- waiting for recovery builds nothing, yet it kept the ordinary window
-- unclaimable until report_facts used up its attempts and opened a
-- Background task failed incident. This file replaces
--   stewardship_fact_runtime_binding_v1   the report_facts adoption branch
--       admits an exact owner none of whose runs is running with a lease
--       that expires after clock_timestamp()
-- with 0196's body otherwise unchanged: the same three owner types, the
-- same unclaimed, due and exactly requested window, and no demand that
-- already claims the generation. The exact and report email branches,
-- which take a generation from another exact owner, keep their terminal
-- rule. stewardship_fact_set_guard still refuses to replace a live
-- owner's fence, and every chunk still rechecks the builder's live lease,
-- so a former owner's process can write no more rows. The function stays
-- SECURITY INVOKER with its pinned search_path, so no ALTER follows, and
-- CREATE OR REPLACE keeps its grants. reports/demand.py (claim_rebuild)
-- applies the same rule. The file ends with a DO block that refuses to
-- commit unless it is installed as declared.
SET LOCAL check_function_bodies = false;
SET LOCAL search_path = public;

-- The replaced function's grants and settings before the replacement,
-- compared in the DO block. A transaction-local setting holds them, not a
-- temporary table: the migration login has no TEMP privilege.
SELECT set_config('stewardship.migration_0230_acl', (
    SELECT count(*)||':'||coalesce(string_agg(p.proname||'='||coalesce(p.proacl::text,'default')
            ||'/'||coalesce((SELECT array_agg(c ORDER BY c) FROM unnest(p.proconfig) c)::text,'')
            ||'/'||p.proowner::regrole::text||'/'||p.prosecdef::text,';'
        ORDER BY p.proname),'')
    FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
    WHERE n.nspname='public' AND p.proname='stewardship_fact_runtime_binding_v1'), true);

-- stewardship_fact_runtime_binding_v1, 0196_report_email_population.sql's
-- body with the lease rule (that baseline copy is schema/report_facts.sql's).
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
                WHERE prior.id=OLD.task_id AND prior.task_type IN ('report_exact_export','daily_digest_prepare','report_email_prepare')
                  AND NOT EXISTS(SELECT 1 FROM stewardship_task_run active
                    WHERE active.root_id=prior.root_id AND active.state IN ('queued','running','retry_wait','abandoned'))
                  AND NOT EXISTS(SELECT 1 FROM stewardship_fact_demand WHERE claimed_generation_id=OLD.id)) THEN
            RAISE EXCEPTION 'Report recovery cannot replace a recoverable root' USING ERRCODE='23514';
        END IF;
        RETURN NEW;
    END IF;
    IF owned_task.task_type='report_exact_export' THEN
        SELECT * INTO exact_request FROM stewardship_exact_export_request
            WHERE id=owned_task.domain_request_id AND task_id=owned_task.root_id;
        IF NOT FOUND OR ROW(NEW.campaign_id,NEW.population_scope,NEW.source_id,
            NEW.submission_watermark,NEW.review_watermark,
            NEW.timezone_configuration_id,NEW.through_date)
            IS DISTINCT FROM ROW(exact_request.campaign_id,exact_request.population_scope,
                exact_request.source_id,exact_request.submission_watermark,
                exact_request.review_watermark,
                exact_request.timezone_configuration_id,exact_request.through_date)
            OR NOT stewardship_export_authorized_v1(exact_request.requester_id)
            OR NOT stewardship_export_admitted_v1(exact_request.campaign_id,true)
            OR EXISTS(SELECT 1 FROM stewardship_exact_export_cancel WHERE request_id=exact_request.id)
            OR EXISTS(SELECT 1 FROM stewardship_exact_export_resolution WHERE request_id=exact_request.id) THEN
            RAISE EXCEPTION 'Exact builder differs from its admitted frozen request' USING ERRCODE='23514';
        END IF;
        IF TG_OP='UPDATE' AND NOT EXISTS(SELECT 1 FROM stewardship_task_run
            WHERE id=OLD.task_id AND root_id=owned_task.root_id)
            AND NOT EXISTS(SELECT 1 FROM stewardship_task_run prior
                WHERE prior.id=OLD.task_id AND prior.task_type IN ('report_exact_export','daily_digest_prepare','report_email_prepare')
                  AND NOT EXISTS(SELECT 1 FROM stewardship_task_run active
                    WHERE active.root_id=prior.root_id AND active.state IN ('queued','running','retry_wait','abandoned'))
                  AND NOT EXISTS(SELECT 1 FROM stewardship_fact_demand WHERE claimed_generation_id=OLD.id)) THEN
            RAISE EXCEPTION 'Exact recovery cannot replace a recoverable root' USING ERRCODE='23514';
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
            WHERE prior.id=OLD.task_id AND prior.task_type IN ('report_exact_export','daily_digest_prepare','report_email_prepare')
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

DO $check$
DECLARE body text;
BEGIN
    SELECT p.prosrc INTO body FROM pg_proc p
        WHERE p.oid=to_regprocedure('public.stewardship_fact_runtime_binding_v1()')
          AND NOT p.prosecdef
          AND p.proconfig=ARRAY['search_path=pg_catalog, public, pg_temp'];
    -- The adoption branch names the lease rule once; the exact and report
    -- email branches keep their two terminal rules; 0185's and 0196's
    -- rules stay.
    IF body IS NULL
       OR (length(body)-length(replace(body,
            'AND active.state=''running''','')))<>length('AND active.state=''running''')
       OR (length(body)-length(replace(body,
            'AND active.lease_expires_at>clock_timestamp())','')))
          <>length('AND active.lease_expires_at>clock_timestamp())')
       OR (length(body)-length(replace(body,
            'active.state IN (''queued'',''running'',''retry_wait'',''abandoned'')','')))
          <>2*length('active.state IN (''queued'',''running'',''retry_wait'',''abandoned'')')
       OR strpos(body, '-- Exact work none of whose runs holds a live lease')=0
       OR strpos(body, 'IF NOT FOUND OR NEW.population_scope NOT IN (''current'',''historical'')')=0
       OR strpos(body, 'demand.requested_review_watermark')=0 THEN
        RAISE EXCEPTION 'Migration 0230: stewardship_fact_runtime_binding_v1 lacks the report_facts lease rule';
    END IF;
    IF current_setting('stewardship.migration_0230_acl', true) IS DISTINCT FROM (
           SELECT count(*)||':'||coalesce(string_agg(p.proname||'='||coalesce(p.proacl::text,'default')
                   ||'/'||coalesce((SELECT array_agg(c ORDER BY c) FROM unnest(p.proconfig) c)::text,'')
                   ||'/'||p.proowner::regrole::text||'/'||p.prosecdef::text,';'
               ORDER BY p.proname),'')
           FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
           WHERE n.nspname='public' AND p.proname='stewardship_fact_runtime_binding_v1') THEN
        RAISE EXCEPTION 'Migration 0230: stewardship_fact_runtime_binding_v1 lost or changed its owner, grants or settings';
    END IF;
END
$check$;
