-- Frozen forward migration file 0263 (the repository-wide file sequence,
-- assigned by the coordinator): offline Admin-access recovery of a Staff user
-- who has the Family pledges designation (#3720; operations spec, "Offline
-- Admin-access recovery"). This file is installed by its Django migration in
-- the accounts app and must never change once released;
-- tests/stewardship/test_schema_migration_files.py pins its digest and checks
-- the replaced function's copy here against the baseline
-- (schema/functions.sql). Reversing needs its own forward migration.
--
-- Only a Staff user may carry the designation's key, "pledges": true (#3018),
-- so raising such a user to Administrator takes it off: the recovery's change
-- is {"role": "administrator", "pledges": null}. The guard on recovery
-- requests, stewardship_recovery_request_v1, accepted {"role":
-- "administrator"} alone and refused the recovery. It now accepts the first
-- form too, and only when the user the change names has "pledges": true in the
-- request's own base configuration.
--
-- The function is its newest definition whole (0051) with that one condition
-- changed. It still checks only requests under the operator_recovery
-- authority and refuses every other change to a user, so no login may write
-- anything it could not write before except this one recovery.
--
-- It is a trigger function that runs as its invoker: there is no SECURITY
-- DEFINER to state again, CREATE OR REPLACE keeps its owner and grants, and
-- the statement names its fixed search_path again. No table, row, trigger or
-- grant changes, and requests already stored are not touched. The file ends
-- with a DO block that refuses to commit unless exactly this body is
-- installed with its owner, grants, rights and settings unchanged.
SET LOCAL check_function_bodies = false;
SET LOCAL search_path = public;

-- The function's grants, settings, owner and other attributes before the
-- replacement, compared in the DO block. A transaction-local setting holds
-- them: the migration login has no TEMP privilege.
SELECT set_config('stewardship.migration_0263_acl', (
    SELECT string_agg(p.oid::regprocedure::text||'='||coalesce(p.proacl::text,'default')
            ||'/'||coalesce(p.proconfig::text,'')||'/'||p.proowner::regrole::text
            ||'/'||p.provolatile::text||'/'||p.prosecdef::text||'/'||p.proisstrict::text
            ||'/'||p.proleakproof::text||'/'||p.proparallel::text,
            ';' ORDER BY p.oid::regprocedure::text)
    FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
    WHERE n.nspname='public' AND p.proname='stewardship_recovery_request_v1'), true);

-- The recovery request guard (baseline: schema/functions.sql).
CREATE OR REPLACE FUNCTION public.stewardship_recovery_request_v1() RETURNS trigger
    LANGUAGE plpgsql
    SET search_path TO 'pg_catalog', 'public', 'pg_temp'
    AS $$
DECLARE
    operation jsonb;
    target text;
    designated boolean;
BEGIN
    IF NEW.authority <> 'operator_recovery' THEN RETURN NEW; END IF;
    operation := NEW.patch -> 0;
    IF operation ->> 'operation' = 'add' THEN
        target := operation -> 'values' ->> 'email';
    ELSE
        SELECT record -> 'values' ->> 'email',
               record -> 'values' ->> 'pledges' = 'true'
        INTO target, designated
        FROM public.stewardship_configuration_version version,
             jsonb_array_elements(version.canonical_document -> 'sections'
                 -> 'login_rules') record
        WHERE version.id = NEW.base_id
          AND record ->> 'id' = operation ->> 'id';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM public.stewardship_system_configuration
                   WHERE id = NEW.confirmed_deployment_id)
       OR NEW.operator_name = '' OR NEW.operator_reason = ''
       OR jsonb_array_length(NEW.patch) <> 1
       OR operation ->> 'section' IS DISTINCT FROM 'login_rules'
       OR operation ->> 'operation' NOT IN ('add', 'update')
       OR target IS DISTINCT FROM NEW.recovery_target
       -- A users configuration (#952): add an Administrator user, or raise
       -- one user to Administrator and change nothing else about it. A Staff
       -- user who has the Family pledges designation in the base may also
       -- lose its key, which only Staff may carry (#3720).
       OR (NEW.request_schema = 'operator-recovery-users-v10'
           AND (operation -> 'values' ->> 'role' IS DISTINCT FROM 'administrator'
                OR (operation ->> 'operation' = 'add'
                    AND operation -> 'values' ->> 'kind' IS DISTINCT FROM 'user')
                OR (operation ->> 'operation' = 'update'
                    AND operation -> 'values'
                        IS DISTINCT FROM '{"role": "administrator"}'::jsonb
                    AND (designated IS NOT TRUE OR operation -> 'values'
                        IS DISTINCT FROM
                            '{"role": "administrator", "pledges": null}'::jsonb))))
       OR (NEW.request_schema <> 'operator-recovery-users-v10'
           AND ((operation ->> 'operation' = 'add' AND operation -> 'values'
                 ->> 'creation_operation' IS DISTINCT FROM NEW.request_key::text)
                OR operation -> 'values' -> 'grants' -> 'administrator'
                   IS DISTINCT FROM jsonb_build_object('manual', NEW.request_key::text))) THEN
        RAISE EXCEPTION 'Invalid offline recovery attribution'
            USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END;
$$;

DO $check$
BEGIN
    -- One definition, run as its invoker, with its fixed search path, and the
    -- body is exactly the one above (the md5).
    IF (SELECT count(*) FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
        WHERE n.nspname='public' AND p.proname='stewardship_recovery_request_v1'
          AND pg_get_function_identity_arguments(p.oid)=''
          AND NOT p.prosecdef AND p.provolatile='v'
          AND p.proconfig=ARRAY['search_path=pg_catalog, public, pg_temp']
          AND md5(p.prosrc)='fddd9d48d662be3e7b87ada88f2d025f')<>1
       OR (SELECT count(*) FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
           WHERE n.nspname='public' AND p.proname='stewardship_recovery_request_v1')<>1 THEN
        RAISE EXCEPTION 'Migration 0263: the recovery request guard is not installed as declared';
    END IF;
    -- Still the trigger before each request is inserted.
    IF NOT EXISTS (SELECT 1 FROM pg_trigger t
           WHERE t.tgrelid='public.stewardship_config_request'::regclass
             AND t.tgname='stewardship_recovery_request_v1' AND NOT t.tgisinternal
             AND t.tgenabled='O' AND t.tgtype=7
             AND t.tgfoid=to_regprocedure('public.stewardship_recovery_request_v1()')) THEN
        RAISE EXCEPTION 'Migration 0263: the recovery request guard is not the trigger on requests';
    END IF;
    IF current_setting('stewardship.migration_0263_acl', true) IS DISTINCT FROM (
    SELECT string_agg(p.oid::regprocedure::text||'='||coalesce(p.proacl::text,'default')
            ||'/'||coalesce(p.proconfig::text,'')||'/'||p.proowner::regrole::text
            ||'/'||p.provolatile::text||'/'||p.prosecdef::text||'/'||p.proisstrict::text
            ||'/'||p.proleakproof::text||'/'||p.proparallel::text,
            ';' ORDER BY p.oid::regprocedure::text)
    FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
    WHERE n.nspname='public' AND p.proname='stewardship_recovery_request_v1') THEN
        RAISE EXCEPTION 'Migration 0263 changed the recovery request guard''s grants, owner or settings';
    END IF;
END
$check$;
