-- Frozen forward migration file 0213 (the repository-wide file sequence,
-- number assigned centrally): the schema half of the openssl ML-KEM-1024
-- backup key (#2548; operations spec, "Sealed backup files", Schema). This
-- file is installed by its Django migration in the audit app and must never
-- change once released; tests/stewardship/test_schema_migration_files.py
-- pins its digest and checks its copy of the replaced baseline function
-- against schema/functions.sql. Reversing needs its own forward migration.
--
-- A backup run refuses when the deployment's backup key is missing or not
-- an admitted one, and records one CRITICAL operational entry before it
-- exits, best effort. This file lets the database record it:
--
--   operational_event_safe   0187's closed event list plus
--     backup_key_unusable, the CRITICAL entry a backup refused for its key
--     records (Python's event set and the database's closed set must not
--     drift);
--   stewardship_operational_log_writer_v1   the writer trigger, replaced
--     with its baseline body: the backup worker may also record that one
--     entry (failure, backup_key_unusable, CRITICAL), and nothing more. It
--     is an invoker and stays one, so it gets no ALTER.
--
-- None of it depends on the key's algorithm, and the activation trigger
-- that records backup_key_replaced is unchanged: there is no backward
-- compatibility with a key set before the switch (#2548). The upgrade's
-- rollback guard is the migration itself: once it has committed, the
-- previous release's upgrade check no longer answers t (it compares
-- django_migrations exactly, and the log writer's body by digest), so that
-- release's image-only rollback refuses before anything stops.
--
-- CREATE OR REPLACE keeps the function's owner, grants and trigger
-- binding. The file ends with a DO block that refuses to commit unless the
-- check admits every name and the new body is installed as declared, with
-- its owner and grants unchanged.
SET LOCAL check_function_bodies = false;
SET LOCAL search_path = public;

-- The function's owner and grants before the replacement, compared in the
-- DO block. A transaction-local setting holds them, not a temporary table:
-- the migration login has no TEMP privilege.
SELECT set_config('stewardship.migration_0213_acl', (
    SELECT string_agg(p.proname||'='||p.proowner::regrole::text||'='
                      ||coalesce(p.proacl::text,'default'), ';' ORDER BY p.proname)
    FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
    WHERE n.nspname='public'
      AND p.proname='stewardship_operational_log_writer_v1'), true);

-- The full event list: 0187's plus the new name. ADD CONSTRAINT validates
-- the existing rows, which the old list already admitted.
ALTER TABLE public.stewardship_operational_log DROP CONSTRAINT operational_event_safe;
ALTER TABLE public.stewardship_operational_log ADD CONSTRAINT operational_event_safe CHECK (event IN (
        'configuration_rejected','configuration_digest_mismatch','startup_rejected',
        'startup_validated','request_completed','report_audit_failed','report_shaping_failed',
        'task_started','task_completed',
        'task_failed','fact_drift','unstructured_log_suppressed','authentication_limits_weakened',
        'installer_request_failed','source_refresh_invalid','source_member_unusable',
        'source_ministry_name_repaired','source_retention_skipped',
        'source_tenant_mismatch','source_destructive_change',
        'source_refresh_held','source_credential_failed','source_provider_failed',
        'mail_provider_failed',
        'due_work_lag',
        'credential_handoff_key_mismatch','setup_credential_staged','delivery_unknown',
        'setup_credential_scrubbed','campaign_boundary_lag','production_cleanup_failed',
        'authentication_health_observation_failed',
        'task_timed_out','helper_timed_out','work_budget_reached','task_lease_lost',
        'family_engagement_failed','service_status_failed','incident_recovered',
        'startup_waiting','startup_wait_ended','debug_logging_enabled',
        'refresh_lead_window_conflict','web_unhealthy',
        'go_live_refresh_held','go_live_step_refused','go_live_sequencing_stopped',
        'admin_command_failed','debug_logging_switched_off',
        'retry_refusal_unrecorded','admin_input_refused','consumer_readmission',
        'backup_key_unusable'));

-- The writer: the baseline body (schema/functions.sql).
CREATE OR REPLACE FUNCTION public.stewardship_operational_log_writer_v1() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
BEGIN
    -- Each runtime login that writes directly may record only the entries
    -- its own code writes (#293 for mail dispatch and backup, #389 L2 for
    -- web, worker and scheduler, #235 for the off-site uploader): a closed
    -- (schema, event, level) list, no actor to impersonate, and the
    -- database's own time. The one exception
    -- is web's refused Admin input (#1403), which must name the signed-in
    -- user it refused, so no anonymous refusal is kept; every other entry
    -- names none. That actor is a bare id web supplies and is taken on
    -- trust, as on every audit record web writes: a compromised web login
    -- could name another user here. Web never writes CRITICAL, which pages
    -- and opens incidents. The schema owner, and so every SECURITY DEFINER
    -- writer, is not limited here; no other login holds INSERT.
    IF pg_has_role(current_user,
        (SELECT nspowner FROM pg_namespace WHERE nspname='public'),'USAGE') THEN
        RETURN NEW;
    END IF;
    IF (NEW.actor_id IS NOT NULL)<>(NEW.event='admin_input_refused') OR NOT (
        -- Work stopped by a time limit, from any runtime login. The
        -- off-site uploader's login (#235) is created by the release that
        -- adds the uploader; until then no session has its name.
        (current_user IN ('pk_stewardship_web','pk_stewardship_worker',
                'pk_stewardship_scheduler','pk_stewardship_mail_dispatch',
                'pk_stewardship_backup_worker','pk_stewardship_backup_uploader')
         AND NEW.schema='timeout'
         AND NEW.event IN ('task_timed_out','helper_timed_out',
                'work_budget_reached','task_lease_lost')
         AND NEW.level IN ('INFO','WARNING','ERROR'))
        -- Web: an unusable source Member on a Family form, a Family
        -- engagement record that could not be written, an Admin
        -- command-line command that failed unexpectedly (#617) and a
        -- refused Admin input (#1403).
        OR (current_user='pk_stewardship_web' AND (
            (NEW.schema,NEW.event,NEW.level) IN (
                ('member_source','source_member_unusable','WARNING'),
                ('failure','family_engagement_failed','ERROR'),
                ('failure','admin_command_failed','ERROR'),
                ('refusal','admin_input_refused','INFO'),
                ('refusal','admin_input_refused','WARNING'))))
        -- Worker: source refresh, setup load and finalize failures; source
        -- retention; operational collection; fact verification and export
        -- cleanup failures.
        OR (current_user='pk_stewardship_worker' AND (
            (NEW.schema='failure'
             AND NEW.event IN ('source_tenant_mismatch','source_destructive_change',
                    'source_provider_failed','source_refresh_invalid',
                    'source_refresh_held','source_credential_failed')
             AND NEW.level IN ('INFO','WARNING','CRITICAL'))
            OR (NEW.schema,NEW.event,NEW.level) IN (
                ('failure','source_retention_skipped','ERROR'),
                ('failure','task_failed','ERROR'),
                ('failure','task_failed','CRITICAL'),
                ('member_source','source_member_unusable','WARNING'),
                ('exception','configuration_digest_mismatch','WARNING'),
                ('task','fact_drift','CRITICAL'))))
        -- Scheduler: a held slot production, boundary lag, due-work lag
        -- (whose health trigger runs as the scheduler) and the web health
        -- alert (#787's trigger, which also runs as the scheduler).
        OR (current_user='pk_stewardship_scheduler' AND (
            (NEW.schema,NEW.event,NEW.level) IN (
                ('schedule','source_refresh_held','INFO'),
                ('due_work','campaign_boundary_lag','WARNING'),
                ('due_work','due_work_lag','CRITICAL'),
                ('failure','web_unhealthy','CRITICAL'))))
        -- Mail dispatch: an address follow-up's permanent refusal that
        -- could not be set aside (#1201), CRITICAL so an Administrator sees
        -- it.
        OR (current_user='pk_stewardship_mail_dispatch' AND
            (NEW.schema,NEW.event,NEW.level) IN (
                ('failure','retry_refusal_unrecorded','CRITICAL')))
        -- Backup: a backup refused because no usable backup encryption key
        -- is installed (#2548), CRITICAL so an incident opens at once.
        OR (current_user='pk_stewardship_backup_worker' AND
            (NEW.schema,NEW.event,NEW.level) IN (
                ('failure','backup_key_unusable','CRITICAL')))) THEN
        RAISE EXCEPTION 'This login may not record this operational entry'
            USING ERRCODE = '42501';
    END IF;
    NEW.created_at := statement_timestamp();
    RETURN NEW;
END;
$$;

-- Refuse to commit unless all of it is installed as declared. It reads
-- only the catalog. A missing function is checked first, on its own,
-- because PostgreSQL does not short-circuit OR and the ::regprocedure casts
-- below would otherwise fail with their own error.
DO $check$
DECLARE definition text; missing text;
BEGIN
    SELECT pg_get_constraintdef(oid) INTO definition FROM pg_constraint
     WHERE conrelid='public.stewardship_operational_log'::regclass
       AND conname='operational_event_safe' AND contype='c' AND convalidated;
    IF definition IS NULL THEN
        RAISE EXCEPTION 'Migration 0213: operational_event_safe is not installed and validated';
    END IF;
    SELECT string_agg(name, ', ') INTO missing
      FROM unnest(ARRAY[
        'configuration_rejected','configuration_digest_mismatch','startup_rejected',
        'startup_validated','request_completed','report_audit_failed','report_shaping_failed',
        'task_started','task_completed',
        'task_failed','fact_drift','unstructured_log_suppressed','authentication_limits_weakened',
        'installer_request_failed','source_refresh_invalid','source_member_unusable',
        'source_ministry_name_repaired','source_retention_skipped',
        'source_tenant_mismatch','source_destructive_change',
        'source_refresh_held','source_credential_failed','source_provider_failed',
        'mail_provider_failed',
        'due_work_lag',
        'credential_handoff_key_mismatch','setup_credential_staged','delivery_unknown',
        'setup_credential_scrubbed','campaign_boundary_lag','production_cleanup_failed',
        'authentication_health_observation_failed',
        'task_timed_out','helper_timed_out','work_budget_reached','task_lease_lost',
        'family_engagement_failed','service_status_failed','incident_recovered',
        'startup_waiting','startup_wait_ended','debug_logging_enabled',
        'refresh_lead_window_conflict','web_unhealthy',
        'go_live_refresh_held','go_live_step_refused','go_live_sequencing_stopped',
        'admin_command_failed','debug_logging_switched_off',
        'retry_refusal_unrecorded','admin_input_refused','consumer_readmission',
        'backup_key_unusable'
        ]) AS name
     WHERE position(quote_literal(name) IN definition)=0;
    IF missing IS NOT NULL THEN
        RAISE EXCEPTION 'Migration 0213: operational_event_safe does not admit: %', missing;
    END IF;
    IF to_regprocedure('public.stewardship_operational_log_writer_v1()') IS NULL THEN
        RAISE EXCEPTION 'Migration 0213 (backup key openssl) is not installed';
    END IF;
    -- The writer: the same enabled BEFORE INSERT row trigger, still an
    -- invoker with no settings of its own, naming backup_key_unusable
    -- exactly once, for the backup worker at CRITICAL, beside the earlier
    -- entries.
    IF NOT EXISTS (SELECT 1 FROM pg_trigger t JOIN pg_proc p ON p.oid=t.tgfoid
           WHERE t.tgname='stewardship_operational_log_writer_v1'
             AND t.tgrelid='public.stewardship_operational_log'::regclass
             AND t.tgenabled='O' AND t.tgtype=7
             AND p.oid='public.stewardship_operational_log_writer_v1()'::regprocedure
             AND NOT p.prosecdef AND p.proconfig IS NULL
             AND p.prosrc ~ 'current_user=''pk_stewardship_backup_worker'' AND\s+\(NEW\.schema,NEW\.event,NEW\.level\) IN \(\s+\(''failure'',''backup_key_unusable'',''CRITICAL''\)\)'
             AND array_length(regexp_split_to_array(p.prosrc, 'backup_key_unusable'), 1)=2
             AND p.prosrc ~ '''pk_stewardship_backup_worker'',''pk_stewardship_backup_uploader''\)\s+AND NEW\.schema=''timeout'''
             AND position('(NEW.actor_id IS NOT NULL)<>(NEW.event=''admin_input_refused'')' IN p.prosrc)>0
             AND position('(''failure'',''retry_refusal_unrecorded'',''CRITICAL'')' IN p.prosrc)>0
             AND position('This login may not record this operational entry' IN p.prosrc)>0) THEN
        RAISE EXCEPTION 'Migration 0213: the operational log writer is not installed as declared';
    END IF;
    IF current_setting('stewardship.migration_0213_acl') IS DISTINCT FROM (
           SELECT string_agg(p.proname||'='||p.proowner::regrole::text||'='
                             ||coalesce(p.proacl::text,'default'), ';' ORDER BY p.proname)
           FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
           WHERE n.nspname='public'
             AND p.proname='stewardship_operational_log_writer_v1') THEN
        RAISE EXCEPTION 'Migration 0213: the replaced function changed its owner or grants';
    END IF;
END
$check$;
