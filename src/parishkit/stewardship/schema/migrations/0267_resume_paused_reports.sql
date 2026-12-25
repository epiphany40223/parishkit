-- Frozen forward migration file 0267 (the repository-wide file sequence,
-- assigned by the coordinator): resuming campaign mail leaves out the report
-- emails of a paused report (#3783).
--
-- This file is installed by its Django migration in the campaigns app and must
-- never change once released; tests/stewardship/test_schema_migration_files.py
-- pins its digest. Reversing needs its own forward migration.
--
-- Object:
--   stewardship_delivery_digest_recovery   no longer lists a paused report
--
-- A paused report makes no scheduled send, whatever it owes from before its
-- pause: that send waits for the report's own Resume (#3779). The view still
-- listed it, so the resume preview counted an email that did not go out, and
-- confirming created a pending occurrence for it. Everything else reads this
-- one view: the summary with the preview's signed counts, the guard that
-- compares them and stewardship_delivery_recover_digests_v1, which creates the
-- occurrences. So they agree, and none of them changes here.
--
-- "Paused" is campaigns/report_values.py paused_since: the last interval of
-- the current revision's paused_ranges has no end. Only the last can be open.
--
-- The view is copied whole from its newest definition (0161's), with only that
-- condition added. No file gives it a grant, only the baseline's REVOKE ALL
-- from PUBLIC; CREATE OR REPLACE VIEW keeps owner, grants and options, and the
-- closing DO block compares them with what was recorded first.
--
-- No row changes. A pending occurrence that an earlier resume created for a
-- report that is still paused stays as it is. Nothing sends it, and it is no
-- longer counted; the report's own Resume (or any change of the report)
-- replaces it, as it does every open occurrence of the revision before it.
SET LOCAL check_function_bodies = false;
SET LOCAL search_path = public;

-- The owner, grants and options of the view and of the summary over it before
-- the replacement, compared in the DO block. A transaction-local setting holds
-- them: the migration login has no TEMP privilege.
SELECT set_config('stewardship.migration_0267_acl', (
    SELECT string_agg(c.relname||'='||c.relowner::regrole::text||'/'
            ||coalesce(c.relacl::text,'default')||'/'||coalesce(c.reloptions::text,''),
        ';' ORDER BY c.relname)
    FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
    WHERE n.nspname='public' AND c.relname IN ('stewardship_delivery_digest_recovery',
        'stewardship_delivery_digest_recovery_summary')), true);

CREATE OR REPLACE VIEW public.stewardship_delivery_digest_recovery AS
WITH definitions AS (
    SELECT c.id AS campaign_id,c.production_cycle,d.id AS definition_id,
        d.version AS definition_version,d.current_revision_id AS revision_id,d.kind,
        p.start_date,p.end_date
    FROM public.stewardship_system_configuration r
    JOIN public.stewardship_campaign c ON c.id=r.current_campaign_id
    JOIN public.stewardship_campaign_configuration p ON p.id=c.active_configuration_id
    JOIN public.stewardship_schedule_definition d ON d.campaign_id=c.id
    WHERE r.mode='production' AND c.delivery_paused
        AND d.kind='report' AND d.current_revision_id IS NOT NULL
        -- A paused report makes no send until its own Resume (#3783).
        AND NOT EXISTS(SELECT 1 FROM public.stewardship_schedule_revision v
            WHERE v.id=d.current_revision_id
              AND v.values->'paused_ranges'->-1->'end'='null'::jsonb)
), originals AS (
    -- Every send of a report email (#1786) due by now, wherever its rule
    -- puts it (before the campaign starts or after it ends too).
    SELECT d.*,due.slot,due.due_at
    FROM definitions d CROSS JOIN LATERAL public.stewardship_report_slots_v1(
        d.definition_id,public.stewardship_campaign_now_v1()) due
), inputs AS (
    SELECT d.campaign_id,d.definition_id,d.definition_version,d.revision_id,d.kind,
        o.id AS occurrence_id,o.version AS occurrence_version,o.slot,o.due_at,
        o.state,w.task_versions,w.outbox_version,
        coalesce(w.blocking,false) OR o.state='delivery_unknown' AS uncertain,
        report.occurrence_id IS NOT NULL AS prepared
    FROM definitions d
    JOIN public.stewardship_schedule_occurrence o ON o.revision_id=d.revision_id
        AND o.production_cycle=d.production_cycle AND o.mode='production' AND o.target='admins'
        AND o.due_at<=public.stewardship_campaign_now_v1()
        AND o.state IN ('pending','running','delivery_unknown')
    LEFT JOIN public.stewardship_schedule_work_row w ON w.id=o.id
    LEFT JOIN public.stewardship_report_email_work_row report ON report.occurrence_id=o.id
    WHERE NOT public.stewardship_schedule_slot_excluded_v1(d.definition_id,'production','admins',o.slot)
      AND o.slot NOT LIKE 'manual:%'
    UNION ALL
    SELECT d.campaign_id,d.definition_id,d.definition_version,d.revision_id,d.kind,
        NULL::uuid,NULL::bigint,d.slot,d.due_at,'pending',NULL::numeric,NULL::numeric,false,false
    FROM originals d
    WHERE d.due_at<=public.stewardship_campaign_now_v1()
        AND NOT public.stewardship_schedule_slot_excluded_v1(d.definition_id,'production','admins',d.slot)
        AND NOT EXISTS(SELECT 1 FROM public.stewardship_schedule_occurrence o
            WHERE o.revision_id=d.revision_id AND o.production_cycle=d.production_cycle
                AND o.mode='production' AND o.target='admins' AND o.slot=d.slot)
), blocked AS (
    -- A report still discovering/capturing/fanning out must reach its ordinary
    -- safe point. The Admin never steals a worker lease or freezes a partial
    -- recipient set. Include its version in the exact confirmation fingerprint.
    SELECT p.definition_id,sum(p.version) AS versions,bool_or(p.phase NOT IN ('complete','cancelled')) AS preparing
    FROM (
        SELECT definition_id,revision_id,version,phase FROM public.stewardship_report_email_preparation p
        WHERE mode='production' AND NOT EXISTS(
            SELECT 1 FROM public.stewardship_report_email_manual_request m WHERE m.id=p.id)
    ) p JOIN definitions d ON d.definition_id=p.definition_id AND d.revision_id=p.revision_id
    GROUP BY p.definition_id
)
SELECT i.*,coalesce(b.versions,0) AS preparation_versions,
    coalesce(b.preparing,false) OR bool_or(i.uncertain) OVER (PARTITION BY i.definition_id) AS blocked
FROM inputs i LEFT JOIN blocked b ON b.definition_id=i.definition_id;

-- Refuse to commit unless the view is the one written here, with the
-- owner, grants and options it had, and is still what the summary and the
-- recovery function read. It reads only the catalog.
DO $check$
DECLARE definition text := pg_get_viewdef('public.stewardship_delivery_digest_recovery'::regclass);
BEGIN
    -- 0161's own text still reads the report records; only this file's reads
    -- the pauses.
    IF strpos(definition,'stewardship_report_slots_v1')=0
       OR strpos(definition,'stewardship_report_email_work_row')=0
       OR strpos(definition,'''paused_ranges''')=0 THEN
        RAISE EXCEPTION 'Migration 0267 did not replace stewardship_delivery_digest_recovery';
    END IF;
    IF NOT EXISTS(SELECT 1 FROM pg_depend d JOIN pg_rewrite r ON r.oid=d.objid
        WHERE r.ev_class=to_regclass('public.stewardship_delivery_digest_recovery_summary')
            AND d.refobjid='public.stewardship_delivery_digest_recovery'::regclass)
       OR NOT EXISTS(SELECT 1 FROM pg_proc p
        WHERE p.oid=to_regprocedure('public.stewardship_delivery_recover_digests_v1(uuid)')
            AND p.prosecdef
            AND strpos(p.prosrc,'FROM public.stewardship_delivery_digest_recovery p')>0) THEN
        RAISE EXCEPTION 'Migration 0267: the resume no longer counts and creates from the view';
    END IF;
    IF current_setting('stewardship.migration_0267_acl', true) IS DISTINCT FROM (
        SELECT string_agg(c.relname||'='||c.relowner::regrole::text||'/'
                ||coalesce(c.relacl::text,'default')||'/'||coalesce(c.reloptions::text,''),
            ';' ORDER BY c.relname)
        FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
        WHERE n.nspname='public' AND c.relname IN ('stewardship_delivery_digest_recovery',
            'stewardship_delivery_digest_recovery_summary')) THEN
        RAISE EXCEPTION 'Migration 0267 changed the recovery views'' owner, grants or options';
    END IF;
END
$check$;
