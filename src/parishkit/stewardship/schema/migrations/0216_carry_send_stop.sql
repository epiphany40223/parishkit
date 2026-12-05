-- Frozen forward migration file 0216 (the repository-wide file sequence):
-- Keep a stopped send stopped when its email text is edited (#2553;
-- background-processing spec "Keeping a stop across an email change").
-- This file is installed by the Django migration that names it in
-- FROZEN_SQL and must never change once released;
-- tests/stewardship/test_schema_migration_files.py pins its digest.
-- Reversing needs its own forward migration.
--
-- A stop (0208, #531) names one schedule revision. A Pages and emails
-- change switches every schedule that sends the edited email to a new
-- revision with the same kind, date and time, so until now the new
-- revision was an unstopped send, already due: applying a typo fix to a
-- stopped invitation sent it at once to every Family the stop skipped.
-- Now the schedule activation carries the stop to the new revision in its
-- own transaction:
--   stewardship_family_send_stop_carry_v1   new: after the activation's
--                                           selection effect records that
--                                           a definition's revision was
--                                           replaced, copies each stop in
--                                           force of the replaced revision
--                                           (per mode, Production cycle and
--                                           rehearsal) to the new revision
--                                           when the two differ only in
--                                           their email (template_version
--                                           and subject)
--   stewardship_family_send_stop_guard_v1   0208's guard, with a branch
--                                           that admits such a carried stop
--                                           only from inside that
--                                           activation; every other stop is
--                                           checked exactly as before
-- A carried stop keeps the original's actor, time and evidence, takes the
-- activation's correlation (the change that carried it), and names in its
-- impact the stop it was carried from (carried_from) and the revision
-- first stopped (stopped_revision), beside the counts its effect applies
-- (all zero: the new revision has no work yet) and an unknown unreached
-- count. A change of date or time (Send to the rest's own, `pk-admin
-- schedule confirm`, an edit on Dates and mail schedules) or of kind is
-- never carried: those are the deliberate ways to send again.
--
-- The schedule activation (stewardship_schedules_activate_v1) runs with
-- its caller's rights, so the carry is the definer trigger on the
-- selection record that the activation's definer selection effect writes,
-- in the same statement; neither the activation nor the selection effect
-- is replaced. Both functions are SECURITY DEFINER, pin their search_path
-- and are not executable by PUBLIC; the guard's header and the repeated
-- ALTER keep its rights, and CREATE OR REPLACE keeps its owner, grants and
-- trigger. The carry's trigger is dropped if present and made again, so
-- the users-swap tests can run the file again once they drop its
-- function. The file ends with a DO block that refuses to commit unless
-- all of it is installed as declared.
SET LOCAL check_function_bodies = false;
SET LOCAL search_path = public;

-- 0208's guard, with the carried branch first. A stop carried by the
-- activation (impact carried_from) is admitted only from inside a trigger
-- (a direct insert's trigger depth is 1), for the revision the selection
-- recorded in this very statement replaced the carried stop's revision
-- with, under the applied configuration and the change's correlation, by
-- the definition update itself (the definition's version, actor and
-- correlation, so a selection row a host login inserts directly cannot
-- stand in for it), and only as an exact copy of a stop still in force
-- whose revision differs from the new one only in its email. Any other
-- stop goes through 0208's checks unchanged, which a row naming
-- carried_from can never pass (its impact must equal the counts alone).
CREATE OR REPLACE FUNCTION public.stewardship_family_send_stop_guard_v1()
RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
SET search_path TO pg_catalog, public, pg_temp AS $$
DECLARE campaign public.stewardship_campaign%ROWTYPE;
    runtime public.stewardship_system_configuration%ROWTYPE;
    d public.stewardship_schedule_definition%ROWTYPE;
    source public.stewardship_family_send_stop%ROWTYPE;
    instant timestamptz;
BEGIN
    IF TG_OP<>'INSERT' THEN
        RAISE EXCEPTION 'A Family send stop is immutable' USING ERRCODE='23514';
    END IF;
    IF NEW.impact->'carried_from' IS NOT NULL THEN
        IF pg_trigger_depth()<2 THEN
            RAISE EXCEPTION 'A carried Family send stop requires its schedule activation'
                USING ERRCODE='42501';
        END IF;
        SELECT * INTO source FROM public.stewardship_family_send_stop
            WHERE id=(NEW.impact->>'carried_from')::uuid;
        SELECT * INTO runtime FROM public.stewardship_system_configuration;
        SELECT * INTO campaign FROM public.stewardship_campaign WHERE id=NEW.campaign_id;
        SELECT * INTO d FROM public.stewardship_schedule_definition WHERE id=NEW.definition_id;
        IF source.id IS NULL OR campaign.id IS NULL OR d.id IS NULL
           OR NOT EXISTS(SELECT 1 FROM public.stewardship_schedule_selection s
                WHERE s.definition_id=d.id AND s.previous_revision_id=source.revision_id
                  AND s.selected_revision_id=NEW.revision_id
                  AND s.configuration_id=runtime.active_configuration_id
                  AND s.correlation_id=NEW.correlation_id
                  AND s.created_at=statement_timestamp()
                  -- The definition update's own selection record (as the
                  -- schedule reconciliation ties it): the selection version
                  -- is unique per definition, so a direct insert can never
                  -- take the version the update records.
                  AND s.version=d.version AND s.actor_id IS NOT DISTINCT FROM d.actor_id
                  AND s.correlation_id=d.correlation_id) THEN
            RAISE EXCEPTION 'A carried Family send stop requires its schedule activation'
                USING ERRCODE='42501';
        END IF;
        IF runtime.current_campaign_id IS DISTINCT FROM campaign.id
           OR d.campaign_id IS DISTINCT FROM campaign.id
           OR d.current_revision_id IS DISTINCT FROM NEW.revision_id
           OR source.definition_id IS DISTINCT FROM NEW.definition_id
           OR (NEW.campaign_id,NEW.mode,NEW.production_cycle,NEW.rehearsal_epoch_id,
               NEW.actor_id,NEW.created_at,NEW.session_id,NEW.authenticated_at,
               NEW.preview_at,NEW.expires_at,NEW.expected_runtime_version)
               IS DISTINCT FROM
              (source.campaign_id,source.mode,source.production_cycle,
               source.rehearsal_epoch_id,source.actor_id,source.created_at,
               source.session_id,source.authenticated_at,source.preview_at,
               source.expires_at,source.expected_runtime_version)
           -- The stop carried is in force: in Testing, made in the current
           -- rehearsal; in Production, of the current Production cycle.
           OR source.rehearsal_epoch_id IS DISTINCT FROM (CASE WHEN source.mode='testing' THEN
                (SELECT k.rehearsal_epoch_id FROM public.stewardship_campaign_credentials k
                 WHERE k.campaign_id=campaign.id ORDER BY k.id LIMIT 1) END)
           OR (source.mode='production' AND source.production_cycle<>campaign.production_cycle)
           -- Only the email differs: same kind, campaign, due time and every
           -- other saved value (the date and time among them).
           OR NOT EXISTS(SELECT 1 FROM public.stewardship_schedule_revision prior
                JOIN public.stewardship_schedule_revision chosen ON chosen.id=NEW.revision_id
                WHERE prior.id=source.revision_id AND chosen.kind=prior.kind
                  AND chosen.campaign_id=prior.campaign_id AND chosen.due_at=prior.due_at
                  AND (chosen.values - 'template_version' - 'subject')
                      =(prior.values - 'template_version' - 'subject'))
           OR NEW.impact IS DISTINCT FROM public.stewardship_family_send_stop_impact_v1(
                NEW.definition_id,NEW.revision_id,NEW.mode,NEW.production_cycle)
                || jsonb_build_object('carried_from',source.id,'stopped_revision',
                    coalesce(source.impact->'stopped_revision',to_jsonb(source.revision_id)))
                || '{"unreached":null}'::jsonb THEN
            RAISE EXCEPTION 'A carried Family send stop must copy a stop in force of an email change'
                USING ERRCODE='23514';
        END IF;
        RETURN NEW;
    END IF;
    IF current_setting('transaction_isolation')<>'read committed'
       OR NOT EXISTS(SELECT 1 FROM pg_locks WHERE pid=pg_backend_pid() AND locktype='advisory'
            AND classid=736212 AND objid=1 AND objsubid=2 AND mode='ExclusiveLock' AND granted)
       OR NOT EXISTS(SELECT 1 FROM pg_locks WHERE pid=pg_backend_pid() AND locktype='advisory'
            AND classid=736220 AND objid=1 AND objsubid=2 AND mode='ExclusiveLock' AND granted)
       OR (session_user<>'pk_stewardship_web' AND NOT pg_has_role(session_user,
            (SELECT nspowner FROM pg_namespace WHERE nspname='public'),'USAGE')) THEN
        RAISE EXCEPTION 'A Family send stop requires its ordered web owner' USING ERRCODE='42501';
    END IF;
    SELECT * INTO runtime FROM public.stewardship_system_configuration;
    SELECT * INTO campaign FROM public.stewardship_campaign WHERE id=NEW.campaign_id;
    -- A schedule edit locks the definition too, so an edit and a stop of
    -- the same send are ordered.
    SELECT * INTO d FROM public.stewardship_schedule_definition
        WHERE id=NEW.definition_id FOR UPDATE;
    instant:=public.stewardship_campaign_now_v1();
    -- Two refusals the web tells apart by their messages: a sign-in that
    -- ended (the signed-out refusal) and an actor no longer an
    -- Administrator (the closed refusal).
    IF NOT EXISTS(SELECT 1 FROM public.stewardship_portal_session login
            WHERE login.id=NEW.session_id AND login.principal_id=NEW.actor_id
              AND login.revoked_at IS NULL AND login.expires_at>clock_timestamp()
              AND login.last_activity_at>clock_timestamp()-interval '60 minutes'
              AND login.authenticated_at=NEW.authenticated_at
              AND login.authenticated_at<=clock_timestamp()
              AND (NOT EXISTS (SELECT 1 FROM public.stewardship_automation_login command
                       WHERE command.portal_session_id=login.id)
                   OR public.stewardship_automation_fresh_v1(login.id,NEW.actor_id))) THEN
        RAISE EXCEPTION 'A Family send stop requires a live Admin session' USING ERRCODE='42501';
    END IF;
    IF public.stewardship_export_authorized_v1(NEW.actor_id,true) IS NOT TRUE THEN
        RAISE EXCEPTION 'A Family send stop requires an Administrator' USING ERRCODE='42501';
    END IF;
    IF campaign.id IS NULL OR d.id IS NULL
       OR runtime.current_campaign_id IS DISTINCT FROM campaign.id
       OR runtime.mode IS DISTINCT FROM NEW.mode OR runtime.restore_review_required
       OR runtime.version IS DISTINCT FROM NEW.expected_runtime_version
       OR d.campaign_id IS DISTINCT FROM campaign.id OR d.kind NOT IN ('initial','reminder')
       OR d.current_revision_id IS DISTINCT FROM NEW.revision_id
       OR NEW.production_cycle IS DISTINCT FROM
            (CASE WHEN NEW.mode='production' THEN campaign.production_cycle ELSE 0 END)
       OR (NEW.mode='testing' AND campaign.state<>'draft')
       OR (NEW.mode='production' AND campaign.state NOT IN ('scheduled','active','closed'))
       OR NEW.rehearsal_epoch_id IS DISTINCT FROM (CASE WHEN NEW.mode='testing' THEN
            (SELECT k.rehearsal_epoch_id FROM public.stewardship_campaign_credentials k
             WHERE k.campaign_id=campaign.id ORDER BY k.id LIMIT 1) END)
       OR NOT (EXISTS(SELECT 1 FROM public.stewardship_schedule_revision v
                WHERE v.id=NEW.revision_id AND v.due_at<=instant)
            OR EXISTS(SELECT 1 FROM public.stewardship_schedule_occurrence o
                WHERE o.definition_id=NEW.definition_id AND o.revision_id=NEW.revision_id
                  AND o.mode=NEW.mode AND o.production_cycle=NEW.production_cycle))
       OR NEW.preview_at>instant OR NEW.preview_at>=NEW.expires_at OR NEW.expires_at<=instant
       OR NEW.expires_at>NEW.preview_at+interval '5 minutes'
       OR EXISTS(SELECT 1 FROM public.stewardship_campaign_work_gate
            WHERE campaign_id=campaign.id AND state IN ('preparing','running','tombstone'))
       OR EXISTS(SELECT 1 FROM public.stewardship_campaign_credentials
            WHERE campaign_id=campaign.id AND go_live_gate) THEN
        RAISE EXCEPTION 'A Family send stop has stale or blocked inputs' USING ERRCODE='23514';
    END IF;
    -- The counts the effect applies, plus the Families planning had not
    -- reached (read by the caller under these same locks; informational,
    -- and null when the Family population was being refreshed, so that
    -- count could not be known).
    IF coalesce(jsonb_typeof(NEW.impact->'unreached'),'') NOT IN ('number','null')
       OR (CASE WHEN jsonb_typeof(NEW.impact->'unreached')='number'
           THEN (NEW.impact->>'unreached')::numeric<0 ELSE false END)
       OR (NEW.impact - 'unreached') IS DISTINCT FROM public.stewardship_family_send_stop_impact_v1(
            NEW.definition_id,NEW.revision_id,NEW.mode,NEW.production_cycle) THEN
        RAISE EXCEPTION 'The Family send changed; review a new preview' USING ERRCODE='23514';
    END IF;
    RETURN NEW;
END $$;
ALTER FUNCTION public.stewardship_family_send_stop_guard_v1() SECURITY DEFINER;
REVOKE ALL ON FUNCTION public.stewardship_family_send_stop_guard_v1() FROM PUBLIC;

-- The carry: after the selection effect records that the activation
-- replaced a definition's revision by another, each stop of the replaced
-- revision that is in force (in Testing, made in the current rehearsal; in
-- Production, of the current cycle) is copied to the new revision when the
-- two differ only in their email. A new schedule (no previous revision)
-- and a removed one (no new revision) carry nothing. The guard above
-- checks each copy again. Its effect finds no work of the new revision, so
-- it settles nothing; planning then never sees the new revision unstopped.
CREATE FUNCTION public.stewardship_family_send_stop_carry_v1()
RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
SET search_path TO pg_catalog, public, pg_temp AS $$
BEGIN
    IF NEW.previous_revision_id IS NULL OR NEW.selected_revision_id IS NULL THEN
        RETURN NEW;
    END IF;
    INSERT INTO public.stewardship_family_send_stop(id,created_at,actor_id,correlation_id,
        campaign_id,definition_id,revision_id,mode,production_cycle,rehearsal_epoch_id,
        session_id,authenticated_at,preview_at,expires_at,expected_runtime_version,impact)
    SELECT gen_random_uuid(),s.created_at,s.actor_id,NEW.correlation_id,
        s.campaign_id,s.definition_id,NEW.selected_revision_id,s.mode,s.production_cycle,
        s.rehearsal_epoch_id,s.session_id,s.authenticated_at,s.preview_at,s.expires_at,
        s.expected_runtime_version,
        public.stewardship_family_send_stop_impact_v1(
            s.definition_id,NEW.selected_revision_id,s.mode,s.production_cycle)
            || jsonb_build_object('carried_from',s.id,'stopped_revision',
                coalesce(s.impact->'stopped_revision',to_jsonb(s.revision_id)))
            || '{"unreached":null}'::jsonb
    FROM public.stewardship_family_send_stop s
    JOIN public.stewardship_campaign c ON c.id=s.campaign_id
    JOIN public.stewardship_schedule_revision prior ON prior.id=s.revision_id
    JOIN public.stewardship_schedule_revision chosen ON chosen.id=NEW.selected_revision_id
    WHERE s.definition_id=NEW.definition_id AND s.revision_id=NEW.previous_revision_id
      AND s.rehearsal_epoch_id IS NOT DISTINCT FROM (CASE WHEN s.mode='testing' THEN
            (SELECT k.rehearsal_epoch_id FROM public.stewardship_campaign_credentials k
             WHERE k.campaign_id=s.campaign_id ORDER BY k.id LIMIT 1) END)
      AND (s.mode='testing' OR s.production_cycle=c.production_cycle)
      AND chosen.kind=prior.kind AND chosen.campaign_id=prior.campaign_id
      AND chosen.due_at=prior.due_at
      AND (chosen.values - 'template_version' - 'subject')
          =(prior.values - 'template_version' - 'subject')
    ORDER BY s.id;
    RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION public.stewardship_family_send_stop_carry_v1() FROM PUBLIC;
DROP TRIGGER IF EXISTS family_send_stop_carry ON public.stewardship_schedule_selection;
CREATE TRIGGER family_send_stop_carry AFTER INSERT
    ON public.stewardship_schedule_selection FOR EACH ROW
    EXECUTE FUNCTION public.stewardship_family_send_stop_carry_v1();

-- Refuse to commit unless every object above is installed as declared.
DO $check$
DECLARE pinned text[] := ARRAY['search_path=pg_catalog, public, pg_temp'];
BEGIN
    -- Both definers, each pinning its search_path, neither executable by
    -- PUBLIC, each with its new words.
    IF (SELECT count(*) FROM pg_proc p
        WHERE p.prosecdef AND p.proconfig=pinned
          AND NOT has_function_privilege('public',p.oid,'EXECUTE')
          AND ((p.oid=to_regprocedure('public.stewardship_family_send_stop_guard_v1()')
                AND strpos(p.prosrc,'pg_trigger_depth()<2')>0
                AND strpos(p.prosrc,'s.created_at=statement_timestamp()')>0
                AND strpos(p.prosrc,'s.version=d.version')>0
                AND strpos(p.prosrc,'The Family send changed; review a new preview')>0)
            OR (p.oid=to_regprocedure('public.stewardship_family_send_stop_carry_v1()')
                AND strpos(p.prosrc,'''stopped_revision''')>0)))<>2 THEN
        RAISE EXCEPTION 'Migration 0216: a carried Family send stop function is not installed as declared';
    END IF;
    -- The guard is still attached before every insert, update and delete
    -- of a stop, and the carry after each insert of a selection record
    -- (tgtype bits: 1 row, 2 before, 4 insert, 8 delete, 16 update).
    IF (SELECT count(*) FROM pg_trigger t
        WHERE NOT t.tgisinternal AND t.tgenabled='O' AND t.tgattr::text='' AND (
            (t.tgrelid='public.stewardship_family_send_stop'::regclass
                AND t.tgname='family_send_stop_guard'
                AND t.tgfoid='public.stewardship_family_send_stop_guard_v1()'::regprocedure
                AND t.tgtype=31)
            OR (t.tgrelid='public.stewardship_schedule_selection'::regclass
                AND t.tgname='family_send_stop_carry'
                AND t.tgfoid='public.stewardship_family_send_stop_carry_v1()'::regprocedure
                AND t.tgtype=5)))<>2 THEN
        RAISE EXCEPTION 'Migration 0216: a carried Family send stop trigger is not attached';
    END IF;
    -- The selection effect that writes the selection record is still a
    -- definer, so the carry runs inside the activation.
    IF NOT (SELECT prosecdef FROM pg_proc
        WHERE oid='public.stewardship_schedule_selection_effect_v1()'::regprocedure) THEN
        RAISE EXCEPTION 'Migration 0216: stewardship_schedule_selection_effect_v1 lost SECURITY DEFINER';
    END IF;
END
$check$;
