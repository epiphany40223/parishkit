-- Frozen forward migration file 0226 (the repository-wide file sequence,
-- number assigned centrally in docs/plans/stewardship/migration-numbers.toml):
-- repeated operational alert notices back off (#2986; background
-- processing spec, "Critical errors and notification"). This file is
-- installed by its Django migration in the jobs app and must never change
-- once released; tests/stewardship/test_schema_migration_files.py pins its
-- digest and checks its copy of the replaced baseline function against
-- schema/operational_incidents.sql. Reversing needs its own forward
-- migration.
--
-- An open CRITICAL episode repeated its notice every suppression window
-- (15 minutes by default) for as long as it stayed open, day and night:
-- one failing ParishSoft refresh sent 25 alert emails to every Admin in
-- about 18 hours, 17 of them for overdue parish data (source_stale) in
-- four night hours, while the refresh failure (source_refresh_failed)
-- that caused it sent its own. One function changes:
--
--   stewardship_ops_incident_state_v1   the episode state trigger: the
--     gap before a repeat is the episode's age at its last notice, at
--     least its bound suppression window and at most a day, so with 15
--     minutes repeats go out 15 m, 30 m, 1 h, 2 h, 4 h, 8 h, 16 h and
--     32 h after the episode opened, then once a day; and a source_stale
--     episode skips a due repeat while an open source_refresh_failed
--     episode has sent a notice within that same gap (it still opens and
--     resolves with a notice), so each gap carries a reminder from one of
--     the two but not both. The backup key change rule (#2637, migration
--     0214) is unchanged. It is an invoker with a fixed search_path and
--     stays one (the statement names its search_path again).
--
-- The notice trigger (stewardship_ops_incident_notice_v1) is unchanged: it
-- records a repeat whenever the state trigger moves the last notice time.
-- The rule reads only the episode's own row and the open source refresh
-- failure's last notice time, so an episode already open when this
-- commits follows it at its next observation: no row is written here, and
-- no episode needs editing by hand. suppression_seconds stays bound and
-- immutable (stewardship_ops_incident_mutable_v1 is unchanged), now as the
-- first repeat's gap.
--
-- CREATE OR REPLACE keeps the function's owner, grants and trigger
-- binding. The file ends with a DO block that refuses to commit unless the
-- new body is installed as declared, still bound to its trigger, with its
-- owner and grants unchanged.
SET LOCAL check_function_bodies = false;
SET LOCAL search_path = public;

-- The function's owner and grants before the replacement, compared in the
-- DO block. A transaction-local setting holds them, not a temporary table:
-- the migration login has no TEMP privilege.
SELECT set_config('stewardship.migration_0226_acl', (
    SELECT string_agg(p.proname||'='||p.proowner::regrole::text||'='
                      ||coalesce(p.proacl::text,'default'), ';' ORDER BY p.proname)
    FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
    WHERE n.nspname='public'
      AND p.proname='stewardship_ops_incident_state_v1'), true);

