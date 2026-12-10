-- Frozen forward migration file 0224 (the repository-wide file sequence):
-- the Response dashboard export's Summary carries the Not attached to a
-- current Family line (#2922; reports spec "Participation graph"). This
-- file is installed by the Django migration that names it in FROZEN_SQL and
-- must never change once released; tests/stewardship/test_schema_migration_files.py
-- pins its digest. Reversing needs its own forward migration.
--
-- With giving enabled the page's Population row gains a fifth tile, the
-- pledges of last year's funds and period that no current Family holds,
-- and the export carries all the data on the page, so its Summary capture
-- gains that row. 0142's capture guard admits exactly 2 or 4 Population
-- rows, so this file replaces
--   stewardship_participation_export_capture_v1   the Population row count
--                                                 admits 2, 4 or 5
-- with 0142's body otherwise unchanged. Four stays admitted, so a request
-- made by a web process still running the earlier release (during the
-- upgrade) is not refused; the file's renderer reads any number of rows.
-- The function is created by 0142 (migration-owned, no baseline copy). It
-- stays SECURITY INVOKER with its pinned search_path, so no ALTER follows,
-- CREATE OR REPLACE keeps its grants and its trigger. No stored capture
-- changes. The file ends with a DO block that refuses to commit unless it
-- is installed as declared.
SET LOCAL check_function_bodies = false;
SET LOCAL search_path = public;

-- The replaced function's grants before the replacement, compared in the DO
-- block. A transaction-local setting holds them, not a temporary table: the
-- migration login has no TEMP privilege.
SELECT set_config('stewardship.migration_0224_acl', (
    SELECT string_agg(p.proname||'='||coalesce(p.proacl::text,'default'), ';' ORDER BY p.proname)
    FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
    WHERE n.nspname='public' AND p.proname='stewardship_participation_export_capture_v1'), true);

-- stewardship_participation_export_capture_v1, 0142's body with the
-- Population row count widened (its comment says why).
CREATE OR REPLACE FUNCTION public.stewardship_participation_export_capture_v1() RETURNS trigger
LANGUAGE plpgsql SET search_path TO pg_catalog,public,pg_temp AS $$
DECLARE request stewardship_export_request%ROWTYPE;
BEGIN
    IF TG_OP='UPDATE' AND stewardship_export_capture_cleared_v1(
           TG_RELID,to_jsonb(OLD),to_jsonb(NEW)) THEN
        RETURN NEW;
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
           IS DISTINCT FROM ARRAY['observed_at','population','stages']
       OR jsonb_typeof(NEW.document->'observed_at') IS DISTINCT FROM 'string'
       OR NEW.document->>'observed_at'
           !~ '^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(\.[0-9]{1,6})?(Z|[+-][0-9]{2}:[0-9]{2})$'
       OR jsonb_typeof(NEW.document->'population') IS DISTINCT FROM 'array'
       OR jsonb_typeof(NEW.document->'stages') IS DISTINCT FROM 'array'
       -- Two tiles, or with giving four (before #2922) or five (with the
       -- Not attached to a current Family line); one tile per funnel stage.
       OR jsonb_array_length(NEW.document->'population') NOT IN (2,4,5)
       OR jsonb_array_length(NEW.document->'stages') NOT BETWEEN 1 AND 8
       OR octet_length(NEW.document::text)>16384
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

-- Refuse to commit unless the widened guard is installed: 0142's body (two
-- or four rows only) is refused, the function is still the trigger's,
-- still SECURITY INVOKER with its pinned search_path, and its grants are
-- unchanged. No temporary objects: the migration login has no TEMP grant.
DO $check$
BEGIN
    IF NOT EXISTS(SELECT 1 FROM pg_proc p
        WHERE p.pronamespace='public'::regnamespace
          AND p.proname='stewardship_participation_export_capture_v1'
          AND NOT p.prosecdef
          AND p.proconfig=ARRAY['search_path=pg_catalog, public, pg_temp']
          AND position('jsonb_array_length(NEW.document->''population'') NOT IN (2,4,5)'
              IN p.prosrc)>0
          AND position('NOT IN (2,4)' IN p.prosrc)=0
          AND position('Invalid participation export summary' IN p.prosrc)>0) THEN
        RAISE EXCEPTION 'Migration 0224: stewardship_participation_export_capture_v1 does not admit the Not attached to a current Family row';
    END IF;
    IF NOT EXISTS(SELECT 1 FROM pg_trigger t JOIN pg_proc p ON p.oid=t.tgfoid
        WHERE t.tgrelid='public.stewardship_participation_export_snapshot'::regclass
          AND t.tgname='participation_export_capture' AND t.tgenabled='O'
          AND NOT t.tgisinternal AND t.tgtype=31
          AND p.proname='stewardship_participation_export_capture_v1') THEN
        RAISE EXCEPTION 'Migration 0224: the participation capture guard is not installed';
    END IF;
    IF current_setting('stewardship.migration_0224_acl', true) IS DISTINCT FROM (
           SELECT string_agg(p.proname||'='||coalesce(p.proacl::text,'default'), ';' ORDER BY p.proname)
           FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
           WHERE n.nspname='public' AND p.proname='stewardship_participation_export_capture_v1') THEN
        RAISE EXCEPTION 'Migration 0224: stewardship_participation_export_capture_v1 lost or changed its grants';
    END IF;
END
$check$;
