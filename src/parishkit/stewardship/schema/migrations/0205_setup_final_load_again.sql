-- Frozen forward migration file 0205 (the repository-wide file sequence):
-- Load again for a failed final setup load (#2506, admin-portal spec "A
-- final load that fails"). This file is installed by the Django migration
-- that names it in FROZEN_SQL and must never change once released;
-- tests/stewardship/test_schema_migration_files.py pins its digest and
-- checks that its copy of the replaced login guard equals the fresh-install
-- baseline's (schema/functions.sql). Reversing needs its own forward
-- migration.
--
-- Until now only the scheduler could create a final setup load
-- (setup_finalize), once per prepared setup, so a final load that failed
-- for good left Cancel setup and a new setup as the only way on. Finishing
-- setup's Load again now lets the setup's own Administrator queue an
-- explicit retry of that load from the web login. Three changes:
--   stewardship_setup_final_retry_v1     new: whether a web-created
--                                        setup_finalize row is such a
--                                        retry: of the newest, failed run
--                                        of the preparation's own chain,
--                                        by the setup's owner, while the
--                                        frozen setup, its original live
--                                        sign-in and its prepared
--                                        configuration and ParishSoft
--                                        credential still hold, at most 3
--                                        times
--   stewardship_task_type_creators_v1    0173's body with setup_finalize
--                                        created by web too (Load again's
--                                        call site, test_task_creators)
--   stewardship_task_login_guard_v1      the baseline's body (no later
--                                        frozen file than 0041 replaced it)
--                                        with one check added: web creates
--                                        a setup_finalize row only when the
--                                        new predicate admits it
-- So web can create no other setup_finalize row: no root (the scheduler's
-- idempotent root per preparation stays the only one), no retry of
-- another owner's, changed, completed or cancelled setup, none past the
-- limit, and none beside a retry already queued (the generic task state
-- guard also requires the newest run of the chain to have failed and
-- locks the root, so a second concurrent retry is refused). Completion
-- still happens only through the existing atomic completion marker, whose
-- guards already admit any run of the preparation's chain. The retry's
-- own history row and its task_explicit_retry audit event name the
-- Administrator; nothing here records a key or record text.
--
-- None of the three is SECURITY DEFINER: each runs with its caller's
-- rights and pins its search_path. CREATE OR REPLACE keeps the owner,
-- grants and the trigger binding. The file ends with a DO block that
-- refuses to commit unless all three are installed as declared.
SET LOCAL check_function_bodies = false;
SET LOCAL search_path = public;

