-- Frozen forward migration file 0254 (the repository-wide file sequence,
-- assigned by the coordinator): the current Ministry leaders are read with
-- JIT off (#3373; data spec, "Ministry leaders"). This file is installed by
-- its Django migration in the accounts app and must never change once
-- released; tests/stewardship/test_schema_migration_files.py pins its digest.
-- Reversing needs its own forward migration.
--
-- stewardship_ministry_leaders_v1's one query reads the current leaders
-- through the two single-row tables stewardship_system_configuration and
-- stewardship_source_current. While those two have no statistics, the
-- planner assumes 10 pages for each, and the estimate for that query passes
-- jit_above_cost and also the inline and optimize thresholds, so each call
-- compiled it: 60 to 70 ms for a read of a few rows. A new installation
-- starts that way, and those tables change rarely, so autovacuum may not
-- analyze them for a long time. Every Admin
-- request pays it through stewardship_ministry_leader_scope_v1, a user's
-- Timeline through stewardship_address_leader_scope_v1, and so do the other
-- callers. The report functions turn JIT off the same way (#277). The
-- setting holds for the whole call, so the leader definition it calls runs
-- without JIT too.
--
-- ALTER FUNCTION ... SET changes only that setting: the body, SECURITY
-- DEFINER, STABLE, the fixed search_path, the owner and the grants stay as
-- 0070 left them. CREATE OR REPLACE was not used: it resets every attribute
-- it does not name. No stored row changes.
SET LOCAL check_function_bodies = false;
SET LOCAL search_path = public;

ALTER FUNCTION public.stewardship_ministry_leaders_v1() SET jit TO off;

DO $check$
BEGIN
    -- The leaders run with JIT off after their fixed search path, still
    -- STABLE, with their owner's rights and closed to PUBLIC, and the body
    -- is 0070's (the md5), so only the setting changed.
    IF NOT EXISTS (SELECT 1 FROM pg_proc p
        WHERE p.oid=to_regprocedure('public.stewardship_ministry_leaders_v1()')
          AND p.prosecdef
          AND p.provolatile='s'
          AND p.proconfig=ARRAY['search_path=pg_catalog, public, pg_temp','jit=off']
          AND NOT has_function_privilege('public', p.oid, 'EXECUTE')
          AND md5(p.prosrc)='54a212e5d03110160c42d2de0c767c33') THEN
        RAISE EXCEPTION 'Migration 0254: stewardship_ministry_leaders_v1 is not installed as declared';
    END IF;
END
$check$;
