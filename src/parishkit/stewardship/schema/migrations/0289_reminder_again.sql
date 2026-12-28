-- Frozen forward migration file 0289 (the repository-wide file sequence): a
-- reminder skipped while its Family could not be emailed may be made again (#4056).
--
-- This file is installed by its Django migration in the campaigns app and must
-- never change once released; tests/stewardship/test_schema_migration_files.py
-- pins its digest. Reversing needs its own forward migration.
--
-- stewardship_initial_recovery_valid_v1, whole from the baseline, admitted a fresh
-- attempt of an invitation only. It now admits one of a reminder too, under more
-- rules: the reminder was skipped, never tried, for the same two reasons, its
-- Family had the invitation before the reminder's time, and no later reminder has
-- work for the Family or falls due within the hour. Its answer for an invitation
-- stays the same, so the previous release works beside it: that release never asks
-- for a reminder.
--
-- stewardship_restore_hold_candidates_v1, whole from 0017, names the emails that a
-- Restore review must hold, since they may have gone out after the backup. A reminder
-- skipped for the two reasons is one of them now: the lost history may have made it
-- again and sent it. The rest of its answer stays the same; beside it the previous
-- release only holds more.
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
SELECT set_config('stewardship.migration_0289_acl', (
    SELECT string_agg(p.proname||'='||coalesce(p.proacl::text,'default')
            ||'/'||coalesce(p.proconfig::text,'')||'/'||p.proowner::regrole::text
            ||'/'||p.provolatile::text||'/'||p.prosecdef::text||'/'||p.proisstrict::text
            ||'/'||p.proleakproof::text||'/'||p.proparallel::text,';' ORDER BY p.proname,p.oid)
    FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
    WHERE n.nspname='public' AND p.proname IN ('stewardship_initial_recovery_valid_v1','stewardship_restore_hold_candidates_v1')), true);

CREATE OR REPLACE FUNCTION public.stewardship_initial_recovery_valid_v1(proposed jsonb)
RETURNS boolean LANGUAGE plpgsql
SET search_path TO pg_catalog,public,pg_temp AS $$
DECLARE family uuid; campaign uuid; event_time timestamptz; prior_deliverable boolean;
    purpose text; own uuid := (proposed->>'definition_id')::uuid;
    due timestamptz := (proposed->>'due_at')::timestamptz;
    generation bigint := (proposed->>'recovery_generation')::bigint;
    predecessor public.stewardship_schedule_occurrence%ROWTYPE;
BEGIN
    IF generation=0 THEN RETURN true; END IF;
    SELECT f.id,f.campaign_id,d.kind INTO family,campaign,purpose
    FROM public.stewardship_family_campaign f
    JOIN public.stewardship_schedule_definition d ON d.campaign_id=f.campaign_id
    WHERE d.id=(proposed->>'definition_id')::uuid AND d.kind IN ('initial','reminder')
      AND proposed->>'target'='family:'||f.id::text AND proposed->>'slot'='once'
      AND f.active AND f.email_eligible AND f.email_deliverable
      AND (proposed->>'mode'<>'production' OR f.effective_submission_id IS NULL);
    IF family IS NULL OR NOT EXISTS (
        SELECT 1 FROM public.stewardship_schedule_revision v
        JOIN public.stewardship_campaign c ON c.id=v.campaign_id
        JOIN public.stewardship_campaign_configuration p ON p.id=c.active_configuration_id
        WHERE v.id=(proposed->>'revision_id')::uuid
          AND v.due_at=(proposed->>'due_at')::timestamptz
          AND v.due_at<=public.stewardship_campaign_now_v1()
          AND public.stewardship_campaign_now_v1()<p.ends_at
    ) OR EXISTS (
        SELECT 1 FROM public.stewardship_submission s
        JOIN public.stewardship_campaign_credentials c ON c.campaign_id=campaign
        WHERE proposed->>'mode'='testing' AND s.family_id=family
          AND s.mode='test' AND s.rehearsal_epoch_id=c.rehearsal_epoch_id
    ) OR EXISTS (
        SELECT 1 FROM public.stewardship_restore_delivery_hold h
        WHERE h.definition_id=(proposed->>'definition_id')::uuid
          AND h.mode=proposed->>'mode' AND h.target=proposed->>'target'
          AND h.slot=proposed->>'slot' AND h.state IN ('unreviewed','assumed_delivered')
    ) THEN RETURN false; END IF;
    SELECT h.created_at INTO event_time FROM public.stewardship_family_eligibility h
    WHERE h.family_id=family AND h.family_version=generation AND h.email_deliverable;
    SELECT h.email_deliverable INTO prior_deliverable
    FROM public.stewardship_family_eligibility h
    WHERE h.family_id=family AND h.family_version<generation
    ORDER BY h.family_version DESC LIMIT 1;
    IF event_time IS NULL OR prior_deliverable IS DISTINCT FROM false THEN RETURN false; END IF;
    SELECT * INTO predecessor FROM public.stewardship_schedule_occurrence o
    WHERE o.definition_id=(proposed->>'definition_id')::uuid
      AND o.revision_id=(proposed->>'revision_id')::uuid
      AND o.mode=proposed->>'mode' AND o.target=proposed->>'target'
      AND o.slot=proposed->>'slot'
      AND o.production_cycle=(proposed->>'production_cycle')::bigint
    ORDER BY o.recovery_generation DESC LIMIT 1;
    IF predecessor.id IS NULL OR predecessor.state NOT IN ('failed','skipped')
       OR (predecessor.state='skipped' AND predecessor.reason NOT IN ('no_deliverable_recipient','family_ineligible'))
       OR predecessor.recovery_generation>=generation OR predecessor.updated_at>=event_time
       OR EXISTS (
           SELECT 1 FROM public.stewardship_schedule_occurrence o
           WHERE o.definition_id=(proposed->>'definition_id')::uuid
             AND o.mode=proposed->>'mode' AND o.target=proposed->>'target'
             AND o.slot=proposed->>'slot'
             AND o.state IN ('pending','running','delivery_unknown','succeeded')
       ) THEN RETURN false; END IF;
    IF purpose='reminder' AND (
        -- No email of this reminder, of any version, was ever tried.
        predecessor.state<>'skipped' OR EXISTS (
            SELECT 1 FROM public.stewardship_schedule_occurrence o
            LEFT JOIN public.stewardship_outbox_message m ON m.id=o.outbox_id
            WHERE o.definition_id=own AND o.mode=proposed->>'mode'
              AND o.target=proposed->>'target' AND (o.state<>'skipped' OR m.attempt>0)
        ) OR EXISTS (
            SELECT 1 FROM public.stewardship_schedule_fulfillment u
            WHERE u.definition_id=own AND u.mode=proposed->>'mode'
              AND u.target=proposed->>'target' AND u.slot=proposed->>'slot'
        -- A later reminder has work for the Family, or is about to. Planning keeps
        -- two hours; one here, so its earlier clock reading never disagrees.
        ) OR EXISTS (
            SELECT 1 FROM public.stewardship_schedule_definition d
            JOIN public.stewardship_schedule_occurrence o ON o.definition_id=d.id
            WHERE d.campaign_id=campaign AND d.kind='reminder' AND d.id<>own
              AND o.mode=proposed->>'mode' AND o.target=proposed->>'target'
              AND (o.due_at,d.id)>(due,own)
        ) OR EXISTS (
            SELECT 1 FROM public.stewardship_schedule_definition d
            JOIN public.stewardship_schedule_revision v ON v.id=d.current_revision_id
            WHERE d.campaign_id=campaign AND d.kind='reminder' AND d.id<>own
              AND (v.due_at,d.id)>(due,own)
              AND v.due_at<=public.stewardship_campaign_now_v1()+interval '1 hour'
        -- The invitation reached the Family before this reminder's time (#2563).
        ) OR NOT (EXISTS (
            SELECT 1 FROM public.stewardship_schedule_definition d
            JOIN public.stewardship_schedule_fulfillment u ON u.definition_id=d.id
            WHERE d.campaign_id=campaign AND d.kind='initial' AND u.slot='once'
              AND u.mode=proposed->>'mode' AND u.target=proposed->>'target'
              AND u.disposition='delivered' AND u.created_at<due
        ) OR EXISTS (
            SELECT 1 FROM public.stewardship_schedule_definition d
            JOIN public.stewardship_restore_delivery_hold h ON h.definition_id=d.id
            WHERE d.campaign_id=campaign AND d.kind='initial' AND h.slot='once'
              AND h.mode=proposed->>'mode' AND h.target=proposed->>'target'
              AND h.state='assumed_delivered'
        ))
    ) THEN RETURN false; END IF;
    RETURN proposed->>'occurrence_key'=encode(sha256(convert_to(
        '["'||(proposed->>'revision_id')||'","'||(proposed->>'mode')||'","'
        ||(proposed->>'target')||'","'||(proposed->>'slot')||'",'||generation::text
        ||CASE WHEN coalesce((proposed->>'production_cycle')::bigint,0)>0
            THEN ',["production_cycle",'||(proposed->>'production_cycle')||']' ELSE '' END||']',
        'UTF8')),'hex');
END $$;

CREATE OR REPLACE FUNCTION public.stewardship_restore_hold_candidates_v1() RETURNS TABLE(definition_id uuid, target text)
LANGUAGE sql STABLE SET search_path TO pg_catalog,public,pg_temp AS $$
    SELECT slot.definition_id,slot.target FROM (
        SELECT d.id AS definition_id,d.kind,v.id AS revision_id,c.production_cycle,
            'family:'||f.id::text AS target,r.restore_id
        FROM public.stewardship_system_configuration r
        JOIN public.stewardship_campaign c ON c.id=r.current_campaign_id
        JOIN public.stewardship_schedule_definition d ON d.campaign_id=c.id
        JOIN public.stewardship_schedule_revision v ON v.id=d.current_revision_id
        JOIN public.stewardship_family_campaign f ON f.campaign_id=c.id
        WHERE r.restore_review_required AND r.mode='production' AND r.restore_activated_at IS NOT NULL
          AND d.kind IN ('initial','reminder') AND d.removed_at IS NULL
          AND v.due_at<=r.restore_activated_at
    ) slot
    WHERE NOT public.stewardship_schedule_slot_excluded_v1(slot.definition_id,'production',slot.target,'once')
      -- Held by this restore already, however it was decided.
      AND NOT EXISTS(SELECT 1 FROM public.stewardship_restore_delivery_hold mine
          WHERE mine.restore_id=slot.restore_id AND mine.definition_id=slot.definition_id
            AND mine.mode='production' AND mine.target=slot.target AND mine.slot='once')
      AND NOT EXISTS(SELECT 1 FROM public.stewardship_schedule_occurrence o
          LEFT JOIN public.stewardship_outbox_message m ON m.id=o.outbox_id
          WHERE o.definition_id=slot.definition_id AND o.mode='production' AND o.target=slot.target
            AND o.slot='once' AND (o.state='delivery_unknown' OR m.state IN ('submitting','delivery_unknown')))
      AND (EXISTS(SELECT 1 FROM public.stewardship_schedule_occurrence o
              WHERE o.definition_id=slot.definition_id AND o.revision_id=slot.revision_id
                AND o.production_cycle=slot.production_cycle AND o.mode='production'
                AND o.target=slot.target AND o.slot='once' AND o.state IN ('pending','running'))
          OR NOT EXISTS(SELECT 1 FROM public.stewardship_schedule_occurrence o
              WHERE o.definition_id=slot.definition_id AND o.revision_id=slot.revision_id
                AND o.production_cycle=slot.production_cycle AND o.mode='production'
                AND o.target=slot.target AND o.slot='once')
          OR EXISTS(
              SELECT 1 FROM (SELECT o.state,o.reason FROM public.stewardship_schedule_occurrence o
                  WHERE o.definition_id=slot.definition_id AND o.revision_id=slot.revision_id
                    AND o.production_cycle=slot.production_cycle AND o.mode='production'
                    AND o.target=slot.target AND o.slot='once'
                  ORDER BY o.recovery_generation DESC,o.created_at DESC LIMIT 1) latest
              WHERE (latest.state='failed' AND slot.kind='initial') OR (latest.state='skipped'
                  AND latest.reason IN ('no_deliverable_recipient','family_ineligible'))))
$$;

-- Refuse to commit unless exactly these functions are installed, with the owner,
-- grants and settings they had. It reads only the catalog.
DO $check$
BEGIN
    IF (SELECT count(*) FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
        WHERE n.nspname='public' AND p.proname IN ('stewardship_initial_recovery_valid_v1','stewardship_restore_hold_candidates_v1'))<>2
       OR (SELECT count(*) FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
        WHERE n.nspname='public' AND NOT p.prosecdef
          AND p.proconfig=ARRAY['search_path=pg_catalog, public, pg_temp']
          AND (p.proname,p.provolatile::text,md5(p.prosrc)) IN (
            ('stewardship_initial_recovery_valid_v1','v','24641395dcf3fc33ba4c7b4ba5c522b0'),
            ('stewardship_restore_hold_candidates_v1','s','f9fd0c536118dd36581b96442506f98c')))<>2 THEN
        RAISE EXCEPTION 'Migration 0289: the two functions are not installed as written';
    END IF;
    IF current_setting('stewardship.migration_0289_acl') IS DISTINCT FROM (
        SELECT string_agg(p.proname||'='||coalesce(p.proacl::text,'default')
            ||'/'||coalesce(p.proconfig::text,'')||'/'||p.proowner::regrole::text
            ||'/'||p.provolatile::text||'/'||p.prosecdef::text||'/'||p.proisstrict::text
            ||'/'||p.proleakproof::text||'/'||p.proparallel::text,';' ORDER BY p.proname,p.oid)
    FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
    WHERE n.nspname='public' AND p.proname IN ('stewardship_initial_recovery_valid_v1','stewardship_restore_hold_candidates_v1')) THEN
        RAISE EXCEPTION 'Migration 0289 changed a replaced function''s grants, owner or settings';
    END IF;
END
$check$;
