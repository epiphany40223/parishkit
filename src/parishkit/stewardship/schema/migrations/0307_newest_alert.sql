-- Frozen forward migration file 0307 (the repository-wide file sequence): of several
-- alert emails about one problem that wait, such as after a mail outage, each person
-- gets the newest (#4434; background processing spec, "Alerts that waited for mail").
--
-- This file is installed by its Django migration in the jobs app and must
-- never change once released; tests/stewardship/test_schema_migration_files.py
-- pins its digest. Reversing needs its own forward migration.
--
-- Objects:
--   stewardship_ops_dispatch_write_v1 (from the baseline)  the outbox's guard of an
--     operational alert's email also takes the cancel of an unsent one with the reason
--     later_alert, and only when the email of a later notice of the same incident to
--     the same address is delivered
--
-- The function is copied whole; only that branch is new, and its one containment
-- operator is now written with its schema (#2166). CREATE OR REPLACE keeps
-- the owner and the grants; the closing DO block compares them. No row, table, trigger
-- or grant changes. An email that waits during the upgrade is judged when it is next
-- tried.
SET LOCAL check_function_bodies = false;
SET LOCAL search_path = public;

-- The function's grants, settings, owner, volatility and rights before it is
-- replaced, compared in the DO block. A transaction-local setting holds them:
-- the migration login has no TEMP privilege.
SELECT set_config('stewardship.migration_0307_acl', (
    SELECT string_agg(p.proname||'='||coalesce(p.proacl::text,'default')
            ||'/'||coalesce(p.proconfig::text,'')||'/'||p.proowner::regrole::text
            ||'/'||p.provolatile::text||'/'||p.prosecdef::text||'/'||p.proisstrict::text
            ||'/'||p.proleakproof::text||'/'||p.proparallel::text,';' ORDER BY p.proname)
    FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
    WHERE n.nspname='public' AND p.proname='stewardship_ops_dispatch_write_v1'), true);

CREATE OR REPLACE FUNCTION stewardship_ops_dispatch_write_v1(relation_name text,proposed jsonb,prior jsonb)
RETURNS boolean LANGUAGE plpgsql SET search_path TO pg_catalog,public,pg_temp AS $$
DECLARE task stewardship_task_run%ROWTYPE; message stewardship_outbox_message%ROWTYPE;
BEGIN
    IF relation_name NOT IN ('stewardship_outbox_message','stewardship_outbox_render','stewardship_outbox_event')
      OR NOT EXISTS(SELECT 1 FROM pg_locks WHERE pid=pg_backend_pid()
        AND locktype='advisory' AND classid=736220 AND objid=1 AND objsubid=2
        AND mode='ExclusiveLock' AND granted) THEN RETURN false; END IF;
    SELECT * INTO task FROM stewardship_task_run WHERE id=(proposed->>'correlation_id')::uuid;
    SELECT * INTO message FROM stewardship_outbox_message
      WHERE id=task.domain_request_id AND task_id=task.root_id AND purpose='operational';
    IF task.id IS NULL OR task.task_type<>'outbox_delivery' OR message.id IS NULL
      OR NOT EXISTS(SELECT 1 FROM stewardship_ops_recipient recipient
        JOIN stewardship_ops_cohort c ON c.id=recipient.cohort_id
        WHERE recipient.outbox_id=message.id AND recipient.id=message.semantic_key
          AND message.scope_id=c.parish_id AND message.mode=c.mode)
      OR (CASE WHEN relation_name='stewardship_outbox_message' THEN proposed->>'id'
        ELSE proposed->>'message_id' END)::uuid IS DISTINCT FROM message.id THEN RETURN false; END IF;
    IF task.state='abandoned' THEN
      RETURN task.id=message.run_id AND task.fence>=message.task_fence
        AND message.provider_deadline<=clock_timestamp() AND proposed->>'actor_id' IS NOT NULL
        AND proposed->>'action'='mark_unknown' AND proposed->>'reason'='recovery_unknown'
        AND ((relation_name='stewardship_outbox_message' AND prior->>'state'='submitting')
          OR (relation_name='stewardship_outbox_event' AND message.state='delivery_unknown'));
    END IF;
    IF task.state<>'running' OR task.worker_id IS DISTINCT FROM (proposed->>'actor_id')::uuid
      OR task.lease_expires_at<=clock_timestamp() THEN RETURN false; END IF;
    IF relation_name='stewardship_outbox_message' THEN
      IF prior IS NULL THEN RETURN false; END IF;
      IF proposed->>'action' IN ('prepared','submit') THEN
        RETURN stewardship_ops_dispatch_live_v1(message.id) AND EXISTS(
          SELECT 1 FROM stewardship_outbox_render r WHERE r.id=(proposed->>'render_id')::uuid
            AND stewardship_ops_dispatch_render_v1(to_jsonb(r),message.id));
      END IF;
      IF proposed->>'action' IN ('accept','retry_unaccepted','fail_unaccepted','mark_unknown') THEN
        RETURN prior->>'state'='submitting' AND (prior->>'run_id')::uuid=task.id
          AND (prior->>'task_fence')::bigint=task.fence AND (prior->>'worker_id')::uuid=task.worker_id
          AND proposed->>'reason' LIKE 'smtp_%';
      END IF;
      IF proposed->>'action'='cancel_unsent' AND proposed->>'reason'='recipient_revoked' THEN
        RETURN NOT EXISTS(SELECT 1 FROM stewardship_ops_recipient recipient
          CROSS JOIN stewardship_system_configuration runtime
          JOIN stewardship_address_rule a ON a.configuration_id=runtime.active_configuration_id
            AND a.roles OPERATOR(pg_catalog.@>) '["administrator"]'::jsonb
          WHERE recipient.outbox_id=message.id AND a.email=recipient.address);
      END IF;
      IF proposed->>'action'='cancel_unsent' AND proposed->>'reason'='preparation_failed' THEN
        RETURN EXISTS(SELECT 1 FROM stewardship_ops_recipient recipient
          JOIN stewardship_ops_cohort c ON c.id=recipient.cohort_id
          JOIN stewardship_task_run original ON original.id=c.run_id
          WHERE recipient.outbox_id=message.id
            AND (SELECT count(*) FROM stewardship_ops_recipient WHERE cohort_id=c.id)<c.recipient_count
            AND (SELECT state FROM stewardship_task_run WHERE root_id=original.root_id
              ORDER BY retry_sequence DESC LIMIT 1) IN ('failed','cancelled'));
      END IF;
      -- A later notice of the same incident reached this person (#4434). The
      -- incident's version orders its notices, whatever the clock said.
      IF proposed->>'action'='cancel_unsent' AND proposed->>'reason'='later_alert' THEN
        RETURN EXISTS(SELECT 1 FROM stewardship_ops_recipient recipient
          JOIN stewardship_ops_cohort c ON c.id=recipient.cohort_id
          JOIN stewardship_ops_notice n ON n.id=c.notice_id
          JOIN stewardship_ops_notice later ON later.incident_id=n.incident_id
            AND later.incident_version>n.incident_version
          JOIN stewardship_ops_cohort later_cohort ON later_cohort.notice_id=later.id
          JOIN stewardship_ops_recipient other ON other.cohort_id=later_cohort.id
            AND other.address=recipient.address
          JOIN stewardship_outbox_message sent ON sent.id=other.outbox_id
          WHERE recipient.outbox_id=message.id AND sent.state='delivered');
      END IF;
      RETURN false;
    END IF;
    IF relation_name='stewardship_outbox_render' THEN
      RETURN prior IS NULL AND message.state IN ('pending','retry_wait')
        AND stewardship_ops_dispatch_live_v1(message.id)
        AND stewardship_ops_dispatch_render_v1(proposed,message.id);
    END IF;
    RETURN prior IS NULL AND proposed->>'action'=message.action
      AND (proposed->>'version')::bigint=message.version;
END $$;

-- Refuse to commit unless exactly this body is installed, once, with the owner,
-- grants and settings it had, and the outbox's guard still calls it. It reads only the
-- catalog.
DO $check$
BEGIN
    IF (SELECT count(*) FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
        WHERE n.nspname='public' AND p.proname='stewardship_ops_dispatch_write_v1')<>1
       OR NOT EXISTS (SELECT 1 FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
        WHERE n.nspname='public' AND p.proname='stewardship_ops_dispatch_write_v1'
          AND NOT p.prosecdef AND p.provolatile='v'
          AND p.proconfig=ARRAY['search_path=pg_catalog, public, pg_temp']
          AND md5(p.prosrc)='efa31e8decda9eec63ea6ae4c71a6920') THEN
        RAISE EXCEPTION 'Migration 0307: the guard is not installed as written';
    END IF;
    IF EXISTS (SELECT 1 FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
        JOIN pg_class c ON c.oid='public.stewardship_ops_notice'::regclass
        WHERE n.nspname='public' AND p.proname='stewardship_ops_dispatch_write_v1'
          AND p.proowner<>c.relowner) THEN
        RAISE EXCEPTION 'Migration 0307: the guard has another owner than the tables';
    END IF;
    IF current_setting('stewardship.migration_0307_acl') IS DISTINCT FROM (
    SELECT string_agg(p.proname||'='||coalesce(p.proacl::text,'default')
            ||'/'||coalesce(p.proconfig::text,'')||'/'||p.proowner::regrole::text
            ||'/'||p.provolatile::text||'/'||p.prosecdef::text||'/'||p.proisstrict::text
            ||'/'||p.proleakproof::text||'/'||p.proparallel::text,';' ORDER BY p.proname)
    FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
    WHERE n.nspname='public' AND p.proname='stewardship_ops_dispatch_write_v1') THEN
        RAISE EXCEPTION 'Migration 0307 changed the guard''s grants, owner or settings';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_trigger t JOIN pg_proc p ON p.oid=t.tgfoid
        WHERE t.tgrelid=to_regclass('public.stewardship_outbox_message')
          AND NOT t.tgisinternal AND t.tgenabled='O'
          -- BEFORE (2), each row (1), UPDATE (16).
          AND t.tgtype::integer & 19 = 19
          AND t.tgfoid=to_regprocedure('public.stewardship_family_dispatch_write_v1()')
          AND strpos(p.prosrc,'public.stewardship_ops_dispatch_write_v1(')>0) THEN
        RAISE EXCEPTION 'Migration 0307: the guard is not attached';
    END IF;
END
$check$;
