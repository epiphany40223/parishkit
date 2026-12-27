-- Frozen forward migration file 0285 (the repository-wide file sequence,
-- assigned by the coordinator): a user or leader added while going live stops
-- nothing (#4026; admin-portal spec, "Changes while going live"). This file is
-- installed by its Django migration in the campaigns app and must never change
-- once released; tests/stewardship/test_schema_migration_files.py pins its
-- digest. Reversing needs its own forward migration.
--
-- Start go-live records the configuration in use. Every applied change makes a
-- new one, and three places required the recorded one: the deletion of Testing
-- data, its recovery, and the campaign transition that a confirmation inserts.
-- So one added leader stopped a deletion for good and made Confirm Production
-- fail every time, without a reason.
--
-- The deletion works from its sealed manifest, so it needs no configuration. The
-- confirmation uses the one in use now: its readiness was checked on it in the
-- same transaction, and the guard's comparison of the runtime version, which
-- every applied change raises, proves that none came between. What the recorded
-- one did protect is asked by itself: Start's sample test must still show what
-- goes out, so the campaign, its schedules and emails, and the mail account must
-- be Start's.
--
-- No table, row, trigger, index or grant changes. A go-live in progress when this
-- runs goes on, also one that such a change had stopped. The file ends with a DO
-- block that refuses to commit unless all four are installed as declared.
SET LOCAL check_function_bodies = false;
SET LOCAL search_path = public;

-- Owners, grants, rights and settings, compared in the DO block. A
-- transaction-local setting holds them, not a temporary table: the migration
-- login has no TEMP privilege.
SELECT set_config('stewardship.migration_0285_acl', (
    SELECT string_agg(p.proname||'/'||coalesce(p.proacl::text,'default')||'/'||coalesce(p.proconfig::text,'')
        ||'/'||p.proowner::regrole::text||'/'||p.prosecdef::text||'/'||p.provolatile::text, ';' ORDER BY p.proname)
    FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
    WHERE n.nspname='public' AND p.proname IN (
        'stewardship_production_confirmation_guard_v1',
        'stewardship_production_confirmation_effect_v1',
        'stewardship_cleanup_claim_v1',
        'stewardship_cleanup_recovery_v1')), true);

-- The confirmation guard: 0215's body, and what the sample test showed must be
-- as it was at Start.
CREATE OR REPLACE FUNCTION public.stewardship_production_confirmation_guard_v1() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path TO pg_catalog,public,pg_temp AS $$
DECLARE request public.stewardship_production_request%ROWTYPE;
    campaign public.stewardship_campaign%ROWTYPE;
    runtime public.stewardship_system_configuration%ROWTYPE;
    generation public.stewardship_family_token_generation%ROWTYPE;
    population public.stewardship_campaign_credentials%ROWTYPE;
    epoch uuid; impact bigint; instant timestamptz;
BEGIN
    IF TG_OP<>'INSERT' THEN
        RAISE EXCEPTION 'Production confirmation is immutable' USING ERRCODE='23514';
    END IF;
    IF current_setting('transaction_isolation')<>'read committed'
       OR NOT EXISTS(SELECT 1 FROM pg_locks WHERE pid=pg_backend_pid() AND locktype='advisory'
            AND classid=736212 AND objid=1 AND objsubid=2 AND mode='ExclusiveLock' AND granted)
       OR NOT EXISTS(SELECT 1 FROM pg_locks WHERE pid=pg_backend_pid() AND locktype='advisory'
            AND classid=736220 AND objid=1 AND objsubid=2 AND mode='ExclusiveLock' AND granted)
       OR (session_user<>'pk_stewardship_web' AND NOT pg_has_role(session_user,
            (SELECT nspowner FROM pg_namespace WHERE nspname='public'),'USAGE')) THEN
        RAISE EXCEPTION 'Production confirmation requires its ordered web owner' USING ERRCODE='42501';
    END IF;
    SELECT * INTO runtime FROM public.stewardship_system_configuration FOR UPDATE;
    SELECT * INTO request FROM public.stewardship_production_request WHERE id=NEW.request_id;
    SELECT * INTO campaign FROM public.stewardship_campaign WHERE id=request.campaign_id FOR UPDATE;
    SELECT * INTO request FROM public.stewardship_production_request WHERE id=NEW.request_id FOR UPDATE;
    SELECT * INTO generation FROM public.stewardship_family_token_generation WHERE id=NEW.generation_id FOR UPDATE;
    SELECT * INTO population FROM public.stewardship_campaign_credentials WHERE campaign_id=campaign.id FOR SHARE;
    SELECT family_link_epoch INTO epoch FROM public.stewardship_credential_deployment;
    SELECT version INTO impact FROM public.stewardship_activation_impact WHERE singleton FOR UPDATE;
    instant:=public.stewardship_campaign_now_v1();
    PERFORM public.stewardship_cleanup_counts_v1(NEW.preview_counts);
    IF (SELECT array_agg(key ORDER BY key) FROM jsonb_object_keys(NEW.preview_counts) key)
        IS DISTINCT FROM ARRAY['active_families','coalesced_slots','daily_messages','eligible_families',
            'family_messages','no_email_families','weekly_messages']::text[]
       OR NEW.preview_at>instant OR NEW.preview_at>=NEW.expires_at
       OR NEW.expires_at>NEW.preview_at+interval '5 minutes' THEN
        RAISE EXCEPTION 'Production confirmation requires bounded preview evidence' USING ERRCODE='23514';
    END IF;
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
                   OR public.stewardship_automation_fresh_v1(login.id,NEW.actor_id)))
       OR NOT EXISTS(SELECT 1 FROM public.stewardship_production_event event
            WHERE event.request_id=request.id AND event.action='complete') THEN
        RAISE EXCEPTION 'Production confirmation requires completed cleanup and a live Admin session' USING ERRCODE='42501';
    END IF;
    -- The draft's links (#205): the confirmation carries the campaign's
    -- active generation, current and holding a link for every
    -- Portal-eligible Family of its current, clean population. A new
    -- confirmation names no go-live preparation.
    IF request.id IS NULL OR generation.id IS NULL OR campaign.id IS NULL OR population.id IS NULL
       OR NEW.preparation_id IS NOT NULL
       OR runtime.current_campaign_id IS DISTINCT FROM campaign.id
       OR runtime.version IS DISTINCT FROM NEW.expected_runtime_version
       OR campaign.version IS DISTINCT FROM NEW.expected_campaign_version
       OR request.version IS DISTINCT FROM NEW.expected_request_version
       OR impact IS DISTINCT FROM NEW.impact_revision
       OR NEW.expires_at<=instant OR NEW.expires_at>instant+interval '5 minutes'
       OR generation.id IS DISTINCT FROM campaign.active_token_generation_id
       OR generation.campaign_id<>campaign.id OR generation.state<>'active'
       OR generation.credential_epoch IS DISTINCT FROM epoch
       OR population.population_dirty
       OR EXISTS(SELECT 1 FROM public.stewardship_source_current source
                 WHERE source.generation>population.source_generation)
       OR EXISTS(SELECT 1 FROM public.stewardship_family_campaign family
                 WHERE family.campaign_id=campaign.id AND family.portal_eligible
                   AND NOT EXISTS(SELECT 1 FROM public.stewardship_family_token token
                       WHERE token.generation_id=generation.id AND token.family_id=family.id
                         AND token.destroyed_at IS NULL))
       OR NEW.target_state IS DISTINCT FROM (SELECT CASE WHEN instant<starts_at THEN 'scheduled' ELSE 'active' END
            FROM public.stewardship_campaign_configuration WHERE id=campaign.active_configuration_id) THEN
        RAISE EXCEPTION 'Production confirmation inputs changed' USING ERRCODE='23514';
    END IF;
    -- Start proved a sample test on the configuration it recorded. Users,
    -- leaders and other settings may have changed since (#4026); what the
    -- sample showed, and the account that sent it, may not. A campaign's
    -- leader roles, inactive roles and No-reminders WorkGroup are in no email.
    -- accounts/confirmation_readiness.py asks the same first, in words.
    IF (SELECT count(DISTINCT shown.parts)
            FROM public.stewardship_configuration_version version
            CROSS JOIN LATERAL (SELECT version.canonical_document->'sections' AS sections) document
            CROSS JOIN LATERAL (SELECT jsonb_build_array(
                (SELECT jsonb_agg(jsonb_build_array(item->'id',(item->'values')-ARRAY[
                            'ministry_leader_roles','ministry_inactive_roles','reminder_workgroup']) ORDER BY place)
                    FROM jsonb_array_elements(document.sections->'campaigns') WITH ORDINALITY AS campaigns(item,place)),
                document.sections->'schedules',
                document.sections->'content',
                (SELECT jsonb_agg(item->'values' ORDER BY item->'values'->>'kind')
                    FROM jsonb_array_elements(document.sections->'integrations') item
                    WHERE item->'values'->>'kind' IN ('google_workspace','email'))) AS parts) shown
            WHERE version.id IN (request.configuration_id,runtime.active_configuration_id))<>1 THEN
        RAISE EXCEPTION 'Production confirmation requires the campaign, emails and mail account that go-live started with'
            USING ERRCODE='23514';
    END IF;
    -- The Testing-cleanup checks token activation made until #205: no
    -- current rehearsal, Testing submission, Testing form baseline or
    -- Testing digest or report-email snapshot remains.
    IF population.rehearsal_epoch_id IS NOT NULL
       OR EXISTS(SELECT 1 FROM public.stewardship_submission WHERE campaign_id=campaign.id AND mode='test')
       -- A scalar PK lookup keeps this a baseline-driven existence probe. A
       -- join may instead scan every Family when cleanup left stale statistics.
       OR EXISTS(SELECT 1 FROM public.stewardship_family_form_baseline baseline
                 WHERE baseline.mode='test' AND (SELECT family.campaign_id
                     FROM public.stewardship_family_campaign family WHERE family.id=baseline.family_id)=campaign.id)
       OR EXISTS(SELECT 1 FROM public.stewardship_daily_digest_snapshot snapshot
                 JOIN public.stewardship_daily_digest_preparation p ON p.id=snapshot.preparation_id
                 WHERE snapshot.campaign_id=campaign.id AND p.mode='testing')
       OR EXISTS(SELECT 1 FROM public.stewardship_weekly_digest_snapshot snapshot
                 JOIN public.stewardship_weekly_digest_preparation p ON p.id=snapshot.preparation_id
                 WHERE snapshot.campaign_id=campaign.id AND p.mode='testing')
       OR EXISTS(SELECT 1 FROM public.stewardship_report_email_snapshot snapshot
                 JOIN public.stewardship_report_email_preparation p ON p.id=snapshot.preparation_id
                 WHERE snapshot.campaign_id=campaign.id AND p.mode='testing') THEN
        RAISE EXCEPTION 'Production confirmation requires rehearsal cleanup' USING ERRCODE='23514';
    END IF;
    RETURN NEW;
END $$;
ALTER FUNCTION public.stewardship_production_confirmation_guard_v1() SECURITY DEFINER;

-- The confirmation's effect: 0212's body, and the campaign transition names the
-- configuration in use now.
CREATE OR REPLACE FUNCTION public.stewardship_production_confirmation_effect_v1() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path TO pg_catalog,public,pg_temp AS $$
DECLARE request public.stewardship_production_request%ROWTYPE;
    demand public.stewardship_activation_catchup%ROWTYPE; task_uuid uuid;
BEGIN
    SELECT * INTO request FROM public.stewardship_production_request WHERE id=NEW.request_id;
    INSERT INTO public.stewardship_campaign_transition(id,campaign_id,request_id,action,
        expected_version,expected_runtime_version,before_state,after_state,before_mode,after_mode,
        configuration_id,token_generation_id,reason,actor_id,correlation_id)
    VALUES(NEW.activation_id,request.campaign_id,NEW.request_key,'activate',
        NEW.expected_campaign_version,NEW.expected_runtime_version,'draft',NEW.target_state,'testing','production',
        -- The version in use now, which the guard has locked, not Start's (#4026).
        (SELECT active_configuration_id FROM public.stewardship_system_configuration),
        NEW.generation_id,'',NEW.actor_id,NEW.correlation_id);
    -- Match the existing allocate_activation contract: one opaque root, one
    -- demand, pinned source, no Family/occurrence/message enumeration here.
    IF NEW.target_state='active' THEN
        SELECT * INTO STRICT demand FROM public.stewardship_activation_catchup WHERE activation_id=NEW.activation_id;
        task_uuid:=gen_random_uuid();
        INSERT INTO public.stewardship_task_run(id,root_id,version,retry_sequence,task_type,
            idempotency_key,domain_request_id,initiated_by_id,actor_id,correlation_id)
        VALUES(task_uuid,task_uuid,1,0,'activation_catchup',demand.id::text,demand.id,
            NEW.actor_id,NEW.actor_id,NEW.correlation_id);
        UPDATE public.stewardship_activation_catchup SET task_root_id=task_uuid,
            -- The population the draft's links cover (#205).
            source_snapshot_id=(SELECT source_snapshot_id FROM public.stewardship_campaign_credentials
                WHERE campaign_id=request.campaign_id),
            version=version+1 WHERE id=demand.id;
    END IF;
    UPDATE public.stewardship_production_request SET state='activated',action='activate',
        command_id=NEW.request_key,version=version+1,actor_id=NEW.actor_id,correlation_id=NEW.correlation_id,
        activated_at=public.stewardship_campaign_now_v1(),activation_digest=NEW.readiness_digest
        WHERE id=NEW.request_id;
    RETURN NEW;
END $$;
ALTER FUNCTION public.stewardship_production_confirmation_effect_v1() SECURITY DEFINER;

-- Whether a worker's claim on the deletion holds: the baseline's body, without the
-- comparison of the configuration.
CREATE OR REPLACE FUNCTION public.stewardship_cleanup_claim_v1(request_uuid uuid)
RETURNS boolean LANGUAGE sql VOLATILE SET search_path TO pg_catalog, public, pg_temp AS $$
    SELECT EXISTS (
        SELECT 1 FROM public.stewardship_production_request r
        JOIN public.stewardship_production_manifest m ON m.request_id=r.id
        JOIN public.stewardship_campaign campaign ON campaign.id=r.campaign_id AND campaign.state='draft'
        JOIN public.stewardship_system_configuration s ON s.current_campaign_id=r.campaign_id
        JOIN public.stewardship_campaign_credentials c ON c.campaign_id=r.campaign_id
        JOIN public.stewardship_task_run t ON t.id=r.run_id AND t.root_id=r.task_id
        WHERE r.id=request_uuid AND r.state='cleanup_running'
          AND t.task_type='production_cleanup' AND t.domain_request_id=r.id
          AND t.state='running' AND t.fence=r.task_fence AND t.worker_id=r.worker_id
          AND t.lease_expires_at>clock_timestamp()
          AND s.mode='testing' AND NOT s.restore_review_required
          AND c.go_live_gate AND c.rehearsal_epoch_id IS NULL AND c.version>=r.gate_version
          AND NOT EXISTS (SELECT 1 FROM public.stewardship_production_cancellation WHERE request_id=r.id)
          AND NOT EXISTS (SELECT 1 FROM public.stewardship_campaign_work_gate WHERE state IN ('preparing','running'))
    ) AND EXISTS (
        SELECT 1 FROM pg_locks WHERE pid=pg_backend_pid() AND locktype='advisory'
          AND classid=736220 AND objid=1 AND objsubid=2 AND mode='ExclusiveLock' AND granted
    )
$$;

-- A deletion that failed for good: the baseline's body, without that comparison.
CREATE OR REPLACE FUNCTION public.stewardship_cleanup_recovery_v1() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path TO pg_catalog, public, pg_temp AS $$
DECLARE request public.stewardship_production_request%ROWTYPE;
BEGIN
    IF NEW.task_type<>'production_cleanup' OR NEW.action<>'recovery_fail' THEN RETURN NULL; END IF;
    SELECT r.* INTO request FROM public.stewardship_production_request r
        JOIN public.stewardship_production_manifest m ON m.request_id=r.id
        WHERE r.id=NEW.domain_request_id AND r.task_id=NEW.root_id FOR UPDATE OF r;
    IF request.id IS NULL OR request.state='cleanup_failed' THEN RETURN NULL; END IF;
    IF NOT EXISTS (
        SELECT 1 FROM public.stewardship_system_configuration s
        JOIN public.stewardship_campaign c ON c.id=s.current_campaign_id
        JOIN public.stewardship_campaign_credentials g ON g.campaign_id=c.id
        WHERE c.id=request.campaign_id AND c.state='draft' AND s.mode='testing'
          AND NOT s.restore_review_required
          AND g.go_live_gate AND g.rehearsal_epoch_id IS NULL AND g.version>=request.gate_version
    ) OR EXISTS (SELECT 1 FROM public.stewardship_campaign_work_gate WHERE state IN ('preparing','running'))
      OR NOT EXISTS (SELECT 1 FROM pg_locks WHERE pid=pg_backend_pid() AND locktype='advisory'
          AND classid=736220 AND objid=1 AND objsubid=2 AND mode='ExclusiveLock' AND granted) THEN
        RAISE EXCEPTION 'Cleanup recovery requires its current gated scope' USING ERRCODE='23514';
    END IF;
    -- The ordinary task owner has already fenced the dead attempt. Mirror its
    -- exact terminal identity in this transaction, with no scheduler data grants.
    UPDATE public.stewardship_production_request SET state='cleanup_failed',
        action='recovery_fail',command_id=gen_random_uuid(),version=version+1,
        run_id=NEW.id,task_fence=NEW.fence,worker_id=NEW.worker_id,
        actor_id=NEW.actor_id,correlation_id=NEW.correlation_id,failure_reason='cleanup_exhausted'
        WHERE id=request.id;
    RETURN NULL;
END $$;
ALTER FUNCTION public.stewardship_cleanup_recovery_v1() SECURITY DEFINER;

DO $check$
DECLARE wrong text;
BEGIN
    SELECT string_agg(expected.signature, ', ') INTO wrong FROM (VALUES
        ('public.stewardship_production_confirmation_guard_v1()','7fa4c1eeb695149b3309941bec54e470',true),
        ('public.stewardship_production_confirmation_effect_v1()','5d1727d9226e0fff89a0aae1746109ea',true),
        ('public.stewardship_cleanup_claim_v1(uuid)','a874c3d968c5cefcdf560dd6f05aa359',false),
        ('public.stewardship_cleanup_recovery_v1()','f06769ae427b4705416d8ba7d102b9ac',true)
    ) expected(signature,digest,definer)
    LEFT JOIN pg_proc p ON p.oid=to_regprocedure(expected.signature)
    WHERE p.oid IS NULL OR md5(p.prosrc)<>expected.digest OR p.prosecdef<>expected.definer
       OR p.proconfig IS DISTINCT FROM ARRAY['search_path=pg_catalog, public, pg_temp'];
    IF wrong IS NOT NULL THEN
        RAISE EXCEPTION 'Migration 0285: not installed as written: %', wrong;
    END IF;
    IF current_setting('stewardship.migration_0285_acl', true) IS DISTINCT FROM (
        SELECT string_agg(p.proname||'/'||coalesce(p.proacl::text,'default')||'/'||coalesce(p.proconfig::text,'')
            ||'/'||p.proowner::regrole::text||'/'||p.prosecdef::text||'/'||p.provolatile::text, ';' ORDER BY p.proname)
        FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
        WHERE n.nspname='public' AND p.proname IN (
        'stewardship_production_confirmation_guard_v1',
        'stewardship_production_confirmation_effect_v1',
        'stewardship_cleanup_claim_v1',
        'stewardship_cleanup_recovery_v1')) THEN
        RAISE EXCEPTION 'Migration 0285: a function lost or changed its owner, grants or settings';
    END IF;
END
$check$;
