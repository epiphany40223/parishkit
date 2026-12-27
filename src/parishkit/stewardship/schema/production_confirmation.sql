-- Only the compiled current-readiness web owner creates this immutable intent.
-- Its private effect repeats scope/version/session/manifest guards and commits
-- lifecycle state plus the existing catch-up demand/task protocol atomically.
CREATE TABLE public.stewardship_production_confirmation (
    id uuid NOT NULL PRIMARY KEY,
    created_at timestamptz DEFAULT statement_timestamp() NOT NULL,
    actor_id uuid,
    correlation_id uuid NOT NULL,
    request_id uuid NOT NULL UNIQUE,
    -- Only confirmations made before #205 name a go-live preparation.
    preparation_id uuid UNIQUE,
    activation_id uuid NOT NULL UNIQUE,
    -- Going live again after Cancel go-live confirms the same generation.
    generation_id uuid NOT NULL,
    request_key uuid NOT NULL UNIQUE,
    session_id uuid NOT NULL,
    authenticated_at timestamptz NOT NULL,
    expires_at timestamptz NOT NULL,
    preview_at timestamptz NOT NULL,
    preview_counts jsonb NOT NULL,
    expected_request_version bigint NOT NULL CHECK(expected_request_version>=0),
    expected_campaign_version bigint NOT NULL CHECK(expected_campaign_version>=0),
    expected_runtime_version bigint NOT NULL CHECK(expected_runtime_version>=0),
    impact_revision bigint NOT NULL CHECK(impact_revision>=0),
    readiness_digest varchar(64) NOT NULL,
    target_state varchar(9) NOT NULL,
    CONSTRAINT production_confirmation_versions CHECK(expected_request_version>=1
        AND expected_campaign_version>=1 AND expected_runtime_version>=1 AND impact_revision>=1),
    CONSTRAINT production_confirmation_digest CHECK(readiness_digest::text ~ '^[0-9a-f]{64}$'),
    CONSTRAINT production_confirmation_target CHECK(target_state::text = ANY(
        ARRAY[('scheduled'::varchar)::text,('active'::varchar)::text]))
);
ALTER TABLE "stewardship_production_confirmation" ADD CONSTRAINT "stewardship_producti_request_id_6d8960f2_fk_stewardsh" FOREIGN KEY ("request_id") REFERENCES "stewardship_production_request" ("id") DEFERRABLE INITIALLY DEFERRED;
ALTER TABLE "stewardship_production_confirmation" ADD CONSTRAINT "stewardship_producti_preparation_id_dec93d84_fk_stewardsh" FOREIGN KEY ("preparation_id") REFERENCES "stewardship_production_tokens" ("id") DEFERRABLE INITIALLY DEFERRED;
ALTER TABLE "stewardship_production_confirmation" ADD CONSTRAINT "stewardship_producti_activation_id_eae020d4_fk_stewardsh" FOREIGN KEY ("activation_id") REFERENCES "stewardship_campaign_transition" ("id") DEFERRABLE INITIALLY DEFERRED;
ALTER TABLE "stewardship_production_confirmation" ADD CONSTRAINT "stewardship_producti_generation_id_0fac5c25_fk_stewardsh" FOREIGN KEY ("generation_id") REFERENCES "stewardship_family_token_generation" ("id") DEFERRABLE INITIALLY DEFERRED;
CREATE INDEX "stewardship_production_confirmation_correlation_id_2fdd4d7c" ON "stewardship_production_confirmation" ("correlation_id");

CREATE FUNCTION public.stewardship_production_confirmation_guard_v1() RETURNS trigger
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
REVOKE ALL ON FUNCTION public.stewardship_production_confirmation_guard_v1() FROM PUBLIC;
CREATE TRIGGER production_confirmation_guard BEFORE INSERT OR UPDATE OR DELETE
    ON public.stewardship_production_confirmation FOR EACH ROW
    EXECUTE FUNCTION public.stewardship_production_confirmation_guard_v1();

CREATE FUNCTION public.stewardship_production_confirmation_effect_v1() RETURNS trigger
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
REVOKE ALL ON FUNCTION public.stewardship_production_confirmation_effect_v1() FROM PUBLIC;
CREATE TRIGGER production_confirmation_effect AFTER INSERT ON public.stewardship_production_confirmation
    FOR EACH ROW EXECUTE FUNCTION public.stewardship_production_confirmation_effect_v1();
