-- Frozen forward migration file 0212 (the repository-wide file sequence):
-- the Testing draft's Family links, and go-live without link preparation
-- (#205, code PR 1). This file is installed by its Django migration in the
-- campaigns app and must never change once released;
-- tests/stewardship/test_schema_migration_files.py pins its digest.
-- Reversing needs its own forward migration.
--
-- Each Family keeps one code and one link per campaign, in Testing and in
-- Production (docs/specs/stewardship/architecture/spec.md, "Real Family
-- credentials in Testing"). Source promotion makes the current Testing
-- draft's links in the transaction that records its population, through
-- the new SECURITY DEFINER stewardship_draft_links_v1, which only the
-- general worker (source promotion's login) may execute; go-live then
-- prepares, replaces and discards no link:
--
-- - stewardship_campaign_runtime_v1 and stewardship_token_activation_v1
--   admit the definer's first pointer for the current Testing draft, only
--   under its transaction-local marker; token activation keeps its
--   generation checks for that pointer and for reopen, and its
--   Testing-cleanup checks move to Confirm Production's guard, since
--   activation now carries the generation that is already active;
-- - stewardship_token_issuance_v1 admits a link into the current Testing
--   draft's active generation, as later promotions add them;
-- - stewardship_token_gate_release_v1 releases the go-live gate when the
--   campaign leaves draft through activate, not when its generation changes;
-- - stewardship_campaign_transition_v1: activate carries the campaign's
--   active generation, and only for an admitted Confirm Production (or the
--   schema owner); stewardship_campaign_transition_effect_v1 and
--   stewardship_token_campaign_effects_v1: Cancel go-live (withdraw) keeps
--   every code and link and still ends every session;
-- - stewardship_production_confirmation: generation_id loses its UNIQUE
--   constraint (going live again confirms the same generation) and
--   preparation_id becomes nullable (a new confirmation has none); its
--   guard requires the active generation to cover every Portal-eligible
--   Family and makes the moved Testing-cleanup checks, and its effect takes
--   catch-up's source snapshot from the population, which
--   stewardship_catchup_allocation_v1 requires at commit (the generation
--   keeps the older snapshot its links were first made on).
--
-- It refuses to run while a go-live request is open (neither cancelled nor
-- activated), or while the current campaign is a draft with a building or
-- ready generation, so no go-live preparation is left behind; afterwards
-- nothing creates one for a draft. The DO block at the end refuses to
-- commit unless everything is installed as declared. No temporary objects:
-- the migration login has no TEMP privilege.
SET LOCAL check_function_bodies = false;
SET LOCAL search_path = public;

DO $refuse$
BEGIN
    IF EXISTS (SELECT 1 FROM public.stewardship_production_request
               WHERE state NOT IN ('cancelled','activated')) THEN
        RAISE EXCEPTION 'Migration 0212 (draft links) needs no go-live in progress: stop it first';
    END IF;
    IF EXISTS (SELECT 1 FROM public.stewardship_system_configuration runtime
               JOIN public.stewardship_campaign campaign ON campaign.id=runtime.current_campaign_id
               JOIN public.stewardship_family_token_generation generation
                 ON generation.campaign_id=campaign.id
               WHERE campaign.state='draft' AND generation.state IN ('building','ready')) THEN
        RAISE EXCEPTION 'Migration 0212 (draft links) needs no Family link preparation left on the draft';
    END IF;
END
$refuse$;

ALTER TABLE public.stewardship_production_confirmation
    DROP CONSTRAINT IF EXISTS stewardship_production_confirmation_generation_id_key;
ALTER TABLE public.stewardship_production_confirmation ALTER COLUMN preparation_id DROP NOT NULL;

CREATE FUNCTION public.stewardship_draft_links_v1(target_campaign uuid, sealing_key text,
    key_digest text, token_ids uuid[], family_ids uuid[], ciphertexts text[], digests text[],
    correlation uuid) RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path TO pg_catalog,public,pg_temp AS $$
DECLARE target public.stewardship_campaign%ROWTYPE;
    runtime public.stewardship_system_configuration%ROWTYPE;
    deployment public.stewardship_credential_deployment%ROWTYPE;
    population public.stewardship_campaign_credentials%ROWTYPE;
    generation_uuid uuid := gen_random_uuid();
    total bigint := cardinality(token_ids);
BEGIN
    IF session_user<>'pk_stewardship_worker' AND NOT pg_has_role(session_user,
        (SELECT nspowner FROM pg_namespace WHERE nspname='public'),'USAGE') THEN
        RAISE EXCEPTION 'Only source promotion makes the draft''s Family links'
            USING ERRCODE='42501';
    END IF;
    -- Inside source promotion: the work order, then the shared key-set
    -- try-lock its caller took first; this function adds no lock of its own.
    IF NOT EXISTS(SELECT 1 FROM pg_locks WHERE pid=pg_backend_pid() AND locktype='advisory'
            AND classid=736220 AND objid=1 AND objsubid=2 AND mode='ExclusiveLock' AND granted)
       OR NOT EXISTS(SELECT 1 FROM pg_locks WHERE pid=pg_backend_pid() AND locktype='advisory'
            AND classid=736226 AND objid=1 AND objsubid=2 AND granted) THEN
        RAISE EXCEPTION 'Draft links require source promotion''s lock order'
            USING ERRCODE='42501';
    END IF;
    -- Rows the caller already holds, in its order: runtime and deployment
    -- shared, then the campaign and its population for update.
    SELECT * INTO runtime FROM public.stewardship_system_configuration FOR SHARE;
    SELECT * INTO deployment FROM public.stewardship_credential_deployment FOR SHARE;
    SELECT * INTO target FROM public.stewardship_campaign WHERE id=target_campaign FOR UPDATE;
    SELECT * INTO population FROM public.stewardship_campaign_credentials
        WHERE campaign_id=target_campaign FOR UPDATE;
    IF target.id IS NULL OR population.id IS NULL OR deployment.id IS NULL
       OR runtime.mode<>'testing' OR runtime.restore_review_required
       OR runtime.current_campaign_id IS DISTINCT FROM target.id
       OR target.state<>'draft' OR target.active_token_generation_id IS NOT NULL
       OR population.population_dirty
       OR EXISTS(SELECT 1 FROM public.stewardship_source_current source
                 WHERE source.generation>population.source_generation)
       OR EXISTS(SELECT 1 FROM public.stewardship_family_token_generation g
                 WHERE g.campaign_id=target.id AND g.state IN ('building','ready'))
       OR key_digest IS DISTINCT FROM (SELECT inventory_digest
            FROM public.stewardship_credential_key_state WHERE kind='token_public') THEN
        RAISE EXCEPTION 'Draft links require the current Testing draft without links'
            USING ERRCODE='23514';
    END IF;
    -- Running as the owner skips the worker-only checks of each sealed
    -- link, so they are repeated here: a sealed candidate under this
    -- generation's key and a 64-hex-character digest, one per Family.
    IF total IS NULL OR total<>population.eligible_count
       OR cardinality(family_ids) IS DISTINCT FROM total
       OR cardinality(ciphertexts) IS DISTINCT FROM total
       OR cardinality(digests) IS DISTINCT FROM total
       OR EXISTS(SELECT 1 FROM unnest(ciphertexts,digests) AS v(ciphertext,digest)
           WHERE v.digest IS NULL OR v.digest !~ '^[0-9a-f]{64}$'
              OR CASE WHEN public.stewardship_valid_sealed_candidate_v1(v.ciphertext)
                      THEN (v.ciphertext::jsonb->>'kid') IS DISTINCT FROM sealing_key
                      ELSE true END) THEN
        RAISE EXCEPTION 'Draft links must be sealed with the current token key'
            USING ERRCODE='23514';
    END IF;
    INSERT INTO public.stewardship_family_token_generation(id,actor_id,correlation_id,version,
        operation_id,task_id,credential_epoch,restore_id,preparation_revision,source_snapshot_id,
        source_generation,key_id,key_inventory_digest,coverage_digest,coverage_count,checkpoint,
        state,campaign_id,configuration_id,configuration_request_id)
    VALUES(generation_uuid,NULL,correlation,1,gen_random_uuid(),NULL,deployment.family_link_epoch,
        deployment.restore_id,1,population.source_snapshot_id,population.source_generation,
        sealing_key,key_digest,population.eligibility_digest,population.eligible_count,0,
        'building',target.id,target.active_configuration_id,NULL);
    INSERT INTO public.stewardship_family_token(id,actor_id,correlation_id,version,ciphertext,
        digest,campaign_id,generation_id,family_id)
    SELECT v.id,NULL,correlation,1,v.ciphertext,v.digest,target.id,generation_uuid,v.family
        FROM unnest(token_ids,family_ids,ciphertexts,digests) AS v(id,family,ciphertext,digest);
    -- Ready only with exact coverage of the population (the generation
    -- state guard), then the campaign's first pointer, which token
    -- activation and the campaign runtime guard admit only under this
    -- transaction-local marker naming this generation.
    UPDATE public.stewardship_family_token_generation SET state='ready',
        completed_at=public.stewardship_campaign_now_v1(),version=version+1
        WHERE id=generation_uuid;
    PERFORM set_config('stewardship.draft_links',generation_uuid::text,true);
    UPDATE public.stewardship_campaign SET active_token_generation_id=generation_uuid,
        version=version+1 WHERE id=target.id;
    PERFORM set_config('stewardship.draft_links','',true);
    INSERT INTO public.stewardship_audit_event(id,actor_id,correlation_id,event_type,subject_id)
    VALUES(gen_random_uuid(),NULL,correlation,'family_tokens_ready',generation_uuid);
    RETURN generation_uuid;
END $$;
-- Stated again on its own, as every definer is. EXECUTE comes from the
-- worker's runtime grants (database-grants), for the general worker only.
ALTER FUNCTION public.stewardship_draft_links_v1(uuid, text, text, uuid[], uuid[], text[], text[], uuid) SECURITY DEFINER;
REVOKE ALL ON FUNCTION public.stewardship_draft_links_v1(uuid, text, text, uuid[], uuid[], text[], text[], uuid) FROM PUBLIC;

CREATE OR REPLACE FUNCTION public.stewardship_campaign_runtime_v1() RETURNS trigger
    LANGUAGE plpgsql
    SET search_path TO 'pg_catalog', 'public', 'pg_temp'
    AS $$
BEGIN
    IF TG_OP='DELETE' THEN RAISE EXCEPTION 'Campaign deletion requires exceptional purge' USING ERRCODE='23514'; END IF;
    IF (TG_OP='INSERT' AND NEW.production_cycle<>0) OR (TG_OP='UPDATE' AND
        NEW.production_cycle<>OLD.production_cycle+(CASE WHEN EXISTS (
            SELECT 1 FROM stewardship_campaign_transition t WHERE t.campaign_id=NEW.id
                AND t.expected_version=OLD.version AND t.action='withdraw'
                AND t.before_state=OLD.state AND t.after_state=NEW.state
                AND t.actor_id IS NOT DISTINCT FROM NEW.actor_id AND t.correlation_id=NEW.correlation_id
        ) THEN 1 ELSE 0 END)) THEN
        RAISE EXCEPTION 'Production cycle requires withdrawal evidence' USING ERRCODE='23514';
    END IF;
    IF TG_OP='UPDATE' AND NEW.active_configuration_id=OLD.active_configuration_id THEN
        IF NOT EXISTS (SELECT 1 FROM stewardship_campaign_transition t
            WHERE t.campaign_id=NEW.id AND t.expected_version=OLD.version
              AND t.before_state=OLD.state AND t.after_state=NEW.state
              AND t.actor_id IS NOT DISTINCT FROM NEW.actor_id AND t.correlation_id=NEW.correlation_id)
            AND NOT EXISTS (SELECT 1 FROM stewardship_campaign_control k WHERE k.campaign_id=NEW.id AND k.expected_version=OLD.version
                AND k.actor_id IS NOT DISTINCT FROM NEW.actor_id AND k.correlation_id=NEW.correlation_id AND NEW.state=OLD.state)
            -- The Testing draft's own links (#205): stewardship_draft_links_v1
            -- sets the first active generation of the current draft, and
            -- only that pointer and the version, under its transaction-local
            -- marker naming that generation. Any login can set the marker:
            -- it says which write is meant. The pointer's column grants, and
            -- stewardship_token_activation_v1's ready, current and complete
            -- generation, are what protect it.
            AND NOT (OLD.state='draft' AND OLD.active_token_generation_id IS NULL
                AND NEW.active_token_generation_id IS NOT NULL
                AND current_setting('stewardship.draft_links',true)=NEW.active_token_generation_id::text
                AND (to_jsonb(NEW)-ARRAY['active_token_generation_id','version','updated_at'])
                    =(to_jsonb(OLD)-ARRAY['active_token_generation_id','version','updated_at'])
                AND EXISTS (SELECT 1 FROM stewardship_system_configuration r WHERE r.current_campaign_id=NEW.id
                    AND r.mode='testing' AND NOT r.restore_review_required)) THEN
            RAISE EXCEPTION 'Campaign writes require lifecycle evidence' USING ERRCODE='23514';
        END IF;
    ELSIF NOT EXISTS (
        SELECT 1 FROM stewardship_system_configuration r
        JOIN stewardship_campaign_configuration c ON c.configuration_id=r.active_configuration_id
        JOIN stewardship_config_activation a ON a.configuration_id=r.active_configuration_id
        WHERE r.current_campaign_id=NEW.id AND c.id=NEW.active_configuration_id AND c.record_id=NEW.id
          AND a.actor_id IS NOT DISTINCT FROM NEW.actor_id AND a.correlation_id=NEW.correlation_id
    ) THEN RAISE EXCEPTION 'Campaign projection requires activation evidence' USING ERRCODE='23514'; END IF;
    IF TG_OP='UPDATE' AND NEW.active_configuration_id<>OLD.active_configuration_id
       AND (to_jsonb(NEW)-ARRAY['active_configuration_id','version','updated_at','actor_id','correlation_id'])
        IS DISTINCT FROM (to_jsonb(OLD)-ARRAY['active_configuration_id','version','updated_at','actor_id','correlation_id']) THEN
        RAISE EXCEPTION 'Configuration cannot mutate campaign runtime' USING ERRCODE='23514';
    END IF;
    RETURN NEW;
END $$;

CREATE OR REPLACE FUNCTION public.stewardship_token_activation_v1() RETURNS trigger
    LANGUAGE plpgsql
    SET search_path TO 'pg_catalog', 'public', 'pg_temp'
    AS $$
DECLARE generation stewardship_family_token_generation%ROWTYPE;
    population stewardship_campaign_credentials%ROWTYPE;
    deployment stewardship_credential_deployment%ROWTYPE;
    current_key_digest text;
BEGIN
    IF NEW.active_token_generation_id IS NULL OR NEW.active_token_generation_id IS NOT DISTINCT FROM OLD.active_token_generation_id THEN RETURN NEW; END IF;
    -- Only two writes select a generation (#205): reopen, and the first
    -- pointer stewardship_draft_links_v1 sets for the current Testing draft
    -- under its marker. Activation carries the generation already active,
    -- so its Testing-cleanup checks are the confirmation guard's.
    IF NOT ((OLD.state='closed' AND NEW.state='active')
        OR (OLD.state='draft' AND NEW.state='draft' AND OLD.active_token_generation_id IS NULL
            AND current_setting('stewardship.draft_links',true)=NEW.active_token_generation_id::text
            AND EXISTS (SELECT 1 FROM stewardship_system_configuration r WHERE r.current_campaign_id=NEW.id
                AND r.mode='testing' AND NOT r.restore_review_required))) THEN
        RAISE EXCEPTION 'Only reopen or the draft''s own links select a token generation' USING ERRCODE='23514'; END IF;
    IF NOT pg_try_advisory_xact_lock_shared(736226,1) THEN
        RAISE EXCEPTION 'Token key rotation is busy; retry' USING ERRCODE='23514'; END IF;
    SELECT * INTO deployment FROM stewardship_credential_deployment FOR SHARE;
    SELECT * INTO generation FROM stewardship_family_token_generation WHERE id=NEW.active_token_generation_id FOR UPDATE;
    SELECT * INTO population FROM stewardship_campaign_credentials WHERE campaign_id=NEW.id FOR UPDATE;
    SELECT inventory_digest INTO current_key_digest FROM stewardship_credential_key_state WHERE kind='token_public';
    IF generation.id IS NULL OR population.id IS NULL OR deployment.id IS NULL
       OR generation.campaign_id<>NEW.id OR generation.state<>'ready'
       OR generation.credential_epoch IS DISTINCT FROM deployment.family_link_epoch
       OR generation.key_inventory_digest IS DISTINCT FROM current_key_digest
       OR population.population_dirty
       OR generation.coverage_digest IS DISTINCT FROM population.eligibility_digest
       OR generation.coverage_count IS DISTINCT FROM population.eligible_count
       OR generation.source_snapshot_id IS DISTINCT FROM population.source_snapshot_id
       OR generation.source_generation IS DISTINCT FROM population.source_generation THEN
        RAISE EXCEPTION 'Campaign requires a complete current token generation' USING ERRCODE='23514'; END IF;
    IF generation.configuration_request_id IS NULL THEN
        IF generation.configuration_id IS DISTINCT FROM NEW.active_configuration_id THEN
            RAISE EXCEPTION 'Prepared token configuration changed' USING ERRCODE='23514'; END IF;
    ELSIF NOT EXISTS(
        SELECT 1 FROM stewardship_campaign_config_intent i
        JOIN stewardship_config_request r ON r.id=i.request_id
        JOIN stewardship_campaign_configuration p ON p.configuration_id=r.candidate_version_id AND p.record_id=NEW.id
        WHERE i.request_id=generation.configuration_request_id AND i.campaign_id=NEW.id
          AND i.action='reopen' AND i.prior_projection_id=generation.configuration_id
          AND i.token_generation_id=generation.id AND p.id=NEW.active_configuration_id
    ) THEN
        RAISE EXCEPTION 'Prepared tokens do not match the reviewed reopen candidate' USING ERRCODE='23514';
    END IF;
    RETURN NEW;
END $$;

CREATE OR REPLACE FUNCTION public.stewardship_token_issuance_v1() RETURNS trigger
    LANGUAGE plpgsql
    SET search_path TO 'pg_catalog', 'public', 'pg_temp'
    AS $$
DECLARE generation stewardship_family_token_generation%ROWTYPE;
    current_epoch uuid;
BEGIN
    SELECT family_link_epoch INTO current_epoch
        FROM stewardship_credential_deployment FOR SHARE;
    SELECT * INTO generation FROM stewardship_family_token_generation
        WHERE id=NEW.generation_id FOR SHARE;
    IF generation.id IS NULL OR generation.state NOT IN('building','active')
       OR generation.credential_epoch IS DISTINCT FROM current_epoch
       OR NOT EXISTS(SELECT 1 FROM stewardship_family_campaign
                     WHERE id=NEW.family_id AND portal_eligible FOR SHARE) THEN
        RAISE EXCEPTION 'Token issuance requires a current eligible generation'
            USING ERRCODE='23514';
    END IF;
    IF generation.state='active' AND NOT EXISTS(
        SELECT 1 FROM stewardship_campaign c
        JOIN stewardship_system_configuration s ON s.current_campaign_id=c.id
        WHERE c.id=generation.campaign_id AND c.active_token_generation_id=generation.id
          -- A live campaign in Production, or the current Testing draft,
          -- whose links are made before go-live (#205).
          AND ((c.state IN('scheduled','active') AND s.mode='production')
               OR (c.state='draft' AND s.mode='testing'))
          AND NOT s.restore_review_required
        FOR SHARE OF c,s
    ) THEN
        RAISE EXCEPTION 'Live token issuance is not admitted'
            USING ERRCODE='23514';
    END IF;
    RETURN NEW;
END $$;

CREATE OR REPLACE FUNCTION public.stewardship_token_gate_release_v1() RETURNS trigger
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'public', 'pg_temp'
    AS $$ BEGIN
    -- Confirm Production releases the go-live gate: the campaign leaves
    -- draft through activate (#205), whose generation is already active.
    IF OLD.state='draft' AND NEW.state IN ('scheduled','active') THEN
        UPDATE stewardship_campaign_credentials SET go_live_gate=false,version=version+1
        WHERE campaign_id=NEW.id AND go_live_gate;
    END IF;
    RETURN NEW;
END $$;
ALTER FUNCTION public.stewardship_token_gate_release_v1() SECURITY DEFINER;

CREATE OR REPLACE FUNCTION public.stewardship_token_campaign_effects_v1() RETURNS trigger
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'public', 'pg_temp'
    AS $$ BEGIN
    IF NEW.active_token_generation_id IS DISTINCT FROM OLD.active_token_generation_id AND NEW.active_token_generation_id IS NOT NULL THEN
        UPDATE stewardship_family_token_generation SET state='active',version=version+1
        WHERE id=NEW.active_token_generation_id AND state='ready';
    END IF;
    -- Close destroys the links. Cancel go-live (a scheduled campaign's
    -- return to draft) keeps every code and link (#205) and ends sessions.
    IF NEW.state='closed' AND OLD.state<>'closed' THEN
        UPDATE stewardship_family_token SET ciphertext=NULL,digest=NULL,destroyed_at=stewardship_campaign_now_v1(),version=version+1
        WHERE campaign_id=NEW.id AND destroyed_at IS NULL;
        UPDATE stewardship_family_token_generation SET state='superseded',version=version+1
        WHERE campaign_id=NEW.id AND state NOT IN ('superseded','cancelled');
    END IF;
    IF (NEW.state='closed' AND OLD.state<>'closed') OR (NEW.state='draft' AND OLD.state='scheduled') THEN
        -- At the close, a session Open form's hand-off started (#2294:
        -- assisted_by_id, set only by stewardship_family_assisted_login_v1)
        -- stays live, so Staff mid-entry keep their unsaved work; every
        -- Family's own session ends here, and every session ends when a
        -- scheduled campaign returns to draft.
        UPDATE stewardship_family_session SET revoked_at=greatest(stewardship_campaign_now_v1(),last_activity_at),version=version+1
        WHERE family_id IN(SELECT id FROM stewardship_family_campaign WHERE campaign_id=NEW.id) AND revoked_at IS NULL
          AND (NEW.state<>'closed' OR assisted_by_id IS NULL);
    END IF;
    RETURN NEW;
END $$;
ALTER FUNCTION public.stewardship_token_campaign_effects_v1() SECURITY DEFINER;

CREATE OR REPLACE FUNCTION public.stewardship_campaign_transition_v1() RETURNS trigger
    LANGUAGE plpgsql
    SET search_path TO 'pg_catalog', 'public', 'pg_temp'
    AS $$
DECLARE c stewardship_campaign%ROWTYPE; r stewardship_system_configuration%ROWTYPE;
    p stewardship_campaign_configuration%ROWTYPE; expected_state text; expected_mode text;
    instant timestamptz := stewardship_campaign_now_v1();
BEGIN
    PERFORM pg_advisory_xact_lock(736220,1);
    -- Lifecycle state is an export admission input (#147).
    PERFORM stewardship_export_campaign_lock_v1(NEW.campaign_id,true);
    SELECT * INTO r FROM stewardship_system_configuration FOR UPDATE;
    SELECT * INTO c FROM stewardship_campaign WHERE id=NEW.campaign_id FOR UPDATE;
    IF NOT FOUND OR c.version<>NEW.expected_version OR r.version<>NEW.expected_runtime_version
       OR c.state<>NEW.before_state OR r.mode<>NEW.before_mode
       OR NEW.configuration_id<>r.active_configuration_id
       OR r.current_campaign_id IS DISTINCT FROM c.id OR r.restore_review_required
       OR EXISTS (SELECT 1 FROM stewardship_campaign_work_gate WHERE state IN ('preparing','running')) THEN
        RAISE EXCEPTION 'Campaign transition has stale or blocked inputs' USING ERRCODE='23514';
    END IF;
    SELECT * INTO p FROM stewardship_campaign_configuration WHERE id=c.active_configuration_id;
    expected_mode := r.mode;
    CASE NEW.action
        WHEN 'activate' THEN
            -- Activation carries the draft's active generation (#205), and
            -- only Confirm Production activates: its effect inserts this
            -- row for the confirmation its guard admitted after the
            -- coverage and Testing-cleanup checks. Only the schema owner
            -- may activate without one.
            IF c.state<>'draft' OR r.mode<>'testing' OR instant>=p.ends_at OR NEW.token_generation_id IS NULL
               OR NEW.token_generation_id IS DISTINCT FROM c.active_token_generation_id
               OR (NOT pg_has_role(session_user,(SELECT nspowner FROM pg_namespace WHERE nspname='public'),'USAGE')
                   AND NOT EXISTS (SELECT 1 FROM stewardship_production_confirmation confirmation
                       WHERE confirmation.activation_id=NEW.id
                         AND confirmation.generation_id=NEW.token_generation_id)) THEN
                RAISE EXCEPTION 'Activation is not admitted' USING ERRCODE='23514'; END IF;
            expected_state := CASE WHEN instant<p.starts_at THEN 'scheduled' ELSE 'active' END;
            expected_mode := 'production';
        WHEN 'start' THEN
            IF c.state<>'scheduled' OR r.mode<>'production' OR instant<p.starts_at THEN
                RAISE EXCEPTION 'Start is not due' USING ERRCODE='23514'; END IF;
            expected_state := 'active';
        WHEN 'close' THEN
            IF c.state<>'active' OR r.mode<>'production' OR instant<p.ends_at THEN
                RAISE EXCEPTION 'Close is not due' USING ERRCODE='23514'; END IF;
            expected_state := 'closed';
        WHEN 'withdraw' THEN
            IF c.state<>'scheduled' OR c.ever_active OR r.mode<>'production' OR instant>=p.starts_at OR NEW.reason='' OR NOT stewardship_campaign_quiet_v1(c.id) THEN
                RAISE EXCEPTION 'Withdrawal is not admitted' USING ERRCODE='23514'; END IF;
            expected_state := 'draft'; expected_mode := 'testing';
        WHEN 'reopen' THEN
            IF c.state<>'closed' OR NEW.token_generation_id IS NULL OR instant>=p.ends_at OR instant<p.starts_at
               OR NOT stewardship_campaign_quiet_v1(c.id) OR NOT EXISTS (
                   SELECT 1 FROM stewardship_campaign_config_intent i JOIN stewardship_config_activation a ON a.request_id=i.request_id
                   JOIN stewardship_campaign_configuration prior ON prior.id=i.prior_projection_id
                   WHERE a.configuration_id=NEW.configuration_id AND i.action='reopen' AND i.campaign_id=c.id
                   AND i.prior_projection_id=NEW.prior_projection_id AND p.starts_at=prior.starts_at AND p.ends_at>prior.ends_at
                   AND i.token_generation_id=NEW.token_generation_id AND i.expected_version+1=c.version
                   AND i.expected_runtime_version+1=r.version AND i.actor_id=NEW.actor_id
               ) THEN RAISE EXCEPTION 'Reopen requires exact extended configuration intent' USING ERRCODE='23514'; END IF;
            expected_state:='active'; expected_mode:='production';
        WHEN 'archive' THEN
            IF c.state<>'closed' OR NOT stewardship_campaign_quiet_v1(c.id) THEN
                RAISE EXCEPTION 'Archive requires closed and quiet campaign' USING ERRCODE='23514'; END IF;
            IF EXISTS (SELECT 1 FROM stewardship_outbox_message receipt
                   WHERE receipt.campaign_id=c.id AND receipt.purpose='receipt'
                     AND receipt.mode='production' AND receipt.state<>'delivered') THEN
                RAISE EXCEPTION 'Archive requires resolved submission confirmations' USING ERRCODE='23514'; END IF;
            -- Every email of the campaign settled first (#2305): the delivery
            -- resolution guard refuses an archived campaign's email, so one
            -- left delivery_unknown (or still in flight, which may end so)
            -- could never be settled and would hold a mail halt for good.
            IF EXISTS (SELECT 1 FROM stewardship_outbox_message unsettled
                   WHERE unsettled.campaign_id=c.id
                     AND unsettled.state IN ('pending','retry_wait','submitting','delivery_unknown')) THEN
                RAISE EXCEPTION 'Archive requires settled campaign email' USING ERRCODE='23514'; END IF;
            expected_state := 'archived';
        WHEN 'unarchive' THEN
            IF c.state<>'archived' OR NOT stewardship_campaign_quiet_v1(c.id) THEN
                RAISE EXCEPTION 'Unarchive is not admitted' USING ERRCODE='23514'; END IF;
            expected_state := 'closed';
        ELSE RAISE EXCEPTION 'Unsupported campaign transition' USING ERRCODE='23514';
    END CASE;
    IF NEW.after_state<>expected_state OR NEW.after_mode<>expected_mode
       OR (NEW.action NOT IN ('start','close') AND NEW.actor_id IS NULL) THEN
        RAISE EXCEPTION 'Campaign transition result or actor is inconsistent' USING ERRCODE='23514';
    END IF;
    IF NEW.action IN ('start','close') AND NOT EXISTS (
        SELECT 1 FROM stewardship_campaign_boundary b JOIN stewardship_task_run t ON t.id=b.task_id
        WHERE b.id=NEW.boundary_id AND b.campaign_id=c.id AND b.kind=NEW.action AND b.state='pending'
          AND b.due_at=CASE WHEN NEW.action='start' THEN p.starts_at ELSE p.ends_at END
          AND t.state='running' AND t.lease_expires_at>clock_timestamp()
          AND t.fence=NEW.task_fence AND t.worker_id=NEW.actor_id
    ) THEN RAISE EXCEPTION 'Boundary requires a current fenced task' USING ERRCODE='23514'; END IF;
    RETURN NEW;
END $$;

CREATE OR REPLACE FUNCTION public.stewardship_campaign_transition_effect_v1() RETURNS trigger
    LANGUAGE plpgsql
    SET search_path TO 'pg_catalog', 'public', 'pg_temp'
    AS $$
BEGIN
    UPDATE stewardship_campaign SET state=NEW.after_state, version=version+1,
        structural_locked=CASE WHEN NEW.action='withdraw' THEN false WHEN NEW.action='activate' THEN true ELSE structural_locked END,
        ever_active=ever_active OR NEW.after_state='active',
        -- Cancel go-live (withdraw) keeps the draft's links (#205); activate
        -- carries the generation that is already active.
        active_token_generation_id=CASE WHEN NEW.action IN ('activate','reopen') THEN NEW.token_generation_id
            WHEN NEW.action='close' THEN NULL ELSE active_token_generation_id END,
        readiness_revision=readiness_revision+CASE WHEN NEW.action IN ('activate','withdraw','reopen') THEN 1 ELSE 0 END,
        production_cycle=production_cycle+CASE WHEN NEW.action='withdraw' THEN 1 ELSE 0 END,
        actor_id=NEW.actor_id, correlation_id=NEW.correlation_id WHERE id=NEW.campaign_id;
    INSERT INTO stewardship_runtime_transition(id,request_id,expected_version,action,before_mode,after_mode,
        before_campaign_id,after_campaign_id,campaign_transition_id,reason,actor_id,correlation_id)
    VALUES (gen_random_uuid(),NEW.request_id,NEW.expected_runtime_version,'campaign',NEW.before_mode,NEW.after_mode,
        NEW.campaign_id,NEW.campaign_id,NEW.id,NEW.reason,NEW.actor_id,NEW.correlation_id);
    IF NEW.action='activate' AND NEW.after_state='active' THEN
        INSERT INTO stewardship_activation_catchup(id,campaign_id,activation_id,cutoff,configuration_id,
            phase,cursor,groups_completed,items_completed,failure_code,version,actor_id,correlation_id)
        VALUES (gen_random_uuid(),NEW.campaign_id,NEW.id,stewardship_campaign_now_v1(),NEW.configuration_id,
            'pending','',0,0,'',1,NEW.actor_id,NEW.correlation_id);
    END IF;
    IF NEW.boundary_id IS NOT NULL THEN
        UPDATE stewardship_campaign_boundary SET state='succeeded',transition_id=NEW.id,
            completed_at=stewardship_campaign_now_v1(),version=version+1,actor_id=NEW.actor_id,
            correlation_id=NEW.correlation_id WHERE id=NEW.boundary_id;
    END IF;
    INSERT INTO stewardship_audit_event(id,actor_id,correlation_id,event_type,subject_id,campaign_reference)
    VALUES (gen_random_uuid(),NEW.actor_id,NEW.correlation_id,'campaign_'||NEW.action,NEW.id,NEW.campaign_id);
    RETURN NEW;
END $$;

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
    -- The Testing-cleanup checks token activation made until #205: no
    -- current rehearsal, rehearsal credential, Testing submission, Testing
    -- form baseline or Testing digest or report-email snapshot remains.
    IF population.rehearsal_epoch_id IS NOT NULL
       OR EXISTS(SELECT 1 FROM public.stewardship_rehearsal_credential c
                 JOIN public.stewardship_rehearsal_epoch e ON e.id=c.epoch_id WHERE e.campaign_id=campaign.id)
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
        request.configuration_id,NEW.generation_id,'',NEW.actor_id,NEW.correlation_id);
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

CREATE OR REPLACE FUNCTION public.stewardship_catchup_allocation_v1() RETURNS trigger
LANGUAGE plpgsql SET search_path TO pg_catalog,public,pg_temp AS $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM public.stewardship_activation_catchup d
        JOIN public.stewardship_campaign_transition a ON a.id=d.activation_id
        JOIN public.stewardship_family_token_generation g ON g.id=a.token_generation_id
        -- The population the links cover now (#205), not the older snapshot
        -- the generation was made on: later promotions extend it.
        JOIN public.stewardship_campaign_credentials p ON p.campaign_id=d.campaign_id
        JOIN public.stewardship_task_run t ON t.id=d.task_root_id
        WHERE d.id=NEW.id AND t.root_id=t.id
          AND t.task_type='activation_catchup' AND t.domain_request_id=d.id
          AND t.idempotency_key=d.id::text
          AND t.initiated_by_id IS NOT DISTINCT FROM a.actor_id
          AND d.source_snapshot_id=p.source_snapshot_id
          AND g.campaign_id=d.campaign_id
    ) THEN RAISE EXCEPTION 'Activation requires its atomic catch-up task binding'
        USING ERRCODE='23514'; END IF;
    RETURN NULL;
END $$;

-- Refuse to commit unless everything above is installed as declared: the
-- definer (a definer with the fixed search_path, its caller, lock and
-- per-link checks, and no PUBLIC execute), each replaced body with its new
-- rule and without the one it retired, the definers' rights, and the
-- confirmation table's columns. It reads only the catalog. The missing
-- function is checked first, on its own, because PostgreSQL does not
-- short-circuit OR and the ::regprocedure casts below would otherwise fail
-- with their own error.
DO $check$
DECLARE definer text := 'public.stewardship_draft_links_v1(uuid,text,text,uuid[],uuid[],text[],text[],uuid)';
BEGIN
    IF to_regprocedure(definer) IS NULL THEN
        RAISE EXCEPTION 'Migration 0212 (draft links) is not installed as declared';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_proc p
           WHERE p.oid=definer::regprocedure AND p.prosecdef
             AND p.prorettype='uuid'::regtype AND NOT p.proretset
             AND p.proconfig=ARRAY['search_path=pg_catalog, public, pg_temp']
             AND p.prosrc LIKE '%session_user<>''pk_stewardship_worker''%'
             AND p.prosrc LIKE '%classid=736220 AND objid=1 AND objsubid=2%'
             AND p.prosrc LIKE '%public.stewardship_valid_sealed_candidate_v1(v.ciphertext)%'
             AND p.prosrc LIKE '%v.digest !~ ''^[0-9a-f]{64}$''%'
             AND p.prosrc LIKE '%g.state IN (''building'',''ready'')%'
             AND p.prosrc LIKE '%set_config(''stewardship.draft_links'',generation_uuid::text,true)%')
       OR has_function_privilege('public', definer, 'EXECUTE')
       OR NOT EXISTS (SELECT 1 FROM pg_proc p
           WHERE p.oid='public.stewardship_campaign_runtime_v1()'::regprocedure
             AND p.prosrc LIKE '%current_setting(''stewardship.draft_links'',true)=NEW.active_token_generation_id::text%')
       OR NOT EXISTS (SELECT 1 FROM pg_proc p
           WHERE p.oid='public.stewardship_token_activation_v1()'::regprocedure
             AND p.prosrc LIKE '%own links select a token generation%'
             AND p.prosrc NOT LIKE '%stewardship_rehearsal_credential%'
             AND p.prosrc NOT LIKE '%population.rehearsal_epoch_id%')
       OR NOT EXISTS (SELECT 1 FROM pg_proc p
           WHERE p.oid='public.stewardship_token_issuance_v1()'::regprocedure
             AND p.prosrc LIKE '%(c.state=''draft'' AND s.mode=''testing'')%')
       OR NOT EXISTS (SELECT 1 FROM pg_proc p
           WHERE p.oid='public.stewardship_token_gate_release_v1()'::regprocedure AND p.prosecdef
             AND p.prosrc LIKE '%IF OLD.state=''draft'' AND NEW.state IN (''scheduled'',''active'') THEN%'
             AND p.prosrc NOT LIKE '%IS DISTINCT FROM OLD.active_token_generation_id%')
       OR NOT EXISTS (SELECT 1 FROM pg_proc p
           WHERE p.oid='public.stewardship_token_campaign_effects_v1()'::regprocedure AND p.prosecdef
             AND p.prosrc LIKE '%IF NEW.state=''closed'' AND OLD.state<>''closed'' THEN
        UPDATE stewardship_family_token SET%')
       OR NOT EXISTS (SELECT 1 FROM pg_proc p
           WHERE p.oid='public.stewardship_campaign_transition_v1()'::regprocedure
             AND p.prosrc LIKE '%OR NEW.token_generation_id IS DISTINCT FROM c.active_token_generation_id%'
             AND p.prosrc LIKE '%WHERE confirmation.activation_id=NEW.id%')
       OR NOT EXISTS (SELECT 1 FROM pg_proc p
           WHERE p.oid='public.stewardship_campaign_transition_effect_v1()'::regprocedure
             AND p.prosrc LIKE '%WHEN NEW.action=''close'' THEN NULL ELSE active_token_generation_id END%')
       OR NOT EXISTS (SELECT 1 FROM pg_proc p
           WHERE p.oid='public.stewardship_production_confirmation_guard_v1()'::regprocedure AND p.prosecdef
             AND p.prosrc LIKE '%OR NEW.preparation_id IS NOT NULL%'
             AND p.prosrc LIKE '%generation.id IS DISTINCT FROM campaign.active_token_generation_id%'
             AND p.prosrc LIKE '%Production confirmation requires rehearsal cleanup%'
             AND p.prosrc NOT LIKE '%stewardship_production_tokens%')
       OR NOT EXISTS (SELECT 1 FROM pg_proc p
           WHERE p.oid='public.stewardship_production_confirmation_effect_v1()'::regprocedure AND p.prosecdef
             AND p.prosrc LIKE '%source_snapshot_id=(SELECT source_snapshot_id FROM public.stewardship_campaign_credentials%'
             AND p.prosrc NOT LIKE '%stewardship_production_tokens%')
       OR NOT EXISTS (SELECT 1 FROM pg_proc p
           WHERE p.oid='public.stewardship_catchup_allocation_v1()'::regprocedure
             AND p.prosrc LIKE '%AND d.source_snapshot_id=p.source_snapshot_id%')
       OR EXISTS (SELECT 1 FROM pg_constraint
           WHERE conrelid='public.stewardship_production_confirmation'::regclass
             AND contype='u' AND conkey=ARRAY[(SELECT attnum FROM pg_attribute
                 WHERE attrelid='public.stewardship_production_confirmation'::regclass
                   AND attname='generation_id')]::int2[])
       OR (SELECT attnotnull FROM pg_attribute
           WHERE attrelid='public.stewardship_production_confirmation'::regclass
             AND attname='preparation_id') THEN
        RAISE EXCEPTION 'Migration 0212 (draft links) is not installed as declared';
    END IF;
END
$check$;