-- The state trigger: the baseline body (schema/operational_incidents.sql).
CREATE OR REPLACE FUNCTION public.stewardship_ops_incident_state_v1()
RETURNS trigger LANGUAGE plpgsql SET search_path TO pg_catalog,public,pg_temp AS $$
DECLARE instant timestamptz := statement_timestamp();
        repeat_gap interval;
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
            -- Every other kind repeats with backoff (#2986): the gap after
            -- its last notice is the episode's age at that notice, at least
            -- its bound suppression window and at most a day, as repeat_gap
            -- in jobs/operational_policy.py decides. Overdue parish data
            -- (source_stale) skips a due repeat while an open refresh
            -- failure (source_refresh_failed), its usual cause, has sent a
            -- notice within that same gap: one cause sends one stream of
            -- reminders, yet every gap still carries a reminder from one of
            -- the two. (The failure re-notifies only on another final
            -- failure, and source health checks its recovery only once data
            -- is no longer overdue, so holding for as long as it is open
            -- could silence overdue data all night.)
            repeat_gap := LEAST(make_interval(secs=>86400),
                GREATEST(make_interval(secs=>OLD.suppression_seconds),
                         OLD.last_notice_at-OLD.first_seen));
            IF OLD.level='WARNING'
               OR (OLD.kind<>'backup_key_changed'
                   AND instant-OLD.last_notice_at >= repeat_gap
                   AND NOT (OLD.kind='source_stale' AND EXISTS (
                       SELECT 1 FROM public.stewardship_ops_incident f
                       WHERE f.kind='source_refresh_failed' AND f.resolved_at IS NULL
                         AND f.last_notice_at > instant-repeat_gap))) THEN
                NEW.last_notice_at := instant;
            END IF;
        END IF;
    ELSE
        RAISE EXCEPTION 'Unknown operational episode action' USING ERRCODE='23514';
    END IF;
    RETURN NEW;
END;
$$;

-- Refuse to commit unless it is installed as declared. It reads only the
-- catalog. A missing function is checked first, on its own, because
-- PostgreSQL does not short-circuit OR and the ::regprocedure cast below
-- would otherwise fail with its own error.
DO $check$
BEGIN
    IF to_regprocedure('public.stewardship_ops_incident_state_v1()') IS NULL THEN
        RAISE EXCEPTION 'Migration 0226 (operational alert repeats back off) is not installed';
    END IF;
    -- The same enabled BEFORE INSERT OR UPDATE OR DELETE row trigger,
    -- still an invoker with its fixed search_path, backing off repeats and
    -- holding source_stale's only while the open refresh failure notified
    -- within the gap, beside the earlier rules, with the fixed-interval
    -- repeat gone.
    IF NOT EXISTS (SELECT 1 FROM pg_trigger t JOIN pg_proc p ON p.oid=t.tgfoid
           WHERE t.tgname='stewardship_ops_incident_state_guard'
             AND t.tgrelid='public.stewardship_ops_incident'::regclass
             AND t.tgenabled='O' AND t.tgtype=31
             AND p.oid='public.stewardship_ops_incident_state_v1()'::regprocedure
             AND NOT p.prosecdef
             AND p.proconfig=ARRAY['search_path=pg_catalog, public, pg_temp']
             AND p.prosrc ~ 'repeat_gap := LEAST\(make_interval\(secs=>86400\),\s+GREATEST\(make_interval\(secs=>OLD\.suppression_seconds\),\s+OLD\.last_notice_at-OLD\.first_seen\)\);'
             AND position('AND instant-OLD.last_notice_at >= repeat_gap' IN p.prosrc)>0
             AND p.prosrc ~ 'AND NOT \(OLD\.kind=''source_stale'' AND EXISTS \(\s+SELECT 1 FROM public\.stewardship_ops_incident f\s+WHERE f\.kind=''source_refresh_failed'' AND f\.resolved_at IS NULL\s+AND f\.last_notice_at > instant-repeat_gap\)\)'
             AND position('>= make_interval(secs=>OLD.suppression_seconds)' IN p.prosrc)=0
             AND position('OR (OLD.kind<>''backup_key_changed''' IN p.prosrc)>0
             AND position('IF OLD.last_notice_at IS NOT NULL AND OLD.kind<>''backup_key_changed'' THEN' IN p.prosrc)>0
             AND position('Web operational signals are limited to authentication and automation' IN p.prosrc)>0
             AND position('Operational episode derived state is owner controlled' IN p.prosrc)>0
             AND position('make_interval(secs=>OLD.escalation_seconds)' IN p.prosrc)>0) THEN
        RAISE EXCEPTION 'Migration 0226: the operational episode state trigger is not installed as declared';
    END IF;
    IF current_setting('stewardship.migration_0226_acl') IS DISTINCT FROM (
           SELECT string_agg(p.proname||'='||p.proowner::regrole::text||'='
                             ||coalesce(p.proacl::text,'default'), ';' ORDER BY p.proname)
           FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
           WHERE n.nspname='public'
             AND p.proname='stewardship_ops_incident_state_v1') THEN
        RAISE EXCEPTION 'Migration 0226: the replaced function changed its owner or grants';
    END IF;
END
$check$;
