-- Frozen forward migration file 0209 (the repository-wide file sequence,
-- assigned by the coordinator): System health's "Sending resumes at about"
-- time follows the raised daily limit (#2541). All Stewardship mail now goes
-- through the Google Workspace SMTP relay, which allows 10,000 recipients per
-- user per rolling 24 hours instead of ordinary Gmail's roughly 2,000, so
-- jobs.family_mail_dispatch.DAILY_SEND_LIMIT rises from 1,800 to 9,750 and
-- the share Family invitations, reminders and Family tests may use
-- (DAILY_SEND_LIMIT - RESERVED_SENDS) from 1,600 to 9,550. This file is
-- installed by its Django migration in the jobs app and must never change
-- once released; tests/stewardship/test_schema_migration_files.py pins its
-- digest. Reversing needs its own forward migration.
--
-- stewardship_family_daily_resume_v1() fixes that share in its body, so a
-- caller cannot steer it (see 0076). The function is migration-owned
-- (created by 0076, never replaced since; no schema/*.sql baseline file
-- holds it), so it is copied whole from 0076 here and only the two 1600s
-- become 9550. A test keeps the number equal to the mail sender's.
--
-- CREATE OR REPLACE keeps the function's owner and grants (EXECUTE for the
-- web login only, none for PUBLIC). Its header names SECURITY DEFINER,
-- STABLE and the fixed search_path, as 0076's did, and 0076's ALTER ...
-- SECURITY DEFINER is repeated so the definer right cannot be lost. The
-- closing DO block compares the grants, owner and settings with what it
-- recorded first. No table, row, grant or credential changes.
SET LOCAL check_function_bodies = false;
SET LOCAL search_path = public;

-- The function's grants, settings, owner, volatility and rights before the
-- replacement (with how many definitions there are), compared in the DO
-- block. A transaction-local setting holds them: the migration login has
-- no TEMP privilege.
SELECT set_config('stewardship.migration_0209_acl', (
    SELECT count(*)||':'||coalesce(string_agg(coalesce(p.proacl::text,'default')
            ||'/'||coalesce((SELECT array_agg(c ORDER BY c) FROM unnest(p.proconfig) c)::text,'')
            ||'/'||p.proowner::regrole::text||'/'||p.provolatile::text||'/'||p.prosecdef::text,';'),'')
    FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
    WHERE n.nspname='public' AND p.proname='stewardship_family_daily_resume_v1'), true);

-- stewardship_family_daily_resume_v1: copied whole from its only definition
-- (0076), with the Family limit 9,550 in place of 1,600.
CREATE OR REPLACE FUNCTION public.stewardship_family_daily_resume_v1() RETURNS timestamp with time zone
LANGUAGE sql STABLE SECURITY DEFINER SET search_path TO pg_catalog,public,pg_temp AS $$
    WITH counted AS (
        SELECT e.created_at, jsonb_array_length(r.routed_recipients) AS recipients
          FROM public.stewardship_outbox_event e
          JOIN public.stewardship_outbox_render r ON r.id=e.render_id
         WHERE e.previous_state='submitting'
           AND e.submitted_at IS NOT NULL
           AND e.reason IN ('smtp_accepted','smtp_delivery_unknown','recovery_unknown')
           AND e.created_at>=statement_timestamp()-interval '24 hours'
    ), walked AS (
        -- remaining: what stays counted once every submission recorded at or
        -- before this one has left the window (peers leave together).
        SELECT created_at,
               sum(recipients) OVER () - sum(recipients) OVER (ORDER BY created_at) AS remaining
          FROM counted
    )
    SELECT min(created_at)+interval '24 hours'
      FROM walked
     WHERE remaining<9550
       AND (SELECT coalesce(sum(recipients),0) FROM counted)>=9550
$$;
ALTER FUNCTION public.stewardship_family_daily_resume_v1() SECURITY DEFINER;

-- Refuse to commit unless exactly one definition is installed with the new
-- limit and none of the old: a stable definer returning one timestamptz
-- with the fixed search_path, which PUBLIC cannot execute, with its grants,
-- owner and settings as before. It reads only the catalog and writes
-- nothing. The missing function is checked first, on its own, because
-- PostgreSQL does not short-circuit OR and the ::regprocedure casts below
-- would otherwise fail with their own error instead of this file's.
DO $check$
BEGIN
    IF to_regprocedure('public.stewardship_family_daily_resume_v1()') IS NULL THEN
        RAISE EXCEPTION 'Migration 0209 (relay daily limit) did not install stewardship_family_daily_resume_v1';
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM pg_proc p
        WHERE p.oid='public.stewardship_family_daily_resume_v1()'::regprocedure
          AND p.prosecdef AND p.provolatile='s' AND NOT p.proretset
          AND p.prorettype='timestamp with time zone'::regtype
          AND p.proconfig=ARRAY['search_path=pg_catalog, public, pg_temp']
          AND p.prosrc LIKE '%remaining<9550%'
          AND p.prosrc LIKE '%>=9550%'
          AND p.prosrc NOT LIKE '%1600%')
       OR has_function_privilege('public',
        'public.stewardship_family_daily_resume_v1()', 'EXECUTE') THEN
        RAISE EXCEPTION 'Migration 0209 (relay daily limit) did not replace stewardship_family_daily_resume_v1';
    END IF;
    -- CREATE OR REPLACE keeps the grants, owner and settings; check that
    -- nothing changed them.
    IF (
    SELECT count(*)||':'||coalesce(string_agg(coalesce(p.proacl::text,'default')
                ||'/'||coalesce((SELECT array_agg(c ORDER BY c) FROM unnest(p.proconfig) c)::text,'')
                ||'/'||p.proowner::regrole::text||'/'||p.provolatile::text||'/'||p.prosecdef::text,';'),'')
        FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
        WHERE n.nspname='public' AND p.proname='stewardship_family_daily_resume_v1')
        IS DISTINCT FROM current_setting('stewardship.migration_0209_acl') THEN
        RAISE EXCEPTION 'Migration 0209 changed stewardship_family_daily_resume_v1''s grants, owner or settings';
    END IF;
END
$check$;
