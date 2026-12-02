-- Frozen forward migration file 0213 (the repository-wide file sequence):
-- Pause and resume mail in Testing (#531 Part 1; admin-portal spec "Pause
-- and resume in Testing", background-processing spec "Durable scheduling
-- and task execution"). This file is installed by the Django migration that
-- names it in FROZEN_SQL and must never change once released;
-- tests/stewardship/test_schema_migration_files.py pins its digest and
-- checks that its copy of each replaced baseline function and view equals
-- the fresh-install baseline's. Reversing needs its own forward migration.
--
-- Until now the pause held only Production mail: its guards admitted only
-- Production, and the holds, the inventory and the outbox hold edges named
-- the production routing. A Testing pause now holds the current Testing
-- draft's Testing mail the same way, and a Testing resume releases every
-- held Testing message to the Testing recipient, with no recovery plan
-- (Administrator decision, 2026-12-01). The pause stays the campaign's and
-- its holds apply to the mode the deployment is in; Start go-live refuses
-- a paused campaign and the go-live gate refuses a pause, so a Testing
-- pause never reaches Production. In Production every replaced object
-- behaves as before: there, the current mode's campaign mail is exactly
-- the production-routed mail (the outbox routing check), and no Testing
-- mail remains unsent once go-live's cleanup has run.
--
--   outbox_pause_shape                    no longer requires the production
--                                         routing
--   stewardship_delivery_control_inventory
--                                         counts the current mode's mail
--   stewardship_delivery_control_guard_v1 admits the current Testing draft;
--                                         a Testing resume binds the plan
--                                         'testing' and needs no sender
--                                         check or settled uncertainty
--   stewardship_delivery_control_effect_v1
--                                         holds and releases the current
--                                         mode's mail
--   stewardship_delivery_new_hold_v1      holds new Testing mail while
--                                         paused, reading the pause before
--                                         taking the work-order lock
--   stewardship_control_guard_v1          admits a Testing draft's pause
--                                         and resume until go-live starts
--   stewardship_outbox_state_v1           hold edges for either routing,
--                                         and Testing campaign and Ministry
--                                         leader mail not submitted while
--                                         paused
--   stewardship_go_live_admin_v1          Start go-live refuses a paused
--                                         campaign (and names the
--                                         containment operator by its
--                                         pg_catalog name)
--
-- Each body is the baseline's with only that change. CREATE OR REPLACE
-- keeps each function's owner, grants and triggers; every header repeats
-- its language, rights (SECURITY DEFINER for the three delivery-control
-- functions) and search_path. The DO block at the end refuses to commit
-- unless every object is installed as declared.

SET LOCAL check_function_bodies = false;
SET LOCAL search_path = public;

-- A pause hold may sit on Testing mail too.
ALTER TABLE public.stewardship_outbox_message
    DROP CONSTRAINT outbox_pause_shape,
    ADD CONSTRAINT outbox_pause_shape CHECK (((pause_hold_id IS NULL) OR ((campaign_id IS NOT NULL) AND (pause_version >= 1) AND (pause_version IS NOT NULL) AND ((state)::text = ANY ((ARRAY['pending'::character varying, 'retry_wait'::character varying])::text[])))));

-- The inventory counts the current mode's campaign mail.
CREATE OR REPLACE VIEW public.stewardship_delivery_control_inventory AS
    WITH scope AS (
        SELECT current_campaign_id AS campaign_id,mode FROM public.stewardship_system_configuration
    ), messages AS (
        SELECT id,version,purpose,state,pause_hold_id,
            EXISTS(SELECT 1 FROM public.stewardship_delivery_uncertain u WHERE u.message_id=m.id) AS uncertain,
            EXISTS(SELECT 1 FROM public.stewardship_delivery_stranded s WHERE s.message_id=m.id) AS stranded
        FROM public.stewardship_outbox_message m
        WHERE campaign_id=(SELECT campaign_id FROM scope)
          AND m.mode=(SELECT scope.mode FROM scope)
          AND purpose IN ('initial','reminder','receipt','daily_digest','weekly_digest','admin_report')
          AND state IN ('pending','retry_wait','submitting','delivery_unknown')
    ), types AS (
        SELECT purpose,count(*) FILTER(WHERE state IN ('pending','retry_wait')) AS queued,
            count(*) FILTER(WHERE pause_hold_id IS NOT NULL) AS held,
            count(*) FILTER(WHERE state='submitting') AS submitting,
            count(*) FILTER(WHERE uncertain) AS unknown
        FROM messages GROUP BY purpose
    ) SELECT scope.campaign_id,jsonb_build_object(
        'queued',(SELECT count(*) FROM messages WHERE state IN ('pending','retry_wait')),
        'held',(SELECT count(*) FROM messages WHERE pause_hold_id IS NOT NULL),
        'submitting',(SELECT count(*) FROM messages WHERE state='submitting'),
        'unknown',(SELECT count(*) FROM messages WHERE uncertain),
        'stranded',(SELECT count(*) FROM messages WHERE stranded),
        'types',(SELECT coalesce(jsonb_object_agg(purpose,to_jsonb(types)-'purpose'),'{}') FROM types),
        'fingerprint',encode(sha256(convert_to((SELECT coalesce(
            jsonb_agg(jsonb_build_array(id,version) ORDER BY id),'[]') FROM messages)::text,'UTF8')),'hex')
    ) AS inventory FROM scope;
-- Pause and resume admit the current Testing draft; a Testing resume
-- releases every held Testing message.
CREATE OR REPLACE FUNCTION public.stewardship_delivery_control_guard_v1() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path TO pg_catalog,public,pg_temp AS $$
DECLARE campaign public.stewardship_campaign%ROWTYPE;
    runtime public.stewardship_system_configuration%ROWTYPE;
    instant timestamptz; current_inventory jsonb; current_health jsonb; family_impact jsonb; digest_impact jsonb;
    selected_types jsonb; selected_count bigint; clears_pause boolean;
    current_coverage jsonb; preparing bigint;
BEGIN
    IF TG_OP<>'INSERT' THEN
        RAISE EXCEPTION 'Delivery control intent is immutable' USING ERRCODE='23514';
    END IF;
    IF current_setting('transaction_isolation')<>'read committed'
       OR NOT EXISTS(SELECT 1 FROM pg_locks WHERE pid=pg_backend_pid() AND locktype='advisory'
            AND classid=736212 AND objid=1 AND objsubid=2 AND mode='ExclusiveLock' AND granted)
       OR NOT EXISTS(SELECT 1 FROM pg_locks WHERE pid=pg_backend_pid() AND locktype='advisory'
            AND classid=736220 AND objid=1 AND objsubid=2 AND mode='ExclusiveLock' AND granted)
       OR (session_user<>'pk_stewardship_web' AND NOT pg_has_role(session_user,
            (SELECT nspowner FROM pg_namespace WHERE nspname='public'),'USAGE')) THEN
        RAISE EXCEPTION 'Delivery control requires its ordered web owner' USING ERRCODE='42501';
    END IF;
    SELECT * INTO runtime FROM public.stewardship_system_configuration FOR UPDATE;
    SELECT * INTO campaign FROM public.stewardship_campaign WHERE id=NEW.campaign_id FOR UPDATE;
    instant:=public.stewardship_campaign_now_v1();
    IF NEW.actor_id IS NULL OR public.stewardship_export_authorized_v1(NEW.actor_id,true) IS NOT TRUE
       OR NOT EXISTS(SELECT 1 FROM public.stewardship_portal_session login
            WHERE login.id=NEW.session_id AND login.principal_id=NEW.actor_id
              AND login.revoked_at IS NULL AND login.expires_at>clock_timestamp()
              AND login.last_activity_at>clock_timestamp()-interval '60 minutes'
              AND login.authenticated_at=NEW.authenticated_at
              -- Any sign-in age (#1547); a command session still needs
              -- its live full-scope automation session (ADM-11).
              AND login.authenticated_at<=clock_timestamp()
              AND (NOT EXISTS (SELECT 1 FROM public.stewardship_automation_login command
                       WHERE command.portal_session_id=login.id)
                   OR public.stewardship_automation_fresh_v1(login.id,NEW.actor_id))) THEN
        RAISE EXCEPTION 'Delivery control requires a live Admin session' USING ERRCODE='42501';
    END IF;
    -- Production's current scheduled, active or closed campaign, or in
    -- Testing the current draft (#531); the go-live gate below refuses a
    -- Testing pause once go-live has started.
    IF campaign.id IS NULL OR runtime.current_campaign_id IS DISTINCT FROM campaign.id
       OR runtime.restore_review_required
       OR runtime.version IS DISTINCT FROM NEW.expected_runtime_version
       OR campaign.version IS DISTINCT FROM NEW.expected_campaign_version
       OR NOT ((runtime.mode='production' AND campaign.state IN ('scheduled','active','closed'))
           OR (runtime.mode='testing' AND campaign.state='draft'))
       OR NEW.preview_at>instant OR NEW.preview_at>=NEW.expires_at OR NEW.expires_at<=instant
       OR NEW.expires_at>NEW.preview_at+interval '5 minutes' OR btrim(NEW.reason)=''
       OR EXISTS(SELECT 1 FROM public.stewardship_campaign_work_gate
            WHERE campaign_id=campaign.id AND state IN ('preparing','running','tombstone'))
       OR EXISTS(SELECT 1 FROM public.stewardship_campaign_credentials
            WHERE campaign_id=campaign.id AND go_live_gate) THEN
        RAISE EXCEPTION 'Delivery control has stale or blocked inputs' USING ERRCODE='23514';
    END IF;
    SELECT inventory INTO current_inventory FROM public.stewardship_delivery_control_inventory
        WHERE campaign_id=campaign.id;
    IF NEW.inventory IS DISTINCT FROM current_inventory THEN
        RAISE EXCEPTION 'Delivery work changed; review a new preview' USING ERRCODE='23514';
    END IF;
    IF NEW.action='resolve' THEN
        IF NOT campaign.delivery_paused OR campaign.state<>'closed'
           OR jsonb_typeof(NEW.selection->'types') IS DISTINCT FROM 'array'
           OR coalesce(NEW.selection->>'decision','') NOT IN ('release','cancel','clear') THEN
            RAISE EXCEPTION 'Held-message resolution requires a closed paused campaign' USING ERRCODE='23514';
        END IF;
        SELECT coalesce(jsonb_agg(kind ORDER BY kind),'[]') INTO selected_types
            FROM (SELECT DISTINCT value AS kind FROM jsonb_array_elements_text(NEW.selection->'types')
                WHERE value IN ('receipt','daily_digest','weekly_digest','admin_report')) types;
        SELECT coalesce(sum((current_inventory->'types'->kind->>'held')::bigint),0) INTO selected_count
            FROM jsonb_array_elements_text(selected_types) kind;
        SELECT coverage,s.preparing INTO current_coverage,preparing
            FROM public.stewardship_delivery_closed_coverage_summary s WHERE campaign_id=campaign.id;
        SELECT coalesce(jsonb_object_agg(key,value),'{}') INTO current_coverage
            FROM jsonb_each(current_coverage) WHERE selected_types OPERATOR(pg_catalog.?) key;
        clears_pause:=(current_inventory->>'held')::bigint
                =selected_count+(current_inventory->>'stranded')::bigint
            AND (current_inventory->>'submitting')::bigint=0 AND (current_inventory->>'unknown')::bigint=0;
        current_health:='null'::jsonb;
        IF NEW.selection->>'decision'='release' THEN
            SELECT health INTO current_health FROM public.stewardship_delivery_control_health
                WHERE campaign_id=campaign.id;
            IF (current_health->>'ready')::boolean IS DISTINCT FROM true THEN
                RAISE EXCEPTION 'Held-message release requires current sender health' USING ERRCODE='23514';
            END IF;
        END IF;
        IF NEW.selection IS DISTINCT FROM jsonb_build_object('plan','closed','decision',NEW.selection->>'decision',
                'types',selected_types,'health',current_health,'coverage',current_coverage)
           OR preparing IS DISTINCT FROM 0
           OR (NEW.selection->>'decision'='cancel' AND EXISTS(
                SELECT 1 FROM jsonb_array_elements_text(selected_types) kind
                WHERE (current_inventory->'types'->kind->>'submitting')::bigint>0
                    OR (current_inventory->'types'->kind->>'unknown')::bigint>0))
           OR (NEW.control_id IS NOT NULL) IS DISTINCT FROM clears_pause
           OR (NEW.selection->>'decision'='clear' AND (NOT clears_pause OR selected_types<>'[]'::jsonb))
           OR (NEW.selection->>'decision'<>'clear' AND selected_count=0) THEN
            RAISE EXCEPTION 'Held-message selection changed; review exact current counts' USING ERRCODE='23514';
        END IF;
        RETURN NEW;
    END IF;
    IF NEW.control_id IS NULL OR NEW.action NOT IN ('pause','resume') THEN
        RAISE EXCEPTION 'Delivery control action is not admitted' USING ERRCODE='23514';
    END IF;
    IF NEW.action='pause' THEN
        IF campaign.delivery_paused OR NEW.selection<>'{}'::jsonb THEN
            RAISE EXCEPTION 'Delivery pause is not admitted' USING ERRCODE='23514';
        END IF;
    ELSIF runtime.mode='testing' THEN
        -- A Testing resume (#531) releases every held Testing message to the
        -- Testing recipient: no sender check, no recovery plan, and email
        -- still being sent or not sure it arrived keeps its own handling.
        IF NOT campaign.delivery_paused
           OR NEW.selection IS DISTINCT FROM jsonb_build_object('plan','testing') THEN
            RAISE EXCEPTION 'Testing resume requires a paused Testing campaign' USING ERRCODE='23514';
        END IF;
    ELSE
        SELECT health INTO current_health FROM public.stewardship_delivery_control_health
            WHERE campaign_id=campaign.id;
        IF NOT campaign.delivery_paused
           OR (current_health->>'ready')::boolean IS DISTINCT FROM true
           OR (current_inventory->>'submitting')::bigint<>0
           OR (current_inventory->>'unknown')::bigint<>0 THEN
            RAISE EXCEPTION 'Resume requires current health and resolved uncertainty' USING ERRCODE='23514';
        END IF;
        IF NEW.selection->>'plan'='before_start' THEN
            IF campaign.state<>'scheduled'
               OR NOT EXISTS(SELECT 1 FROM public.stewardship_campaign_configuration p
                    WHERE p.id=campaign.active_configuration_id AND instant<p.starts_at)
               OR NEW.selection IS DISTINCT FROM jsonb_build_object('plan','before_start','health',current_health)
               OR EXISTS(SELECT 1 FROM public.stewardship_schedule_occurrence o
                JOIN public.stewardship_schedule_definition d ON d.id=o.definition_id
                WHERE d.campaign_id=campaign.id AND o.mode='production'
                    AND o.state IN ('pending','running','delivery_unknown') AND o.due_at<=instant) THEN
                RAISE EXCEPTION 'Pre-start resume cannot consume due work' USING ERRCODE='23514';
            END IF;
        ELSIF NEW.selection->>'plan'='family' THEN
            SELECT impact INTO family_impact FROM public.stewardship_delivery_family_recovery_summary
                WHERE campaign_id=campaign.id;
            SELECT impact INTO digest_impact FROM public.stewardship_delivery_digest_recovery_summary
                WHERE campaign_id=campaign.id;
            IF campaign.state NOT IN ('scheduled','active')
               OR NOT EXISTS(SELECT 1 FROM public.stewardship_campaign_configuration p
                    WHERE p.id=campaign.active_configuration_id AND instant>=p.starts_at AND instant<p.ends_at)
               OR (family_impact->>'blocked')::bigint IS DISTINCT FROM 0
               OR (digest_impact->>'blocked')::bigint IS DISTINCT FROM 0
               OR NEW.selection IS DISTINCT FROM jsonb_build_object('plan','family',
                    'health',current_health,'family',family_impact,'digests',digest_impact)
               OR EXISTS(SELECT 1 FROM public.stewardship_activation_catchup
                    WHERE campaign_id=campaign.id AND completed_at IS NULL) THEN
                RAISE EXCEPTION 'Resume requires the complete current recovery plan' USING ERRCODE='23514';
            END IF;
        ELSE
            RAISE EXCEPTION 'Unknown delivery recovery plan' USING ERRCODE='23514';
        END IF;
    END IF;
    RETURN NEW;
END $$;
-- Holds and releases act on the current mode's campaign mail.
CREATE OR REPLACE FUNCTION public.stewardship_delivery_control_effect_v1() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path TO pg_catalog,public,pg_temp AS $$
DECLARE hold uuid; pause bigint; current_mode text;
BEGIN
    IF NEW.action='resolve' THEN
        PERFORM public.stewardship_delivery_resolve_closed_v1(NEW.id);
        RETURN NEW;
    END IF;
    IF NEW.action='resume' AND NEW.selection->>'plan'='family' THEN
        PERFORM public.stewardship_delivery_recover_families_v1(NEW.id);
        PERFORM public.stewardship_delivery_recover_digests_v1(NEW.id);
    END IF;
    -- Both control and all unsent holds commit together. Already-submitting or
    -- unknown outcomes keep their independent reconciliation and immutable data.
    INSERT INTO public.stewardship_campaign_control(id,campaign_id,request_id,action,
        expected_version,expected_runtime_version,reason,occurred_at,actor_id,correlation_id)
    VALUES(NEW.control_id,NEW.campaign_id,NEW.id,NEW.action,NEW.expected_campaign_version,
        NEW.expected_runtime_version,NEW.reason,public.stewardship_campaign_now_v1(),
        NEW.actor_id,NEW.correlation_id);
    SELECT pause_version INTO pause FROM public.stewardship_campaign WHERE id=NEW.campaign_id;
    -- Pause and resume act on the campaign mail of the mode the deployment
    -- is in (#531): Production's live mail, or a Testing pause's Testing
    -- mail. Neither mode change is admitted while paused.
    SELECT mode INTO current_mode FROM public.stewardship_system_configuration;
    IF NEW.action='resume' THEN
        UPDATE public.stewardship_outbox_message m SET
            action='release_hold',version=m.version+1,pause_hold_id=NULL,
            actor_id=NEW.actor_id,correlation_id=NEW.correlation_id,command_id=gen_random_uuid(),
            command_digest=encode(sha256(convert_to(jsonb_build_array(
                'delivery_resume',NEW.id,m.id,m.version)::text,'UTF8')),'hex')
        WHERE m.campaign_id=NEW.campaign_id AND m.mode=current_mode
            AND m.purpose IN ('initial','reminder','receipt','daily_digest','weekly_digest','admin_report')
            AND m.state IN ('pending','retry_wait') AND m.pause_hold_id IS NOT NULL;
        RETURN NEW;
    END IF;
    INSERT INTO public.stewardship_delivery_pause_hold(id,campaign_id,pause_version,actor_id,correlation_id)
    VALUES(gen_random_uuid(),NEW.campaign_id,pause,NEW.actor_id,NEW.correlation_id) RETURNING id INTO hold;
    UPDATE public.stewardship_outbox_message m SET
        action='hold',version=m.version+1,pause_hold_id=hold,pause_version=pause,
        actor_id=NEW.actor_id,correlation_id=NEW.correlation_id,command_id=gen_random_uuid(),
        command_digest=encode(sha256(convert_to(jsonb_build_array(
            'delivery_pause',NEW.id,m.id,m.version)::text,'UTF8')),'hex'),
        reason='pause_'||pause::text
    WHERE m.campaign_id=NEW.campaign_id AND m.mode=current_mode
        AND m.purpose IN ('initial','reminder','receipt','daily_digest','weekly_digest','admin_report')
        AND m.state IN ('pending','retry_wait');
    RETURN NEW;
END $$;
-- New and returning unsent mail of the current mode is held while paused.
CREATE OR REPLACE FUNCTION public.stewardship_delivery_new_hold_v1() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path TO pg_catalog,public,pg_temp AS $$
DECLARE campaign public.stewardship_campaign%ROWTYPE; hold uuid;
BEGIN
    IF NEW.purpose NOT IN ('initial','reminder','receipt','daily_digest','weekly_digest','admin_report')
       OR (NEW.mode<>'production' AND NOT EXISTS(SELECT 1 FROM public.stewardship_campaign
            WHERE id=NEW.campaign_id AND delivery_paused)) THEN RETURN NEW; END IF;
    IF TG_OP='UPDATE' THEN
        IF NEW.state NOT IN ('pending','retry_wait') OR NEW.state=OLD.state
           OR public.stewardship_delivery_message_released_v1(NEW.id) THEN RETURN NEW; END IF;
    END IF;
    PERFORM pg_advisory_xact_lock(736220,1);
    SELECT * INTO campaign FROM public.stewardship_campaign WHERE id=NEW.campaign_id;
    IF NOT campaign.delivery_paused
       OR NEW.mode IS DISTINCT FROM (SELECT mode FROM public.stewardship_system_configuration) THEN
        RETURN NEW;
    END IF;
    INSERT INTO public.stewardship_delivery_pause_hold(id,campaign_id,pause_version,actor_id,correlation_id)
        VALUES(gen_random_uuid(),campaign.id,campaign.pause_version,NEW.actor_id,NEW.correlation_id)
        ON CONFLICT(campaign_id,pause_version) DO NOTHING;
    SELECT id INTO hold FROM public.stewardship_delivery_pause_hold
        WHERE campaign_id=campaign.id AND pause_version=campaign.pause_version;
    IF NEW.pause_hold_id IS NOT NULL AND (NEW.pause_hold_id<>hold
        OR NEW.pause_version IS DISTINCT FROM campaign.pause_version) THEN
        RAISE EXCEPTION 'New delivery must retain the current pause hold' USING ERRCODE='23514';
    END IF;
    NEW.pause_hold_id:=hold; NEW.pause_version:=campaign.pause_version;
    RETURN NEW;
END $$;
-- The campaign control admits a Testing draft's pause and resume until
-- go-live starts.
CREATE OR REPLACE FUNCTION public.stewardship_control_guard_v1() RETURNS trigger
    LANGUAGE plpgsql
    SET search_path TO 'pg_catalog', 'public', 'pg_temp'
    AS $$
DECLARE c stewardship_campaign%ROWTYPE; r stewardship_system_configuration%ROWTYPE; p stewardship_campaign_configuration%ROWTYPE;
BEGIN
    PERFORM pg_advisory_xact_lock(736220,1);
    SELECT * INTO r FROM stewardship_system_configuration FOR UPDATE;
    SELECT * INTO c FROM stewardship_campaign WHERE id=NEW.campaign_id FOR UPDATE;
    SELECT * INTO p FROM stewardship_campaign_configuration WHERE id=c.active_configuration_id;
    IF c.id IS DISTINCT FROM r.current_campaign_id OR c.version<>NEW.expected_version OR r.version<>NEW.expected_runtime_version
       OR NEW.actor_id IS NULL OR r.restore_review_required
       -- Production's scheduled, active or closed campaign; in Testing only
       -- a pause or resume of the current draft (#531).
       OR NOT ((r.mode='production' AND c.state IN ('scheduled','active','closed'))
           OR (r.mode='testing' AND c.state='draft' AND NEW.action IN ('pause','resume')))
       OR NEW.occurred_at>stewardship_campaign_now_v1()
       OR EXISTS(SELECT 1 FROM stewardship_campaign_work_gate WHERE campaign_id=c.id AND state IN ('preparing','running','tombstone')) THEN
        RAISE EXCEPTION 'Campaign control has stale or blocked inputs' USING ERRCODE='23514'; END IF;
    -- Nor once go-live has started: its gate holds the Testing draft (#531).
    -- Nested, so a Production control never reads the credentials row.
    IF r.mode='testing' THEN
        IF EXISTS(SELECT 1 FROM stewardship_campaign_credentials k WHERE k.campaign_id=c.id AND k.go_live_gate) THEN
            RAISE EXCEPTION 'Campaign control has stale or blocked inputs' USING ERRCODE='23514'; END IF;
    END IF;
    CASE NEW.action
        WHEN 'pause' THEN
            IF c.delivery_paused OR NEW.reason='' OR NEW.evidence_id IS NOT NULL THEN RAISE EXCEPTION 'Invalid delivery pause' USING ERRCODE='23514'; END IF;
        WHEN 'resume' THEN
            IF NOT c.delivery_paused OR NEW.reason='' OR NEW.evidence_id IS NOT NULL THEN RAISE EXCEPTION 'Invalid delivery resume' USING ERRCODE='23514'; END IF;
        WHEN 'first_delivery','first_submission' THEN
            IF NEW.evidence_id IS NULL OR NEW.occurred_at<p.starts_at OR NEW.occurred_at>=p.ends_at
               OR (NEW.action='first_delivery' AND c.first_live_delivery_at IS NOT NULL)
               OR (NEW.action='first_submission' AND c.first_live_submission_at IS NOT NULL) THEN
                RAISE EXCEPTION 'Invalid first-live-effect evidence' USING ERRCODE='23514'; END IF;
        ELSE RAISE EXCEPTION 'Unknown campaign control' USING ERRCODE='23514';
    END CASE;
    RETURN NEW;
END $$;
-- Holds of either routing; Testing mail is not submitted while paused.
CREATE OR REPLACE FUNCTION public.stewardship_outbox_state_v1() RETURNS trigger
LANGUAGE plpgsql SET search_path TO pg_catalog, public, pg_temp AS $$
DECLARE
    allowed text[];
    claim public.stewardship_task_run%ROWTYPE;
    key_lock boolean;
BEGIN
    IF TG_OP = 'DELETE' THEN
        IF public.stewardship_cleanup_effect_v1('outbox_messages',OLD.id) THEN RETURN OLD; END IF;
        RAISE EXCEPTION 'Delivery history requires its retention owner'
            USING ERRCODE='23514';
    END IF;
    IF NEW.sealed_substitutions IS NOT NULL AND
       (TG_OP='INSERT' OR NEW.sealed_substitutions IS DISTINCT FROM OLD.sealed_substitutions
        OR NEW.sealed_key_id IS DISTINCT FROM OLD.sealed_key_id
        OR NEW.token_generation_id IS DISTINCT FROM OLD.token_generation_id
        OR NEW.credential_epoch_id IS DISTINCT FROM OLD.credential_epoch_id) THEN
        -- Same nonblocking inventory lock as credential_keys.key_set_lock.
        -- No retired writer can race a newly retained outbox dependency.
        SELECT pg_try_advisory_xact_lock_shared(736226,1) INTO key_lock;
        IF NOT key_lock OR NOT EXISTS (
            SELECT 1 FROM public.stewardship_credential_key_state k,
                jsonb_array_elements(k.inventory) entry
            WHERE k.kind='token_public' AND entry->>'id'=NEW.sealed_key_id
              AND entry->>'usage'='active'
        ) THEN
            RAISE EXCEPTION 'Delivery encryption key is not currently admitted'
                USING ERRCODE='23514';
        END IF;
        BEGIN
            IF (NEW.sealed_substitutions::jsonb)->>'kid' IS DISTINCT FROM NEW.sealed_key_id
               OR (NEW.sealed_substitutions::jsonb)->>'alg' IS DISTINCT FROM 'sealedbox-v1' THEN
                RAISE EXCEPTION 'Invalid delivery envelope' USING ERRCODE='23514';
            END IF;
        EXCEPTION WHEN invalid_text_representation THEN
            RAISE EXCEPTION 'Invalid delivery envelope' USING ERRCODE='23514';
        END;
    END IF;
    -- Campaign Testing work is never an operational-mail exception. Recheck
    -- both allocation and the last local boundary before external submission.
    IF NEW.routing='testing_override' AND (TG_OP='INSERT' OR NEW.action IN
       ('prepared','submit','retry_failed','authorize_resend','retry_unaccepted','retry_idempotent'))
       AND NEW.purpose<>'leader_email' AND NOT EXISTS (
           SELECT 1 FROM public.stewardship_campaign_credentials c
           JOIN public.stewardship_system_configuration s ON s.current_campaign_id=c.campaign_id
           WHERE c.campaign_id=NEW.campaign_id AND NOT c.go_live_gate AND s.mode='testing'
             AND (NEW.credential_namespace='none' OR EXISTS (
                 SELECT 1 FROM public.stewardship_rehearsal_epoch e
                 WHERE e.id=NEW.rehearsal_epoch_id AND e.id=c.rehearsal_epoch_id
                   AND e.campaign_id=c.campaign_id AND e.state='active'
             ))
       ) THEN
        RAISE EXCEPTION 'Testing delivery is not currently admitted' USING ERRCODE='23514';
    END IF;
    -- A Ministry leader email (#1592, migration 0120) belongs to no
    -- campaign: its Testing work is admitted only while the deployment
    -- itself is in Testing.
    IF NEW.purpose='leader_email' AND NEW.routing='testing_override' AND (TG_OP='INSERT'
       OR NEW.action IN ('prepared','submit','retry_failed','authorize_resend','retry_unaccepted','retry_idempotent'))
       AND NOT EXISTS (SELECT 1 FROM public.stewardship_system_configuration s
           WHERE s.mode='testing') THEN
        RAISE EXCEPTION 'Testing delivery is not currently admitted' USING ERRCODE='23514';
    END IF;
    IF NEW.credential_namespace='production' AND NEW.sealed_substitutions IS NOT NULL
       AND NOT EXISTS (
           SELECT 1 FROM public.stewardship_family_token_generation g
           JOIN public.stewardship_family_token t ON t.generation_id=g.id
           WHERE g.id=NEW.token_generation_id AND g.campaign_id=NEW.campaign_id
             AND t.family_id=NEW.family_id
             AND g.credential_epoch=NEW.credential_epoch_id
       ) THEN
        RAISE EXCEPTION 'Invalid delivery credential binding' USING ERRCODE='23514';
    END IF;
    SELECT * INTO claim FROM public.stewardship_task_run WHERE id=NEW.task_id;
    IF claim.id IS NULL OR claim.root_id <> claim.id
       OR claim.task_type <> 'outbox_delivery'
       OR claim.domain_request_id IS DISTINCT FROM NEW.id THEN
        RAISE EXCEPTION 'Invalid delivery task binding' USING ERRCODE='23514';
    END IF;
    IF (NEW.purpose NOT IN ('operational','security_event','leader_email') AND NEW.scope_id IS DISTINCT FROM NEW.campaign_id)
       OR (NEW.purpose IN ('operational','security_event','leader_email') AND NOT EXISTS (
           SELECT 1 FROM public.stewardship_parish WHERE id=NEW.scope_id
       )) OR (NEW.family_id IS NOT NULL AND NOT EXISTS (
           SELECT 1 FROM public.stewardship_family_campaign
           WHERE id=NEW.family_id AND campaign_id=NEW.campaign_id
       )) THEN
        RAISE EXCEPTION 'Invalid delivery scope' USING ERRCODE='23514';
    END IF;
    -- Producers without pause authority must not plan a hold-table read for
    -- an absent binding. SQL AND short-circuiting is not a privilege boundary.
    IF NEW.pause_hold_id IS NOT NULL THEN
        IF NOT EXISTS (
            SELECT 1 FROM public.stewardship_delivery_pause_hold
            WHERE id=NEW.pause_hold_id AND campaign_id=NEW.campaign_id
              AND pause_version=NEW.pause_version
        ) THEN
            RAISE EXCEPTION 'Invalid delivery pause binding' USING ERRCODE='23514';
        END IF;
    END IF;
    IF TG_OP = 'INSERT' THEN
        IF NEW.version <> 1 OR NEW.state <> 'pending' OR NEW.action <> 'created'
           OR NEW.attempt <> 0 THEN
            RAISE EXCEPTION 'Invalid initial delivery' USING ERRCODE='23514';
        END IF;
        RETURN NEW;
    END IF;
    -- Revision selection cancels unsent work under the same work-order lock.
    -- A retained retry/hint cannot bypass that decision, including failure
    -- retries whose original failure and render deliberately remain immutable.
    IF NEW.action IN ('prepared','submit','retry_failed','authorize_resend',
        'retry_unaccepted','retry_idempotent') AND EXISTS (
        SELECT 1 FROM public.stewardship_schedule_occurrence o
        JOIN public.stewardship_schedule_definition d ON d.id=o.definition_id
        JOIN public.stewardship_campaign c ON c.id=d.campaign_id
        WHERE o.outbox_id=NEW.id AND (
            o.revision_id IS DISTINCT FROM d.current_revision_id
            OR (o.mode='production' AND o.production_cycle<>c.production_cycle)
            OR o.state IN ('skipped','coalesced','succeeded')
        )
    ) THEN
        RAISE EXCEPTION 'Delivery schedule is no longer current' USING ERRCODE='23514';
    END IF;
    IF NEW.command_id = OLD.command_id THEN
        RAISE EXCEPTION 'Delivery command has already committed' USING ERRCODE='23514';
    END IF;
    allowed := ARRAY['version','updated_at','actor_id','correlation_id','command_id','command_digest',
        'action','reason','evidence_digest','evidence_note','provider_key_digest',
        'provider_message_digest'];
    IF NEW.action IN ('prepared','cancel_unsent') AND (
        SELECT action FROM public.stewardship_outbox_event
        WHERE message_id=NEW.id AND action IN ('retry_idempotent','retry_unaccepted',
            'fail_unaccepted','accept','authorize_resend') ORDER BY version DESC LIMIT 1
    ) = 'retry_idempotent' THEN
        RAISE EXCEPTION 'An uncertain idempotent retry must retain its payload and outcome'
            USING ERRCODE='23514';
    END IF;
    IF NEW.action IN ('prepared','hold','release_hold') THEN
        IF OLD.state NOT IN ('pending','retry_wait') OR NEW.state <> OLD.state THEN
            RAISE EXCEPTION 'Only unsent delivery may be prepared or held'
                USING ERRCODE='23514';
        END IF;
        IF NEW.action='prepared' THEN
            allowed := allowed || ARRAY['render_id','sealed_substitutions',
                'sealed_key_id','token_generation_id','credential_epoch_id'];
        ELSE
            allowed := allowed || ARRAY['pause_hold_id','pause_version'];
            IF (NEW.action='hold' AND NEW.pause_hold_id IS NULL)
               OR (NEW.action='release_hold' AND
                   (OLD.pause_hold_id IS NULL OR NEW.pause_hold_id IS NOT NULL)) THEN
                RAISE EXCEPTION 'Invalid delivery hold operation' USING ERRCODE='23514';
            END IF;
            -- Any campaign routing: a Testing pause holds Testing mail too
            -- (#531); the pause holds only the current mode's mail.
            IF NOT EXISTS (
                SELECT 1 FROM public.stewardship_campaign c
                WHERE c.id=NEW.campaign_id
                  AND ((NEW.action='hold' AND c.delivery_paused AND c.pause_version=NEW.pause_version)
                    OR (NEW.action='release_hold' AND NOT c.delivery_paused
                        AND c.pause_version>OLD.pause_version)
                    OR (NEW.action='release_hold'
                        AND public.stewardship_delivery_message_released_v1(NEW.id)))
            ) THEN
                RAISE EXCEPTION 'Delivery hold must match campaign pause state' USING ERRCODE='23514';
            END IF;
        END IF;
    ELSE
        IF NOT EXISTS (
            SELECT 1 FROM (VALUES
                ('pending','submit','submitting'),
                ('retry_wait','submit','submitting'),
                ('submitting','accept','delivered'),
                ('delivery_unknown','accept','delivered'),
                ('submitting','retry_unaccepted','retry_wait'),
                ('delivery_unknown','retry_unaccepted','retry_wait'),
                ('submitting','fail_unaccepted','permanent_failure'),
                ('delivery_unknown','fail_unaccepted','permanent_failure'),
                ('submitting','mark_unknown','delivery_unknown'),
                ('pending','cancel_unsent','cancelled'),
                ('retry_wait','cancel_unsent','cancelled'),
                ('permanent_failure','retry_failed','pending'),
                ('delivery_unknown','authorize_resend','pending'),
                ('submitting','retry_idempotent','retry_wait'),
                ('delivery_unknown','retry_idempotent','retry_wait')
            ) AS edge(previous, action, target)
            WHERE edge.previous=OLD.state AND edge.action=NEW.action
              AND edge.target=NEW.state
        ) THEN
            RAISE EXCEPTION 'Invalid delivery transition' USING ERRCODE='23514';
        END IF;
        allowed := allowed || ARRAY['state'];
        CASE NEW.action
        WHEN 'submit' THEN
            allowed := allowed || ARRAY['attempt','run_id','task_fence','worker_id',
                'submitted_at','provider_deadline'];
            SELECT * INTO claim FROM public.stewardship_task_run WHERE id=NEW.run_id;
            IF OLD.pause_hold_id IS NOT NULL THEN
                RAISE EXCEPTION 'Delivery is paused' USING ERRCODE='23514';
            END IF;
            -- Minimum lifecycle fence even before per-message holds are attached.
            -- The later owner also verifies dates, purpose-specific post-close
            -- rules, recipient eligibility and catch-up readiness under this lock.
            IF NEW.routing='production' AND NEW.purpose<>'leader_email' AND NOT EXISTS (
                SELECT 1 FROM public.stewardship_campaign c
                JOIN public.stewardship_system_configuration s ON s.current_campaign_id=c.id
                JOIN public.stewardship_campaign_credentials k ON k.campaign_id=c.id
                WHERE c.id=NEW.campaign_id AND s.mode='production'
                  AND NOT s.restore_review_required AND NOT k.go_live_gate
                  AND c.state IN ('scheduled','active','closed')
                  AND (NOT c.delivery_paused OR public.stewardship_delivery_message_released_v1(NEW.id))
            ) THEN
                RAISE EXCEPTION 'Production delivery is not currently admitted' USING ERRCODE='23514';
            END IF;
            -- A Ministry leader email has no campaign: it is sent only while
            -- the deployment is in Production, no restore is under review and
            -- the current campaign's delivery is not paused (the pause holds
            -- every Production message; the email waits for Resume).
            IF NEW.routing='production' AND NEW.purpose='leader_email' AND NOT EXISTS (
                SELECT 1 FROM public.stewardship_system_configuration s
                WHERE s.mode='production' AND NOT s.restore_review_required
                  AND NOT EXISTS (SELECT 1 FROM public.stewardship_campaign paused
                      WHERE paused.id=s.current_campaign_id AND paused.delivery_paused)
            ) THEN
                RAISE EXCEPTION 'Production delivery is not currently admitted' USING ERRCODE='23514';
            END IF;
            -- A Testing pause (#531) holds the same Testing email as a
            -- Production pause holds live email, Ministry leader emails
            -- included. The pause hold above usually stops it first; this
            -- also stops one written unheld just as the pause began.
            IF NEW.routing='testing_override' AND EXISTS (
                SELECT 1 FROM public.stewardship_system_configuration s
                JOIN public.stewardship_campaign paused ON paused.id=s.current_campaign_id
                WHERE paused.delivery_paused AND (NEW.purpose='leader_email'
                    OR (paused.id=NEW.campaign_id AND NEW.purpose IN
                        ('initial','reminder','receipt','daily_digest','weekly_digest','admin_report'))))
            THEN
                RAISE EXCEPTION 'Testing delivery is paused' USING ERRCODE='23514';
            END IF;
            IF OLD.not_before > statement_timestamp() THEN
                RAISE EXCEPTION 'Delivery retry is not yet due' USING ERRCODE='23514';
            END IF;
            IF NEW.attempt <> OLD.attempt+1 OR claim.id IS NULL
               OR claim.root_id <> NEW.task_id OR claim.state <> 'running'
               OR claim.worker_id IS DISTINCT FROM NEW.worker_id
               OR NEW.actor_id IS DISTINCT FROM NEW.worker_id
               OR claim.fence IS DISTINCT FROM NEW.task_fence
               OR claim.lease_expires_at <= statement_timestamp()
               OR NEW.submitted_at IS DISTINCT FROM statement_timestamp()
               OR NEW.provider_deadline <= NEW.submitted_at THEN
                RAISE EXCEPTION 'Delivery attempt does not own a current claim'
                    USING ERRCODE='23514';
            END IF;
        WHEN 'retry_unaccepted', 'retry_idempotent' THEN
            allowed := allowed || ARRAY['not_before'];
            IF NEW.not_before <= statement_timestamp() THEN
                RAISE EXCEPTION 'Delivery retry requires a future schedule'
                    USING ERRCODE='23514';
            END IF;
        WHEN 'retry_failed' THEN
            allowed := allowed || ARRAY['finished_at','render_id','sealed_substitutions',
                'sealed_key_id','token_generation_id','credential_epoch_id','not_before'];
            IF NOT EXISTS (
                SELECT 1 FROM public.stewardship_task_run
                WHERE root_id=NEW.task_id AND retry_sequence>0 AND state='queued'
                  AND parent_id=OLD.run_id
            ) THEN
                RAISE EXCEPTION 'Failed delivery needs its explicit task retry'
                    USING ERRCODE='23514';
            END IF;
        WHEN 'accept', 'fail_unaccepted', 'cancel_unsent' THEN
            allowed := allowed || ARRAY['finished_at','sealed_substitutions','sealed_key_id',
                'pause_hold_id'];
            IF NEW.finished_at IS DISTINCT FROM statement_timestamp() THEN
                RAISE EXCEPTION 'Delivery completion must use the database clock'
                    USING ERRCODE='23514';
            END IF;
        ELSE
            NULL;
        END CASE;
        IF (OLD.state='delivery_unknown' OR NEW.action IN
            ('accept','retry_unaccepted','fail_unaccepted','retry_idempotent'))
           AND (NEW.actor_id IS NULL OR NEW.evidence_digest='' OR NEW.evidence_note='') THEN
            RAISE EXCEPTION 'Delivery resolution requires attributed evidence'
                USING ERRCODE='23514';
        END IF;
        IF OLD.state='submitting' AND NEW.action<>'mark_unknown' THEN
            SELECT * INTO claim FROM public.stewardship_task_run WHERE id=OLD.run_id;
            IF claim.id IS NULL OR claim.root_id<>OLD.task_id OR claim.state<>'running'
               OR claim.fence IS DISTINCT FROM OLD.task_fence
               OR claim.worker_id IS DISTINCT FROM OLD.worker_id
               OR NEW.actor_id IS DISTINCT FROM OLD.worker_id
               OR claim.lease_expires_at<=statement_timestamp() THEN
                RAISE EXCEPTION 'Delivery outcome does not own a current claim'
                    USING ERRCODE='23514';
            END IF;
        END IF;
    END IF;
    -- A provider outcome/reconciliation can return an in-flight message to
    -- unsent work after the pause began. The earlier hold trigger attaches
    -- the current hold in that same update, never after a clearable gap.
    IF NEW.state IN ('pending','retry_wait') AND NEW.state<>OLD.state
       AND NEW.pause_hold_id IS NOT NULL AND EXISTS(
        SELECT 1 FROM public.stewardship_campaign c
        WHERE c.id=NEW.campaign_id AND c.delivery_paused
            AND c.pause_version=NEW.pause_version) THEN
        allowed:=allowed||ARRAY['pause_hold_id','pause_version'];
    END IF;
    IF (to_jsonb(NEW) - allowed) IS DISTINCT FROM (to_jsonb(OLD) - allowed) THEN
        RAISE EXCEPTION 'Delivery command changed unrelated fields' USING ERRCODE='23514';
    END IF;
    RETURN NEW;
END $$;
-- Start go-live waits for Testing email to be resumed.
CREATE OR REPLACE FUNCTION public.stewardship_go_live_admin_v1() RETURNS trigger
LANGUAGE plpgsql SET search_path TO pg_catalog, public, pg_temp AS $$
DECLARE campaign_uuid uuid;
BEGIN
    IF pg_has_role(current_user,(SELECT nspowner FROM pg_namespace
            WHERE nspname='public'),'USAGE') THEN
        RETURN NEW;
    END IF;
    IF current_user<>'pk_stewardship_web' THEN
        -- The existing runtime-command trigger admits only fenced worker
        -- updates; it does not admit creating Admin intent.
        IF TG_OP='UPDATE' THEN RETURN NEW; END IF;
        RAISE EXCEPTION 'Go-live intent requires its Admin web owner' USING ERRCODE='42501';
    END IF;
    IF TG_TABLE_NAME='stewardship_production_request' THEN
        campaign_uuid := NEW.campaign_id;
        IF TG_OP='UPDATE' AND NEW.action NOT IN ('cancel','retry_failed') THEN
            RAISE EXCEPTION 'Web may only cancel or retry cleanup' USING ERRCODE='42501';
        END IF;
    ELSE
        SELECT campaign_id INTO campaign_uuid FROM public.stewardship_production_request
            WHERE id=NEW.request_id;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_locks WHERE pid=pg_backend_pid() AND locktype='advisory'
          AND classid=736220 AND objid=1 AND objsubid=2 AND mode='ExclusiveLock' AND granted)
       OR NOT EXISTS (
        SELECT 1 FROM public.stewardship_system_configuration runtime
        JOIN public.stewardship_campaign campaign ON campaign.id=runtime.current_campaign_id
        JOIN public.stewardship_portal_user actor ON actor.id=NEW.actor_id AND NOT actor.disabled
        JOIN public.stewardship_address_rule rule ON rule.configuration_id=runtime.active_configuration_id
            AND rule.email=actor.email AND rule.roles OPERATOR(pg_catalog.@>) '["administrator"]'::jsonb
        JOIN public.stewardship_portal_session login ON login.principal_id=actor.id
            AND login.revoked_at IS NULL AND login.expires_at>clock_timestamp()
            AND login.last_activity_at>clock_timestamp()-interval '60 minutes'
        WHERE campaign.id=campaign_uuid AND campaign.state='draft'
            AND runtime.mode='testing' AND NOT runtime.restore_review_required
            AND NOT EXISTS (SELECT 1 FROM public.stewardship_campaign_work_gate
                WHERE state IN ('preparing','running'))
    ) THEN
        RAISE EXCEPTION 'Go-live command requires current Admin scope' USING ERRCODE='23514';
    END IF;
    IF TG_TABLE_NAME='stewardship_production_request' AND TG_OP='INSERT' THEN
        -- Start go-live waits for Testing email to be resumed (#531), so the
        -- campaign never enters Production paused; the go-live gate then
        -- refuses a new pause until go-live is stopped or done.
        IF EXISTS (SELECT 1 FROM public.stewardship_campaign
                   WHERE id=campaign_uuid AND delivery_paused) THEN
            RAISE EXCEPTION 'Go-live requires Testing email to be resumed first' USING ERRCODE='23514';
        END IF;
        IF NEW.initiated_by_id IS DISTINCT FROM NEW.actor_id
           OR NOT EXISTS (
            SELECT 1 FROM public.stewardship_portal_session
            WHERE principal_id=NEW.actor_id AND revoked_at IS NULL
                AND authenticated_at=NEW.reauthenticated_at AND expires_at>clock_timestamp()
                AND last_activity_at>clock_timestamp()-interval '60 minutes'
        ) OR NOT EXISTS (
            SELECT 1 FROM public.stewardship_system_configuration runtime
            JOIN public.stewardship_campaign_mail_test mail
                ON mail.configuration_id=runtime.active_configuration_id
                AND mail.campaign_id=runtime.current_campaign_id AND mail.state='accepted'
            JOIN public.stewardship_content_version content ON content.id=mail.template_id
            JOIN public.stewardship_schedule_revision revision
                ON revision.values->>'template_version'=content.record_id::text
                AND revision.campaign_id=mail.campaign_id
            JOIN public.stewardship_schedule_definition definition
                ON definition.current_revision_id=revision.id
                AND definition.kind IN ('initial','reminder')
            JOIN public.stewardship_applied_integration workspace
                ON workspace.configuration_id=runtime.active_configuration_id
                AND workspace.kind='google_workspace'
                AND workspace.credential_fingerprint=mail.fingerprint
            WHERE runtime.active_configuration_id=NEW.configuration_id
                AND runtime.current_campaign_id=campaign_uuid
                AND NOT EXISTS (
                    SELECT 1 FROM public.stewardship_production_withdrawal withdrawal
                    JOIN public.stewardship_production_confirmation confirmation ON confirmation.id=withdrawal.confirmation_id
                    JOIN public.stewardship_production_request prior ON prior.id=confirmation.request_id
                    WHERE prior.campaign_id=campaign_uuid AND withdrawal.created_at>=mail.created_at
                )
        ) THEN
            RAISE EXCEPTION 'Go-live requires authenticated current Family-test evidence' USING ERRCODE='23514';
        END IF;
    END IF;
    RETURN NEW;
END $$;
-- Refuse to commit unless every object above is installed as declared: each
-- function with its rights, pinned search_path and new words, the view
-- without its routing filter and the widened constraint.
DO $check$
DECLARE pinned text[] := ARRAY['search_path=pg_catalog, public, pg_temp'];
BEGIN
    IF (SELECT count(*) FROM pg_proc p
        WHERE p.proconfig=pinned AND ((p.prosecdef AND (
                (p.oid='public.stewardship_delivery_control_guard_v1()'::regprocedure
                    AND strpos(p.prosrc,'Testing resume requires a paused Testing campaign')>0
                    AND strpos(p.prosrc,'(runtime.mode=''testing'' AND campaign.state=''draft'')')>0)
                OR (p.oid='public.stewardship_delivery_control_effect_v1()'::regprocedure
                    AND strpos(p.prosrc,'m.mode=current_mode')>0
                    AND strpos(p.prosrc,'m.routing=''production''')=0)
                OR (p.oid='public.stewardship_delivery_new_hold_v1()'::regprocedure
                    AND strpos(p.prosrc,'NEW.mode IS DISTINCT FROM (SELECT mode FROM public.stewardship_system_configuration)')>0)))
            OR (NOT p.prosecdef AND (
                (p.oid='public.stewardship_control_guard_v1()'::regprocedure
                    AND strpos(p.prosrc,'(r.mode=''testing'' AND c.state=''draft'' AND NEW.action IN (''pause'',''resume''))')>0
                    AND strpos(p.prosrc,'k.campaign_id=c.id AND k.go_live_gate')>0)
                OR (p.oid='public.stewardship_outbox_state_v1()'::regprocedure
                    AND strpos(p.prosrc,'Testing delivery is paused')>0
                    AND strpos(p.prosrc,'NEW.routing=''production''
                  AND ((NEW.action=''hold''')=0)
                OR (p.oid='public.stewardship_go_live_admin_v1()'::regprocedure
                    AND strpos(p.prosrc,'Go-live requires Testing email to be resumed first')>0)))))<>6 THEN
        RAISE EXCEPTION 'Migration 0213: a Testing pause function is not installed as declared';
    END IF;
    IF strpos(pg_get_viewdef('public.stewardship_delivery_control_inventory'::regclass),'routing')<>0
       OR (SELECT strpos(pg_get_constraintdef(c.oid),'routing') FROM pg_constraint c
           WHERE c.conrelid='public.stewardship_outbox_message'::regclass
             AND c.conname='outbox_pause_shape' AND c.convalidated) IS DISTINCT FROM 0 THEN
        RAISE EXCEPTION 'Migration 0213: the Testing pause inventory or hold shape is not installed';
    END IF;
END
$check$;
