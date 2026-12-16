-- Frozen forward migration file 0241 (the repository-wide file sequence):
-- a campaign's commitment period may start before, during or after the
-- campaign (#3256; data spec, "Commitment period"). This file is installed
-- by the Django migration that names it in FROZEN_SQL and must never change
-- once released; tests/stewardship/test_schema_migration_files.py pins its
-- digest and checks that its copy of the replaced function equals the
-- fresh-install baseline's (schema/functions.sql). Reversing needs its own
-- forward migration.
--
-- A parish may pledge for the calendar year and run its campaign in that
-- year's first weeks. The guard on each stored campaign and schedule row
-- refused a period that overlaps the campaign unless the retired overlap
-- confirmation was stored as true, which no page can do any more (#2293).
-- This file therefore replaces
--   stewardship_campaign_projection_v1   without that one check
-- with 0161's body otherwise unchanged (its one containment operator now
-- names pg_catalog's, as every file after 0178 must). Each period must
-- still be exactly one year long. The stored overlap_confirmed key stays in
-- the configuration and is no longer read. It stays SECURITY INVOKER with
-- its pinned search_path, so no ALTER follows, and CREATE OR REPLACE keeps
-- its owner and grants. Nothing is migrated: every stored row passed the
-- stricter check. The file ends with a DO block that refuses to commit
-- unless it is installed as declared.
SET LOCAL check_function_bodies = false;
SET LOCAL search_path = public;

-- The replaced function's owner, grants, settings and definer flag before
-- the replacement, compared in the DO block. A transaction-local setting
-- holds them, not a temporary table: the migration login has no TEMP
-- privilege.
SELECT set_config('stewardship.migration_0241_acl', (
    SELECT string_agg(p.proowner||'/'||coalesce(p.proacl::text,'default')
        ||'/'||p.prosecdef::text||'/'||coalesce(p.proconfig::text,''),';')
    FROM pg_proc p
    WHERE p.pronamespace='public'::regnamespace
      AND p.proname='stewardship_campaign_projection_v1'), true);

CREATE OR REPLACE FUNCTION public.stewardship_campaign_projection_v1() RETURNS trigger
    LANGUAGE plpgsql
    SET search_path TO 'pg_catalog', 'public', 'pg_temp'
    AS $$
DECLARE expected jsonb; section text; owner_zone text; expected_due timestamptz;
    owner_start timestamptz; owner_end timestamptz;
BEGIN
    section := CASE WHEN TG_TABLE_NAME = 'stewardship_campaign_configuration'
                    THEN 'campaigns' ELSE 'schedules' END;
    SELECT item->'values' INTO expected
    FROM public.stewardship_configuration_version v,
        jsonb_array_elements(v.canonical_document->'sections'->section) item
    WHERE v.id = NEW.configuration_id AND item->>'id' = NEW.record_id::text
      AND v.validation_schema IN ('campaign-foundation-v3', 'ministry-activity-v4', 'campaign-content-v5', 'source-cadence-v8', 'users-v10', 'campaign-series-v11', 'campaign-series-v12');
    IF expected IS NULL OR expected IS DISTINCT FROM NEW.values THEN
        RAISE EXCEPTION 'Campaign projection differs from YAML' USING ERRCODE = '23514';
    END IF;
    IF section = 'campaigns' THEN
        IF NEW.name IS DISTINCT FROM expected->>'name'
           OR NEW.timezone IS DISTINCT FROM expected->>'timezone'
           OR NEW.start_date IS DISTINCT FROM (expected->>'start_date')::date
           OR NEW.end_date IS DISTINCT FROM (expected->>'end_date')::date
           OR jsonb_typeof(expected->'modules') IS DISTINCT FROM 'array'
           OR coalesce(jsonb_array_length(expected->'modules'), 0) < 1
           OR expected->'modules' IS DISTINCT FROM (
               SELECT jsonb_agg(value ORDER BY value COLLATE "C")
               FROM (SELECT DISTINCT value
                     FROM jsonb_array_elements_text(expected->'modules')) canonical
           )
           OR NOT expected->'modules' OPERATOR(pg_catalog.<@) '["census", "ministry", "financial"]'::jsonb THEN
            RAISE EXCEPTION 'Invalid indexed campaign projection' USING ERRCODE = '23514';
        END IF;
        IF NEW.starts_at IS DISTINCT FROM public.stewardship_resolve_local_v1(
                NEW.start_date::timestamp, NEW.timezone)
           OR NEW.ends_at IS DISTINCT FROM public.stewardship_resolve_local_v1(
                (NEW.end_date + 1)::timestamp, NEW.timezone) THEN
            RAISE EXCEPTION 'Invalid resolved campaign boundary' USING ERRCODE = '23514';
        END IF;
        IF expected->'financial' <> 'null'::jsonb AND (
            (expected->'financial'->>'end')::date IS DISTINCT FROM
                ((expected->'financial'->>'start')::date + interval '1 year -1 day')::date
            OR (expected->'financial'->>'comparison_end')::date IS DISTINCT FROM
                ((expected->'financial'->>'comparison_start')::date + interval '1 year -1 day')::date
        ) THEN
            RAISE EXCEPTION 'Invalid financial period' USING ERRCODE = '23514';
        END IF;
        -- The commitment period may start before, during or after the
        -- campaign (#3256), so nothing compares their dates.
    ELSE
        IF NEW.campaign_id::text IS DISTINCT FROM expected->>'campaign_id'
           OR NEW.kind IS DISTINCT FROM expected->>'kind'
           OR NOT EXISTS (SELECT 1 FROM public.stewardship_campaign_configuration
                          WHERE configuration_id = NEW.configuration_id
                            AND record_id = NEW.campaign_id) THEN
            RAISE EXCEPTION 'Invalid schedule ownership' USING ERRCODE = '23514';
        END IF;
        SELECT timezone, starts_at, ends_at INTO owner_zone, owner_start, owner_end
        FROM public.stewardship_campaign_configuration
        WHERE configuration_id = NEW.configuration_id AND record_id = NEW.campaign_id;
        IF NEW.kind IN ('initial', 'reminder') THEN
            expected_due := public.stewardship_resolve_local_v1(
                (expected->>'date')::date + (expected->>'time')::time, owner_zone);
        END IF;
        IF NEW.due_at IS DISTINCT FROM expected_due THEN
            RAISE EXCEPTION 'Invalid resolved schedule boundary' USING ERRCODE = '23514';
        END IF;
        IF NEW.due_at < owner_start OR NEW.due_at >= owner_end THEN
            RAISE EXCEPTION 'Schedule is outside campaign interval' USING ERRCODE = '23514';
        END IF;
        -- Match preparation's global lock even for direct competing inserts.
        -- PL/pgSQL's following READ COMMITTED query sees the previous winner.
        PERFORM pg_advisory_xact_lock(736210, 1);
        -- A schedule never moves or changes kind, except that the offline
        -- conversion (#1786) turns a Daily or Weekly digest into a report
        -- email, keeping its identity.
        IF EXISTS (SELECT 1 FROM public.stewardship_schedule_revision
                   WHERE record_id = NEW.record_id
                     AND (campaign_id <> NEW.campaign_id
                          OR (kind <> NEW.kind AND NOT (NEW.kind = 'report'
                              AND kind IN ('daily_digest', 'weekly_digest'))))) THEN
            RAISE EXCEPTION 'Logical schedule identity is immutable' USING ERRCODE = '23514';
        END IF;
    END IF;
    RETURN NEW;
END $$;

DO $check$
BEGIN
    -- The new body: no overlap rule, and the checks around it still there.
    IF NOT EXISTS (SELECT 1 FROM pg_proc p
            WHERE p.oid='public.stewardship_campaign_projection_v1()'::regprocedure
              AND p.prosrc NOT LIKE '%overlap_confirmed%'
              AND p.prosrc NOT LIKE '%Financial overlap requires confirmation%'
              AND p.prosrc LIKE '%campaign (#3256), so nothing compares their dates.%'
              AND p.prosrc LIKE '%RAISE EXCEPTION ''Invalid resolved campaign boundary''%'
              AND p.prosrc LIKE '%RAISE EXCEPTION ''Invalid financial period''%'
              AND p.prosrc LIKE '%RAISE EXCEPTION ''Schedule is outside campaign interval''%') THEN
        RAISE EXCEPTION 'Migration 0241: the campaign guard still compares the commitment period with the campaign';
    END IF;
    -- Both tables' insert triggers still call it.
    IF (SELECT count(*) FROM pg_trigger t
            WHERE t.tgfoid='public.stewardship_campaign_projection_v1()'::regprocedure
              AND t.tgrelid IN ('public.stewardship_campaign_configuration'::regclass,
                  'public.stewardship_schedule_revision'::regclass)
              AND t.tgname='stewardship_campaign_projection_v1'
              AND t.tgenabled='O' AND NOT t.tgisinternal)<>2 THEN
        RAISE EXCEPTION 'Migration 0241: the campaign guard is not on its tables';
    END IF;
    -- Owner, grants, settings and definer flag as they were.
    IF current_setting('stewardship.migration_0241_acl') IS DISTINCT FROM (
            SELECT string_agg(p.proowner||'/'||coalesce(p.proacl::text,'default')
                ||'/'||p.prosecdef::text||'/'||coalesce(p.proconfig::text,''),';')
            FROM pg_proc p
            WHERE p.pronamespace='public'::regnamespace
              AND p.proname='stewardship_campaign_projection_v1') THEN
        RAISE EXCEPTION 'Migration 0241: the campaign guard''s grants or settings changed';
    END IF;
END
$check$;