-- Whether the web login may create the setup_finalize row with these root,
-- parent, retry sequence and initiator (#2506). Read with the caller's own
-- rights, from tables the web login already reads; the task login guard
-- asks it only for web's rows, and Finishing setup asks it too, so the
-- page offers Load again only when the guard would admit it. VOLATILE, not
-- STABLE: it reads clock_timestamp() and calls the VOLATILE
-- stewardship_setup_install_ready_live_v1.
--
-- Of the credentials, it checks only the ParishSoft one, which the load
-- itself reads. It does not ask stewardship_setup_consumers_current_v1
-- whether every prepared credential (Google Workspace and Slack too) is
-- still current and acknowledged by each of its consumers: that function
-- takes the secret state's advisory lock, which the task login guard must
-- not take. So a retry admitted while another credential is not current
-- cannot complete (the completion marker requires that function), and it
-- still uses one of the 3 tries.
CREATE FUNCTION public.stewardship_setup_final_retry_v1(task_root uuid, task_parent uuid, retry_number bigint, initiator uuid) RETURNS boolean
    LANGUAGE sql VOLATILE
    SET search_path TO 'pg_catalog', 'public', 'pg_temp'
    AS $_$
    SELECT $3 BETWEEN 1 AND 3 AND EXISTS (
        SELECT 1 FROM public.stewardship_task_run root
        JOIN public.stewardship_setup_prepared prepared
            ON prepared.id=root.domain_request_id
        JOIN public.stewardship_setup_readiness_binding ready
            ON ready.id=prepared.readiness_id
        JOIN public.stewardship_setup_config_intent intent ON intent.id=ready.intent_id
        JOIN public.stewardship_config_request request ON request.id=intent.request_id
            AND request.candidate_version_id=prepared.configuration_id
        JOIN public.stewardship_setup_attempt attempt ON attempt.id=intent.attempt_id
            AND attempt.owner_id=$4 AND root.initiated_by_id=attempt.owner_id
        -- The newest run of the chain, which failed for good.
        JOIN public.stewardship_task_run parent ON parent.id=$2
            AND parent.root_id=root.id AND parent.task_type=root.task_type
            AND parent.domain_request_id=prepared.id AND parent.state='failed'
            AND parent.retry_sequence=$3-1
        -- The ParishSoft credential is still installed as prepared.
        JOIN public.stewardship_setup_credential_install bound
            ON bound.readiness_id=ready.id AND bound.target='parishsoft'
        JOIN public.stewardship_secret_request installed ON installed.id=bound.request_id
            AND installed.state='awaiting_ack'
            AND installed.resulting_fingerprint=bound.fingerprint
            AND installed.expires_at>clock_timestamp()
        WHERE root.id=$1 AND root.root_id=root.id AND root.task_type='setup_finalize'
            AND root.idempotency_key=prepared.id::text
            -- Frozen at its confirmed version, the original sign-in live,
            -- its owner still an Administrator of the bootstrap base.
            AND public.stewardship_setup_install_ready_live_v1(ready.id)
            AND NOT EXISTS (SELECT 1 FROM public.stewardship_setup_config_abort aborted
                WHERE aborted.intent_id=intent.id)
            AND NOT EXISTS (SELECT 1 FROM public.stewardship_config_activation activation
                WHERE activation.request_id=intent.request_id)
            AND NOT EXISTS (SELECT 1 FROM public.stewardship_setup_completion completed
                WHERE completed.preparation_id=prepared.id)
            AND NOT EXISTS (SELECT 1 FROM public.stewardship_task_run later
                WHERE later.root_id=root.id AND later.retry_sequence>=$3)
    );
$_$;

-- The task-type creator map gains web for setup_finalize (Load again,
-- #2506); 0173's body with that one line changed.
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
        WHEN 'report_exact_export' THEN ARRAY['pk_stewardship_web']
        WHEN 'report_export' THEN ARRAY['pk_stewardship_web','pk_stewardship_worker']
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

-- Refuse to commit unless every change above is installed. No temporary
-- objects: the migration login has no TEMP grant.
DO $check$
DECLARE pinned text[] := ARRAY['search_path=pg_catalog, public, pg_temp'];
BEGIN
    -- Each function is its caller's rights, pins its search_path and
    -- carries its new phrase.
    IF (SELECT count(*) FROM pg_proc p
        WHERE p.proconfig=pinned AND NOT p.prosecdef
          AND ((p.oid=to_regprocedure(
                    'public.stewardship_setup_final_retry_v1(uuid,uuid,bigint,uuid)')
                AND p.provolatile='v'
                AND strpos(p.prosrc,'parent.retry_sequence=$3-1')>0
                AND strpos(p.prosrc,'stewardship_setup_install_ready_live_v1(ready.id)')>0)
            OR (p.oid=to_regprocedure('public.stewardship_task_type_creators_v1(text)')
                AND strpos(p.prosrc,
                    'WHEN ''setup_finalize'' THEN ARRAY[''pk_stewardship_scheduler'',''pk_stewardship_web'']')>0)
            OR (p.oid=to_regprocedure('public.stewardship_task_login_guard_v1()')
                AND strpos(p.prosrc,'This login cannot create this task type')>0
                AND strpos(p.prosrc,
                    'public.stewardship_setup_final_retry_v1(NEW.root_id, NEW.parent_id,')>0)))<>3 THEN
        RAISE EXCEPTION 'Migration 0205: a Load again function is not installed as declared';
    END IF;
    -- Web and the scheduler create setup_finalize, and the new predicate
    -- admits no retry of a run that does not exist.
    IF public.stewardship_task_type_creators_v1('setup_finalize')
           IS DISTINCT FROM ARRAY['pk_stewardship_scheduler','pk_stewardship_web']
       OR public.stewardship_setup_final_retry_v1(
           gen_random_uuid(), gen_random_uuid(), 1, gen_random_uuid()) IS NOT FALSE THEN
        RAISE EXCEPTION 'Migration 0205: Load again is not admitted as declared';
    END IF;
    -- The task login guard is still attached to the replaced function.
    IF NOT EXISTS (SELECT 1 FROM pg_trigger t
                   WHERE t.tgrelid='public.stewardship_task_run'::regclass
                     AND t.tgname='stewardship_task_login_guard_v1'
                     AND NOT t.tgisinternal AND t.tgenabled='O'
                     AND t.tgfoid='public.stewardship_task_login_guard_v1()'::regprocedure) THEN
        RAISE EXCEPTION 'Migration 0205: the task login guard is not attached';
    END IF;
END
$check$;
