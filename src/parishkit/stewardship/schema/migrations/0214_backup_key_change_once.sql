-- Frozen forward migration file 0214 (the repository-wide file sequence,
-- number assigned centrally): a backup key change is announced once
-- (#2637; background processing spec, "Critical errors and
-- notification"). This file is installed by its Django migration in the
-- jobs app and must never change once released;
-- tests/stewardship/test_schema_migration_files.py pins its digest and
-- checks its copies of the replaced baseline functions against
-- schema/operational_incidents.sql. Reversing needs its own forward
-- migration.
--
-- The backup_key_changed episode stays open for the two-day key-change
-- window and the scheduler observes it every run, so with the policy's
-- suppression (15 minutes by default) one deliberate key change sent
-- about 190 CRITICAL notices, and one more when the window ended. Its one
-- notice is now the opening one (or, for a change applied in the portal,
-- which opens as a WARNING, the escalation): no repeat and no resolved
-- notice. Every other kind is unchanged. Two functions change:
--
--   stewardship_ops_incident_state_v1   the episode state trigger: an
--     open backup_key_changed episode never moves its last notice time
--     once it is CRITICAL, so it never repeats, and resolving it leaves
--     that time as it was. It is an invoker with a fixed search_path and
--     stays one (the statement names its search_path again).
--   stewardship_ops_incident_notice_v1   the notice trigger: resolving a
--     backup_key_changed episode records no notice. It is a definer and
--     stays one (the statement names SECURITY DEFINER and its search_path
--     again).
--
-- Both read only the episode's kind, so an episode already open when
-- this commits sends nothing more either: no row is written here, and no
-- episode needs editing by hand. suppression_seconds stays bound and
-- immutable (stewardship_ops_incident_mutable_v1 is unchanged).
--
-- CREATE OR REPLACE keeps each function's owner, grants and trigger
-- binding. The file ends with a DO block that refuses to commit unless
-- both new bodies are installed as declared, still bound to their
-- triggers, with their owners and grants unchanged.
SET LOCAL check_function_bodies = false;
SET LOCAL search_path = public;

-- The functions' owners and grants before the replacement, compared in
-- the DO block. A transaction-local setting holds them, not a temporary
-- table: the migration login has no TEMP privilege.
SELECT set_config('stewardship.migration_0214_acl', (
    SELECT string_agg(p.proname||'='||p.proowner::regrole::text||'='
                      ||coalesce(p.proacl::text,'default'), ';' ORDER BY p.proname)
    FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
    WHERE n.nspname='public'
      AND p.proname IN ('stewardship_ops_incident_state_v1',
                        'stewardship_ops_incident_notice_v1')), true);

-- The state trigger: the baseline body (schema/operational_incidents.sql).
CREATE OR REPLACE FUNCTION public.stewardship_ops_incident_state_v1()
RETURNS trigger LANGUAGE plpgsql SET search_path TO pg_catalog,public,pg_temp AS $$
DECLARE instant timestamptz := statement_timestamp();
BEGIN
    IF TG_OP='DELETE' THEN
        RAISE EXCEPTION 'Operational episode history cannot be deleted' USING ERRCODE='23514';
    END IF;
    -- Web observes authentication signals and, for the Admin automation
    -- interface, the four automation kinds (approval, refused use, policy
    -- changes and irreversible actions taken through a session).
    IF session_user='pk_stewardship_web' AND NEW.kind NOT IN
      ('limiter_unavailable','limiter_state_lost','admin_abuse','family_abuse',
       'automation_approved','automation_irreversible','automation_policy_change',
       'automation_refused') THEN
        RAISE EXCEPTION 'Web operational signals are limited to authentication and automation' USING ERRCODE='23514';
    END IF;
    IF TG_OP='INSERT' THEN
        IF NEW.version<>1 OR NEW.action<>'observe' OR NEW.occurrences<>1
           OR NEW.level<>'WARNING' OR NEW.last_notice_at IS NOT NULL
           OR NEW.resolved_at IS NOT NULL OR NEW.first_seen>instant
           OR NOT isfinite(NEW.first_seen) OR NEW.first_seen<'0001-01-01T00:00:00Z'::timestamptz
           OR NEW.last_seen IS DISTINCT FROM NEW.first_seen THEN
            RAISE EXCEPTION 'Operational episode must start with one observation' USING ERRCODE='23514';
        END IF;
        NEW.level := NEW.signal_level;
        IF NEW.level='CRITICAL' THEN NEW.last_notice_at := NEW.first_seen; END IF;
        RETURN NEW;
    END IF;
    -- The writer supplies a signal, not a forged count, time or notification.
    IF OLD.resolved_at IS NOT NULL OR instant<OLD.last_seen
       OR ROW(NEW.level,NEW.last_seen,NEW.occurrences,NEW.last_notice_at,NEW.resolved_at)
          IS DISTINCT FROM ROW(OLD.level,OLD.last_seen,OLD.occurrences,OLD.last_notice_at,OLD.resolved_at) THEN
        RAISE EXCEPTION 'Operational episode derived state is owner controlled' USING ERRCODE='23514';
    END IF;
    IF NEW.action='resolve' THEN
        IF NEW.signal_level IS DISTINCT FROM OLD.signal_level THEN
            RAISE EXCEPTION 'Recovery cannot replace the observation' USING ERRCODE='23514';
        END IF;
        NEW.resolved_at := instant;
        -- A backup key change is announced once (#2637): its end sends
        -- nothing, so its last notice time stays the one it sent.
        IF OLD.last_notice_at IS NOT NULL AND OLD.kind<>'backup_key_changed' THEN
            NEW.last_notice_at := instant;
        END IF;
    ELSIF NEW.action='observe' THEN
        NEW.last_seen := instant;
        NEW.occurrences := CASE WHEN OLD.occurrences=9223372036854775807
            THEN OLD.occurrences ELSE OLD.occurrences+1 END;
        IF OLD.level='CRITICAL' OR NEW.signal_level='CRITICAL'
           OR instant-OLD.first_seen >= make_interval(secs=>OLD.escalation_seconds) THEN
            NEW.level := 'CRITICAL';
            -- A backup key change is announced once (#2637), when it opens
            -- CRITICAL or escalates; its episode stays open for the two-day
            -- key-change window as a reminder and never repeats.
            IF OLD.level='WARNING'
               OR (OLD.kind<>'backup_key_changed'
                   AND instant-OLD.last_notice_at >= make_interval(secs=>OLD.suppression_seconds)) THEN
                NEW.last_notice_at := instant;
            END IF;
        END IF;
    ELSE
        RAISE EXCEPTION 'Unknown operational episode action' USING ERRCODE='23514';
    END IF;
    RETURN NEW;
END;
$$;

-- The notice trigger: the baseline body (schema/operational_incidents.sql).
CREATE OR REPLACE FUNCTION public.stewardship_ops_incident_notice_v1()
RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
SET search_path TO pg_catalog,public,pg_temp AS $$
DECLARE notice_phase text;
BEGIN
    IF TG_OP='INSERT' AND NEW.level='CRITICAL' THEN notice_phase := 'opened';
    ELSIF TG_OP='UPDATE' THEN
        IF NEW.resolved_at IS NOT NULL THEN
            -- A backup key change is announced once (#2637): no notice
            -- when its key-change window ends.
            IF OLD.last_notice_at IS NOT NULL AND NEW.kind<>'backup_key_changed' THEN
                notice_phase := 'resolved';
            END IF;
        ELSIF OLD.level='WARNING' AND NEW.level='CRITICAL' THEN
            notice_phase := 'escalated';
        ELSIF NEW.last_notice_at IS DISTINCT FROM OLD.last_notice_at THEN
            notice_phase := 'repeated';
        END IF;
    END IF;
    IF notice_phase IS NOT NULL THEN
        INSERT INTO public.stewardship_ops_notice
            (id,actor_id,correlation_id,incident_id,incident_version,phase,
             level,first_seen,observed_at,occurrences)
        VALUES (gen_random_uuid(),NEW.actor_id,NEW.correlation_id,NEW.id,NEW.version,
            notice_phase,NEW.level,NEW.first_seen,
            coalesce(NEW.resolved_at,NEW.last_seen),NEW.occurrences);
    END IF;
    RETURN NEW;
END;
$$;

-- Refuse to commit unless both are installed as declared. It reads only
-- the catalog. A missing function is checked first, on its own, because
-- PostgreSQL does not short-circuit OR and the ::regprocedure casts below
-- would otherwise fail with their own error.
DO $check$
BEGIN
    IF to_regprocedure('public.stewardship_ops_incident_state_v1()') IS NULL
       OR to_regprocedure('public.stewardship_ops_incident_notice_v1()') IS NULL THEN
        RAISE EXCEPTION 'Migration 0214 (backup key change announced once) is not installed';
    END IF;
    -- The state trigger: the same enabled BEFORE INSERT OR UPDATE OR
    -- DELETE row trigger, still an invoker with its fixed search_path,
    -- holding a backup key change's last notice time on repeat and on
    -- resolution, beside the earlier rules.
    IF NOT EXISTS (SELECT 1 FROM pg_trigger t JOIN pg_proc p ON p.oid=t.tgfoid
           WHERE t.tgname='stewardship_ops_incident_state_guard'
             AND t.tgrelid='public.stewardship_ops_incident'::regclass
             AND t.tgenabled='O' AND t.tgtype=31
             AND p.oid='public.stewardship_ops_incident_state_v1()'::regprocedure
             AND NOT p.prosecdef
             AND p.proconfig=ARRAY['search_path=pg_catalog, public, pg_temp']
             AND p.prosrc ~ 'OR \(OLD\.kind<>''backup_key_changed''\s+AND instant-OLD\.last_notice_at >= make_interval\(secs=>OLD\.suppression_seconds\)\)'
             AND position('IF OLD.last_notice_at IS NOT NULL AND OLD.kind<>''backup_key_changed'' THEN' IN p.prosrc)>0
             AND position('Web operational signals are limited to authentication and automation' IN p.prosrc)>0
             AND position('Operational episode derived state is owner controlled' IN p.prosrc)>0
             AND position('make_interval(secs=>OLD.escalation_seconds)' IN p.prosrc)>0) THEN
        RAISE EXCEPTION 'Migration 0214: the operational episode state trigger is not installed as declared';
    END IF;
    -- The notice trigger: the same enabled AFTER INSERT OR UPDATE row
    -- trigger, still a definer with its fixed search_path, recording no
    -- resolved notice for a backup key change, beside the other phases.
    IF NOT EXISTS (SELECT 1 FROM pg_trigger t JOIN pg_proc p ON p.oid=t.tgfoid
           WHERE t.tgname='stewardship_ops_incident_notice'
             AND t.tgrelid='public.stewardship_ops_incident'::regclass
             AND t.tgenabled='O' AND t.tgtype=21
             AND p.oid='public.stewardship_ops_incident_notice_v1()'::regprocedure
             AND p.prosecdef
             AND p.proconfig=ARRAY['search_path=pg_catalog, public, pg_temp']
             AND position('IF OLD.last_notice_at IS NOT NULL AND NEW.kind<>''backup_key_changed'' THEN' IN p.prosrc)>0
             AND position('notice_phase := ''opened''' IN p.prosrc)>0
             AND position('notice_phase := ''escalated''' IN p.prosrc)>0
             AND position('notice_phase := ''repeated''' IN p.prosrc)>0) THEN
        RAISE EXCEPTION 'Migration 0214: the operational notice trigger is not installed as declared';
    END IF;
    IF current_setting('stewardship.migration_0214_acl') IS DISTINCT FROM (
           SELECT string_agg(p.proname||'='||p.proowner::regrole::text||'='
                             ||coalesce(p.proacl::text,'default'), ';' ORDER BY p.proname)
           FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
           WHERE n.nspname='public'
             AND p.proname IN ('stewardship_ops_incident_state_v1',
                               'stewardship_ops_incident_notice_v1')) THEN
        RAISE EXCEPTION 'Migration 0214: a replaced function changed its owner or grants';
    END IF;
END
$check$;
