-- Frozen forward migration file 0218 (the repository-wide file sequence):
-- drop the dead Ministry export capture function
-- public.stewardship_ministry_export_capture_v1() (#2584). This file is
-- installed by its Django migration in the reports app and must never
-- change once released; tests/stewardship/test_schema_migration_files.py
-- pins its digest. A later change gets its own numbered file.
--
-- The baseline created the function and frozen migration 0045 last
-- replaced it. Frozen migration 0064 moved the ministry_export_capture
-- trigger to stewardship_ministry_export_capture_v2, so nothing has called
-- v1 since: no trigger, no production code, no grant. It is dead schema.
-- Frozen files that mention it (the baseline, 0045 and 0064's DO block)
-- stay as they are.
--
-- Nothing else changes: v2 and its trigger, every other capture function
-- and every table, row, grant and credential are left alone. DROP FUNCTION
-- without CASCADE refuses if anything still depends on v1, so a database
-- with a hidden dependent cannot commit. The file ends with a DO block that
-- refuses to commit unless v1 is gone and v2 and its trigger are still
-- installed. Reversing needs its own forward migration.
SET LOCAL check_function_bodies = false;
SET LOCAL search_path = public;

DROP FUNCTION public.stewardship_ministry_export_capture_v1();

DO $check$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
               WHERE n.nspname='public'
                 AND p.proname='stewardship_ministry_export_capture_v1')
    THEN
        RAISE EXCEPTION 'Migration 0218 did not drop stewardship_ministry_export_capture_v1';
    END IF;
    IF NOT EXISTS(SELECT 1 FROM pg_trigger t
        WHERE NOT t.tgisinternal AND t.tgenabled='O' AND t.tgtype=31
          AND t.tgname='ministry_export_capture'
          AND t.tgrelid='public.stewardship_ministry_export_snapshot'::regclass
          AND t.tgfoid='public.stewardship_ministry_export_capture_v2()'::regprocedure)
    THEN
        RAISE EXCEPTION 'Migration 0218: the Ministry export capture trigger does not call stewardship_ministry_export_capture_v2';
    END IF;
END
$check$;
