-- Frozen forward migration file 0290 (the repository-wide file sequence): an
-- Administrator may retry a failed start or close of the campaign (#4074).
--
-- This file is installed by its Django migration in the campaigns app and must
-- never change once released; tests/stewardship/test_schema_migration_files.py
-- pins its digest. Reversing needs its own forward migration.
--
-- stewardship_task_type_creators_v1, whole from 0271, lets the web login create a
-- campaign_boundary task besides the scheduler. stewardship_task_login_guard_v1,
-- whole from 0205, admits that only as the retry of a failed run: the first task of
-- a start or close stays the scheduler's. A retry is a new row, so the guard sees an
-- INSERT. The previous release never asks for one, so it works beside this.
--
-- Both stay the caller's (not SECURITY DEFINER), and CREATE OR REPLACE keeps their
-- owner and grants; the closing DO block compares them.
--
-- No table, row, constraint, trigger or grant changes, and no table is locked.
SET LOCAL check_function_bodies = false;
SET LOCAL search_path = public;

-- The replaced functions' grants, settings, owner and rights, compared in the
-- DO block. A transaction-local setting holds them: the migration login has no
-- TEMP privilege.
SELECT set_config('stewardship.migration_0290_acl', (
    SELECT string_agg(p.proname||'='||coalesce(p.proacl::text,'default')
            ||'/'||coalesce(p.proconfig::text,'')||'/'||p.proowner::regrole::text
            ||'/'||p.provolatile::text||'/'||p.prosecdef::text||'/'||p.proisstrict::text
            ||'/'||p.proleakproof::text||'/'||p.proparallel::text,';' ORDER BY p.proname,p.oid)
    FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
    WHERE n.nspname='public' AND p.proname IN ('stewardship_task_login_guard_v1','stewardship_task_type_creators_v1')), true);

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
        WHEN 'campaign_boundary' THEN ARRAY['pk_stewardship_scheduler','pk_stewardship_web']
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

CREATE OR REPLACE FUNCTION public.stewardship_task_login_guard_v1() RETURNS trigger
    LANGUAGE plpgsql
    SET search_path TO 'pg_catalog', 'public', 'pg_temp'
    AS $$
BEGIN
    -- Bind task writes to the database login, not to the caller-supplied
    -- actor_id: the execution guard trusts actor_id = worker_id, so without
    -- this check any login holding UPDATE could claim, finish or cancel
    -- another service's task. The schema owner (migration and SECURITY
    -- DEFINER bodies, such as the delivery recovery commands) is exempt.
    IF pg_has_role(current_user, (SELECT nspowner FROM pg_namespace
            WHERE nspname='public'), 'USAGE') THEN
        RETURN NEW;
    END IF;
    IF TG_OP = 'INSERT' THEN
        -- Web, worker and scheduler create tasks for other services, but
        -- each type only from the logins whose code creates it (#389);
        -- only its owner may execute it.
        IF public.stewardship_task_type_login_v1(NEW.task_type) IS NULL THEN
            RAISE EXCEPTION 'Unknown task type' USING ERRCODE='42501';
        END IF;
        IF NOT current_user::text = ANY(
                public.stewardship_task_type_creators_v1(NEW.task_type)) THEN
            RAISE EXCEPTION 'This login cannot create this task type'
                USING ERRCODE='42501';
        END IF;
        -- Web creates a final setup load only as Load again (#2506): a
        -- retry of the newest failed run of the preparation's chain, for
        -- the frozen setup's owning live Administrator, within its limit.
        IF current_user = 'pk_stewardship_web' AND NEW.task_type = 'setup_finalize'
           AND public.stewardship_setup_final_retry_v1(NEW.root_id, NEW.parent_id,
               NEW.retry_sequence, NEW.initiated_by_id) IS NOT TRUE THEN
            RAISE EXCEPTION 'This login cannot create this final setup load'
                USING ERRCODE='42501';
        END IF;
        -- Web creates a campaign's start or close only as its Retry (#4074):
        -- the next run after a failed one. The scheduler alone makes the first.
        IF current_user = 'pk_stewardship_web' AND NEW.task_type = 'campaign_boundary'
           AND (NEW.retry_sequence > 0 AND EXISTS (
               SELECT 1 FROM public.stewardship_task_run parent
               WHERE parent.id = NEW.parent_id AND parent.root_id = NEW.root_id
                 AND parent.task_type = NEW.task_type AND parent.state = 'failed'
                 AND parent.retry_sequence = NEW.retry_sequence - 1)) IS NOT TRUE THEN
            RAISE EXCEPTION 'This login cannot create this campaign start or close'
                USING ERRCODE='42501';
        END IF;
        RETURN NEW;
    END IF;
    -- The service whose compiled registry executes this type may claim,
    -- heartbeat, finish, expire and recover it (the execution guard still
    -- checks the fence and lease).
    IF current_user = public.stewardship_task_type_login_v1(OLD.task_type) THEN
        RETURN NEW;
    END IF;
    -- Web only creates work and cancels an Admin's waiting cleanup; it never
    -- claims, executes or recovers any task.
    IF current_user = 'pk_stewardship_web'
       AND OLD.task_type = 'production_cleanup'
       AND OLD.state IN ('queued', 'retry_wait')
       AND NEW.state = 'cancelled' AND NEW.action = 'safe_cancel' THEN
        RETURN NEW;
    END IF;
    -- The scheduler only retires superseded waiting source work while it
    -- holds its session and source-cancellation locks.
    IF current_user = 'pk_stewardship_scheduler'
       AND OLD.task_type = 'source_refresh'
       AND OLD.state IN ('queued', 'retry_wait', 'abandoned')
       AND NEW.state = 'cancelled'
       AND NEW.action IN ('safe_cancel', 'recovery_cancel')
       AND NEW.lease_expires_at IS NULL
       AND EXISTS(SELECT 1 FROM pg_locks WHERE pid=pg_backend_pid()
            AND locktype='advisory' AND classid=736229 AND objid=1
            AND objsubid=2 AND granted)
       AND EXISTS(SELECT 1 FROM pg_locks WHERE pid=pg_backend_pid()
            AND locktype='advisory' AND classid=736220 AND objid=1
            AND objsubid=2 AND mode='ExclusiveLock' AND granted) THEN
        RETURN NEW;
    END IF;
    RAISE EXCEPTION 'This login cannot change this task' USING ERRCODE='42501';
END $$;

-- Refuse to commit unless exactly these functions are installed, with the owner,
-- grants and settings they had, and the guard is still attached. It reads only the
-- catalog.
DO $check$
BEGIN
    IF (SELECT count(*) FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
        WHERE n.nspname='public' AND p.proname IN ('stewardship_task_login_guard_v1','stewardship_task_type_creators_v1'))<>2
       OR (SELECT count(*) FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
        WHERE n.nspname='public' AND NOT p.prosecdef
          AND p.proconfig=ARRAY['search_path=pg_catalog, public, pg_temp']
          AND (p.proname,p.provolatile::text,md5(p.prosrc)) IN (
            ('stewardship_task_login_guard_v1','v','0088a5cd804e466bf3ae04f69480126f'),
            ('stewardship_task_type_creators_v1','i','b9ed128b0117b1227d1dd1fc24d19d46')))<>2 THEN
        RAISE EXCEPTION 'Migration 0290: the two functions are not installed as written';
    END IF;
    IF current_setting('stewardship.migration_0290_acl') IS DISTINCT FROM (
        SELECT string_agg(p.proname||'='||coalesce(p.proacl::text,'default')
            ||'/'||coalesce(p.proconfig::text,'')||'/'||p.proowner::regrole::text
            ||'/'||p.provolatile::text||'/'||p.prosecdef::text||'/'||p.proisstrict::text
            ||'/'||p.proleakproof::text||'/'||p.proparallel::text,';' ORDER BY p.proname,p.oid)
    FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
    WHERE n.nspname='public' AND p.proname IN ('stewardship_task_login_guard_v1','stewardship_task_type_creators_v1')) THEN
        RAISE EXCEPTION 'Migration 0290 changed a replaced function''s grants, owner or settings';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_trigger t
                   WHERE t.tgrelid='public.stewardship_task_run'::regclass
                     AND t.tgname='stewardship_task_login_guard_v1'
                     AND NOT t.tgisinternal AND t.tgenabled='O'
                     AND t.tgfoid='public.stewardship_task_login_guard_v1()'::regprocedure) THEN
        RAISE EXCEPTION 'Migration 0290: the task login guard is not attached';
    END IF;
END
$check$;
