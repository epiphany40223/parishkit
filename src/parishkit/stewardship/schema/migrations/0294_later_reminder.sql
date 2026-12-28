-- Frozen forward migration file 0294 (the repository-wide file sequence):
-- an earlier reminder is not sent once a later one reached the Family (#4145;
-- background-processing spec "An earlier reminder after a later one"). This
-- file is installed by the Django migration that names it in FROZEN_SQL and
-- must never change once released; tests/stewardship/test_schema_migration_files.py
-- pins its digest and checks that its copy of the replaced view equals the
-- fresh-install baseline's (schema/delivery_recovery.sql). Reversing needs
-- its own forward migration.
--
-- A reminder whose text or time was changed, or that was sent to the rest, gets
-- a new version, which Family planning owes every Family without it. A Family
-- that a later reminder has reached, or may have, skips it (later_reminder).
-- Family planning and the counts (Python) apply that rule; this file makes the
-- paused-delivery resume plan apply it too:
--
--   stewardship_delivery_family_recovery  the resume plan (0211's view): it
--                                         materializes nothing of such a
--                                         reminder for such a Family, and skips
--                                         an existing pending occurrence of it
--                                         as later_reminder, never selecting it.
--                                         Of several waiting reminders it selects
--                                         the last by their own times, which a
--                                         resend at a later time doesn't change
--
-- Everything else in the view is 0211's. No table, row or grant changes.
-- CREATE OR REPLACE VIEW keeps the view's columns, owner and grants and the
-- summary built on it; the file runs again whole. It ends with a DO block that
-- refuses to commit unless the new definition is installed and the summary and
-- grants are unchanged.

SET LOCAL check_function_bodies = false;
SET LOCAL search_path = public;

-- The resume plan's grants before the replacement, compared in the DO
-- block. A transaction-local setting holds them: the migration login has
-- no TEMP privilege.
SELECT set_config('stewardship.migration_0294_acl', (
    SELECT string_agg(c.relname||'='||coalesce(c.relacl::text,'default'),';' ORDER BY c.relname)
    FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
    WHERE n.nspname='public' AND c.relname IN ('stewardship_delivery_family_recovery',
        'stewardship_delivery_family_recovery_summary')), true);

CREATE OR REPLACE VIEW public.stewardship_delivery_family_recovery AS
WITH scope AS (
    -- workgroup_duids: the campaign's Reminder WorkGroup members (#861, #866),
    -- read as source.workgroups.excluded_duids reads them (#1305). A cleared
    -- setting stops applying at once; while one is set, the current
    -- snapshot's recorded read applies whichever name it was read for, so a
    -- rename keeps the previous WorkGroup's Families until a refresh reads
    -- the new name.
    SELECT c.id,c.production_cycle,p.ends_at,(
        SELECT s.cursor->'load'->'reminder_workgroup'->'family_duids'
        FROM public.stewardship_source_current sc
        JOIN public.stewardship_source_snapshot s ON s.id=sc.snapshot_id
        WHERE coalesce(p.values->>'reminder_workgroup','')<>''
            AND jsonb_typeof(s.cursor->'load'->'reminder_workgroup'->'name')='string'
            AND jsonb_typeof(s.cursor->'load'->'reminder_workgroup'->'family_duids')='array'
    ) AS workgroup_duids
    FROM public.stewardship_system_configuration r
    JOIN public.stewardship_campaign c ON c.id=r.current_campaign_id
    JOIN public.stewardship_campaign_configuration p ON p.id=c.active_configuration_id
    WHERE r.mode='production' AND c.delivery_paused
), stopped AS (
    -- The campaign's stopped Production sends (#531): current revisions an
    -- Administrator stopped in this Production cycle.
    SELECT d.id AS definition_id,d.kind
    FROM scope s
    JOIN public.stewardship_schedule_definition d ON d.campaign_id=s.id
    WHERE public.stewardship_family_send_stopped_v1(
        d.id,d.current_revision_id,'production',s.production_cycle)
), late AS (
    -- A stopped reminder's resend (#2563): a reminder whose current revision
    -- is a resend due at once (its due time not after the moment it was
    -- made) while an earlier revision of it was stopped in this Production
    -- cycle is owed only to Families whose invitation was delivered (or a
    -- restore review assumed so) before the reminder's own time: the due
    -- time of its latest selected revision set ahead (due after the moment
    -- it was made), or, when none was, the earliest such stopped revision's,
    -- and never later than the resend's own. Each other Family of the campaign,
    -- by reminder: planning creates nothing for it and skips an existing
    -- occurrence as invitation_after_reminder. Only selected revisions are
    -- read: an applied configuration also gives an unchanged schedule a
    -- revision row that is never selected, and so never stopped.
    SELECT l.definition_id,f.id AS family_id
    FROM (SELECT d.id AS definition_id,s.id AS campaign_id,least(coalesce((
                SELECT ar.due_at FROM public.stewardship_schedule_selection a
                JOIN public.stewardship_schedule_revision ar ON ar.id=a.selected_revision_id
                WHERE a.definition_id=d.id AND ar.due_at>ar.created_at
                ORDER BY a.version DESC LIMIT 1),min(sr.due_at)),cr.due_at) AS cutoff
        FROM scope s
        JOIN public.stewardship_schedule_definition d ON d.campaign_id=s.id
            AND d.kind='reminder'
        JOIN public.stewardship_schedule_revision cr ON cr.id=d.current_revision_id
            AND cr.due_at<=cr.created_at
        JOIN public.stewardship_schedule_selection sel ON sel.definition_id=d.id
        JOIN public.stewardship_schedule_revision sr ON sr.id=sel.selected_revision_id
            AND sr.id<>cr.id
        WHERE public.stewardship_family_send_stopped_v1(
            d.id,sr.id,'production',s.production_cycle)
        GROUP BY d.id,s.id,cr.due_at) l
    JOIN public.stewardship_family_campaign f ON f.campaign_id=l.campaign_id
    WHERE NOT EXISTS(SELECT 1 FROM public.stewardship_schedule_definition initial
            JOIN public.stewardship_schedule_fulfillment c ON c.definition_id=initial.id
            WHERE initial.campaign_id=l.campaign_id AND initial.kind='initial'
                AND initial.current_revision_id IS NOT NULL AND c.mode='production'
                AND c.target='family:'||f.id::text AND c.slot='once'
                AND c.disposition='delivered' AND c.created_at<l.cutoff)
        AND NOT EXISTS(SELECT 1 FROM public.stewardship_schedule_definition initial
            JOIN public.stewardship_restore_delivery_hold h ON h.definition_id=initial.id
            WHERE initial.campaign_id=l.campaign_id AND initial.kind='initial'
                AND initial.current_revision_id IS NOT NULL AND h.mode='production'
                AND h.target='family:'||f.id::text AND h.slot='once'
                AND h.state='assumed_delivered')
), reminder_time AS (
    -- Each version of the campaign's reminders and the reminder's own time as of
    -- that version (#4145): the due time of the latest version selected by then
    -- that was set ahead (due after the moment it was made), or, when none was,
    -- of the earliest one, and never later than this version's. So a changed
    -- text, a time changed to one already past and Send to the rest keep it,
    -- while a time still ahead moves it. The reminders are in the order of
    -- their own times, however late one of them was sent to the rest.
    SELECT v.campaign_id,v.definition_id,v.revision_id,least(coalesce((
            SELECT ar.due_at FROM public.stewardship_schedule_selection a
            JOIN public.stewardship_schedule_revision ar ON ar.id=a.selected_revision_id
            WHERE a.definition_id=v.definition_id AND a.version<=v.version
                AND ar.due_at>ar.created_at
            ORDER BY a.version DESC LIMIT 1),(
            SELECT min(ar.due_at) FROM public.stewardship_schedule_selection a
            JOIN public.stewardship_schedule_revision ar ON ar.id=a.selected_revision_id
            WHERE a.definition_id=v.definition_id AND a.version<=v.version)),
        r.due_at) AS own_time
    FROM (SELECT d.campaign_id,a.definition_id,a.selected_revision_id AS revision_id,
            max(a.version) AS version
        FROM scope s
        JOIN public.stewardship_schedule_definition d ON d.campaign_id=s.id
            AND d.kind='reminder'
        JOIN public.stewardship_schedule_selection a ON a.definition_id=d.id
            AND a.selected_revision_id IS NOT NULL
        GROUP BY d.campaign_id,a.definition_id,a.selected_revision_id) v
    JOIN public.stewardship_schedule_revision r ON r.id=v.revision_id
), overtaken AS (
    -- Each due reminder that a later one overtook for a Family (#4145): another
    -- reminder of the campaign, even one removed since, whose own time is later,
    -- was delivered to the Family in this Production cycle, or may have been.
    -- Planning creates nothing for such a Family and skips an existing
    -- occurrence as later_reminder. Always looked up in this list (IN, by the
    -- Family's target), never joined: the planner can't tell how long it is, and
    -- a join would go through every Family's row again for each Family.
    SELECT d.id AS definition_id,lo.target
    FROM scope s
    JOIN public.stewardship_schedule_definition d ON d.campaign_id=s.id
        AND d.kind='reminder'
    JOIN public.stewardship_schedule_revision cr ON cr.id=d.current_revision_id
        AND cr.due_at<=public.stewardship_campaign_now_v1()
    JOIN reminder_time earlier ON earlier.revision_id=d.current_revision_id
    JOIN reminder_time later ON later.campaign_id=s.id
        AND later.definition_id<>d.id AND later.own_time>earlier.own_time
    JOIN public.stewardship_schedule_occurrence lo ON lo.revision_id=later.revision_id
        AND lo.mode='production' AND lo.production_cycle=s.production_cycle
    WHERE EXISTS(SELECT 1 FROM public.stewardship_outbox_message m WHERE m.id=lo.outbox_id
            AND m.state IN ('submitting','delivery_unknown','delivered'))
        OR EXISTS(SELECT 1 FROM public.stewardship_schedule_fulfillment c
            WHERE c.occurrence_id=lo.id AND c.disposition='delivered')
), inputs AS (
    SELECT s.id AS campaign_id,f.id AS family_id,f.version AS family_version,
        f.source_generation,f.active,f.email_eligible,f.email_deliverable,
        f.effective_submission_id,s.ends_at,
        d.id AS definition_id,d.version AS definition_version,d.kind,
        d.current_revision_id AS revision_id,v.due_at,
        o.id AS occurrence_id,o.version AS occurrence_version,
        coalesce(o.state,'pending') AS state,o.outbox_id,
        coalesce(w.blocking,false) AS uncertain,
        w.task_versions,w.outbox_version,
        EXISTS(SELECT 1 FROM public.stewardship_schedule_definition initial
            JOIN public.stewardship_restore_delivery_hold h ON h.definition_id=initial.id
            WHERE initial.campaign_id=s.id AND initial.kind='initial'
                AND h.mode='production' AND h.target='family:'||f.id::text
                AND h.slot='once' AND h.state='unreviewed') AS initial_unreviewed
    FROM scope s
    JOIN public.stewardship_family_campaign f ON f.campaign_id=s.id
    JOIN public.stewardship_schedule_definition d ON d.campaign_id=s.id
        AND d.kind IN ('initial','reminder') AND d.current_revision_id IS NOT NULL
    JOIN public.stewardship_schedule_revision v ON v.id=d.current_revision_id
        AND v.due_at<=public.stewardship_campaign_now_v1()
    LEFT JOIN LATERAL (
        SELECT current.* FROM public.stewardship_schedule_occurrence current
        WHERE current.revision_id=d.current_revision_id AND current.mode='production'
            AND current.target='family:'||f.id::text AND current.slot='once'
            AND current.production_cycle=s.production_cycle
        ORDER BY current.recovery_generation DESC LIMIT 1
    ) o ON true
    LEFT JOIN public.stewardship_schedule_work_row w ON w.id=o.id
    WHERE NOT EXISTS(SELECT 1 FROM public.stewardship_schedule_fulfillment covered
        WHERE covered.definition_id=d.id AND covered.mode='production'
            AND covered.target='family:'||f.id::text AND covered.slot='once')
      AND NOT EXISTS(SELECT 1 FROM public.stewardship_restore_delivery_hold h
        WHERE h.definition_id=d.id AND h.mode='production'
            AND h.target='family:'||f.id::text AND h.slot='once'
            AND h.state IN ('unreviewed','assumed_delivered'))
      AND (o.id IS NOT NULL OR (f.active AND f.email_eligible
          AND f.effective_submission_id IS NULL
          -- A stopped send materializes nothing more (#531), nor a stopped
          -- reminder's resend for a Family whose invitation came later
          -- (#2563), nor a reminder that a later one overtook (#4145).
          AND NOT EXISTS(SELECT 1 FROM stopped WHERE stopped.definition_id=d.id)
          AND NOT EXISTS(SELECT 1 FROM late
              WHERE late.definition_id=d.id AND late.family_id=f.id)
          AND (d.id,'family:'||f.id::text) NOT IN (
              SELECT x.definition_id,x.target FROM overtaken x)))
), groups AS (
    SELECT inputs.*,
        bool_or(uncertain OR state='delivery_unknown') OVER family AS group_uncertain,
        bool_or(kind='initial' AND state IN ('failed','skipped','coalesced'))
            OVER family AS initial_unfulfilled,
        -- A stopped send's occurrence is skipped, never selected (#531), as
        -- is a stopped reminder's resend for a Family whose invitation came
        -- later (#2563) and a reminder that a later one overtook (#4145).
        first_value(definition_id) OVER (
            PARTITION BY family_id ORDER BY
                CASE WHEN state IN ('pending','running') AND NOT EXISTS(
                    SELECT 1 FROM stopped WHERE stopped.definition_id=inputs.definition_id)
                    AND NOT EXISTS(SELECT 1 FROM late
                        WHERE late.definition_id=inputs.definition_id
                            AND late.family_id=inputs.family_id)
                    AND (definition_id,'family:'||family_id::text) NOT IN (
                        SELECT x.definition_id,x.target FROM overtaken x)
                    THEN 0 ELSE 1 END,
                CASE kind WHEN 'initial' THEN 0 ELSE 1 END,
                -- The reminder that comes last by its own time (#4145).
                (SELECT t.own_time FROM reminder_time t
                    WHERE t.revision_id=inputs.revision_id) DESC NULLS LAST,
                due_at DESC,definition_id DESC,occurrence_id DESC
        ) AS selected_definition
    FROM inputs
    WINDOW family AS (PARTITION BY family_id)
), reasons AS (
    SELECT groups.*,CASE
        WHEN group_uncertain THEN 'delivery_unresolved'
        -- An Administrator stopped this send (#531): its pending occurrence
        -- is skipped, as planning skips it.
        WHEN EXISTS(SELECT 1 FROM stopped WHERE stopped.definition_id=groups.definition_id)
            THEN 'send_stopped'
        -- A stopped reminder's resend the Family is not owed (#2563): its
        -- pending occurrence is skipped, as planning skips it.
        WHEN EXISTS(SELECT 1 FROM late WHERE late.definition_id=groups.definition_id
                AND late.family_id=groups.family_id)
            THEN 'invitation_after_reminder'
        WHEN public.stewardship_campaign_now_v1()>=ends_at THEN 'campaign_closed'
        WHEN NOT active OR NOT email_eligible THEN 'family_ineligible'
        WHEN effective_submission_id IS NOT NULL THEN 'family_responded'
        -- A Reminder WorkGroup Family's reminders are skipped, as planning
        -- skips them (plan_family, same precedence). Only its reminder rows:
        -- its due invitation is still selected, and its reminders no longer
        -- coalesce into it.
        WHEN kind='reminder' AND EXISTS(SELECT 1 FROM scope s
            JOIN public.stewardship_family_campaign wf ON wf.id=groups.family_id
            WHERE s.id=groups.campaign_id
                AND s.workgroup_duids OPERATOR(pg_catalog.@>) jsonb_build_array(wf.family_duid))
            THEN 'workgroup_excluded'
        -- A later reminder reached the Family, or may have (#4145): the pending
        -- occurrence is skipped, as planning skips it.
        WHEN (definition_id,'family:'||family_id::text) IN (
                SELECT x.definition_id,x.target FROM overtaken x)
            THEN 'later_reminder'
        WHEN NOT email_deliverable THEN 'no_deliverable_recipient'
        WHEN initial_unreviewed OR initial_unfulfilled THEN 'initial_unfulfilled'
        -- A Family whose invitation was stopped before it was delivered
        -- waits, as one whose invitation was skipped (#531).
        WHEN EXISTS(SELECT 1 FROM stopped initial WHERE initial.kind='initial'
                AND NOT EXISTS(SELECT 1 FROM public.stewardship_schedule_fulfillment c
                    WHERE c.definition_id=initial.definition_id AND c.mode='production'
                        AND c.target='family:'||groups.family_id::text AND c.slot='once'
                        AND c.disposition='delivered')
                AND NOT EXISTS(SELECT 1 FROM public.stewardship_restore_delivery_hold h
                    WHERE h.definition_id=initial.definition_id AND h.mode='production'
                        AND h.target='family:'||groups.family_id::text AND h.slot='once'
                        AND h.state='assumed_delivered'))
            THEN 'initial_unfulfilled'
        ELSE '' END AS reason
    FROM groups
) SELECT reasons.*,CASE
    WHEN state NOT IN ('pending','running','delivery_unknown') THEN 'unchanged'
    WHEN reason='delivery_unresolved' THEN 'blocked'
    WHEN reason='initial_unfulfilled' THEN 'deferred'
    WHEN reason<>'' THEN 'skipped'
    WHEN definition_id=selected_definition THEN 'selected'
    ELSE 'coalesced' END AS disposition
FROM reasons;

-- Refuse to commit unless the new view is installed as declared.
DO $check$
DECLARE
    definition text := pg_get_viewdef('public.stewardship_delivery_family_recovery'::regclass);
BEGIN
    -- The resume plan skips a reminder that a later one overtook, and still
    -- reads the invitations that came later, the stops and the WorkGroup.
    IF position('later_reminder' IN definition)=0
        OR position('later.own_time > earlier.own_time' IN definition)=0
        OR position('t.own_time' IN definition)=0
        OR position('invitation_after_reminder' IN definition)=0
        OR position('cr.due_at <= cr.created_at' IN definition)=0
        OR position('ar.due_at > ar.created_at' IN definition)=0
        OR position('LEAST(' IN definition)=0
        OR position('send_stopped' IN definition)=0
        OR position('stewardship_family_send_stopped_v1' IN definition)=0
        OR position('workgroup_excluded' IN definition)=0 THEN
        RAISE EXCEPTION 'Migration 0294:stewardship_delivery_family_recovery was not replaced';
    END IF;
    IF NOT EXISTS(SELECT 1 FROM pg_depend d JOIN pg_rewrite r ON r.oid=d.objid
        WHERE r.ev_class='public.stewardship_delivery_family_recovery_summary'::regclass
            AND d.refobjid='public.stewardship_delivery_family_recovery'::regclass) THEN
        RAISE EXCEPTION 'Migration 0294:the recovery summary no longer reads the plan';
    END IF;
    IF NOT (SELECT prosecdef FROM pg_proc
        WHERE oid='public.stewardship_delivery_recover_families_v1(uuid)'::regprocedure) THEN
        RAISE EXCEPTION 'Migration 0294:stewardship_delivery_recover_families_v1 lost SECURITY DEFINER';
    END IF;
    IF current_setting('stewardship.migration_0294_acl', true) IS DISTINCT FROM (
        SELECT string_agg(c.relname||'='||coalesce(c.relacl::text,'default'),';' ORDER BY c.relname)
        FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
        WHERE n.nspname='public' AND c.relname IN ('stewardship_delivery_family_recovery',
            'stewardship_delivery_family_recovery_summary')) THEN
        RAISE EXCEPTION 'Migration 0294:the Family recovery views lost or changed their grants';
    END IF;
END
$check$;
